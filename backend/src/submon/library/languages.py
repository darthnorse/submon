import contextlib
import subprocess
import sys
import threading
from collections.abc import Collection
from dataclasses import dataclass
from multiprocessing import Pipe
from multiprocessing.connection import Connection
from pathlib import Path
from time import monotonic
from typing import Any, Literal

from sqlalchemy import ColumnElement, and_, delete, func, select, update
from sqlalchemy.orm import Session

from submon.db import models
from submon.db.engine import not_among
from submon.db.models import CheckState, Health, LanguageFrom, Root, SubtitleFile
from submon.language import (
    CLOSE_LANGUAGES,
    DETECTOR_VERSION,
    MAX_BYTES,
    LanguageResult,
    Reason,
    detect_language,
)
from submon.library.sidecars import links_of, mark_stale
from submon.library.tracks import path_in
from submon.library.walk import Seen
from submon.process import Cancelled

_PICTURES = frozenset({".idx", ".sup"})
_UNREADABLE = LanguageResult(None, Reason.UNREADABLE, None, None, 0)
_CHECK_LIMIT = 60.0
_START_LIMIT = 60.0
_CANCEL_CHECK = 0.1
_PROGRAM = "import sys; from submon.library.languages import serve; serve(int(sys.argv[1]))"


@dataclass(frozen=True)
class Resolved:
    language: str | None
    source: Literal["name", "text", "both"] | None
    needs_review: bool
    reason: str | None
    """Why the language is unknown."""


def resolve_language(name: str | None, detected: LanguageResult | None) -> Resolved:
    """`name` is the language the file name says. `detected` is None for pictures, which are not checked."""
    if detected is None:
        return _trusted(name, "name") if name else _unknown("not_text", review=False)
    reason = detected.reason
    if name is None:
        if detected.language:
            return _trusted(detected.language, "text")
        return _unknown(reason, review=reason is not Reason.TOO_SHORT)
    base = name.partition("-")[0]
    if reason is Reason.DETECTED:
        return _trusted(name, "both") if base == detected.language else _unknown("name_disagrees")
    if reason is Reason.CLOSE_LANGUAGES:
        found = next((group for group in CLOSE_LANGUAGES if detected.runner_up in group), frozenset[str]())
        return _trusted(name, "name") if base in found else _unknown("name_disagrees")
    if reason in (Reason.TOO_SHORT, Reason.LOW_CONFIDENCE):
        return _trusted(name, "name")
    return _unknown(reason)


def _trusted(language: str, source: Literal["name", "text", "both"]) -> Resolved:
    return Resolved(language, source, False, None)


def _unknown(reason: str, *, review: bool = True) -> Resolved:
    return Resolved(None, None, review, str(reason))


@dataclass(frozen=True)
class CheckTask:
    id: int
    version: int
    root_id: int
    file: Seen
    known: LanguageResult | None = None
    """What this detector already found in this version, when only the file's name changed."""

    @property
    def needs_reading(self) -> bool:
        return not self.known and not _is_picture(self.file.path)


def pending_checks(db: Session, limit: int, *, skip: Collection[int] = ()) -> list[CheckTask]:
    """The newest files first. Those an older detector checked come last and keep their language till then."""
    found = models.LanguageResult
    waiting = (
        select(
            *(SubtitleFile.id, SubtitleFile.version, SubtitleFile.root_id, SubtitleFile.raw_path),
            *(SubtitleFile.size, SubtitleFile.mtime_ns, Root.raw_path.label("root")),
            *(found.language, found.reason, found.confidence, found.runner_up),
        )
        .join(Root, Root.id == SubtitleFile.root_id)
        .outerjoin(found, _fits())
        .order_by(SubtitleFile.mtime_ns.desc(), SubtitleFile.id)
    )
    rows = list(db.execute(waiting.where(*_unchecked(skip)).limit(limit)))
    if len(rows) < limit:
        rows += db.execute(waiting.where(*_outdated(skip)).limit(limit - len(rows)))
    return [
        CheckTask(
            id=row.id,
            version=row.version,
            root_id=row.root_id,
            file=Seen(path_in(row.root, row.raw_path), row.size, row.mtime_ns),
            known=LanguageResult(row.language, Reason(row.reason), row.confidence, row.runner_up, 0)
            if row.reason
            else None,
        )
        for row in rows
    ]


def count_checks(db: Session, *, skip: Collection[int] = ()) -> int:
    files = select(func.count(SubtitleFile.id)).join(Root, Root.id == SubtitleFile.root_id)
    return sum(db.scalar(files.where(*which(skip))) or 0 for which in (_unchecked, _outdated))


def save_check(db: Session, task: CheckTask, result: LanguageResult | None) -> None:
    """`result` is None for pictures. Stores nothing when the file has changed since the task was made."""
    settled = (
        SubtitleFile.check_state,
        SubtitleFile.language,
        SubtitleFile.language_from,
        SubtitleFile.needs_review,
        SubtitleFile.review_reason,
    )
    same = update(SubtitleFile).where(SubtitleFile.id == task.id, SubtitleFile.version == task.version)
    # Changes nothing, but takes the write lock, so that the name is still the one that is read here.
    row = db.execute(
        same.values(version=SubtitleFile.version).returning(SubtitleFile.name_language, *settled)
    ).one_or_none()
    if row is None:
        return
    if result:
        db.execute(delete(models.LanguageResult).where(models.LanguageResult.subtitle_file_id == task.id))
        db.add(
            models.LanguageResult(
                subtitle_file_id=task.id,
                version=task.version,
                detector_version=DETECTOR_VERSION,
                language=result.language,
                reason=result.reason,
                confidence=result.confidence,
                runner_up=result.runner_up,
            )
        )
    name, *before = row
    resolved = resolve_language(name, result)
    after = [
        CheckState.DONE if result else CheckState.NOT_TEXT,
        resolved.language,
        LanguageFrom(resolved.source) if resolved.source else None,
        resolved.needs_review,
        resolved.reason,
    ]
    db.execute(same.values(dict(zip(settled, after, strict=True)) | {"detector_version": DETECTOR_VERSION}))
    if before != after:
        mark_stale(db, links_of(db, [task.id]).get(task.id, ()))


