import errno
import logging
import os
import threading
from collections.abc import Callable, Collection, Mapping
from pathlib import Path, PurePath

from submon.downloads.run import Outcome, ReplaceProblem, SaveProblem, UndoProblem
from submon.files.journal import FINISHED, Journal, JournalUnusable, Operation, State
from submon.files.primitives import (
    CannotWrite,
    FileOpError,
    Fingerprint,
    FingerprintMismatch,
    OutsideRoot,
    RollbackConflict,
    TargetExists,
    UnsafeName,
    UnsupportedFilesystem,
)
from submon.files.service import FileService
from submon.library.roots import WriteProblem

_log = logging.getLogger(__name__)

_REFUSALS: dict[int, WriteProblem] = {
    errno.EROFS: "folder_read_only",
    errno.EACCES: "folder_not_permitted",
    errno.EPERM: "folder_not_permitted",
    errno.ENOSPC: "disk_full",
    errno.EDQUOT: "disk_full",
}
_UNREADABLE = (FileOpError, OSError, ValueError, TypeError, KeyError)
"""A journal can also hold something that is not an operation."""


class NotAllowed(Exception):
    def __init__(self, problem: WriteProblem) -> None:
        super().__init__(problem)
        self.problem = problem


class _TellingJournal(Journal):
    """Tells the id of the operation before its first entry, so that it can be found after a crash."""

    def __init__(self, directory: Path, tell: Callable[[str], None]) -> None:
        super().__init__(directory)
        self._tell: Callable[[str], None] | None = tell

    def save(self, op: Operation) -> None:
        if tell := self._tell:
            tell(op.id)
            self._tell = None
        super().save(op)


