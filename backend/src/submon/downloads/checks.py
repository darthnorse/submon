"""Subtitles that are beside a video already: whether their times fit it, and their correction by hand."""

import errno
import hashlib
import os
import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import PurePosixPath
from typing import Any, Literal

from sqlalchemy import and_, delete, not_, select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker, undefer

from submon.db.engine import lock_writes
from submon.db.models import (
    ACTIVE_CHECKS,
    Actor,
    CheckOfTiming,
    Event,
    EventKind,
    Health,
    MediaFile,
    Root,
    SubtitleFile,
    SubtitleVideo,
    TimingCheck,
    shown,
)
from submon.downloads import run
from submon.downloads.beside import may_correct
from submon.downloads.place import (
    Place,
    begin_undo,
    compare_timing,
    folder_problem,
    is_still_allowed,
    log_error,
    open_place,
    place_of,
    place_to_read,
    require_video,
    told,
    write_surely,
)
from submon.downloads.run import ChangeProblem, CheckProblem, Ended, Files, event_detail, told_of, used
from submon.language import MAX_BYTES
from submon.library.languages import is_picture
from submon.library.scan import look_into, store_subtitles
from submon.library.walk import NotAsSeen, open_seen
from submon.process import Cancelled
from submon.sync.cues import CueError, moved_by, with_times_of
from submon.sync.service import SyncResult

type CheckRefusal = (
    Literal[
        "unknown_check",
        "unknown_subtitle",
        "nothing_to_correct",
        "nothing_to_undo",
        "in_progress",
        "not_allowed",
        "video_changed",
        "folder_away",
    ]
    | ChangeProblem
)

_UNANSWERED = (CheckOfTiming.WAITING, CheckOfTiming.CHECKING)
_CUT_OFF = and_(TimingCheck.state == CheckOfTiming.FAILED, TimingCheck.error_code == "unfinished_changes")
"""Corrections that were given up halfway. Only they say where the original is, so they stay until the
subtitle is changed anew."""


_IS_MOVE = TimingCheck.sync["moved"].as_float().is_not(None)


class CheckRefused(Exception):
    """What the owner asked for with a check."""

    def __init__(self, code: CheckRefusal) -> None:
        super().__init__(code)
        self.code = code