def retry_check(db: Session, subtitle_file_id: int) -> None:
    """The owner asks to read a subtitle again."""
    results = models.LanguageResult
    db.execute(delete(results).where(results.subtitle_file_id == subtitle_file_id))
    db.execute(
        update(SubtitleFile).where(SubtitleFile.id == subtitle_file_id).values(check_state=CheckState.PENDING)
    )
    mark_stale(db, links_of(db, [subtitle_file_id]).get(subtitle_file_id, ()))


def _is_picture(path: Path) -> bool:
    return path.suffix.lower() in _PICTURES


def _there(skip: Collection[int]) -> ColumnElement[bool]:
    return and_(
        SubtitleFile.missing_since.is_(None),
        Root.health == Health.OK,
        not_among(SubtitleFile.id, skip),
    )


def _unchecked(skip: Collection[int]) -> tuple[ColumnElement[bool], ...]:
    return SubtitleFile.check_state == CheckState.PENDING, _there(skip)


def _outdated(skip: Collection[int]) -> tuple[ColumnElement[bool], ...]:
    done = SubtitleFile.check_state == CheckState.DONE
    return done, SubtitleFile.detector_version < DETECTOR_VERSION, _there(skip)


def _fits() -> ColumnElement[bool]:
    return and_(
        models.LanguageResult.subtitle_file_id == SubtitleFile.id,
        models.LanguageResult.version == SubtitleFile.version,
        models.LanguageResult.detector_version == DETECTOR_VERSION,
    )


class CheckerFailed(Exception):
    """No process that detects languages could be started, which is not the fault of a file."""


class Checkers:
    """Processes that detect languages, each used by one thread at a time.

    A subtitle can crash one or keep it busy for good. Unlike the pool of the standard library, only the
    process that had the subtitle is lost then, so it is certain which one it was.
    """

    def __init__(self, cancel: threading.Event) -> None:
        self._cancel = cancel
        self._idle: list[_Checker] = []

    def check(self, task: CheckTask) -> LanguageResult | None:
        """Gives None for a picture. Raises NotAsSeen, CheckerFailed, and Cancelled once `cancel` is set."""
        if not task.needs_reading:
            return task.known

        def read(path: Path) -> LanguageResult:
            try:
                with path.open("rb") as file:
                    content = file.read(MAX_BYTES + 1)
            except OSError:
                return _UNREADABLE
            return self._detect(content)

        return task.file.read(read)

    def close_idle(self) -> None:
        """Each holds some 200 MB, so they do not stay when there is nothing to check."""
        while self._idle:
            self._idle.pop().close()

    def _take_idle(self) -> _Checker | None:
        try:
            return self._idle.pop()
        except IndexError:
            return None

    def _detect(self, content: bytes) -> LanguageResult:
        # Twice, because the system also ends processes when memory runs out.
        for attempt in range(2):
            checker = (None if attempt else self._take_idle()) or _Checker(self._cancel)
            try:
                result: LanguageResult = checker.ask(content)
            except TimeoutError:
                checker.close()
                break
            except EOFError, OSError:
                checker.close()
            except BaseException:
                checker.close()
                raise
            else:
                self._idle.append(checker)
                return result
        return _UNREADABLE


class _Checker:
    def __init__(self, cancel: threading.Event) -> None:
        self._cancel = cancel
        self._pipe, theirs = Pipe()
        with theirs:
            command = [sys.executable, "-P", "-c", _PROGRAM, str(theirs.fileno())]
            try:
                self._process = subprocess.Popen(
                    command, stdin=subprocess.DEVNULL, pass_fds=[theirs.fileno()], start_new_session=True
                )
            except OSError as error:
                self._pipe.close()
                raise CheckerFailed(str(error)) from None
        try:
            self._answer(_START_LIMIT)
        except (EOFError, OSError) as error:
            self.close()
            raise CheckerFailed(f"it did not start: {error!r}") from None
        except BaseException:
            self.close()
            raise

    def ask(self, content: bytes) -> Any:
        self._pipe.send_bytes(content)
        return self._answer(_CHECK_LIMIT)

    def close(self) -> None:
        self._process.kill()
        self._process.wait()
        self._pipe.close()

    def _answer(self, limit: float) -> Any:
        deadline = monotonic() + limit
        while not self._pipe.poll(_CANCEL_CHECK):
            if self._cancel.is_set():
                raise Cancelled
            if monotonic() > deadline:
                raise TimeoutError
        return self._pipe.recv()


def serve(descriptor: int) -> None:
    """Runs in a process of its own until the other end is closed, which also happens when SubMon dies."""
    pipe: Connection[Any, Any] = Connection(descriptor)
    with contextlib.suppress(EOFError, OSError):
        pipe.send("ready")
        while True:
            pipe.send(detect_language(pipe.recv_bytes()))
