"""A media server on this machine that answers like Plex, Jellyfin or Emby, from the same library."""

import json
import re
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qsl, urlsplit

TOKEN = "s3cret-T0ken"  # noqa: S105
SERVER_ID = "server-1"
JPEG = b"\xff\xd8\xff\xe0" + b"picture"
PAGE = b"<!doctype html><html><body>Welcome</body></html>"


@dataclass
class FakeEpisode:
    id: str
    season: int | None
    number: int | None
    names: tuple[str, ...]
    """Two names are two episodes in one file."""
    files: tuple[str, ...]
    later_parts: tuple[str, ...] = ()
    """The rest of a video that is split over several files."""
    parts_left_out: int = 0
    """How many more of these the server counts than it lists."""


@dataclass
class FakeTitle:
    id: str
    name: str
    year: int | None = None
    ids: dict[str, str] = field(default_factory=dict)
    summary: str | None = None
    poster: str | None = None
    background: str | None = None
    updated: int = 1
    files: tuple[str, ...] = ()
    later_parts: tuple[str, ...] = ()
    parts_left_out: int = 0
    episodes: list[FakeEpisode] = field(default_factory=list)


@dataclass
class FakeLibrary:
    id: str
    name: str
    kind: str
    folders: tuple[str, ...]
    titles: list[FakeTitle] = field(default_factory=list)


@dataclass
class Asked:
    method: str
    path: str
    query: dict[str, str]
    headers: dict[str, str]


@dataclass
class Reply:
    status: int = 200
    body: bytes = b""
    type: str = "application/json"
    headers: dict[str, str] = field(default_factory=dict)
    sent: int | None = None
    """Stop after this many bytes of the body."""
    chunked: bool = False
    pause: float = 0
    """Seconds between single bytes of the body."""


