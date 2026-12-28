import os
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from time import monotonic
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Request
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session, sessionmaker

from submon.api.errors import ApiError, not_found
from submon.api.schemas import (
    FolderCheck,
    Id,
    LibraryFolder,
    LibraryItem,
    LibrarySize,
    Page,
    RootToLink,
    ServerBody,
    ServerChange,
    ServerItem,
    ServerTest,
)
from submon.api.service import Background, Database, Service
from submon.db.engine import lock_writes, write_if_free
from submon.db.models import MediaServer, Root, ServerSubtitle, shown
from submon.kinds import ServerKind
from submon.library.connection import locate_stored, open_stored
from submon.library.folders import SAMPLE, Looks, TooSlow, suggest_folders, to_relative
from submon.library.roots import FolderProblem, check_new_root
from submon.library.sidecars import mark_stale
from submon.servers import base
from submon.servers.base import Library, ServerError, ServerInfo, UntrustedCertificate, connect
from submon.servers.http import SAMPLE_PAGES, clean_address, plain_forms
from submon.servers.locate import locate
from submon.worker.supervisor import Worker

USUAL_PORTS = {ServerKind.PLEX: 32400, ServerKind.JELLYFIN: 8096, ServerKind.EMBY: 8096}
ASK_LIMIT = 20.0
"""Seconds for all requests to the media server together."""
LOOK_LIMIT = 10.0
_MORE_LIMIT = 10.0
"""Seconds for more pages of the server's list, for folders of which the first ones have few files."""
_SIZE_LIMIT = 5.0
"""Seconds for the sizes of all libraries together. They are only told, so nothing waits long for them."""
_MOST_AT_ONCE = 4
_SURE = 10
"""One hit of a sample with fewer files says little, unless the server lists no more of them."""
CONFIRMABLE: tuple[FolderProblem, ...] = (
    "few_files_found", "few_compared", "not_in_sample", "nothing_to_compare",
)  # fmt: skip
"""Problems with which the owner may use a folder all the same."""

router = APIRouter()


def _sessions(request: Request) -> Iterator[sessionmaker[Session]]:
    service: Service = request.app.state.service
    yield service.sessions


def _looks(request: Request) -> Looks:
    looks: Looks = request.app.state.looks
    return looks


Sessions = Annotated[
    sessionmaker[Session], Depends(_sessions, scope="function", max_concurrency=_MOST_AT_ONCE)
]
"""For routes that wait for the media server, which must not hold a `Database` meanwhile.

Only a few run at the same time, so that a server that does not answer cannot hold all threads."""

FolderSessions = Annotated[
    sessionmaker[Session], Depends(_sessions, scope="function", max_concurrency=_MOST_AT_ONCE)
]
"""For routes that look at folders too. Apart from the others, which then need not wait for a disk."""

FreeSessions = Annotated[sessionmaker[Session], Depends(_sessions)]
"""Without a limit, for what bounds its waiting in another way."""

Looking = Annotated[Looks, Depends(_looks)]


@router.get("/servers")
def list_servers(db: Database, worker: Background) -> Page[ServerItem]:
    # Before the servers: when a reading has ended by now, they have its result.
    reading = worker.is_reading_server()
    servers = db.scalars(select(MediaServer).order_by(MediaServer.id))
    return Page.whole([_item(db, server, reading=reading) for server in servers])


@router.post("/servers/test")
def test_server(body: ServerBody, sessions: Sessions) -> ServerTest:
    with sessions() as db:
        servers = db.scalars(select(MediaServer)).all()
    found = _find(body, servers)
    return ServerTest(address=found.address, name=found.info.name)


@router.post("/servers", status_code=201)
def add_server(body: ServerBody, sessions: Sessions, worker: Background) -> ServerItem:
    replaced_server(sessions, None)
    return store_server(sessions, worker, _find(body, ()), None)


@router.put("/servers/{id}")
def change_server(id: Id, body: ServerChange, sessions: Sessions, worker: Background) -> ServerItem:
    with sessions() as db:
        before = get_server(db, id)
    return store_server(sessions, worker, _find(body, [before]), before, confirm=body.confirm)


