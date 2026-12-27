import contextlib
import ctypes
import errno
import hashlib
import os
import stat
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from io import BufferedReader
from pathlib import Path
from typing import Self

_RENAME_NOREPLACE = 1
_UNSUPPORTED = {errno.EINVAL, errno.EPERM, errno.ENOSYS, errno.EOPNOTSUPP}


class FileOpError(Exception):
    pass


class TargetExists(FileOpError):
    pass


class FingerprintMismatch(FileOpError):
    pass


class OutsideRoot(FileOpError):
    pass


class UnsafeName(FileOpError):
    pass


class Unsettled(FileOpError):
    """The files do not show how an interrupted operation ended, for example because a disk is not mounted."""


class RollbackConflict(FileOpError):
    pass


class UnsupportedFilesystem(FileOpError):
    pass


class CannotWrite(FileOpError):
    """The library refused a file. `code` is the errno."""

    def __init__(self, code: int) -> None:
        super().__init__(os.strerror(code))
        self.code = code


@dataclass(frozen=True)
class Entry:
    """A name in a folder that is held open. Its path is only for messages and for the text of a claim."""

    path: Path
    folder: int

    @property
    def name(self) -> str:
        return self.path.name


class Held:
    """The library folder and the folders of some files in it, held open until the end.

    What happens to their paths meanwhile redirects nothing. No link is followed to them, not even one that is
    the library folder itself, so its path must be the one it leads to.
    """

    def __init__(self, root: Path, files: Iterable[str | Path]) -> None:
        self._folders: dict[Path, int] = {}
        try:
            for folder in dict.fromkeys(Path(file).parent for file in files):
                if not folder.is_relative_to(root):
                    raise OutsideRoot("the path is outside the library folder")
                if root not in self._folders:
                    self._folders[root] = _open_folder(root)
                if folder not in self._folders:
                    self._folders[folder] = _open_folder(folder, above=root, held=self._folders[root])
        except BaseException:
            self.close()
            raise

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        while self._folders:
            os.close(self._folders.popitem()[1])

    def entry(self, file: str | Path) -> Entry:
        path = Path(file)
        return Entry(path, self._folders[path.parent])

    def are_in_place(self) -> bool:
        """Whether the paths still lead to these folders, which may have been moved out of the library."""
        return all(_leads_to(path, folder) for path, folder in self._folders.items())


def _open_folder(path: Path, *, above: Path = Path("/"), held: int | None = None) -> int:
    """Follows no link on the way from the folder `above`, so the folder is where its path says."""
    here = os.open("/" if held is None else ".", os.O_PATH | os.O_DIRECTORY, dir_fd=held)
    try:
        for part in path.relative_to(above).parts:
            if part == "..":
                raise OutsideRoot("the path is not a plain one")
            # O_PATH, because a folder on the way may allow passing through but not reading.
            below = os.open(part, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=here)
            os.close(here)
            here = below
        return os.open(".", os.O_RDONLY | os.O_DIRECTORY, dir_fd=here)
    except FileNotFoundError:
        raise FileOpError("the folder does not exist") from None
    except OSError as error:
        if error.errno in (errno.ENOTDIR, errno.ELOOP):
            raise OutsideRoot("the folder was replaced by a link or a file") from None
        raise
    finally:
        os.close(here)


def _leads_to(path: Path, folder: int) -> bool:
    try:
        found = _open_folder(path)
    except FileOpError:
        return False
    try:
        # Both are asked now: a share that merges disks may number a folder anew after a file was added.
        return os.path.samestat(os.fstat(found), os.fstat(folder))
    finally:
        os.close(found)


@dataclass(frozen=True)
class Fingerprint:
    size: int
    sha256: str


@contextlib.contextmanager
def _reading(file: Path | Entry) -> Iterator[BufferedReader]:
    path, folder = (file.name, file.folder) if isinstance(file, Entry) else (file, None)
    # O_NONBLOCK keeps a named pipe from blocking the open.
    try:
        handle = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    except OSError as error:
        if error.errno == errno.ELOOP:
            raise UnsafeName(f"{file.name} is a link") from None
        raise
    try:
        if not stat.S_ISREG(os.fstat(handle).st_mode):
            raise UnsafeName(f"{file.name} is not a regular file")
        with os.fdopen(handle, "rb", closefd=False) as content:
            yield content
    finally:
        os.close(handle)


def fingerprint(file: Path | Entry) -> Fingerprint:
    with _reading(file) as content:
        digest = hashlib.file_digest(content, "sha256").hexdigest()
        return Fingerprint(content.tell(), digest)


def is_beginning(entry: Entry, content: bytes) -> bool:
    """Whether the file has nothing that is not in `content` too, as one that was cut off while written."""
    with _reading(entry) as file:
        return content.startswith(file.read(len(content) + 1))


