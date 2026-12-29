"""The timing of a subtitle that is there already: checked, corrected by hand, and put back."""

import os
import re
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import delete, event, select, update
from sqlalchemy.exc import OperationalError

from api import service_of, sessions_of
from gen.files import later, snapshot
from gen.subtitles import to_ass, to_srt
from gen.timing import shift
from shelf import IN_SYNC, NAME, SWEDISH, TRUTH, UNSURE, Shelf
from submon.db.models import (
    Actor,
    Event,
    Health,
    MediaFile,
    Root,
    SubtitleFile,
    SubtitleVideo,
    TimingCheck,
)
from submon.downloads import checks as checks_module
from submon.downloads import place as place_module
from submon.downloads import run
from submon.library.scan import run_scan
from submon.process import Cancelled
from submon.sync.service import ReferenceKind, Suggestion, SyncResult, Verdict
from submon.worker.schedule import request_scan

SRT = f"{NAME}.sv.srt"
EARLY = to_srt(shift(SWEDISH, -3)).encode()
FITS = to_srt(SWEDISH).encode()

type Say = Callable[[SyncResult], None]


def scan(shelf: Shelf) -> None:
    sessions = sessions_of(shelf.client)
    with sessions.begin() as db:
        root = db.scalars(select(Root.id)).one()
        id = request_scan(db, root, Actor.OWNER).id
    run_scan(sessions, id, stop=lambda: False)
    shelf.settle()


def put(shelf: Shelf, content: bytes = EARLY, name: str = SRT) -> int:
    """A subtitle that SubMon did not save, as it is known after a scan."""
    (shelf.folder / name).write_bytes(content)
    scan(shelf)
    return subtitle(shelf, name)


def subtitle(shelf: Shelf, name: str = SRT) -> int:
    with sessions_of(shelf.client)() as db:
        return db.scalars(select(SubtitleFile.id).where(SubtitleFile.path.endswith(name))).one()


def ask(shelf: Shelf, id: int, *, status: int = 202) -> Any:
    return shelf.ask("POST", f"/files/{shelf.file}/timing-checks", {"subtitle_id": id}, status=status)


def checks(shelf: Shelf) -> list[Any]:
    return list(shelf.get("/timing-checks", file=shelf.file)["items"])


def check(shelf: Shelf, id: int) -> Any:
    ask(shelf, id)
    service_of(shelf.client).downloads.work_off()
    return checks(shelf)[0]


def change(shelf: Shelf, what: str, id: int) -> Any:
    return shelf.ask("POST", f"/timing-checks/{id}/{what}")


def refuse(shelf: Shelf, what: str, id: int, code: str, status: int = 409) -> None:
    shelf.refused("POST", f"/timing-checks/{id}/{what}", None, status, code)


def visible(shelf: Shelf) -> dict[str, bytes]:
    return {name: content for name, content in shelf.beside.items() if not name.startswith(".")}


def corrected(content: bytes, offset: float = 3.0) -> SyncResult:
    return SyncResult(
        Verdict.CORRECTED, ReferenceKind.SUBTITLE, "corrected", 0.9, offset, 1.0, content=content
    )


def likely(content: bytes) -> SyncResult:
    return SyncResult(
        Verdict.REFUSED, ReferenceKind.AUDIO, "some", 0.4, suggestion=Suggestion(3.0, 1.0, content)
    )


def test_the_way_through(shelf: Shelf) -> None:
    before = snapshot(shelf.video)
    id = put(shelf)
    asked = ask(shelf, id)
    assert (asked["state"], asked["subtitle_id"], asked["is_active"]) == ("waiting", id, True)
    assert (asked["timing"], asked["can_correct"], asked["can_undo"]) == (None, False, False)
    service_of(shelf.client).downloads.work_off()
    [done] = checks(shelf)
    assert (done["id"], done["state"], done["error"]) == (asked["id"], "done", None)
    assert (done["is_active"], done["can_correct"]) == (False, True)
    assert (done["timing"]["verdict"], done["timing"]["reference"]) == ("corrected", "subtitle")
    assert done["timing"]["offset"] == pytest.approx(3.0, abs=0.1)
    assert shelf.beside == {SRT: EARLY}

    after = change(shelf, "correct", done["id"])
    assert (after["state"], after["can_correct"], after["can_undo"]) == ("corrected", False, True)
    [(_, now)] = visible(shelf).items()
    assert now != EARLY
    assert re.sub(rb"\d", b"", now) == re.sub(rb"\d", b"", EARLY)
    [kept] = [name for name in shelf.beside if name.startswith(".")]
    assert kept.startswith(".submon-")
    assert kept.endswith(".bak")
    assert shelf.beside[kept] == EARLY
    scan(shelf)
    assert subtitle(shelf) == id
    assert check(shelf, id)["timing"]["verdict"] == "already_synced"
    assert [each["state"] for each in checks(shelf)] == ["done", "corrected"]

    back = change(shelf, "undo", done["id"])
    assert (back["state"], back["can_undo"]) == ("undone", False)
    assert shelf.beside == {SRT: EARLY}
    # The check after the correction was of what is gone now.
    assert [(each["id"], each["state"]) for each in checks(shelf)] == [(done["id"], "undone")]
    refuse(shelf, "undo", done["id"], "nothing_to_undo")
    refuse(shelf, "correct", done["id"], "nothing_to_correct")
    assert [each for each in shelf.events() if "retimed" in each[0] or "restored" in each[0]] == [
        ("subtitle_retimed", f"{NAME}/{SRT}"),
        ("subtitle_restored", f"{NAME}/{SRT}"),
    ]
    scan(shelf)
    assert check(shelf, id)["can_correct"]
    assert snapshot(shelf.video) == before


