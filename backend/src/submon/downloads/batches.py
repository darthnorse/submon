"""Several missing subtitles with one press.

A batch is a list of gaps. One after the other is searched for, and what is surely right is handed to the
downloads. What is not is left for the owner.
"""

import logging
import threading
from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import get_args

from sqlalchemy import Select, and_, delete, exists, func, or_, select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from submon.db.engine import lock_writes
from submon.db.models import (
    ACTIVE_DOWNLOADS,
    Batch,
    BatchItem,
    Download,
    DownloadState,
    Health,
    ItemState,
    MediaFile,
    MediaTitle,
    Root,
)
from submon.downloads.accounts import Accounts, RefusalCode, Refused, wait_after
from submon.downloads.gaps import find_gaps, is_gap, is_under_way
from submon.downloads.place import (
    folder_problem,
    log_error,
    open_place,
    place_of,
    require_video,
    write_surely,
)
from submon.downloads.run import Ended, Unusable
from submon.downloads.search import Found, Results, why_unsure, wish_of
from submon.providers.base import FailureKind, ProviderFailure

_log = logging.getLogger(__name__)

_OF_THE_ACCOUNT: tuple[RefusalCode, ...] = ("no_app_key", "no_account", "auth", "password_lost")
"""Another gap would be refused as well, until the owner has changed something."""
_PUT_BACK = ("rate_limit", *_OF_THE_ACCOUNT)
"""A download that ends for one of these used up nothing, so that its gap waits again."""
_NO_GOOD = ("discarded", *get_args(Unusable.__value__))
_MOST_TRIES = 3
_ACCOUNT_AGAIN = timedelta(minutes=1)
"""It costs no request: SubMon remembers that the account was refused."""
_NO_ANSWER = timedelta(minutes=1)
_LONGEST_NO_ANSWER = timedelta(hours=1)
_WORKED_OUT_AGAIN = timedelta(seconds=3)
_AWAY_AGAIN = timedelta(minutes=10)
_AT_ONCE = 1000
"""Rows of one INSERT."""


class NothingMissing(Exception):
    """There is no gap that SubMon may fill now."""


class MoreMissing(Exception):
    """More downloads could be needed than the owner agreed to."""


@dataclass(frozen=True)
class _Next:
    id: int
    batch_id: int
    media_file_id: int
    language: str


