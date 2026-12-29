import hashlib
import json
import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, Protocol

from submon.kinds import Form, MediaKind, ServerKind

if TYPE_CHECKING:
    from submon.servers.jellyfin import Jellyfin
    from submon.servers.plex import Plex

type ErrorCode = Literal[
    "unreachable",
    "refused",
    "wrong_server",
    "bad_answer",
    "busy",
    "another_server",
    "not_administrator",
    "encryption_required",
]
"""`wrong_server` is not one of the kind that was chosen. `another_server` is, but not the connected one.
The last two only come from signing in. `not_administrator`: the user may not see every library or file
path. `encryption_required`: the address is a plain one, which this Plex server does not allow."""

ID_FORMS = {"imdb": re.compile(r"tt\d+"), "tmdb": re.compile(r"\d+"), "tvdb": re.compile(r"\d+")}
"""Every kind of id SubMon uses. `media_title` has a column for each, such as `imdb_id`."""

IMAGES = {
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
    kind: MediaKind
    folders: tuple[str, ...]


@dataclass(frozen=True)
class Size:
    titles: int
    episodes: int | None
    """None for movies."""


@dataclass(frozen=True)
class Title:
    ref: str
    name: str
    year: int | None
    ids: Mapping[str, str]
    """By their kind, as in `ID_FORMS`."""
    summary: str | None
    poster: str | None
    background: str | None
    version: str
    """Differs whenever something else here, or an image, may have changed."""


TEXTS = {"srt": "srt", "subrip": "srt", "ass": "ass", "ssa": "ssa", "vtt": "vtt", "webvtt": "vtt"}
"""The endings of the subtitles that are text, by what the servers call their format."""


@dataclass(frozen=True)
class ServerSubtitle:
    """A text that the server has for a video and that is not inside it."""

    ref: str
    """What `MediaServer.subtitle` takes."""
    tag: str | None
    title: str | None
    form: Form
    ending: str
    apart: bool
    """Whether the server says that it is not beside the video. Plex cannot tell."""


@dataclass(frozen=True)
class Entry:
    file: str
    title_ref: str
    season: int | None
    episode: int | None
    episode_name: str | None
    subtitles: tuple[ServerSubtitle, ...] = ()


@dataclass(frozen=True)
class Newest:
    """A video that was added not long ago."""

    file: str
    size: int | None


@dataclass(frozen=True)
class LeftOut:
    """A library SubMon does not read."""

    name: str
    reason: Literal["mixed", "other_kind"]
    """"mixed" holds movies and shows together, "other_kind" neither, such as music."""


class ServerError(Exception):
    """The message can be shown to the owner: it never contains the token."""

    def __init__(self, code: ErrorCode, message: str) -> None:
        super().__init__(message)
        self.code = code


class UntrustedCertificate(ServerError):
    """Something speaks TLS there, but cannot show that it is the server."""

    def __init__(self, address: str) -> None:
        super().__init__("unreachable", f"The certificate of {address} could not be verified.")
        self.address = address
        self.asked = address
        """The address that led there. Without encryption it was asked already, so that typing it does not
        help. An encrypted one can work when it is typed without."""

    def with_advice(self, *, encrypted_only: bool) -> ServerError:
        advice = (
            "Give the server a trusted one, or type the address with http:// to connect without encryption."
        )
        if self.asked.startswith("http:"):
            advice = "Give the server a trusted one, or stop it from sending visitors to this address."
        elif self.asked != self.address:
            advice = (
                "Give the server a trusted one, stop it from sending visitors to this address, or type yours "
                "with http:// to connect without encryption."
            )
        if encrypted_only:
            advice = (
                "This server only allows encrypted connections: give it a trusted one, or use the address "
                "from Plex's list."
            )
        return ServerError(self.code, f"{self} {advice}")


def another_server() -> ServerError:
    return ServerError("another_server", "A different media server answers at this address.")


def must_be(server: MediaServer, id: str) -> ServerInfo:
    """Raises ServerError unless the server with this id still answers there."""
    info = server.check()
    if info.id != id:
        raise another_server()
    return info


def lost_token() -> ServerError:
    return ServerError("refused", "SubMon can no longer read the stored token of this server. Sign in again.")


class MediaServer(Protocol):
    """Every method raises ServerError. A list is read to its end before its first item is given."""

    def check(self) -> ServerInfo: ...

    def libraries(self) -> list[Library]:
        """Movie and show libraries only."""
        ...

    def left_out(self) -> list[LeftOut]:
        """The libraries that `libraries` does not give."""
        ...

    def size(self, library: Library, *, within: float) -> Size | None:
        """As the server counts, in at most so many seconds. None when what it says cannot be right."""
        ...

    def titles(self, library: Library) -> Iterator[Title]: ...

    def entries(self, library: Library) -> Iterator[Entry]:
        """One for each file and movie or episode."""
        ...

    def newest(self, library: Library, most: int = 100) -> list[Newest]:
        """The files of the movies or episodes that were added last, in one request."""
        ...

    def sample_files(self, library: Library) -> Iterator[list[str]]:
        """Page by page all files of the library, some twice. Every request comes when its page is taken.

        The first pages are few and short and come from places spread over the whole list. The later ones
        are spread too, so that a part of the list is reached long before the end."""
        ...

    def unaccounted(self, library: Library) -> int:
        """How many items the server counts in this library but did not list when it was last read."""
        ...

    def subtitle(self, ref: str) -> bytes:
        """The whole text of one that `entries` gave. NotFound when it is gone."""
        ...

    def image(self, ref: str, *, width: int) -> bytes:
        """For a poster or background of a title. It may be wider when the server does not resize it."""
        ...


def connect(kind: ServerKind, address: str, token: str | None, *, within: float | None = None) -> MediaServer:
    """`within` is for a page that waits: so many seconds from now, every request ends and none is sent.

    Raises ServerError without a usable token. None is a stored one that cannot be decrypted."""
    if token is None:
        raise lost_token()
    return _client(kind, address, token, within)


def identify(kind: ServerKind, address: str, *, within: float | None = None) -> ServerInfo:
    """What the server says of itself to anyone, so nothing secret is sent. Raises ServerError.

    Asked before a password or token goes there. Plex does not tell its name this way."""
    return _client(kind, address, None, within).identify()


def _client(kind: ServerKind, address: str, token: str | None, within: float | None) -> Plex | Jellyfin:
    from submon.servers.jellyfin import Emby, Jellyfin
    from submon.servers.plex import Plex

    servers: dict[ServerKind, type[Plex] | type[Jellyfin]]
    servers = {ServerKind.PLEX: Plex, ServerKind.JELLYFIN: Jellyfin, ServerKind.EMBY: Emby}
    return servers[kind](address, token, within)


def most_telling(problems: Iterable[ServerError], *, encrypted_only: bool = False) -> ServerError:
    """Of those from several addresses. Only the right kind of server refuses, a certificate explains why
    its plain address was not tried, and a server that answers is likelier the one that was meant."""

    def rank(error: ServerError) -> tuple[bool, bool, bool]:
        untrusted = isinstance(error, UntrustedCertificate)
        return error.code != "refused", not untrusted, error.code == "unreachable"

    found = min(problems, key=rank)
    if isinstance(found, UntrustedCertificate):
        return found.with_advice(encrypted_only=encrypted_only)
    return found


def make_title(
    *,
    ref: str,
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
    return Title(ref, name or "", year, ids, summary, poster, background, version)


def rows(container: Mapping[str, Any], name: str) -> list[dict[str, Any]]:
    found = container.get(name)
    if found is None:
        return []
    if not isinstance(found, list) or not all(isinstance(row, dict) for row in found):
        raise ServerError("bad_answer", "The media server sent a list SubMon does not understand.")
    return found


def image_ending(content: bytes) -> str:
    """The ending for the file name of an image, by its first bytes."""
    for ending, signature in IMAGES.items():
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
    return max(titles, entries) if library.kind == MediaKind.MOVIE else titles + entries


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
