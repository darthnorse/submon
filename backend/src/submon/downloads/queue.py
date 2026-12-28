import logging
import os
import threading
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath
from time import monotonic
from typing import Any, Literal

from sqlalchemy import select, update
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
    Health,
    MediaFile,
    Root,
    shown,
)
from submon.downloads import run
from submon.downloads.accounts import Accounts, Refused, wait_after
from submon.downloads.run import Ended, Files, Outcome, UndoProblem
from submon.downloads.search import Found, Results
from submon.kinds import Form
from submon.language import MAX_BYTES, DetectionReason, LanguageResult
from submon.library.folders import exists
from submon.library.languages import resolve_language
from submon.library.roots import health_of, known_files
from submon.library.scan import look_into, store_removal, store_subtitles
from submon.library.tracks import path_in
from submon.library.walk import NotAsSeen, Seen
from submon.names.subtitle import suggest_name
from submon.names.tags import form_of, normalize
from submon.process import Cancelled
from submon.providers.base import FailureKind, ProviderFailure
from submon.sync.service import TOO_FEW_LINES, SyncResult, Verdict, time_limit
from submon.worker.checkers import CheckerFailed, Checkers
from submon.worker.schedule import read_settings

_log = logging.getLogger(__name__)

_FETCH_LIMIT = 60.0
_AFTER_ERROR = 10.0
_FOLDER_AWAY_LIMIT = timedelta(hours=24)
"""From the moment the owner asked. What was fetched is kept that long for a folder that is away."""
_TRY_AGAIN = 30.0
"""Seconds before SubMon looks again whether an interrupted change of a file can be finished."""
_WRITE_AGAIN = 1.0
_LONGEST_NAME = 255
"""Bytes, on the usual filesystems."""

type Question = Literal["other_language", "mixed_languages", "timing_unconfirmed"]
type Answer = Literal["save", "save_corrected", "discard"]
"""`save_corrected`: with the correction that is likely but not confirmed."""
type Impossible = (
    Literal[
        "unknown_download",
        "nothing_asked",
        "nothing_suggested",
        "nothing_to_undo",
        "not_allowed",
        "folder_away",
    ]
    | UndoProblem
)


class NotPossible(Exception):
    """What the owner asked for with a download."""

    def __init__(self, code: Impossible) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class _Place:
    """Where a subtitle goes. Every look and change is where the folder led when that was allowed."""

    root_id: int
    folder: Path
    allowed: Path
    video: PurePosixPath
    seen: Seen

    def named(self, language: str, form: Form, ending: str) -> PurePosixPath:
        return self.video.with_name(suggest_name(self.video.name, language, form, f".{ending}"))


class _Later(Exception):
    """A change of a file is still open, as when its disk went away."""