def move_no_replace(source: Entry, target: Entry) -> str:
    """Returns the method used. Never falls back to a plain rename alone, which would overwrite the target.

    The source must be a name only SubMon uses: a file saved there meanwhile could be deleted.
    """
    with _moving(source, target):
        try:
            _rename_no_replace(source, target)
            return "renameat2"
        except OSError as error:
            if error.errno not in _UNSUPPORTED:
                raise
        try:
            os.link(
                source.name,
                target.name,
                src_dir_fd=source.folder,
                dst_dir_fd=target.folder,
                follow_symlinks=False,
            )
        except OSError as error:
            if error.errno not in _UNSUPPORTED:
                raise
        else:
            os.unlink(source.name, dir_fd=source.folder)
            return "link"
        _claim(source, target)
        _swap(source, target)
        return "claim"


def take_aside(source: Entry, private: Entry) -> None:
    """Moves whatever has the source name at that moment to a name only SubMon uses.

    Claiming the private name first shows that the file can also be moved back.
    """
    with _moving(source, private):
        try:
            _rename_no_replace(source, private)
        except OSError as error:
            if error.errno not in _UNSUPPORTED:
                raise
            _claim(source, private)
            _swap(source, private)


def finish_claim(source: Entry, target: Entry) -> bool:
    """Completes a move that stopped after claiming the target name."""
    if not is_claim(source, target):
        return False
    with _moving(source, target):
        _swap(source, target)
    return True


def is_claim(source: Entry, target: Entry) -> bool:
    try:
        return os.readlink(target.name, dir_fd=target.folder) == _claim_text(source, target)
    except FileNotFoundError:
        return False
    except OSError as error:
        if error.errno == errno.EINVAL:
            return False
        raise


def _claim_text(source: Entry, target: Entry) -> str:
    """Names the move, and leads below a file, so that a program opening the claim fails and loses nothing."""
    return str(source.path.relative_to(target.path.parent, walk_up=True) / "claimed")


def _claim(source: Entry, target: Entry) -> None:
    try:
        os.symlink(_claim_text(source, target), target.name, dir_fd=target.folder)
    except OSError as error:
        if error.errno not in _UNSUPPORTED:
            raise
        raise UnsupportedFilesystem("this filesystem cannot move files without overwriting") from None


def _swap(source: Entry, target: Entry) -> None:
    if not is_claim(source, target):
        raise FileExistsError
    # A file that another program moves to this name at this very moment is lost.
    os.rename(source.name, target.name, src_dir_fd=source.folder, dst_dir_fd=target.folder)
    # A share that merges disks could keep showing the claim from another disk.
    if is_claim(source, target):
        raise FileOpError("the moved file did not replace the link that claimed its name")


def exists(entry: Entry) -> bool:
    """Unlike lexists, it does not report a file as missing when the disk could not be read."""
    try:
        os.stat(entry.name, dir_fd=entry.folder, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return True


@contextlib.contextmanager
def _moving(source: Entry, target: Entry) -> Iterator[None]:
    try:
        yield
    except FileExistsError:
        raise TargetExists(f"{target.name} already exists") from None
    os.fsync(target.folder)
    if source.folder != target.folder:
        os.fsync(source.folder)


def sync_folder(folder: Path) -> None:
    handle = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(handle)
    finally:
        os.close(handle)


def create_new(entry: Entry, *, private: bool = False) -> int:
    """An empty file, open for writing. Raises FileExistsError when the name is taken."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    return os.open(entry.name, flags, 0o600 if private else 0o666, dir_fd=entry.folder)


def fill(handle: int, content: bytes, like: os.stat_result | None = None) -> None:
    view = memoryview(content)
    while view:
        view = view[os.write(handle, view) :]
    if like:
        _copy_ownership(handle, like)
    os.fsync(handle)


def remove_opened(entry: Entry, handle: int) -> None:
    """Removes the name only while it still leads to the open file."""
    if os.path.samestat(os.stat(entry.name, dir_fd=entry.folder, follow_symlinks=False), os.fstat(handle)):
        os.unlink(entry.name, dir_fd=entry.folder)


def _copy_ownership(handle: int, like: os.stat_result) -> None:
    # Two steps, because a user may often give a file to another of its groups but never to another user.
    for owner, group in ((-1, like.st_gid), (like.st_uid, -1)):
        with contextlib.suppress(PermissionError):
            os.fchown(handle, owner, group)
    # Never the setuid and setgid bits: the new file may belong to a different user.
    mode = stat.S_IMODE(like.st_mode) & 0o777
    if os.fstat(handle).st_gid != like.st_gid:
        mode &= 0o707 | (mode & 0o007) << 3
    os.fchmod(handle, mode)


def _rename_no_replace(source: Entry, target: Entry) -> None:
    rename = getattr(ctypes.CDLL(None, use_errno=True), "renameat2", None)
    if rename is None:
        raise OSError(errno.ENOSYS, os.strerror(errno.ENOSYS))
    old, new = os.fsencode(source.name), os.fsencode(target.name)
    if rename(source.folder, old, target.folder, new, _RENAME_NOREPLACE):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))
