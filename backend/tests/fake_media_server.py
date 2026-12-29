"""A media server on this machine that answers like Plex, Jellyfin or Emby, from the same library."""

import json
import re
import socket
import ssl
import sys
import threading
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import parse_qsl, urlsplit

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

TOKEN = "s3cret-T0ken"  # noqa: S105
SERVER_ID = "server-1"
JPEG = b"\xff\xd8\xff\xe0" + b"picture"
USER_TOKEN = "us3r-T0ken"  # noqa: S105
"""How every token begins that a user gets by signing in."""
PAGE = b"<!doctype html><html><body>Welcome</body></html>"


@dataclass
class FakeSubtitle:
    """One outside of the video. `path` is where Jellyfin and Emby say that it is."""

    id: int
    content: bytes
    tag: str | None = "swe"
    title: str | None = None
    codec: str = "srt"
    path: str = "/config/metadata/library/98/film.swe.srt"
    forced: bool = False
    hearing_impaired: bool = False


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
    body: bytes = b""


@dataclass
class FakeUser:
    password: str
    administrator: bool = True
    all_folders: bool = True
    disabled: bool = False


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
    subtitles: dict[str, list[FakeSubtitle]] = field(default_factory=dict)
    """By video."""
    sizes: dict[str, int] = field(default_factory=dict)
    """By video, as the server says. What was added last is last in its library."""
    old_emby: bool = False
    total_in_header: bool = False
    """Plex may give the length of a list there only."""
    change: Callable[[Asked, Any], Any] = lambda asked, answer: answer
    replies: dict[str, Reply] = field(default_factory=dict)
    """Given instead of the usual answer, by path."""
    asked: list[Asked] = field(default_factory=list)
    address: str = ""
    id: str = SERVER_ID
    users: dict[str, FakeUser] = field(default_factory=dict)
    issued: dict[tuple[str, str], str] = field(default_factory=dict)
    """The tokens of signed-in users, by user and device. Signing in again on a device ends its last one."""

    def answer(self, asked: Asked) -> Reply:
        path = asked.path.removeprefix(self.prefix)
        if path in self.replies:
            return self.replies[path]
        if TOKEN in str(asked.query) or not asked.path.startswith(self.prefix):
            return Reply(400)
        if asked.method != "GET":
            return self._sign_in(asked) if path == "/Users/AuthenticateByName" else Reply(405)
        result = self._plex(path, asked) if self.kind == "plex" else self._emby(path, asked)
        if isinstance(result, bytes):
            return Reply(body=result, type="image/jpeg" if result.startswith(b"\xff\xd8") else "text/html")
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
        if found := re.fullmatch(r"/library/streams/(\d+)", path):
            held = (each for some in self.subtitles.values() for each in some)
            return next((each.content for each in held if each.id == int(found[1])), 404)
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
            if asked.query.get("includeElements") == "Stream":
                for part in (
                    part for item in items for media in item.get("Media", ()) for part in media["Part"]
                ):
                    part["Stream"] = _plex_streams(self.subtitles.get(part["file"], ()))
            for part in (part for item in items for media in item.get("Media", ()) for part in media["Part"]):
                if part["file"] in self.sizes:
                    part["size"] = self.sizes[part["file"]]
            if asked.query.get("sort") == "addedAt:desc":
                items.reverse()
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
        if path == "/Items" and "Ids" in asked.query:
            items = [item for library in self.libraries for item in self._videos(library)]
            items = [item for item in items if item["Id"] in asked.query["Ids"].split(",")]
            return {"Items": items, "TotalRecordCount": len(items)}
        if found := re.fullmatch(r"/Videos/([^/]+)/([^/]+)/Subtitles/(\d+)/Stream\.(\w+)", path):
            return self._text(*found.groups())
        if path == "/Items":
            library = self._library(asked.query["ParentId"])
            if library is None:
                return 404
            if asked.query["IncludeItemTypes"] == ("Movie" if library.kind == "movie" else "Episode"):
                items = self._videos(library)
            else:
                items = _emby_titles(library) if library.kind != "movie" else []
            if (asked.query.get("SortBy"), asked.query.get("SortOrder")) == ("DateCreated", "Descending"):
                items.reverse()
            if self.kind == "emby":
                for name in {"SeriesId", "ProductionYear"} - set(asked.query.get("Fields", "").split(",")):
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

    def _videos(self, library: FakeLibrary) -> list[dict[str, Any]]:
        items = _emby_titles(library) if library.kind == "movie" else _emby_episodes(library)
        for source in (source for item in items for source in item["MediaSources"]):
            source["MediaStreams"] = _emby_streams(self.subtitles.get(source["Path"], ()))
            if source["Path"] in self.sizes:
                source["Size"] = self.sizes[source["Path"]]
        return items

    def _text(self, id: str, source: str, index: str, ending: str) -> bytes | int:
        for item in (item for library in self.libraries for item in self._videos(library)):
            for each in item["MediaSources"]:
                if (item["Id"], each["Id"]) == (id, source):
                    for track, held in zip(
                        each["MediaStreams"][2:], self.subtitles.get(each["Path"], ()), strict=True
                    ):
                        if track["Index"] == int(index) and held.path.endswith(f".{ending}"):
                            return held.content
        return 404

    def _signed_in(self, headers: dict[str, str]) -> bool:
        valid = {TOKEN, *self.issued.values()}
        if self.kind == "emby":
            return headers.get("x-emby-token") in valid
        scheme, values = _authorization(headers)
        return scheme == "MediaBrowser" and values.get("Token") in valid

    def _sign_in(self, asked: Asked) -> Reply:
        scheme, values = _authorization(asked.headers)
        named = all(values.get(name) for name in ("Client", "Device", "DeviceId", "Version"))
        if self.kind == "plex" or scheme != ("Emby" if self.kind == "emby" else "MediaBrowser") or not named:
            return Reply(400)
        given = json.loads(asked.body)
        user = self.users.get(given["Username"])
        if user is None or user.password != given["Pw"]:
            return Reply(401)
        if user.disabled:
            return Reply(403)
        device = given["Username"], values["DeviceId"]
        self.issued[device] = f"{USER_TOKEN}-{len(self.issued)}"
        policy = {
            "IsAdministrator": user.administrator,
            "IsDisabled": False,
            "EnableAllFolders": user.all_folders,
        }
        answer = {
            "User": {"Name": given["Username"], "Id": "u1", "Policy": policy},
            "AccessToken": self.issued[device],
            "ServerId": self.id,
        }
        return Reply(body=json.dumps(self.change(asked, answer)).encode())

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