class Downloads:
    """Works off what the owner chose, one after the other, in a thread.

    What a download has reached is in the database, and so is what was fetched. After a crash it goes on
    from there, and nothing is fetched twice. Only the provider's handle of a result is in memory, so one that
    was not fetched yet ends then, and the owner searches again.
    """

    def __init__(
        self,
        sessions: sessionmaker[Session],
        accounts: Accounts,
        results: Results,
        files: Files,
        *,
        on_change: Callable[[], None] = lambda: None,
    ) -> None:
        """`on_change` is called after a file was saved or removed."""
        self._sessions = sessions
        self._accounts = accounts
        self._results = results
        self._files = files
        self._on_change = on_change
        self._stopping = threading.Event()
        self._wake = threading.Event()
        self._checkers = Checkers(self._stopping)
        self._found: dict[int, Found] = {}
        self._not_before: dict[int, float] = {}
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
        self._wake.set()
        if self._thread.is_alive():
            self._thread.join(timeout)
        self._checkers.close_idle()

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
                retry_at=_in(wait) if (wait := self._accounts.wait_for_download()) else None,
            )
            db.add(row)
            db.flush()
            # Before the commit, or the thread could find the row without it.
            self._found[row.id] = found
            db.commit()
        self._wake.set()
        return row

    def answer(self, id: int, answer: Answer) -> Download:
        """Raises NotPossible. What waits for the provider or for a folder can be discarded too."""
        with self._sessions(expire_on_commit=False) as db:
            lock_writes(db)
            row = _get(db, id)
            if not (can_discard(row) if answer == "discard" else row.state is DownloadState.ASKING):
                raise NotPossible("nothing_asked")
            if answer == "save_corrected":
                if row.corrected is None or row.sync is None:
                    raise NotPossible("nothing_suggested")
                row.content = row.corrected
                row.sync = row.sync | {"suggestion": row.sync["suggestion"] | {"is_used": True}}
            if answer != "discard":
                row.state, row.corrected = DownloadState.SAVING, None
            else:
                _end(row, DownloadState.REFUSED, "discarded")
            db.commit()
        self._wake.set()
        return row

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
        with self._sessions() as db:
            row = _get(db, id)
            if row.state is not DownloadState.SAVED or row.operation_id is None:
                raise NotPossible("nothing_to_undo")
            root = db.get_one(Root, db.get_one(MediaFile, row.media_file_id).root_id)
            if refusal := _folder_problem(root):
                raise NotPossible(refusal)
            operation, known = row.operation_id, known_files(db, root)
        place = _open_place(root)
        if health_of(place, lambda: known)[0] is not Health.OK:
            raise NotPossible("folder_away")
        self._store(id, undoing=True)
        folder, allowed = (Path(os.fsdecode(path)) for path in (root.raw_path, place))
        problem = self._files.undo(root.id, folder, allowed, operation)
        if problem and (outcome := self._files.outcome(root.id, operation)) != "undone":
            if outcome != "open":
                self._store(id, undoing=False)
            raise NotPossible(_told(problem))
        self._note_undone(id)
        self._on_change()
        with self._sessions() as db:
            return _get(db, id)

    def work_off(self) -> None:
        """Does all that waits. For tests, which have no thread."""
        while self._step():
            pass
        self._tidy()

    def recover(self) -> None:
        """What was interrupted when SubMon last ended. Before the first step."""
        with self._sessions.begin() as db:
            lock_writes(db)
            lost = DownloadState.WAITING, DownloadState.FETCHING
            for row in db.scalars(select(Download).where(Download.state.in_(lost))):
                if row.id not in self._found:
                    # Whether the provider counted one that was being fetched is not known.
                    _end(row, DownloadState.FAILED, "interrupted")
        self._settle_undos()

    def _tidy(self) -> None:
        self._settle_undos()
        self._forget_handles()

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
                if self._step():
                    continue
                self._tidy()
            except Exception as error:
                if isinstance(error, OperationalError | CheckerFailed):
                    _log.warning("A download is tried again later: %s", type(error).__name__)
                else:
                    _log_error("The downloads failed", error)
                self._stopping.wait(_AFTER_ERROR)
            else:
                self._checkers.close_idle()
                self._wake.wait(_TRY_AGAIN)

    def _step(self) -> bool:
        """Takes one download as far as it goes. False when there is none."""
        now = monotonic()
        held = [id for id, until in self._not_before.items() if until > now]
        ready = [DownloadState.SAVING, DownloadState.CHECKING]
        if not self._accounts.wait_for_download():
            ready.append(DownloadState.WAITING)
        with self._sessions() as db:
            waiting = select(Download.id).where(Download.state.in_(ready), Download.id.not_in(held))
            id = db.scalar(waiting.order_by(Download.id).limit(1))
        if id is None or self._stopping.is_set():
            return False
        self._not_before.pop(id, None)
        try:
            self._advance(id)
        except Cancelled:
            return False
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
            _log_error(f"Download {id} failed", error)
            self._end(id, Ended("unexpected", failed=True))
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
        self._require_video(place)
        # The ending is known only later, but it is nearly always this one.
        target = self._free_name(place, row, "srt")
        if problem := self._files.why_not_savable(place.root_id, place.folder, place.allowed, target):
            raise Ended(_told(problem))
        self._found.pop(id, None)
        if not self._store(id, when=DownloadState.WAITING, state=DownloadState.FETCHING, retry_at=None):
            return
        try:
            content = self._accounts.fetch(found.candidate, within=_FETCH_LIMIT)
        except Refused as refused:
            raise Ended(refused.code, failed=True) from None
        except ProviderFailure as failure:
            retry_at = None
            if failure.kind is FailureKind.RATE_LIMIT:
                retry_at = _in(wait_after(failure))
                others = update(Download).where(Download.state == DownloadState.WAITING)
                self._write(lambda db: db.execute(others.values(retry_at=retry_at)))
            raise Ended(failure.kind.value, failed=True, retry_at=retry_at) from None
        except OperationalError as error:
            # The provider's handle is used up, so this one cannot be tried again.
            _log_error(f"Download {id} could not use the stored account", error)
            raise Ended("unexpected", failed=True) from None
        if len(content) > MAX_BYTES:
            raise Ended("too_large")
        self._store(id, state=DownloadState.CHECKING, content=content)

    def _check(self, id: int) -> None:
        row, place = self._read(id)
        content = row.content or b""
        ending = run.read_subtitle(content).kind
        self._require_video(place)
        detected = self._checkers.detect(content)
        if detected.reason is DetectionReason.UNREADABLE:
            raise Ended("not_subtitle")

        timing = self._compare(place, content, ending) if self._wants_timing(row) else None
        question = _question(row.language, detected, timing)
        self._store(
            id,
            when=DownloadState.CHECKING,
            error_code=None,
            state=DownloadState.ASKING if question else DownloadState.SAVING,
            question=question,
            ending=ending,
            content=(timing and timing.content) or content,
            detected={name: getattr(detected, name) for name in _DETECTED},
            corrected=timing.suggestion.content if timing and timing.suggestion else None,
            sync=_told_of(timing),
        )

    def _wants_timing(self, row: Download) -> bool:
        with self._sessions() as db:
            wanted = read_settings(db).timing_check
        return wanted == "always" or (wanted == "unless_exact_file" and not row.candidate.get("same_file"))

    def _compare(self, place: _Place, content: bytes, ending: str) -> SyncResult:
        # Two texts in the video and its sound are a pass over the file each.
        limit = 3 * time_limit(place.seen.size)

        def compare(video: Path) -> SyncResult:
            return run.check_timing(video, content, ending, cancel=self._stopping, limit=limit)

        try:
            return place.seen.read(compare)
        except NotAsSeen:
            self._require_video(place)
            raise Ended("video_changed") from None

    def _save(self, id: int) -> None:
        with self._sessions() as db:
            row = _get(db, id)
            root_id = db.get_one(MediaFile, row.media_file_id).root_id
        if row.operation_id and self._is_saved(id, root_id, row.operation_id):
            return
        row, place = self._read(id)
        self._require_video(place)
        target = self._free_name(place, row, row.ending or "srt")
        reserved: list[str] = []

        def reserve(operation: str) -> None:
            def note(db: Session) -> None:
                lock_writes(db)
                now, _, root = _rows(db, id)
                if now.state is not DownloadState.SAVING:
                    raise NotPossible("nothing_asked")
                checked = os.fsencode(place.folder), os.fsencode(place.allowed)
                if (root.raw_path, root.allowed_place) != checked:
                    raise Ended("not_allowed")
                now.operation_id, now.saved_path = operation, str(target)

            self._write(note)
            reserved.append(operation)

        problem = self._files.save(
            place.root_id, place.folder, place.allowed, target, row.content or b"", reserve
        )
        if reserved and self._is_saved(id, root_id, reserved[0]):
            return
        if problem == "folder_not_writable":
            # It may have gone away just now, which is worth waiting for.
            self._require_video(place)
        if problem:
            raise Ended(_told(problem))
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
                _log_error(f"What download {id} saved could not be recorded", error)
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
            timing = row.sync or {}
            about = {
                "language": row.language,
                "timing": timing.get("verdict"),
                "compared_with": timing.get("reference"),
                **{name: timing.get(name) for name in ("offset", "scale", "suggestion", "too_few_lines")},
                "confirmed": row.question,
            }
            db.add(_event(row, EventKind.SUBTITLE_SAVED, about))
            _end(row, DownloadState.SAVED)
            root = db.get_one(Root, root.id)
            store_subtitles(db, root, listed, told=os.fsencode(path))
        self._on_change()

    def _note_undone(self, id: int) -> None:
        with self._sessions.begin() as db:
            lock_writes(db)
            row = _get(db, id)
            if row.state is not DownloadState.SAVED:
                return
            db.add(_event(row, EventKind.SUBTITLE_UNDONE, {"language": row.language}))
            row.state, row.undoing = DownloadState.UNDONE, False
            root_id = db.get_one(MediaFile, row.media_file_id).root_id
            store_removal(db, root_id, os.fsencode(row.saved_path or ""))

    def _read(self, id: int) -> tuple[Download, _Place]:
        """The download and where it goes, if that is still as it was when the owner searched."""
        with self._sessions() as db:
            row, file, root = _rows(db, id)
            db.refresh(row, ["content"])
        allowed = _open_place(root)
        return row, _Place(
            root_id=root.id,
            folder=Path(os.fsdecode(root.raw_path)),
            allowed=Path(os.fsdecode(allowed)),
            video=PurePosixPath(os.fsdecode(file.raw_path)),
            seen=Seen(path_in(allowed, file.raw_path), file.size, file.mtime_ns),
        )

    def _require_video(self, place: _Place) -> None:
        if not place.folder.exists():
            raise Ended("folder_away")
        if place.folder.resolve() != place.allowed:
            raise Ended("not_allowed")
        try:
            place.seen.read(lambda path: None)
        except NotAsSeen as error:
            if not error.gone:
                raise Ended("video_changed") from None
        else:
            return
        with self._sessions() as db:
            root = db.get_one(Root, place.root_id)
            health, _ = health_of(os.fsencode(place.allowed), lambda: known_files(db, root))
        raise Ended("video_changed" if health is Health.OK else "folder_away")

    def _free_name(self, place: _Place, row: Download, ending: str) -> PurePosixPath:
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
        return self._write(lambda db: db.scalar(wait.returning(Download.id))) is not None

    def _store(self, id: int, *, when: DownloadState | None = None, **values: Any) -> bool:
        """With `when`, only while it is still in that state: the owner can discard it at any time."""
        change = update(Download).where(Download.id == id).values(**values).returning(Download.id)
        if when:
            change = change.where(Download.state == when)
        return self._write(lambda db: db.scalar(change)) is not None

    def _end(self, id: int, ended: Ended) -> None:
        def end(db: Session) -> None:
            lock_writes(db)
            row = db.get(Download, id)
            if row and row.state in ACTIVE_DOWNLOADS:
                state = DownloadState.FAILED if ended.failed else DownloadState.REFUSED
                _end(row, state, ended.code, ended.retry_at)

        self._write(end)

    def _write[Answer](self, write: Callable[[Session], Answer]) -> Answer:
        """Waits as long as the database cannot store it: what was fetched must not be lost for that."""
        while True:
            try:
                with self._sessions.begin() as db:
                    return write(db)
            except OperationalError as error:
                _log.warning("What a download has reached cannot be stored yet: %s", type(error).__name__)
                if self._stopping.wait(_WRITE_AGAIN):
                    raise


