import hashlib
import logging
import os
import threading
from collections import OrderedDict
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import PurePosixPath
from time import monotonic
from typing import Any, Literal

from sqlalchemy import and_, or_, select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from submon.db.engine import lock_writes
from submon.db.models import (
    ACTIVE_DOWNLOADS,
    Actor,
    Download,
    DownloadState,
    Event,
    EventKind,
    LanguageFrom,
    MediaFile,
    Root,
    SubtitleFile,
    shown,
)
from submon.downloads import run
from submon.downloads.accounts import Asker, Refused, wait_after
from submon.downloads.automatic import Automatic
from submon.downloads.batches import (
    UNUSABLE,
    Batches,
    batch_of,
    gap_of,
    is_replacement,
    replaced_by,
    still_wanted,
    take_answered,
    try_another,
    was_tried,
)
from submon.downloads.checks import Checks, read_beside
from submon.downloads.older import Older
from submon.downloads.place import (
    Place,
    begin_undo,
    compare_timing,
    folder_problem,
    is_still_allowed,
    log_error,
    open_place,
    place_of,
    require_video,
    told,
    write_surely,
)
from submon.downloads.run import (
    ChangeProblem,
    Ended,
    Files,
    Heard,
    Outcome,
    event_detail,
    take_correction,
    told_of,
)
from submon.downloads.search import Found, Results
from submon.downloads.server_subtitles import ServerSubtitles
from submon.downloads.siblings import confirmed_by_another, confirmed_by_this
from submon.downloads.sites import Sites
from submon.downloads.standing import is_standing, scan_beside
from submon.language import MAX_BYTES, DetectionReason, LanguageResult
from submon.library.folders import exists
from submon.library.languages import resolve_language
from submon.library.scan import look_into, store_removal, store_subtitles
from submon.library.walk import Seen
from submon.names.tags import form_of, normalize
from submon.process import Cancelled
from submon.providers.base import FailureKind, ProviderFailure
from submon.sync.cues import CueError, moved_by
from submon.sync.service import SyncResult, Verdict
from submon.worker.checkers import CheckerFailed, Checkers
from submon.worker.schedule import read_settings

_log = logging.getLogger(__name__)

_FETCH_LIMIT = 60.0
_AFTER_ERROR = 10.0
_FOLDER_AWAY_LIMIT = timedelta(hours=24)
"""From the moment the owner asked. What was fetched is kept that long for a folder that is away."""
_TRY_AGAIN = 30.0
"""Seconds before SubMon looks again whether an interrupted change of a file can be finished."""
_MOST_HEARD = 64_000_000
"""Bytes, which is enough for a season. Its gaps are tried in turn, so that each video comes back later."""
_LONGEST_NAME = 255
"""Bytes, on the usual filesystems."""

type Question = Literal["other_language", "mixed_languages", "timing_unconfirmed", "language_unconfirmed"]
"""`language_unconfirmed`: only in a batch, where the text must say itself which language it is."""
type Answer = Literal["save", "save_corrected", "discard"]
"""`save_corrected`: with the correction that is likely but not confirmed."""
type Impossible = (
    Literal[
        "unknown_download",
        "nothing_asked",
        "cannot_be_moved",
        "nothing_suggested",
        "nothing_to_undo",
        "not_allowed",
        "folder_away",
    ]
    | ChangeProblem
)


class NotPossible(Exception):
    """What the owner asked for with a download."""

    def __init__(self, code: Impossible) -> None:
        super().__init__(code)
        self.code = code


class _Later(Exception):
    """A change of a file is still open, as when its disk went away, or something is still worked out."""