def test_the_change_is_known_without_a_scan(shelf: Shelf, quick: Say) -> None:
    id = put(shelf)
    quick(corrected(FITS))
    done = check(shelf, id)
    changed: list[None] = []
    service_of(shelf.client).downloads.checks._on_change = lambda: changed.append(None)

    def version() -> int:
        with sessions_of(shelf.client)() as db:
            return db.get_one(SubtitleFile, id).version

    first = version()
    change(shelf, "correct", done["id"])
    assert version() == first + 1
    change(shelf, "undo", done["id"])
    assert version() == first + 2
    assert len(changed) == 2


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "cp1252"])
def test_only_the_digits_of_the_times_change(shelf: Shelf, encoding: str) -> None:
    text = EARLY.decode().replace("\n", "\r\n")
    content = text.encode(encoding)
    done = check(shelf, put(shelf, content))
    change(shelf, "correct", done["id"])
    now = visible(shelf)[SRT]
    assert now != content
    assert len(now) == len(content)
    changed = {old for old, new in zip(content, now, strict=True) if old != new}
    assert changed <= set(b"0123456789")


def test_utf16_is_corrected_as_well(shelf: Shelf) -> None:
    done = check(shelf, put(shelf, EARLY.decode().encode("utf-16")))
    change(shelf, "correct", done["id"])
    assert re.sub(rb"\d", b"", visible(shelf)[SRT]) == re.sub(rb"\d", b"", EARLY)


def test_another_format_keeps_all_but_its_times(shelf: Shelf) -> None:
    name = f"{NAME}.sv.ass"
    content = to_ass(shift(SWEDISH, -3)).encode()
    done = check(shelf, put(shelf, content, name))
    change(shelf, "correct", done["id"])
    now = visible(shelf)[name]
    assert now != content
    assert re.sub(rb"\d", b"", now) == re.sub(rb"\d", b"", content)


def test_one_that_fits_has_nothing_to_correct(shelf: Shelf, quick: Say) -> None:
    quick(IN_SYNC)
    done = check(shelf, put(shelf, FITS))
    assert (done["timing"]["verdict"], done["can_correct"]) == ("already_synced", False)
    refuse(shelf, "correct", done["id"], "nothing_to_correct")
    assert shelf.beside == {SRT: FITS}


def test_without_a_clear_answer(shelf: Shelf, quick: Say) -> None:
    quick(UNSURE)
    done = check(shelf, put(shelf))
    assert (done["timing"]["verdict"], done["timing"]["suggestion"]) == ("unconfirmed", None)
    refuse(shelf, "correct", done["id"], "nothing_to_correct")


def test_a_likely_correction_is_said_as_such(shelf: Shelf, quick: Say) -> None:
    quick(likely(FITS))
    done = check(shelf, put(shelf))
    assert (done["timing"]["verdict"], done["can_correct"]) == ("unconfirmed", True)
    assert done["timing"]["suggestion"] == {
        "offset": 3.0,
        "scale": 1.0,
        "is_used": False,
        "like_another": False,
    }
    after = change(shelf, "correct", done["id"])
    assert after["timing"]["suggestion"]["is_used"]
    assert visible(shelf) == {SRT: FITS}
    with sessions_of(shelf.client)() as db:
        detail = db.scalars(select(Event).where(Event.kind == "subtitle_retimed")).one().detail
    assert detail["suggestion"]["is_used"]


def test_the_setting_is_for_downloads_only(shelf: Shelf, quick: Say) -> None:
    shelf.ask("PATCH", "/settings", {"timing_check": "never"})
    quick(corrected(FITS))
    assert check(shelf, put(shelf))["timing"]["verdict"] == "corrected"


@pytest.mark.parametrize(
    ("name", "content", "error"),
    [
        (f"{NAME}.sv.sup", b"PG" * 500, "picture"),
        (SRT, b"", "empty"),
        (SRT, b"nothing with times\n" * 20, "not_subtitle"),
        (SRT, bytes(range(256)) * 20, "not_subtitle"),
        (SRT, b"x" * 30_000_000, "too_large"),
    ],
)
def test_what_cannot_be_compared(shelf: Shelf, name: str, content: bytes, error: str) -> None:
    done = check(shelf, put(shelf, content, name))
    assert (done["state"], done["error"], done["can_correct"]) == ("failed", error, False)


def test_too_few_lines(shelf: Shelf) -> None:
    done = check(shelf, put(shelf, to_srt(SWEDISH[:20]).encode()))
    assert (done["state"], done["timing"]["too_few_lines"]) == ("done", True)


def edit(shelf: Shelf) -> None:
    file = shelf.folder / SRT
    file.write_bytes(file.read_bytes() + b"\n")


