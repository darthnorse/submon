from dataclasses import asdict

from fastapi import APIRouter
from sqlalchemy import select

from submon.api.schemas import ProgressItem, RunningScan
from submon.api.service import Background, Snapshot
from submon.db.models import Root, Scan, ScanState
from submon.worker.schedule import read_settings

router = APIRouter()


@router.get("/progress")
def get_progress(db: Snapshot, worker: Background) -> ProgressItem:
    """Asked every two seconds while there is work."""
    columns = (Scan.id, Scan.root_id, Root.name.label("root_name"), Scan.files_seen)
    running = select(*columns).join(Root, Root.id == Scan.root_id).where(Scan.state == ScanState.RUNNING)
    row = db.execute(running.order_by(Scan.id).limit(1)).mappings().first()
    return ProgressItem(
        **asdict(worker.progress(db)),
        paused=read_settings(db).paused,
        running=RunningScan(**row) if row else None,
    )