class Downloads:
    """Works off what the owner chose, one after the other, in a thread.

    What a download has reached is in the database, and so is what was fetched. After a crash it goes on
    from there, and nothing is fetched twice. Only the provider's handle of a result is in memory, so one that
    was not fetched yet ends then, and the owner searches again.
    """

    def __init__(
        self,
        sessions: sessionmaker[Session],
        sites: Sites,
        results: Results,
        files: Files,
        *,
        on_change: Callable[[], None] = lambda: None,
    ) -> None:
        """`on_change` is called after a file was saved or removed."""
        self._sessions = sessions
        self._sites = sites
        self._results = results
        self._files = files
        self._on_change = on_change
        self._stopping = threading.Event()
        self._wake = threading.Event()
        self._checkers = Checkers(self._stopping)
        self.checks = Checks(sessions, files, self._stopping, wake=self._wake.set, on_change=on_change)
        """Of subtitles that are there already. They wait for the downloads."""
        self.batches = Batches(
            *(sessions, sites, results, self._add, self._stopping),
            wake=self._wake.set,
        )
        """They wait for all that the owner asked for one by one."""
        self.automatic = Automatic(sessions, self.checks, self._stopping)
        self.older = Older(sessions, files, self._stopping)
        self.on_server = ServerSubtitles(
            *(sessions, self._checkers.detect, self._stopping),
            interrupt=self._wake,
            on_change=on_change,
        )
        """Nobody asked for these, so they wait for everything else."""
        self._found: dict[int, Found] = {}
        self._not_before: dict[int, float] = {}
        self._cancels: dict[int, threading.Event] = {}
        """Of the download that is worked on."""
        self._heard: OrderedDict[Seen, Heard] = OrderedDict()
        """Of the videos of batches, which can need several subtitles until one fits."""
        self._undoing = threading.Lock()
        """For the two counts, so that the end of an undo is stored once by whoever makes it."""
        self._undos_begun = 0
        self._undos_running = 0
        self._thread = threading.Thread(target=self._run, name="downloads", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self, timeout: float) -> None:
        """Ends a check. What is being fetched or saved is waited for."""
        self._stopping.set()
        for cancel in list(self._cancels.values()):
            cancel.set()
        self.checks.stop()
        self._wake.set()
        if self._thread.is_alive():
            self._thread.join(timeout)
        self._checkers.close_idle()

    def wake(self) -> None:
        """Something was changed that it may have waited for."""
        self._wake.set()

    def request(self, search_id: str, result_id: str) -> Download:
        """Gives the one there is when the same result was asked for and has not ended. Raises Refused."""
        found = self._results.take(search_id, result_id)
        candidate = found.candidate
        with self._sessions(expire_on_commit=False) as db:
            lock_writes(db)
            same = select(Download).where(
                Download.media_file_id == found.video.id,
                Download.file_version == found.video.version,
                Download.provider == candidate.provider,
                Download.candidate_id == candidate.id,
                Download.state.in_(ACTIVE_DOWNLOADS),
            )
            if row := db.scalars(same).first():
                return row
            if db.get(MediaFile, found.video.id) is None:
                raise Refused("unknown_file", "This file does not exist.")
            row = self._add(db, found)
            db.commit()
        self._wake.set()
        return row

    def _add(self, db: Session, found: Found) -> Download:
        candidate = found.candidate
        row = Download(
            media_file_id=found.video.id,
            file_version=found.video.version,
            # A tag that SubMon does not know must not get into a name.
            language=found.language if normalize(found.language) == found.language else found.wanted,
            form=form_of(
                None, forced=bool(candidate.forced), hearing_impaired=bool(candidate.hearing_impaired)
            ),
            provider=candidate.provider,
            candidate_id=candidate.id,
            candidate={
                "release": found.release,
                "machine_translated": candidate.machine_translated,
                "same_file": candidate.same_file,
            },
            asked_at=datetime.now(UTC),
            retry_at=_in(wait) if (wait := self._sites.wait_for_download(candidate.provider)) else None,
        )
        db.add(row)
        db.flush()
        # Before the commit, or the thread could find the row without it.
        self._found[row.id] = found
        return row

    def answer(self, id: int, answer: Answer, shift: float = 0.0) -> Download:
        """Raises NotPossible. What waits for the provider or for a folder can be discarded too.

        `shift`: seconds by which the owner moved the text that is saved."""
        with self._sessions(expire_on_commit=False) as db:
            lock_writes(db)
            row = _get(db, id)
            if not (can_discard(row) if answer == "discard" else row.state is DownloadState.ASKING):
                raise NotPossible("nothing_asked")
            if answer == "save_corrected":
                if row.corrected is None or row.sync is None:
                    raise NotPossible("nothing_suggested")
                take_correction(row)
            elif answer == "save":
                row.state, row.corrected = DownloadState.SAVING, None
            else:
                _end(row, DownloadState.REFUSED, "discarded")
            if answer != "discard":
                if shift:
                    try:
                        row.content = moved_by(row.content or b"", shift)
                    except CueError:
                        raise NotPossible("cannot_be_moved") from None
                    row.sync = (row.sync or {}) | {"moved": shift}
                take_answered(db, row)
            db.commit()
        if answer == "discard" and (cancel := self._cancels.get(id)):
            cancel.set()
        self._wake.set()
        return row

    def text(self, id: int) -> tuple[bytes, bytes | None]:
        """What the owner is asked about, and the same with its likely correction. Raises NotPossible."""
        with self._sessions() as db:
            row = _get(db, id)
            if row.state is not DownloadState.ASKING or row.content is None:
                raise NotPossible("nothing_asked")
            return row.content, row.corrected

    def undo(self, id: int) -> Download:
        """Removes the file that was saved. Raises NotPossible. It may wait for a disk."""
        with self._undoing:
            self._undos_begun += 1
            self._undos_running += 1
        try:
            return self._undo(id)
        finally:
            with self._undoing:
                self._undos_running -= 1

    def _undo(self, id: int) -> Download:
        root_id, folder, allowed, operation = begin_undo(
            self._sessions, self._stopping, lambda db: _to_undo(db, id), NotPossible
        )
        problem = self._files.undo(root_id, folder, allowed, operation)
        if problem and (outcome := self._files.outcome(root_id, operation)) != "undone":
            if outcome != "open":
                self._store(id, undoing=False)
            raise NotPossible(told(problem))
        self._note_undone(id)
        self._on_change()
        with self._sessions() as db:
            return _get(db, id)

    def work_off(self) -> None:
        """Does all that waits. For tests, which have no thread."""
        self._wake.clear()
        while self._step() or self.checks.step() or self.batches.step() or self._step_by_itself():
            self._wake.clear()
        self._tidy()

    def _step_by_itself(self) -> bool:
        """What nobody asked for. New videos go before those that were there before."""
        return (
            self.automatic.step()
            or self.on_server.step()
            or self.batches.step(older=True)
            or self.older.step()
        )

    def recover(self) -> None:
        """What was interrupted when SubMon last ended. Before the first step."""
        with self._sessions.begin() as db:
            lock_writes(db)
            self.batches.recover(db)
            lost = DownloadState.WAITING, DownloadState.FETCHING
            for row in db.scalars(select(Download).where(Download.state.in_(lost))):
                if row.id not in self._found:
                    # Whether the provider counted one that was being fetched is not known.
                    _end(row, DownloadState.FAILED, "interrupted")
        self._settle_undos()
        self.checks.recover()

    def _tidy(self) -> None:
        self._settle_undos()
        self.checks.settle()
        self._forget_handles()
        self._heard.clear()

    def _forget_handles(self) -> None:
        """Of downloads that have ended or whose row is gone, as with its library folder."""
        if not self._found:
            return
        with self._sessions.begin() as db:
            # `request` adds a handle under the same lock, before others can see its row.
            lock_writes(db)
            waiting = select(Download.id).where(Download.state == DownloadState.WAITING)
            for id in self._found.keys() - set(db.scalars(waiting)):
                del self._found[id]

    def _settle_undos(self) -> None:
        """Stores how an undo ended that was cut off, or that a disk which was away held up."""
        with self._undoing:
            if self._undos_running:
                return
            begun = self._undos_begun
        with self._sessions() as db:
            undoing = [
                (row.id, row.operation_id, db.get_one(MediaFile, row.media_file_id).root_id)
                for row in db.scalars(select(Download).where(Download.undoing))
            ]
        for id, operation, root_id in undoing:
            outcome = self._files.outcome(root_id, operation or "")
            with self._undoing:
                if self._undos_begun != begun:
                    return
                if outcome == "undone":
                    self._note_undone(id)
                    self._on_change()
                elif outcome != "open":
                    self._store(id, undoing=False)

    def _run(self) -> None:
        recovered = False
        while not self._stopping.is_set():
            self._wake.clear()
            if self._stopping.is_set():
                break
            try:
                if not recovered:
                    self.recover()
                    recovered = True
                if self._step() or self.checks.step() or self.batches.step():
                    continue
                # Before what can go on for days in a large library.
                self._tidy()
                if self._step_by_itself():
                    continue
                pause = self.batches.seconds_until_next(_TRY_AGAIN)
            except Exception as error:
                if isinstance(error, OperationalError | CheckerFailed):
                    _log.warning("A download is tried again later: %s", type(error).__name__)
                else:
                    log_error("The downloads failed", error)
                self._stopping.wait(_AFTER_ERROR)
            else:
                self._checkers.close_idle()
                self._wake.wait(pause)

    def _step(self) -> bool:
        """Takes one download as far as it goes. False when there is none."""
        now = monotonic()
        held = [id for id, until in self._not_before.items() if until > now]
        may_fetch = and_(
            Download.state == DownloadState.WAITING, Download.provider.not_in(self._sites.busy())
        )
        goes_on = Download.state.in_((DownloadState.SAVING, DownloadState.CHECKING))
        with self._sessions() as db:
            waiting = select(Download.id).where(or_(goes_on, may_fetch), Download.id.not_in(held))
            id = db.scalar(waiting.order_by(Download.id).limit(1))
        if id is None or self._stopping.is_set():
            return False
        self._not_before.pop(id, None)
        # Before its state is read, so that whoever discards it from then on finds this.
        self._cancels[id] = threading.Event()
        try:
            self._advance(id)
        except Cancelled:
            return not self._stopping.is_set()
        except _Later:
            self._not_before[id] = monotonic() + _TRY_AGAIN
        except Ended as ended:
            if ended.code == "folder_away" and self._may_wait(id):
                self._not_before[id] = monotonic() + _TRY_AGAIN
            else:
                self._end(id, ended)
        except NotPossible:
            _log.info("Download %d was discarded, or its library folder was removed", id)
        except OperationalError, CheckerFailed:
            raise
        except Exception as error:
            log_error(f"Download {id} failed", error)
            self._end(id, Ended("unexpected", failed=True))
        finally:
            del self._cancels[id]
        return True

    def _advance(self, id: int) -> None:
        steps = {
            DownloadState.WAITING: self._fetch,
            DownloadState.CHECKING: self._check,
            DownloadState.SAVING: self._save,
        }
        while not self._stopping.is_set():
            with self._sessions() as db:
                state = db.scalar(select(Download.state).where(Download.id == id))
            if state not in steps:
                break
            steps[state](id)

    def _fetch(self, id: int) -> None:
        found = self._found.get(id)
        if found is None:
            raise Ended("interrupted", failed=True)
        row, place = self._read(id)
        require_video(self._sessions, place)
        # The ending is known only later, but it is nearly always this one.
        target, _ = self._target(place, row, "srt")
        self._require_as_compared(row)
        if problem := self._files.why_not_savable(place.root_id, place.folder, place.allowed, target):
            raise Ended(told(problem))
        self._found.pop(id, None)
        if not self._store(id, when=DownloadState.WAITING, state=DownloadState.FETCHING, retry_at=None):
            return
        try:
            content = self._sites.fetch(found.candidate, within=_FETCH_LIMIT, asker=self._asker_of(id))
        except Refused as refused:
            raise Ended(refused.code, failed=True) from None
        except ProviderFailure as failure:
            retry_at = None
            if failure.kind is FailureKind.RATE_LIMIT:
                retry_at = _in(wait_after(failure))
                others = update(Download).where(
                    Download.state == DownloadState.WAITING, Download.provider == row.provider
                )
                write_surely(
                    self._sessions, self._stopping, lambda db: db.execute(others.values(retry_at=retry_at))
                )
            raise Ended(failure.kind.value, failed=True, retry_at=retry_at) from None
        except OperationalError as error:
            # The provider's handle is used up, so this one cannot be tried again.
            log_error(f"Download {id} could not use the stored account", error)
            raise Ended("unexpected", failed=True) from None
        if len(content) > MAX_BYTES:
            raise Ended("too_large")
        self._store(id, state=DownloadState.CHECKING, content=content)

    def _check(self, id: int) -> None:
        row, place = self._read(id)
        with self._sessions() as db:
            is_automatic = batch_of(db, id) is not None
        content = row.content or b""
        if is_automatic and self._go_on_after_same(id):
            return
        ending = run.read_subtitle(content).kind
        require_video(self._sessions, place)
        detected = self._checkers.detect(content)
        if detected.reason is DetectionReason.UNREADABLE:
            raise Ended("not_subtitle")

        timing = (
            compare_timing(
                *(self._sessions, place, content, ending),
                cancel=self._cancels[id],
                heard=self._heard_of(place) if is_automatic else None,
            )
            if is_automatic or self._wants_timing(row)
            else None
        )
        self._forget_heard()
        question = _question(row.language, detected, timing, must_be_sure=is_automatic)
        likely = timing.suggestion if timing else None
        values = {
            "error_code": None,
            "state": DownloadState.ASKING if question else DownloadState.SAVING,
            "question": question,
            "ending": ending,
            "content": (timing and timing.content) or content,
            "detected": {name: getattr(detected, name) for name in _DETECTED},
            "corrected": likely.content if likely else None,
            "sync": told_of(timing),
        }

        def store(db: Session) -> None:
            lock_writes(db)
            change = update(Download).where(Download.id == id, Download.state == DownloadState.CHECKING)
            if db.scalar(change.values(**values).returning(Download.id)) is None or not is_automatic:
                return
            now, gap = _get(db, id), gap_of(db, id)
            can_vouch = question == "timing_unconfirmed" and not is_replacement(db, now)
            if likely and can_vouch and confirmed_by_another(db, now):
                take_correction(now, like_another=True)
            elif gap and (_another_may_be_better(question, timing) or (question and is_standing(db, gap))):
                now.state, now.error_code = DownloadState.REFUSED, "another_tried"
                now.ended_at = datetime.now(UTC)
                db.flush()
                try_another(db, gap)

        write_surely(self._sessions, self._stopping, store)
        if timing and timing.verdict is Verdict.CORRECTED:
            self._settle_others(id)

    def _asker_of(self, id: int) -> Asker:
        with self._sessions() as db:
            gap = gap_of(db, id)
            if gap is None:
                return "owner"
            return "automation" if is_standing(db, gap) else "batch"

    def _go_on_after_same(self, id: int) -> bool:
        """Whether its gap tried the same text already, from another site. That answer stands."""
        same = False

        def end(db: Session) -> None:
            nonlocal same
            lock_writes(db)
            row, gap = _get(db, id), gap_of(db, id)
            same = row.state is DownloadState.CHECKING and gap is not None and was_tried(db, gap, row)
            if same and gap:
                _end(row, DownloadState.REFUSED, "same_text")
                db.flush()
                try_another(db, gap)

        write_surely(self._sessions, self._stopping, end)
        return same

    def leave(self, site: str) -> None:
        """The owner switched the site off. What was to be fetched there goes back to its gap, or ends."""
        with self._sessions.begin() as db:
            lock_writes(db)
            waiting = select(Download).where(
                Download.state == DownloadState.WAITING, Download.provider == site
            )
            for row in db.scalars(waiting).all():
                self._found.pop(row.id, None)
                if gap_of(db, row.id):
                    db.delete(row)
                else:
                    _end(row, DownloadState.FAILED, "no_account")
        self.batches.go_on()

    def _heard_of(self, place: Place) -> Heard:
        heard = self._heard.setdefault(place.seen, {})
        self._heard.move_to_end(place.seen)
        return heard

    def _forget_heard(self) -> None:
        """The oldest, but never the last one. And the last one if nothing was heard."""
        if self._heard and not _size_of(next(reversed(self._heard.values()))):
            self._heard.popitem()
        while len(self._heard) > 1 and sum(map(_size_of, self._heard.values())) > _MOST_HEARD:
            self._heard.popitem(last=False)

    def _settle_others(self, id: int) -> None:
        """Saves what the batches asked the owner about, when this one confirms the same correction."""

        def settle(db: Session) -> None:
            lock_writes(db)
            for other in confirmed_by_this(db, _get(db, id)):
                if other.corrected is None or other.sync is None or batch_of(db, other.id) is None:
                    continue
                take_correction(other, like_another=True)

        write_surely(self._sessions, self._stopping, settle)

    def _wants_timing(self, row: Download) -> bool:
        with self._sessions() as db:
            wanted = read_settings(db).timing_check
        return wanted == "always" or (wanted == "unless_exact_file" and not row.candidate.get("same_file"))

    def _save(self, id: int) -> None:
        with self._sessions() as db:
            row = _get(db, id)
            root_id = db.get_one(MediaFile, row.media_file_id).root_id
        if row.operation_id and self._is_saved(id, root_id, row.operation_id):
            return
        row, place = self._read(id)
        require_video(self._sessions, place)
        target, before = self._target(place, row, row.ending or "srt")
        reserved: list[str] = []

        def reserve(operation: str) -> None:
            def note(db: Session) -> None:
                lock_writes(db)
                now, file, root = _rows(db, id)
                if now.state is not DownloadState.SAVING:
                    raise NotPossible("nothing_asked")
                if not is_still_allowed(root, place.folder, place.allowed):
                    raise Ended("not_allowed")
                # An answer of the owner is a choice, as for a download by hand.
                if now.question is None and batch_of(db, id) is not None:
                    _require_wanted(db, now, file)
                now.operation_id, now.saved_path = operation, str(target)
                now.replaced = before is not None

            write_surely(self._sessions, self._stopping, note)
            reserved.append(operation)

        where = place.root_id, place.folder, place.allowed, target, row.content or b""
        problem = (
            self._files.replace(*where, before, reserve) if before else self._files.save(*where, reserve)
        )
        if reserved and self._is_saved(id, root_id, reserved[0]):
            return
        if problem == "folder_not_writable":
            # It may have gone away just now, which is worth waiting for.
            require_video(self._sessions, place)
        if problem:
            raise Ended(told(problem))
        raise Ended("unexpected", failed=True)

    def _is_saved(self, id: int, root_id: int, operation: str) -> bool:
        """Says what the files show, which also holds after a crash. False: nothing was saved, and the
        operation is forgotten."""
        outcome: Outcome = self._files.outcome(root_id, operation)
        if outcome == "open":
            raise _Later
        if outcome == "given_up":
            raise Ended("unfinished_changes", failed=True)
        if outcome == "saved":
            try:
                self._note_saved(id)
            except OperationalError:
                raise
            except Exception as error:
                # It must not end as failed: the file is there, and the owner must be able to undo it.
                log_error(f"What download {id} saved could not be recorded", error)
                raise _Later from None
            return True
        self._store(id, when=DownloadState.SAVING, operation_id=None)
        return False

    def _note_saved(self, id: int) -> None:
        with self._sessions() as db:
            row = _get(db, id)
            root = db.get_one(Root, db.get_one(MediaFile, row.media_file_id).root_id)
            path = PurePosixPath(row.saved_path or "")
        # As the next scan would, so that nobody has to wait for that.
        listed = look_into(root, path.parent)
        with self._sessions.begin() as db:
            lock_writes(db)
            row = _get(db, id)
            if row.state is not DownloadState.SAVING:
                return
            about = {"language": row.language, **event_detail(row.sync), "confirmed": row.question}
            gap = gap_of(db, id)
            is_own = row.question is None and gap is not None and is_standing(db, gap)
            actor = Actor.SCHEDULE if is_own else Actor.OWNER
            about |= {"batch": batch_of(db, id), "replaced": row.replaced}
            db.add(_event(row, EventKind.SUBTITLE_SAVED, about, actor))
            _end(row, DownloadState.SAVED)
            root = db.get_one(Root, root.id)
            store_subtitles(db, root, listed, told=os.fsencode(path))
        self._on_change()

    def _note_undone(self, id: int) -> None:
        with self._sessions() as db:
            row = _get(db, id)
            root = db.get_one(Root, db.get_one(MediaFile, row.media_file_id).root_id)
            path = PurePosixPath(row.saved_path or "")
        listed = look_into(root, path.parent)
        with self._sessions.begin() as db:
            lock_writes(db)
            row = _get(db, id)
            if row.state is not DownloadState.SAVED:
                return
            db.add(_event(row, EventKind.SUBTITLE_UNDONE, {"language": row.language}))
            row.state, row.undoing = DownloadState.UNDONE, False
            root_id = db.get_one(MediaFile, row.media_file_id).root_id
            if any(file.name == path.name for file in listed.files):
                # The one that was there before is back.
                store_subtitles(db, db.get_one(Root, root_id), listed, told=os.fsencode(path))
            else:
                store_removal(db, root_id, os.fsencode(path))

    def _read(self, id: int) -> tuple[Download, Place]:
        """The download and where it goes, if that is still as it was when the owner searched."""
        with self._sessions() as db:
            row, file, root = _rows(db, id)
            db.refresh(row, ["content"])
        return row, place_of(root, file, open_place(root))

    def _target(
        self, place: Place, row: Download, ending: str
    ) -> tuple[PurePosixPath, tuple[int, str] | None]:
        """Where it goes, with the size and the SHA-256 of what it takes the place of."""
        with self._sessions() as db:
            if row.question is None and (gap := gap_of(db, row.id)) and is_standing(db, gap):
                _require_wanted(db, row, db.get_one(MediaFile, row.media_file_id))
            check = replaced_by(db, row)
            if check and check.size is not None and check.sha256 is not None:
                old = PurePosixPath(os.fsdecode(db.get_one(SubtitleFile, check.subtitle_file_id).raw_path))
                if old.suffix.lower() == f".{ending}":
                    return old, (check.size, check.sha256)
        return self._free_name(place, row, ending), None

    def _require_as_compared(self, row: Download) -> None:
        """Or the file service would refuse to replace it, after a download was used up."""
        with self._sessions() as db:
            check = replaced_by(db, row)
            if check is None:
                return
            subtitle = db.get_one(SubtitleFile, check.subtitle_file_id)
            root = db.get_one(Root, db.get_one(MediaFile, row.media_file_id).root_id)
        try:
            content = read_beside(root, subtitle)
        except Ended:
            raise Ended("changed_since") from None
        if hashlib.sha256(content).hexdigest() != check.sha256:
            raise Ended("changed_since")

    def _free_name(self, place: Place, row: Download, ending: str) -> PurePosixPath:
        target = place.named(row.language, row.form, ending)
        if len(os.fsencode(target.name)) > _LONGEST_NAME:
            raise Ended("name_too_long")
        # Only a first look: the file service refuses a taken name at the moment it saves.
        if exists(place.allowed / target):
            raise Ended("name_taken")
        return target

    def _may_wait(self, id: int) -> bool:
        """What was fetched must not be lost because a folder is away for a while."""
        fetched = Download.state.in_((DownloadState.CHECKING, DownloadState.SAVING))
        recent = Download.asked_at > datetime.now(UTC) - _FOLDER_AWAY_LIMIT
        wait = update(Download).where(Download.id == id, fetched, recent).values(error_code="folder_away")
        return (
            write_surely(self._sessions, self._stopping, lambda db: db.scalar(wait.returning(Download.id)))
            is not None
        )

    def _store(self, id: int, *, when: DownloadState | None = None, **values: Any) -> bool:
        """With `when`, only while it is still in that state: the owner can discard it at any time."""
        change = update(Download).where(Download.id == id).values(**values).returning(Download.id)
        if when:
            change = change.where(Download.state == when)
        return write_surely(self._sessions, self._stopping, lambda db: db.scalar(change)) is not None

    def _end(self, id: int, ended: Ended) -> None:
        def end(db: Session) -> None:
            lock_writes(db)
            row = db.get(Download, id)
            if row and row.state in ACTIVE_DOWNLOADS:
                state = DownloadState.FAILED if ended.failed else DownloadState.REFUSED
                _end(row, state, ended.code, ended.retry_at)
                if ended.code in UNUSABLE and (gap := gap_of(db, id)):
                    try_another(db, gap)
                if ended.code == "transient":
                    self.batches.go_on_elsewhere(db, row)
                if ended.code == "changed_since":
                    scan_beside(db, db.get_one(MediaFile, row.media_file_id))

        write_surely(self._sessions, self._stopping, end)


