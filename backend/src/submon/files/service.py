import contextlib
import errno
import hashlib
import os
import uuid
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from submon.extensions import SUBTITLES
from submon.files.journal import Journal, Kind, Operation, State
from submon.files.primitives import (
    DiskFull,
    Entry,
    FileOpError,
    Fingerprint,
    FingerprintMismatch,
    Held,
    NoPermission,
    OutsideRoot,
    ReadOnlyFolder,
    RollbackConflict,
    TargetExists,
    UnsafeName,
    Unsettled,
    exists,
    fingerprint,
    finish_claim,
    is_claim,
    move_no_replace,
    take_aside,
    write_new,
)

_TRIAL_SIZE = 16 * 1024
_REFUSALS: dict[int, type[FileOpError]] = {
    errno.EEXIST: TargetExists,
    errno.EROFS: ReadOnlyFolder,
    errno.EACCES: NoPermission,
    errno.EPERM: NoPermission,
    errno.ENOSPC: DiskFull,
    errno.EDQUOT: DiskFull,
}


class FileService:
    def __init__(
        self, root: Path, journal: Journal, *, on_step: Callable[[State], None] = lambda _: None
    ) -> None:
        self._root = root.resolve(strict=True)
        self._journal = journal
        self._on_step = on_step

    def can_write(self, folder: Path) -> None:
        """Tries it with a file of its own, which recovery removes if this is interrupted."""
        with _refusals():
            folder = folder.resolve(strict=True)
        # As random bytes, because a full disk could still store what compresses to nothing.
        content = os.urandom(_TRIAL_SIZE)
        op = _plan(Kind.CREATE, folder / "trial", content=content)
        with self._journal.lock():
            with _refusals():
                held = self._hold(op.target)
            with held:
                self._change(held).try_out(op, content)

    def create(self, target: Path, content: bytes) -> Operation:
        target = self._inside(target)
        with self._hold(target) as held:
            _require_absent(held.entry(target))
            return self._change(held).run(_plan(Kind.CREATE, target, content=content), content)

    def rename(self, source: Path, target: Path, expected: Fingerprint) -> Operation:
        source, target = self._inside(source), self._inside(target)
        with self._hold(source, target) as held:
            _require_absent(held.entry(target))
            _require(held.entry(source), expected)
            return self._change(held).run(_plan(Kind.RENAME, target, source=source, before=expected))

    def replace(self, target: Path, content: bytes, expected: Fingerprint) -> Operation:
        target = self._inside(target)
        with self._hold(target) as held:
            _require(held.entry(target), expected)
            op = _plan(Kind.REPLACE, target, content=content, before=expected)
            return self._change(held).run(op, content)

    def rollback(self, op_id: str) -> Operation:
        with self._journal.lock(exclusive=True):
            op = self._journal.get(op_id)
            if op.state is not State.COMMITTED:
                raise FileOpError(f"a {op.state} operation cannot be rolled back")
            with self._hold(op.target, op.home) as held:
                return self._change(held).rollback(op)

    def recover(self) -> list[Operation]:
        """An operation it cannot settle yet keeps its unfinished state and is tried again next time."""
        with self._journal.lock(exclusive=True):
            unfinished = self._journal.unfinished()
            return [self._recover(op) for op in unfinished if Path(op.target).is_relative_to(self._root)]

    def _recover(self, op: Operation) -> Operation:
        planned = op.state is State.PLANNED
        try:
            with self._hold(*(() if planned else (op.target, op.home))) as held:
                if not planned and _is_empty(held.entry(op.target).folder):
                    raise Unsettled("the folder is empty, so its disk may not be mounted")
                return self._change(held).settle(op, undone=State.ROLLED_BACK)
        except FileOpError, OSError:
            return self._journal.get(op.id)

    def _hold(self, *files: str | Path) -> Held:
        return Held(self._root, files)

    def _change(self, held: Held) -> _Change:
        return _Change(held, self._journal, self._on_step)

    def _inside(self, path: Path) -> Path:
        try:
            folder = path.parent.resolve(strict=True)
        except FileNotFoundError:
            raise FileOpError("the folder does not exist") from None
        if not folder.is_relative_to(self._root):
            raise OutsideRoot("the path is outside the library folder")
        if path.suffix.lower().removeprefix(".") not in SUBTITLES or path.name.startswith(".submon-"):
            raise UnsafeName(f"{path.name} is not a subtitle file name")
        return folder / path.name