class Checks:
    """Compares subtitles with their videos in the thread of the downloads, as no two videos are to be read at
    once. A correction and its undo are made by the request itself, so that they wait for no video."""

    def __init__(
        self,
        sessions: sessionmaker[Session],
        files: Files,
        stopping: threading.Event,
        *,
        wake: Callable[[], None],
        on_change: Callable[[], None],
    ) -> None:
        self._sessions = sessions
        self._files = files
        self._stopping = stopping
        self._wake = wake
        self._on_change = on_change
        self._cancels: dict[int, threading.Event] = {}
        """Of each check that this process was asked for and that has not ended."""
        self._moving: set[int] = set()
        """Checks that `move` made, which are only a step on the way to a correction."""
        self._changing: set[int] = set()
        self._turn = threading.Lock()

    def request(self, file_id: int, subtitle_id: int, *, automatic: bool = False) -> TimingCheck:
        """Gives the one there is while it goes on. Raises CheckRefused."""
        with self._sessions(expire_on_commit=False) as db:
            lock_writes(db)
            file, subtitle = _pair(db, file_id, subtitle_id)
            same = TimingCheck.subtitle_file_id == subtitle_id, TimingCheck.media_file_id == file_id
            if row := db.scalars(
                select(TimingCheck).where(*same, TimingCheck.state.in_(ACTIVE_CHECKS))
            ).first():
                return row
            db.execute(
                delete(TimingCheck).where(*same, TimingCheck.state != CheckOfTiming.CORRECTED, not_(_CUT_OFF))
            )
            row = TimingCheck(
                subtitle_file_id=subtitle_id,
                subtitle_version=subtitle.version,
                media_file_id=file_id,
                file_version=file.version,
                asked_at=datetime.now(UTC),
                is_automatic=automatic,
            )
            db.add(row)
            db.flush()
            # Before the commit, or recovery could take it for one of an earlier run.
            self._cancels[row.id] = threading.Event()
            db.commit()
        self._wake()
        return row

    def cancel(self, id: int) -> TimingCheck:
        """Ends it at once. Does nothing to one that has ended."""
        with self._sessions(expire_on_commit=False) as db:
            lock_writes(db)
            row = _get(db, id)
            if row.state in _UNANSWERED:
                _end(row, CheckOfTiming.CANCELLED)
            db.commit()
        if row.state is CheckOfTiming.CANCELLED and (cancel := self._cancels.pop(id, None)):
            cancel.set()
        return row

    def correct(self, id: int, *, actor: Actor = Actor.OWNER) -> TimingCheck:
        """Replaces the subtitle, when it is still what was compared. It may wait for a disk."""
        with self._claimed(id):
            with self._sessions() as db:
                row, subtitle, file, root = self._open(db, id, CheckOfTiming.DONE, "nothing_to_correct")
                content = row.content
                if content is None or row.size is None or row.sha256 is None:
                    raise CheckRefused("nothing_to_correct")
                before = row.size, row.sha256
                seen = _seen(file), _seen(subtitle)
                if file.missing_since is not None or file.version != row.file_version:
                    raise CheckRefused("video_changed")
                target = PurePosixPath(os.fsdecode(subtitle.raw_path))
                place = place_of(root, file, open_place(root))
            self._require_video(place)

            def note(operation: str) -> None:
                # The file service may have waited for a disk, and no scan need have seen the change.
                self._require_video(place)
                with self._sessions.begin() as db:
                    lock_writes(db)
                    row, subtitle, file, root = self._open(db, id, CheckOfTiming.DONE, "nothing_to_correct")
                    if not is_still_allowed(root, place.folder, place.allowed):
                        raise CheckRefused("not_allowed")
                    if _seen(file) != seen[0]:
                        raise CheckRefused("video_changed")
                    if _seen(subtitle) != seen[1]:
                        raise CheckRefused("changed_since")
                    if actor is not Actor.OWNER and not may_correct(db, id):
                        raise CheckRefused("nothing_to_correct")
                    row.state, row.operation_id, row.ended_at = CheckOfTiming.CORRECTING, operation, None
                    row.corrected_by = actor

            problem = self._files.replace(
                place.root_id, place.folder, place.allowed, target, content, before, note
            )
            return self._settled(id, CheckOfTiming.CORRECTED, problem)

    def text(self, file_id: int, subtitle_id: int) -> tuple[bytes, TimingCheck | None]:
        """A subtitle as it is now, and the check with a correction for just that. Raises CheckRefused, and
        Ended when it cannot be read."""
        with self._sessions(expire_on_commit=False) as db:
            file, subtitle = _pair(db, file_id, subtitle_id)
            root = db.get_one(Root, file.root_id)
            if root.health is not Health.OK:
                raise Ended("folder_away")
            newest = (
                select(TimingCheck)
                .where(
                    *(TimingCheck.subtitle_file_id == subtitle_id, TimingCheck.media_file_id == file_id),
                    *(
                        TimingCheck.subtitle_version == subtitle.version,
                        TimingCheck.file_version == file.version,
                    ),
                    *(TimingCheck.state == CheckOfTiming.DONE, ~_IS_MOVE),
                )
                .order_by(TimingCheck.id.desc())
                .options(undefer(TimingCheck.content))
            )
            row = db.scalars(newest).first()
        content = read_beside(root, subtitle)
        is_of_this = row and row.content is not None and row.sha256 == hashlib.sha256(content).hexdigest()
        return content, row if is_of_this else None

    def move(
        self, file_id: int, subtitle_id: int, shift: float, *, sha256: str, check_id: int | None
    ) -> TimingCheck:
        """Moves the times of a subtitle that is still the one with this SHA-256, or of its correction by a
        check. Its original is kept as by `correct`. Raises CheckRefused. It may wait for a disk."""
        with self._sessions(expire_on_commit=False) as db:
            file, subtitle = _pair(db, file_id, subtitle_id)
            root = db.get_one(Root, file.root_id)
            if problem := folder_problem(root):
                raise CheckRefused(problem)
            begin, sync = None, told_of(None)
            if check_id is not None:
                known = _get(db, check_id)
                if (known.subtitle_file_id, known.media_file_id) != (subtitle_id, file_id):
                    raise CheckRefused("unknown_check")
                if known.state is not CheckOfTiming.DONE or known.content is None:
                    raise CheckRefused("nothing_to_correct")
                if known.sha256 != sha256:
                    raise CheckRefused("changed_since")
                begin, sync = known.content, known.sync or sync
        try:
            original = read_beside(root, subtitle)
            if hashlib.sha256(original).hexdigest() != sha256:
                raise CheckRefused("changed_since")
            content = moved_by(begin or original, shift)
        except Ended, CueError:
            raise CheckRefused("changed_since") from None
        if content == original:
            raise CheckRefused("nothing_to_correct")
        now = datetime.now(UTC)
        row = TimingCheck(
            subtitle_file_id=subtitle_id,
            subtitle_version=subtitle.version,
            media_file_id=file_id,
            file_version=file.version,
            state=CheckOfTiming.DONE,
            sync=sync | {"moved": shift},
            content=content,
            size=len(original),
            sha256=sha256,
            asked_at=now,
            ended_at=now,
        )
        with self._sessions() as db:
            lock_writes(db)
            db.add(row)
            db.flush()
            id = row.id
            # Before the commit, or recovery could take it for one of an earlier run.
            self._moving.add(id)
            db.commit()
        try:
            return self.correct(id)
        finally:
            self._forget_move(id)
            self._moving.discard(id)

    def _forget_move(self, id: int) -> None:
        """If nothing came of it, so that the check that was there before is told again."""
        unused = TimingCheck.id == id, TimingCheck.state == CheckOfTiming.DONE
        write_surely(
            self._sessions, self._stopping, lambda db: db.execute(delete(TimingCheck).where(*unused))
        )

    def _require_video(self, place: Place) -> None:
        try:
            require_video(self._sessions, place)
        except Ended as ended:
            code = ended.code
            if code != "folder_away" and code != "not_allowed":
                code = "video_changed"
            raise CheckRefused(code) from None

    def undo(self, id: int) -> TimingCheck:
        """Puts the original back, when the correction was not changed since. It may wait for a disk."""
        with self._claimed(id):

            def look(db: Session) -> tuple[TimingCheck, Root]:
                row, _, _, root = self._open(db, id, CheckOfTiming.CORRECTED, "nothing_to_undo")
                return row, root

            problem = self._files.undo(*begin_undo(self._sessions, self._stopping, look, CheckRefused))
            return self._settled(id, CheckOfTiming.UNDONE, problem)

    def step(self, *, automatic: bool = False) -> bool:
        """Makes one check that the owner asked for, or else one that nobody did. False when there is none."""
        with self._sessions() as db:
            ready = TimingCheck.state.in_(_UNANSWERED), TimingCheck.is_automatic.is_(automatic)
            id = db.scalar(select(TimingCheck.id).where(*ready).order_by(TimingCheck.id).limit(1))
        if id is None or self._stopping.is_set():
            return False
        try:
            self._check(id, self._cancels.setdefault(id, threading.Event()))
        except Cancelled:
            if self._stopping.is_set():
                return False
        except Ended as ended:
            # Nothing is written here, so this only says that the folder leads elsewhere since just now.
            self._fail(id, "folder_away" if ended.code == "not_allowed" else ended.code)
        except CheckRefused:
            pass  # Its library folder was removed, or it was asked for anew.
        except OperationalError:
            raise
        except Exception as error:
            log_error(f"Check {id} of a timing failed", error)
            self._fail(id, "unexpected")
        self._cancels.pop(id, None)
        return True

    def stop(self) -> None:
        """After `stopping` was set."""
        for cancel in list(self._cancels.values()):
            cancel.set()

    def recover(self) -> None:
        """What was interrupted when SubMon last ended. Before the first step."""
        with self._sessions.begin() as db:
            lock_writes(db)
            lost = TimingCheck.state.in_(_UNANSWERED)
            for row in db.scalars(select(TimingCheck).where(lost)):
                if row.id not in self._cancels:
                    _end(row, CheckOfTiming.FAILED, "interrupted")
            unused = TimingCheck.state == CheckOfTiming.DONE, _IS_MOVE
            db.execute(delete(TimingCheck).where(*unused, TimingCheck.id.not_in(self._moving)))
        self.settle()

    def settle(self) -> None:
        """Stores how a change ended that was cut off, or that a disk which was away held up."""
        with self._sessions() as db:
            is_open = TimingCheck.undoing | (TimingCheck.state == CheckOfTiming.CORRECTING)
            ids = list(db.scalars(select(TimingCheck.id).where(is_open)))
        for id in ids:
            try:
                with self._claimed(id):
                    self._settle(id)
            except CheckRefused:
                continue

    def _check(self, id: int, cancel: threading.Event) -> None:
        with self._sessions() as db:
            _, subtitle, file, root = _as_asked(db, id)
        if not self._store(id, TimingCheck.state.in_(_UNANSWERED), state=CheckOfTiming.CHECKING):
            return
        place = place_to_read(root, file)
        require_video(self._sessions, place)
        original = read_beside(root, subtitle)
        ending = run.read_subtitle(original).kind
        result = compare_timing(self._sessions, place, original, ending, cancel=cancel)
        correction = _correction(result, original)
        require_video(self._sessions, place)
        if read_beside(root, subtitle) != original:
            raise Ended("subtitle_changed")

        def finish(db: Session) -> None:
            lock_writes(db)
            row, *_ = _as_asked(db, id)
            if row.state is CheckOfTiming.CHECKING:
                _end(row, CheckOfTiming.DONE)
                row.sync, row.content = told_of(result), correction
                row.size, row.sha256 = len(original), hashlib.sha256(original).hexdigest()

        write_surely(self._sessions, self._stopping, finish)

    @contextmanager
    def _claimed(self, id: int) -> Iterator[None]:
        """So that the end of a change is stored once, by whoever makes it."""
        with self._turn:
            if id in self._changing:
                raise CheckRefused("in_progress")
            self._changing.add(id)
        try:
            yield
        finally:
            with self._turn:
                self._changing.discard(id)

    def _open(
        self, db: Session, id: int, state: CheckOfTiming, otherwise: CheckRefusal
    ) -> tuple[TimingCheck, SubtitleFile, MediaFile, Root]:
        row, subtitle, file, root = _rows(db, id)
        db.refresh(row, ["content"])
        if row.state is not state:
            raise CheckRefused(otherwise)
        if problem := folder_problem(root):
            raise CheckRefused(problem)
        return row, subtitle, file, root

    def _settled(self, id: int, wanted: CheckOfTiming, problem: ChangeProblem | None) -> TimingCheck:
        self._settle(id)
        with self._sessions() as db:
            row = db.get(TimingCheck, id)
        if row is None or row.state is not wanted:
            raise CheckRefused(told(problem or "folder_not_writable"))
        return row

    def _settle(self, id: int) -> None:
        """Says what the files show, which also holds after a crash. Leaves what is still open."""
        with self._sessions() as db:
            row, _, _, root = _rows(db, id)
        if not row.undoing and row.state is not CheckOfTiming.CORRECTING:
            return
        outcome = self._files.outcome(root.id, row.operation_id or "")
        if outcome == "open":
            return
        try:
            if row.undoing:
                if outcome == "undone":
                    self._note(id, CheckOfTiming.UNDONE)
                else:
                    self._store(id, undoing=False)
            elif outcome == "saved":
                self._note(id, CheckOfTiming.CORRECTED)
            elif outcome == "given_up":
                self._fail(id, "unfinished_changes")
            elif "moved" in (row.sync or {}):
                self._store(id, state=CheckOfTiming.DONE, operation_id=None)
                self._forget_move(id)
            else:
                now = datetime.now(UTC)
                self._store(id, state=CheckOfTiming.DONE, operation_id=None, ended_at=now)
        except OperationalError, CheckRefused:
            raise
        except Exception as error:
            # The file has changed, so it is tried again until that is recorded.
            log_error(f"What check {id} of a timing changed could not be recorded", error)

    def _note(self, id: int, state: Literal[CheckOfTiming.CORRECTED, CheckOfTiming.UNDONE]) -> None:
        with self._sessions() as db:
            _, subtitle, _, root = _rows(db, id)
            path = subtitle.raw_path
        # As the next scan would, so that nobody has to wait for that.
        listed = look_into(root, PurePosixPath(os.fsdecode(path)).parent)
        with self._sessions.begin() as db:
            lock_writes(db)
            row, _, _, root = _rows(db, id)
            if state is CheckOfTiming.CORRECTED:
                if row.sync and row.sync["suggestion"]:
                    row.sync = used(row.sync)
                kind, about = EventKind.SUBTITLE_RETIMED, event_detail(row.sync)
            else:
                kind, about = EventKind.SUBTITLE_RESTORED, {}
            actor = row.corrected_by if state is CheckOfTiming.CORRECTED else None
            db.add(
                Event(
                    at=datetime.now(UTC),
                    kind=kind,
                    actor=actor or Actor.OWNER,
                    media_file_id=row.media_file_id,
                    detail={"type": "subtitle", "path": shown(path)}
                    | {name: value for name, value in about.items() if value},
                )
            )
            _end(row, state)
            db.execute(delete(TimingCheck).where(TimingCheck.subtitle_file_id == subtitle.id, _CUT_OFF))
            store_subtitles(db, root, listed, told=path)
        self._on_change()

    def _fail(self, id: int, code: str) -> None:
        self._store(
            id,
            TimingCheck.state.in_(ACTIVE_CHECKS),
            state=CheckOfTiming.FAILED,
            error_code=code,
            ended_at=datetime.now(UTC),
            content=None,
        )

    def _store(self, id: int, *when: Any, **values: Any) -> bool:
        """`when`: the owner can cancel it at any time."""
        change = update(TimingCheck).where(TimingCheck.id == id, *when).values(**values)
        found = change.returning(TimingCheck.id)
        return write_surely(self._sessions, self._stopping, lambda db: db.scalar(found)) is not None