def edit_quietly(shelf: Shelf) -> None:
    """With the same size and time."""
    file = shelf.folder / SRT
    before = file.stat()
    file.write_bytes(file.read_bytes().swapcase())
    os.utime(file, ns=(before.st_atime_ns, before.st_mtime_ns))


def remove(shelf: Shelf) -> None:
    (shelf.folder / SRT).unlink()


def link_elsewhere(shelf: Shelf) -> None:
    file = shelf.folder / SRT
    file.symlink_to(file.rename(shelf.films.with_name("elsewhere.srt")))


def edit_video(shelf: Shelf) -> None:
    with shelf.video.open("ab") as file:
        file.write(b"1")


def forbid(shelf: Shelf) -> None:
    shelf.change_root(allowed_place=None)


def mark_away(shelf: Shelf) -> None:
    shelf.change_root(health=Health.UNAVAILABLE)


def take_folder_away(shelf: Shelf) -> None:
    shelf.films.rename(shelf.films.with_name("away"))


def lead_elsewhere(shelf: Shelf) -> None:
    take_folder_away(shelf)
    shelf.films.symlink_to("away")


def allow_elsewhere(shelf: Shelf) -> None:
    shelf.change_root(allowed_place=b"/elsewhere")


def scan_another_video(shelf: Shelf) -> None:
    change_rows(shelf, MediaFile, version=MediaFile.version + 1)


def miss_video(shelf: Shelf) -> None:
    change_rows(shelf, MediaFile, missing_since=datetime.now(UTC))


def scan_another_subtitle(shelf: Shelf) -> None:
    change_rows(shelf, SubtitleFile, version=SubtitleFile.version + 1)


def miss_subtitle(shelf: Shelf) -> None:
    change_rows(shelf, SubtitleFile, missing_since=datetime.now(UTC))


def move_subtitle(shelf: Shelf) -> None:
    change_rows(shelf, SubtitleFile, raw_path=b"elsewhere.srt")


def change_rows(shelf: Shelf, model: type[MediaFile | SubtitleFile], **values: Any) -> None:
    with sessions_of(shelf.client).begin() as db:
        db.execute(update(model).values(**values))


@pytest.mark.usefixtures("quick")
@pytest.mark.parametrize(
    ("happens", "error"),
    [
        (edit, "subtitle_changed"),
        (remove, "subtitle_changed"),
        (link_elsewhere, "subtitle_changed"),
        (edit_video, "video_changed"),
        (mark_away, "folder_away"),
        (take_folder_away, "folder_away"),
        (forbid, None),
    ],
)
def test_what_changed_before_the_check(
    shelf: Shelf, happens: Callable[[Shelf], None], error: str | None
) -> None:
    id = put(shelf)
    happens(shelf)
    done = check(shelf, id)
    assert (done["state"], done["error"]) == ("failed" if error else "done", error)


@pytest.mark.parametrize(
    ("happens", "error"),
    [
        (edit, "subtitle_changed"),
        (edit_quietly, "subtitle_changed"),
        (remove, "subtitle_changed"),
        (scan_another_subtitle, "subtitle_changed"),
        (miss_subtitle, "subtitle_changed"),
        (scan_another_video, "video_changed"),
        (miss_video, "video_changed"),
        (edit_video, "video_changed"),
        (mark_away, "folder_away"),
        (take_folder_away, "folder_away"),
        (lead_elsewhere, "folder_away"),
        (forbid, None),
    ],
)
def test_what_changed_during_the_check(
    shelf: Shelf, monkeypatch: pytest.MonkeyPatch, happens: Callable[[Shelf], None], error: str | None
) -> None:
    def compare(*_: Any, **__: Any) -> SyncResult:
        happens(shelf)
        return corrected(FITS)

    monkeypatch.setattr(run, "check_timing", compare)
    id = put(shelf)
    ask(shelf, id)
    service_of(shelf.client).downloads.work_off()
    with sessions_of(shelf.client)() as db:
        row = db.scalars(select(TimingCheck)).one()
        assert (row.state, row.error_code) == ("failed" if error else "done", error)
    shelf.get("/timing-checks", file=shelf.file)


@pytest.mark.usefixtures("quick")
def test_a_subtitle_that_grows_is_read_up_to_its_known_size(
    shelf: Shelf, monkeypatch: pytest.MonkeyPatch
) -> None:
    id = put(shelf)
    asked: list[int] = []

    class Growing(BytesIO):
        def read(self, size: int | None = -1, /) -> bytes:
            asked.append(-1 if size is None else size)
            return FITS

    @contextmanager
    def grow(*_: Any) -> Iterator[Growing]:
        yield Growing()

    monkeypatch.setattr(checks_module, "open_seen", grow)
    check(shelf, id)
    assert set(asked) == {len(EARLY) + 1}


