import hashlib
import json
import re
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any, Literal, Protocol

type Kind = Literal["movie", "series"]
type ServerKind = Literal["plex", "jellyfin", "emby"]
type ErrorCode = Literal["unreachable", "refused", "wrong_server", "bad_answer", "busy"]

ID_FORMS = {"imdb": re.compile(r"tt\d+"), "tmdb": re.compile(r"\d+"), "tvdb": re.compile(r"\d+")}
"""Every kind of id SubMon uses. `media_title` has a column for each, such as `imdb_id`."""

_IMAGES = {
    ".jpg": re.compile(rb"\xff\xd8\xff"),
    ".png": re.compile(rb"\x89PNG\r\n\x1a\n"),
    ".webp": re.compile(rb"RIFF.{4}WEBP", re.DOTALL),
}


@dataclass(frozen=True)
class ServerInfo:
    name: str
    id: str


@dataclass(frozen=True)
class Library:
    id: str
    name: str
    kind: Kind
    folders: tuple[str, ...]


@dataclass(frozen=True)
class Title:
    ref: str
    kind: Kind
    name: str
    year: int | None
    ids: Mapping[str, str]
    """By their kind, as in `ID_FORMS`."""
    summary: str | None
    poster: str | None
    background: str | None
    version: str
    """Differs whenever something else here, or an image, may have changed."""


@dataclass(frozen=True)
class Entry:
    file: str
    title_ref: str
    season: int | None
    episode: int | None
    episode_name: str | None


class ServerError(Exception):
    """The message can be shown to the owner: it never contains the token."""

    def __init__(self, code: ErrorCode, message: str) -> None:
        super().__init__(message)
        self.code = code


class MediaServer(Protocol):
    """Every method raises ServerError. A list is read to its end before its first item is given."""

    def check(self) -> ServerInfo: ...

    def libraries(self) -> list[Library]:
        """Movie and show libraries only."""
        ...

    def mixed_libraries(self) -> list[str]:
        """Names of the libraries that hold movies and shows together, which SubMon cannot read."""
        ...

    def titles(self, library: Library) -> Iterator[Title]: ...

    def entries(self, library: Library) -> Iterator[Entry]:
        """One for each file and movie or episode."""
        ...

    def unaccounted(self, library: Library) -> int:
        """How many items the server counts in this library but did not list when it was last read."""
        ...

    def image(self, ref: str, *, width: int) -> bytes:
        """For a poster or background of a title. It may be wider when the server does not resize it."""
        ...


def connect(kind: ServerKind, address: str, token: str) -> MediaServer:
    from submon.servers.jellyfin import Emby, Jellyfin
    from submon.servers.plex import Plex

    servers: dict[ServerKind, Callable[[str, str], MediaServer]]
    servers = {"plex": Plex, "jellyfin": Jellyfin, "emby": Emby}
    return servers[kind](address, token)


def make_title(
    *,
    ref: str,
    kind: Kind,
    name: str | None,
    year: int | None,
    ids: Mapping[str, str],
    summary: str | None,
    poster: str | None,
    background: str | None,
    updated: int | None = None,
) -> Title:
    ids = {name: ids[name] for name, form in ID_FORMS.items() if name in ids and form.fullmatch(ids[name])}
    content = json.dumps([name, year, ids, summary, poster, background, updated])
    version = hashlib.sha256(content.encode()).hexdigest()
    return Title(ref, kind, name or "", year, ids, summary, poster, background, version)


def rows(container: Mapping[str, Any], name: str) -> list[dict[str, Any]]:
    found = container.get(name)
    if found is None:
        return []
    if not isinstance(found, list) or not all(isinstance(row, dict) for row in found):
        raise ServerError("bad_answer", "The media server sent a list SubMon does not understand.")
    return found


def image_ending(content: bytes) -> str:
    """The ending for the file name of an image, by its first bytes."""
    for ending, signature in _IMAGES.items():
        if signature.match(content):
            return ending
    raise ServerError("bad_answer", "The media server sent something that is not an image.")


def with_a_title(found: list[list[Entry] | None]) -> Iterator[Entry]:
    """None stands for an episode without a show. If all are, the server did not send what was asked."""
    if found and all(entries is None for entries in found):
        raise ServerError("bad_answer", "The media server did not say which shows its episodes belong to.")
    for entries in found:
        yield from entries or ()


def count_unaccounted(library: Library, titles: int, entries: int) -> int:
    """Both lists of a movie library have the same items, those of a show library do not."""
    return max(titles, entries) if library.kind == "movie" else titles + entries


def text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    # JSON can carry half a surrogate pair, which no database or web page accepts.
    return value.encode(errors="replace").decode().strip() or None


def path(value: object) -> str | None:
    """Unlike other text, a file name may begin or end with a space."""
    return value.encode(errors="replace").decode() if isinstance(value, str) and value else None


def identifier(value: object) -> str:
    number = whole(value)
    found = text(value) if number is None else str(number)
    if found is None:
        raise ServerError("bad_answer", "The media server sent an item without an id.")
    return found


def whole(value: object, *, least: int = 0) -> int | None:
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,15}", value):
        value = int(value)
    if not isinstance(value, int) or isinstance(value, bool):
        return None
    return value if least <= value < 10**15 else None
