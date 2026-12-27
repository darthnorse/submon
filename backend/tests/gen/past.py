"""Days and events from before the test began, which the pages for the history need."""

import random
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from itertools import batched
from typing import Any

from sqlalchemy import delete, func, insert, select
from sqlalchemy.orm import Session

from submon.db.models import (
    Actor,
    Base,
    CheckState,
    CoverageDay,
    Episode,
    Event,
    EventKind,
    Identity,
    MediaFile,
    MediaFileTitle,
    MediaTitle,
    ProbeState,
    Profile,
    Root,
    SubtitleFile,
    Track,
    TrackKind,
)
from submon.kinds import Form, Match, MediaKind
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


def write_many_titles(db: Session, movies: int = 5_000, shows: int = 1_000, episodes: int = 12) -> None:
    """In the folders that are there, with languages by chance, and next to each movie a subtitle for none."""
    roots = dict(db.execute(select(Root.media_type, Root.id)).tuples().all())
    rng = random.Random(1)
    title = db.scalar(select(func.max(MediaTitle.id))) or 0
    file = db.scalar(select(func.max(MediaFile.id))) or 0
    episode = db.scalar(select(func.max(Episode.id))) or 0
    rows: defaultdict[type[Base], list[dict[str, Any]]] = defaultdict(list)
    for n in range(movies + shows):
        kind = MediaKind.MOVIE if n < movies else MediaKind.SERIES
        title += 1
        name = f"{rng.choice(('Quiet', 'Long', 'Last', 'Red', 'Second'))} {rng.choice(_NOUNS)} {n}"
        names = {"name": name, "search_name": name.casefold(), "sort_name": name.casefold()}
        rows[MediaTitle].append({"id": title, "kind": kind, "year": 1950 + n % 75, **names})
        for number in range(1, 2 if kind is MediaKind.MOVIE else episodes + 1):
            file += 1
            path = f"{name}/{name} {number}"
            its = {"root_id": roots[kind], "size": 1, "mtime_ns": 1}
            known = {"probe_state": ProbeState.OK, "identity": Identity.KNOWN, "coverage_stale": True}
            rows[MediaFile].append(
                {
                    **{"id": file, "path": f"{path}.mkv", "raw_path": f"{path}.mkv".encode()},
                    **its,
                    **known,
                    "tracks_version": 1,
                }
            )
            link: dict[str, Any] = {"media_file_id": file, "title_id": title, "episode_id": None}
            if kind is MediaKind.SERIES:
                episode += 1
                link["episode_id"] = episode
                rows[Episode].append({"id": episode, "title_id": title, "season": 1, "number": number})
            else:
                beside = {"path": f"{path} other.srt", "raw_path": f"{path} other.srt".encode()}
                checked = {"check_state": CheckState.DONE, "language": "en", "name_language": "en"}
                rows[SubtitleFile].append(beside | its | checked | {"match": Match.NONE})
            rows[MediaFileTitle].append(link)
            for index in range(rng.randrange(1, 6)):
                language = rng.choice(("en", "es", "sv", "da", None))
                track = {"media_file_id": file, "stream_index": index, "kind": TrackKind.SUBTITLE}
                form = {"codec": "subrip", "language": language, "form": Form.FULL, "is_text": True}
                rows[Track].append(track | form)
    for model in (MediaTitle, Episode, MediaFile, MediaFileTitle, Track, SubtitleFile):
        for some in batched(rows[model], 5_000, strict=False):
            db.execute(insert(model), list(some))


_NOUNS = ("Harbour", "Winter", "Letter", "Garden", "Border", "Promise", "Signal", "River")
