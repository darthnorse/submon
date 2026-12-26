import re
from collections.abc import Callable, Iterator, Mapping
from typing import Any, ClassVar
from urllib.parse import quote

from submon.servers.base import (
    Entry,
    Kind,
    Library,
    ServerError,
    ServerInfo,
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
from submon.servers.http import Connection, NotFound, clean_token, read_list

_KINDS: dict[object, Kind] = {"movies": "movie", "tvshows": "series"}
_IMAGE = re.compile(r"([\w-]+)/(Primary|Backdrop)/([\w-]+)")
_MOST_EPISODES_IN_A_FILE = 100


class Jellyfin:
    _name = "Jellyfin"
    _title_fields = "ProviderIds,Overview"
    _entry_fields = "MediaSources"
    _no_collections: ClassVar = {"CollapseBoxSetItems": "false"}

    def __init__(self, address: str, token: str) -> None:
        self._server = Connection(address, self._sign_in(clean_token(token)))
        self._titles_left_out: dict[str, int] = {}
        self._entries_left_out: dict[str, int] = {}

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

    def mixed_libraries(self) -> list[str]:
        return [
            text(folder.get("Name")) or ""
            for folder in self._folders()
            if folder.get("CollectionType") in (None, "", "mixed")
        ]

    def titles(self, library: Library) -> Iterator[Title]:
        def convert(item: dict[str, Any]) -> Title:
            id = identifier(item.get("Id"))
            return make_title(
                ref=id,
                kind=library.kind,
                name=text(item.get("Name")),
                year=whole(item.get("ProductionYear"), least=1),
                ids=_ids(item.get("ProviderIds")),
                summary=text(item.get("Overview")),
                poster=_image_ref(id, "Primary", _first(item.get("ImageTags"), "Primary")),
                background=_image_ref(id, "Backdrop", _first(item.get("BackdropImageTags"), 0)),
            )

        type = "Movie" if library.kind == "movie" else "Series"
        query = {"Fields": self._title_fields}
        found, self._titles_left_out[library.id] = self._list(library, type, query, convert)
        yield from found

    def entries(self, library: Library) -> Iterator[Entry]:
        movies = library.kind == "movie"

        def convert(item: dict[str, Any]) -> list[Entry] | None:
            title = item.get("Id" if movies else "SeriesId")
            if title is None:
                return None
            return [
                Entry(
                    file=file,
                    title_ref=identifier(title),
                    season=None if movies else whole(item.get("ParentIndexNumber")),
                    episode=number,
                    episode_name=name,
                )
                for file in self._files(item)
                for number, name in ([(None, None)] if movies else _episodes(item))
            ]

        query = {"Fields": self._entry_fields, "EnableImages": "false"}
        type = "Movie" if movies else "Episode"
        found, self._entries_left_out[library.id] = self._list(library, type, query, convert)
        # Each version of a video can be an item of its own that lists the files of all the others.
        given: set[object] = set()
        for entry in with_a_title(found):
            key = entry.file if movies else (entry.file, entry.title_ref, entry.season, entry.episode)
            if key not in given:
                given.add(key)
                yield entry

    def unaccounted(self, library: Library) -> int:
        titles, entries = self._titles_left_out.get(library.id, 0), self._entries_left_out.get(library.id, 0)
        return count_unaccounted(library, titles, entries)

    def image(self, ref: str, *, width: int) -> bytes:
        found = _IMAGE.fullmatch(ref)
        if not found:
            raise ServerError("bad_answer", f"This image is not from this {self._name} server.")
        id, type, tag = found.groups()
        query = {"MaxWidth": width, "Tag": tag}
        return self._server.image(f"/Items/{quote(id)}/Images/{type}", query, ordinary="/System/Info")

    def _files(self, item: Mapping[str, Any]) -> list[str]:
        files = _source_files(item)
        # The list has only the first part of a video that is split over several files.
        if (whole(item.get("PartCount")) or 1) > 1:
            id = quote(identifier(item.get("Id")), safe="")
            for part in self._rows(self._server.json(f"/Videos/{id}/AdditionalParts")):
                files += _source_files(part)
        return files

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

    def _list[T](
        self,
        library: Library,
        type: str,
        query: Mapping[str, str],
        convert: Callable[[dict[str, Any]], T],
    ) -> tuple[list[T], int]:
        query = {
            "ParentId": library.id,
            "Recursive": "true",
            "IncludeItemTypes": type,
            # Many episodes share a name, and many items a date, but hardly any share both. Without a fixed
            # order the pages could overlap.
            "SortBy": "DateCreated,SortName",
            "EnableUserData": "false",
            **self._no_collections,
            **query,
        }
        return self._read("/Items", query, "Id", convert)

    def _read[T](
        self, path: str, query: Mapping[str, str], id_name: str, convert: Callable[[dict[str, Any]], T]
    ) -> tuple[list[T], int]:
        def fetch(start: int, size: int) -> tuple[list[dict[str, Any]], object]:
            answer = self._server.json(path, {**query, "StartIndex": start, "Limit": size})
            return self._rows(answer), answer.get("TotalRecordCount")

        return read_list(fetch, id_name, convert)

    def _rows(self, answer: object) -> list[dict[str, Any]]:
        if not isinstance(answer, dict):
            raise ServerError("bad_answer", f"The answer is not one {self._name} gives.")
        return rows(answer, "Items")


class Emby(Jellyfin):
    _name = "Emby"
    # Emby leaves some of these out unless they are asked for by name.
    _title_fields = "ProviderIds,Overview,ProductionYear"
    _entry_fields = "MediaSources,SeriesId,PartCount"
    _no_collections: ClassVar = {"GroupItemsIntoCollections": "false"}

    def _sign_in(self, token: str) -> dict[str, str]:
        return {"X-Emby-Token": token}

    def _is_right(self, product: str) -> bool:
        return "jellyfin" not in product

    def _folders(self) -> list[dict[str, Any]]:
        try:
            return self._read("/Library/VirtualFolders/Query", {}, "ItemId", dict)[0]
        except NotFound:
            # Older versions have only this address, which the current documentation no longer lists.
            return super()._folders()


def _source_files(item: Mapping[str, Any]) -> list[str]:
    return [
        file
        for source in rows(item, "MediaSources")
        if source.get("Protocol", "File") == "File" and (file := path(source.get("Path")))
    ]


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
