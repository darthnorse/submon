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
    """Returns the method used. Never falls back to a plain rename, which would overwrite the target.

    The source must be a name only SubMon uses: a file saved there meanwhile would be deleted.
    """
    method = "renameat2"
    with _moving(source, target):
        try:
            _rename_no_replace(source, target)
        except OSError as error:
            if error.errno not in _UNSUPPORTED:
                raise
            method = _link_or_copy(source, target)
            source.unlink()
    return method


def take_aside(source: Path, private: Path) -> None:
    """Moves whatever has the source name at that moment to a name only SubMon uses."""
    with _moving(source, private):
        try:
            _rename_no_replace(source, private)
        except OSError as error:
            if error.errno not in _UNSUPPORTED:
                raise
            if os.path.lexists(private):
                raise FileExistsError from None
            source.rename(private)


def _link_or_copy(source: Path, target: Path) -> str:
    try:
        os.link(source, target, follow_symlinks=False)
    except OSError as error:
        if error.errno not in _UNSUPPORTED:
            raise
    else:
        return "link"
    if source.is_symlink():
        target.symlink_to(source.readlink())
        return "copy"
    content = source.read_bytes()
    write_new(target, content, source.stat(), keep_time=True)
    # Another program may have saved its own file under the claimed name; then that one counts.
    if target.is_symlink() or target.read_bytes() != content:
        raise FileExistsError
    return "copy"


def finish_copy(source: Path, target: Path) -> None:
    """Completes a target whose copy was interrupted. Any other file is left as it is."""
    try:
        if not stat.S_ISREG(os.lstat(source).st_mode):
            return
        handle = os.open(target, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return
    except OSError as error:
        if error.errno == errno.ELOOP:
            return
        raise
    try:
        content, like, found = source.read_bytes(), source.stat(), os.fstat(handle)
        if not stat.S_ISREG(found.st_mode) or os.path.samestat(like, found) or found.st_size > len(content):
            return
        with os.fdopen(handle, "rb", closefd=False) as file:
            begun = file.read()
        if content.startswith(begun):
            os.lseek(handle, len(begun), os.SEEK_SET)
            _fill(handle, content[len(begun) :], like, keep_time=True)
    finally:
        os.close(handle)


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


def write_new(
    path: Path, content: bytes, like: os.stat_result | None = None, *, keep_time: bool = False
) -> None:
    handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600 if like else 0o666)
    try:
        _fill(handle, content, like, keep_time=keep_time)
    except OSError:
        with contextlib.suppress(OSError):
            if os.path.samestat(os.lstat(path), os.fstat(handle)):
                path.unlink()
        raise
    finally:
        os.close(handle)
    sync_folder(path.parent)


def _fill(handle: int, content: bytes, like: os.stat_result | None, *, keep_time: bool) -> None:
    view = memoryview(content)
    while view:
        view = view[os.write(handle, view) :]
    if like:
        _copy_ownership(handle, like)
        if keep_time:
            os.utime(handle, ns=(like.st_atime_ns, like.st_mtime_ns))
    os.fsync(handle)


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