def told_checks(db: Session, file_id: int) -> Sequence[TimingCheck]:
    """For each subtitle of a video the newest check, unless a file has changed since, and the newest
    correction that can be undone. Also each correction that was cut off. The newest first."""
    of_file = (
        select(TimingCheck, SubtitleFile.version, MediaFile.version, _CUT_OFF)
        .join(SubtitleFile, SubtitleFile.id == TimingCheck.subtitle_file_id)
        .join(MediaFile, MediaFile.id == TimingCheck.media_file_id)
        .where(TimingCheck.media_file_id == file_id)
        .order_by(TimingCheck.id.desc())
    )
    told: list[TimingCheck] = []
    known: set[tuple[int, bool]] = set()
    for row, subtitle_version, file_version, is_cut_off in db.execute(of_file):
        if is_cut_off:
            told.append(row)
            continue
        is_corrected = row.state is CheckOfTiming.CORRECTED
        of_these = (row.subtitle_version, row.file_version) == (subtitle_version, file_version)
        lasts = is_corrected or row.state in (*ACTIVE_CHECKS, CheckOfTiming.UNDONE)
        kind = row.subtitle_file_id, is_corrected
        if kind not in known and (lasts or of_these):
            known.add(kind)
            told.append(row)
    return told


def can_correct(row: TimingCheck) -> bool:
    if row.state is not CheckOfTiming.DONE or row.sync is None:
        return False
    return row.sync["verdict"] == "corrected" or row.sync["suggestion"] is not None


