from dataclasses import asdict

from fastapi import APIRouter
from sqlalchemy.orm import Session

from submon.api.errors import ApiError
from submon.api.schemas import SettingsChange, SettingsItem
from submon.api.service import Background, Database, Queue
from submon.worker.schedule import MOST_LANGUAGE_WORKERS, MOST_PROBE_WORKERS, change_settings, read_settings

router = APIRouter()


@router.get("/settings")
def get_settings(db: Database) -> SettingsItem:
    return _item(db)


@router.patch("/settings")
def patch_settings(body: SettingsChange, db: Database, worker: Background, downloads: Queue) -> SettingsItem:
    try:
        change_settings(db, body.model_dump(exclude_none=True))
    except ValueError as error:
        raise ApiError(422, "invalid_request", f"Not valid: {', '.join(error.args)}.") from None
    db.flush()
    item = _item(db)
    db.commit()
    worker.wake()
    if body.reserve is not None:
        downloads.batches.change_reserve()
    return item


def _item(db: Session) -> SettingsItem:
    return SettingsItem(
        **asdict(read_settings(db)),
        most_probe_workers=MOST_PROBE_WORKERS,
        most_language_workers=MOST_LANGUAGE_WORKERS,
    )
