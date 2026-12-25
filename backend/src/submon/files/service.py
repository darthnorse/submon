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
    fingerprint,
    move_no_replace,
    sync_folder,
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
        with self._journal.lock():
            op = self._journal.get(op_id)
            if op.state is not State.COMMITTED:
                raise FileOpError(f"a {op.state} operation cannot be rolled back")
            _require_reversible(op)
            op = self._settle(self._save(op, State.ROLLING_BACK), undone=State.ROLLED_BACK)
        if op.state is not State.ROLLED_BACK:
            raise RollbackConflict("the file changed while it was being rolled back")
        return op

    def recover(self) -> list[Operation]:
        with self._journal.lock(exclusive=True):
            return [self._settle(op, undone=State.ROLLED_BACK) for op in self._journal.unfinished()]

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
            backup=str(target.with_name(f".submon-{op_id}.bak")) if kind is Kind.REPLACE else None,
            staged=str(target.with_name(f".submon-{op_id}.tmp")) if content is not None else None,
            before=before,
            after=after,
            at="",
        )

    def _run(self, op: Operation, content: bytes = b"") -> Operation:
        with self._journal.lock():
            op = self._save(op, State.PLANNED)
            try:
                if op.staged:
                    like = os.lstat(op.target) if op.kind is Kind.REPLACE else None
                    op = self._save(op, State.STAGED)
                    write_new(_path(op.staged), content, like)
                    self._on_step(op.state)
                if op.backup:
                    op = self._save(op, State.ORIGINAL_MOVED)
                    self._move(op, op.target, op.backup)
                    _require(_path(op.backup), op.before)
                op = self._save(op, State.PUBLISHED)
                self._move(op, op.staged or op.source, op.target)
                if op.kind is Kind.RENAME:
                    self._put_back_if_changed(op)
            except FileOpError, OSError:
                if op.kind is Kind.RENAME:
                    self._save(op, State.FAILED)
                else:
                    self._settle(op, undone=State.FAILED)
                raise
            return self._save(op, State.COMMITTED)

    def _put_back_if_changed(self, op: Operation) -> None:
        try:
            _require(_path(op.target), op.before)
        except FingerprintMismatch:
            self._move(op, op.target, op.source)
            raise

    def _settle(self, op: Operation, *, undone: State) -> Operation:
        """Finishes or undoes an interrupted operation, judging by the files rather than the state alone."""
        if op.state is State.ROLLING_BACK:
            return self._finish_rollback(op)
        if op.kind is Kind.RENAME:
            return self._settle_rename(op, undone)
        if op.state is State.PUBLISHED:
            if not _exists(op.staged) or _same(op.staged, op.target):
                self._remove(op, op.staged)
                return self._save(op, State.COMMITTED)
            # Saved first, so that a second crash does not read a missing staged file as "published".
            op = self._save(op, State.ORIGINAL_MOVED if op.backup else State.STAGED)
        if op.backup and not self._restore(op):
            undone = State.FAILED
        self._remove(op, op.staged)
        return self._save(op, undone)

    def _settle_rename(self, op: Operation, undone: State) -> Operation:
        if op.state is not State.PUBLISHED:
            return self._save(op, undone)
        if _same(op.source, op.target):
            self._remove(op, op.source)
        return self._save(op, undone if _exists(op.source) else State.COMMITTED)

    def _finish_rollback(self, op: Operation) -> Operation:
        if op.kind is Kind.RENAME:
            return self._save(op, State.ROLLED_BACK if self._undo_rename(op) else State.FAILED)
        if op.backup and (not _exists(op.backup) or _same(op.backup, op.target)):
            self._remove(op, op.backup)
        elif _same(op.staged, op.target):
            self._remove(op, op.target)
        elif not _exists(op.staged) and _is(op.target, op.after):
            self._move(op, op.target, op.staged)
        if _exists(op.staged) and not _is(op.staged, op.after):
            self._give_back(op)
            return self._save(op, State.FAILED)
        restored = self._restore(op) if op.backup else not _exists(op.target)
        self._remove(op, op.staged)
        return self._save(op, State.ROLLED_BACK if restored else State.FAILED)

    def _undo_rename(self, op: Operation) -> bool:
        if _same(op.source, op.target):
            self._remove(op, op.target)
        elif not _exists(op.source) and _is(op.target, op.before):
            try:
                self._move(op, op.target, op.source)
            except TargetExists:
                return False
        return _exists(op.source) and not _exists(op.target)

    def _give_back(self, op: Operation) -> None:
        """Someone edited the file as the rollback took it away, so the edited file goes back."""
        if not _exists(op.target):
            self._move(op, op.staged, op.target)

    def _restore(self, op: Operation) -> bool:
        """False when another file now has the name; the original then stays available as the backup."""
        if not _exists(op.backup):
            return True
        if _same(op.backup, op.target):
            self._remove(op, op.backup)
            return True
        try:
            self._move(op, op.backup, op.target)
        except TargetExists:
            return False
        return True

    def _save(self, op: Operation, state: State) -> Operation:
        op = replace(op, state=state, at=datetime.now(UTC).isoformat())
        self._journal.save(op)
        self._on_step(state)
        return op

    def _move(self, op: Operation, source: str | None, target: str | None) -> None:
        move_no_replace(_path(source), _path(target))
        self._on_step(op.state)

    def _remove(self, op: Operation, path: str | None) -> None:
        if path and _exists(path):
            Path(path).unlink()
            sync_folder(Path(path).parent)
            self._on_step(op.state)


def _path(name: str | None) -> Path:
    if name is None:
        raise FileOpError("the operation record is incomplete")
    return Path(name)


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
        not _is(op.target, op.after or op.before)
        or (op.source and _exists(op.source))
        or (op.backup and not _is(op.backup, op.before))
    ):
        raise RollbackConflict("the file changed after SubMon wrote it")


def _exists(path: str | None) -> bool:
    return path is not None and os.path.lexists(path)


def _same(first: str | None, second: str | None) -> bool:
    """True after a hard link was made but before the old name was removed."""
    if not (first and second and _exists(first) and _exists(second)):
        return False
    return os.path.samestat(os.lstat(first), os.lstat(second))


def _is(path: str | None, expected: Fingerprint | None) -> bool:
    try:
        return path is not None and fingerprint(Path(path)) == expected
    except FileNotFoundError, UnsafeName:
        return False