@router.delete("/servers/{id}", status_code=204)
def remove_server(id: Id, db: Database) -> None:
    lock_writes(db)
    get_server(db, id)
    if db.scalar(select(Root.id).where(Root.server_id == id).limit(1)):
        raise ApiError(409, "has_libraries", "Remove the folders of this media server first.")
    db.execute(delete(MediaServer).where(MediaServer.id == id))


@router.get("/servers/{id}/libraries")
def list_libraries(
    id: Id, request: Request, sessions: FolderSessions, looks: Looking, worker: Background
) -> Page[LibraryItem]:
    with sessions() as db:
        row = get_server(db, id)
        roots = db.scalars(select(Root).where(Root.server_id == id)).all()
    linked = {(root.library_id, root.server_folder): root for root in roots if root.library_id}
    with asking():
        server, libraries = open_server(sessions, row)
        if row.problem_code == "bad_answer":
            # Only another reading can show that it is over.
            worker.read_server()
        left_out = server.left_out()
        samples = take_samples(
            server,
            {
                library: [folder for folder in library.folders if (library.id, folder) not in linked]
                for library in libraries
            },
        )
        sizes = _take_sizes(server, libraries)
    listed = {(library.id, folder) for library in libraries for folder in library.folders}
    # One that needs its library again is suggested like a new one.
    taken = [folder_of(root) for key, root in linked.items() if key in listed or not root.library_gone]
    wanted = [(sample, folder) for sample in samples.values() for folder in sample.files]
    suggestions = _suggest(looks, wanted, request.app.state.media, taken)
    items = []
    for library, sample in samples.items():
        folders = []
        for folder in library.folders:
            if root := linked.get((library.id, folder)):
                added = LibraryFolder(
                    server_folder=folder, root_id=root.id, sampled=0, problem=None, suggestion=None
                )
                folders.append(added)
            else:
                folders.append(suggestions[library.id, folder])
        problem = sample.problem.code if sample.problem else None
        items.append(
            LibraryItem(
                id=library.id,
                name=library.name,
                kind=library.kind,
                problem=problem,
                size=sizes.get(library),
                folders=folders,
            )
        )
    items += [
        LibraryItem(id=None, name=each.name, kind=None, problem=each.reason, size=None, folders=[])
        for each in left_out
    ]
    return Page.whole(items)


def replaced_server(sessions: sessionmaker[Session], id: int | None) -> MediaServer | None:
    """The one that a new connection takes the place of. Without an `id` there must be none yet."""
    with sessions() as db:
        if id is not None:
            return get_server(db, id)
        _refuse_a_second(db)
        return None


def store_server(
    sessions: sessionmaker[Session],
    worker: Worker,
    found: Found,
    before: MediaServer | None,
    *,
    confirm: bool = False,
    check: Callable[[Session], None] = lambda db: None,
) -> ServerItem:
    """`before` is the row it takes the place of, as `replaced_server` gave it. `check` can still raise."""
    with sessions.begin() as db:
        lock_writes(db)
        check(db)
        if before is None:
            _refuse_a_second(db)
            server = MediaServer()
            found.store(server)
            db.add(server)
            db.flush()
            return _item(db, server, reading=False)
        server = unchanged_server(db, before)
        must_be_confirmed(server, found.kind, found.info.id, confirm=confirm)
        if not found.is_same(server):
            # Servers number their libraries alike. One with the same number would answer for the wrong files.
            unlinked = {"library_id": "", "server_folder": "", "library_gone": False}
            db.execute(update(Root).where(Root.server_id == server.id).values(unlinked))
            server.last_read = None
            # The numbers of its subtitles can be those of others on the new one.
            mark_stale(db, set(db.scalars(select(ServerSubtitle.media_file_id))))
            db.execute(delete(ServerSubtitle))
        found.store(server)
        db.flush()
        item = _item(db, server, reading=True)
    worker.read_server()
    return item


