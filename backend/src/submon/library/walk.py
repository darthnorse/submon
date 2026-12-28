import os
import stat
from collections.abc import Callable, Collection, Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath
from typing import BinaryIO, Literal

from submon.extensions import SUBTITLES, VIDEOS
from submon.kinds import MediaKind
from submon.names.fold import same_name

_SYSTEM_NAMES = frozenset({"@eadir", "#recycle", "$recycle.bin", "lost+found", "plex versions"})
_UNFINISHED = (".part", ".partial", ".!qb")
_EXTRAS = frozenset(
    {
        "extras", "featurettes", "trailers", "behind the scenes", "deleted scenes", "interviews",
        "scenes", "shorts", "other", "sample",
    }
)  # fmt: skip
_EXTRA_ENDINGS = ("-trailer", "-sample")
# The others Jellyfin documents. A film's own name can end like this, so they count only beside a film. They
# do not count in a library of shows, where one episode is beside the others: "S01E01 - The Trailer".
_ENDINGS_BESIDE_A_FILM = (
    ".trailer", "_trailer", " trailer", ".sample", "_sample", " sample", "-scene", "-clip", "-interview",
    "-behindthescenes", "-deleted", "-deletedscene", "-featurette", "-short", "-other", "-extra",
)  # fmt: skip
_INT64 = 2**63 - 1

type Position = tuple[bytes, ...]


@dataclass(frozen=True)
class Found:
    name: str
    size: int
    mtime_ns: int
    kind: Literal["video", "subtitle"]


@dataclass(frozen=True)
class Folder:
    path: PurePosixPath
    files: tuple[Found, ...]
    links: int
    error: str | None
    """Set when something in the folder could not be read, so what is not listed may still be there."""
    vanished: bool = False
    """The error is that the folder is no longer where its parent listed it."""
    left_out: frozenset[str] = frozenset()
    """Files that are there but belong to a trailer or the like, which only the files beside them show."""


class NotAsSeen(Exception):
    """The file cannot be looked at, or is no longer the one a scan saw, so what was read does not count."""

    def __init__(self, *, gone: bool) -> None:
        super().__init__("gone" if gone else "changed")
        self.gone = gone


@dataclass(frozen=True)
class Seen:
    """A file as a scan saw it."""

    path: Path
    size: int
    mtime_ns: int

    def read[T](self, how: Callable[[Path], T]) -> T:
        """Raises NotAsSeen, whatever `how` gave, when the file was not the same all the while."""
        self._check()
        try:
            return how(self.path)
        finally:
            self._check()

    def _check(self) -> None:
        try:
            now = size_and_time(self.path.lstat())
        except OSError:
            raise NotAsSeen(gone=True) from None
        if now != (self.size, self.mtime_ns):
            raise NotAsSeen(gone=False)


@contextmanager
def open_seen(root: bytes, raw_path: bytes, size: int, mtime_ns: int) -> Iterator[BinaryIO]:
    """For reading, and only while it is the file that a scan saw. Raises OSError or NotAsSeen.

    Opens each folder from the one above it, because any of them could have become a link elsewhere.
    """
    opened = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for name in raw_path.split(b"/"):
            # A pipe would otherwise wait for somebody who writes to it.
            inside = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=opened)
            os.close(opened)
            opened = inside
        _require_same(opened, size, mtime_ns)
        with os.fdopen(os.dup(opened), "rb") as file:
            yield file
        _require_same(opened, size, mtime_ns)
    finally:
        os.close(opened)


def _require_same(file: int, size: int, mtime_ns: int) -> None:
    status = os.fstat(file)
    if not stat.S_ISREG(status.st_mode) or size_and_time(status) != (size, mtime_ns):
        raise NotAsSeen(gone=False)


class Rules:
    """Decides by name alone what a scan leaves out."""

    def __init__(self, exclusions: Sequence[str]) -> None:
        patterns = [same_name(pattern.strip()) for pattern in exclusions]
        self._names = [p.rstrip("/") for p in patterns if p.rstrip("/") and "/" not in p.rstrip("/")]
        self._paths = [p.strip("/") for p in patterns if "/" in p.rstrip("/")]

    def skip(self, position: Position, *, folder: bool) -> bool:
        """Judges the last name of a path below the root, not the folders above it."""
        parts = [same_name(os.fsdecode(part)) for part in position]
        name = parts[-1]
        if skipped_everywhere(name):
            return True
        if len(parts) > 1 and (name in _EXTRAS if folder else _stem(name).endswith(_EXTRA_ENDINGS)):
            return True
        return any(fnmatchcase(name, pattern) for pattern in self._names) or any(
            fnmatchcase("/".join(parts), pattern) for pattern in self._paths
        )

    def skip_file(self, position: Position) -> bool:
        """Judges a file together with the folders above it."""
        above = (position[:end] for end in range(1, len(position)))
        return any(self.skip(folder, folder=True) for folder in above) or self.skip(position, folder=False)


def skipped_everywhere(name: str) -> bool:
    name = name.casefold()
    return name.startswith(".") or name in _SYSTEM_NAMES or name.endswith(_UNFINISHED)