class Batches:
    """Takes one gap at a time, in the thread of the downloads and only when that has nothing else to do."""

    def __init__(
        self,
        sessions: sessionmaker[Session],
        accounts: Accounts,
        results: Results,
        begin: Callable[[Session, Found], Download],
        stopping: threading.Event,
        *,
        wake: Callable[[], None],
    ) -> None:
        """`begin` adds a download to a session that holds the lock."""
        self._sessions = sessions
        self._accounts = accounts
        self._results = results
        self._begin = begin
        self._stopping = stopping
        self._wake = wake
        self._unanswered = 0
        """How many searches in a row got no answer."""
        self._unfetched = 0
        """The same for downloads."""

    def start(
        self, titles: Collection[int], season: int | None, languages: Collection[str], most: int
    ) -> int:
        """Gives the id of the batch. Raises NothingMissing or MoreMissing."""
        with self._sessions.begin() as db:
            lock_writes(db)
            gaps = [gap for gap in find_gaps(db, titles, season).open if gap.language in languages]
            if not gaps:
                raise NothingMissing
            if len(gaps) > most:
                raise MoreMissing
            title = db.get(MediaTitle, next(iter(titles))) if len(titles) == 1 else None
            batch = Batch(
                title_id=title and title.id,
                name=title and title.name,
                season=season,
                titles=len(titles),
                asked_at=datetime.now(UTC),
            )
            db.add(batch)
            db.flush()
            for first in range(0, len(gaps), _AT_ONCE):
                db.add_all(
                    BatchItem(batch_id=batch.id, media_file_id=gap.media_file_id, language=gap.language)
                    for gap in gaps[first : first + _AT_ONCE]
                )
                db.flush()
            id = batch.id
        self._wake()
        return id

    def cancel(self, id: int) -> None:
        """Ends what waits. The one that is worked on is finished."""
        with self._sessions.begin() as db:
            lock_writes(db)
            db.execute(update(Batch).where(Batch.id == id).values(is_cancelled=True))
            self._put_back(db)
        self._wake()

    def recover(self, db: Session) -> None:
        """What was handed over and not fetched yet when SubMon ended waits again. Its handle is lost, but
        nothing was used up."""
        its = BatchItem.download_id == Download.id
        db.execute(delete(Download).where(Download.state == DownloadState.WAITING, exists().where(its)))
        self._put_back(db)

    def go_on(self) -> None:
        """The owner entered an account, so what the one before was refused may work now."""
        with self._sessions.begin() as db:
            lock_writes(db)
            self._put_back(db)
            _let_go(db)
        self._wake()

    def step(self) -> bool:
        """Works on one gap. False when none can be worked on now."""
        if self._stopping.is_set():
            return False
        with self._sessions.begin() as db:
            lock_writes(db)
            self._put_back(db)
            now = datetime.now(UTC)
            waits = exists().where(BatchItem.batch_id == Batch.id, BatchItem.state == ItemState.WAITING)
            # What was held until now, or for another reason that is over, is held anew.
            free = update(Batch).where(waits, or_(Batch.held_by.is_(None), Batch.retry_at <= now))
            if wait := self._accounts.wait_for_download():
                db.execute(free.values(held_by="rate_limit", retry_at=now + timedelta(seconds=wait)))
                return False
            # The account is one for all of them.
            held = select(Batch.held_by, Batch.retry_at).where(waits, Batch.retry_at > now)
            if hold := db.execute(held.limit(1)).first():
                db.execute(free.values(held_by=hold.held_by, retry_at=hold.retry_at))
                return False
            row = db.execute(_ready(now).limit(1)).first()
        if row is None:
            return False
        item = _Next(row.id, row.batch_id, row.media_file_id, row.language)
        try:
            self._work(item)
        except Refused as refused:
            if refused.code in _OF_THE_ACCOUNT:
                self._hold(item, refused.code, _ACCOUNT_AGAIN)
            else:
                self._fail(item, refused.code)
        except ProviderFailure as failure:
            self._note_failure(item, failure)
        except Ended as ended:
            if ended.code == "folder_away":
                self._put_off(item, _AWAY_AGAIN, ended.code)
            else:
                self._fail(item, ended.code)
        except OperationalError:
            raise
        except Exception as error:
            log_error(f"The gap {item.id} failed", error)
            self._fail(item, "unexpected")
        return True

    def left(self, db: Session) -> int:
        """How many gaps are still to be worked on or are being. Not those that are held up."""
        goes_on = set(ACTIVE_DOWNLOADS) - {DownloadState.ASKING}
        waits = and_(
            *(BatchItem.state == ItemState.WAITING, Batch.held_by.is_(None), Root.health == Health.OK),
            BatchItem.error_code.is_distinct_from("folder_away"),
        )
        left = (
            select(func.count(BatchItem.id))
            .join(Batch, Batch.id == BatchItem.batch_id)
            .join(MediaFile, MediaFile.id == BatchItem.media_file_id)
            .join(Root, Root.id == MediaFile.root_id)
            .outerjoin(Download, Download.id == BatchItem.download_id)
            .where(
                BatchItem.state.in_((ItemState.WAITING, ItemState.TAKEN)),
                or_(waits, Download.state.in_(goes_on)),
            )
        )
        return db.scalar(left) or 0

    def seconds_until_next(self, most: float) -> float:
        """Until something that was put off or held up can be worked on."""
        now = datetime.now(UTC)
        waiting = select(func.min(BatchItem.retry_at)).where(BatchItem.state == ItemState.WAITING)
        with self._sessions() as db:
            put_off = db.scalar(waiting.where(BatchItem.retry_at > now))
            held = db.scalar(select(func.min(Batch.retry_at)).where(Batch.retry_at > now))
        return min([most, *((at - now).total_seconds() for at in (put_off, held) if at)])

    def note_fetched(self) -> None:
        """The site gives files again."""
        self._unfetched = 0

    def note_unfetched(self, download_id: int) -> None:
        """No answer came to a download. It may have been counted, so its gap is not tried again, but the
        others wait, later and later."""
        until = datetime.now(UTC) + _growing_pause(self._unfetched)
        self._unfetched += 1
        its = select(BatchItem.batch_id).where(BatchItem.download_id == download_id)
        hold = update(Batch).where(Batch.id.in_(its)).values(held_by="transient", retry_at=until)
        write_surely(self._sessions, self._stopping, lambda db: db.execute(hold))

    def _work(self, item: _Next) -> None:
        with self._sessions.begin() as db:
            lock_writes(db)
            if _still_open(db, item) is None:
                return
            file = db.get_one(MediaFile, item.media_file_id)
            root = db.get_one(Root, file.root_id)
            if problem := folder_problem(root):
                raise Ended(problem)
            place = place_of(root, file, open_place(root))
        # What is stored of a disk can be older than what became of it.
        require_video(self._sessions, place)
        found, wish = self._results.find(item.media_file_id, item.language)
        self._unanswered = 0
        with self._sessions.begin() as db:
            lock_writes(db)
            _let_go(db)
            # The owner can have cancelled it during the search, or got one by hand.
            row = _still_open(db, item)
            if row is None:
                return
            row.error_code = row.retry_at = None
            refused = _no_good(db, item.media_file_id)
            left = [each for each in found if each.candidate.id not in refused]
            sure = next((each for each in left if why_unsure(each, wish) is None), None)
            if sure is None:
                if left:
                    row.state, row.error_code = ItemState.UNSURE, why_unsure(left[0], wish)
                else:
                    row.state, row.error_code = ItemState.NOTHING_FOUND, "none_left" if found else None
                return
            row.download_id = self._begin(db, sure).id
            row.state, row.wish = ItemState.TAKEN, wish.stored

    def _note_failure(self, item: _Next, failure: ProviderFailure) -> None:
        if failure.kind is FailureKind.RATE_LIMIT:
            self._hold(item, "rate_limit", timedelta(seconds=wait_after(failure)))
        elif failure.kind is FailureKind.AUTH:
            self._hold(item, "auth", _ACCOUNT_AGAIN)
        elif failure.kind is FailureKind.TRANSIENT:
            wait = _growing_pause(self._unanswered)
            self._unanswered += 1
            self._hold(item, "transient", wait, is_a_try=True)
        else:
            self._fail(item, failure.kind.value)

    def _hold(self, item: _Next, code: str, wait: timedelta, *, is_a_try: bool = False) -> None:
        def hold(db: Session) -> None:
            lock_writes(db)
            row = db.get(BatchItem, item.id)
            if row and is_a_try:
                row.tries += 1
                if row.tries >= _MOST_TRIES and row.state is ItemState.WAITING:
                    row.state, row.error_code = ItemState.FAILED, code
            its = update(Batch).where(Batch.id == item.batch_id)
            db.execute(its.values(held_by=code, retry_at=datetime.now(UTC) + wait))

        write_surely(self._sessions, self._stopping, hold)

    def _put_off(self, item: _Next, wait: timedelta, code: str) -> None:
        self._store(item, retry_at=datetime.now(UTC) + wait, error_code=code)

    def _fail(self, item: _Next, code: str) -> None:
        self._store(item, state=ItemState.FAILED, error_code=code, retry_at=None)

    def _store(self, item: _Next, **values: object) -> None:
        change = update(BatchItem).where(BatchItem.id == item.id, BatchItem.state == ItemState.WAITING)
        write_surely(self._sessions, self._stopping, lambda db: db.execute(change.values(**values)))

    def _put_back(self, db: Session) -> None:
        """What the account kept from being fetched waits again, and so does what lost its download. Not
        when its batch was cancelled."""
        failed = (
            select(BatchItem, Download)
            .join(Download, Download.id == BatchItem.download_id)
            .where(
                *(BatchItem.state == ItemState.TAKEN, Download.state == DownloadState.FAILED),
                Download.error_code.in_(_PUT_BACK),
            )
        )
        for item, download in db.execute(failed).all():
            its = update(Batch).where(Batch.id == item.batch_id)
            again = download.retry_at or datetime.now(UTC) + _ACCOUNT_AGAIN
            db.execute(its.values(held_by=download.error_code, retry_at=again))
            item.state, item.download_id = ItemState.WAITING, None
            db.flush()
            db.delete(download)
        db.flush()
        lost = and_(BatchItem.state == ItemState.TAKEN, BatchItem.download_id.is_(None))
        db.execute(update(BatchItem).where(lost).values(state=ItemState.WAITING))
        cancelled = BatchItem.batch_id.in_(select(Batch.id).where(Batch.is_cancelled))
        waiting = update(BatchItem).where(BatchItem.state == ItemState.WAITING, cancelled)
        db.execute(waiting.values(state=ItemState.CANCELLED, retry_at=None))


