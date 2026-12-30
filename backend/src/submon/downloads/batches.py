"""Several missing subtitles with one press.

A batch is a list of gaps. One after the other is searched for, and what is surely right is handed to the
downloads. What is not is left for the owner.
"""

import logging
import threading
from collections import Counter
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import get_args

from sqlalchemy import (
    ColumnElement,
    ScalarSelect,
    Select,
    and_,
    delete,
    exists,
    func,
    or_,
    select,
    true,
    update,
)
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, aliased, sessionmaker

from submon.db.engine import among, lock_writes
from submon.db.models import (
    ACTIVE_DOWNLOADS,
    Batch,
    BatchItem,
    Download,
    DownloadState,
    Episode,
    Health,
    ItemState,
    MediaFile,
    MediaTitle,
    Root,
    TimingCheck,
)
from submon.downloads.accounts import Asker, Mark, RefusalCode, Refused, growing_pause, wait_after
from submon.downloads.beside import compared
from submon.downloads.gaps import find_gaps, gap_of_video, is_gap, is_under_way
from submon.downloads.place import (
    OF_THE_FOLDER,
    folder_problem,
    log_error,
    open_place,
    place_of,
    require_video,
    write_surely,
)
from submon.downloads.run import Ended, Unusable, could_be_compared, take_correction
from submon.downloads.search import Found, Results, why_unsure, wish_of
from submon.downloads.siblings import confirmed_by_another
from submon.downloads.sites import Answers, Hold, Said, Sites, soonest
from submon.downloads.standing import (
    goes_on,
    is_first_round,
    is_older,
    is_standing,
    may_go_on,
    rest,
    scan_beside,
    take_back_questions,
    undone,
)
from submon.kinds import Form
from submon.names.fold import fold
from submon.providers.base import FailureKind, ProviderFailure
from submon.worker.schedule import read_settings

_log = logging.getLogger(__name__)

_OF_THE_ACCOUNT: tuple[RefusalCode, ...] = ("no_app_key", "no_account", "auth", "password_lost")
"""Another gap would be refused as well, until the owner has changed something."""
_PUT_BACK = ("rate_limit", *_OF_THE_ACCOUNT)
"""A download that ends for one of these used up nothing, so that its gap waits again."""
_OF_A_SITE = ("transient", *_PUT_BACK)
"""What a gap can wait for until the owner changes something about the sites."""
UNUSABLE: tuple[Unusable, ...] = get_args(Unusable.__value__)
MOST_SUBTITLES = 5
"""Downloads for one gap, until the owner is asked."""
FOR_NEW = 50
"""Downloads of a day that older videos leave for new ones, on top of the reserve."""
_MOST_REPEATS = 5
"""Further downloads for one gap that turned out to be a text it had tried. They tell nothing new, but may use
up what the site allows."""
_MOST_TRIES = 3
_ACCOUNT_AGAIN = timedelta(minutes=1)
"""It costs no request: SubMon remembers that the account was refused."""
_WORKED_OUT_AGAIN = timedelta(seconds=3)
_JUST_SWITCHED_ON = Hold("transient", 3.0)
"""For a site that the search was the first to see, so that it was not asked yet what is left there."""
_AWAY_AGAIN = timedelta(minutes=10)
_LONGEST_AWAY = timedelta(days=1)
_NO_ANSWER_AGAIN, _NO_ANSWER_UNTIL = timedelta(days=1), timedelta(days=3)
"""For an older video, when a site that did not answer may still have something: the next try is far away."""
_MAY_COME_BACK = ("transient", "changed_since", *(code for code in OF_THE_FOLDER if code != "folder_away"))
"""The same can happen again each time, and may use up a download, so the gap waits longer and longer."""
_NO_TRY = ("folder_away", "video_changed", "not_wanted", "interrupted", *_MAY_COME_BACK)
"""Ends of a download that say nothing about the subtitles that there are."""
_AT_ONCE = 1000
"""Rows of one INSERT."""


class NothingMissing(Exception):
    """There is no gap that SubMon may fill now."""


class MoreMissing(Exception):
    """More is missing than the owner saw."""


@dataclass(frozen=True)
class _Next:
    id: int
    batch_id: int
    media_file_id: int
    language: str
    is_standing: bool
    is_older: bool


