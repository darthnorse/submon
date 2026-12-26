import os
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from time import monotonic
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Request
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session, sessionmaker

from submon.api.errors import ApiError
from submon.api.schemas import (
    FolderCheck,
    Id,
    LibraryFolder,
    LibraryItem,
    Page,
    RootToLink,
    ServerBody,
    ServerChange,
    ServerItem,
    ServerTest,
)
from submon.api.service import Background, Database, Service
from submon.db.engine import lock_writes
from submon.db.models import MediaServer, Root, shown
from submon.kinds import ServerKind
from submon.library.folders import sample, suggest_folder, to_relative
from submon.library.roots import check_new_root
from submon.servers import base
from submon.servers.base import Library, ServerError, ServerInfo, connect
from submon.servers.http import clean_address

USUAL_PORTS = {ServerKind.PLEX: 32400, ServerKind.JELLYFIN: 8096, ServerKind.EMBY: 8096}
_ASK_LIMIT = 20.0
_MOST_ASKING = 4

router = APIRouter()


def _sessions(request: Request) -> Iterator[sessionmaker[Session]]:
    service: Service = request.app.state.service
    yield service.sessions


Sessions = Annotated[
    sessionmaker[Session], Depends(_sessions, scope="function", max_concurrency=_MOST_ASKING)
]
"""For routes that wait for the media server or a disk, which must not hold a `Database` meanwhile.

Only a few run at the same time, so that a server that does not answer cannot hold all threads."""


@router.get("/servers")
def list_servers(db: Database) -> Page[ServerItem]:
    servers = db.scalars(select(MediaServer).order_by(MediaServer.id))
    return Page.whole([_item(db, server) for server in servers])


@router.post("/servers/test")
def test_server(body: ServerBody, sessions: Sessions) -> ServerTest:
    with sessions() as db:
        servers = db.scalars(select(MediaServer)).all()
    found = _find(body, servers)
    same = (server.id for server in servers if found.is_same(server))
    return ServerTest(address=found.address, name=found.info.name, same_as=next(same, None))


@router.post("/servers", status_code=201)
def add_server(body: ServerBody, sessions: Sessions) -> ServerItem:
    with sessions() as db:
        _refuse_a_second(db)
    found = _find(body, ())
    with sessions.begin() as db:
        lock_writes(db)
        _refuse_a_second(db)
        server = MediaServer()
        found.store(server)
        db.add(server)
        db.flush()
        return _item(db, server)


@router.put("/servers/{id}")
def change_server(id: Id, body: ServerChange, sessions: Sessions, worker: Background) -> ServerItem:
    with sessions() as db:
        before = get_server(db, id)
    found = _find(body, [before])
    with sessions.begin() as db:
        lock_writes(db)
        server = unchanged_server(db, before)
        if not found.is_same(server):
            if not body.confirm:
                raise _another_server()
            # Servers number their libraries alike. One with the same number would answer for the wrong files.
            unlinked = {"library_id": "", "server_folder": "", "library_gone": False}
            db.execute(update(Root).where(Root.server_id == id).values(unlinked))
            server.last_read = None
        found.store(server)
        db.flush()
        item = _item(db, server)
    worker.read_server()
    return item


@router.delete("/servers/{id}", status_code=204)
def remove_server(id: Id, db: Database) -> None:
    lock_writes(db)
    get_server(db, id)
    if db.scalar(select(Root.id).where(Root.server_id == id).limit(1)):
        raise ApiError(409, "has_libraries", "Remove the folders of this media server first.")
    db.execute(delete(MediaServer).where(MediaServer.id == id))


@router.get("/servers/{id}/libraries")
def list_libraries(id: Id, request: Request, sessions: Sessions) -> Page[LibraryItem]:
    media: Path = request.app.state.media
    with sessions() as db:
        row = get_server(db, id)
        roots = db.scalars(select(Root).where(Root.server_id == id)).all()
    linked = {(root.library_id, root.server_folder): root for root in roots if root.library_id}
    # One that needs its library again is suggested like a new one.
    taken = [folder_of(root) for root in linked.values()]
    with asking():
        server = open_server(row)
        libraries, left_out = server.libraries(), server.left_out()
    items = []
    for library in libraries:
        wanted = any((library.id, folder) not in linked for folder in library.folders)
        files, problem = _sample(server, library) if wanted else ([], None)
        folders = [
            LibraryFolder(server_folder=folder, root_id=root.id, sampled=0, suggestion=None)
            if (root := linked.get((library.id, folder)))
            else _suggest(folder, files, media, taken)
            for folder in library.folders
        ]
        items.append(
            LibraryItem(id=library.id, name=library.name, kind=library.kind, problem=problem, folders=folders)
        )
    items += [
        LibraryItem(id=None, name=each.name, kind=None, problem=each.reason, folders=[]) for each in left_out
    ]
    return Page.whole(items)


def folder_of(root: Root) -> Path:
    return Path(os.fsdecode(root.raw_path))


def get_server(db: Session, id: int) -> MediaServer:
    server = db.get(MediaServer, id)
    if server is None:
        raise ApiError(404, "not_found", "This media server does not exist.")
    return server


def unchanged_server(db: Session, before: MediaServer) -> MediaServer:
    """What a server was asked holds for the connection it was asked with. The caller has the write lock."""
    server = db.get(MediaServer, before.id)
    if server is None or _identity(server) != _identity(before):
        raise changed_meanwhile()
    return server


