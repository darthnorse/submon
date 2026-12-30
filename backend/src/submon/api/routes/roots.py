import os
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from sqlalchemy import and_, delete, exists, func, or_, select
from sqlalchemy.orm import Session, sessionmaker

from submon.api.errors import ApiError, not_found
from submon.api.routes.scans import scan_item
from submon.api.routes.servers import (
    ASK_LIMIT,
    CONFIRMABLE,
    LOOK_LIMIT,
    FolderSessions,
    FreeSessions,
    Looking,
    asking,
    changed_meanwhile,
    check_folder,
    folder_of,
    get_server,
    look,
    open_server,
    take_samples,
    unchanged_server,
)
from submon.api.schemas import (
    FolderCheck,
    FolderToCheck,
    Id,
    Link,
    NewRoot,
    NewVideosAnswer,
    Page,
    RootChange,
    RootItem,
    ScanToAccept,
)
from submon.api.service import Background, Database, Files, Queue, Snapshot
from submon.db.engine import lock_writes
from submon.db.models import ACTIVE_SCANS, Actor, Batch, Health, MediaFile, MediaServer, Root, Scan, ScanState
from submon.downloads import older
from submon.downloads.automatic import answer, switch_on, too_many
from submon.library.folders import Looks, TooSlow
from submon.library.roots import FolderProblem, WriteProblem, health_of, known_files, without_dots
from submon.servers.base import Library
from submon.worker.schedule import request_scan, stop_scan

_PROBLEMS: dict[FolderProblem, str] = {
    "not_absolute": "Enter the whole path, beginning with a slash.",
    "missing": "SubMon does not see this folder. Is it mounted?",
    "not_a_folder": "This is not a folder.",
    "unreadable": "SubMon may not read this folder.",
    "already_added": "This folder was added already.",
    "inside_another": "This folder is inside one that was added already.",
    "contains_another": "This folder contains one that was added already.",
    "empty": "This folder is empty.",
    "few_files_found": "Too few of the known videos are in this folder.",
    "few_compared": "Only a few videos of the media server could be looked for in this folder.",
    "not_in_sample": "The media server did not name a video of this folder in time.",
    "nothing_to_compare": "No videos are known that could be looked for in this folder.",
    "server_folder_added": "This folder of the media server was added already, at another path.",
    "other_kind": "This library holds another kind of video. Remove the folder and add it again.",
}

_UNFINISHED = (
    "SubMon was interrupted while it changed a file in this folder, and could not finish that yet. If its "
    "disk or share is away, bring it back and try again. Otherwise a file may keep a name that begins with "
    ".submon-."
)
WRITE_PROBLEMS: dict[WriteProblem, str] = {
    "folder_read_only": "This folder is mounted read-only. Mount it with write access and try again.",
    "folder_not_permitted": "SubMon may not write in this folder. Check its owner and permissions.",
    "disk_full": "The disk of this folder is full.",
    "folder_not_supported": "The disk or share of this folder cannot save a file without risk to others.",
    "folder_not_writable": "SubMon could not save a file in this folder. Its log has the details.",
    "folder_elsewhere": "This folder leads to another place than when you allowed SubMon to save subtitles "
    "in it. If that is right, allow it again.",
    "unfinished_changes": _UNFINISHED,
}

router = APIRouter()


@router.get("/roots")
def list_roots(db: Snapshot) -> Page[RootItem]:
    return Page.whole(_items(db, db.scalars(select(Root).order_by(Root.id)).all()))


@router.post("/roots/check")
def check_root(body: FolderToCheck, sessions: FolderSessions, looks: Looking) -> FolderCheck:
    server, roots = _now(sessions, body.server_id)
    if body.root_id is not None and body.root_id not in [root.id for root in roots]:
        raise not_found("folder")
    library, files, complete = _ask(sessions, server, body)
    return _examine(looks, Path(body.path), roots, body.root_id, body, library, files, complete)[1]


@router.post("/roots", status_code=201)
def add_root(body: NewRoot, sessions: FolderSessions, looks: Looking, worker: Background) -> RootItem:
    server, roots = _now(sessions, body.server_id)
    library, files, complete = _ask(sessions, server, body)
    path, check = _examine(looks, Path(body.path), roots, None, body, library, files, complete)
    _refuse(check, confirmed=body.confirm)
    with sessions.begin() as db:
        lock_writes(db)
        unchanged_server(db, server)
        _refuse_changed(db, roots)
        root = Root(
            server_id=server.id,
            raw_path=os.fsencode(path),
            name=body.name or library.name or path.name,
            media_type=library.kind,
            library_id=library.id,
            server_folder=body.server_folder,
            exclusions=_patterns(body.exclusions),
        )
        db.add(root)
        db.flush()
        request_scan(db, root.id, Actor.OWNER)
        [item] = _items(db, [root])
    worker.wake()
    return item


