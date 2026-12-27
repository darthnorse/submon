import errno
import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from submon.db.engine import lock_writes
from submon.db.models import Health, MediaFile, Root, SubtitleFile, shown
from submon.library.folders import enough, exists, is_empty, sample, to_relative

type FolderProblem = Literal[
    "not_absolute",
    "missing",
    "not_a_folder",
    "unreadable",
    "already_added",
    "inside_another",
    "contains_another",
    "empty",
    "few_files_found",
    "few_compared",
    "not_in_sample",
    "nothing_to_compare",
    "server_folder_added",
    "other_kind",
]
"""Why a folder cannot be a root, or not without the owner's word. The API finds the last five."""

type WriteProblem = Literal[
    "folder_read_only",
    "folder_not_permitted",
    "disk_full",
    "folder_not_supported",
    "folder_not_writable",
    "folder_elsewhere",
    "unfinished_changes",
]
"""Why SubMon cannot save files in a folder."""

_EXAMPLES = 3


@dataclass(frozen=True)
class RootCheck:
    ok: bool
    problem: FolderProblem | None
    sampled: int
    found: int
    examples: tuple[str, ...]
    """Some of the sampled files that were not found, for display."""
    writable: bool


def check_new_root(
    path: Path, existing: Sequence[Path], server_folder: str, files: Sequence[str]
) -> RootCheck:
    """`files` are the paths the media server gives; those outside `server_folder` are ignored."""
    if problem := _problem(path, existing):
        return RootCheck(False, problem, 0, 0, (), False)
    wanted = sample([file for name in files if (file := to_relative(server_folder, name))])
    absent = [file for file in wanted if not exists(path / file)]
    found = len(wanted) - len(absent)
    ok = enough(found, len(wanted))
    return RootCheck(
        ok=ok,
        problem=None if ok else "few_files_found",
        sampled=len(wanted),
        found=found,
        examples=tuple(shown(os.fsencode(file)) for file in absent[:_EXAMPLES]),
        writable=os.access(path, os.W_OK),
    )


def without_dots(path: Path) -> Path:
    """The same folder without `..` in its path, which after a link does not lead back to where it is."""
    # Python keeps two slashes at the beginning.
    parts = Path("/" + str(path).lstrip("/")).parts if path.is_absolute() else path.parts
    if ".." not in parts:
        return Path(*parts)
    end = len(parts) - parts[::-1].index("..")
    try:
        return Path(*parts[:end]).resolve(strict=True).joinpath(*parts[end:])
    except OSError, ValueError:
        return path


def check_health(db: Session, root: Root) -> Health:
    """Looks whether the root is still the folder it was, and stores the answer on it. The caller commits."""
    health, detail = health_of(root.raw_path, lambda: known_files(db, root))
    set_health(db, root, health, detail)
    return health


def set_health(db: Session, root: Root, health: Health, detail: str | None) -> None:
    """The one place that changes it, because only the files of a healthy root count in the coverage."""
    # Somebody else may have changed it since `root` was loaded, as a look at the disk takes a while.
    lock_writes(db)
    before = db.scalar(select(Root.health).where(Root.id == root.id))
    if (before is Health.OK) is not (health is Health.OK):
        db.execute(update(MediaFile).where(MediaFile.root_id == root.id).values(coverage_stale=True))
    # Not through `root`, which would leave out what it takes for unchanged.
    db.execute(update(Root).where(Root.id == root.id).values(health=health, health_detail=detail))


def known_files(db: Session, root: Root) -> list[bytes]:
    return sorted(
        raw_path
        for model in (MediaFile, SubtitleFile)
        for raw_path in db.scalars(
            select(model.raw_path).where(model.root_id == root.id, model.missing_since.is_(None))
        )
    )


def look_for(root: bytes, files: Sequence[bytes]) -> tuple[list[bytes], list[bytes]]:
    """Of a sample: those that exist and those that do not. Those that cannot be looked at are in neither."""
    present: list[bytes] = []
    absent: list[bytes] = []
    for file in sample(files):
        try:
            os.lstat(root + b"/" + file)
        except FileNotFoundError, NotADirectoryError:
            absent.append(file)
        except OSError:
            continue
        else:
            present.append(file)
    return present, absent


_NO_ANSWER = "The disk or share does not answer or gives errors."
_NOT_ALLOWED = "SubMon may not read the folder. Check its permissions."
_UNAVAILABLE = {
    errno.ENOENT: "The folder is not there. Is its disk or share mounted?",
    errno.ENOTDIR: "This is not a folder.",
    errno.EACCES: _NOT_ALLOWED,
    errno.EPERM: _NOT_ALLOWED,
    errno.EIO: _NO_ANSWER,
    errno.ENXIO: _NO_ANSWER,
    errno.ENODEV: _NO_ANSWER,
    errno.ESTALE: _NO_ANSWER,
    errno.ETIMEDOUT: _NO_ANSWER,
    errno.ENOTCONN: _NO_ANSWER,
    errno.ECONNREFUSED: _NO_ANSWER,
    errno.ECONNRESET: _NO_ANSWER,
    errno.ECONNABORTED: _NO_ANSWER,
    errno.ENETDOWN: _NO_ANSWER,
    errno.ENETUNREACH: _NO_ANSWER,
    errno.EHOSTDOWN: _NO_ANSWER,
    errno.EHOSTUNREACH: _NO_ANSWER,
    errno.EREMOTEIO: _NO_ANSWER,
}


def health_of(raw_path: bytes, files: Callable[[], Sequence[bytes]]) -> tuple[Health, str | None]:
    """`files` gives those that are known, and is only asked when the folder has something in it."""
    try:
        empty = is_empty(Path(os.fsdecode(raw_path)))
    except OSError as error:
        return Health.UNAVAILABLE, _UNAVAILABLE.get(error.errno or 0, "The folder cannot be read.")
    if empty:
        return Health.EMPTY, "The folder is empty."
    known = files()
    if not known:
        return Health.OK, None
    present, absent = look_for(raw_path, known)
    if not present and not absent:
        return Health.UNAVAILABLE, "None of the known files can be looked at."
    looked_at = len(present) + len(absent)
    if not enough(len(present), looked_at):
        return Health.UNRECOGNIZED, f"Only {len(present)} of {looked_at} known files were found."
    return Health.OK, None


def _problem(path: Path, existing: Sequence[Path]) -> FolderProblem | None:
    if not path.is_absolute():
        return "not_absolute"
    try:
        if not path.is_dir():
            return "not_a_folder" if path.exists() else "missing"
        empty = is_empty(path)
    except OSError:
        return "unreadable"
    for other in existing:
        if overlap := _overlap(path, other):
            return overlap
    return "empty" if empty else None


def _overlap(path: Path, other: Path) -> FolderProblem | None:
    above, above_other = _lineage(path), _lineage(other)
    if _same(above[0], above_other[0]):
        return "already_added"
    if any(_same(folder, above_other[0]) for folder in above):
        return "inside_another"
    return "contains_another" if any(_same(above[0], folder) for folder in above_other) else None


type _Place = tuple[Path, os.stat_result | None]


def _lineage(path: Path) -> list[_Place]:
    path = path.resolve()
    return [(folder, _status(folder)) for folder in (path, *path.parents)]


def _status(folder: Path) -> os.stat_result | None:
    try:
        return folder.stat()
    except OSError:
        return None


def _same(one: _Place, other: _Place) -> bool:
    """A folder mounted at two paths has one identity, though its paths differ."""
    if one[0] == other[0]:
        return True
    return one[1] is not None and other[1] is not None and os.path.samestat(one[1], other[1])
