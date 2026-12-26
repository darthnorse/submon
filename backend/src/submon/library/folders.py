import os
import re
from collections.abc import Sequence
from pathlib import Path, PurePath, PurePosixPath, PureWindowsPath

from submon.library.walk import skipped_everywhere

SAMPLE = 40
_DEPTH = 3
_WINDOWS = re.compile(r"[A-Za-z]:[\\/]|\\\\")


def to_relative(server_folder: str, file: str) -> PurePosixPath | None:
    """Where a file the media server names lies below one of its folders, or None when it is elsewhere."""
    flavor: type[PurePath] = PureWindowsPath if _WINDOWS.match(server_folder) else PurePosixPath
    try:
        parts = flavor(file).relative_to(flavor(server_folder)).parts
    except ValueError:
        return None
    return PurePosixPath(*parts) if parts and ".." not in parts else None


def suggest_folder(server_folder: str, files: Sequence[str], media: Path) -> Path | None:
    """The folder that holds the server's files here: at the same path, or at most three levels below `media`.

    None when no folder holds half of a sample, or when several hold equally many.
    """
    wanted = sample([path for file in files if (path := to_relative(server_folder, file))])
    if not wanted:
        return None
    same = Path(server_folder)
    if same.is_absolute() and enough(_count(same, wanted), len(wanted)):
        return same
    counts: dict[Path, int] = {}
    level = [media]
    for _ in range(_DEPTH + 1):
        below: list[Path] = []
        for folder in level:
            names, folders = _list(folder)
            below += folders
            if enough(sum(path.parts[0] in names for path in wanted), len(wanted)):
                counts[folder] = _count(folder, wanted)
        level = below
    best = max(counts.values(), default=0)
    holding = [folder for folder, count in counts.items() if count == best]
    return holding[0] if len(holding) == 1 and enough(best, len(wanted)) else None


def sample[T](items: Sequence[T]) -> list[T]:
    """At most 40 of the items, spread evenly."""
    count = min(len(items), SAMPLE)
    return [items[place * len(items) // count] for place in range(count)]


def enough(found: int, looked_for: int) -> bool:
    """Whether so much of a sample was found that it is the right folder."""
    return found * 2 >= looked_for


def exists(path: Path) -> bool:
    try:
        path.lstat()
    except OSError, ValueError:
        return False
    return True


def is_empty(folder: Path) -> bool:
    """Whether it holds nothing but what a system leaves on an empty disk. Raises OSError."""
    with os.scandir(folder) as entries:
        return all(skipped_everywhere(entry.name) for entry in entries)


def _count(folder: Path, files: Sequence[PurePosixPath]) -> int:
    return sum(exists(folder / file) for file in files)


def _list(folder: Path) -> tuple[set[str], list[Path]]:
    names: set[str] = set()
    folders: list[Path] = []
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                names.add(entry.name)
                if entry.is_dir(follow_symlinks=False) and not skipped_everywhere(entry.name):
                    folders.append(folder / entry.name)
    except OSError:
        pass
    return names, folders