@dataclass(frozen=True)
class _Move:
    """A new place or library of a root that was looked at, and what that look holds for."""

    path: Path | None
    link: Link | None
    server: MediaServer
    roots: Sequence[Root]


def _library_files(request: Request) -> Files:
    files: Files = request.app.state.service.files
    return files


LibraryFiles = Annotated[Files, Depends(_library_files)]


def _finish_changes(files: Files, looks: Looks, id: int) -> None:
    """Before the folder is no longer where the journal says, as nobody would look for them there again."""
    if not files.open_work(id):
        return
    try:
        unfinished = looks.run(lambda stopped: files.recover(id), within=LOOK_LIMIT)
    except TooSlow:
        unfinished = 1
    if unfinished:
        raise _unfinished_changes()


def _unfinished_changes() -> ApiError:
    return ApiError(409, "unfinished_changes", _UNFINISHED, retryable=True)


@contextmanager
def _giving_up(files: Files, id: int, wanted: bool) -> Iterator[None]:
    """Before the database forgets the folder's path, so that a crash in between brings nothing back there."""
    given_up = files.give_up(id) if wanted else ()
    if given_up is None:
        raise _unfinished_changes()
    try:
        yield
    except BaseException:
        files.take_back(id, given_up)
        raise


def _look_at_move(
    id: Id, body: RootChange, sessions: FreeSessions, looks: Looking, library_files: LibraryFiles
) -> _Move | None:
    """None when the root stays where it is. Then nothing is asked and no folder looked at."""
    if body.path is None and body.link is None:
        return None
    with sessions() as db:
        before = _get(db, id)
        server, roots = get_server(db, before.server_id), db.scalars(select(Root).order_by(Root.id)).all()
        here = folder_of(before)
        # What is shown of a name that is not valid UTF-8 may come back, and is not another folder.
        path = here if body.path in (None, before.path) else Path(body.path)
        link = body.link if body.link and _link(body.link) != _link(before) else None
        if path == here and not link:
            return None
        known = [] if link else known_files(db, before)
    if link:
        # In a look too, because those bound how many requests wait here.
        library, files, complete = look(looks, lambda: _ask(sessions, server, link), within=ASK_LIMIT + 5)
        found, check = _examine(looks, path, roots, id, link, library, files, complete)
    else:
        # What SubMon knows of the folder says enough, also while the media server is away.
        everything = Link(library_id="", server_folder="/")
        files = [f"/{os.fsdecode(file)}" for file in known]
        found, check = _examine(looks, path, roots, id, everything, None, files, True)
    _refuse(check, confirmed=body.confirm)
    if found != here and not body.leave_unfinished:
        _finish_changes(library_files, looks, id)
    return _Move(None if found == here else found, link, server, roots)


@dataclass(frozen=True)
class _Tried:
    raw_path: bytes
    place: Path
    """Where that path led, without links. A file could be saved there."""


def _try_writing(
    id: Id, body: RootChange, sessions: FreeSessions, looks: Looking, files: LibraryFiles
) -> _Tried | None:
    """None when writing is not to be allowed."""
    if not body.may_write:
        return None
    with sessions() as db:
        root = _get(db, id)
        if root.path != body.shown_path:
            raise changed_meanwhile()
        raw_path, health, detail = root.raw_path, root.health, root.health_detail
        known = known_files(db, root)
    if health is not Health.OK:
        raise _away(detail)

    def work() -> tuple[Path, Health, str | None, WriteProblem | None]:
        # First, so that what is looked at next is the same place as the one that is tried.
        place = Path(os.fsdecode(raw_path)).resolve()
        found, reason = health_of(os.fsencode(place), lambda: known)
        problem = files.why_not_writable(id, place) if found is Health.OK else None
        return place, found, reason, problem

    place, health, detail, problem = look(looks, work)
    if health is not Health.OK:
        raise _away(detail)
    if problem:
        raise ApiError(409, problem, WRITE_PROBLEMS[problem])
    return _Tried(raw_path, place)


def _away(detail: str | None) -> ApiError:
    return ApiError(409, "folder_away", detail or "The folder is not as SubMon knows it.", retryable=True)


@router.patch("/roots/{id}")
def change_root(
    id: Id,
    body: RootChange,
    # Before `db`, so that nothing of the database is held while folders are looked at.
    move: Annotated[_Move | None, Depends(_look_at_move)],
    tried: Annotated[_Tried | None, Depends(_try_writing)],
    db: Database,
    worker: Background,
    files: LibraryFiles,
) -> RootItem:
    with _giving_up(files, id, bool(move and move.path and body.leave_unfinished)):
        item = _change(db, id, body, move, tried)
    if move and move.link:
        worker.read_server()
    else:
        worker.wake()
    return item


