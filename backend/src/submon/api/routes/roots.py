import os
from collections.abc import Iterable, Sequence
from pathlib import Path

from fastapi import APIRouter
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session, sessionmaker

from submon.api.errors import ApiError
from submon.api.routes.scans import scan_item
from submon.api.routes.servers import (
    Sessions,
    asking,
    changed_meanwhile,
    check_folder,
    folder_of,
    get_server,
    open_server,
    unchanged_server,
)
from submon.api.schemas import FolderCheck, FolderToCheck, Id, Link, NewRoot, Page, RootChange, RootItem
from submon.api.service import Background, Database
from submon.db.engine import lock_writes
from submon.db.models import ACTIVE_SCANS, Actor, Health, MediaFile, MediaServer, Root, Scan, ScanState
from submon.library.roots import known_files
from submon.servers.base import Library
from submon.worker.schedule import request_scan, stop_scan

_PROBLEMS = {
    "not_absolute": "Enter the whole path, beginning with a slash.",
    "missing": "SubMon does not see this folder. Is it mounted?",
    "not_a_folder": "This is not a folder.",
    "unreadable": "SubMon may not read this folder.",
    "already_added": "This folder was added already.",
    "inside_another": "This folder is inside one that was added already.",
    "contains_another": "This folder contains one that was added already.",
    "empty": "This folder is empty.",
    "few_files_found": "Too few of the known videos are in this folder.",
    "nothing_to_compare": "No videos are known that could be looked for in this folder.",
}
_CONFIRMABLE = ("few_files_found", "nothing_to_compare")

router = APIRouter()


@router.get("/roots")
def list_roots(db: Database) -> Page[RootItem]:
    return Page.whole(_items(db, db.scalars(select(Root).order_by(Root.id)).all()))


@router.post("/roots/check")
def check_root(body: FolderToCheck, sessions: Sessions) -> FolderCheck:
    server, roots = _now(sessions, body.server_id)
    _, files = _ask(server, body)
    others = [folder_of(root) for root in roots if root.id != body.root_id]
    return check_folder(Path(body.path), others, body.server_folder, files)


@router.post("/roots", status_code=201)
def add_root(body: NewRoot, sessions: Sessions, worker: Background) -> RootItem:
    server, roots = _now(sessions, body.server_id)
    library, files = _ask(server, body)
    path = Path(body.path)
    check = check_folder(path, [folder_of(root) for root in roots], body.server_folder, files)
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


@router.patch("/roots/{id}")
def change_root(id: Id, body: RootChange, sessions: Sessions, worker: Background) -> RootItem:
    with sessions() as db:
        before = _get(db, id)
        server = get_server(db, before.server_id)
        roots = db.scalars(select(Root).order_by(Root.id)).all()
        # What is shown of a name that is not valid UTF-8 may come back, and is not another folder.
        path = folder_of(before) if body.path in (None, before.path) else Path(body.path)
        moves = path != folder_of(before)
        link = body.link if body.link and _link(body.link) != _link(before) else None
        known = known_files(db, before) if moves and not link else []
    if link:
        library, files = _ask(server, link)
        if library.kind != before.media_type:
            message = "This library holds another kind of video. Remove the folder and add it again."
            raise ApiError(422, "other_kind", message)
        server_folder = link.server_folder
    else:
        # What SubMon knows of the folder says enough, also while the media server is away.
        server_folder, files = "/", [f"/{os.fsdecode(file)}" for file in known]
    if moves or link:
        others = [folder_of(root) for root in roots if root.id != id]
        _refuse(check_folder(path, others, server_folder, files), confirmed=body.confirm)
    with sessions.begin() as db:
        lock_writes(db)
        if link:
            unchanged_server(db, server)
        if moves or link:
            _refuse_changed(db, roots)
        root = _get(db, id)
        if body.name is not None:
            root.name = body.name
        if link:
            root.library_id, root.server_folder, root.library_gone = (
                link.library_id,
                link.server_folder,
                False,
            )
        patterns = root.exclusions if body.exclusions is None else _patterns(body.exclusions)
        if moves or patterns != root.exclusions:
            for scan in db.scalars(select(Scan.id).where(Scan.root_id == id, Scan.state.in_(ACTIVE_SCANS))):
                stop_scan(db, scan)
            root.raw_path, root.exclusions = os.fsencode(path), patterns
            db.flush()
            request_scan(db, id, Actor.OWNER)
        db.flush()
        [item] = _items(db, [root])
    if link:
        worker.read_server()
    else:
        worker.wake()
    return item


@router.delete("/roots/{id}", status_code=204)
def remove_root(id: Id, db: Database, worker: Background) -> None:
    """Forgets what is known about the folder. Its scan ends when it finds its own row gone."""
    lock_writes(db)
    _get(db, id)
    db.execute(delete(Root).where(Root.id == id))
    db.commit()
    worker.record_again()


@router.post("/roots/{id}/accept")
def accept_root(id: Id, db: Database, worker: Background) -> RootItem:
    lock_writes(db)
    root = _get(db, id)
    scan = _latest_scans(db, [id]).get(id)
    # A second click must not accept what a later scan finds.
    if not (scan and scan.state in ACTIVE_SCANS and scan.accept_changes):
        if not _needs_accept(root, scan):
            raise ApiError(409, "nothing_to_accept", "There is nothing to confirm for this folder.")
        request_scan(db, id, Actor.OWNER, accept_changes=True)
    [item] = _items(db, [root])
    db.commit()
    worker.wake()
    return item


def _get(db: Session, id: int) -> Root:
    root = db.get(Root, id)
    if root is None:
        raise ApiError(404, "not_found", "This folder does not exist.")
    return root


def _now(sessions: sessionmaker[Session], server_id: int) -> tuple[MediaServer, Sequence[Root]]:
    with sessions() as db:
        return get_server(db, server_id), db.scalars(select(Root).order_by(Root.id)).all()


def _ask(row: MediaServer, link: Link) -> tuple[Library, list[str]]:
    """The library and some of its files."""
    with asking():
        server = open_server(row)
        library = next((each for each in server.libraries() if each.id == link.library_id), None)
        if library is None:
            raise ApiError(422, "library_not_found", "The media server does not have this library.")
        if link.server_folder not in library.folders:
            raise ApiError(422, "folder_not_in_library", "The library does not have this folder.")
        return library, server.sample_files(library)


def _refuse(check: FolderCheck, *, confirmed: bool) -> None:
    if check.problem and not (confirmed and check.problem in _CONFIRMABLE):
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


def _latest_scans(db: Session, roots: Iterable[int]) -> dict[int, Scan]:
    latest = select(func.max(Scan.id)).where(Scan.root_id.in_(roots)).group_by(Scan.root_id)
    return {scan.root_id: scan for scan in db.scalars(select(Scan).where(Scan.id.in_(latest)))}


def _needs_accept(root: Root, latest: Scan | None) -> bool:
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
    scans = _latest_scans(db, ids)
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
            health=root.health,
            health_message=root.health_detail,
            last_complete_scan=root.last_complete_scan,
            videos=videos.get(root.id, 0),
            needs_accept=_needs_accept(root, scans.get(root.id)),
            scan=scan_item(scan, root.name) if (scan := scans.get(root.id)) else None,
        )
        for root in roots
    ]