def _pair(db: Session, file_id: int, subtitle_id: int) -> tuple[MediaFile, SubtitleFile]:
    file, subtitle = db.get(MediaFile, file_id), db.get(SubtitleFile, subtitle_id)
    pair = SubtitleVideo.subtitle_file_id == subtitle_id, SubtitleVideo.media_file_id == file_id
    if file is None or subtitle is None or db.scalar(select(SubtitleVideo.id).where(*pair)) is None:
        raise CheckRefused("unknown_subtitle")
    return file, subtitle


def _get(db: Session, id: int) -> TimingCheck:
    row = db.get(TimingCheck, id)
    if row is None:
        raise CheckRefused("unknown_check")
    return row


def _rows(db: Session, id: int) -> tuple[TimingCheck, SubtitleFile, MediaFile, Root]:
    row = _get(db, id)
    file = db.get_one(MediaFile, row.media_file_id)
    return row, db.get_one(SubtitleFile, row.subtitle_file_id), file, db.get_one(Root, file.root_id)


def _as_asked(db: Session, id: int) -> tuple[TimingCheck, SubtitleFile, MediaFile, Root]:
    """Raises Ended unless both files are the ones that the owner asked about."""
    row, subtitle, file, root = _rows(db, id)
    if root.health is not Health.OK:
        raise Ended("folder_away")
    if file.missing_since is not None or file.version != row.file_version:
        raise Ended("video_changed")
    if subtitle.missing_since is not None or subtitle.version != row.subtitle_version:
        raise Ended("subtitle_changed")
    return row, subtitle, file, root