class LibraryFiles:
    """The file service of each library folder, for the API, which may not import that itself."""

    def __init__(self, journals: Path) -> None:
        self._journals = journals
        self._recovering: set[int] = set()
        self._turn = threading.Lock()

    def service(
        self, root_id: int, folder: Path, allowed: Path, tell: Callable[[str], None] | None = None
    ) -> FileService:
        """To save files with. `allowed` is where the folder led when the owner allowed that.

        `tell` is given the id of the first operation before anything is done for it."""
        if folder.resolve() != allowed:
            raise NotAllowed("folder_elsewhere")
        try:
            if self._finish(root_id):
                raise NotAllowed("unfinished_changes")
            journal = _TellingJournal(self._folder(root_id), tell) if tell else self._journal(root_id)
            return FileService(allowed, journal)
        except _UNREADABLE as error:
            _log.warning("Nothing can be saved in library folder %d: %s", root_id, _kind(error))
            raise NotAllowed("folder_not_writable") from None

    def why_not_writable(
        self, root_id: int, place: Path, below: PurePath | None = None
    ) -> WriteProblem | None:
        """Tries it with a file, which is removed again. `place` has no links in it. `below` is the folder
        in it to try, when that is another one."""
        try:
            if self._finish(root_id):
                return "unfinished_changes"
            FileService(place, self._journal(root_id)).can_write(place / below if below else place)
        except _UNREADABLE as error:
            return _problem(root_id, error)
        return None

    def why_not_savable(
        self, root_id: int, folder: Path, allowed: Path, target: PurePath
    ) -> SaveProblem | None:
        """Tries what `save` would do, but under a private name."""
        if folder.resolve() != allowed or not _is_plain(allowed / target.parent):
            return "folder_elsewhere"
        return self.why_not_writable(root_id, allowed, target.parent)

    def save(
        self,
        root_id: int,
        folder: Path,
        allowed: Path,
        target: PurePath,
        content: bytes,
        tell: Callable[[str], None],
    ) -> SaveProblem | None:
        """`target` is below the library folder. After a problem, `outcome` says whether anything is left
        to be done."""
        return self._change(
            *(root_id, folder, allowed, target, tell),
            lambda service: service.create(allowed / target, content),
            {TargetExists: "name_taken"},
        )

    def replace(
        self,
        root_id: int,
        folder: Path,
        allowed: Path,
        target: PurePath,
        content: bytes,
        before: tuple[int, str],
        tell: Callable[[str], None],
    ) -> ReplaceProblem | None:
        """Like `save`, but in the place of a file, which stays beside it under a private name.

        `before` is the size and the SHA-256 of the only content that may be replaced."""
        return self._change(
            *(root_id, folder, allowed, target, tell),
            lambda service: service.replace(allowed / target, content, Fingerprint(*before)),
            {
                FingerprintMismatch: "changed_since",
                TargetExists: "changed_since",
                UnsafeName: "changed_since",
            },
        )

    def _change[Conflict: str](
        self,
        root_id: int,
        folder: Path,
        allowed: Path,
        target: PurePath,
        tell: Callable[[str], None],
        change: Callable[[FileService], object],
        conflicts: Mapping[type[Exception], Conflict],
    ) -> WriteProblem | Conflict | None:
        try:
            service = self.service(root_id, folder, allowed, tell)
            if not _is_plain(allowed / target.parent):
                return "folder_elsewhere"
            change(service)
        except NotAllowed as refused:
            return refused.problem
        except OutsideRoot:
            return "folder_elsewhere"
        except _UNREADABLE as error:
            return conflicts.get(type(error)) or _problem(root_id, error)
        return None

    def outcome(self, root_id: int, op_id: str) -> Outcome:
        """How a change ended, after trying to finish it."""
        self.recover(root_id)
        try:
            journal = self._journal(root_id)
            unfinished = {op.id for op in journal.unfinished()}
            op = journal.get(op_id)
        except JournalUnusable:
            return "open"
        except FileOpError:
            # Killed before its first entry, and so before its first change.
            return "failed"
        except _UNREADABLE:
            return "open"
        if op.state in FINISHED:
            return _OUTCOMES[op.state]
        return "open" if op_id in unfinished else "given_up"

    def undo(self, root_id: int, folder: Path, allowed: Path, op_id: str) -> UndoProblem | None:
        """Removes a file that was saved, or puts back the one that was replaced, unless it was changed
        since. Once that is done, again does nothing."""
        try:
            service = self.service(root_id, folder, allowed)
            state = self._journal(root_id).get(op_id).state
            if state is State.ROLLED_BACK:
                return None
            if state is State.FAILED:
                return "changed_since"
            service.rollback(op_id)
        except NotAllowed as refused:
            return refused.problem
        except OutsideRoot:
            return "folder_elsewhere"
        except RollbackConflict:
            return "changed_since"
        except _UNREADABLE as error:
            return _problem(root_id, error)
        return None

    def start(self, root_ids: Collection[int]) -> None:
        """Finishes what was interrupted when SubMon last ended."""
        try:
            found = [int(path.name) for path in self._journals.iterdir() if path.name.isdecimal()]
        except FileNotFoundError:
            return
        except OSError as error:
            _log.warning("The journals of the library folders cannot be read: %s", _kind(error))
            return
        for root_id in found:
            if root_id in root_ids:
                self.recover_soon(root_id)
            elif number := self._count(root_id, with_given_up=True):
                _log.warning(
                    "Library folder %d was removed with %d unfinished changes, see journals/%d",
                    *(root_id, number, root_id),
                )

    def open_work(self, root_id: int) -> int:
        return self._count(root_id)

    def recover(self, root_id: int) -> int:
        """How many changes are still unfinished. It waits for those that are being made."""
        try:
            return self._finish(root_id)
        except _UNREADABLE as error:
            _log.warning("Recovery in library folder %d stopped: %s", root_id, _kind(error))
            return 1

    def _finish(self, root_id: int) -> int:
        if not self._has_journal(root_id):
            return 0
        journal = self._journal(root_id)
        places = {op.root for op in journal.unfinished()}
        ended = [op for place in places for op in FileService(Path(place), journal).recover()]
        number = sum(op.state not in FINISHED for op in ended)
        if number:
            _log.warning("Library folder %d still has %d unfinished changes", root_id, number)
        return number

    def recover_soon(self, root_id: int) -> None:
        """In a thread for each folder, as one can be on a share that never answers."""
        if not self._count(root_id):
            return
        with self._turn:
            if root_id in self._recovering:
                return
            self._recovering.add(root_id)
        try:
            threading.Thread(target=self._recover, args=(root_id,), name="recover", daemon=True).start()
        except RuntimeError as error:
            self._recovering.discard(root_id)
            _log.warning("Recovery in library folder %d did not start: %s", root_id, _kind(error))

    def _recover(self, root_id: int) -> None:
        try:
            self.recover(root_id)
        finally:
            self._recovering.discard(root_id)

    def give_up(self, root_id: int) -> Collection[str] | None:
        """The owner gives up what is unfinished. The files stay as they are, and so do the entries.

        None when that could not be noted. What is returned is for `take_back`.
        """
        try:
            given_up = self._journal(root_id).give_up() if self._has_journal(root_id) else []
        except _UNREADABLE as error:
            _log.warning("The journal of library folder %d cannot be changed: %s", root_id, _kind(error))
            return None
        if given_up:
            _log.warning(
                "The owner gave up %d unfinished changes in library folder %d, see journals/%d",
                *(len(given_up), root_id, root_id),
            )
        return given_up

    def take_back(self, root_id: int, given_up: Collection[str]) -> None:
        """The folder stays after all, so its changes are finished as before."""
        if not given_up:
            return
        try:
            self._journal(root_id).take_back(given_up)
            _log.warning("Library folder %d stays, and so do its unfinished changes", root_id)
        except _UNREADABLE as error:
            _log.warning("The journal of library folder %d cannot be changed: %s", root_id, _kind(error))

    def _count(self, root_id: int, *, with_given_up: bool = False) -> int:
        try:
            if not self._has_journal(root_id):
                return 0
            return len(self._journal(root_id).unfinished(with_given_up=with_given_up))
        except _UNREADABLE as error:
            _log.warning("The journal of library folder %d cannot be read: %s", root_id, _kind(error))
            # What it holds is unknown, which must not pass for nothing.
            return 1

    def _has_journal(self, root_id: int) -> bool:
        try:
            os.lstat(self._folder(root_id))
        except FileNotFoundError:
            return False
        return True

    def _journal(self, root_id: int) -> Journal:
        return Journal(self._folder(root_id))

    def _folder(self, root_id: int) -> Path:
        # One for each, because recovery holds up everything else that uses the same journal.
        return self._journals / str(root_id)


_OUTCOMES: dict[State, Outcome] = {
    State.COMMITTED: "saved",
    State.ROLLED_BACK: "undone",
    State.FAILED: "failed",
}


def _is_plain(folder: Path) -> bool:
    """Whether no link is on the way to it. A scan follows none, so it knows no video behind one."""
    return folder.resolve() == folder


def _problem(root_id: int, error: Exception) -> WriteProblem:
    if isinstance(error, UnsupportedFilesystem):
        return "folder_not_supported"
    code = error.code if isinstance(error, CannotWrite) else getattr(error, "errno", None)
    if problem := _REFUSALS.get(code or 0):
        return problem
    _log.warning("Library folder %d cannot be written: %s", root_id, _kind(error.__cause__ or error))
    return "folder_not_writable"


def _kind(error: BaseException) -> str:
    """Without the text of the error, which can have a path in it."""
    code = error.errno if isinstance(error, OSError) else None
    return f"{type(error).__name__} {errno.errorcode.get(code, code)}" if code else type(error).__name__
