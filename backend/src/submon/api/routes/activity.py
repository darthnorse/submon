from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Query
from sqlalchemy import ColumnElement, func, or_, select

from submon.api.parts import Asked, place_in
from submon.api.schemas import Day, EventItem, Id, Part, SearchText
from submon.api.service import Snapshot
from submon.db.models import Event, EventKind, MediaFileTitle, MediaTitle
from submon.library.catalog import is_about
from submon.library.titles import places_of_events, search

router = APIRouter()


@router.get("/activity")
def list_activity(
    db: Snapshot,
    asked: Asked,
    kind: EventKind | None = None,
    type: Literal["video", "subtitle", "title", "profile", "settings"] | None = None,
    title: Id | None = None,
    q: SearchText = "",
    first: Annotated[Day | None, Query(alias="from")] = None,
    last: Annotated[Day | None, Query(alias="to")] = None,
) -> Part[EventItem]:
    """The newest first. `from` and `to` are days that count too."""
    where: list[ColumnElement[bool]] = []
    if kind:
        where.append(Event.kind == kind)
    if type:
        where.append(Event.detail["type"].as_string() == type)
    if title is not None:
        where.append(is_about(title))
    if q.strip():
        where.append(_mentions(q.strip()))
    if first:
        where.append(Event.at >= start_of(first))
    if last:
        where.append(Event.at < start_of(last + timedelta(days=1)))
    total = db.scalar(select(func.count(Event.id)).where(*where)) or 0
    order = Event.at.desc(), Event.id.desc()
    skip = asked.start(total, place_in(db, Event.id, order, *where))
    in_order = select(Event).where(*where).order_by(*order)
    events = db.scalars(in_order.offset(skip).limit(asked.limit)).all()
    places = places_of_events(db, events)
    items = [
        EventItem.model_validate(
            {
                **{name: getattr(event, name) for name in ("id", "at", "kind", "reason", "actor", "detail")},
                "day": event.at.astimezone().date(),
                "file_id": event.media_file_id,
                "place": places.get(event.id),
            }
        )
        for event in events
    ]
    return Part(items=items, total=total, skip=skip)


def start_of(day: date) -> datetime:
    """In the time zone of this machine (`TZ`)."""
    return datetime.combine(day, time.min).astimezone(UTC)


def _mentions(query: str) -> ColumnElement[bool]:
    titles = select(MediaTitle.id).where(search(query))
    files = select(MediaFileTitle.media_file_id).where(MediaFileTitle.title_id.in_(titles))
    return or_(
        Event.title_id.in_(titles),
        Event.media_file_id.in_(files),
        Event.detail["path"].as_string().contains(query, autoescape=True),
    )