@dataclass
class FakeMediaServer:
    kind: str
    libraries: list[FakeLibrary] = field(default_factory=list)
    prefix: str = ""
    largest_page: int = 1000
    images: dict[str, bytes] = field(default_factory=dict)
    old_emby: bool = False
    total_in_header: bool = False
    """Plex may give the length of a list there only."""
    change: Callable[[Asked, Any], Any] = lambda asked, answer: answer
    replies: dict[str, Reply] = field(default_factory=dict)
    """Given instead of the usual answer, by path."""
    asked: list[Asked] = field(default_factory=list)
    address: str = ""
    id: str = SERVER_ID

    def answer(self, asked: Asked) -> Reply:
        path = asked.path.removeprefix(self.prefix)
        if path in self.replies:
            return self.replies[path]
        if TOKEN in str(asked.query) or not asked.path.startswith(self.prefix):
            return Reply(400)
        result = self._plex(path, asked) if self.kind == "plex" else self._emby(path, asked)
        if isinstance(result, bytes):
            return Reply(body=result, type="image/jpeg")
        if isinstance(result, int):
            return Reply(result, PAGE, "text/html")
        headers = {}
        if self.total_in_header and "totalSize" in result.get("MediaContainer", ()):
            headers["X-Plex-Container-Total-Size"] = str(result["MediaContainer"].pop("totalSize"))
        return Reply(body=json.dumps(self.change(asked, result)).encode(), headers=headers)

    def _plex(self, path: str, asked: Asked) -> Any:
        if path == "/identity":
            return {"MediaContainer": {"size": 0, "machineIdentifier": self.id, "version": "1.43"}}
        if asked.headers.get("x-plex-token") != TOKEN:
            return 401
        if path in self.images:
            return self.images[path]
        if asked.headers.get("accept") != "application/json" and not path.startswith("/photo/"):
            return 406
        if path == "/":
            return {"MediaContainer": {"friendlyName": "Living room", "machineIdentifier": self.id}}
        if path == "/library/sections":
            return {"MediaContainer": {"size": len(self.libraries), "Directory": [
                {"key": library.id, "title": library.name,
                 "type": {"series": "show"}.get(library.kind, library.kind),
                 "Location": [{"id": n, "path": folder} for n, folder in enumerate(library.folders)]}
                for library in self.libraries
            ]}}  # fmt: skip
        if path == "/photo/:/transcode":
            return self.images.get(asked.query["url"], 404)
        if found := re.fullmatch(r"/library/sections/([^/]+)/all", path):
            library = self._library(found[1])
            if library is None:
                return 404
            render = {"1": _plex_titles, "2": _plex_titles, "4": _plex_episodes}[asked.query["type"]]
            items = render(library)
            start = int(asked.query["X-Plex-Container-Start"])
            page = self._page(items, start, int(asked.query["X-Plex-Container-Size"]))
            container = {"size": len(page), "totalSize": len(items), "offset": start}
            return {"MediaContainer": container | ({"Metadata": page} if page else {})}
        return 404

    def _emby(self, path: str, asked: Asked) -> Any:
        info = {"ServerName": "Living room", "Id": self.id, "Version": "4.9"}
        if self.kind == "jellyfin":
            info |= {"ProductName": "Jellyfin Server", "Version": "12.4.0"}
        if path == "/System/Info/Public":
            return info
        if not self._signed_in(asked.headers):
            return 401
        if path in ("/System/Info", "/System/Info/Public"):
            return info
        if path == "/Library/VirtualFolders" and (self.kind == "jellyfin" or self.old_emby):
            return self._folders()
        if path == "/Library/VirtualFolders/Query" and self.kind == "emby" and not self.old_emby:
            return self._items(self._folders(), asked)
        if path == "/Items":
            library = self._library(asked.query["ParentId"])
            if library is None:
                return 404
            render = _emby_episodes if asked.query["IncludeItemTypes"] == "Episode" else _emby_titles
            items = render(library)
            if self.kind == "emby":
                for name in {"SeriesId", "ProductionYear"} - set(asked.query["Fields"].split(",")):
                    for item in items:
                        item.pop(name, None)
            answer = self._items(items, asked)
            if self.kind == "emby" and not answer["Items"]:
                # As the real one does here, and not for its libraries.
                answer["TotalRecordCount"] = 0
            return answer
        if found := re.fullmatch(r"/Videos/([^/]+)/AdditionalParts", path):
            return self._later_parts(found[1])
        if found := re.fullmatch(r"/Items/([^/]+)/Images/(Primary|Backdrop)", path):
            if (asked.query.get("Format") == "Jpg") != (self.kind == "jellyfin"):
                return 400
            return self.images.get(f"{found[1]}/{found[2]}/{asked.query['Tag']}", 404)
        return 404

    def _signed_in(self, headers: dict[str, str]) -> bool:
        if self.kind == "emby":
            return headers.get("x-emby-token") == TOKEN
        scheme, _, values = headers.get("authorization", "").partition(" ")
        return scheme == "MediaBrowser" and dict(re.findall(r'(\w+)="([^"]*)"', values)).get("Token") == TOKEN

    def _folders(self) -> list[dict[str, Any]]:
        types = {"movie": "movies", "series": "tvshows"}
        return [
            {"Name": library.name, "Locations": list(library.folders), "ItemId": library.id,
             "CollectionType": types.get(library.kind, library.kind)}
            for library in self.libraries
        ]  # fmt: skip

    def _later_parts(self, id: str) -> dict[str, Any] | int:
        for library in self.libraries:
            for title in library.titles:
                for video in (title, *title.episodes):
                    if video.id == id:
                        parts = [
                            {"Id": f"{id}-{n}", "Name": "Part", "MediaSources": _emby_media((file,))}
                            for n, file in enumerate(video.later_parts)
                        ]
                        return {"Items": parts, "TotalRecordCount": len(parts)}
        return 404

    def _items(self, items: list[Any], asked: Asked) -> dict[str, Any]:
        page = self._page(items, int(asked.query["StartIndex"]), int(asked.query["Limit"]))
        return {"Items": page, "TotalRecordCount": len(items)}

    def _library(self, id: str) -> FakeLibrary | None:
        return next((library for library in self.libraries if library.id == id), None)

    def _page(self, items: list[Any], start: int, size: int) -> list[Any]:
        return items[start : start + min(size, self.largest_page)]


def _given(**values: Any) -> dict[str, Any]:
    return {name: value for name, value in values.items() if value is not None}


def _plex_media(files: tuple[str, ...], later_parts: tuple[str, ...]) -> list[dict[str, Any]]:
    media = [{"id": n, "Part": [{"file": file}]} for n, file in enumerate(files)]
    if later_parts:
        media[0]["Part"] = [{"file": file} for file in (files[0], *later_parts)]
    return media


