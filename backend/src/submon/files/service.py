import contextlib
import hashlib
import logging
import os
import uuid
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from submon.extensions import SUBTITLES
from submon.files.journal import Journal, Kind, Operation, State
from submon.files.primitives import (
    CannotWrite,
    Entry,
    FileOpError,
    Fingerprint,
    FingerprintMismatch,
    Held,
    OutsideRoot,
    RollbackConflict,
    TargetExists,
    UnsafeName,
    Unsettled,
    create_new,
    exists,
    fill,
    fingerprint,
    finish_claim,
    is_beginning,
    is_claim,
    move_no_replace,
    remove_opened,
    take_aside,
)

_log = logging.getLogger(__name__)

_TRIAL_SIZE = 16 * 1024


class FileService:
    """`root` is the library folder without links in its path. A link that takes its place is not followed."""

    def __init__(
        self, root: Path, journal: Journal, *, on_step: Callable[[State], None] = lambda _: None
    ) -> None:
        self._root = root
        self._journal = journal
        self._on_step = on_step

    def can_write(self, folder: Path) -> None:
        """Saves a file of its own there as a subtitle would be, but under a private name, and removes it.

        Recovery removes it if this is interrupted.
        """
        # Random bytes, because a full disk could still store what compresses to nothing.
        content = os.urandom(_TRIAL_SIZE)
        try:
            op = self._plan(Kind.TRIAL, folder.resolve(strict=True) / "trial", content=content)
            with self._journal.lock(), self._hold(op.target) as held:
                self._change(held).try_out(op, content)
        except OSError as error:
            raise CannotWrite(error.errno or 0) from error

    def create(self, target: Path, content: bytes) -> Operation:
        target = self._inside(target)
        with self._hold(target) as held:
            _require_absent(held.entry(target))
            return self._change(held).run(self._plan(Kind.CREATE, target, content=content), content)

    def rename(self, source: Path, target: Path, expected: Fingerprint) -> Operation:
        source, target = self._inside(source), self._inside(target)
        with self._hold(source, target) as held:
            _require_absent(held.entry(target))
            _require(held.entry(source), expected)
            return self._change(held).run(self._plan(Kind.RENAME, target, source=source, before=expected))

    def replace(self, target: Path, content: bytes, expected: Fingerprint) -> Operation:
        target = self._inside(target)
        with self._hold(target) as held:
            _require(held.entry(target), expected)
            op = self._plan(Kind.REPLACE, target, content=content, before=expected)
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
        if kind is Kind.TRIAL:
            target = target.with_name(f".submon-{op_id}.trial")
        after = None if content is None else Fingerprint(len(content), hashlib.sha256(content).hexdigest())
        return Operation(
            id=op_id,
            kind=kind,
            state=State.PLANNED,
            root=str(self._root),
            target=str(target),
            source=str(source) if source else None,
            backup=str(target.with_name(f".submon-{op_id}.bak")) if before else None,
            staged=str(target.with_name(f".submon-{op_id}.tmp")) if content is not None else None,
            before=before,
            after=after,
        )