def _growing_pause(unanswered: int) -> timedelta:
    return min(_NO_ANSWER * 2 ** min(unanswered, 10), _LONGEST_NO_ANSWER)


def _still_open(db: Session, item: _Next) -> BatchItem | None:
    """Its row, if it is still to be fetched. If not, it is ended here, or put off."""
    row = db.get(BatchItem, item.id)
    if row is None or row.state is not ItemState.WAITING:
        return None
    is_missing = is_gap(db, item.media_file_id, item.language)
    if is_missing is None:
        row.retry_at = datetime.now(UTC) + _WORKED_OUT_AGAIN
    elif not is_missing:
        row.state, row.error_code, row.retry_at = ItemState.SKIPPED, "not_missing", None
    elif is_under_way(db, item.media_file_id, item.language):
        row.state, row.error_code, row.retry_at = ItemState.SKIPPED, "under_way", None
    else:
        return row
    return None


def _let_go(db: Session) -> None:
    db.execute(update(Batch).where(Batch.held_by.is_not(None)).values(held_by=None, retry_at=None))


def _ready(now: datetime) -> Select[int, int, int, str]:
    return (
        select(BatchItem.id, BatchItem.batch_id, BatchItem.media_file_id, BatchItem.language)
        .join(MediaFile, MediaFile.id == BatchItem.media_file_id)
        .join(Root, Root.id == MediaFile.root_id)
        .where(
            *(BatchItem.state == ItemState.WAITING, Root.health == Health.OK),
            or_(BatchItem.retry_at.is_(None), BatchItem.retry_at <= now),
        )
        .order_by(BatchItem.id)
    )


def _no_good(db: Session, media_file_id: int) -> set[str]:
    """The results that were no subtitle for this video, or that the owner did not want to keep."""
    file = db.get_one(MediaFile, media_file_id)
    its = Download.media_file_id == file.id, Download.file_version == file.version
    refused = and_(Download.state == DownloadState.REFUSED, Download.error_code.in_(_NO_GOOD))
    return set(
        db.scalars(
            select(Download.candidate_id).where(*its, or_(Download.state == DownloadState.UNDONE, refused))
        )
    )


def batch_of(db: Session, download_id: int) -> int | None:
    return db.scalar(select(BatchItem.batch_id).where(BatchItem.download_id == download_id))


def still_wanted(db: Session, download_id: int, file: MediaFile) -> bool | None:
    """Whether the profile asks for the same as when a batch chose this download, and the video lacks it. None
    while that is being worked out."""
    item = db.scalars(select(BatchItem).where(BatchItem.download_id == download_id)).one()
    if wish_of(db, file, item.language).stored != item.wish:
        return False
    return is_gap(db, file.id, item.language)
