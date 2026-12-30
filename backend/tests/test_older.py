"""What the videos lack that were there before SubMon was to get subtitles by itself."""

import os
import shutil
from collections.abc import Collection
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select, update

from api import service_of, sessions_of
from gen.subtitles import to_srt
from shelf import NAME, SWEDISH, Shelf
from submon.db.models import (
    Actor,
    Batch,
    BatchItem,
    Download,
    DownloadState,
    Identity,
    ItemState,
    MediaFile,
    MediaFileTitle,
    MediaKind,
    MediaTitle,
    ProbeState,
    Root,
)
from submon.downloads import automatic, older
from submon.kinds import Form
from submon.library.scan import run_scan
from submon.worker.schedule import request_scan
from test_automatic import say, wants, work

__all__ = ["say"]


@pytest.fixture(autouse=True)
def on(shelf: Shelf) -> None:
    """Both were switched on an hour ago. The film came ten days ago and lacks only Swedish."""
    wants(shelf, "sv")
    dated(shelf, shelf.file, 10)
    then = datetime.now(UTC) - timedelta(hours=1)
    shelf.change_root(automatic_since=then)
    with sessions_of(shelf.client).begin() as db:
        root = db.scalars(select(Root)).one()
        older.switch_on(db, root)
        root.older_since = then


def dated(shelf: Shelf, file: int, days: float) -> None:
    """As if the video had come so many days ago. That counts for its order too."""
    then = datetime.now(UTC) - timedelta(days=days)
    with sessions_of(shelf.client).begin() as db:
        row = db.get_one(MediaFile, file)
        row.version_changed_at = then
        path = Path(os.fsdecode(db.get_one(Root, row.root_id).raw_path)) / os.fsdecode(row.raw_path)
        os.utime(path, (then.timestamp(), then.timestamp()))
        row.mtime_ns = path.stat().st_mtime_ns


def another(
    shelf: Shelf, name: str, days: float, *, root: int | None = None, folder: Path | None = None
) -> int:
    """One more film like the first."""
    sessions = sessions_of(shelf.client)
    path = (folder or shelf.films) / name / f"{name}.mkv"
    path.parent.mkdir(parents=True)
    shutil.copy2(shelf.video, path)
    with sessions.begin() as db:
        root = root or db.scalars(select(Root.id).order_by(Root.id)).first()
        assert root is not None
        scan = request_scan(db, root, Actor.OWNER).id
    run_scan(sessions, scan, stop=lambda: False)
    with sessions.begin() as db:
        file = db.scalars(select(MediaFile).order_by(MediaFile.id.desc())).first()
        assert file is not None
        title = MediaTitle(kind=MediaKind.MOVIE, name=name, year=2000, imdb_id=f"tt{file.id:07}",
                           search_name=name.lower(), sort_name=name.lower())  # fmt: skip
        db.add(title)
        db.flush()
        db.add(MediaFileTitle(media_file_id=file.id, title_id=title.id))
        file.identity = Identity.KNOWN
        id = file.id
    shelf.settle()
    dated(shelf, id, days)
    return id


def change(shelf: Shelf, file: int, **values: Any) -> None:
    with sessions_of(shelf.client).begin() as db:
        db.execute(update(MediaFile).where(MediaFile.id == file).values(**values))


def root_id(shelf: Shelf) -> int:
    with sessions_of(shelf.client)() as db:
        return db.scalars(select(Root.id).order_by(Root.id)).all()[0]


def lacking(shelf: Shelf) -> int:
    with sessions_of(shelf.client)() as db:
        id = root_id(shelf)
        return older.lacking(db, [id])[id]


def switch(shelf: Shelf, *, status: int = 200, **values: Any) -> Any:
    answer = shelf.ask("PATCH", f"/roots/{root_id(shelf)}", values, status=status)
    # Only the routes of the folders themselves tell where these are.
    shelf.answers.pop()
    return answer


def rows(shelf: Shelf, *, are_older: bool = True) -> list[BatchItem]:
    with sessions_of(shelf.client)() as db:
        its = select(BatchItem).join(Batch, Batch.id == BatchItem.batch_id).order_by(BatchItem.id)
        return list(db.scalars(its.where(Batch.is_older.is_(are_older))))


def test_older_needs_the_switch_for_new_videos(shelf: Shelf) -> None:
    assert switch(shelf, automatic=False)["older"] is False
    assert switch(shelf, status=409, older=True)["error"]["code"] == "not_automatic"
    both = switch(shelf, automatic=True, older=True)
    assert (both["automatic"], both["older"]) == (True, True)


@pytest.mark.parametrize("change", [{"automatic": False}, {"may_write": False}, {"older": False}])
def test_what_switches_it_off(shelf: Shelf, change: dict[str, bool]) -> None:
    assert switch(shelf, **change)["older"] is False


