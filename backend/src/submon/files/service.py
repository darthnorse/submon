import contextlib
import hashlib
import os
import uuid
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from submon.files.journal import Journal, Kind, Operation, State
from submon.files.primitives import (
    FileOpError,
    Fingerprint,
    FingerprintMismatch,
    OutsideRoot,
    RollbackConflict,
    TargetExists,
    UnsafeName,
    Unsettled,
    exists,
    fingerprint,
    finish_claim,
    is_claim,
    move_no_replace,
    sync_folder,
    take_aside,
    write_new,
)

EXTENSIONS = {".srt", ".ass", ".ssa", ".vtt", ".sub", ".sup", ".idx"}


class FileService:
    def __init__(
        self, root: Path, journal: Journal, *, on_step: Callable[[State], None] = lambda _: None
    ) -> None:
        self._root = root.resolve(strict=True)
        self._journal = journal
        self._on_step = on_step

    def create(self, target: Path, content: bytes) -> Operation:
        target = self._inside(target)
        _require_absent(target)
        return self._run(self._plan(Kind.CREATE, target, content=content), content)

    def rename(self, source: Path, target: Path, expected: Fingerprint) -> Operation:
        source, target = self._inside(source), self._inside(target)
        _require_absent(target)
        _require(source, expected)
        return self._run(self._plan(Kind.RENAME, target, source=source, before=expected))

    def replace(self, target: Path, content: bytes, expected: Fingerprint) -> Operation:
        target = self._inside(target)
        _require(target, expected)
        return self._run(self._plan(Kind.REPLACE, target, content=content, before=expected), content)

    def rollback(self, op_id: str) -> Operation:
        with self._journal.lock(exclusive=True):
            op = self._journal.get(op_id)
            if op.state is not State.COMMITTED:
                raise FileOpError(f"a {op.state} operation cannot be rolled back")
            self._require_in_place(op)
            _require_reversible(op)
            op = self._settle(self._save(op, State.ROLLING_BACK), undone=State.ROLLED_BACK)
        if op.state is not State.ROLLED_BACK:
            raise RollbackConflict("the file changed while it was being rolled back")
        return op

    def recover(self) -> list[Operation]:
        """An operation it cannot settle yet keeps its unfinished state and is tried again next time."""
        with self._journal.lock(exclusive=True):
            unfinished = self._journal.unfinished()
            return [self._recover(op) for op in unfinished if Path(op.target).is_relative_to(self._root)]

    def _recover(self, op: Operation) -> Operation:
        try:
            if op.state is not State.PLANNED:
                self._require_in_place(op)
                if not any(Path(op.target).parent.iterdir()):
                    raise Unsettled("the folder is empty, so its disk may not be mounted")
            return self._settle(op, undone=State.ROLLED_BACK)
        except FileOpError, OSError:
            return self._journal.get(op.id)

    def _require_in_place(self, op: Operation) -> None:
        for path in (op.target, op.home):
            folder = Path(path).parent
            if folder.resolve() != folder or not folder.is_relative_to(self._root):
                raise OutsideRoot("the folder now leads outside the library folder")

    def _inside(self, path: Path) -> Path:
        try:
            folder = path.parent.resolve(strict=True)
        except FileNotFoundError:
            raise FileOpError("the folder does not exist") from None
        if not folder.is_relative_to(self._root):
            raise OutsideRoot("the path is outside the library folder")
        if path.suffix.lower() not in EXTENSIONS or path.name.startswith(".submon-"):
            raise UnsafeName(f"{path.name} is not a subtitle file name")
        return folder / path.name

    def _plan(
        self,
        kind: Kind,
        target: Path,
        *,
        source: Path | None = None,
        content: bytes | None = None,
        before: Fingerprint | None = None,
    ) -> Operation:
        op_id = uuid.uuid4().hex
        after = None if content is None else Fingerprint(len(content), hashlib.sha256(content).hexdigest())
        return Operation(
            id=op_id,
            kind=kind,
            state=State.PLANNED,
            target=str(target),
            source=str(source) if source else None,
            backup=str(target.with_name(f".submon-{op_id}.bak")) if kind is not Kind.CREATE else None,
            staged=str(target.with_name(f".submon-{op_id}.tmp")) if content is not None else None,
            before=before,
            after=after,
            at="",
        )

    def _run(self, op: Operation, content: bytes = b"") -> Operation:
        with self._journal.lock():
            op = self._save(op, State.PLANNED)
            try:
                if staged := op.staged:
                    like = os.lstat(op.target) if op.kind is Kind.REPLACE else None
                    op = self._save(op, State.STAGED)
                    write_new(Path(staged), content, like)
                    self._on_step(op.state)
                if backup := op.backup:
                    op = self._save(op, State.ORIGINAL_MOVED)
                    self._take_aside(op, op.home, backup)
                    _require(Path(backup), op.before)
                op = self._save(op, State.PUBLISHED)
                self._move(op, op.shelf, op.target)
            except FileExistsError:
                self._save(op, State.FAILED)
                raise TargetExists("another file has the name SubMon wanted to work under") from None
            except (FileOpError, OSError) as error:
                if isinstance(error, TargetExists) and op.state is State.PUBLISHED:
                    op = self._save_unpublished(op)
                with contextlib.suppress(FileOpError, OSError):
                    op = self._settle(op, undone=State.FAILED)
                if op.state is State.COMMITTED:
                    return op
                raise
            return self._save(op, State.COMMITTED)

    def _settle(self, op: Operation, *, undone: State) -> Operation:
        """Finishes or undoes an interrupted operation, but only when the files show how far it got."""
        if op.state is State.PLANNED:
            return self._save(op, undone)
        for public, private in ((op.home, op.backup), (op.target, op.shelf)):
            if private and is_claim(Path(public), Path(private)):
                self._remove(op, private)
        if op.state is State.ROLLING_BACK:
            return self._finish_rollback(op)
        if op.state is State.PUBLISHED:
            sync_folder(Path(op.target).parent)
            self._finish_move(op, op.shelf, op.target)
            if not _exists(op.shelf):
                if _exists(op.target):
                    return self._save(op, State.COMMITTED if _is(op.target, op.result) else State.FAILED)
                if op.kind is not Kind.REPLACE:
                    raise Unsettled("neither the old nor the new file was found")
            op = self._save_unpublished(op)
        restored = self._restore(op)
        self._remove(op, op.staged)
        return self._save(op, undone if restored else State.FAILED)

    def _save_unpublished(self, op: Operation) -> Operation:
        """Saved before undoing, so that a second crash does not read a missing private file as published."""
        return self._save(op, State.ORIGINAL_MOVED if op.backup else State.STAGED)

    def _finish_move(self, op: Operation, private: str, target: str) -> bool:
        """Completes a move that was interrupted while the file had both names, or a claimed one."""
        if finish_claim(Path(private), Path(target)):
            self._on_step(op.state)
            return True
        if _twins(private, target):
            self._remove(op, private)
            return True
        return False

    def _finish_rollback(self, op: Operation) -> Operation:
        if op.backup:
            self._finish_move(op, op.backup, op.home)
        if _exists(op.shelf) and not _is(op.shelf, op.result):
            return self._give_back(op)
        if op.backup and not _exists(op.backup) and _is(op.home, op.before):
            self._remove(op, op.staged)
            return self._save(op, State.ROLLED_BACK)
        if not _exists(op.shelf):
            if _is(op.target, op.result):
                self._take_aside(op, op.target, op.shelf)
            elif _exists(op.target) or _exists(op.home):
                return self._save(op, State.FAILED)
            elif op.kind is Kind.RENAME or (op.backup and not _exists(op.backup)):
                raise Unsettled("neither the old nor the new file was found")
            if _exists(op.shelf) and not _is(op.shelf, op.result):
                return self._give_back(op)
        if op.backup and not (_is(op.backup, op.before) and self._restore(op)):
            return self._give_back(op)
        self._remove(op, op.staged)
        return self._save(op, State.ROLLED_BACK)

    def _give_back(self, op: Operation) -> Operation:
        """The rollback cannot finish, so the file it took from the target goes back."""
        if not self._finish_move(op, op.shelf, op.target) and not _exists(op.target):
            self._move(op, op.shelf, op.target)
        elif op.kind is Kind.REPLACE and _is(op.staged, op.after) and _is(op.backup, op.before):
            self._remove(op, op.staged)
        return self._save(op, State.FAILED)

    def _restore(self, op: Operation) -> bool:
        """False when another file now has the name; the original then stays available as the backup."""
        if not op.backup:
            return True
        self._finish_move(op, op.backup, op.home)
        if not _exists(op.backup):
            if not _exists(op.home):
                raise Unsettled("neither the original nor its backup was found")
            return _is(op.home, op.before)
        try:
            self._move(op, op.backup, op.home)
        except TargetExists:
            return False
        return True

    def _save(self, op: Operation, state: State) -> Operation:
        op = replace(op, state=state, at=datetime.now(UTC).isoformat())
        self._journal.save(op)
        self._on_step(state)
        return op

    def _move(self, op: Operation, private: str, target: str) -> None:
        move_no_replace(Path(private), Path(target))
        self._on_step(op.state)

    def _take_aside(self, op: Operation, source: str, private: str) -> None:
        take_aside(Path(source), Path(private))
        self._on_step(op.state)

    def _remove(self, op: Operation, private: str | None) -> None:
        if private and _exists(private):
            Path(private).unlink()
            sync_folder(Path(private).parent)
            self._on_step(op.state)