@pytest.mark.parametrize(
    ("happens", "error"),
    [
        (edit, "changed_since"),
        (edit_quietly, "changed_since"),
        (remove, "changed_since"),
        (link_elsewhere, "changed_since"),
        (edit_video, "video_changed"),
        (forbid, "not_allowed"),
        (mark_away, "folder_away"),
        (take_folder_away, "folder_away"),
        (lead_elsewhere, "not_allowed"),
    ],
)
def test_nothing_is_corrected_when_something_changed(
    shelf: Shelf, quick: Say, happens: Callable[[Shelf], None], error: str
) -> None:
    quick(corrected(FITS))
    done = check(shelf, put(shelf))
    happens(shelf)
    before = shelf.beside if shelf.folder.exists() else {}
    refuse(shelf, "correct", done["id"], error)
    assert (shelf.beside if shelf.folder.exists() else {}) == before
    assert "subtitle_retimed" not in {kind for kind, _ in shelf.events()}


@pytest.mark.parametrize(
    ("happens", "error"),
    [
        (edit_video, "video_changed"),
        (scan_another_video, "video_changed"),
        (miss_video, "video_changed"),
        (scan_another_subtitle, "changed_since"),
        (miss_subtitle, "changed_since"),
        (move_subtitle, "changed_since"),
        (forbid, "not_allowed"),
        (allow_elsewhere, "not_allowed"),
        (mark_away, "folder_away"),
    ],
)
def test_nothing_is_corrected_after_a_change_just_before(
    shelf: Shelf, quick: Say, monkeypatch: pytest.MonkeyPatch, happens: Callable[[Shelf], None], error: str
) -> None:
    """The file service may have waited for a disk before it began."""
    quick(corrected(FITS))
    done = check(shelf, put(shelf))
    files = service_of(shelf.client).downloads._files
    real = files.replace

    def change_then_replace(*args: Any) -> Any:
        happens(shelf)
        return real(*args)

    monkeypatch.setattr(files, "replace", change_then_replace)
    refuse(shelf, "correct", done["id"], error)
    assert shelf.beside == {SRT: EARLY}
    with sessions_of(shelf.client)() as db:
        assert db.get_one(TimingCheck, done["id"]).state == "done"


def test_after_a_refusal_it_can_be_tried_again(shelf: Shelf, quick: Say) -> None:
    quick(corrected(FITS))
    done = check(shelf, put(shelf))
    kept = shelf.films.with_name("kept.srt")
    (shelf.folder / SRT).rename(kept)
    refuse(shelf, "correct", done["id"], "changed_since")
    kept.rename(shelf.folder / SRT)
    assert change(shelf, "correct", done["id"])["state"] == "corrected"


def remove_original(shelf: Shelf) -> None:
    [kept] = shelf.folder.glob(".submon-*.bak")
    kept.unlink()


@pytest.mark.parametrize(
    ("happens", "error"),
    [
        (edit, "changed_since"),
        (remove, "changed_since"),
        (remove_original, "changed_since"),
        (forbid, "not_allowed"),
        (mark_away, "folder_away"),
    ],
)
def test_undo_leaves_what_changed(
    shelf: Shelf, quick: Say, happens: Callable[[Shelf], None], error: str
) -> None:
    quick(corrected(FITS))
    id = check(shelf, put(shelf))["id"]
    change(shelf, "correct", id)
    happens(shelf)
    before = shelf.beside
    refuse(shelf, "undo", id, error)
    assert shelf.beside == before
    assert checks(shelf)[0]["state"] == "corrected"


@pytest.mark.parametrize(
    ("happens", "error"),
    [(forbid, "not_allowed"), (allow_elsewhere, "not_allowed"), (mark_away, "folder_away")],
)
def test_undo_looks_again_after_it_waited_for_the_disk(
    shelf: Shelf, quick: Say, monkeypatch: pytest.MonkeyPatch, happens: Callable[[Shelf], None], error: str
) -> None:
    quick(corrected(FITS))
    id = check(shelf, put(shelf))["id"]
    change(shelf, "correct", id)
    before = shelf.beside
    real = place_module.health_of

    def look_slowly(*args: Any) -> Any:
        found = real(*args)
        happens(shelf)
        return found

    monkeypatch.setattr(place_module, "health_of", look_slowly)
    refuse(shelf, "undo", id, error)
    assert shelf.beside == before
    with sessions_of(shelf.client)() as db:
        row = db.get_one(TimingCheck, id)
        assert (row.state, row.undoing) == ("corrected", False)


def test_an_undo_that_goes_on_is_told_as_such(
    shelf: Shelf, quick: Say, monkeypatch: pytest.MonkeyPatch
) -> None:
    quick(corrected(FITS))
    id = check(shelf, put(shelf))["id"]
    change(shelf, "correct", id)
    files = service_of(shelf.client).downloads._files
    real = files.undo
    seen = []

    def look_then_undo(*args: Any) -> Any:
        [now] = checks(shelf)
        seen.append((now["state"], now["is_active"], now["can_undo"]))
        return real(*args)

    monkeypatch.setattr(files, "undo", look_then_undo)
    assert not change(shelf, "undo", id)["is_active"]
    assert seen == [("corrected", True, False)]


def test_a_check_is_asked_for_once(shelf: Shelf, quick: Say) -> None:
    quick(corrected(FITS))
    id = put(shelf)
    first = ask(shelf, id)
    assert ask(shelf, id)["id"] == first["id"]
    service_of(shelf.client).downloads.work_off()
    second = check(shelf, id)
    assert second["id"] != first["id"]
    assert [each["id"] for each in checks(shelf)] == [second["id"]]