def test_a_new_path_switches_it_off(shelf: Shelf, tmp_path: Path) -> None:
    moved = tmp_path / "moved"
    shelf.films.rename(moved)
    assert switch(shelf, path=str(moved))["older"] is False


def test_twice_keeps_the_first_time(shelf: Shelf) -> None:
    with sessions_of(shelf.client)() as db:
        before = db.scalars(select(Root.older_since)).one()
    switch(shelf, older=True)
    with sessions_of(shelf.client)() as db:
        assert db.scalars(select(Root.older_since)).one() == before
        assert db.scalars(select(Batch.is_older)).all() == [True]


def test_how_many_older_videos_lack_something(shelf: Shelf) -> None:
    wants(shelf, "sv", "es")
    assert lacking(shelf) == 1
    new = another(shelf, "New", 0)
    assert lacking(shelf) == 1
    shelf.change_root(automatic_since=None)
    assert lacking(shelf) == 2
    assert switch(shelf, name="Films")["older_lacking"] == 2
    for unready in (
        {"missing_since": datetime.now(UTC)},
        {"identity": Identity.PENDING},
        {"probe_state": ProbeState.PENDING},
        {"coverage_stale": True},
    ):
        before: dict[str, Any] = {
            "missing_since": None,
            "identity": Identity.KNOWN,
            "probe_state": ProbeState.OK,
            "coverage_stale": False,
        }
        change(shelf, new, **(before | unready))
        assert lacking(shelf) == 1


def test_a_video_of_a_show_without_its_episode(shelf: Shelf) -> None:
    with sessions_of(shelf.client).begin() as db:
        db.execute(update(MediaTitle).values(kind=MediaKind.SERIES))
    assert lacking(shelf) == 0


def with_rows(shelf: Shelf) -> None:
    """One that was never tried, one not found and one with a question."""
    files = [shelf.file, another(shelf, "Second", 11), another(shelf, "Third", 12)]
    now = datetime.now(UTC)
    with sessions_of(shelf.client).begin() as db:
        batch = db.scalars(select(Batch).where(Batch.is_older)).one()
        for file in files:
            db.add(BatchItem(batch_id=batch.id, media_file_id=file, language="sv", file_version=1))
        db.flush()
        items = db.scalars(select(BatchItem).order_by(BatchItem.id)).all()
        for item in items:
            item.file_version = db.get_one(MediaFile, item.media_file_id).version
        for item in items[1:]:
            item.first_try, item.tries, item.retry_at = now, 1, now + timedelta(days=30)
        db.add(
            Download(
                media_file_id=files[2],
                file_version=items[2].file_version,
                language="sv",
                form=Form.FULL,
                provider="opensubtitlescom",
                candidate_id="11",
                candidate={"release": None, "machine_translated": False, "same_file": False},
                state=DownloadState.ASKING,
                question="timing_unconfirmed",
                content=to_srt(SWEDISH).encode(),
                ending="srt",
                asked_at=now,
                batch_item_id=items[2].id,
            )
        )


@pytest.mark.parametrize("which", [{"older": False}, {"automatic": False}])
def test_switching_off_keeps_what_was_tried(shelf: Shelf, which: dict[str, bool]) -> None:
    with_rows(shelf)
    switch(shelf, **which)
    assert [row.id for row in rows(shelf)] == [2, 3]
    shelf.ask("POST", "/downloads/1/answer", {"answer": "save"})
    work(shelf)
    assert (shelf.films / "Third" / "Third.sv.srt").exists()


def test_the_first_switch_off_and_on_keeps_the_questions_of_older_videos(shelf: Shelf) -> None:
    with_rows(shelf)
    switch(shelf, automatic=False)
    switch(shelf, automatic=True)
    service_of(shelf.client).downloads.batches.step()
    with sessions_of(shelf.client)() as db:
        assert db.scalars(select(Download.state)).all() == [DownloadState.ASKING]
    assert [row.state for row in rows(shelf)] == [ItemState.WAITING] * 2


def test_an_empty_list_goes_with_the_switch(shelf: Shelf) -> None:
    switch(shelf, older=False)
    with sessions_of(shelf.client)() as db:
        assert db.scalars(select(Batch)).all() == []


def saved(shelf: Shelf, names: Collection[str] = (NAME,)) -> set[str]:
    return {name for name in names if (shelf.films / name / f"{name}.sv.srt").exists()}


def test_new_videos_have_a_batch_of_their_own(shelf: Shelf) -> None:
    with_rows(shelf)
    dated(shelf, another(shelf, "New", 1), 0.02)
    with sessions_of(shelf.client).begin() as db:
        assert automatic.waiting(db, root_id(shelf)) == 1
    work(shelf)
    assert [row.media_file_id for row in rows(shelf, are_older=False)] == [4]
