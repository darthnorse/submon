"""The older videos of a very large library."""

import os
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from itertools import batched
from time import perf_counter
from typing import Any

from sqlalchemy import delete, insert, select
from sqlalchemy.orm import Session

from api import service_of, sessions_of
from library_db import values_of
from shelf import Shelf
from submon.db.models import (
    Actor,
    Base,
    Batch,
    BatchItem,
    Coverage,
    Download,
    DownloadState,
    Event,
    EventKind,
    ItemState,
    MediaFile,
    MediaFileTitle,
    MediaTitle,
    Root,
    Scan,
    ScanState,
)
from submon.downloads.gaps import IS_GAP, with_profile
from submon.downloads.standing import has_row, standing_batch
from submon.kinds import CoverageStatus
from test_automatic import wants, work
from test_older import dated, on

__all__ = ["on"]

VIDEOS = 60_000
MOST_SECONDS = 0.7


def store(db: Session, model: type[Base], rows: Iterator[dict[str, Any]]) -> None:
    for some in batched(rows, 5_000, strict=False):
        db.execute(insert(model), list(some))


def fill(shelf: Shelf) -> None:
    """Two folders of films, three languages and 30 % of the gaps closed. The film of the shelf stays the
    newest, and is the only one on the disk."""
    now = datetime.now(UTC)
    dated(shelf, shelf.file, 1)
    with sessions_of(shelf.client).begin() as db:
        root = db.scalars(select(Root)).one()
        own = {"id": 2, "name": "More", "raw_path": b"/more", "allowed_place": b"/more", "path": "/more"}
        db.execute(insert(Root), [{**values_of(root), **own}])
        standing_batch(db, 2, older=True)
        file = db.get_one(MediaFile, shelf.file)
        title = db.scalars(select(MediaTitle)).first()
        link = db.scalars(select(MediaFileTitle)).first()
        wanted = db.scalars(select(Coverage).where(Coverage.media_file_id == file.id)).all()
        assert title
        assert link
        ids = range(100, 100 + VIDEOS)
        store(
            db,
            MediaFile,
            (
                values_of(
                    file,
                    id=id,
                    root_id=1 + id % 2,
                    path=f"{id}/{id}.mkv",
                    raw_path=os.fsencode(f"{id}/{id}.mkv"),
                    mtime_ns=file.mtime_ns - id * 10**9,
                    version_changed_at=now - timedelta(days=10),
                )
                for id in ids
            ),
        )
        store(db, MediaTitle, (values_of(title, id=id, sort_name=f"film {id}") for id in ids))
        store(db, MediaFileTitle, (values_of(link, id=id, media_file_id=id, title_id=id) for id in ids))
        gaps = (
            values_of(
                each,
                id=id * 10 + place,
                media_file_id=id,
                status=CoverageStatus.EMBEDDED if (id * 3 + place) % 10 < 3 else CoverageStatus.MISSING,
            )
            for id in ids
            for place, each in enumerate(wanted)
        )
        store(db, Coverage, gaps)
        found = {"kind": EventKind.ADDED, "actor": Actor.SCHEDULE, "detail": {}}
        store(db, Event, (found | {"at": now - timedelta(minutes=id), "media_file_id": id} for id in ids))
        half = timedelta(minutes=30)
        done = {"state": ScanState.DONE, "started_by": Actor.SCHEDULE, "added": 15}
        ends = (now - half * n for n in range(VIDEOS // 30))
        store(
            db,
            Scan,
            (
                done | {"root_id": 1 + n % 2, "started": at - half, "finished": at}
                for n, at in enumerate(ends)
            ),
        )


def look_for(shelf: Shelf, most: int | None) -> None:
    """Of so many gaps, half are saved, a quarter is not found and a quarter has a question."""
    now = datetime.now(UTC)
    with sessions_of(shelf.client).begin() as db:
        batches = {batch.root_id: batch.id for batch in db.scalars(select(Batch).where(Batch.is_older))}
        saved = db.scalars(select(Download)).first()
        assert saved is not None
        open_gaps = with_profile(
            select(MediaFile.id, MediaFile.root_id, MediaFile.version, Coverage.language)
        )
        gaps = db.execute(
            open_gaps.where(*IS_GAP, ~has_row(older=True), MediaFile.id != shelf.file).limit(most or -1)
        ).all()
        items: list[dict[str, Any]] = []
        downloads: list[dict[str, Any]] = []
        for id, (file, root, version, language) in enumerate(gaps, 1_000_000 if most else 2_000_000):
            is_saved, asks = most is not None and id % 2 == 0, most is not None and id % 4 == 1
            items.append(
                {
                    **{"id": id, "batch_id": batches[root], "media_file_id": file, "language": language},
                    **{"file_version": version, "tries": 1, "first_try": now - timedelta(minutes=30)},
                    "state": ItemState.TAKEN if is_saved else ItemState.WAITING,
                    "download_id": id if is_saved else None,
                    "retry_at": None if is_saved else now + timedelta(days=30),
                }
            )
            if is_saved or asks:
                state = DownloadState.SAVED if is_saved else DownloadState.ASKING
                its = {"id": id, "media_file_id": file, "language": language, "batch_item_id": id}
                downloads.append(values_of(saved, **its, state=state, operation_id=None))
        store(db, Download, iter(downloads))
        store(db, BatchItem, iter(items))


def forget_the_film(shelf: Shelf) -> None:
    with sessions_of(shelf.client).begin() as db:
        db.execute(delete(BatchItem).where(BatchItem.media_file_id == shelf.file))


def measure(shelf: Shelf, *, has_film: bool) -> dict[str, float]:
    downloads = service_of(shelf.client).downloads
    seconds: dict[str, float] = {}

    def timed(name: str, do: Callable[..., Any], *given: Any, **named: Any) -> Any:
        begun = perf_counter()
        answer = do(*given, **named)
        seconds[name] = min(perf_counter() - begun, seconds.get(name, 1e9))
        return answer

    for _ in range(3):
        if has_film:
            forget_the_film(shelf)
        assert timed("take one up", downloads.older.step) is has_film
        asked = len(shelf.site.asked)
        assert timed("work on it", downloads.batches.step, older=True) is has_film
        assert len(shelf.site.asked) == asked + has_film
        assert timed("GET /roots", shelf.client.get, "/api/v1/roots").status_code == 200
        assert timed("GET /scans", shelf.get, "/scans", limit=60)["items"][30]["about_total"] == 15
        batch = timed("GET /batches", shelf.get, "/batches")["items"][0]
        path = f"/batches/{batch['id']}"
        timed("GET one", shelf.get, path)
        total = timed("GET its first items", shelf.get, f"{path}/items", limit=60)["total"]
        last = max(total - 60, 0)
        timed("GET its last items", shelf.get, f"{path}/items", limit=60, skip=last)
    return seconds


def test_sixty_thousand_older_videos(shelf: Shelf) -> None:
    wants(shelf, "sv")
    work(shelf)
    wants(shelf, "sv", "es", "da")
    shelf.site.candidates = []
    fill(shelf)
    measured = {"nothing done": measure(shelf, has_film=True)}
    look_for(shelf, 40_000)
    measured["40,000 done"] = measure(shelf, has_film=True)
    forget_the_film(shelf)
    look_for(shelf, None)
    with sessions_of(shelf.client).begin() as db:
        db.execute(delete(Coverage).where(Coverage.media_file_id == shelf.file))
    measured["nothing left"] = measure(shelf, has_film=False)
    for name, seconds in measured.items():
        print(name, {what: f"{time * 1000:.0f} ms" for what, time in seconds.items()})
    slow = [(name, *each) for name, its in measured.items() for each in its.items() if each[1] > MOST_SECONDS]
    assert slow == []
