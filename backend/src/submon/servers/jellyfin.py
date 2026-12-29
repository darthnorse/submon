import logging
import re
from collections.abc import Callable, Iterator, Mapping
from itertools import chain
from typing import Any, ClassVar
from urllib.parse import quote

from submon.kinds import MediaKind
from submon.language import MAX_BYTES
from submon.library.folders import to_relative
from submon.names.tags import form_of, normalize
from submon.servers.base import (
    TEXTS,
    Entry,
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
from submon.servers.http import Connection, Fetch, NotFound, clean_token, read_list, read_size, read_spread

_log = logging.getLogger(__name__)

_KINDS: dict[str | None, MediaKind] = {"movies": MediaKind.MOVIE, "tvshows": MediaKind.SERIES}
_IMAGE = re.compile(r"([\w-]+)/(Primary|Backdrop)/([\w-]+)")
_MOST_EPISODES_IN_A_FILE = 100
_MOST_FILES_OF_AN_ITEM = 100


class Jellyfin:
    _name = "Jellyfin"
    _title_fields = "ProviderIds,Overview"
    _entry_fields = "MediaSources"
    _no_collections: ClassVar = {"CollapseBoxSetItems": "false"}
    # Jellyfin would send a lossless WebP, two to three times as large.
    _image_format: ClassVar = {"Format": "Jpg"}

    def __init__(self, address: str, token: str | None, within: float | None = None) -> None:
        """Without a token only `identify` works."""
        sign_in = {} if token is None else self._sign_in(clean_token(token))
        self._server = Connection(address, sign_in, within)
        self._titles_left_out: dict[str, int] = {}
        self._entries_left_out: dict[str, int] = {}

    def identify(self) -> ServerInfo:
        return self._identify("/System/Info/Public", signed=False)

    def check(self) -> ServerInfo:
        # Asked without the token first, so that another kind of server never receives it.
        self.identify()
        return self._identify("/System/Info", signed=True)

    def libraries(self) -> list[Library]:
        return [
            Library(
                id=identifier(folder.get("ItemId")),
                name=text(folder.get("Name")) or "",
                kind=kind,
                folders=_folder_paths(folder.get("Locations")),
            )
            for folder in self._folders()
            if (kind := _kind(folder))
        ]

    def left_out(self) -> list[LeftOut]:
        return [
            LeftOut(
                text(folder.get("Name")) or "",
                "mixed" if folder.get("CollectionType") in (None, "", "mixed") else "other_kind",
            )
            for folder in self._folders()
            if not _kind(folder)
        ]

    def size(self, library: Library, *, within: float) -> Size | None:
        def pages(type: str) -> Fetch:
            return self._pages("/Items", self._query(library, type, {"EnableImages": "false"}))

        titles = "Movie" if library.kind == MediaKind.MOVIE else "Series"
        with self._server.at_most(within):
            return read_size(library, pages(titles), pages("Episode"))

    def titles(self, library: Library) -> Iterator[Title]:
        def convert(item: dict[str, Any]) -> Title:
            id = identifier(item.get("Id"))
            return make_title(
                ref=id,
                name=text(item.get("Name")),
                year=whole(item.get("ProductionYear"), least=1),
                ids=_ids(item.get("ProviderIds")),
                summary=text(item.get("Overview")),
                poster=_image_ref(id, "Primary", _first(item.get("ImageTags"), "Primary")),
                background=_image_ref(id, "Backdrop", _first(item.get("BackdropImageTags"), 0)),
            )

        type = "Movie" if library.kind == MediaKind.MOVIE else "Series"
        query = self._query(library, type, {"Fields": self._title_fields})
        found, self._titles_left_out[library.id] = self._read("/Items", query, "Id", convert)
        yield from found

    def entries(self, library: Library) -> Iterator[Entry]:
        movies = library.kind == MediaKind.MOVIE
        parts_left_out = 0

        def convert(item: dict[str, Any]) -> list[Entry] | None:
            nonlocal parts_left_out
            title = item.get("Id" if movies else "SeriesId")
            if title is None:
                return None
            files, left_out = self._files(item)
            parts_left_out += left_out
            subtitles = _subtitles(item, library)
            return [
                Entry(
                    file=file,
                    title_ref=identifier(title),
                    season=None if movies else whole(item.get("ParentIndexNumber")),
                    episode=number,
                    episode_name=name,
                    subtitles=subtitles.get(file, ()),
                )
                for file in files
                for number, name in ([(None, None)] if movies else _episodes(item))
            ]

        found, left_out = self._read("/Items", self._entry_query(library), "Id", convert)
        self._entries_left_out[library.id] = left_out + parts_left_out
        # Each version of a video can be an item of its own that lists the files of all the others.
        given: set[object] = set()
        for entry in with_a_title(found):
            key = entry.file if movies else (entry.file, entry.title_ref, entry.season, entry.episode)
            if key not in given:
                given.add(key)
                yield entry

    def newest(self, library: Library, most: int = 100) -> list[Newest]:
        query = self._entry_query(library) | {"SortBy": "DateCreated", "SortOrder": "Descending"}
        page, _ = self._pages("/Items", query)(0, most)
        return [
            Newest(file, whole(source.get("Size")))
            for item in page
            for source in rows(item, "MediaSources")
            if (file := _file_of(source))
        ]

    def sample_files(self, library: Library) -> Iterator[list[str]]:
        for page in read_spread(self._pages("/Items", self._entry_query(library))):
            yield [file for item in page for file in _source_files(item)]

    def unaccounted(self, library: Library) -> int:
        titles, entries = self._titles_left_out.get(library.id, 0), self._entries_left_out.get(library.id, 0)
        return count_unaccounted(library, titles, entries)

    def subtitle(self, ref: str) -> bytes:
        id, source, wanted = _parted(ref)
        if not id or not source or not wanted:
            raise ServerError("bad_answer", f"This subtitle is not from this {self._name} server.")
        # The numbers of the tracks move whenever one comes or goes.
        answer = self._server.json("/Items", {"Ids": id, "Fields": "MediaSources"})
        for item in self._rows(answer):
            for each in rows(item, "MediaSources"):
                for track in rows(each, "MediaStreams"):
                    number, ending = whole(track.get("Index")), _ending(track)
                    if text(each.get("Id")) == source and path(track.get("Path")) == wanted and ending:
                        address = f"/Videos/{quote(id, safe='')}/{quote(source, safe='')}/Subtitles/{number}"
                        return self._server.file(f"{address}/Stream.{ending}", limit=MAX_BYTES)
        raise NotFound("bad_answer", "The media server no longer has this subtitle.")

    def image(self, ref: str, *, width: int) -> bytes:
        found = _IMAGE.fullmatch(ref)
        if not found:
            raise ServerError("bad_answer", f"This image is not from this {self._name} server.")
        id, type, tag = found.groups()
        query = {"MaxWidth": width, "Tag": tag, **self._image_format}
        return self._server.image(f"/Items/{quote(id)}/Images/{type}", query, ordinary="/System/Info")

    def _files(self, item: Mapping[str, Any]) -> tuple[list[str], int]:
        """Also gives how many later parts the server counts but does not list."""
        files, left_out = _source_files(item), 0
        # The list has only the first part of a video that is split over several files.
        if (count := whole(item.get("PartCount")) or 1) > 1:
            id = quote(identifier(item.get("Id")), safe="")
            parts = self._rows(self._server.json(f"/Videos/{id}/AdditionalParts"))
            later = [found for part in parts if (found := _source_files(part))]
            left_out = max(0, count - 1 - len(later))
            files += chain.from_iterable(later)
        files = list(dict.fromkeys(files))
        if len(files) > _MOST_FILES_OF_AN_ITEM:
            raise ServerError("bad_answer", "The media server lists too many files for one video.")
        return files, left_out

    def _sign_in(self, token: str) -> dict[str, str]:
        # Jellyfin 12 no longer accepts X-Emby-Token.
        return {"Authorization": f'MediaBrowser {client_values("submon")}, Token="{quote(token, safe="")}"'}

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

    def _entry_query(self, library: Library) -> dict[str, str]:
        type = "Movie" if library.kind == MediaKind.MOVIE else "Episode"
        return self._query(library, type, {"Fields": self._entry_fields, "EnableImages": "false"})

    def _query(self, library: Library, type: str, more: Mapping[str, str]) -> dict[str, str]:
        return {
            "ParentId": library.id,
            "Recursive": "true",
            "IncludeItemTypes": type,
            # Many episodes share a name, and many items a date, but hardly any share both. Without a fixed
            # order the pages could overlap.
            "SortBy": "DateCreated,SortName",
            "EnableUserData": "false",
            **self._no_collections,
            **more,
        }

    def _read[T](
        self, path: str, query: Mapping[str, str], id_name: str, convert: Callable[[dict[str, Any]], T]
    ) -> tuple[list[T], int]:
        return read_list(self._pages(path, query), id_name, convert)

    def _pages(self, path: str, query: Mapping[str, str]) -> Fetch:
        def fetch(start: int, size: int) -> tuple[list[dict[str, Any]], object]:
            answer = self._server.json(path, {**query, "StartIndex": start, "Limit": size})
            return self._rows(answer), answer.get("TotalRecordCount")

        return fetch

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
    _image_format: ClassVar = {}

    def _sign_in(self, token: str) -> dict[str, str]:
        return {"X-Emby-Token": token}

    def _is_right(self, product: str) -> bool:
        return not product or "emby" in product

    def _folders(self) -> list[dict[str, Any]]:
        try:
            folders, left_out = self._read("/Library/VirtualFolders/Query", {}, "ItemId", dict)
        except NotFound:
            # Older versions have only this address, which the current documentation no longer lists.
            return super()._folders()
        if left_out:
            _log.warning("Emby counts %d libraries that it does not list", left_out)
        return folders


def client_values(device_id: str) -> str:
    """How SubMon names itself in a header. The servers list it for the owner under this name."""
    return f'Client="SubMon", Device="SubMon", DeviceId="{device_id}", Version="1"'


def _kind(folder: Mapping[str, Any]) -> MediaKind | None:
    """None for a library that is not read."""
    return _KINDS.get(text(folder.get("CollectionType")))


def _source_files(item: Mapping[str, Any]) -> list[str]:
    return [file for source in rows(item, "MediaSources") if (file := _file_of(source))]


def _file_of(source: Mapping[str, Any]) -> str | None:
    return path(source.get("Path")) if source.get("Protocol", "File") == "File" else None


def _subtitles(item: Mapping[str, Any], library: Library) -> dict[str, tuple[ServerSubtitle, ...]]:
    """By video, those that are neither inside nor beside it."""
    id = text(item.get("Id"))
    found: dict[str, tuple[ServerSubtitle, ...]] = {}
    for source in rows(item, "MediaSources"):
        file, source_id = path(source.get("Path")), text(source.get("Id"))
        if not id or not file or not source_id or "/" in id + source_id:
            continue
        near = [file[: max(file.rfind("/"), file.rfind("\\"))], *library.folders]
        subtitles = []
        for track in rows(source, "MediaStreams"):
            place, ending = path(track.get("Path")), _ending(track)
            if track.get("Type") != "Subtitle" or not track.get("IsExternal") or not place or not ending:
                continue
            if any(to_relative(folder, place) for folder in near):
                continue
            tag, title = text(track.get("Language")), text(track.get("Title"))
            if tag is None and title and normalize(title):
                # Where Jellyfin puts a tag with a region that it does not know, such as es-MX.
                tag = title
            subtitles.append(
                ServerSubtitle(
                    ref=f"{id}/{source_id}/{place}",
                    tag=tag,
                    title=title,
                    form=form_of(
                        title,
                        forced=track.get("IsForced") is True,
                        hearing_impaired=track.get("IsHearingImpaired") is True,
                    ),
                    ending=ending,
                    apart=True,
                )
            )
        found[file] = tuple(subtitles)
    return found


def _ending(track: Mapping[str, Any]) -> str | None:
    """That of the file, as asking for another format would have the text converted."""
    place = path(track.get("Path"))
    return TEXTS.get(place.rpartition(".")[2].lower()) if place else None


def _parted(ref: str) -> tuple[str, str, str]:
    id, _, rest = ref.partition("/")
    source, _, place = rest.partition("/")
    return id, source, place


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
