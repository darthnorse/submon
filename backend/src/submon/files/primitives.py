import contextlib
import ctypes
import errno
import hashlib
import os
import stat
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
    if not stat.S_ISREG(os.fstat(handle).st_mode):
        os.close(handle)
        raise UnsafeName(f"{path.name} is not a regular file")
    with os.fdopen(handle, "rb") as file:
        digest = hashlib.file_digest(file, "sha256").hexdigest()
        return Fingerprint(file.tell(), digest)


def move_no_replace(source: Path, target: Path) -> str:
    """Returns the method used. Never falls back to a plain rename, which would overwrite the target.

    The source must be a name only SubMon uses: the link method would delete a file saved there meanwhile.
    """
    try:
        try:
            _rename_no_replace(source, target)
            method = "renameat2"
        except OSError as error:
            if error.errno not in _UNSUPPORTED:
                raise
            os.link(source, target, follow_symlinks=False)
            source.unlink()
            method = "link"
    except FileExistsError:
        raise TargetExists(f"{target.name} already exists") from None
    except OSError as error:
        if error.errno in _UNSUPPORTED:
            raise UnsupportedFilesystem("this filesystem cannot move files without overwriting") from None
        raise
    sync_folder(target.parent)
    if source.parent != target.parent:
        sync_folder(source.parent)
    return method


def take_aside(source: Path, private: Path) -> None:
    """Moves whatever has the source name at that moment to a name only SubMon uses."""
    try:
        _rename_no_replace(source, private)
    except FileExistsError:
        raise TargetExists(f"{private.name} already exists") from None
    except OSError as error:
        if error.errno not in _UNSUPPORTED:
            raise
        _require_links(source, private)
        source.rename(private)
    sync_folder(private.parent)
    if source.parent != private.parent:
        sync_folder(source.parent)


def _require_links(source: Path, private: Path) -> None:
    """Without hard links the file could be taken aside but never put back."""
    try:
        os.link(source, private, follow_symlinks=False)
    except FileExistsError:
        raise TargetExists(f"{private.name} already exists") from None
    except OSError as error:
        if error.errno in _UNSUPPORTED:
            raise UnsupportedFilesystem("this filesystem cannot move files without overwriting") from None
        raise
    private.unlink()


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
    made = os.fstat(handle)
    if (made.st_uid, made.st_gid) != (like.st_uid, like.st_gid):
        with contextlib.suppress(PermissionError):
            os.fchown(handle, like.st_uid, like.st_gid)
    # Never the setuid and setgid bits: the new file may belong to a different user.
    os.fchmod(handle, stat.S_IMODE(like.st_mode) & 0o777)


def _rename_no_replace(source: Path, target: Path) -> None:
    rename = getattr(ctypes.CDLL(None, use_errno=True), "renameat2", None)
    if rename is None:
        raise OSError(errno.ENOSYS, os.strerror(errno.ENOSYS))
    if rename(_AT_FDCWD, os.fsencode(source), _AT_FDCWD, os.fsencode(target), _RENAME_NOREPLACE):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))