def test_an_answer_about_another_version_is_not_told(shelf: Shelf, quick: Say) -> None:
    quick(corrected(FITS))
    id = put(shelf)
    check(shelf, id)
    edit(shelf)
    scan(shelf)
    assert checks(shelf) == []
    check(shelf, id)
    with sessions_of(shelf.client).begin() as db:
        db.execute(update(MediaFile).values(version=MediaFile.version + 1))
    assert checks(shelf) == []


@pytest.mark.usefixtures("quick")
def test_only_subtitles_of_this_video(shelf: Shelf) -> None:
    put(shelf)
    with sessions_of(shelf.client).begin() as db:
        root = db.scalars(select(Root.id)).one()
        other = SubtitleFile(root_id=root, raw_path=b"b.srt", path="b.srt", size=1, mtime_ns=1, match="none")
        db.add(other)
        db.flush()
        strange = other.id
    for id in (strange, 999):
        shelf.refused("POST", f"/files/{shelf.file}/timing-checks", {"subtitle_id": id}, 404, "not_found")
    shelf.refused("POST", "/files/999/timing-checks", {"subtitle_id": subtitle(shelf)}, 404, "not_found")
    shelf.refused("GET", "/timing-checks", None, 404, "not_found", file=999)
    for what in ("cancel", "correct", "undo"):
        refuse(shelf, what, 999, "not_found", 404)


def test_one_that_waits_can_be_cancelled(shelf: Shelf, monkeypatch: pytest.MonkeyPatch) -> None:
    id = ask(shelf, put(shelf))["id"]
    monkeypatch.setattr(run, "check_timing", lambda *_, **__: pytest.fail("it was read"))
    assert change(shelf, "cancel", id)["state"] == "cancelled"
    service_of(shelf.client).downloads.work_off()
    assert checks(shelf)[0]["state"] == "cancelled"
    assert change(shelf, "cancel", id)["state"] == "cancelled"


def ask_to_correct(shelf: Shelf, id: int) -> Any:
    body = {"subtitle_id": id, "correct": True}
    return shelf.ask("POST", f"/files/{shelf.file}/timing-checks", body, status=202)


def work(shelf: Shelf) -> Any:
    """Gives the newest check."""
    service_of(shelf.client).downloads.work_off()
    return checks(shelf)[0]


def retimed(shelf: Shelf) -> list[str | None]:
    """By whom."""
    with sessions_of(shelf.client)() as db:
        return list(db.scalars(select(Event.actor).where(Event.kind == "subtitle_retimed")))


def test_a_confirmed_correction_is_made_when_that_was_asked_for(shelf: Shelf, quick: Say) -> None:
    quick(corrected(FITS))
    id = put(shelf)
    assert ask_to_correct(shelf, id)["state"] == "waiting"
    done = work(shelf)
    assert (done["state"], done["can_undo"]) == ("corrected", True)
    assert visible(shelf) == {SRT: FITS}
    assert retimed(shelf) == [Actor.OWNER]
    change(shelf, "undo", done["id"])
    assert shelf.beside == {SRT: EARLY}


def share(shelf: Shelf, id: int) -> int:
    """Gives the other video."""
    with sessions_of(shelf.client).begin() as db:
        film = db.get_one(MediaFile, shelf.file)
        its = "root_id", "size", "mtime_ns", "identity", "probe_state", "tracks_version", "version"
        other = MediaFile(**{name: getattr(film, name) for name in its}, raw_path=b"other.mkv")
        db.add(other)
        db.flush()
        db.add(SubtitleVideo(subtitle_file_id=id, media_file_id=other.id))
        return other.id


def test_only_a_confirmed_correction_is_made(shelf: Shelf, quick: Say) -> None:
    id = put(shelf)
    for said, can_correct in ((likely(FITS), True), (UNSURE, False), (IN_SYNC, False)):
        quick(said)
        ask_to_correct(shelf, id)
        done = work(shelf)
        assert (done["state"], done["can_correct"]) == ("done", can_correct)
        assert shelf.beside == {SRT: EARLY}


def test_a_subtitle_of_two_videos_is_only_checked(shelf: Shelf, quick: Say) -> None:
    quick(corrected(FITS))
    id = put(shelf)
    share(shelf, id)
    ask_to_correct(shelf, id)
    done = work(shelf)
    assert (done["state"], done["can_correct"]) == ("done", True)
    assert shelf.beside == {SRT: EARLY}


def test_a_subtitle_that_goes_to_another_video_meanwhile_is_not_corrected(
    shelf: Shelf, quick: Say, monkeypatch: pytest.MonkeyPatch
) -> None:
    id = put(shelf)

    def hand_over(*_: Any, **__: Any) -> SyncResult:
        other = share(shelf, id)
        with sessions_of(shelf.client).begin() as db:
            db.execute(delete(SubtitleVideo).where(SubtitleVideo.media_file_id != other))
        return corrected(FITS)

    monkeypatch.setattr(run, "check_timing", hand_over)
    ask_to_correct(shelf, id)
    service_of(shelf.client).downloads.work_off()
    assert shelf.beside == {SRT: EARLY}


