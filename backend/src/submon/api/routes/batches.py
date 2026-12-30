from collections.abc import Collection, Sequence
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Query
from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.orm import Session

from submon.api.errors import ApiError, not_found
from submon.api.parts import Asked, place_in
from submon.api.routes.downloads import download_item
from submon.api.routes.providers import All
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
from submon.api.service import Queue, Snapshot
from submon.db.models import ACTIVE_DOWNLOADS, Batch, BatchItem, Download, ItemState, MediaFile, Root
from submon.downloads import older
from submon.downloads.batches import MOST_SUBTITLES, MoreMissing, NothingMissing, others_tried
from submon.downloads.gaps import find_gaps
from submon.downloads.outcomes import GROUPS, ITS_DOWNLOAD, OUTCOME
from submon.library.titles import Place, places_of

_MOST_SHOWN = 100
_MOST_NAMED = 3
_MOST_LOOKED_AT = 10
"""To name so many, as a movie can have several files."""

router = APIRouter()


@router.post("/batches/preview")
def preview_batch(body: GapsBody, db: Snapshot) -> GapsItem:
    """What `POST /batches` could get for the same titles."""
    gaps = find_gaps(db, chosen_titles(db, body.titles), body.season, body.episode)
    languages: dict[str, MissingLanguage] = {}
    for gap in gaps.open:
        its = languages.setdefault(
            gap.language, MissingLanguage(language=gap.language, missing=0, required=False)
        )
        its.missing += 1
        its.required = its.required or gap.required
    return GapsItem.model_validate(
        {
            "languages": list(languages.values()),
            "most_each": MOST_SUBTITLES,
            "not_allowed": gaps.not_allowed,
            "under_way": gaps.under_way,
            "media": sorted(gaps.media),
        }
    )