class Batches:
    """Takes one gap at a time, in the thread of the downloads and only when that has nothing else to do."""

    def __init__(
        self,
        sessions: sessionmaker[Session],
        sites: Sites,
        results: Results,
        begin: Callable[[Session, Found], Download],
        stopping: threading.Event,
        *,
        wake: Callable[[], None],
    ) -> None:
        """`begin` adds a download to a session that holds the lock."""
        self._sessions = sessions
        self._sites = sites
        self._results = results
        self._begin = begin
        self._stopping = stopping
        self._wake = wake

    def start(
        self,
        titles: Collection[int],
        season: int | None,
        languages: Collection[str],
        most: int,
        episode: int | None = None,
    ) -> int:
        """Gives the id of the batch. Raises NothingMissing or MoreMissing."""
        with self._sessions.begin() as db:
            lock_writes(db)
            found = find_gaps(db, titles, season, episode).open
            gaps = [gap for gap in found if gap.language in languages]
            if not gaps:
                raise NothingMissing
            if len(gaps) > most:
                raise MoreMissing
            title = db.get(MediaTitle, next(iter(titles))) if len(titles) == 1 else None
            if episode is not None:
                season = db.get_one(Episode, episode).season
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
            one = Batch.id == id, Batch.root_id.is_(None)
            db.execute(update(Batch).where(*one).values(is_cancelled=True))
            self._put_back(db)
        self._wake()

    def recover(self, db: Session) -> None:
        """What was handed over and not fetched yet when SubMon ended waits again. Its handle is lost, but
        nothing was used up."""
        its = BatchItem.download_id == Download.id
        db.execute(delete(Download).where(Download.state == DownloadState.WAITING, exists().where(its)))
        self._put_back(db)

    def go_on(self, *, has_new_site: bool = False) -> None:
        """The owner changed something about the sites, so what was held may work now. With a new one there is
        also somewhere new to look for what was to be tried later."""
        with self._sessions.begin() as db:
            lock_writes(db)
            self._put_back(db)
            _let_go(db)
            now = datetime.now(UTC)
            standing = BatchItem.batch_id.in_(select(Batch.id).where(Batch.root_id.is_not(None)))
            waits_for_site = BatchItem.error_code.in_(_OF_A_SITE)
            is_due = or_(waits_for_site, standing) if has_new_site else waits_for_site
            later = BatchItem.state == ItemState.WAITING, BatchItem.retry_at > now, is_due
            db.execute(update(BatchItem).where(*later).values(retry_at=now))
        self._wake()

    def change_reserve(self) -> None:
        """What was held for the one before may go on now."""
        with self._sessions.begin() as db:
            lock_writes(db)
            held = update(Batch).where(Batch.held_by == "reserve")
            db.execute(held.values(held_by=None, retry_at=None))
        self._wake()

    def step(self, *, older: bool = False) -> bool:
        """Works on one gap. False when none can be worked on now. Those of `older` videos only after a call
        for the others gave False."""
        if self._stopping.is_set():
            return False
        if older:
            with self._sessions() as db:
                next_one = self._ready(db, older=True)
            return self._take(next_one)
        with self._sessions.begin() as db:
            lock_writes(db)
            self._put_back(db)
            now = datetime.now(UTC)
            waits = exists().where(BatchItem.batch_id == Batch.id, BatchItem.state == ItemState.WAITING)
            # What was held until now, or for another reason that is over, is held anew.
            free = update(Batch).where(waits, or_(Batch.held_by.is_(None), Batch.retry_at <= now))
            if hold := self._sites.hold("batch"):
                db.execute(free.values(held_by=hold.code, retry_at=now + timedelta(seconds=hold.seconds)))
                return False
            # The sites are the same for all of them. But the standing ones leave a reserve and are let go
            # of more slowly, which must not hold up the owner's.
            held = select(Batch.held_by, Batch.retry_at).where(
                waits, Batch.retry_at > now, Batch.root_id.is_(None)
            )
            if other := db.execute(held.limit(1)).first():
                db.execute(free.values(held_by=other.held_by, retry_at=other.retry_at))
                return False
            next_one = self._ready(db)
        return self._take(next_one)

    def _ready(self, db: Session, *, older: bool = False) -> _Next | None:
        ready = _ready(datetime.now(UTC), paused=read_settings(db).paused, older=older)
        row = db.execute(ready.limit(1)).first()
        if row is None:
            return None
        about = row.id, row.batch_id, row.media_file_id, row.language
        return _Next(*about, is_standing=row.root_id is not None, is_older=older)

    def _take(self, item: _Next | None) -> bool:
        if item is None:
            return False
        try:
            at_sites = self._waits(item)
            hold = soonest(at_sites.values())
            if hold and item.is_standing:
                self._hold_standing(hold, item)
            else:
                self._work(item, at_sites)
        except Refused as refused:
            if refused.code in _OF_THE_ACCOUNT:
                self._hold(item, refused.code, _ACCOUNT_AGAIN)
            else:
                self._fail(item, refused.code)
        except ProviderFailure as failure:
            self._note_failure(item, failure)
        except Ended as ended:
            if ended.code == "folder_away" or (item.is_standing and ended.code in OF_THE_FOLDER):
                self._put_off(item, _AWAY_AGAIN, ended.code)
            elif ended.code == "video_changed" and item.is_standing:
                self._put_off(item, _AWAY_AGAIN, ended.code)
                self._look_at(item)
            else:
                self._fail(item, ended.code)
        except OperationalError:
            raise
        except Exception as error:
            log_error(f"The gap {item.id} failed", error)
            self._fail(item, "unexpected", is_answer=False)
        return True

    def left(self, db: Session) -> int:
        """How many gaps are still to be worked on or are being. Not those that are held up."""
        goes_on = set(ACTIVE_DOWNLOADS) - {DownloadState.ASKING}
        waits = and_(
            *(BatchItem.state == ItemState.WAITING, Batch.held_by.is_(None), Root.health == Health.OK),
            BatchItem.error_code.is_distinct_from("folder_away"),
            or_(
                BatchItem.retry_at.is_(None),
                and_(Batch.root_id.is_(None), BatchItem.retry_at <= datetime.now(UTC)),
            ),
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

    def _waits(self, item: _Next) -> dict[str, Hold | None]:
        """What it has to wait for at each site. Only the automation leaves something for the owner."""
        if not item.is_standing:
            return self._sites.waits("batch")
        with self._sessions() as db:
            reserve = read_settings(db).reserve
        mark = Mark(reserve + FOR_NEW, 2) if item.is_older else Mark(reserve, 4)
        return self._sites.waits("automation", mark)

    def _hold_standing(self, hold: Hold, item: _Next) -> None:
        """What holds up new videos holds up the older ones as well, but not the other way round."""
        until = datetime.now(UTC) + timedelta(seconds=hold.seconds)
        standing = update(Batch).where(Batch.root_id.is_not(None))
        if item.is_older:
            standing = standing.where(Batch.is_older)
        held = standing.values(held_by=hold.code, retry_at=until)
        write_surely(self._sessions, self._stopping, lambda db: db.execute(held))

    def _look_at(self, item: _Next) -> None:
        """Has a scan see what became of the video."""
        with self._sessions.begin() as db:
            if file := db.get(MediaFile, item.media_file_id):
                scan_beside(db, file)

    def _work(self, item: _Next, waits: Mapping[str, Hold | None]) -> None:
        with self._sessions.begin() as db:
            lock_writes(db)
            row = _still_open(db, item)
            if row is None or _is_settled(db, row):
                return
            file = db.get_one(MediaFile, item.media_file_id)
            root = db.get_one(Root, file.root_id)
            if problem := folder_problem(root):
                raise Ended(problem)
            place = place_of(root, file, open_place(root))
        # What is stored of a disk can be older than what became of it.
        require_video(self._sessions, place)
        asker: Asker = "automation" if item.is_standing else "batch"
        found, wish, answers = self._results.find(item.media_file_id, item.language, asker)
        with self._sessions.begin() as db:
            lock_writes(db)
            _let_go(db)
            # The owner can have cancelled it during the search, or got one by hand.
            row = _still_open(db, item)
            if row is None:
                return
            before = row.error_code
            row.error_code = row.retry_at = None
            if item.is_standing and row.first_try is None:
                row.first_try = datetime.now(UTC)
            refused = _no_good(db, row)
            left = [each for each in found if _key(each) not in refused]
            tried = _tried(db, row)
            failed = Counter(
                (each.provider, each.candidate_id) for each in tried if each.state is DownloadState.FAILED
            )
            if not item.is_standing:
                # Each may have used up a download.
                left = [each for each in left if not failed[_key(each)]]
            # One whose file cannot be had must not keep the others from being tried, nor one that is most
            # likely the same as another from another site.
            left.sort(key=lambda each: (failed[_key(each)], _is_like_tried(each, tried)))
            surely = [each for each in left if why_unsure(each, wish) is None]
            at_sites = [waits.get(each.candidate.provider, _JUST_SWITCHED_ON) for each in surely]
            sure = next((each for each, hold in zip(surely, at_sites, strict=True) if hold is None), None)
            if sure is None and (hold := soonest(at_sites)):
                row.retry_at = datetime.now(UTC) + timedelta(seconds=hold.seconds)
                row.error_code = "transient" if hold.code == "transient" else "rate_limit"
                return
            if sure is None and not item.is_standing and _waits_for_answers(row, answers):
                return
            if sure is None and item.is_older and _waits_for_more(row, before, answers):
                return
            if sure is None and item.is_standing:
                _rest(db, row, why_unsure(left[0], wish) if left else "none_left" if found else None)
                return
            if sure is None:
                if _ask_about_best(db, row):
                    return
                if left:
                    row.state, row.error_code = ItemState.UNSURE, why_unsure(left[0], wish)
                elif answers.missing or failed:
                    row.state, row.error_code = ItemState.FAILED, "transient"
                elif answers.has_failed:
                    row.state, row.error_code = ItemState.FAILED, "permanent"
                else:
                    row.state, row.error_code = ItemState.NOTHING_FOUND, "none_left" if found else None
                return
            download = self._begin(db, sure)
            download.batch_item_id, download.wish = row.id, wish.stored
            row.state, row.download_id = ItemState.TAKEN, download.id

    def _note_failure(self, item: _Next, failure: ProviderFailure) -> None:
        if failure.kind is FailureKind.RATE_LIMIT:
            self._hold(item, "rate_limit", timedelta(seconds=wait_after(failure)))
        elif failure.kind is FailureKind.AUTH:
            self._hold(item, "auth", _ACCOUNT_AGAIN)
        elif failure.kind is FailureKind.TRANSIENT:
            self._hold(item, "transient", timedelta(seconds=wait_after(failure)), is_a_try=True)
        else:
            self._fail(item, failure.kind.value, is_answer=False)

    def _hold(self, item: _Next, code: str, wait: timedelta, *, is_a_try: bool = False) -> None:
        """This gap, and the rest of its batch until the first site is free."""
        waits = self._sites.waits("automation" if item.is_standing else "batch")
        soon = soonest(waits.values())
        is_other_free = bool(waits) and soon is None
        if is_other_free and code in _OF_THE_ACCOUNT:
            self._fail(item, code)
            return
        has_to_rest = is_a_try and item.is_standing

        def hold(db: Session) -> None:
            lock_writes(db)
            row = db.get(BatchItem, item.id)
            if row and has_to_rest:
                # Longer than the batch, or it would always be the first again.
                row.retry_at = datetime.now(UTC) + max(2 * wait, _AWAY_AGAIN)
                row.error_code = code
            elif row and is_a_try:
                row.tries += 1
                if (
                    row.tries >= _MOST_TRIES
                    and row.state is ItemState.WAITING
                    and not _ask_about_best(db, row)
                ):
                    row.state, row.error_code = ItemState.FAILED, code
            now = datetime.now(UTC)
            if not is_other_free:
                held_by, seconds = (soon.code, soon.seconds) if soon else (code, wait.total_seconds())
                its = update(Batch).where(Batch.id == item.batch_id)
                db.execute(its.values(held_by=held_by, retry_at=now + timedelta(seconds=seconds)))
            if waits and row and row.state is ItemState.WAITING and not has_to_rest:
                row.retry_at, row.error_code = now + wait, code

        write_surely(self._sessions, self._stopping, hold)

    def _put_off(self, item: _Next, wait: timedelta, code: str) -> None:
        change = (
            update(BatchItem)
            .where(BatchItem.id == item.id, BatchItem.state == ItemState.WAITING)
            .values(retry_at=datetime.now(UTC) + wait, error_code=code)
        )
        write_surely(self._sessions, self._stopping, lambda db: db.execute(change))

    def _fail(self, item: _Next, code: str, *, is_answer: bool = True) -> None:
        """`is_answer`: another try would end like this one."""

        def fail(db: Session) -> None:
            lock_writes(db)
            row = db.get(BatchItem, item.id)
            if row is None or row.state is not ItemState.WAITING:
                return
            if item.is_older and not is_answer and _is_early(row):
                now = datetime.now(UTC)
                row.first_try = row.first_try or now
                row.retry_at, row.error_code = now + _NO_ANSWER_AGAIN, code
                # The next video would most likely end the same way.
                older = update(Batch).where(Batch.is_older)
                db.execute(older.values(held_by="transient", retry_at=now + _AWAY_AGAIN))
            elif item.is_standing:
                _rest(db, row, code)
            elif not _ask_about_best(db, row):
                row.state, row.error_code, row.retry_at = ItemState.FAILED, code, None

        write_surely(self._sessions, self._stopping, fail)

    def go_on_elsewhere(self, db: Session, row: Download) -> None:
        """Its site gave no file, but another can be asked. What was tried is not fetched again."""
        item = gap_of(db, row.id)
        if item is None or is_standing(db, item):
            return
        waits = self._sites.waits("batch")
        if any(hold is None for site, hold in waits.items() if site != row.provider):
            item.state, item.download_id = ItemState.WAITING, None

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
        waits = self._sites.waits("batch")
        hold = soonest(waits.values())
        for item, download in db.execute(failed).all():
            if hold or not waits:
                code, wait = (
                    (hold.code, timedelta(seconds=hold.seconds))
                    if hold
                    else (download.error_code, _ACCOUNT_AGAIN)
                )
                its = update(Batch).where(Batch.id == item.batch_id)
                db.execute(its.values(held_by=code, retry_at=datetime.now(UTC) + wait))
            item.state, item.download_id = ItemState.WAITING, None
            db.flush()
            db.delete(download)
        db.flush()
        lost = and_(BatchItem.state == ItemState.TAKEN, BatchItem.download_id.is_(None))
        db.execute(update(BatchItem).where(lost).values(state=ItemState.WAITING))
        cancelled = BatchItem.batch_id.in_(select(Batch.id).where(Batch.is_cancelled))
        waiting = update(BatchItem).where(BatchItem.state == ItemState.WAITING, cancelled)
        db.execute(waiting.values(state=ItemState.CANCELLED, retry_at=None))
        _go_on_standing(db)
        tried = aliased(Download)
        failed_later = (
            select(BatchItem)
            .join(Download, Download.id == BatchItem.download_id)
            .where(
                *(BatchItem.state == ItemState.TAKEN, Download.state == DownloadState.FAILED),
                exists().where(tried.batch_item_id == BatchItem.id, tried.content.is_not(None)),
            )
        )
        for item in db.scalars(failed_later):
            _ask_about_best(db, item)
        db.flush()
        _forget_tried(db)


def gap_of(db: Session, download_id: int) -> BatchItem | None:
    """None when it has none, or that was cancelled."""
    return db.scalar(
        select(BatchItem)
        .join(Batch, Batch.id == BatchItem.batch_id)
        .where(BatchItem.download_id == download_id, ~Batch.is_cancelled)
    )


def take_answered(db: Session, row: Download) -> None:
    """The owner wants to keep this one, which its gap went on without."""
    item = None if row.batch_item_id is None else db.get(BatchItem, row.batch_item_id)
    if item and item.download_id is None:
        item.state, item.download_id = ItemState.TAKEN, row.id
        item.error_code = item.retry_at = None


def try_another(db: Session, item: BatchItem) -> None:
    """Lets a gap wait for the next subtitle."""
    if is_standing(db, item) and not is_first_round(db, item, datetime.now(UTC)):
        _rest(db, item, "none_left")
        return
    item.state, item.download_id = ItemState.WAITING, None
    db.flush()


def _go_on_standing(db: Session) -> None:
    """Lets the gaps of the standing batches wait again whose download ended without a file."""
    ended = (
        select(BatchItem, Download)
        .join(Batch, Batch.id == BatchItem.batch_id)
        .join(Download, Download.id == BatchItem.download_id)
        .where(
            *(Batch.root_id.is_not(None), BatchItem.state == ItemState.TAKEN),
            Download.state.in_((DownloadState.FAILED, DownloadState.REFUSED)),
        )
    )
    for item, download in db.execute(ended).all():
        if download.error_code in _NO_TRY:
            item.state, item.download_id = ItemState.WAITING, None
            item.retry_at = datetime.now(UTC) + _pause_after(db, item, download)
            item.error_code = download.error_code
        elif is_older(db, item) and (download.provider, download.candidate_id) in _no_good(db, item):
            # Another may do, and the next try is far away.
            try_another(db, item)
        else:
            _rest(db, item, download.error_code)
    db.flush()
    _end_replaced(db)
    _end_filled(db)
    take_back_questions(db)


def _pause_after(db: Session, item: BatchItem, download: Download) -> timedelta:
    if download.error_code not in _MAY_COME_BACK:
        return _AWAY_AGAIN
    before = sum(each.error_code in _MAY_COME_BACK for each in _tried(db, item)) - 1
    return growing_pause(before, _AWAY_AGAIN, _LONGEST_AWAY)


def _end_replaced(db: Session) -> None:
    """Of older videos that another file took the place of. That one is new."""
    replaced = (
        select(BatchItem.id)
        .join(Batch, Batch.id == BatchItem.batch_id)
        .join(MediaFile, MediaFile.id == BatchItem.media_file_id)
        .where(
            *(Batch.is_older, BatchItem.state == ItemState.WAITING),
            BatchItem.file_version != MediaFile.version,
        )
    )
    ended = update(BatchItem).where(BatchItem.id.in_(replaced))
    db.execute(ended.values(state=ItemState.SKIPPED, error_code="video_changed", retry_at=None))


def _end_filled(db: Session) -> None:
    """Gaps of the standing batches that something else filled, however long they were to wait."""
    is_open, is_missing = gap_of_video(BatchItem.media_file_id, BatchItem.language)
    filled = (
        select(BatchItem.id)
        .join(Batch, Batch.id == BatchItem.batch_id)
        .join(MediaFile, MediaFile.id == BatchItem.media_file_id)
        .where(
            *(Batch.root_id.is_not(None), BatchItem.state == ItemState.WAITING),
            *(BatchItem.replaces_id.is_(None), BatchItem.file_version == MediaFile.version),
            *(MediaFile.missing_since.is_(None), ~is_open, ~is_missing),
        )
    )
    ended = update(BatchItem).where(BatchItem.id.in_(filled))
    db.execute(ended.values(state=ItemState.SKIPPED, error_code="not_missing", retry_at=None))


def _rest(db: Session, item: BatchItem, code: str | None) -> None:
    rest(db, item, code)
    if item.replaces_id is not None:
        # There is nothing to ask: what is there is no worse than another that is not confirmed.
        return
    is_asking = any(each.state is DownloadState.ASKING for each in _tried(db, item))
    is_time = not is_first_round(db, item, datetime.now(UTC)) or item.state is not ItemState.WAITING
    if is_time and not is_asking:
        _ask(db, item)
        db.flush()


def _key(found: Found) -> tuple[str, str]:
    return found.candidate.provider, found.candidate.id


def _is_like_tried(found: Found, tried: Sequence[Download]) -> bool:
    """Whether it has the name of one that was tried from another site."""
    return found.release is not None and any(
        each.provider != found.candidate.provider
        and fold(each.candidate["release"] or "") == fold(found.release)
        and each.language == found.language
        and (each.form is Form.SDH) == bool(found.candidate.hearing_impaired)
        for each in tried
    )


def _is_early(item: BatchItem) -> bool:
    return item.first_try is None or datetime.now(UTC) - item.first_try < _NO_ANSWER_UNTIL


def _waits_for_more(item: BatchItem, before: str | None, answers: Answers) -> bool:
    """Of an older video: lets it wait for the sites that did not answer. For a few days at first, and once at
    each later try."""
    has_waited = before in ("transient", "rate_limit")
    if not answers.missing or not (_is_early(item) or (item.tries and not has_waited)):
        return False
    _wait_for(item, answers.missing)
    if item.error_code == "transient":
        item.retry_at = datetime.now(UTC) + _NO_ANSWER_AGAIN
    return True


def _waits_for_answers(item: BatchItem, answers: Answers) -> bool:
    """Lets the gap wait for the sites that did not answer, but not for ever."""
    if not answers.missing:
        return False
    item.tries += 1
    if item.tries >= _MOST_TRIES:
        return False
    _wait_for(item, answers.missing)
    return True


def _wait_for(item: BatchItem, missing: Sequence[Said]) -> None:
    item.retry_at = min(said.retry_at or datetime.now(UTC) for said in missing)
    is_limit = all(said.problem is FailureKind.RATE_LIMIT for said in missing)
    item.error_code = "rate_limit" if is_limit else "transient"


def was_tried(db: Session, item: BatchItem, row: Download) -> bool:
    """Whether the same text was tried for this gap from another site."""
    return any(
        each.provider != row.provider and each.content is not None and each.content == row.content
        for each in _tried(db, item)
    )


def _tried(db: Session, item: BatchItem) -> Sequence[Download]:
    """What was fetched for this gap while it waits, none of which surely fitted. Each text once."""
    its = select(Download).where(*_fetched_for(item), Download.error_code.is_distinct_from("same_text"))
    return db.scalars(its.order_by(Download.id)).all()


def _fetched_for(item: BatchItem) -> list[ColumnElement[bool]]:
    its = [Download.batch_item_id == item.id]
    if item.file_version is not None:
        its.append(Download.file_version == item.file_version)
    return its


def _has_too_many_repeats(db: Session, item: BatchItem) -> bool:
    its = select(func.count(Download.id)).where(*_fetched_for(item), Download.error_code == "same_text")
    return (db.scalar(its) or 0) >= _MOST_REPEATS


def _is_settled(db: Session, item: BatchItem) -> bool:
    """Whether what was tried already is enough, so that nothing more is fetched."""
    tried = _tried(db, item)
    file = db.get_one(MediaFile, item.media_file_id)
    wish = wish_of(db, file, item.language).stored
    for each in tried:
        is_likely = each.question == "timing_unconfirmed" and each.corrected is not None
        fits = each.file_version == file.version and each.wish == wish
        # What takes the place of another has to be confirmed by the video itself.
        if is_likely and fits and item.replaces_id is None and confirmed_by_another(db, each):
            take_correction(each, like_another=True)
            item.state, item.download_id = ItemState.TAKEN, each.id
            item.error_code = item.retry_at = None
            return True
    if is_standing(db, item):
        now = datetime.now(UTC)
        fetched = [each for each in tried if each.error_code not in _NO_TRY]
        is_enough = len(fetched) >= MOST_SUBTITLES or _has_too_many_repeats(db, item)
        too_many = is_enough and is_first_round(db, item, now)
        if too_many or any(map(_was_nothing_to_compare_with, tried)):
            _rest(db, item, "none_left")
            return True
        return False
    if len(tried) < MOST_SUBTITLES and not _has_too_many_repeats(db, item):
        return False
    if not _ask_about_best(db, item):
        item.state, item.error_code, item.retry_at = ItemState.NOTHING_FOUND, "none_left", None
    return True


def _ask_about_best(db: Session, item: BatchItem) -> bool:
    """The gap waits for the answer. False when none can be used."""
    best = _ask(db, item)
    if best is None:
        return False
    item.state, item.download_id = ItemState.TAKEN, best.id
    item.error_code = item.retry_at = None
    return True


def _ask(db: Session, item: BatchItem) -> Download | None:
    """Asks the owner about the most promising of those that were tried."""
    file = db.get_one(MediaFile, item.media_file_id)
    usable = [
        each for each in _tried(db, item) if each.content is not None and each.file_version == file.version
    ]
    if not usable:
        return None
    best = max(usable, key=_promise)
    best.state, best.error_code, best.ended_at = DownloadState.ASKING, None, None
    return best


def _was_nothing_to_compare_with(download: Download) -> bool:
    """Then no other subtitle would be confirmed either."""
    timing = download.sync or {}
    is_open = download.question == "timing_unconfirmed" and timing.get("verdict") == "unconfirmed"
    return is_open and not could_be_compared(timing)


def _promise(download: Download) -> tuple[bool, bool, float]:
    timing = download.sync or {}
    is_right_language = download.question == "timing_unconfirmed"
    return is_right_language, bool(timing.get("suggestion")), timing.get("confidence") or 0.0


def _forget_tried(db: Session) -> None:
    """Their texts, once their gap is settled or the owner is asked about another."""
    its = aliased(Download)
    goes_on = set(ACTIVE_DOWNLOADS) - {DownloadState.ASKING}
    needed = (
        select(BatchItem.id)
        .outerjoin(its, its.id == BatchItem.download_id)
        .where(
            BatchItem.id == Download.batch_item_id,
            or_(BatchItem.state == ItemState.WAITING, its.state.in_(goes_on)),
        )
    )
    db.execute(
        update(Download)
        .where(Download.error_code == "another_tried", Download.content.is_not(None), ~needed.exists())
        .values(content=None, corrected=None)
        .execution_options(synchronize_session=False)
    )


def _still_open(db: Session, item: _Next) -> BatchItem | None:
    """Its row, if it is still to be fetched. If not, it is ended here, or put off."""
    row = db.get(BatchItem, item.id)
    if row is None or row.state is not ItemState.WAITING:
        return None
    is_missing = _is_open(db, row)
    if is_missing is None:
        row.retry_at = datetime.now(UTC) + _WORKED_OUT_AGAIN
    elif not is_missing:
        row.state, row.error_code, row.retry_at = ItemState.SKIPPED, "not_missing", None
    elif is_under_way(db, item.media_file_id, item.language, besides=item.id):
        if item.is_standing:
            row.retry_at, row.error_code = datetime.now(UTC) + _AWAY_AGAIN, "under_way"
            return None
        row.state, row.error_code, row.retry_at = ItemState.SKIPPED, "under_way", None
    else:
        if row.replaces_id is not None and is_gap(db, item.media_file_id, item.language):
            row.replaces_id = None
        return row
    return None


def _is_open(db: Session, item: BatchItem) -> bool | None:
    """Whether the video lacks the language, or has nothing better than the subtitle to be replaced. None
    while that is being worked out."""
    if is_standing(db, item) and (item.media_file_id, item.language) in undone(db, [item.media_file_id]):
        return False
    is_missing = is_gap(db, item.media_file_id, item.language)
    if is_missing is False and item.replaces_id is not None:
        return compared(db, item.media_file_id, item.replaces_id) is not None
    return is_missing


def _let_go(db: Session) -> None:
    db.execute(update(Batch).where(Batch.held_by.is_not(None)).values(held_by=None, retry_at=None))


def _ready(now: datetime, *, paused: bool, older: bool) -> Select[int, int, int, str, int | None]:
    is_standing = Batch.root_id.is_not(None)
    standing_goes_on = and_(
        # The reserve is for the owner.
        or_(Batch.held_by.is_(None), Batch.retry_at <= now),
        *may_go_on(older=older),
    )
    return (
        select(
            *(BatchItem.id, BatchItem.batch_id, BatchItem.media_file_id, BatchItem.language),
            Batch.root_id,
        )
        .join(Batch, Batch.id == BatchItem.batch_id)
        .join(MediaFile, MediaFile.id == BatchItem.media_file_id)
        .join(Root, Root.id == MediaFile.root_id)
        .where(
            *(BatchItem.state == ItemState.WAITING, Root.health == Health.OK, Batch.is_older.is_(older)),
            or_(BatchItem.retry_at.is_(None), BatchItem.retry_at <= now),
            ~is_standing if paused else or_(~is_standing, standing_goes_on),
        )
        # First a try for each. What fits one episode can then settle another without a download more.
        .order_by(is_standing, _tries_so_far(), BatchItem.id)
    )


def _tries_so_far() -> ScalarSelect[int]:
    tried = select(func.count(Download.id)).where(Download.batch_item_id == BatchItem.id)
    return tried.correlate(BatchItem).scalar_subquery()


def _no_good(db: Session, item: BatchItem) -> set[tuple[str, str]]:
    """The results that were no subtitle for this video, or that the owner did not want to keep."""
    file, goes_on_trying = db.get_one(MediaFile, item.media_file_id), is_standing(db, item)
    # Nobody was asked about what a batch set aside before it was stopped, nor about all that SubMon tried
    # by itself.
    left_open = exists().where(
        *(BatchItem.id == Download.batch_item_id, BatchItem.id != item.id),
        or_(
            BatchItem.state.in_((ItemState.CANCELLED, ItemState.SKIPPED, ItemState.FAILED)),
            BatchItem.batch_id.in_(select(Batch.id).where(Batch.root_id.is_not(None))),
        ),
    )
    refused = or_(
        Download.error_code.in_(("discarded", "same_text", *UNUSABLE)),
        and_(Download.error_code == "another_tried", true() if goes_on_trying else ~left_open),
    )
    # It would be the first choice again at each later try.
    is_dead = and_(Download.state == DownloadState.FAILED, Download.error_code == "permanent")
    return {
        (provider, id)
        for provider, id in db.execute(
            select(Download.provider, Download.candidate_id).where(
                *(Download.media_file_id == file.id, Download.file_version == file.version),
                or_(
                    Download.state == DownloadState.UNDONE,
                    and_(Download.batch_item_id == item.id, Download.state == DownloadState.ASKING),
                    and_(Download.state == DownloadState.REFUSED, refused),
                    *([is_dead] if goes_on_trying else []),
                ),
            )
        )
    }


def others_tried(db: Session, items: Collection[int]) -> dict[int, int]:
    """How many subtitles were fetched and set aside for each of these gaps that had any."""
    rows = db.execute(
        select(Download.batch_item_id, func.count(Download.id))
        .where(among(Download.batch_item_id, items), Download.error_code == "another_tried")
        .group_by(Download.batch_item_id)
    )
    return {item: count for item, count in rows if item is not None}


def batch_of(db: Session, download_id: int) -> int | None:
    return db.scalar(select(BatchItem.batch_id).where(BatchItem.download_id == download_id))


def still_wanted(db: Session, row: Download, file: MediaFile) -> bool | None:
    """Whether the profile asks for the same as when a batch chose this download, and the video lacks it. None
    while that is being worked out."""
    item = db.get_one(BatchItem, row.batch_item_id)
    if wish_of(db, file, item.language).stored != row.wish:
        return False
    if is_standing(db, item) and not goes_on(db, item):
        return False
    return _is_open(db, item)


def is_replacement(db: Session, row: Download) -> bool:
    return _replaces(db, row) is not None


def replaced_by(db: Session, row: Download) -> TimingCheck | None:
    """The check of the subtitle whose place this download takes, if that is still there."""
    old = _replaces(db, row)
    return None if old is None else compared(db, row.media_file_id, old)


def _replaces(db: Session, row: Download) -> int | None:
    return db.scalar(select(BatchItem.replaces_id).where(BatchItem.id == row.batch_item_id))