def test_where_submon_may_not_save_it_is_only_checked(shelf: Shelf, quick: Say) -> None:
    quick(corrected(FITS))
    id = put(shelf)
    forbid(shelf)
    ask_to_correct(shelf, id)
    assert work(shelf)["state"] == "done"
    assert shelf.beside == {SRT: EARLY}


@pytest.mark.parametrize("first", [ask, ask_to_correct])
def test_a_correction_that_is_asked_for_twice_is_made_once(
    shelf: Shelf, quick: Say, first: Callable[[Shelf, int], Any]
) -> None:
    quick(corrected(FITS))
    id = put(shelf)
    asked = first(shelf, id)["id"]
    assert ask_to_correct(shelf, id)["id"] == asked
    assert work(shelf)["state"] == "corrected"
    assert [each["id"] for each in checks(shelf)] == [asked]
    assert len(retimed(shelf)) == 1


def test_a_check_of_submon_that_the_owner_takes_over_does_not_wait_behind(shelf: Shelf, quick: Say) -> None:
    quick(corrected(FITS))
    id = put(shelf)
    downloads = service_of(shelf.client).downloads
    downloads.checks.request(shelf.file, id, automatic=True)
    ask_to_correct(shelf, id)
    assert downloads.checks.step()
    assert checks(shelf)[0]["state"] == "corrected"
    assert retimed(shelf) == [Actor.OWNER]


def test_a_cancelled_check_corrects_nothing(shelf: Shelf, quick: Say) -> None:
    quick(corrected(FITS))
    id = put(shelf)
    change(shelf, "cancel", ask_to_correct(shelf, id)["id"])
    assert work(shelf)["state"] == "cancelled"
    # The wish does not pass on to the next one.
    assert check(shelf, id)["state"] == "done"
    assert shelf.beside == {SRT: EARLY}


def test_one_that_was_corrected_before_is_corrected_again(shelf: Shelf, quick: Say) -> None:
    quick(corrected(FITS))
    id = put(shelf)
    ask_to_correct(shelf, id)
    work(shelf)
    off_again = to_srt(shift(SWEDISH, 5)).encode()
    (shelf.folder / SRT).write_bytes(off_again)
    scan(shelf)
    ask_to_correct(shelf, id)
    done = work(shelf)
    assert done["state"] == "corrected"
    assert visible(shelf) == {SRT: FITS}
    change(shelf, "undo", done["id"])
    assert visible(shelf) == {SRT: off_again}


def test_an_error_while_it_corrects_leaves_the_offer(
    shelf: Shelf, quick: Say, monkeypatch: pytest.MonkeyPatch
) -> None:
    quick(corrected(FITS))
    id = put(shelf)

    def fail(*_: Any) -> None:
        raise RuntimeError

    monkeypatch.setattr(service_of(shelf.client).downloads._files, "replace", fail)
    ask_to_correct(shelf, id)
    done = work(shelf)
    assert (done["state"], done["error"], done["can_correct"]) == ("done", None, True)


def replacing(shelf: Shelf, monkeypatch: pytest.MonkeyPatch, first: Callable[[], None]) -> None:
    files = service_of(shelf.client).downloads._files
    replace = files.replace

    def replaced(*args: Any, **more: Any) -> Any:
        first()
        return replace(*args, **more)

    monkeypatch.setattr(files, "replace", replaced)


def test_a_check_goes_on_until_its_correction_is_made(
    shelf: Shelf, quick: Say, monkeypatch: pytest.MonkeyPatch
) -> None:
    quick(corrected(FITS))
    id = put(shelf)
    seen: list[Any] = []
    replacing(shelf, monkeypatch, lambda: seen.extend(checks(shelf)))
    ask_to_correct(shelf, id)
    done = work(shelf)
    told = [(each["state"], each["is_active"], each["can_correct"]) for each in (*seen, done)]
    assert told == [("done", True, False), ("corrected", False, False)]


def test_a_busy_database_only_delays_the_correction(
    shelf: Shelf, quick: Say, monkeypatch: pytest.MonkeyPatch
) -> None:
    quick(corrected(FITS))
    id = put(shelf)
    problems = [OperationalError("x", {}, Exception("database is locked"))]

    def fail_once() -> None:
        if problems:
            raise problems.pop()

    replacing(shelf, monkeypatch, fail_once)
    ask_to_correct(shelf, id)
    asked = checks(shelf)[0]["id"]
    with pytest.raises(OperationalError):
        work(shelf)
    # It still goes on, so it is not asked for anew.
    assert ask(shelf, id)["id"] == asked
    assert work(shelf)["state"] == "corrected"


def test_a_wish_that_could_not_be_stored_is_not_followed(shelf: Shelf, quick: Say) -> None:
    quick(corrected(FITS))
    id = put(shelf)
    ask(shelf, id)

    def fail(_: Any) -> None:
        raise OperationalError("x", {}, Exception("disk is full"))

    sessions = sessions_of(shelf.client)
    event.listen(sessions, "before_commit", fail)
    try:
        with pytest.raises(OperationalError):
            service_of(shelf.client).downloads.checks.request(shelf.file, id, correct=True)
    finally:
        event.remove(sessions, "before_commit", fail)
    assert work(shelf)["state"] == "done"
    assert shelf.beside == {SRT: EARLY}


