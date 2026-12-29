import re
from collections.abc import Callable, Iterator, Mapping
from types import MappingProxyType
from typing import Any
from urllib.parse import quote

from submon.kinds import MediaKind
from submon.language import MAX_BYTES
from submon.names.tags import form_of
from submon.servers.base import (
    TEXTS,
    Entry,
    ErrorCode,
    LeftOut,
    Library,
    Newest,
    ServerError,
    ServerInfo,
    ServerSubtitle,
    Size,
    Title,
    count_unaccounted,
    identifier,
    make_title,
    path,
    rows,
    text,
    whole,
    with_a_title,
)
from submon.servers.http import Connection, Fetch, clean_token, read_list, read_size, read_spread

_KINDS: dict[str | None, MediaKind] = {"movie": MediaKind.MOVIE, "show": MediaKind.SERIES}
_MOVIE, _SHOW, _EPISODE = 1, 2, 4
_TEXT_TRACK = 3
_NOTHING: Mapping[str, str] = MappingProxyType({})
_SUBTITLE = re.compile(r"/library/streams/[0-9]+")
_IMAGE = re.compile(r"/library/\w+/\w+/\w+/\w+")
_ID = re.compile(r"(?:com\.plexapp\.agents\.)?(imdb|tmdb|themoviedb|tvdb|thetvdb)://([^/?]+)")
_ID_NAMES = {"themoviedb": "tmdb", "thetvdb": "tvdb"}


class Plex:
    def __init__(self, address: str, token: str | None, within: float | None = None) -> None:
        """Without a token only `identify` works."""
        sign_in = {} if token is None else {"X-Plex-Token": clean_token(token)}
        self._server = Connection(address, sign_in, within)
        self._titles_left_out: dict[str, int] = {}
        self._entries_left_out: dict[str, int] = {}

    def identify(self) -> ServerInfo:
        id = text(self._container("/identity", signed=False).get("machineIdentifier"))
        if id is None:
            raise self._not_plex()
        return ServerInfo("Plex", id)

    def check(self) -> ServerInfo:
        # Asked without the token first, so that another kind of server never receives it.
        id = self.identify().id
        info = self._container("/", signed=True)
        if id != text(info.get("machineIdentifier")):
            raise self._not_plex()
        return ServerInfo(text(info.get("friendlyName")) or "Plex", id)

    def libraries(self) -> list[Library]:
        return [
            Library(
                id=identifier(section.get("key")),
                name=text(section.get("title")) or "",
                kind=kind,
                folders=tuple(
                    folder for location in rows(section, "Location") if (folder := path(location.get("path")))
                ),
            )
            for section in self._sections()
            if (kind := _kind(section))
        ]

    def left_out(self) -> list[LeftOut]:
        return [
            LeftOut(text(section.get("title")) or "", "other_kind")
            for section in self._sections()
            if not _kind(section)
        ]

    def size(self, library: Library, *, within: float) -> Size | None:
        titles = _MOVIE if library.kind == MediaKind.MOVIE else _SHOW
        with self._server.at_most(within):
            return read_size(library, self._pages(library, titles), self._pages(library, _EPISODE))

    def titles(self, library: Library) -> Iterator[Title]:
        def convert(item: dict[str, Any]) -> Title:
            return make_title(
                ref=identifier(item.get("ratingKey")),
                name=text(item.get("title")),
                year=whole(item.get("year"), least=1),
                ids=_ids(item),
                summary=text(item.get("summary")),
                poster=_image_ref(item.get("thumb")),
                background=_image_ref(item.get("art")),
                updated=whole(item.get("updatedAt")),
            )

        type = _MOVIE if library.kind == MediaKind.MOVIE else _SHOW
        found, self._titles_left_out[library.id] = self._list(library, type, convert)
        yield from found

    def entries(self, library: Library) -> Iterator[Entry]:
        movies = library.kind == MediaKind.MOVIE

        def convert(item: dict[str, Any]) -> list[Entry] | None:
            title = item.get("ratingKey" if movies else "grandparentRatingKey")
            if title is None:
                return None
            return [
                Entry(
                    file=file,
                    title_ref=identifier(title),
                    season=None if movies else whole(item.get("parentIndex")),
                    episode=None if movies else whole(item.get("index")),
                    episode_name=None if movies else text(item.get("title")),
                    subtitles=subtitles,
                )
                for file, subtitles in _files_with_subtitles(item)
            ]

        type = _MOVIE if movies else _EPISODE
        # Not documented. A Plex that does not know it leaves the tracks out, as without it.
        pages = self._pages(library, type, {"includeElements": "Stream"})
        found, self._entries_left_out[library.id] = read_list(pages, "ratingKey", convert)
        yield from with_a_title(found)

    def newest(self, library: Library, most: int = 100) -> list[Newest]:
        type = _MOVIE if library.kind == MediaKind.MOVIE else _EPISODE
        page, _ = self._pages(library, type, {"sort": "addedAt:desc"})(0, most)
        found = [(file, part) for item in page for file, part in _parts(item)]
        return [Newest(file, whole(part.get("size"))) for file, part in found]

    def sample_files(self, library: Library) -> Iterator[list[str]]:
        type = _MOVIE if library.kind == MediaKind.MOVIE else _EPISODE
        for page in read_spread(self._pages(library, type)):
            yield [file for item in page for file in _files(item)]

    def unaccounted(self, library: Library) -> int:
        titles, entries = self._titles_left_out.get(library.id, 0), self._entries_left_out.get(library.id, 0)
        return count_unaccounted(library, titles, entries)

    def subtitle(self, ref: str) -> bytes:
        if not _SUBTITLE.fullmatch(ref):
            raise ServerError("bad_answer", "This subtitle is not from this Plex server.")
        return self._server.file(ref, {"encoding": "utf-8"}, limit=MAX_BYTES)

    def image(self, ref: str, *, width: int) -> bytes:
        if not _IMAGE.fullmatch(ref):
            raise ServerError("bad_answer", "This image is not from this Plex server.")
        # Plex fits an image inside the box, so the height is one that no poster reaches.
        box: dict[str, str | int] = {"url": ref, "width": width, "height": 2 * width}
        try:
            return self._server.image("/photo/:/transcode", box)
        except ServerError as error:
            # Plex documents that resizing may need the token inside the address, where SubMon never puts it.
            if error.code == "unreachable":
                raise
        return self._server.image(ref, ordinary="/")

    def _not_plex(self) -> ServerError:
        return ServerError("wrong_server", f"{self._server.address} is not a Plex server.")

    def _container(self, path: str, *, signed: bool) -> dict[str, Any]:
        answer = self._server.json(path, signed=signed, otherwise="wrong_server")
        return _media_container(answer, "wrong_server")

    def _sections(self) -> list[dict[str, Any]]:
        return rows(_media_container(self._server.json("/library/sections")), "Directory")

    def _list[T](
        self, library: Library, type: int, convert: Callable[[dict[str, Any]], T]
    ) -> tuple[list[T], int]:
        return read_list(self._pages(library, type), "ratingKey", convert)

    def _pages(self, library: Library, type: int, more: Mapping[str, str] = _NOTHING) -> Fetch:
        def fetch(start: int, size: int) -> tuple[list[dict[str, Any]], object]:
            answer, headers = self._server.json_and_headers(
                f"/library/sections/{quote(library.id, safe='')}/all",
                {
                    "type": type,
                    "includeGuids": 1,
                    "X-Plex-Container-Start": start,
                    "X-Plex-Container-Size": size,
                    **more,
                },
            )
            container = _media_container(answer)
            total = container.get("totalSize", headers.get("X-Plex-Container-Total-Size"))
            return rows(container, "Metadata"), total

        return fetch


