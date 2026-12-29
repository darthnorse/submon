"""Subtitles that are beside a video already: whether their times fit it, and their correction by hand."""

import errno
import hashlib
import os
import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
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
from submon.downloads.beside import is_of_one_video, may_correct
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
        "cannot_be_moved",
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


class CheckRefused(Exception):
    """What the owner asked for with a check."""

    def __init__(self, code: CheckRefusal) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Text:
    """A subtitle beside a video as it is now."""

    content: bytes
    video_version: int
    check: TimingCheck | None
    """The last one with a correction for just that."""


class Checks:
    """Compares subtitles with their videos in the thread of the downloads, as no two videos are to be read at
    once. A correction that is asked for with the check follows it there. Any other, and each undo, is made by
    the request itself, so that it waits for no video."""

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
        self._to_correct: set[int] = set()
        """Those whose correction the owner wants without a further question, until it is made or refused."""
        self._changing: set[int] = set()
        self._turn = threading.Lock()

    def request(
        self, file_id: int, subtitle_id: int, *, automatic: bool = False, correct: bool = False
    ) -> TimingCheck:
        """Gives the one there is while it goes on. Raises CheckRefused.

        `correct`: also replaces the subtitle if that is confirmed and no other video has the same one."""
        with self._sessions(expire_on_commit=False) as db:
            lock_writes(db)
            file, subtitle = _pair(db, file_id, subtitle_id)
            same = TimingCheck.subtitle_file_id == subtitle_id, TimingCheck.media_file_id == file_id
            is_owed = and_(TimingCheck.state == CheckOfTiming.DONE, TimingCheck.id.in_(self.owed()))
            goes_on = TimingCheck.state.in_(ACTIVE_CHECKS) | is_owed
            if row := db.scalars(select(TimingCheck).where(*same, goes_on)).first():
                if correct and row.state in _UNANSWERED:
                    # The owner's go first.
                    row.is_automatic = False
                    self._commit_wish(db, row.id)
                    self._wake()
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
            if correct:
                self._commit_wish(db, row.id)
            else:
                db.commit()
        self._wake()
        return row

    def _commit_wish(self, db: Session, id: int) -> None:
        is_new = id not in self._to_correct
        # Before the commit, or the check could end without it.
        self._to_correct.add(id)
        try:
            db.commit()
        except BaseException:
            if is_new:
                self._to_correct.discard(id)
            raise

    def owed(self) -> frozenset[int]:
        """The checks that a correction still follows, if it is sure. Read it before their rows, or one that
        was just corrected could look as if nothing came of it."""
        return frozenset(self._to_correct)

    def cancel(self, id: int) -> TimingCheck:
        """Ends it at once. Does nothing to one that has ended."""
        with self._sessions(expire_on_commit=False) as db:
            lock_writes(db)
            row = _get(db, id)
            if row.state in _UNANSWERED:
                _end(row, CheckOfTiming.CANCELLED)
            db.commit()
        if row.state is CheckOfTiming.CANCELLED:
            self._to_correct.discard(id)
            if cancel := self._cancels.pop(id, None):
                cancel.set()
        return row

    def correct(self, id: int, *, actor: Actor = Actor.OWNER, only_if_sure: bool = False) -> TimingCheck:
        """Replaces the subtitle, when it is still what was compared. It may wait for a disk.

        `only_if_sure`: what is only likely is refused, and so is a subtitle that several videos share."""
        with self._claimed(id):
            with self._sessions() as db:
                row, subtitle, file, root = self._open(db, id, CheckOfTiming.DONE, "nothing_to_correct")
                if only_if_sure and not _is_sure(db, row):
                    raise CheckRefused("nothing_to_correct")
                content = row.content
                if content is None or row.size is None or row.sha256 is None:
                    raise CheckRefused("nothing_to_correct")
                before = row.size, row.sha256
                if file.version != row.file_version:
                    raise CheckRefused("video_changed")

            def begin(db: Session, operation: str) -> None:
                row, *_ = self._open(db, id, CheckOfTiming.DONE, "nothing_to_correct")
                if actor is not Actor.OWNER and not may_correct(db, id):
                    raise CheckRefused("nothing_to_correct")
                if only_if_sure and not _is_sure(db, row):
                    raise CheckRefused("nothing_to_correct")
                row.state, row.operation_id, row.ended_at = CheckOfTiming.CORRECTING, operation, None
                row.corrected_by = actor

            problem = self._replace((file, subtitle, root), content, before, begin)
            return self._settled(id, CheckOfTiming.CORRECTED, problem)

    def _replace(
        self,
        of: tuple[MediaFile, SubtitleFile, Root],
        content: bytes,
        before: tuple[int, str],
        begin: Callable[[Session, str], None],
    ) -> ChangeProblem | None:
        """Only after `folder_problem` found nothing. `before`: the size and SHA-256 of what is replaced.
        `begin` stores the operation just before."""
        file, subtitle, root = of
        if file.missing_since is not None:
            raise CheckRefused("video_changed")
        place = place_of(root, file, open_place(root))
        self._require_video(place)

        def note(operation: str) -> None:
            # The file service may have waited for a disk, and no scan need have seen the change.
            self._require_video(place)
            with self._sessions.begin() as db:
                lock_writes(db)
                now = db.get_one(Root, root.id)
                if problem := folder_problem(now):
                    raise CheckRefused(problem)
                if not is_still_allowed(now, place.folder, place.allowed):
                    raise CheckRefused("not_allowed")
                if _seen(db.get(MediaFile, file.id)) != _seen(file):
                    raise CheckRefused("video_changed")
                if _seen(db.get(SubtitleFile, subtitle.id)) != _seen(subtitle):
                    raise CheckRefused("changed_since")
                begin(db, operation)

        target = PurePosixPath(os.fsdecode(subtitle.raw_path))
        return self._files.replace(place.root_id, place.folder, place.allowed, target, content, before, note)

    def text(self, file_id: int, subtitle_id: int) -> Text:
        """Raises CheckRefused, and Ended when it cannot be read."""
        with self._sessions(expire_on_commit=False) as db:
            file, subtitle = _pair(db, file_id, subtitle_id)
            root = db.get_one(Root, file.root_id)
            if root.health is not Health.OK:
                raise CheckRefused("folder_away")
            newest = (
                select(TimingCheck)
                .where(
                    *(TimingCheck.subtitle_file_id == subtitle_id, TimingCheck.media_file_id == file_id),
                    *(
                        TimingCheck.subtitle_version == subtitle.version,
                        TimingCheck.file_version == file.version,
                    ),
                    TimingCheck.state == CheckOfTiming.DONE,
                )
                .order_by(TimingCheck.id.desc())
                .options(undefer(TimingCheck.content))
            )
            row = db.scalars(newest).first()
        self._require_video(place_to_read(root, file))
        content = read_beside(root, subtitle)
        is_of_this = row and row.content is not None and row.sha256 == hashlib.sha256(content).hexdigest()
        return Text(content, file.version, row if is_of_this else None)

    def move(
        self,
        file_id: int,
        subtitle_id: int,
        shift: float,
        *,
        sha256: str,
        video_version: int,
        check_id: int | None,
    ) -> TimingCheck:
        """Moves the times of a subtitle that is still the one with this SHA-256, or of its correction by a
        check. Its original is kept as by `correct`. Raises CheckRefused. It may wait for a disk.

        `video_version`: of the video that the owner judged it by."""
        with self._sessions(expire_on_commit=False) as db:
            file, subtitle = _pair(db, file_id, subtitle_id)
            root = db.get_one(Root, file.root_id)
            if problem := folder_problem(root):
                raise CheckRefused(problem)
            if file.version != video_version:
                raise CheckRefused("video_changed")
            begin_with, sync = None, told_of(None)
            if check_id is not None:
                known = _get(db, check_id)
                if (known.subtitle_file_id, known.media_file_id) != (subtitle_id, file_id):
                    raise CheckRefused("unknown_check")
                if known.state is not CheckOfTiming.DONE or known.content is None:
                    raise CheckRefused("nothing_to_correct")
                if known.file_version != video_version:
                    raise CheckRefused("video_changed")
                if known.sha256 != sha256:
                    raise CheckRefused("changed_since")
                begin_with, sync = known.content, known.sync or sync
        self._require_video(place_of(root, file, open_place(root)))
        try:
            original = read_beside(root, subtitle)
        except Ended:
            raise CheckRefused("changed_since") from None
        if hashlib.sha256(original).hexdigest() != sha256:
            raise CheckRefused("changed_since")
        try:
            content = moved_by(begin_with or original, shift)
        except CueError:
            raise CheckRefused("cannot_be_moved") from None
        if content == original:
            raise CheckRefused("nothing_to_correct")
        begun: list[int] = []

        def begin(db: Session, operation: str) -> None:
            row = TimingCheck(
                subtitle_file_id=subtitle_id,
                subtitle_version=subtitle.version,
                media_file_id=file_id,
                file_version=video_version,
                state=CheckOfTiming.CORRECTING,
                sync=sync | {"moved": shift},
                content=content,
                size=len(original),
                sha256=sha256,
                operation_id=operation,
                corrected_by=Actor.OWNER,
                asked_at=datetime.now(UTC),
            )
            db.add(row)
            db.flush()
            # Before the commit, or `settle` could take it for one of an earlier run.
            with self._turn:
                self._changing.add(row.id)
            begun.append(row.id)

        try:
            refused = self._replace((file, subtitle, root), content, (len(original), sha256), begin)
            if not begun:
                raise CheckRefused(told(refused or "folder_not_writable"))
            return self._settled(begun[0], CheckOfTiming.CORRECTED, refused)
        finally:
            with self._turn:
                self._changing.difference_update(begun)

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
        if self._stopping.is_set():
            return False
        if self._follow_up():
            return True
        with self._sessions() as db:
            ready = TimingCheck.state.in_(_UNANSWERED), TimingCheck.is_automatic.is_(automatic)
            id = db.scalar(select(TimingCheck.id).where(*ready).order_by(TimingCheck.id).limit(1))
        if id is None:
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
        self._follow_up()
        return True

    def _follow_up(self) -> bool:
        """Makes one correction that is owed, once its check has ended. If it is not sure, it stays an offer
        to the owner. After a busy database it is tried again."""
        if not (owed := self.owed()):
            return False
        with self._sessions() as db:
            has_ended = TimingCheck.id.in_(owed), TimingCheck.state.not_in(_UNANSWERED)
            id = db.scalar(select(TimingCheck.id).where(*has_ended).order_by(TimingCheck.id).limit(1))
        if id is None:
            return False
        try:
            self.correct(id, only_if_sure=True)
        except CheckRefused:
            pass
        except OperationalError:
            raise
        except Exception as error:
            log_error(f"Check {id} of a timing could not be followed by its correction", error)
        self._to_correct.discard(id)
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
                # Nothing came of it, so the check that was there before is told again.
                unused = delete(TimingCheck).where(TimingCheck.id == id)
                write_surely(self._sessions, self._stopping, lambda db: db.execute(unused))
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


def _is_sure(db: Session, row: TimingCheck) -> bool:
    if row.sync is None or row.sync["verdict"] != "corrected":
        return False
    its_only = (
        select(SubtitleFile.id)
        .join(SubtitleVideo, SubtitleVideo.subtitle_file_id == SubtitleFile.id)
        .where(SubtitleFile.id == row.subtitle_file_id, SubtitleVideo.media_file_id == row.media_file_id)
        .where(is_of_one_video())
    )
    return db.scalar(its_only) is not None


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


def _seen(file: MediaFile | SubtitleFile | None) -> tuple[bytes, int, datetime | None] | None:
    return (file.raw_path, file.version, file.missing_since) if file else None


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