_DETECTED = ("language", "reason", "confidence", "runner_up")
_TIMING = ("reference", "reason", "confidence", "offset", "scale")


def _told_of(timing: SyncResult | None) -> dict[str, Any]:
    """What is kept of a comparison, without the texts. None: there was none."""
    if timing is None:
        nothing = dict.fromkeys((*_TIMING, "suggestion"))
        return nothing | {"verdict": "not_checked", "too_few_lines": False}
    likely = timing.suggestion
    return {name: getattr(timing, name) for name in _TIMING} | {
        "verdict": "unconfirmed" if timing.verdict is Verdict.REFUSED else timing.verdict,
        "suggestion": likely and {"offset": likely.offset, "scale": likely.scale, "is_used": False},
        "too_few_lines": timing.reason == TOO_FEW_LINES,
    }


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
    if problem := _folder_problem(root):
        raise Ended(problem)
    if file.missing_since is not None or file.version != row.file_version:
        raise Ended("video_changed")
    return row, file, root


def _folder_problem(root: Root) -> Literal["folder_away", "not_allowed"] | None:
    if root.health is not Health.OK:
        return "folder_away"
    return "not_allowed" if root.allowed_place is None else None


def _open_place(root: Root) -> bytes:
    """Only after `_folder_problem` found nothing."""
    if root.allowed_place is None:
        raise ValueError("the library folder is not open for writing")
    return root.allowed_place