@router.post("/batches", status_code=202)
def start_batch(body: BatchBody, sessions: FreeSessions, downloads: Queue) -> BatchDetail:
    with sessions() as db:
        titles = chosen_titles(db, body.titles)
    try:
        id = downloads.batches.start(titles, body.season, body.languages, body.most, body.episode)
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
    """Those that SubMon fills by itself, then the newest first. Older ones are left out unless something of
    them goes on or waits for the owner."""
    newest = select(Batch.id).order_by(Batch.id.desc()).limit(_MOST_SHOWN)
    its = select(BatchItem.batch_id).outerjoin(Download, ITS_DOWNLOAD)
    active = its.where(Download.state.in_(ACTIVE_DOWNLOADS))
    without_download = its.where(
        BatchItem.state.in_((ItemState.WAITING, ItemState.UNSURE)), OUTCOME != "settled"
    )
    is_standing = Batch.root_id.is_not(None)
    listed = or_(is_standing, *(Batch.id.in_(ids) for ids in (newest, active, without_download)))
    order = is_standing.desc(), Root.name, Root.id, Batch.is_older, Batch.id.desc()
    rows = db.scalars(
        select(Batch).outerjoin(Root, Root.id == Batch.root_id).where(listed).order_by(*order)
    ).all()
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
    sites: All,
    show: Annotated[Literal["all", "for_you", "later", "saved", "not_saved"], Query()] = "all",
) -> Part[BatchItemDetail]:
    """In the order in which each gets its first try. Of a batch that SubMon fills by itself the newest are
    first, as it has no end."""
    batch = db.get(Batch, id)
    if batch is None:
        raise not_found("batch")
    order = BatchItem.id if batch.root_id is None else BatchItem.id.desc()
    goes_on = _goes_on(db, batch)
    where: list[ColumnElement[bool]] = [BatchItem.batch_id == id]
    if show != "all":
        its = select(BatchItem.id).outerjoin(Download, ITS_DOWNLOAD)
        where.append(BatchItem.id.in_(its.where(BatchItem.batch_id == id, OUTCOME.in_(GROUPS[show]))))
    total = db.scalar(select(func.count(BatchItem.id)).where(*where)) or 0
    skip = asked.start(total, place_in(db, BatchItem.id, [order], *where))
    rows = db.execute(
        select(BatchItem, Download, MediaFile.path, OUTCOME)
        .join(MediaFile, MediaFile.id == BatchItem.media_file_id)
        .outerjoin(Download, ITS_DOWNLOAD)
        .where(*where)
        .order_by(order)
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
                "next_try": item.retry_at if goes_on and item.state is ItemState.WAITING else None,
                "others_tried": others.get(item.id, 0),
                "download": download and download_item(download, sites),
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


def _folder_of(db: Session, batch: Batch) -> Root | None:
    return None if batch.root_id is None else db.get(Root, batch.root_id)


def _goes_on(db: Session, batch: Batch) -> bool:
    """Whether SubMon still looks for more by itself."""
    root = _folder_of(db, batch)
    since = root and (root.older_since if batch.is_older else root.automatic_since)
    return since is not None


def _held(
    batch: Batch, counts: dict[str, int], left: int | None, now: datetime
) -> tuple[str | None, datetime | None]:
    # One that is over says nothing about those that are not due yet.
    lasts = batch.retry_at is not None and batch.retry_at > now
    if (counts["waiting"] and not batch.is_older) or (
        lasts and (counts["waiting"] or counts["later"] or left)
    ):
        return batch.held_by, batch.retry_at
    return None, None


def _last_saved(db: Session, batches: Collection[int]) -> dict[int, list[Place]]:
    newest = func.max(Download.ended_at)
    place = func.row_number().over(partition_by=BatchItem.batch_id, order_by=newest.desc()).label("place")
    videos = (
        select(BatchItem.batch_id, BatchItem.media_file_id, place)
        .join(Download, ITS_DOWNLOAD)
        .where(BatchItem.batch_id.in_(batches), OUTCOME == "saved")
        .group_by(BatchItem.batch_id, BatchItem.media_file_id)
        .subquery()
    )
    rows = db.execute(
        select(videos.c.batch_id, videos.c.media_file_id)
        .where(videos.c.place <= _MOST_LOOKED_AT)
        .order_by(videos.c.batch_id, videos.c.place)
    ).all()
    places = places_of(db, {file for _, file in rows})
    named: dict[int, list[Place]] = {id: [] for id in batches}
    for id, file in rows:
        for its in places.get(file, [])[:1]:
            if its not in named[id] and len(named[id]) < _MOST_NAMED:
                named[id].append(its)
    return named


def _details(db: Session, batches: Sequence[Batch]) -> list[BatchDetail]:
    counted: dict[int, dict[str, int]] = {batch.id: dict.fromkeys(GROUPS, 0) for batch in batches}
    outcomes = (
        select(BatchItem.batch_id, OUTCOME, func.count())
        .outerjoin(Download, ITS_DOWNLOAD)
        .where(BatchItem.batch_id.in_(counted))
        .group_by(BatchItem.batch_id, OUTCOME)
    )
    group_of: dict[str, str] = {outcome: group for group, outcomes in GROUPS.items() for outcome in outcomes}
    for id, outcome, number in db.execute(outcomes):
        counted[id][group_of[outcome]] += number
    last_saved = _last_saved(db, counted)
    now = datetime.now(UTC)
    going_on = {batch.id for batch in batches if _goes_on(db, batch)}
    folders = {batch.id: _folder_of(db, batch) for batch in batches}
    not_begun = older.left(db, {batch.root_id for batch in batches if batch.is_older and batch.root_id})
    details = []
    for batch in batches:
        counts = counted[batch.id]
        folder = folders[batch.id]
        left = days_left = None
        if folder and batch.is_older and folder.id in not_begun:
            left = not_begun[folder.id] + counts["waiting"]
            days_left = older.days_left(db, batch, folder, left, now)
        held_by, retry_at = _held(batch, counts, left, now)
        details.append(
            BatchDetail.model_validate(
                {
                    **{name: getattr(batch, name) for name in ("id", "title_id", "season", "titles")},
                    **{"root_id": batch.root_id, "goes_on": batch.id in going_on or batch.root_id is None},
                    **{"name": folder.name if folder else batch.name, "asked_at": batch.asked_at},
                    **{"counts": counts, "is_older": batch.is_older, "left": left, "days_left": days_left},
                    **{"held_by": held_by, "retry_at": retry_at, "last_saved": last_saved[batch.id]},
                }
            )
        )
    return details
