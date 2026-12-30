"""What the videos lack that were there before SubMon was to get subtitles by itself."""

import os
import shutil
from collections.abc import Callable, Collection
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePath
from typing import Any

import pytest
from sqlalchemy import delete, select, update

from api import service_of, sessions_of
from gen.subtitles import to_srt
from gen.timing import shift
from library_db import add_root
from shelf import IN_SYNC, NAME, SWEDISH, UNSURE, Shelf
from submon.db.models import (
    Actor,
    Batch,
    BatchItem,
    Download,
    DownloadState,
    Event,
    Identity,
    ItemState,
    MediaFile,
    MediaFileTitle,
    MediaKind,
    MediaTitle,
    ProbeState,
    Root,
    TimingCheck,
)
from submon.downloads import accounts, automatic, older
from submon.downloads.permission import LibraryFiles
from submon.downloads.standing import next_try, scan_beside
from submon.kinds import Form
from submon.library.scan import run_scan
from submon.providers.base import FailureKind, ProviderFailure, Quota
from submon.worker.schedule import change_settings, request_scan
from test_automatic import SAVED, failing, later, offer, replace_video, say, states, wants, work
from test_automatic import scan as run_scans

__all__ = ["say"]


@pytest.fixture(autouse=True)
def on(shelf: Shelf, monkeypatch: pytest.MonkeyPatch) -> None:
    switch_both_on(shelf, monkeypatch)


