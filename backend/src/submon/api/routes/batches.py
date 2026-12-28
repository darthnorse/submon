from collections.abc import Sequence
from typing import Annotated, Literal

from fastapi import APIRouter, Query
from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.orm import Session

from submon.api.errors import ApiError, not_found
from submon.api.parts import Asked, place_in
from submon.api.routes.downloads import Queue, download_item
from submon.api.routes.servers import FreeSessions
from submon.api.routes.titles import chosen_titles
from submon.api.schemas import (
    BatchBody,
    BatchDetail,
    BatchItemDetail,
    GapsBody,
    GapsItem,
    Id,
    MissingLanguage,
    Page,
    Part,
)
from submon.api.service import Snapshot
from submon.db.models import ACTIVE_DOWNLOADS, Batch, BatchItem, Download, ItemState, MediaFile
from submon.downloads.batches import MOST_SUBTITLES, MoreMissing, NothingMissing, others_tried
from submon.downloads.gaps import find_gaps
from submon.downloads.outcomes import GROUPS, OUTCOME
from submon.library.titles import places_of

_MOST_SHOWN = 100

router = APIRouter()


@router.post("/batches/preview")
def preview_batch(body: GapsBody, db: Snapshot) -> GapsItem:
    """What `POST /batches` could get for the same titles."""
    gaps = find_gaps(db, chosen_titles(db, body.titles), body.season)
    languages: dict[str, MissingLanguage] = {}
    for gap in gaps.open:
        its = languages.setdefault(
            gap.language, MissingLanguage(language=gap.language, missing=0, required=False)
        )
        its.missing += 1
        its.required = its.required or gap.required
    return GapsItem(
        languages=list(languages.values()),
        most_each=MOST_SUBTITLES,
        not_allowed=gaps.not_allowed,
        under_way=gaps.under_way,
    )


@router.post("/batches", status_code=202)
def start_batch(body: BatchBody, sessions: FreeSessions, downloads: Queue) -> BatchDetail:
    with sessions() as db:
        titles = chosen_titles(db, body.titles)
    try:
        id = downloads.batches.start(titles, body.season, body.languages, body.most)
    except NothingMissing:
        message = "Nothing of this is missing any more, or it is being fetched already."
        raise ApiError(409, "nothing_missing", message) from None
    except MoreMissing:
        message = "More is missing by now than was shown, so nothing was begun. Look at the new numbers."
        raise ApiError(409, "more_missing", message) from None
    with sessions() as db:
        return _batch(db, id)


@router.get("/batches")
def list_batches(db: Snapshot) -> Page[BatchDetail]:
    """The newest first. Older ones are left out unless something of them goes on or waits for the owner."""
    newest = select(Batch.id).order_by(Batch.id.desc()).limit(_MOST_SHOWN)
    its = select(BatchItem.batch_id).outerjoin(Download, Download.id == BatchItem.download_id)
    active = its.where(Download.state.in_(ACTIVE_DOWNLOADS))
    without_download = its.where(
        BatchItem.state.in_((ItemState.WAITING, ItemState.UNSURE)), OUTCOME != "settled"
    )
    listed = or_(*(Batch.id.in_(ids) for ids in (newest, active, without_download)))
    rows = db.scalars(select(Batch).where(listed).order_by(Batch.id.desc())).all()
    return Page.whole(_details(db, rows))


@router.get("/batches/{id}")
def get_batch(id: Id, db: Snapshot) -> BatchDetail:
    return _batch(db, id)


@router.post("/batches/{id}/cancel")
def cancel_batch(id: Id, sessions: FreeSessions, downloads: Queue) -> BatchDetail:
    """What waits is not fetched any more. The one that is worked on is finished, and what is saved stays."""
    downloads.batches.cancel(id)
    with sessions() as db:
        return _batch(db, id)


@router.get("/batches/{id}/items")
def list_items(
    id: Id,
    db: Snapshot,
    asked: Asked,
    show: Annotated[Literal["all", "for_you", "saved", "not_saved"], Query()] = "all",
) -> Part[BatchItemDetail]:
    """In the order in which each gets its first try."""
    if db.get(Batch, id) is None:
        raise not_found("batch")
    where: list[ColumnElement[bool]] = [BatchItem.batch_id == id]
    if show != "all":
        its = select(BatchItem.id).outerjoin(Download, Download.id == BatchItem.download_id)
        where.append(BatchItem.id.in_(its.where(BatchItem.batch_id == id, OUTCOME.in_(GROUPS[show]))))
    total = db.scalar(select(func.count(BatchItem.id)).where(*where)) or 0
    skip = asked.start(total, place_in(db, BatchItem.id, [BatchItem.id], *where))
    rows = db.execute(
        select(BatchItem, Download, MediaFile.path, OUTCOME)
        .join(MediaFile, MediaFile.id == BatchItem.media_file_id)
        .outerjoin(Download, Download.id == BatchItem.download_id)
        .where(*where)
        .order_by(BatchItem.id)
        .offset(skip)
        .limit(asked.limit)
    ).all()
    places = places_of(db, {item.media_file_id for item, *_ in rows})
    others = others_tried(db, [item.id for item, *_ in rows])
    items = [
        BatchItemDetail.model_validate(
            {
                "id": item.id,
                "file_id": item.media_file_id,
                "place": next(iter(places.get(item.media_file_id, [])), None),
                "path": path,
                "language": item.language,
                "outcome": outcome,
                "error": item.error_code,
                "others_tried": others.get(item.id, 0),
                "download": download and download_item(download),
            }
        )
        for item, download, path, outcome in rows
    ]
    return Part(items=items, total=total, skip=skip)


def _batch(db: Session, id: int) -> BatchDetail:
    batch = db.get(Batch, id)
    if batch is None:
        raise not_found("batch")
    return _details(db, [batch])[0]


def _details(db: Session, batches: Sequence[Batch]) -> list[BatchDetail]:
    counted: dict[int, dict[str, int]] = {batch.id: dict.fromkeys(GROUPS, 0) for batch in batches}
    outcomes = (
        select(BatchItem.batch_id, OUTCOME, func.count())
        .outerjoin(Download, Download.id == BatchItem.download_id)
        .where(BatchItem.batch_id.in_(counted))
        .group_by(BatchItem.batch_id, OUTCOME)
    )
    group_of: dict[str, str] = {outcome: group for group, outcomes in GROUPS.items() for outcome in outcomes}
    for id, outcome, number in db.execute(outcomes):
        counted[id][group_of[outcome]] += number
    return [
        BatchDetail.model_validate(
            {
                **{name: getattr(batch, name) for name in ("id", "title_id", "name", "season", "titles")},
                "asked_at": batch.asked_at,
                "counts": counted[batch.id],
                **{
                    name: getattr(batch, name) if counted[batch.id]["waiting"] else None
                    for name in ("held_by", "retry_at")
                },
            }
        )
        for batch in batches
    ]