def _size_of(heard: Heard) -> int:
    return sum(each.speech.nbytes for each in heard.values() if each.speech is not None)


def _require_wanted(db: Session, row: Download, file: MediaFile) -> None:
    is_wanted = still_wanted(db, row, file)
    if is_wanted is None:
        raise _Later
    if not is_wanted:
        raise Ended("not_wanted")


def _another_may_be_better(question: Question | None, timing: SyncResult | None) -> bool:
    """Not when the video cannot be compared with, as no other subtitle would be confirmed either."""
    if question and timing and timing.bad_subtitle:
        return True
    if question == "timing_unconfirmed":
        return timing is not None and timing.confidence is not None
    return question in ("other_language", "mixed_languages")


_DETECTED = ("language", "reason", "confidence", "runner_up")


def can_discard(row: Download) -> bool:
    """Not while it is being fetched, nor once the change of a file has begun."""
    if row.state is DownloadState.SAVING:
        return row.operation_id is None
    return row.state in (DownloadState.WAITING, DownloadState.CHECKING, DownloadState.ASKING)


def _get(db: Session, id: int) -> Download:
    row = db.get(Download, id)
    if row is None:
        raise NotPossible("unknown_download")
    return row


def _rows(db: Session, id: int) -> tuple[Download, MediaFile, Root]:
    """Raises Ended when the video is another one than the owner searched for, or its folder is not open."""
    row = _get(db, id)
    file = db.get_one(MediaFile, row.media_file_id)
    root = db.get_one(Root, file.root_id)
    if problem := folder_problem(root):
        raise Ended(problem)
    if file.missing_since is not None or file.version != row.file_version:
        raise Ended("video_changed")
    return row, file, root


