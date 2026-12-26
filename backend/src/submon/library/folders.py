import os
import re
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from pathlib import Path, PurePath, PurePosixPath, PureWindowsPath

from submon.library.walk import skipped_everywhere

SAMPLE = 40
MOST_LOOKS = 8
"""How many looks at folders can be under way, with those that never end."""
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


class TooSlow(Exception):
    """No answer within the time, or too many looks before this one never ended."""


class Looks:
    """Looks at folders in threads of their own. A share whose machine is off can hold one for ever."""

    def __init__(self, most: int = MOST_LOOKS) -> None:
        self._free = threading.BoundedSemaphore(most)

    def run[T](self, look: Callable[[Callable[[], bool]], T], *, within: float) -> T:
        """`look` is given a function that says whether nobody waits any more. Raises TooSlow."""
        if within <= 0 or not self._free.acquire(blocking=False):
            raise TooSlow
        ended, late = threading.Event(), threading.Event()
        results: list[T] = []
        errors: list[Exception] = []

        def run() -> None:
            try:
                results.append(look(late.is_set))
            except Exception as error:
                errors.append(error)
            finally:
                self._free.release()
                ended.set()

        try:
            # The program can end while one of these still waits.
            threading.Thread(target=run, name="look", daemon=True).start()
        except RuntimeError:
            self._free.release()
            raise TooSlow from None
        if not ended.wait(within):
            late.set()
            raise TooSlow
        if errors:
            raise errors[0]
        return results[0]


def suggest_folders(
    asked: Sequence[tuple[str, Sequence[str]]], media: Path, *, stopped: Callable[[], bool] = lambda: False
) -> Iterator[tuple[int, Path | None]]:
    """For each server folder with its files, by its place in `asked`, the folder that holds them here.

    That is the same path, or a folder at most three levels below `media`. None when no folder holds half of
    a sample, or when several hold equally many. Each comes as soon as it is clear, so that it is known
    although another folder never answers. It comes again when a folder beside it changes that.
    """
    wanted: dict[int, list[PurePosixPath]] = {}
    for number, (server_folder, files) in enumerate(asked):
        paths = sample([path for file in files if (path := to_relative(server_folder, file))])
        same = Path(server_folder)
        if paths and not (same.is_absolute() and enough(_count(same, paths), len(paths))):
            wanted[number] = paths
        else:
            yield number, same if paths else None
    counts: dict[int, dict[Path, int]] = {number: {} for number in wanted}
    level = [media]
    for _ in range(_DEPTH + 1):
        below: list[Path] = []
        clear: set[int] = set()
        for folder in level if wanted else ():
            if stopped():
                return
            names, folders = _list(folder)
            below += folders
            for number, paths in wanted.items():
                if enough(sum(path.parts[0] in names for path in paths), len(paths)):
                    count = counts[number][folder] = _count(folder, paths)
                    # Some files may have been removed since the server looked.
                    if count * 10 >= len(paths) * 9:
                        clear.add(number)
                        yield number, _best(counts[number], len(paths))
        for number in clear:
            del wanted[number]
        level = below
    for number, paths in wanted.items():
        yield number, _best(counts[number], len(paths))


def _best(counts: Mapping[Path, int], looked_for: int) -> Path | None:
    best = max(counts.values(), default=0)
    holding = [folder for folder, count in counts.items() if count == best]
    return holding[0] if len(holding) == 1 and enough(best, looked_for) else None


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
    return names, sorted(folders)