def _change(db: Session, id: int, body: RootChange, move: _Move | None, tried: _Tried | None) -> RootItem:
    lock_writes(db)
    root = _get(db, id)
    if move:
        if move.link:
            unchanged_server(db, move.server)
        _refuse_changed(db, move.roots)
    if tried and (root.raw_path != tried.raw_path or root.health is not Health.OK):
        raise changed_meanwhile()
    if body.may_write is not None:
        root.allowed_place = os.fsencode(tried.place) if tried else None
    if body.name is not None:
        root.name = body.name
    if move and move.link:
        root.library_id, root.server_folder = _link(move.link)
        root.library_gone = False
    patterns = root.exclusions if body.exclusions is None else _patterns(body.exclusions)
    if (move and move.path) or patterns != root.exclusions:
        for scan in db.scalars(select(Scan.id).where(Scan.root_id == id, Scan.state.in_(ACTIVE_SCANS))):
            stop_scan(db, scan)
        if move and move.path:
            root.raw_path = os.fsencode(move.path)
            root.allowed_place = None
        root.exclusions = patterns
        db.flush()
        request_scan(db, id, Actor.OWNER)
    if body.automatic and root.allowed_place is None:
        raise ApiError(409, "not_allowed", "Allow SubMon to save subtitles in this folder first.")
    if body.automatic is False or root.allowed_place is None:
        root.automatic_since = root.automatic_accepted = None
    elif body.automatic and root.automatic_since is None:
        switch_on(db, root)
    if body.older and root.automatic_since is None:
        raise ApiError(409, "not_automatic", "Switch on the subtitles for new videos first.")
    if body.older:
        older.switch_on(db, root)
    elif body.older is False or root.automatic_since is None:
        older.switch_off(db, root)
    db.flush()
    [item] = _items(db, [root])
    db.commit()
    return item


def _finish_before_removal(
    id: Id, sessions: FreeSessions, looks: Looking, files: LibraryFiles, leave_unfinished: bool = False
) -> None:
    with sessions() as db:
        _get(db, id)
    if not leave_unfinished:
        _finish_changes(files, looks, id)


# The dependency is there and not a parameter, as it only looks. It comes before `db`, so that nothing of the
# database is held while folders are looked at.
@router.delete("/roots/{id}", status_code=204, dependencies=[Depends(_finish_before_removal)])
def remove_root(
    id: Id, db: Database, worker: Background, files: LibraryFiles, leave_unfinished: bool = False
) -> None:
    """Forgets what is known about the folder. Its scan ends when it finds its own row gone.

    `leave_unfinished` removes it although a change of a file was interrupted and could not be finished.
    """
    with _giving_up(files, id, leave_unfinished):
        lock_writes(db)
        _get(db, id)
        db.execute(delete(Batch).where(Batch.root_id == id))
        db.execute(delete(Root).where(Root.id == id))
        db.commit()
    worker.record_again()


@router.post("/roots/{id}/accept")
def accept_root(id: Id, body: ScanToAccept, db: Database, worker: Background) -> RootItem:
    lock_writes(db)
    root = _get(db, id)
    scan = latest_scans(db, [id]).get(id)
    # After a second click the scan that accepts is there already. It can wait for one of a single title.
    accepts = Scan.root_id == id, Scan.state.in_(ACTIVE_SCANS), Scan.accept_changes
    if not db.scalar(select(exists().where(*accepts))):
        if scan and scan.id != body.scan_id:
            message = "This folder was scanned again. Look at the result of the last scan first."
            raise ApiError(409, "newer_scan", message)
        if not needs_accept(root, scan):
            raise ApiError(409, "nothing_to_accept", "There is nothing to confirm for this folder.")
        request_scan(db, id, Actor.OWNER, accept_changes=True)
    [item] = _items(db, [root])
    db.commit()
    worker.wake()
    return item


@router.post("/roots/{id}/new-videos")
def answer_new_videos(id: Id, body: NewVideosAnswer, db: Database, downloads: Queue) -> RootItem:
    """Whether to get subtitles for very many that came at once."""
    lock_writes(db)
    root = _get(db, id)
    if too_many(db, root) is None:
        raise ApiError(409, "nothing_to_accept", "This was answered already, or there are fewer by now.")
    answer(db, root, get=body.get)
    db.flush()
    [item] = _items(db, [root])
    db.commit()
    downloads.wake()
    return item


def _get(db: Session, id: int) -> Root:
    root = db.get(Root, id)
    if root is None:
        raise not_found("folder")
    return root


def _now(sessions: sessionmaker[Session], server_id: int) -> tuple[MediaServer, Sequence[Root]]:
    with sessions() as db:
        return get_server(db, server_id), db.scalars(select(Root).order_by(Root.id)).all()