def folder_of(root: Root) -> Path:
    return Path(os.fsdecode(root.raw_path))


def get_server(db: Session, id: int) -> MediaServer:
    server = db.get(MediaServer, id)
    if server is None:
        raise not_found("media server")
    return server


def unchanged_server(db: Session, before: MediaServer) -> MediaServer:
    """What a server was asked holds for the connection it was asked with. The caller has the write lock."""
    server = before.still(db)
    if server is None:
        raise changed_meanwhile()
    return server


def changed_meanwhile() -> ApiError:
    return ApiError(409, "changed", "Something else was changed at the same time. Try again.", retryable=True)


def open_server(sessions: sessionmaker[Session], row: MediaServer) -> tuple[base.MediaServer, list[Library]]:
    """The stored connection, as long as the same server answers there, and its libraries. Raises ServerError.

    How it went is stored, so that the page of the server does not show what was true before."""
    try:
        server = open_stored(sessions, row, within=ASK_LIMIT)
        base.must_be(server, row.server_id)
        libraries = server.libraries()
    except ServerError as error:
        _note(sessions, row, error)
        raise
    _note(sessions, row, None)
    return server, libraries


def _note(sessions: sessionmaker[Session], row: MediaServer, error: ServerError | None) -> None:
    code = error.code if error else None
    if code == row.problem_code or (error is None and row.problem_code == "bad_answer"):
        # That one may be about the list of a library, which was not read now.
        return

    def write(db: Session) -> None:
        if now := row.still(db):
            now.note(error)

    write_if_free(sessions, write)


@contextmanager
def asking() -> Iterator[None]:
    try:
        yield
    except ServerError as error:
        raise cannot_ask(error) from None


class Sample:
    """Files of one library, by those of its folders that were asked for."""

    def __init__(self, server: base.MediaServer, library: Library, folders: Sequence[str]) -> None:
        self.library = library
        self.files: dict[str, list[str]] = {folder: [] for folder in folders}
        self.complete = False
        """The server lists no more than these."""
        self.problem: ServerError | None = None
        self.pages = 0
        self.ended = not folders
        self._list = server.sample_files(library)
        self._seen: set[str] = set()

    @property
    def is_thin(self) -> bool:
        return not self.ended and any(len(files) < _SURE for files in self.files.values())

    def take(self) -> None:
        """One more page."""
        try:
            page = next(self._list)
        except StopIteration:
            self.ended = self.complete = True
            return
        except ServerError as error:
            self.ended = True
            if not self.pages:
                self.problem = error
            return
        self.pages += 1
        for file in page:
            if file not in self._seen:
                self._seen.add(file)
                for folder, files in self.files.items():
                    if to_relative(folder, file):
                        files.append(file)


def take_samples(server: base.MediaServer, folders: Mapping[Library, Sequence[str]]) -> dict[Library, Sample]:
    samples = {library: Sample(server, library, wanted) for library, wanted in folders.items()}
    for sample in samples.values():
        while not sample.ended and sample.pages < SAMPLE_PAGES:
            sample.take()
    end = monotonic() + _MORE_LIMIT
    # In turns, so that one long list does not use up the time of the others.
    while thin := [sample for sample in samples.values() if sample.is_thin]:
        for sample in thin:
            if monotonic() >= end:
                return samples
            sample.take()
    return samples


def _take_sizes(server: base.MediaServer, libraries: Iterable[Library]) -> dict[Library, LibrarySize]:
    """Without those that the server does not tell."""
    sizes = {}
    end = monotonic() + _SIZE_LIMIT
    for library in libraries:
        with suppress(ServerError):
            if size := server.size(library, within=end - monotonic()):
                sizes[library] = LibrarySize(titles=size.titles, episodes=size.episodes)
    return sizes


def look[T](looks: Looks, work: Callable[[], T], *, within: float | None = None) -> T:
    """Only for so long, and only while few others wait for folders that do not answer."""
    try:
        return looks.run(lambda stopped: work(), within=LOOK_LIMIT if within is None else within)
    except TooSlow:
        message = "The folder did not answer in time. Is its disk or share available?"
        raise ApiError(424, "too_slow", message, retryable=True) from None