def _to_undo(db: Session, id: int) -> tuple[Download, Root]:
    row = _get(db, id)
    if row.state is not DownloadState.SAVED or row.operation_id is None:
        raise NotPossible("nothing_to_undo")
    root = db.get_one(Root, db.get_one(MediaFile, row.media_file_id).root_id)
    if refusal := folder_problem(root):
        raise NotPossible(refusal)
    return row, root


def _in(seconds: float) -> datetime:
    return datetime.now(UTC) + timedelta(seconds=seconds)


def _end(
    row: Download, state: DownloadState, error: str | None = None, retry_at: datetime | None = None
) -> None:
    row.state, row.error_code, row.retry_at = state, error, retry_at
    row.content = row.corrected = None
    row.ended_at = datetime.now(UTC)


def _event(row: Download, kind: EventKind, about: dict[str, Any], actor: Actor = Actor.OWNER) -> Event:
    path = shown(os.fsencode(row.saved_path or ""))
    return Event(
        at=datetime.now(UTC),
        kind=kind,
        actor=actor,
        media_file_id=row.media_file_id,
        detail={"type": "subtitle", "path": path} | {key: value for key, value in about.items() if value},
    )


def _question(
    language: str, detected: LanguageResult, timing: SyncResult | None, *, must_be_sure: bool
) -> Question | None:
    """The language first, as the more serious one. The owner is asked once, and sees both.

    `must_be_sure`: nobody has looked at it, so that it is not enough that nothing speaks against it."""
    resolved = resolve_language(language, detected)
    if resolved.needs_review:
        return "mixed_languages" if resolved.reason == DetectionReason.MIXED else "other_language"
    if must_be_sure and resolved.source is not LanguageFrom.BOTH:
        return "language_unconfirmed"
    if timing is None:
        return "timing_unconfirmed" if must_be_sure else None
    return "timing_unconfirmed" if timing.verdict is Verdict.REFUSED else None