def switch_both_on(shelf: Shelf, monkeypatch: pytest.MonkeyPatch) -> None:
    """Both were switched on an hour ago. The film came ten days ago and lacks only Swedish."""
    monkeypatch.setattr(older, "_LOOK_AGAIN", 0.0)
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
        # Under the same name, as that is what the site has something for.
        title = MediaTitle(kind=MediaKind.MOVIE, name="The Matrix", year=1999, imdb_id="tt0133093",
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
            version = db.get_one(MediaFile, file).version
            db.add(BatchItem(batch_id=batch.id, media_file_id=file, language="sv", file_version=version))
        db.flush()
        items = db.scalars(select(BatchItem).order_by(BatchItem.id)).all()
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


def films_of(shelf: Shelf) -> list[int]:
    """The video of each download, in their order."""
    with sessions_of(shelf.client)() as db:
        return list(db.scalars(select(Download.media_file_id).order_by(Download.id)))


def held(shelf: Shelf) -> dict[bool, str | None]:
    with sessions_of(shelf.client)() as db:
        return dict(db.execute(select(Batch.is_older, Batch.held_by)).all())


def another_folder(shelf: Shelf) -> tuple[int, Path]:
    folder = shelf.films.with_name("more films")
    folder.mkdir()
    sessions = sessions_of(shelf.client)
    id = add_root(sessions, folder, library_id="2", server_folder="/data/more")
    with sessions.begin() as db:
        first, root = db.get_one(Root, root_id(shelf)), db.get_one(Root, id)
        root.allowed_place = os.fsencode(folder.resolve())
        root.automatic_since = first.automatic_since
        older.switch_on(db, root)
    return id, folder


def test_older_videos_get_what_they_lack(shelf: Shelf) -> None:
    work(shelf)
    assert set(shelf.beside) == {SAVED}
    assert [(row.state, row.error_code) for row in rows(shelf)] == [(ItemState.TAKEN, None)]
    with sessions_of(shelf.client)() as db:
        event = db.scalars(select(Event).where(Event.kind == "subtitle_saved")).one()
        assert event.actor is Actor.SCHEDULE


def test_not_without_the_switch(shelf: Shelf) -> None:
    switch(shelf, older=False)
    work(shelf)
    assert shelf.site.asked == []


def test_not_while_paused(shelf: Shelf) -> None:
    with sessions_of(shelf.client).begin() as db:
        change_settings(db, {"paused": True})
    work(shelf)
    assert (shelf.site.asked, rows(shelf)) == ([], [])


def test_the_newest_file_first_over_all_folders(shelf: Shelf) -> None:
    root, folder = another_folder(shelf)
    oldest = another(shelf, "Oldest", 30, root=root, folder=folder)
    newest = another(shelf, "Newest", 2)
    second = another(shelf, "Second", 5, root=root, folder=folder)
    assert service_of(shelf.client).downloads.older.step()
    assert [row.media_file_id for row in rows(shelf)] == [newest]
    assert not service_of(shelf.client).downloads.older.step()
    work(shelf)
    assert films_of(shelf) == [newest, second, shelf.file, oldest]


def test_the_owner_then_new_then_older(shelf: Shelf, say: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    say(UNSURE)
    offer(shelf, *"abcde")
    new, wanted = another(shelf, "New", 0), another(shelf, "Wanted", 40)
    fetch = shelf.site.fetch

    def and_more_comes(candidate: Any, *, timeout: float) -> bytes:
        if len(shelf.site.fetched) == 1:
            dated(shelf, new, 0.02)
            with sessions_of(shelf.client)() as db:
                titles = select(MediaFileTitle.title_id).where(MediaFileTitle.media_file_id == wanted)
                title = db.scalars(titles).one()
            body = {"titles": [title], "languages": ["sv"], "most": 1}
            shelf.ask("POST", "/batches", body, status=202)
        return fetch(candidate, timeout=timeout)

    monkeypatch.setattr(shelf.site, "fetch", and_more_comes)
    service_of(shelf.client).downloads.work_off()
    # The one that the owner is asked about by hand is left alone meanwhile.
    assert films_of(shelf) == [shelf.file] * 2 + [wanted] * 5 + [new] * 5 + [shelf.file] * 3


def test_not_found_is_tried_after_30_then_every_90_days() -> None:
    now = datetime.now(UTC)
    first = now - timedelta(days=400)
    waits = [next_try(first, tries, now, older=True) for tries in (1, 2, 9)]
    assert waits == [now + timedelta(days=days) for days in (30, 90, 90)]


def test_it_asks_at_once_and_goes_on(shelf: Shelf, say: Any) -> None:
    say(UNSURE)
    offer(shelf, *"abcdefg")
    next_one = another(shelf, "Next", 20)
    work(shelf)
    assert films_of(shelf) == [shelf.file] * 5 + [next_one] * 5
    assert states(shelf).count(DownloadState.ASKING) == 2
    later(shelf, 24 * 29)
    assert len(films_of(shelf)) == 10
    later(shelf, 25)
    assert films_of(shelf)[10:] == [shelf.file, next_one]
    say(IN_SYNC)
    later(shelf, 24 * 91)
    assert set(shelf.beside) == {SAVED}
    assert DownloadState.ASKING not in states(shelf)


def test_the_first_round_lasts_until_five_were_tried(
    shelf: Shelf, say: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    say(UNSURE)
    offer(shelf, *"abcdefg")
    monkeypatch.setattr(accounts, "_ASK_WHAT_IS_LEFT_EVERY", 0.0)
    left = [72, 71, 70]
    monkeypatch.setattr(
        shelf.site, "quota", lambda **_: Quota(left.pop(0) if len(left) > 1 else left[0], 1000, None)
    )
    work(shelf)
    assert 0 < len(shelf.site.fetched) < 5
    assert DownloadState.ASKING not in states(shelf)
    left[:] = [900]
    later(shelf, 25)
    assert shelf.site.fetched == list("abcde")
    assert states(shelf).count(DownloadState.ASKING) == 1


@pytest.mark.parametrize(
    ("limit", "left", "reserve", "gets"),
    [
        *((1000, 71, 20, True), (1000, 70, 20, False), (100, 51, 20, True), (100, 50, 20, False)),
        *((20, 10, 20, False), (1000, 51, 0, True), (1000, 50, 0, False)),
        *((None, 5, 20, False), (None, None, 20, True)),
    ],
)
def test_what_is_left_for_new_videos(
    shelf: Shelf, limit: int | None, left: int | None, reserve: int, gets: bool
) -> None:
    with sessions_of(shelf.client).begin() as db:
        change_settings(db, {"reserve": reserve})
    shelf.site.allowance = Quota(left, limit, datetime.now(UTC) + timedelta(hours=5))
    work(shelf)
    assert bool(shelf.beside) is gets
    assert held(shelf) == {True: None if gets else "reserve"}


def test_a_new_video_is_fetched_while_the_older_ones_are_held(shelf: Shelf) -> None:
    shelf.site.allowance = Quota(60, 1000, datetime.now(UTC) + timedelta(hours=5))
    work(shelf)
    assert (shelf.beside, held(shelf)) == ({}, {True: "reserve"})
    dated(shelf, another(shelf, "New", 0), 0.02)
    work(shelf)
    assert saved(shelf, [NAME, "New"]) == {"New"}
    assert held(shelf) == {True: "reserve", False: None}
    shelf.site.allowance = Quota(1000, 1000, None)
    later(shelf, 2)
    assert saved(shelf, [NAME, "New"]) == {NAME, "New"}


def test_new_ones_that_are_held_hold_the_older_ones_too(shelf: Shelf) -> None:
    shelf.site.allowance = Quota(10, 1000, datetime.now(UTC) + timedelta(hours=5))
    dated(shelf, another(shelf, "New", 0), 0.02)
    work(shelf)
    assert held(shelf) == {True: "reserve", False: "reserve"}


def is_full(monkeypatch: pytest.MonkeyPatch, *, below: str = "") -> Callable[[], None]:
    """Until the answer is called."""
    real = LibraryFiles.why_not_savable
    full = [True]

    def why(self: LibraryFiles, root: int, folder: Path, allowed: Path, target: PurePath) -> Any:
        if full[0] and str(target).startswith(below):
            return "disk_full"
        return real(self, root, folder, allowed, target)

    monkeypatch.setattr(LibraryFiles, "why_not_savable", why)
    return lambda: full.__setitem__(0, False)


def look_at_folders_again(shelf: Shelf) -> None:
    service_of(shelf.client).downloads.older._folders_not_before.clear()


def test_a_full_disk_stops_its_folder_and_costs_no_try(shelf: Shelf, monkeypatch: pytest.MonkeyPatch) -> None:
    names = ["One", "Two", "Three"]
    for n, name in enumerate(names):
        another(shelf, name, 3 + n)
    has_room = is_full(monkeypatch)
    work(shelf)
    assert [(row.error_code, row.tries) for row in rows(shelf)] == [("disk_full", 0)]
    has_room()
    look_at_folders_again(shelf)
    later(shelf, 24)
    assert saved(shelf, [NAME, *names]) == {NAME, *names}


def test_one_folder_in_it_that_cannot_be_written_does_not_stop_the_rest(
    shelf: Shelf, monkeypatch: pytest.MonkeyPatch
) -> None:
    another(shelf, "Closed", 2)
    another(shelf, "Closed too", 3)
    is_full(monkeypatch, below="Closed")
    work(shelf)
    assert set(shelf.beside) == {SAVED}


def test_a_folder_that_leads_elsewhere_stops_it(shelf: Shelf) -> None:
    another(shelf, "Next", 20)
    moved = shelf.films.with_name("moved")
    shelf.films.rename(moved)
    shelf.films.symlink_to(moved)
    work(shelf)
    assert [(row.error_code, row.tries) for row in rows(shelf)] == [("not_allowed", 0)]


def test_a_file_that_cannot_be_had_makes_room_for_the_next(
    shelf: Shelf, monkeypatch: pytest.MonkeyPatch
) -> None:
    offer(shelf, "a", "b")
    failing(shelf, monkeypatch, {"a": FailureKind.PERMANENT})
    work(shelf)
    assert set(shelf.beside) == {SAVED}


def test_one_that_fails_for_no_known_reason_is_not_fetched_again_at_once(
    shelf: Shelf, monkeypatch: pytest.MonkeyPatch
) -> None:
    offer(shelf, "a")
    fetched = []

    def fetch(*_: Any, **__: Any) -> Any:
        fetched.append(1)
        raise RuntimeError

    monkeypatch.setattr(shelf.site, "fetch", fetch)
    work(shelf)
    assert (len(fetched), [row.tries for row in rows(shelf)]) == (1, [1])


def test_a_site_that_refuses_every_search_is_no_answer(shelf: Shelf) -> None:
    for n in range(4):
        another(shelf, f"Film {n}", 20 + n)
    shelf.site.failure = ProviderFailure(FailureKind.PERMANENT, "answered 400")
    service_of(shelf.client).downloads.work_off()
    assert [(row.error_code, row.tries) for row in rows(shelf)] == [("permanent", 0), (None, 0)]
    shelf.site.failure = None
    later(shelf, 25)
    assert set(shelf.beside) == {SAVED}


def test_all_are_counted_while_the_first_switch_is_off(shelf: Shelf) -> None:
    offer(shelf)
    dated(shelf, another(shelf, "New", 0), 0.02)
    work(shelf)
    assert switch(shelf, automatic=False)["older_lacking"] == 2


def test_a_disk_that_is_away_stops_its_folder(shelf: Shelf) -> None:
    names = [f"Film {n}" for n in range(4)]
    for n, name in enumerate(names):
        another(shelf, name, 3 + n)
    root, folder = another_folder(shelf)
    another(shelf, "Elsewhere", 20, root=root, folder=folder)
    away = shelf.films.with_name("away")
    shelf.films.rename(away)
    work(shelf)
    assert [row.error_code for row in rows(shelf)] == ["folder_away", None]
    assert (folder / "Elsewhere" / "Elsewhere.sv.srt").exists()
    away.rename(shelf.films)
    look_at_folders_again(shelf)
    later(shelf, 1)
    assert saved(shelf, [NAME, *names]) == {NAME, *names}


@pytest.mark.parametrize("asks", [False, True])
def test_a_replaced_older_video_becomes_a_new_one(shelf: Shelf, say: Any, asks: bool) -> None:
    say(UNSURE)
    offer(shelf, *("a" if asks else ""))
    work(shelf)
    assert states(shelf) == ([DownloadState.ASKING] if asks else [])
    replace_video(shelf)
    with sessions_of(shelf.client).begin() as db:
        scan_beside(db, db.get_one(MediaFile, shelf.file))
    run_scans(shelf)
    work(shelf)
    assert [(row.state, row.error_code) for row in rows(shelf)] == [(ItemState.SKIPPED, "video_changed")]
    assert DownloadState.ASKING not in states(shelf)
    say(IN_SYNC)
    offer(shelf, "b")
    dated(shelf, shelf.file, 0.02)
    run_scans(shelf)
    work(shelf)
    assert set(shelf.beside) == {SAVED}
    assert [row.state for row in rows(shelf, are_older=False)] == [ItemState.TAKEN]


def test_left_out_as_too_many_becomes_older(shelf: Shelf, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(automatic, "MOST_AT_ONCE", 0)
    work(shelf)
    dated(shelf, another(shelf, "New", 0), 0.02)
    work(shelf)
    assert saved(shelf, ["New"]) == set()
    with sessions_of(shelf.client).begin() as db:
        automatic.answer(db, db.scalars(select(Root)).one(), get=False)
    work(shelf)
    assert saved(shelf, ["New"]) == {"New"}
    assert rows(shelf, are_older=False) == []


def test_another_language_joins(shelf: Shelf) -> None:
    newer = another(shelf, "Newer", 5)
    work(shelf)
    wants(shelf, "sv", "es")
    assert service_of(shelf.client).downloads.older.step()
    assert [(row.media_file_id, row.language) for row in rows(shelf)][2:] == [(newer, "es")]
    work(shelf)
    assert [(row.media_file_id, row.language) for row in rows(shelf)][3:] == [(shelf.file, "es")]


def test_what_was_undone_is_left_alone(shelf: Shelf) -> None:
    work(shelf)
    shelf.ask("POST", "/downloads/1/undo")
    shelf.settle()
    # A switch turned off and on would begin anew what has no row.
    with sessions_of(shelf.client).begin() as db:
        db.execute(delete(BatchItem))
    next_one = another(shelf, "Next", 20)
    work(shelf)
    assert (shelf.beside, films_of(shelf)) == ({}, [shelf.file, next_one])


def test_a_gap_that_opens_again_after_it_was_filled(shelf: Shelf) -> None:
    offer(shelf)
    work(shelf)
    (shelf.folder / SAVED).write_bytes(to_srt(SWEDISH).encode())

    def look() -> None:
        with sessions_of(shelf.client).begin() as db:
            scan_beside(db, db.get_one(MediaFile, shelf.file))
        run_scans(shelf)

    look()
    work(shelf)
    assert [row.state for row in rows(shelf)] == [ItemState.SKIPPED]
    (shelf.folder / SAVED).unlink()
    look()
    offer(shelf, "a")
    work(shelf)
    assert set(shelf.beside) == {SAVED}


def test_older_subtitles_are_not_compared(shelf: Shelf) -> None:
    early = to_srt(shift(SWEDISH, -3)).encode()
    (shelf.folder / SAVED).write_bytes(early)
    with sessions_of(shelf.client).begin() as db:
        scan_beside(db, db.get_one(MediaFile, shelf.file))
    run_scans(shelf)
    work(shelf)
    with sessions_of(shelf.client)() as db:
        assert db.scalars(select(TimingCheck)).all() == []
    assert (shelf.beside, rows(shelf)) == ({SAVED: early}, [])


def test_it_goes_on_after_a_restart(shelf: Shelf) -> None:
    downloads = service_of(shelf.client).downloads
    assert downloads.older.step()
    assert downloads.batches.step(older=True)
    downloads._found.clear()
    downloads.recover()
    work(shelf)
    assert set(shelf.beside) == {SAVED}


def test_switched_off_while_one_is_checked(shelf: Shelf, monkeypatch: pytest.MonkeyPatch) -> None:
    fetch = shelf.site.fetch

    def and_off(candidate: Any, *, timeout: float) -> bytes:
        switch(shelf, older=False)
        return fetch(candidate, timeout=timeout)

    monkeypatch.setattr(shelf.site, "fetch", and_off)
    work(shelf)
    assert shelf.beside == {}
    switch(shelf, older=True)
    monkeypatch.setattr(shelf.site, "fetch", fetch)
    later(shelf, 1)
    assert set(shelf.beside) == {SAVED}


def test_without_a_site_only_one_waits(shelf: Shelf) -> None:
    another(shelf, "Next", 20)
    shelf.ask("DELETE", "/providers/opensubtitlescom")
    work(shelf)
    later(shelf, 1)
    assert len(rows(shelf)) == 1