def _kind(section: dict[str, Any]) -> MediaKind | None:
    """None for a library that is not read."""
    return _KINDS.get(text(section.get("type")))


def _files(item: dict[str, Any]) -> list[str]:
    return [file for file, _ in _parts(item)]


def _parts(item: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    return [
        (file, part)
        for media in rows(item, "Media")
        for part in rows(media, "Part")
        if (file := path(part.get("file")))
    ]


def _files_with_subtitles(item: dict[str, Any]) -> list[tuple[str, tuple[ServerSubtitle, ...]]]:
    return [(file, tuple(filter(None, map(_subtitle, rows(part, "Stream"))))) for file, part in _parts(item)]


def _subtitle(stream: dict[str, Any]) -> ServerSubtitle | None:
    """None for one inside the video, a picture, and one that Plex says is a file."""
    ref = text(stream.get("key"))
    ending = TEXTS.get(text(stream.get("codec")) or text(stream.get("format")) or "")
    if whole(stream.get("streamType")) != _TEXT_TRACK or not ref or not ending or stream.get("file"):
        return None
    if not _SUBTITLE.fullmatch(ref):
        return None
    title = text(stream.get("title"))
    return ServerSubtitle(
        ref=ref,
        tag=text(stream.get("languageTag")) or text(stream.get("languageCode")),
        title=title,
        form=form_of(
            title,
            forced=_is_set(stream.get("forced")),
            hearing_impaired=_is_set(stream.get("hearingImpaired")),
        ),
        ending=ending,
        apart=False,
    )


def _is_set(value: object) -> bool:
    return value is True or value == 1 or value == "1"


def _media_container(answer: Any, otherwise: ErrorCode = "bad_answer") -> dict[str, Any]:
    container = answer.get("MediaContainer") if isinstance(answer, dict) else None
    if not isinstance(container, dict):
        raise ServerError(otherwise, "The answer is not one a Plex server gives.")
    return container


def _ids(item: dict[str, Any]) -> dict[str, str]:
    ids: dict[str, str] = {}
    # Libraries that still use an agent from before 2020 have only the single guid.
    for guid in [*(row.get("id") for row in rows(item, "Guid")), item.get("guid")]:
        if found := _ID.match(text(guid) or ""):
            ids.setdefault(_ID_NAMES.get(found[1], found[1]), found[2])
    return ids


def _image_ref(value: object) -> str | None:
    """Anything but the server's own path is left out: it could lead elsewhere or contain a token."""
    ref = text(value)
    return ref if ref and _IMAGE.fullmatch(ref) else None
