import re
from collections.abc import Iterator, Mapping
from typing import Any, ClassVar
from urllib.parse import quote

from submon.servers.base import (
    Entry,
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

_KINDS: dict[object, Kind] = {"movies": "movie", "tvshows": "series"}
_IMAGE = re.compile(r"([\w-]+)/(Primary|Backdrop)/([\w-]+)")
_MOST_EPISODES_IN_A_FILE = 100


class Jellyfin:
    _name = "Jellyfin"
    _title_fields = "ProviderIds,Overview"
    _no_collections: ClassVar = {"CollapseBoxSetItems": "false"}

    def __init__(self, address: str, token: str) -> None:
        self._server = Connection(address, self._sign_in(clean_token(token)))

    def check(self) -> ServerInfo:
        # Asked without the token first, so that another kind of server never receives it.
        self._identify("/System/Info/Public", signed=False)
        return self._identify("/System/Info", signed=True)

    def libraries(self) -> list[Library]:
        return [
            Library(
                id=identifier(folder.get("ItemId")),
                name=text(folder.get("Name")) or "",
                kind=_KINDS[folder["CollectionType"]],
                folders=_folder_paths(folder.get("Locations")),
            )
            for folder in self._folders()
            if folder.get("CollectionType") in ("movies", "tvshows")
        ]

    def titles(self, library: Library) -> Iterator[Title]:
        type = "Movie" if library.kind == "movie" else "Series"
        for item in self._items(library, type, {"Fields": self._title_fields}):
            id = identifier(item.get("Id"))
            yield make_title(
                ref=id,
                kind=library.kind,
                name=text(item.get("Name")),
                year=whole(item.get("ProductionYear"), least=1),
                ids=_ids(item.get("ProviderIds")),
                summary=text(item.get("Overview")),
                poster=_image_ref(id, "Primary", _first(item.get("ImageTags"), "Primary")),
                background=_image_ref(id, "Backdrop", _first(item.get("BackdropImageTags"), 0)),
            )

    def entries(self, library: Library) -> Iterator[Entry]:
        movies = library.kind == "movie"
        # Each version of a video can be an item of its own that lists the files of all the others.
        given: set[object] = set()
        for item in self._items(
            library, "Movie" if movies else "Episode", {"Fields": "MediaSources", "EnableImages": "false"}
        ):
            title = item.get("Id" if movies else "SeriesId")
            if title is None:
                continue
            for source in rows(item, "MediaSources"):
                file = path(source.get("Path"))
                if file is None or source.get("Protocol", "File") != "File":
                    continue
                for number, name in [(None, None)] if movies else _episodes(item):
                    entry = Entry(
                        file=file,
                        title_ref=identifier(title),
                        season=None if movies else whole(item.get("ParentIndexNumber")),
                        episode=number,
                        episode_name=name,
                    )
                    key = file if movies else (file, entry.title_ref, entry.season, number)
                    if key not in given:
                        given.add(key)
                        yield entry

    def image(self, ref: str, *, width: int) -> bytes:
        found = _IMAGE.fullmatch(ref)
        if not found:
            raise ServerError("bad_answer", f"This image is not from this {self._name} server.")
        id, type, tag = found.groups()
        return self._server.image(f"/Items/{quote(id)}/Images/{type}", {"MaxWidth": width, "Tag": tag})

    def _sign_in(self, token: str) -> dict[str, str]:
        # Jellyfin 12 no longer accepts X-Emby-Token.
        client = 'Client="SubMon", Device="SubMon", DeviceId="submon", Version="1"'
        return {"Authorization": f'MediaBrowser {client}, Token="{quote(token, safe="")}"'}

    def _is_right(self, product: str) -> bool:
        return "jellyfin" in product

    def _folders(self) -> list[dict[str, Any]]:
        answer = self._server.json("/Library/VirtualFolders")
        if not isinstance(answer, list):
            raise ServerError("bad_answer", f"The answer is not one {self._name} gives.")
        return rows({"folders": answer}, "folders")

    def _identify(self, path: str, *, signed: bool) -> ServerInfo:
        info = self._server.json(path, signed=signed, otherwise="wrong_server")
        if isinstance(info, dict):
            id, name = text(info.get("Id")), text(info.get("ServerName"))
            if id and name is not None and self._is_right((text(info.get("ProductName")) or "").lower()):
                return ServerInfo(name, id)
        raise ServerError("wrong_server", f"{self._server.address} is not a server of the kind {self._name}.")

    def _items(self, library: Library, type: str, query: Mapping[str, str]) -> Iterator[dict[str, Any]]:
        return self._pages(
            "/Items",
            {
                "ParentId": library.id,
                "Recursive": "true",
                "IncludeItemTypes": type,
                # Many episodes share a name, and many items a date, but hardly any share both. Without a
                # fixed order the pages could overlap.
                "SortBy": "DateCreated,SortName",
                "EnableUserData": "false",
                **self._no_collections,
                **query,
            },
            "Id",
        )

    def _pages(self, path: str, query: Mapping[str, str], id_name: str) -> Iterator[dict[str, Any]]:
        def fetch(start: int) -> tuple[list[dict[str, Any]], object]:
            answer = self._server.json(path, {**query, "StartIndex": start, "Limit": PAGE_SIZE})
            if not isinstance(answer, dict):
                raise ServerError("bad_answer", f"The answer is not one {self._name} gives.")
            return rows(answer, "Items"), answer.get("TotalRecordCount")

        return read_pages(fetch, id_name)


class Emby(Jellyfin):
    _name = "Emby"
    # Emby has the year only when asked for it.
    _title_fields = "ProviderIds,Overview,ProductionYear"
    _no_collections: ClassVar = {"GroupItemsIntoCollections": "false"}

    def _sign_in(self, token: str) -> dict[str, str]:
        return {"X-Emby-Token": token}

    def _is_right(self, product: str) -> bool:
        return "jellyfin" not in product

    def _folders(self) -> list[dict[str, Any]]:
        try:
            return list(self._pages("/Library/VirtualFolders/Query", {}, "ItemId"))
        except ServerError as error:
            if error.code != "bad_answer":
                raise
            # Older versions have only this address, which the current documentation no longer lists.
            return super()._folders()


def _episodes(item: Mapping[str, Any]) -> list[tuple[int | None, str | None]]:
    """The server names a file with several episodes once, so only the first gets the name."""
    name = text(item.get("Name"))
    first = whole(item.get("IndexNumber"))
    if first is None:
        return [(None, name)]
    last = whole(item.get("IndexNumberEnd")) or first
    if last - first >= _MOST_EPISODES_IN_A_FILE:
        last = first
    return [(first, name), *((number, None) for number in range(first + 1, last + 1))]


def _ids(values: object) -> dict[str, str]:
    if not isinstance(values, dict):
        return {}
    return {name.lower(): id for name, value in values.items() if (id := text(value))}


def _folder_paths(values: object) -> tuple[str, ...]:
    return tuple(filter(None, map(path, values))) if isinstance(values, list) else ()


def _first(tags: object, key: str | int) -> object:
    if isinstance(tags, list):
        tags = dict(enumerate(tags))
    return tags.get(key) if isinstance(tags, dict) else None


def _image_ref(id: str, type: str, tag: object) -> str | None:
    ref = f"{id}/{type}/{text(tag)}"
    return ref if text(tag) and _IMAGE.fullmatch(ref) else None