def _authorization(headers: dict[str, str]) -> tuple[str, dict[str, str]]:
    scheme, _, values = headers.get("authorization", "").partition(" ")
    return scheme, dict(re.findall(r'(\w+)="([^"]*)"', values))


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


def _emby_streams(held: Iterable[FakeSubtitle]) -> list[dict[str, Any]]:
    inside = [
        {"Type": "Video", "Index": 0, "Codec": "h264", "IsExternal": False},
        {"Type": "Subtitle", "Index": 1, "Codec": "subrip", "IsExternal": False, "Language": "eng"},
    ]
    return inside + [
        _given(
            Type="Subtitle", Index=n, Codec=each.codec, IsExternal=True, Path=each.path, Language=each.tag,
            Title=each.title, IsForced=each.forced, IsHearingImpaired=each.hearing_impaired,
        )
        for n, each in enumerate(held, 2)
    ]  # fmt: skip


def _plex_streams(held: Iterable[FakeSubtitle]) -> list[dict[str, Any]]:
    inside = [
        {"id": 900, "streamType": 1, "codec": "h264", "index": 0},
        {"id": 901, "streamType": 3, "codec": "srt", "index": 1, "languageTag": "en"},
    ]
    return inside + [
        _given(
            id=each.id, key=f"/library/streams/{each.id}", streamType=3, codec=each.codec, format=each.codec,
            languageTag=each.tag, languageCode=each.tag, title=each.title,
            forced=each.forced or None, hearingImpaired=each.hearing_impaired,
        )
        for each in held
    ]  # fmt: skip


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


class Answering(Protocol):
    prefix: str
    address: str
    asked: list[Asked]

    def answer(self, asked: Asked) -> Reply: ...


def own_certificate(folder: Path) -> ssl.SSLContext:
    """For localhost, and signed by nobody that a client trusts."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "localhost")])
    now = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder(name, name, key.public_key(), x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
        .sign(key, hashes.SHA256())
    )
    file = folder / "certificate.pem"
    form = serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    file.write_bytes(key.private_bytes(*form) + certificate.public_bytes(serialization.Encoding.PEM))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(file)
    return context


@contextmanager
def serving[Fake: Answering](
    server: Fake, tls: ssl.SSLContext | None = None, *, at: tuple[str, int] = ("127.0.0.1", 0)
) -> Iterator[Fake]:
    """With `tls` it speaks that too, on the same port, as somebody who wants to read along would."""
    stopping = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        disable_nagle_algorithm = True

        def setup(self) -> None:
            if tls and self.request.recv(1, socket.MSG_PEEK) == b"\x16":
                self.request = tls.wrap_socket(self.request, server_side=True)
            super().setup()

        def handle_one_request(self) -> None:
            try:
                super().handle_one_request()
            except ConnectionError:
                self.close_connection = True

        def do_GET(self) -> None:
            url = urlsplit(self.path)
            headers = {name.lower(): value for name, value in self.headers.items()}
            body = self.rfile.read(int(headers.get("content-length", 0)))
            asked = Asked(self.command, url.path, dict(parse_qsl(url.query)), headers, body)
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

    class Listener(ThreadingHTTPServer):
        def handle_error(self, request: Any, client_address: Any) -> None:
            if not isinstance(sys.exception(), ssl.SSLError):
                super().handle_error(request, client_address)

    listener = Listener(at, Handler)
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