class _Change:
    """One operation, in folders that are held open until it ends."""

    def __init__(self, held: Held, journal: Journal, on_step: Callable[[State], None]) -> None:
        self._held = held
        self._journal = journal
        self._on_step = on_step

    def try_out(self, op: Operation, content: bytes) -> None:
        op = self._save(op, State.STAGED)
        refusal: FileOpError | None = None
        try:
            with _refusals():
                write_new(self._held.entry(op.shelf), content)
        except TargetExists:
            self._save(op, State.FAILED)
            raise
        except FileOpError as error:
            refusal = error
        self._on_step(op.state)
        with _refusals():
            self._remove(op, op.staged)
        self._save(op, State.ROLLED_BACK)
        if refusal:
            raise refusal

    def rollback(self, op: Operation) -> Operation:
        self._require_reversible(op)
        op = self.settle(self._save(op, State.ROLLING_BACK), undone=State.ROLLED_BACK)
        if op.state is not State.ROLLED_BACK:
            raise RollbackConflict("the file changed while it was being rolled back")
        return op

    def run(self, op: Operation, content: bytes = b"") -> Operation:
        with self._journal.lock():
            op = self._save(op, State.PLANNED)
            try:
                self._require_in_place()
                if staged := op.staged:
                    like = self._status(op.target) if op.kind is Kind.REPLACE else None
                    op = self._save(op, State.STAGED)
                    write_new(self._held.entry(staged), content, like)
                    self._on_step(op.state)
                if backup := op.backup:
                    op = self._save(op, State.ORIGINAL_MOVED)
                    self._take_aside(op, op.home, backup)
                    _require(self._held.entry(backup), op.before)
                self._require_in_place()
                op = self._save(op, State.PUBLISHED)
                self._move(op, op.shelf, op.target)
            except FileExistsError:
                self._save(op, State.FAILED)
                raise TargetExists("another file has the name SubMon wanted to work under") from None
            except (FileOpError, OSError) as error:
                if isinstance(error, TargetExists) and op.state is State.PUBLISHED:
                    op = self._save_unpublished(op)
                with contextlib.suppress(FileOpError, OSError):
                    op = self.settle(op, undone=State.FAILED)
                if op.state is State.COMMITTED:
                    return op
                raise
            return self._commit(op)

    def settle(self, op: Operation, *, undone: State) -> Operation:
        """Finishes or undoes an interrupted operation, but only when the files show how far it got."""
        if op.state is State.PLANNED:
            return self._save(op, undone)
        for public, private in ((op.home, op.backup), (op.target, op.shelf)):
            if private and is_claim(self._held.entry(public), self._held.entry(private)):
                self._remove(op, private)
        if op.state is State.ROLLING_BACK:
            return self._finish_rollback(op)
        if op.state is State.PUBLISHED:
            os.fsync(self._held.entry(op.target).folder)
            self._finish_move(op, op.shelf, op.target)
            if not self._exists(op.shelf):
                if self._exists(op.target):
                    in_order = self._is(op.target, op.result)
                    return self._commit(op) if in_order else self._save(op, State.FAILED)
                if op.kind is not Kind.REPLACE:
                    raise Unsettled("neither the old nor the new file was found")
            op = self._save_unpublished(op)
        restored = self._restore(op)
        self._remove(op, op.staged)
        return self._save(op, undone if restored else State.FAILED)

    def _commit(self, op: Operation) -> Operation:
        if self._held.are_in_place():
            return self._save(op, State.COMMITTED)
        self.settle(self._save(op, State.ROLLING_BACK), undone=State.ROLLED_BACK)
        raise OutsideRoot("the folder was moved or replaced while a file was saved in it")

    def _require_in_place(self) -> None:
        if not self._held.are_in_place():
            raise OutsideRoot("the folder was moved or replaced")

    def _save_unpublished(self, op: Operation) -> Operation:
        """Saved before undoing, so that a second crash does not read a missing private file as published."""
        return self._save(op, State.ORIGINAL_MOVED if op.backup else State.STAGED)

    def _finish_move(self, op: Operation, private: str, target: str) -> bool:
        """Completes a move that was interrupted while the file had both names, or a claimed one."""
        if finish_claim(self._held.entry(private), self._held.entry(target)):
            self._on_step(op.state)
            return True
        if self._twins(private, target):
            self._remove(op, private)
            return True
        return False

    def _finish_rollback(self, op: Operation) -> Operation:
        if op.backup:
            self._finish_move(op, op.backup, op.home)
        if self._exists(op.shelf) and not self._is(op.shelf, op.result):
            return self._give_back(op)
        if op.backup and not self._exists(op.backup) and self._is(op.home, op.before):
            self._remove(op, op.staged)
            return self._save(op, State.ROLLED_BACK)
        if not self._exists(op.shelf):
            if self._is(op.target, op.result):
                self._take_aside(op, op.target, op.shelf)
            elif self._exists(op.target) or self._exists(op.home):
                return self._save(op, State.FAILED)
            elif op.kind is Kind.RENAME or (op.backup and not self._exists(op.backup)):
                raise Unsettled("neither the old nor the new file was found")
            if self._exists(op.shelf) and not self._is(op.shelf, op.result):
                return self._give_back(op)
        if op.backup and not (self._is(op.backup, op.before) and self._restore(op)):
            return self._give_back(op)
        self._remove(op, op.staged)
        return self._save(op, State.ROLLED_BACK)

    def _give_back(self, op: Operation) -> Operation:
        """The rollback cannot finish, so the file it took from the target goes back."""
        if not self._finish_move(op, op.shelf, op.target) and not self._exists(op.target):
            self._move(op, op.shelf, op.target)
        elif op.kind is Kind.REPLACE and self._is(op.staged, op.after) and self._is(op.backup, op.before):
            self._remove(op, op.staged)
        return self._save(op, State.FAILED)

    def _restore(self, op: Operation) -> bool:
        """False when another file now has the name; the original then stays available as the backup."""
        if not op.backup:
            return True
        self._finish_move(op, op.backup, op.home)
        if not self._exists(op.backup):
            if not self._exists(op.home):
                raise Unsettled("neither the original nor its backup was found")
            return self._is(op.home, op.before)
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
        move_no_replace(self._held.entry(private), self._held.entry(target))
        self._on_step(op.state)

    def _take_aside(self, op: Operation, source: str, private: str) -> None:
        take_aside(self._held.entry(source), self._held.entry(private))
        self._on_step(op.state)

    def _remove(self, op: Operation, private: str | None) -> None:
        if private and self._exists(private):
            entry = self._held.entry(private)
            os.unlink(entry.name, dir_fd=entry.folder)
            os.fsync(entry.folder)
            self._on_step(op.state)

    def _require_reversible(self, op: Operation) -> None:
        if (
            not self._is(op.target, op.result)
            or (op.source and self._exists(op.source))
            or (op.kind is Kind.REPLACE and not self._is(op.backup, op.before))
        ):
            raise RollbackConflict("the file changed after SubMon wrote it")

    def _exists(self, path: str | None) -> bool:
        return path is not None and exists(self._held.entry(path))

    def _twins(self, first: str | None, second: str | None) -> bool:
        """True when a move by link was interrupted, or when either name can go without losing anything.

        Contents are compared too, because some network and merged filesystems do not keep file numbers
        stable.
        """
        if not (first and second and self._exists(first) and self._exists(second)):
            return False
        if os.path.samestat(self._status(first), self._status(second)):
            return True
        try:
            return fingerprint(self._held.entry(first)) == fingerprint(self._held.entry(second))
        except UnsafeName:
            return False

    def _is(self, path: str | None, expected: Fingerprint | None) -> bool:
        try:
            return path is not None and fingerprint(self._held.entry(path)) == expected
        except FileNotFoundError, UnsafeName:
            return False

    def _status(self, path: str) -> os.stat_result:
        entry = self._held.entry(path)
        return os.stat(entry.name, dir_fd=entry.folder, follow_symlinks=False)


def _plan(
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


def _require_absent(entry: Entry) -> None:
    if exists(entry):
        raise TargetExists(f"{entry.name} already exists")


def _require(entry: Entry, expected: Fingerprint | None) -> None:
    try:
        if fingerprint(entry) == expected:
            return
    except FileNotFoundError:
        pass
    raise FingerprintMismatch(f"{entry.name} changed since it was checked")


def _is_empty(folder: int) -> bool:
    with os.scandir(folder) as entries:
        return not any(entries)


@contextlib.contextmanager
def _refusals() -> Iterator[None]:
    try:
        yield
    except OSError as error:
        refusal = _REFUSALS.get(error.errno or 0, FileOpError)
        raise refusal(error.strerror or "the folder cannot be written") from error