def _plex_titles(library: FakeLibrary) -> list[dict[str, Any]]:
    return [
        _given(
            ratingKey=title.id, title=title.name, year=title.year, summary=title.summary or "",
            updatedAt=title.updated, guid=f"plex://movie/{title.id}",
            Guid=[{"id": f"{name}://{id}"} for name, id in title.ids.items()] or None,
            thumb=title.poster and f"/library/metadata/{title.id}/thumb/{title.poster}",
            art=title.background and f"/library/metadata/{title.id}/art/{title.background}",
            Media=_plex_media(title.files, title.later_parts) if title.files else None,
        )
        for title in library.titles
    ]  # fmt: skip


def _plex_episodes(library: FakeLibrary) -> list[dict[str, Any]]:
    return [
        _given(
            ratingKey=f"{episode.id}-{n}", title=name, grandparentRatingKey=title.id,
            parentIndex=episode.season, index=None if episode.number is None else episode.number + n,
            Media=_plex_media(episode.files, episode.later_parts),
        )
        for title in library.titles
        for episode in title.episodes
        for n, name in enumerate(episode.names)
    ]  # fmt: skip


def _emby_media(files: tuple[str, ...]) -> list[dict[str, Any]]:
    return [{"Id": str(n), "Protocol": "File", "Path": file} for n, file in enumerate(files)]


def _part_count(video: FakeTitle | FakeEpisode) -> int | None:
    later = len(video.later_parts) + video.parts_left_out
    return later + 1 if later else None


def _emby_titles(library: FakeLibrary) -> list[dict[str, Any]]:
    return [
        _given(
            Id=title.id, Name=title.name, ProductionYear=title.year, Overview=title.summary,
            ProviderIds={name.capitalize(): id for name, id in title.ids.items()},
            ImageTags={"Primary": title.poster} if title.poster else {},
            BackdropImageTags=[title.background] if title.background else [],
            MediaSources=_emby_media(title.files),
            PartCount=_part_count(title),
        )
        for title in library.titles
    ]  # fmt: skip


def _emby_episodes(library: FakeLibrary) -> list[dict[str, Any]]:
    return [
        _given(
            Id=episode.id, Name=episode.names[0], SeriesId=title.id, ParentIndexNumber=episode.season,
            IndexNumber=episode.number,
            IndexNumberEnd=(episode.number or 0) + len(episode.names) - 1 if episode.names[1:] else None,
            MediaSources=_emby_media(episode.files),
            PartCount=_part_count(episode),
        )
        for title in library.titles
        for episode in title.episodes
    ]  # fmt: skip


@contextmanager
def serving(server: FakeMediaServer) -> Iterator[FakeMediaServer]:
    stopping = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        disable_nagle_algorithm = True

        def handle_one_request(self) -> None:
            try:
                super().handle_one_request()
            except ConnectionError:
                self.close_connection = True

        def do_GET(self) -> None:
            url = urlsplit(self.path)
            headers = {name.lower(): value for name, value in self.headers.items()}
            asked = Asked(self.command, url.path, dict(parse_qsl(url.query)), headers)
            server.asked.append(asked)
            self._send(server.answer(asked))

        do_POST = do_PUT = do_DELETE = do_GET

        def _send(self, reply: Reply) -> None:
            self.send_response(reply.status)
            self.send_header("Content-Type", reply.type)
            for name, value in reply.headers.items():
                self.send_header(name, value)
            if reply.chunked:
                self.send_header("Transfer-Encoding", "chunked")
            else:
                self.send_header("Content-Length", str(len(reply.body)))
            self.end_headers()
            body = reply.body
            if reply.chunked:
                body = b"%x\r\n%s\r\n0\r\n\r\n" % (len(body), body)
            if reply.sent is not None:
                body = body[: reply.sent]
                self.close_connection = True
            if not reply.pause:
                self.wfile.write(body)
                return
            for byte in body:
                if stopping.wait(reply.pause):
                    self.close_connection = True
                    return
                self.wfile.write(bytes([byte]))

        def log_message(self, format: str, *args: object) -> None:
            pass

    listener = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    listener.daemon_threads = True
    thread = threading.Thread(target=listener.serve_forever, kwargs={"poll_interval": 0.01})
    thread.start()
    server.address = f"http://127.0.0.1:{listener.server_port}{server.prefix}"
    try:
        yield server
    finally:
        stopping.set()
        listener.shutdown()
        listener.server_close()
        thread.join()