def changed_meanwhile() -> ApiError:
    return ApiError(409, "changed", "Something else was changed at the same time. Try again.", retryable=True)


def open_server(row: MediaServer) -> base.MediaServer:
    """The stored connection, as long as the same server answers there. Raises ServerError."""
    server = connect(row.kind, row.address, row.token, within=_ASK_LIMIT)
    if server.check().id != row.server_id:
        raise _another_server()
    return server


@contextmanager
def asking() -> Iterator[None]:
    try:
        yield
    except ServerError as error:
        raise _cannot_ask(error) from None


def check_folder(path: Path, others: Sequence[Path], server_folder: str, files: Sequence[str]) -> FolderCheck:
    check = check_new_root(path, others, server_folder, files)
    unproven = check.ok and not check.sampled
    return FolderCheck.model_validate(
        {
            "path": str(path),
            "confirmed": check.ok and not unproven,
            "problem": "nothing_to_compare" if unproven else check.problem,
            "sampled": check.sampled,
            "found": check.found,
            "examples": list(check.examples),
        }
    )


@dataclass(frozen=True)
class _Found:
    """A server that answered, and how."""

    kind: ServerKind
    address: str
    token: str
    info: ServerInfo

    def is_same(self, server: MediaServer) -> bool:
        return (self.kind, self.info.id) == (server.kind, server.server_id)

    def store(self, server: MediaServer) -> None:
        server.kind, server.address, server.token = self.kind, self.address, self.token
        server.name, server.server_id, server.problem = self.info.name, self.info.id, None


def _find(body: ServerBody, stored: Iterable[MediaServer]) -> _Found:
    """The first address that what was typed can mean, and that answers as a server of this kind."""
    with asking():
        addresses = _addresses(body.kind, body.address)
    token = body.token.get_secret_value().strip()
    if not token:
        # Whoever can use this page could otherwise have the token sent to a server of their own. That one
        # can claim to be the same, as servers tell their id to anyone, so only the address counts.
        same = (row for row in stored if row.kind == body.kind and row.address in addresses)
        if (row := next(same, None)) is None:
            message = "Enter the token. A stored one is only used for the address it was entered for."
            raise ApiError(422, "token_needed", message)
        addresses, token = [row.address], row.token
    problems: list[ServerError] = []
    end = monotonic() + _ASK_LIMIT
    for address in addresses:
        left = end - monotonic()
        if problems and left <= 0:
            break
        try:
            info = connect(body.kind, address, token, within=left).check()
        except ServerError as error:
            problems.append(error)
            if error.code == "refused":
                break
        else:
            return _Found(body.kind, address, token, info)
    # A server that answers is likelier the one that was meant.
    raise _cannot_ask(min(problems, key=lambda error: (error.code != "refused", error.code == "unreachable")))


def _addresses(kind: ServerKind, typed: str) -> list[str]:
    typed = typed.strip()
    if "://" in typed:
        return [clean_address(typed)]
    # Encrypted first, so that the token is not sent in the clear where that is not needed.
    likely = [clean_address(f"{scheme}://{typed}") for scheme in ("https", "http")]
    parts = urlsplit(likely[1])
    if parts.port is None and not parts.path:
        likely.insert(0, f"{likely[1]}:{USUAL_PORTS[kind]}")
    return likely


def _sample(server: base.MediaServer, library: Library) -> tuple[list[str], base.ErrorCode | None]:
    try:
        return server.sample_files(library), None
    except ServerError as error:
        return [], error.code


def _suggest(server_folder: str, files: Sequence[str], media: Path, taken: Sequence[Path]) -> LibraryFolder:
    here = [file for file in files if to_relative(server_folder, file)]
    folder = suggest_folder(server_folder, here, media)
    # The path comes back as text when the owner adds it.
    usable = folder is not None and shown(os.fsencode(folder)) == str(folder)
    return LibraryFolder(
        server_folder=server_folder,
        root_id=None,
        sampled=len(sample(here)),
        suggestion=check_folder(folder, taken, server_folder, here) if folder and usable else None,
    )


def _refuse_a_second(db: Session) -> None:
    if db.scalar(select(MediaServer.id).limit(1)):
        raise ApiError(409, "one_server", "A media server is connected already. Change that one instead.")


def _another_server() -> ApiError:
    return ApiError(409, "another_server", "A different media server answers at this address.")


def _cannot_ask(error: ServerError) -> ApiError:
    # A proxy may put its own page in place of a 502, and 401 means that the owner is signed out.
    return ApiError(424, error.code, str(error), retryable=error.code in ("unreachable", "busy"))


def _identity(server: MediaServer) -> tuple[str, ...]:
    return server.kind, server.address, server.token, server.server_id


def _item(db: Session, server: MediaServer) -> ServerItem:
    roots = db.scalars(select(Root).where(Root.server_id == server.id).order_by(Root.id)).all()
    return ServerItem(
        id=server.id,
        kind=server.kind,
        address=server.address,
        name=server.name,
        token_stored=bool(server.token),
        last_read=server.last_read,
        problem=server.problem,
        roots=len(roots),
        roots_to_link=[
            RootToLink(id=root.id, name=root.name, path=root.path, kind=root.media_type)
            for root in roots
            if not root.library_id
        ],
    )