def _require_absent(path: Path) -> None:
    if os.path.lexists(path):
        raise TargetExists(f"{path.name} already exists")


def _require(path: Path, expected: Fingerprint | None) -> None:
    try:
        if fingerprint(path) == expected:
            return
    except FileNotFoundError:
        pass
    raise FingerprintMismatch(f"{path.name} changed since it was checked")


def _require_reversible(op: Operation) -> None:
    if (
        not _is(op.target, op.result)
        or (op.source and _exists(op.source))
        or (op.kind is Kind.REPLACE and not _is(op.backup, op.before))
    ):
        raise RollbackConflict("the file changed after SubMon wrote it")


def _exists(path: str | None) -> bool:
    return path is not None and exists(Path(path))


def _twins(first: str | None, second: str | None) -> bool:
    """True when a move by link was interrupted, or when either name can go without losing anything.

    Contents are compared too, because some network and merged filesystems do not keep file numbers stable.
    """
    if not (first and second and _exists(first) and _exists(second)):
        return False
    if os.path.samestat(os.lstat(first), os.lstat(second)):
        return True
    try:
        return fingerprint(Path(first)) == fingerprint(Path(second))
    except UnsafeName:
        return False


def _is(path: str | None, expected: Fingerprint | None) -> bool:
    try:
        return path is not None and fingerprint(Path(path)) == expected
    except FileNotFoundError, UnsafeName:
        return False