def walk(
    root: Path,
    kind: MediaKind,
    exclusions: Sequence[str],
    *,
    after: PurePosixPath | None = None,
    within: Sequence[PurePosixPath] | None = None,
) -> Iterator[Folder]:
    """Lists the folders below `root`, and `root` itself, each before those inside it, in order of name.

    With `after`, only the folders later in that order are given. The ones above `after` are listed again
    to find those, and given only when they can no longer be read. With `within`, only
    those folders are given and what is inside them, and again the ones above that can no longer be read.
    """
    rules = Rules(exclusions)
    wanted = None if within is None else [position_of(folder) for folder in within]
    start = None if after is None else position_of(after)
    waiting: list[Position] = [()]
    while waiting:
        position = waiting.pop()
        folder, inside = _read(os.fsencode(root), position, rules, kind)
        is_wanted = wanted is None or any(position[: len(each)] == each for each in wanted)
        if (is_wanted and (start is None or position > start)) or folder.error:
            yield folder
        if wanted is not None and not is_wanted:
            inside = [child for child in inside if any(child == each[: len(child)] for each in wanted)]
        if start is not None:
            inside = [child for child in inside if child > start or child == start[: len(child)]]
        waiting += sorted(inside, reverse=True)


class SecondLook:
    """Reads single folders as `walk` would. The folders above them are read only once.

    It goes by the names in each listing: where letter case is ignored, a path with an old name still opens.
    """

    def __init__(self, root: Path, kind: MediaKind, exclusions: Sequence[str]) -> None:
        self._kind = kind
        self._root = os.fsencode(root)
        self._rules = Rules(exclusions)
        self._inside: dict[Position, tuple[str | None, frozenset[Position]]] = {}

    def at(self, folder: PurePosixPath) -> Folder:
        """Gives the folder empty when `walk` would not reach it."""
        position = position_of(folder)
        for end in range(len(position)):
            above = position[:end]
            if above not in self._inside:
                read, inside = _read(self._root, above, self._rules, self._kind)
                self._inside[above] = read.error, frozenset(inside)
            error, below = self._inside[above]
            if position[: end + 1] not in below:
                return Folder(folder, (), 0, error)
        return _read(self._root, position, self._rules, self._kind)[0]


def position_of(folder: PurePosixPath) -> Position:
    return tuple(os.fsencode(part) for part in folder.parts)


def _read(root: bytes, position: Position, rules: Rules, library: MediaKind) -> tuple[Folder, list[Position]]:
    files: list[Found] = []
    inside: list[Position] = []
    extras: set[str] = set()
    links = 0
    problem: str | None = None
    vanished = False
    try:
        with os.scandir(b"/".join((root, *position))) as entries:
            for entry in entries:
                child = (*position, entry.name)
                name = os.fsdecode(entry.name)
                try:
                    if entry.is_symlink():
                        links += not rules.skip(child, folder=False)
                    elif entry.is_dir(follow_symlinks=False):
                        if not rules.skip(child, folder=True):
                            inside.append(child)
                    elif kind := _kind(name):
                        if rules.skip(child, folder=False):
                            if (stem := same_name(_stem(name))).endswith(_EXTRA_ENDINGS):
                                extras.add(stem)
                        elif entry.is_file(follow_symlinks=False):
                            size, time = size_and_time(entry.stat(follow_symlinks=False))
                            files.append(Found(name, size, time, kind))
                except FileNotFoundError:
                    continue
                except OSError as error:
                    problem = _reason(error)
    except OSError as error:
        problem = _reason(error)
        vanished = isinstance(error, FileNotFoundError | NotADirectoryError)
    if position and library is MediaKind.MOVIE:
        extras |= _beside_a_film(files, unsure=problem is not None)
    left_out = _of_extras(files, extras)
    kept = (file for file in files if file.name not in left_out)
    ordered = tuple(sorted(kept, key=lambda file: os.fsencode(file.name)))
    path = PurePosixPath(*(os.fsdecode(part) for part in position))
    return Folder(path, ordered, links, problem, vanished, left_out), inside


def extras_beside_films(listed: Iterable[bytes], present: Iterable[bytes]) -> set[bytes]:
    """Of the paths a media server lists in a movie library: those a scan leaves out beside a present film."""
    films = {path.rpartition(b"/")[0] for path in present if not _named_like_an_extra(os.fsdecode(path))}
    films.discard(b"")
    return {
        path
        for path in listed
        if path.rpartition(b"/")[0] in films and _named_like_an_extra(os.fsdecode(path))
    }


def _named_like_an_extra(name: str) -> bool:
    return same_name(_stem(name)).endswith(_ENDINGS_BESIDE_A_FILM)


def _beside_a_film(files: Sequence[Found], *, unsure: bool) -> set[str]:
    """The names of extras. `unsure` says that the folder may hold a film that is not in `files`."""
    if unsure or any(file.kind == "video" and not _named_like_an_extra(file.name) for file in files):
        return {same_name(_stem(file.name)) for file in files if _named_like_an_extra(file.name)}
    return set()


def _of_extras(files: Sequence[Found], extras: Collection[str]) -> frozenset[str]:
    # "Film-trailer.en.srt" would otherwise count for "Film".
    prefixes = tuple(f"{stem}." for stem in extras)
    return frozenset(
        file.name
        for file in files
        if same_name(_stem(file.name)) in extras
        or (file.kind == "subtitle" and same_name(file.name).startswith(prefixes))
    )


def size_and_time(status: os.stat_result) -> tuple[int, int]:
    # Some filesystems keep times that a database column cannot.
    return status.st_size, max(-_INT64, min(status.st_mtime_ns, _INT64))


def _kind(name: str) -> Literal["video", "subtitle"] | None:
    extension = name.rpartition(".")[2].lower()
    if extension in VIDEOS:
        return "video"
    return "subtitle" if extension in SUBTITLES else None


def _stem(name: str) -> str:
    return name.rpartition(".")[0]


def _reason(error: OSError) -> str:
    return error.strerror or "unknown error"