def _seen(file: MediaFile | SubtitleFile) -> tuple[bytes, int, datetime | None]:
    return file.raw_path, file.version, file.missing_since


def read_beside(root: Root, subtitle: SubtitleFile) -> bytes:
    if is_picture(PurePosixPath(os.fsdecode(subtitle.raw_path))):
        raise Ended("picture")
    if subtitle.size > MAX_BYTES:
        raise Ended("too_large")
    try:
        with open_seen(root.raw_path, subtitle.raw_path, subtitle.size, subtitle.mtime_ns) as file:
            return file.read(subtitle.size + 1)
    except NotAsSeen, FileNotFoundError, NotADirectoryError:
        raise Ended("subtitle_changed") from None
    except OSError as error:
        # What `open_seen` refuses to follow.
        raise Ended("subtitle_changed" if error.errno == errno.ELOOP else "subtitle_unreadable") from None


def _correction(result: SyncResult, original: bytes) -> bytes | None:
    content = result.content or (result.suggestion and result.suggestion.content)
    return with_times_of(content, original) if content else None


def _end(row: TimingCheck, state: CheckOfTiming, error: CheckProblem | None = None) -> None:
    row.state, row.error_code, row.content, row.undoing = state, error, None, False
    row.ended_at = datetime.now(UTC)