def check_folder(
    path: Path, others: Sequence[Path], server_folder: str, files: Sequence[str], *, complete: bool
) -> FolderCheck:
    """`complete`: there are no more such files."""
    check = check_new_root(path, others, server_folder, files)
    problem = check.problem
    if check.ok and not complete and check.sampled < _SURE:
        problem = "few_compared" if check.sampled else "not_in_sample"
    elif check.ok and not check.sampled:
        problem = "nothing_to_compare"
    return FolderCheck.model_validate(
        {
            "path": shown(os.fsencode(path)),
            "confirmed": problem is None,
            "problem": problem,
            "sampled": check.sampled,
            "found": check.found,
            "examples": list(check.examples),
        }
    )


@dataclass(frozen=True)
class Found:
    """A server that answered, and how."""

    kind: ServerKind
    address: str
    token: str = field(repr=False)
    info: ServerInfo

    def is_same(self, server: MediaServer) -> bool:
        return is_server(server, self.kind, self.info.id)

    def store(self, server: MediaServer) -> None:
        # That one is about its lists. Only a reading can show that it is over.
        if not (self.is_same(server) and server.problem_code == "bad_answer"):
            server.note(None)
        server.kind, server.address, server.token = self.kind, self.address, self.token
        server.name, server.server_id = self.info.name, self.info.id


def is_server(server: MediaServer, kind: ServerKind, id: str) -> bool:
    return (server.kind, server.server_id) == (kind, id)


def must_be_confirmed(before: MediaServer | None, kind: ServerKind, id: str, *, confirm: bool) -> None:
    """Before another server than `before` gets a password or token, or takes its place."""
    if before and not confirm and not is_server(before, kind, id):
        raise cannot_ask(base.another_server())


def _find(body: ServerBody, stored: Iterable[MediaServer]) -> Found:
    """The first address that what was typed can mean, and that answers as a server of this kind."""
    with asking():
        addresses = meant_addresses(body.kind, body.address)
    token = body.token.get_secret_value().strip()
    if not token:
        # Whoever can use this page could otherwise have the token sent to a server of their own. That one
        # can claim to be the same, as servers tell their id to anyone, so only the address counts.
        same = (row for row in stored if row.kind == body.kind and row.address in addresses)
        message = "Enter the token. A stored one is only used for the address it was entered for."
        if (row := next(same, None)) is None:
            raise ApiError(422, "token_needed", message)
        if not row.token:
            raise ApiError(422, "token_needed", "SubMon can no longer read the stored token. Enter it again.")
        end = monotonic() + ASK_LIMIT
        with asking():
            try:
                address = locate_stored(row, within=ASK_LIMIT)
                server = connect(row.kind, address, row.token, within=end - monotonic())
                info = base.must_be(server, row.server_id)
            except UntrustedCertificate as error:
                raise error.with_advice(encrypted_only=False) from None
            except ServerError as error:
                if error.code == "another_server":
                    # Not that code, which asks for a confirmation: confirmed or not, this needs a token.
                    message = (
                        "Another media server answers at this address. Enter its token, or change the "
                        "address if yours has moved."
                    )
                    raise ApiError(422, "token_needed", message) from None
                raise
        return Found(row.kind, address, row.token, info)
    with asking():
        address, info = first_answer(
            body.kind,
            addresses,
            within=ASK_LIMIT,
            token=token,
        )
    return Found(body.kind, address, token, info)