@pytest.fixture
def held(monkeypatch: pytest.MonkeyPatch) -> threading.Event:
    """A check that takes until it is cancelled. Set once it has begun."""
    begun = threading.Event()

    def wait(*_: Any, cancel: threading.Event, **__: Any) -> SyncResult:
        begun.set()
        assert cancel.wait(20)
        raise Cancelled

    monkeypatch.setattr(run, "check_timing", wait)
    return begun


def test_one_that_runs_can_be_cancelled_and_the_next_goes_on(
    shelf: Shelf, held: threading.Event, monkeypatch: pytest.MonkeyPatch
) -> None:
    id = put(shelf)
    downloads = service_of(shelf.client).downloads
    downloads.start()
    try:
        first = ask(shelf, id)["id"]
        assert held.wait(20)
        assert checks(shelf)[0]["state"] == "checking"
        monkeypatch.setattr(run, "check_timing", lambda *_, **__: IN_SYNC)
        assert change(shelf, "cancel", first)["state"] == "cancelled"
        ask(shelf, id)
        for _ in range(400):
            if checks(shelf)[0]["state"] == "done":
                break
            threading.Event().wait(0.05)
        assert checks(shelf)[0]["state"] == "done"
    finally:
        downloads.stop(20)


def test_stopping_ends_a_check_and_a_new_start_says_so(shelf: Shelf, held: threading.Event) -> None:
    id = put(shelf)
    downloads = service_of(shelf.client).downloads
    downloads.start()
    ask(shelf, id)
    assert held.wait(20)
    downloads.stop(20)
    assert not downloads._thread.is_alive()
    with sessions_of(shelf.client)() as db:
        assert db.scalars(select(TimingCheck.state)).one() == "checking"
    downloads.checks._cancels.clear()
    downloads.recover()
    [ended] = checks(shelf)
    assert (ended["state"], ended["error"]) == ("failed", "interrupted")


def test_recovery_leaves_what_was_just_asked_for(shelf: Shelf, quick: Say) -> None:
    quick(IN_SYNC)
    ask(shelf, put(shelf))
    downloads = service_of(shelf.client).downloads
    downloads.recover()
    downloads.work_off()
    assert checks(shelf)[0]["state"] == "done"


