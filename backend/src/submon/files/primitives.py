import contextlib
import ctypes
import errno
import hashlib
import os
import stat
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

_AT_FDCWD = -100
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


@dataclass(frozen=True)
class Fingerprint:
    size: int
    sha256: str


def fingerprint(path: Path) -> Fingerprint:
    # O_NONBLOCK keeps a named pipe from blocking the open.
    try:
        handle = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as error:
        if error.errno == errno.ELOOP:
            raise UnsafeName(f"{path.name} is a link") from None
        raise
    try:
        if not stat.S_ISREG(os.fstat(handle).st_mode):
            raise UnsafeName(f"{path.name} is not a regular file")
        with os.fdopen(handle, "rb", closefd=False) as file:
            digest = hashlib.file_digest(file, "sha256").hexdigest()
            return Fingerprint(file.tell(), digest)
    finally:
        os.close(handle)


def move_no_replace(source: Path, target: Path) -> str:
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
            os.link(source, target, follow_symlinks=False)
        except OSError as error:
            if error.errno not in _UNSUPPORTED:
                raise
        else:
            source.unlink()
            return "link"
        _claim(source, target)
        _swap(source, target)
        return "claim"


def take_aside(source: Path, private: Path) -> None:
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


def finish_claim(source: Path, target: Path) -> bool:
    """Completes a move that stopped after claiming the target name."""
    if not is_claim(source, target):
        return False
    with _moving(source, target):
        _swap(source, target)
    return True


def is_claim(source: Path, target: Path) -> bool:
    try:
        return target.readlink() == _claim_text(source, target)
    except FileNotFoundError:
        return False
    except OSError as error:
        if error.errno == errno.EINVAL:
            return False
        raise


def _claim_text(source: Path, target: Path) -> Path:
    """Names the move, and leads below a file, so that a program opening the claim fails and loses nothing."""
    return source.relative_to(target.parent, walk_up=True) / "claimed"


def _claim(source: Path, target: Path) -> None:
    try:
        target.symlink_to(_claim_text(source, target))
    except OSError as error:
        if error.errno not in _UNSUPPORTED:
            raise
        raise UnsupportedFilesystem("this filesystem cannot move files without overwriting") from None


def _swap(source: Path, target: Path) -> None:
    if not is_claim(source, target):
        raise FileExistsError
    # A file that another program moves to this name at this very moment is lost.
    source.rename(target)
    # A share that merges disks could keep showing the claim from another disk.
    if is_claim(source, target):
        raise FileOpError("the moved file did not replace the link that claimed its name")


def exists(path: Path) -> bool:
    """Unlike lexists, it does not report a file as missing when the disk could not be read."""
    try:
        os.lstat(path)
    except FileNotFoundError:
        return False
    return True


@contextlib.contextmanager
def _moving(source: Path, target: Path) -> Iterator[None]:
    try:
        yield
    except FileExistsError:
        raise TargetExists(f"{target.name} already exists") from None
    sync_folder(target.parent)
    if source.parent != target.parent:
        sync_folder(source.parent)


def sync_folder(folder: Path) -> None:
    handle = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(handle)
    finally:
        os.close(handle)


def write_new(path: Path, content: bytes, like: os.stat_result | None = None) -> None:
    handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600 if like else 0o666)
    try:
        view = memoryview(content)
        while view:
            view = view[os.write(handle, view) :]
        if like:
            _copy_ownership(handle, like)
        os.fsync(handle)
    finally:
        os.close(handle)
    sync_folder(path.parent)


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


def _rename_no_replace(source: Path, target: Path) -> None:
    rename = getattr(ctypes.CDLL(None, use_errno=True), "renameat2", None)
    if rename is None:
        raise OSError(errno.ENOSYS, os.strerror(errno.ENOSYS))
    if rename(_AT_FDCWD, os.fsencode(source), _AT_FDCWD, os.fsencode(target), _RENAME_NOREPLACE):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))
