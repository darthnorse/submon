import re
from collections.abc import Iterator
from typing import Any
from urllib.parse import quote

from submon.servers.base import (
    Entry,
    ErrorCode,
    Kind,
    Library,
    ServerError,
    ServerInfo,
    Title,
    identifier,
    make_title,
    path,
    rows,
    text,
    whole,
)
from submon.servers.http import PAGE_SIZE, Connection, clean_token, read_pages

_KINDS: dict[object, Kind] = {"movie": "movie", "show": "series"}
_MOVIE, _SHOW, _EPISODE = 1, 2, 4
_IMAGE = re.compile(r"/library/\w+/\w+/\w+/\w+")
_ID = re.compile(r"(?:com\.plexapp\.agents\.)?(imdb|tmdb|themoviedb|tvdb|thetvdb)://([^/?]+)")
_ID_NAMES = {"themoviedb": "tmdb", "thetvdb": "tvdb"}


class Plex:
    def __init__(self, address: str, token: str) -> None:
        self._server = Connection(address, {"X-Plex-Token": clean_token(token)})

    def check(self) -> ServerInfo:
        # Asked without the token first, so that another kind of server never receives it.
        identity = self._container("/identity", signed=False)
        info = self._container("/", signed=True)
        id = text(identity.get("machineIdentifier"))
        if id is None or id != text(info.get("machineIdentifier")):
            raise ServerError("wrong_server", f"{self._server.address} is not a Plex server.")
        return ServerInfo(text(info.get("friendlyName")) or "Plex", id)

    def libraries(self) -> list[Library]:
        return [
            Library(
                id=identifier(section.get("key")),
                name=text(section.get("title")) or "",
                kind=_KINDS[section["type"]],
                folders=tuple(
                    folder for location in rows(section, "Location") if (folder := path(location.get("path")))
                ),
            )
            for section in rows(_media_container(self._server.json("/library/sections")), "Directory")
            if section.get("type") in ("movie", "show")
        ]

    def titles(self, library: Library) -> Iterator[Title]:
        for item in self._items(library, _MOVIE if library.kind == "movie" else _SHOW):
            yield make_title(
                ref=identifier(item.get("ratingKey")),
                kind=library.kind,
                name=text(item.get("title")),
                year=whole(item.get("year"), least=1),
                ids=_ids(item),
                summary=text(item.get("summary")),
                poster=_image_ref(item.get("thumb")),
                background=_image_ref(item.get("art")),
                updated=whole(item.get("updatedAt")),
            )

    def entries(self, library: Library) -> Iterator[Entry]:
        movies = library.kind == "movie"
        for item in self._items(library, _MOVIE if movies else _EPISODE):
            title = item.get("ratingKey" if movies else "grandparentRatingKey")
            if title is None:
                continue
            for media in rows(item, "Media"):
                for part in rows(media, "Part"):
                    if file := path(part.get("file")):
                        yield Entry(
                            file=file,
                            title_ref=identifier(title),
                            season=None if movies else whole(item.get("parentIndex")),
                            episode=None if movies else whole(item.get("index")),
                            episode_name=None if movies else text(item.get("title")),
                        )

    def image(self, ref: str, *, width: int) -> bytes:
        if not _IMAGE.fullmatch(ref):
            raise ServerError("bad_answer", "This image is not from this Plex server.")
        # Plex fits an image inside the box, so the height is one that no poster reaches.
        return self._server.image("/photo/:/transcode", {"url": ref, "width": width, "height": 2 * width})

    def _container(self, path: str, *, signed: bool) -> dict[str, Any]:
        answer = self._server.json(path, signed=signed, otherwise="wrong_server")
        return _media_container(answer, "wrong_server")

    def _items(self, library: Library, type: int) -> Iterator[dict[str, Any]]:
        def fetch(start: int) -> tuple[list[dict[str, Any]], object]:
            answer = self._server.json(
                f"/library/sections/{quote(library.id, safe='')}/all",
                {
                    "type": type,
                    "includeGuids": 1,
                    "X-Plex-Container-Start": start,
                    "X-Plex-Container-Size": PAGE_SIZE,
                },
            )
            container = _media_container(answer)
            return rows(container, "Metadata"), container.get("totalSize")

        return read_pages(fetch, "ratingKey")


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