def test_an_unexpected_error_ends_only_this_check(
    shelf: Shelf, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def fail(video: Path, *_: Any, **__: Any) -> SyncResult:
        raise RuntimeError(str(video))

    monkeypatch.setattr(run, "check_timing", fail)
    done = check(shelf, put(shelf))
    assert (done["state"], done["error"]) == ("failed", "unexpected")
    assert "RuntimeError" in caplog.text


def test_a_removed_folder_ends_its_checks(shelf: Shelf, quick: Say) -> None:
    quick(IN_SYNC)
    ask(shelf, put(shelf))
    with sessions_of(shelf.client).begin() as db:
        db.delete(db.scalars(select(Root)).one())
    service_of(shelf.client).downloads.work_off()
    with sessions_of(shelf.client)() as db:
        assert db.scalars(select(TimingCheck)).all() == []


def test_one_change_at_a_time(shelf: Shelf, quick: Say, monkeypatch: pytest.MonkeyPatch) -> None:
    quick(corrected(FITS))
    id = check(shelf, put(shelf))["id"]
    downloads = service_of(shelf.client).downloads
    real = downloads._files.replace
    seen = []

    def meanwhile(*args: Any) -> Any:
        refuse(shelf, "correct", id, "in_progress")
        refuse(shelf, "undo", id, "in_progress")
        problem = real(*args)
        downloads.work_off()
        seen.append(checks(shelf)[0]["state"])
        return problem

    monkeypatch.setattr(downloads._files, "replace", meanwhile)
    assert change(shelf, "correct", id)["state"] == "corrected"
    assert seen == ["correcting"]
    assert [kind for kind, _ in shelf.events()].count("subtitle_retimed") == 1


@pytest.mark.parametrize("outcome", ["saved", "undone", "given_up"])
def test_a_correction_that_was_held_up_is_noted_later(
    shelf: Shelf, quick: Say, monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    quick(corrected(FITS))
    id = check(shelf, put(shelf))["id"]
    downloads = service_of(shelf.client).downloads
    with monkeypatch.context() as patch:

        def replace(*args: Any) -> str:
            args[-1]("0" * 32)
            return "folder_not_writable"

        patch.setattr(downloads._files, "replace", replace)
        patch.setattr(downloads._files, "outcome", lambda *_: "open")
        refuse(shelf, "correct", id, "folder_not_writable")
        downloads.work_off()
        [now] = checks(shelf)
        assert (now["state"], now["is_active"]) == ("correcting", True)
        assert ask(shelf, now["subtitle_id"])["id"] == id
    monkeypatch.setattr(downloads._files, "outcome", lambda *_: outcome)
    downloads.work_off()
    [now] = checks(shelf)
    expected = {
        "saved": ("corrected", None),
        "undone": ("done", None),
        "given_up": ("failed", "unfinished_changes"),
    }
    assert (now["state"], now["error"]) == expected[outcome]


def cut_off(shelf: Shelf, monkeypatch: pytest.MonkeyPatch, id: int) -> None:
    """The owner gives up a correction that was interrupted."""
    files = service_of(shelf.client).downloads._files

    def replace(*args: Any) -> str:
        args[-1]("0" * 32)
        return "unfinished_changes"

    with monkeypatch.context() as patch:
        patch.setattr(files, "replace", replace)
        patch.setattr(files, "outcome", lambda *_: "given_up")
        refuse(shelf, "correct", id, "unfinished_changes")


@pytest.mark.parametrize("last", ["correct", "undo"])
def test_a_correction_that_was_cut_off_is_told_until_the_next_one_ends_well(
    shelf: Shelf, quick: Say, monkeypatch: pytest.MonkeyPatch, last: str
) -> None:
    quick(corrected(FITS))
    id = put(shelf)
    if last == "undo":
        earlier = check(shelf, id)["id"]
        change(shelf, "correct", earlier)
    lost = check(shelf, id)["id"]
    cut_off(shelf, monkeypatch, lost)

    def is_told() -> bool:
        errors = {each["id"]: each["error"] for each in checks(shelf)}
        return errors.get(lost) == "unfinished_changes"

    assert is_told()
    scan_another_video(shelf)
    scan_another_subtitle(shelf)
    miss_subtitle(shelf)
    assert is_told()
    change_rows(shelf, SubtitleFile, missing_since=None)
    newer = check(shelf, id)
    assert newer["state"] == "done"
    assert is_told()
    change(shelf, last, newer["id"] if last == "correct" else earlier)
    assert not is_told()
    ask(shelf, id)
    assert not is_told()


def test_an_undo_that_was_held_up_is_noted_later(
    shelf: Shelf, quick: Say, monkeypatch: pytest.MonkeyPatch
) -> None:
    quick(corrected(FITS))
    id = check(shelf, put(shelf))["id"]
    change(shelf, "correct", id)
    downloads = service_of(shelf.client).downloads
    with monkeypatch.context() as patch:
        patch.setattr(downloads._files, "undo", lambda *_: "unfinished_changes")
        patch.setattr(downloads._files, "outcome", lambda *_: "open")
        refuse(shelf, "undo", id, "unfinished_changes")
        downloads.work_off()
    assert checks(shelf)[0]["state"] == "corrected"
    with sessions_of(shelf.client)() as db:
        operation = db.get_one(TimingCheck, id).operation_id or ""
    assert downloads._files.undo(1, shelf.films, shelf.films.resolve(), operation) is None
    downloads.work_off()
    assert checks(shelf)[0]["state"] == "undone"


def test_a_download_can_be_undone_once_its_correction_is(shelf: Shelf, quick: Say) -> None:
    shelf.site.content = EARLY
    download = shelf.fetch()
    shelf.settle()
    quick(corrected(FITS))
    id = check(shelf, subtitle(shelf))["id"]
    change(shelf, "correct", id)
    shelf.refused("POST", f"/downloads/{download['id']}/undo", None, 409, "changed_since")
    change(shelf, "undo", id)
    assert shelf.ask("POST", f"/downloads/{download['id']}/undo")["state"] == "undone"
    assert shelf.beside == {}


def test_a_download_comes_before_a_check(shelf: Shelf, monkeypatch: pytest.MonkeyPatch) -> None:
    order = []

    def note(video: Path, content: bytes, *_: Any, **__: Any) -> SyncResult:
        order.append("check" if content == to_srt(TRUTH).encode() else "download")
        return IN_SYNC

    monkeypatch.setattr(run, "check_timing", note)
    ask(shelf, put(shelf, to_srt(TRUTH).encode(), f"{NAME}.en.srt"))
    shelf.request()
    service_of(shelf.client).downloads.work_off()
    assert order == ["download", "check"]


def is_older(shelf: Shelf, name: str = SRT) -> bool:
    # Not through the shelf, which takes the path of the folder in an answer for a mistake.
    [file] = shelf.client.get("/api/v1/titles/1").json()["files"]
    [each] = [each for each in file["subtitles"] if each["path"].endswith(name)]
    return bool(each["older_than_video"])


def test_a_subtitle_that_is_older_than_its_video(shelf: Shelf) -> None:
    id = put(shelf)
    assert not is_older(shelf)
    later(shelf.video)
    scan(shelf)
    assert is_older(shelf)
    scan(shelf)
    assert is_older(shelf)
    check(shelf, id)
    assert not is_older(shelf)
    later(shelf.video)
    scan(shelf)
    assert is_older(shelf)
    put(shelf, FITS)
    assert not is_older(shelf)


def test_a_video_that_is_replaced_together_with_its_subtitle(shelf: Shelf) -> None:
    put(shelf)
    content = shelf.video.read_bytes()
    (shelf.films / "Other").mkdir()
    shelf.video.rename(shelf.films / "Other/Other.mkv")
    (shelf.folder / SRT).unlink()
    scan(shelf)
    shelf.video.write_bytes(content)
    later(shelf.video, 100)
    put(shelf, FITS)
    assert not is_older(shelf)


def test_a_new_video_is_no_reason_to_doubt_a_subtitle_that_waited_for_it(shelf: Shelf) -> None:
    later(shelf.video)
    put(shelf)
    assert not is_older(shelf)