def _told[Code: str](problem: Code) -> Code | Literal["not_allowed"]:
    return "not_allowed" if problem == "folder_elsewhere" else problem


def _in(seconds: float) -> datetime:
    return datetime.now(UTC) + timedelta(seconds=seconds)


def _log_error(what: str, error: BaseException) -> None:
    """Without the text of the error, which can have a path in it."""
    frames = [
        f"{Path(frame.f_code.co_filename).name}:{line} {frame.f_code.co_name}"
        for frame, line in traceback.walk_tb(error.__traceback__)
    ]
    _log.error("%s: %s in %s", what, type(error).__name__, ", ".join(frames))


def _end(
    row: Download, state: DownloadState, error: str | None = None, retry_at: datetime | None = None
) -> None:
    row.state, row.error_code, row.retry_at = state, error, retry_at
    row.content = row.corrected = None
    row.ended_at = datetime.now(UTC)


def _event(row: Download, kind: EventKind, about: dict[str, Any]) -> Event:
    path = shown(os.fsencode(row.saved_path or ""))
    return Event(
        at=datetime.now(UTC),
        kind=kind,
        actor=Actor.OWNER,
        media_file_id=row.media_file_id,
        detail={"type": "subtitle", "path": path} | {key: value for key, value in about.items() if value},
    )


def _question(language: str, detected: LanguageResult, timing: SyncResult | None) -> Question | None:
    """The language first, as the more serious one. The owner is asked once, and sees both."""
    resolved = resolve_language(language, detected)
    if resolved.needs_review:
        return "mixed_languages" if resolved.reason == DetectionReason.MIXED else "other_language"
    return "timing_unconfirmed" if timing and timing.verdict is Verdict.REFUSED else None