def first_answer(
    kind: ServerKind, addresses: Sequence[str], *, within: float, token: str | None = None
) -> tuple[str, ServerInfo]:
    """One after another, until one works or refuses `token`. Without one they only say who they are. Each
    may send SubMon on to another address, which is then the one given.

    A certificate that cannot be verified rules out the plain forms of its address and of the one that led
    there, which must come later."""
    problems: list[ServerError] = []
    ruled_out = set[str]()
    end = monotonic() + within
    for number, address in enumerate(addresses):
        left = end - monotonic()
        if problems and left <= 0:
            break
        if address in ruled_out:
            continue
        share = left / (len(addresses) - number)
        until = monotonic() + share
        try:
            final, info = locate(kind, address, within=share)
            if final in ruled_out:
                continue
            if token is not None:
                info = connect(kind, final, token, within=until - monotonic()).check()
            return final, info
        except ServerError as error:
            problems.append(error)
            if isinstance(error, UntrustedCertificate):
                ruled_out |= plain_forms(address) | plain_forms(error.address)
            if error.code == "refused":
                break
    raise base.most_telling(problems)


def meant_addresses(kind: ServerKind, typed: str) -> list[str]:
    typed = typed.strip()
    if "://" in typed:
        return [clean_address(typed)]
    clean_address(f"http://{typed}")
    parts = urlsplit(f"http://{typed}")
    hosts = [f"{parts.netloc}{parts.path}"]
    if parts.port is None and not parts.path.strip("/"):
        hosts.insert(0, f"{parts.netloc.removesuffix(':')}:{USUAL_PORTS[kind]}")
    # Encrypted first, so that a password or token is not sent in the clear where that is not needed.
    return [clean_address(f"{scheme}://{host}") for scheme in ("https", "http") for host in hosts]


def _suggest(
    looks: Looks, wanted: Sequence[tuple[Sample, str]], media: Path, taken: Sequence[Path]
) -> dict[tuple[str, str], LibraryFolder]:
    """By library and server folder."""
    found: dict[int, FolderCheck | None] = {}

    def work(stopped: Callable[[], bool]) -> None:
        asked = [(folder, sample.files[folder]) for sample, folder in wanted]
        for number, path in suggest_folders(asked, media, stopped=stopped):
            sample, folder = wanted[number]
            # The path comes back as text when the owner adds it.
            usable = path is not None and shown(os.fsencode(path)) == str(path)
            found[number] = (
                check_folder(path, taken, folder, sample.files[folder], complete=sample.complete)
                if path and usable
                else None
            )

    # What was found until then counts all the same.
    with suppress(TooSlow):
        looks.run(work, within=LOOK_LIMIT)
    # The look may still go on.
    known = dict(found)
    folders = {}
    for number, (sample, folder) in enumerate(wanted):
        count = min(len(sample.files[folder]), SAMPLE)
        suggestion = known.get(number)
        problem: str | None = None
        if not count:
            problem = "nothing_to_compare" if sample.complete else "not_in_sample"
        elif suggestion is None:
            problem = "not_found" if number in known else "too_slow"
        folders[sample.library.id, folder] = LibraryFolder.model_validate(
            {
                "server_folder": folder,
                "root_id": None,
                "sampled": count,
                "problem": problem,
                "suggestion": suggestion,
            }
        )
    return folders


def _refuse_a_second(db: Session) -> None:
    if db.scalar(select(MediaServer.id).limit(1)):
        raise ApiError(409, "one_server", "A media server is connected already. Change that one instead.")


def cannot_ask(error: ServerError) -> ApiError:
    # A proxy may put its own page in place of a 502, and 401 means that the owner is signed out.
    status = 409 if error.code == "another_server" else 424
    return ApiError(status, error.code, str(error), retryable=error.code in ("unreachable", "busy"))


def _item(db: Session, server: MediaServer, *, reading: bool) -> ServerItem:
    roots = db.scalars(select(Root).where(Root.server_id == server.id).order_by(Root.id)).all()
    return ServerItem(
        id=server.id,
        kind=server.kind,
        address=server.address,
        name=server.name,
        token_stored=bool(server.token),
        last_read=server.last_read,
        reading=reading,
        problem=server.problem_code,
        problem_message=server.problem,
        roots=len(roots),
        roots_to_link=[
            RootToLink(id=root.id, name=root.name, path=root.path, kind=root.media_type)
            for root in roots
            if not root.library_id
        ],
    )
