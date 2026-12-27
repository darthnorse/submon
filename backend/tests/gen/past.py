"""Days and events from before the test began, which the pages for the history need."""

from datetime import UTC, date, datetime, timedelta
from itertools import batched

from sqlalchemy import delete, insert, select
from sqlalchemy.orm import Session

from submon.db.models import Actor, CoverageDay, Event, EventKind, MediaFile, Profile
from submon.profiles.coverage import record_day

DAYS = 30
GAP = (11, 12)
"""So many days ago nothing was recorded, as when a folder is away."""
_COUNTED = ("embedded", "external", "both", "missing", "unknown", "not_needed")


def write_past(db: Session) -> None:
    """Thirty days that end with today as it is, and a few events in them."""
    today = datetime.now().astimezone().date()
    if not record_day(db, today):
        raise RuntimeError("the library is still being worked on")
    db.flush()
    of = ("kind", "language", "profile_id", "all_profiles", *_COUNTED)
    now = [
        {name: getattr(row, name) for name in of}
        for row in db.scalars(select(CoverageDay).where(CoverageDay.day == today))
    ]
    db.execute(delete(CoverageDay).where(CoverageDay.day != today))
    rows = []
    for ago in range(1, DAYS):
        if ago in GAP:
            continue
        for place, row in enumerate(sorted(now, key=lambda row: row["language"])):
            # Each language grew at its own pace.
            lost = row["external"] * min(ago * (place % 4 + 1), 60) // 100
            before = {"external": row["external"] - lost, "missing": row["missing"] + lost}
            rows.append(row | before | {"day": today - timedelta(days=ago)})
    if rows:
        db.execute(insert(CoverageDay), rows)
    _write_events(db, today)


def _write_events(db: Session, today: date) -> None:
    videos = db.execute(select(MediaFile.id, MediaFile.path).order_by(MediaFile.path)).all()
    [family] = db.scalars(select(Profile).where(Profile.is_default))
    kinds = (
        (EventKind.ADDED, "subtitle", "new_file"),
        (EventKind.REPLACED, "video", "size_or_time_changed"),
        (EventKind.GONE, "subtitle", "not_found"),
        (EventKind.ADDED, "video", "new_file"),
    )
    start = datetime.combine(today, datetime.min.time()).astimezone(UTC)
    rows = []
    for n in range(40):
        kind, type, reason = kinds[n % len(kinds)]
        file = videos[n * 7 % len(videos)]
        path = file.path if type == "video" else f"{file.path.rpartition('.')[0]}.sv.srt"
        at = start - timedelta(hours=13 * n + 3, minutes=17 * n % 60)
        detail = {"type": type, "path": path}
        rows.append(
            {
                **{"at": at, "kind": kind, "actor": Actor.SCHEDULE, "reason": reason},
                **{"media_file_id": file.id, "detail": detail},
            }
        )
    db.execute(insert(Event), rows)
    changes = {"languages_added": ["sv"], "options": {"count_picture": False}}
    about = {"type": "profile", "profile_id": family.id, "name": family.name}
    at = start - timedelta(days=1, hours=4)
    db.add(Event(at=at, kind=EventKind.PROFILE_CHANGED, actor=Actor.OWNER, detail=about | changes))


def write_many_events(db: Session, number: int = 100_000) -> None:
    """In the year before today, among the files that are there."""
    videos = db.execute(select(MediaFile.id, MediaFile.path)).all()
    start = datetime.now(UTC) - timedelta(days=1)
    step = timedelta(days=364) / number
    for some in batched(range(number), 5_000, strict=False):
        rows = []
        for n in some:
            file = videos[n % len(videos)]
            kind = (EventKind.ADDED, EventKind.REPLACED, EventKind.GONE)[n % 3]
            detail = {"type": "video" if n % 2 else "subtitle", "path": f"{file.path}.{n}"}
            rows.append(
                {
                    **{"at": start - step * n, "kind": kind, "actor": Actor.SCHEDULE},
                    **{"reason": "new_file", "media_file_id": file.id, "detail": detail},
                }
            )
        db.execute(insert(Event), rows)
