import os

from fastapi import APIRouter
from sqlalchemy import func, select

from submon.api.errors import not_found
from submon.api.parts import Asked, place_in
from submon.api.schemas import Id, NewScan, Part, ScanItem
from submon.api.service import Background, Database, Snapshot
from submon.db.engine import lock_writes
from submon.db.models import Actor, Root, Scan, shown
from submon.worker.schedule import request_scan, stop_scan

_MOST_NAMES = 20

router = APIRouter()


@router.get("/scans")
def list_scans(db: Snapshot, asked: Asked, root_id: Id | None = None) -> Part[ScanItem]:
    """The newest first."""
    where = () if root_id is None else (Scan.root_id == root_id,)
    total = db.scalar(select(func.count(Scan.id)).where(*where)) or 0
    order = (Scan.id.desc(),)
    skip = asked.start(total, place_in(db, Scan.id, order, *where))
    rows = db.execute(
        select(Scan, Root.name)
        .join(Root, Root.id == Scan.root_id)
        .where(*where)
        .order_by(*order)
        .offset(skip)
        .limit(asked.limit)
    )
    return Part(items=[scan_item(scan, name) for scan, name in rows], total=total, skip=skip)


@router.post("/scans")
def add_scan(body: NewScan, db: Database, worker: Background) -> ScanItem:
    """Gives the one that is waiting or running when there is one."""
    lock_writes(db)
    root = db.get(Root, body.root_id)
    if root is None:
        raise not_found("folder")
    item = scan_item(request_scan(db, root.id, Actor.OWNER), root.name)
    db.commit()
    worker.wake()
    return item


@router.get("/scans/{id}")
def get_scan(id: Id, db: Snapshot) -> ScanItem:
    scan = db.get(Scan, id)
    if scan is None:
        raise not_found("scan")
    return scan_item(scan, db.get_one(Root, scan.root_id).name)


@router.post("/scans/{id}/stop")
def end_scan(id: Id, db: Database, worker: Background) -> ScanItem:
    """One that has ended already stays as it is."""
    lock_writes(db)
    scan = db.get(Scan, id)
    if scan is None:
        raise not_found("scan")
    stop_scan(db, id)
    db.refresh(scan)
    item = scan_item(scan, db.get_one(Root, scan.root_id).name)
    db.commit()
    worker.wake()
    return item


def scan_item(scan: Scan, root_name: str) -> ScanItem:
    return ScanItem(
        id=scan.id,
        root_id=scan.root_id,
        root_name=root_name,
        state=scan.state,
        started_by=scan.started_by,
        started=scan.started,
        finished=scan.finished,
        files_seen=scan.files_seen,
        added=scan.added,
        changed=scan.changed,
        missing=scan.missing,
        links_skipped=scan.links_skipped,
        last_folder=None if scan.last_folder is None else _shown(scan.last_folder),
        unreadable=[_shown(folder) for folder in scan.unreadable[:_MOST_NAMES]],
        unreadable_total=len(scan.unreadable),
        vanished=[_shown(folder) for folder in scan.vanished[:_MOST_NAMES]],
        vanished_total=len(scan.vanished),
        error=scan.error,
        folders=None if scan.folders is None else [_shown(folder) for folder in scan.folders],
    )


def _shown(name: str) -> str:
    return shown(os.fsencode(name))