class _Change:
    """One operation, in folders that are held open until it ends."""

    def __init__(self, held: Held, journal: Journal, on_step: Callable[[State], None]) -> None:
        self._held = held
        self._journal = journal
        self._on_step = on_step
        self._changed = False

    def try_out(self, op: Operation, content: bytes) -> None:
        self._save(op, State.PLANNED)
        try:
            op = self._save(self._stage(op, content), State.PUBLISHED)
            self._publish(op)
        except FileExistsError:
            self._save(self._saved, State.FAILED)
            raise
        except FileOpError, OSError:
            with contextlib.suppress(FileOpError, OSError):
                self.settle(self._saved, undone=State.FAILED)
            raise
        self.settle(op, undone=State.ROLLED_BACK)

    def rollback(self, op: Operation) -> Operation:
        self._require_reversible(op)
        self._save(op, State.ROLLING_BACK)
        try:
            op = self.settle(self._saved, undone=State.ROLLED_BACK)
        except FileOpError, OSError:
            if not self._changed:
                self._save(self._saved, State.COMMITTED)
            raise
        if op.state is not State.ROLLED_BACK:
            raise RollbackConflict("the file changed while it was being rolled back")
        return op

    def run(self, op: Operation, content: bytes = b"") -> Operation:
        with self._journal.lock():
            op = self._save(op, State.PLANNED)
            try:
                if op.staged:
                    like = self._status(op.target) if op.kind is Kind.REPLACE else None
                    op = self._stage(op, content, like)
                if backup := op.backup:
                    op = self._save(op, State.ORIGINAL_MOVED)
                    self._take_aside(op, op.home, backup)
                    _require(self._held.entry(backup), op.before)
                self._require_in_place()
                op = self._save(op, State.PUBLISHED)
                self._publish(op)
            except FileExistsError:
                self._save(self._saved, State.FAILED)
                raise TargetExists("another file has the name SubMon wanted to work under") from None
            except (FileOpError, OSError) as error:
                op = self._saved
                if isinstance(error, TargetExists) and op.state is State.PUBLISHED:
                    op = self._save_unpublished(op)
                with contextlib.suppress(FileOpError, OSError):
                    op = self.settle(op, undone=State.FAILED)
                if op.state is State.COMMITTED:
                    return op
                raise
            op = self._commit(op)
        if op.state is not State.COMMITTED:
            raise OutsideRoot("the folder was moved or could not be looked at, so nothing was saved in it")
        return op

    def settle(self, op: Operation, *, undone: State) -> Operation:
        """Finishes or undoes an interrupted operation, but only when the files show how far it got."""
        if op.state is State.PLANNED:
            return self._save(op, undone)
        if op.kind is Kind.TRIAL:
            return self._clear_trial(op, undone)
        for public, private in ((op.home, op.backup), (op.target, op.shelf)):
            if private and self._exists(private):
                self._look_first()
                if is_claim(self._held.entry(public), self._held.entry(private)):
                    self._unlink(op, private)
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
        op = self._discard(op, op.staged)
        return self._save(op, undone if restored else State.FAILED)

    def _clear_trial(self, op: Operation, undone: State) -> Operation:
        """`made` is about the staged file only: the other name can be taken by a file of another program."""
        if self._exists(op.target):
            self._look_first()
            if self._exists(op.shelf):
                is_own = is_claim(self._held.entry(op.shelf), self._held.entry(op.target))
                is_own = is_own or self._are_one_file(op.shelf, op.target)
            else:
                is_own = op.state is State.PUBLISHED and self._is(op.target, op.after)
            if is_own:
                self._unlink(op, op.target)
            else:
                op = self._keep(op, op.target)
        op = self._discard(op, op.staged)
        return self._save(op, undone)

    def _stage(self, op: Operation, content: bytes, like: os.stat_result | None = None) -> Operation:
        self._journal.keep_content(op.id, content)
        op = self._save(op, State.STAGED)
        self._about_to_change(op)
        staged = self._held.entry(op.shelf)
        handle = create_new(staged, private=like is not None)
        try:
            op = self._save(replace(op, made=True), State.STAGED)
            fill(handle, content, like)
            os.fsync(staged.folder)
        except Exception:
            with contextlib.suppress(OSError):
                remove_opened(staged, handle)
            raise
        finally:
            os.close(handle)
        return self._save(replace(op, written=True), State.STAGED)

    def _publish(self, op: Operation) -> None:
        """Another program can have put a file of its own under either name."""
        _require(self._held.entry(op.shelf), op.result)
        self._move(op, op.shelf, op.target)
        _require(self._held.entry(op.target), op.result)

    def _commit(self, op: Operation) -> Operation:
        """Undoes the change instead when the folder is no longer at its place."""
        if self._is_surely_in_place():
            return self._save(op, State.COMMITTED)
        if not self._changed:
            raise OutsideRoot("the folder was moved or could not be looked at")
        return self.settle(self._save(op, State.ROLLING_BACK), undone=State.ROLLED_BACK)

    def _is_surely_in_place(self) -> bool:
        """A second look, because one error of a disk or share can pass."""
        with contextlib.suppress(OSError):
            return self._held.are_in_place()
        with contextlib.suppress(OSError):
            return self._held.are_in_place()
        return False

    def _require_in_place(self) -> None:
        if not self._held.are_in_place():
            raise OutsideRoot("the folder was moved or replaced")

    def _look_first(self) -> None:
        """Before the first change only: what was begun is finished in the folders that are held."""
        if not self._changed:
            self._require_in_place()

    def _about_to_change(self, op: Operation) -> None:
        self._look_first()
        self._journal.require_wanted(op.id)
        self._changed = True

    def _save_unpublished(self, op: Operation) -> Operation:
        """Saved before undoing, so that a second crash does not read a missing private file as published."""
        return self._save(op, State.ORIGINAL_MOVED if op.backup else State.STAGED)

    def _finish_move(self, op: Operation, private: str, target: str) -> bool:
        """Completes a move that was interrupted while the file had both names, or a claimed one."""
        if self._exists(private):
            self._look_first()
        if is_claim(self._held.entry(private), self._held.entry(target)):
            self._about_to_change(op)
            finish_claim(self._held.entry(private), self._held.entry(target))
            self._on_step(op.state)
            return True
        if self._are_one_file(private, target):
            self._unlink(op, private)
            return True
        return False

    def _finish_rollback(self, op: Operation) -> Operation:
        if op.backup:
            self._finish_move(op, op.backup, op.home)
        if self._exists(op.shelf) and not self._is(op.shelf, op.result):
            return self._give_back(op)
        if op.backup and not self._exists(op.backup) and self._is(op.home, op.before):
            op = self._discard(op, op.staged)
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
        op = self._discard(op, op.staged)
        return self._save(op, State.ROLLED_BACK)

    def _give_back(self, op: Operation) -> Operation:
        """The rollback cannot finish, so the file it took from the target goes back."""
        if not self._finish_move(op, op.shelf, op.target) and not self._exists(op.target):
            self._move(op, op.shelf, op.target)
        elif op.kind is Kind.REPLACE and self._is(op.staged, op.after) and self._is(op.backup, op.before):
            op = self._discard(op, op.staged)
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
        self._journal.require_wanted(op.id)
        op = replace(op, state=state, at=datetime.now(UTC).isoformat())
        self._journal.save(op)
        self._saved = op
        self._on_step(state)
        return op

    def _move(self, op: Operation, private: str, target: str) -> None:
        self._about_to_change(op)
        move_no_replace(self._held.entry(private), self._held.entry(target))
        self._on_step(op.state)

    def _take_aside(self, op: Operation, source: str, private: str) -> None:
        self._about_to_change(op)
        take_aside(self._held.entry(source), self._held.entry(private))
        self._on_step(op.state)

    def _discard(self, op: Operation, private: str | None) -> Operation:
        """Deletes what SubMon wrote there. What can be another program's is kept, and noted."""
        if not private or not self._exists(private):
            return op
        self._look_first()
        if op.made and self._is_own(op, private):
            self._unlink(op, private)
            return op
        return self._keep(op, private)

    def _keep(self, op: Operation, private: str) -> Operation:
        name = Path(private).name
        _log.warning("%s was kept, as SubMon cannot prove that it wrote it", name)
        return replace(op, kept=tuple(dict.fromkeys((*op.kept, name))))

    def _is_own(self, op: Operation, private: str) -> bool:
        if self._is(private, op.after):
            return True
        if op.written:
            return False
        content = self._journal.content(op.id)
        try:
            return content is not None and is_beginning(self._held.entry(private), content)
        except FileNotFoundError, UnsafeName:
            return False

    def _unlink(self, op: Operation, private: str) -> None:
        """The caller looks at the folder before it checks what the file is, not here in between."""
        self._journal.require_wanted(op.id)
        self._changed = True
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

    def _are_one_file(self, first: str | None, second: str | None) -> bool:
        """True when a move by link was interrupted, so that either name can go without losing anything.

        Equal bytes alone can be the file of another program. Equal numbers alone can be two files on two
        disks of a merged share.
        """
        if not (first and second and self._exists(first) and self._exists(second)):
            return False
        one, other = self._status(first), self._status(second)
        if not os.path.samestat(one, other) or one.st_nlink < 2:
            return False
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