def _ask(sessions: sessionmaker[Session], row: MediaServer, link: Link) -> tuple[Library, list[str], bool]:
    """The library, some files of the folder, and whether these are all."""
    with asking():
        server, libraries = open_server(sessions, row)
        library = next((each for each in libraries if each.id == link.library_id), None)
        if library is None:
            raise ApiError(422, "library_not_found", "The media server does not have this library.")
        if link.server_folder not in library.folders:
            raise ApiError(422, "folder_not_in_library", "The library does not have this folder.")
        sample = take_samples(server, {library: [link.server_folder]})[library]
        if sample.problem:
            raise sample.problem
        return library, sample.files[link.server_folder], sample.complete


def _examine(
    looks: Looks,
    typed: Path,
    roots: Sequence[Root],
    root_id: int | None,
    link: Link,
    library: Library | None,
    files: Sequence[str],
    complete: bool,
) -> tuple[Path, FolderCheck]:
    """The path to store, and whether `root_id`, or a new root, can have it with this library."""
    others = [root for root in roots if root.id != root_id]
    places = [folder_of(root) for root in others]

    def work() -> tuple[Path, FolderCheck]:
        path = without_dots(typed)
        return path, check_folder(path, places, link.server_folder, files, complete=complete)

    path, check = look(looks, work)
    if check.problem is not None and check.problem not in CONFIRMABLE:
        return path, check
    problem: FolderProblem | None = None
    if any(root.id == root_id and library and root.media_type != library.kind for root in roots):
        problem = "other_kind"
    elif any(_link(root) == _link(link) for root in others):
        problem = "server_folder_added"
    return path, check.model_copy(update={"confirmed": False, "problem": problem}) if problem else check


def _refuse(check: FolderCheck, *, confirmed: bool) -> None:
    if check.problem and not (confirmed and check.problem in CONFIRMABLE):
        raise ApiError(409, check.problem, _PROBLEMS[check.problem])


def _refuse_changed(db: Session, before: Iterable[Root]) -> None:
    """The check of a folder holds for the others there were. The caller has the write lock."""
    now = db.scalars(select(Root).order_by(Root.id))
    if [(root.id, root.raw_path, *_link(root)) for root in now] != [
        (root.id, root.raw_path, *_link(root)) for root in before
    ]:
        raise changed_meanwhile()


def _link(of: Root | Link) -> tuple[str, str]:
    return of.library_id, of.server_folder


def _patterns(given: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(pattern for each in given if (pattern := each.strip())))


def latest_scans(db: Session, roots: Iterable[int]) -> dict[int, Scan]:
    """The one that runs, or else the last. One of single folders counts only while it lasts, as it says
    nothing about the rest."""
    counts = or_(Scan.folders.is_(None), Scan.state.in_(ACTIVE_SCANS))
    latest = select(func.max(Scan.id)).where(Scan.root_id.in_(roots), counts).group_by(Scan.root_id)
    running = and_(Scan.root_id.in_(roots), Scan.state == ScanState.RUNNING)
    found = db.scalars(select(Scan).where(or_(Scan.id.in_(latest), running)))
    # At most one of a root runs.
    return {scan.root_id: scan for scan in sorted(found, key=lambda each: each.state is ScanState.RUNNING)}


def needs_accept(root: Root, latest: Scan | None) -> bool:
    if latest and latest.state in ACTIVE_SCANS:
        return False
    dropped = latest is not None and latest.state is ScanState.NEEDS_CONFIRMATION
    return dropped or root.health is Health.UNRECOGNIZED


def _items(db: Session, roots: Sequence[Root]) -> list[RootItem]:
    ids = [root.id for root in roots]
    present = select(MediaFile.root_id, func.count()).where(
        MediaFile.root_id.in_(ids), MediaFile.missing_since.is_(None)
    )
    videos = dict(db.execute(present.group_by(MediaFile.root_id)).all())
    scans, lacking = latest_scans(db, ids), older.lacking(db, ids)
    return [
        RootItem(
            id=root.id,
            server_id=root.server_id,
            library_id=root.library_id,
            library_state="not_set" if not root.library_id else "gone" if root.library_gone else "ok",
            server_folder=root.server_folder,
            name=root.name,
            kind=root.media_type,
            path=root.path,
            exclusions=root.exclusions,
            may_write=root.allowed_place is not None,
            automatic=root.automatic_since is not None,
            older=root.older_since is not None,
            older_lacking=lacking[root.id] if root.health is Health.OK else None,
            new_videos_waiting=too_many(db, root) if root.automatic_since else None,
            health=root.health,
            health_message=root.health_detail,
            last_complete_scan=root.last_complete_scan,
            videos=videos.get(root.id, 0),
            needs_accept=needs_accept(root, scans.get(root.id)),
            scan=scan_item(scan, root.name) if (scan := scans.get(root.id)) else None,
        )
        for root in roots
    ]
