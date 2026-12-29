"""Subtitles that another program put beside a new video: changed only when that is confirmed."""

from collections.abc import Callable
from typing import Any

import pytest
from sqlalchemy import select, update

from api import service_of, sessions_of
from gen.subtitles import to_ass, to_srt
from gen.timing import shift
from shelf import IN_SYNC, NAME, SWEDISH, UNSURE, Shelf, candidate
from submon.db.models import (
    Actor,
    DownloadState,
    Event,
    SubtitleFile,
    TimingCheck,
    Track,
    TrackKind,
)
from submon.downloads import run
from submon.library.sidecars import mark_changed
from submon.profiles.coverage import refresh
from submon.sync.service import ReferenceKind, Suggestion, SyncResult, Verdict
from test_automatic import NOTHING_TO_COMPARE, arrived, item, later, on, say, states, wants, work
from test_timing_checks import EARLY, FITS, corrected, put, scan, visible

__all__ = ["on", "say"]

SRT = f"{NAME}.sv.srt"
GOOD = to_srt(shift(SWEDISH, 0.01)).encode()

type Say = Callable[[SyncResult], None]


@pytest.fixture
def judge(monkeypatch: pytest.MonkeyPatch) -> dict[bytes, SyncResult]:
    """What each text is said to be, and that all others are in sync."""
    said: dict[bytes, SyncResult] = {}
    monkeypatch.setattr(run, "check_timing", lambda _, content, *__, **___: said.get(content, IN_SYNC))
    return said


@pytest.fixture(autouse=True)
def good(shelf: Shelf) -> None:
    shelf.site.content = GOOD


def begin(shelf: Shelf, content: bytes = EARLY, name: str = SRT) -> None:
    put(shelf, content, name)
    arrived(shelf, 16)
    work(shelf)


def test_a_right_one_is_left_alone(shelf: Shelf, judge: Any) -> None:
    begin(shelf, FITS)
    assert visible(shelf) == {SRT: FITS}
    assert shelf.site.asked == []
    with sessions_of(shelf.client)() as db:
        assert len(db.scalars(select(TimingCheck)).all()) == 1
    later(shelf, 48)
    with sessions_of(shelf.client)() as db:
        assert len(db.scalars(select(TimingCheck)).all()) == 1


def test_a_confirmed_correction_is_made_and_can_be_undone(shelf: Shelf, judge: Any) -> None:
    judge[EARLY] = corrected(FITS)
    begin(shelf)
    assert visible(shelf)[SRT] != EARLY
    assert shelf.site.asked == []
    with sessions_of(shelf.client)() as db:
        event = db.scalars(select(Event).where(Event.kind == "subtitle_retimed")).one()
        assert event.actor is Actor.SCHEDULE
        id = db.scalars(select(TimingCheck.id)).one()
    shelf.ask("POST", f"/timing-checks/{id}/undo")
    assert visible(shelf) == {SRT: EARLY}
    scan(shelf)
    service_of(shelf.client).downloads.automatic._corrections_not_before.clear()
    later(shelf, 48)
    assert visible(shelf) == {SRT: EARLY}
    assert shelf.site.asked == []


def test_one_that_is_not_confirmed_is_replaced(shelf: Shelf, judge: Any) -> None:
    judge[EARLY] = UNSURE
    begin(shelf)
    assert visible(shelf) == {SRT: GOOD}
    with sessions_of(shelf.client)() as db:
        event = db.scalars(select(Event).where(Event.kind == "subtitle_saved")).one()
        assert event.actor is Actor.SCHEDULE
    download = shelf.get("/downloads", file=shelf.file)["items"][0]
    shelf.ask("POST", f"/downloads/{download['id']}/undo")
    assert visible(shelf) == {SRT: EARLY}
    with sessions_of(shelf.client)() as db:
        back = db.scalars(select(SubtitleFile).where(SubtitleFile.missing_since.is_(None))).one()
        assert back.size == len(EARLY)
    shelf.settle()
    later(shelf, 48)
    assert visible(shelf) == {SRT: EARLY}
    assert shelf.site.fetched == ["11"]


def test_it_stays_when_nothing_better_is_confirmed(shelf: Shelf, judge: Any) -> None:
    judge[EARLY] = judge[GOOD] = UNSURE
    begin(shelf)
    later(shelf, 25)
    assert visible(shelf) == {SRT: EARLY}
    assert shelf.site.fetched == ["11"]
    assert states(shelf) == [DownloadState.REFUSED]
    assert item(shelf).tries == 2


def test_a_likely_correction_is_not_made(shelf: Shelf, judge: Any) -> None:
    judge[EARLY] = SyncResult(
        *(Verdict.REFUSED, ReferenceKind.AUDIO, "too weak", 0.4), suggestion=Suggestion(3.0, 1.0, FITS)
    )
    shelf.site.candidates = []
    begin(shelf)
    assert visible(shelf) == {SRT: EARLY}


def test_another_kind_of_file_stays_beside_the_new_one(shelf: Shelf, judge: Any) -> None:
    old = to_ass(shift(SWEDISH, -3)).encode()
    judge[old] = UNSURE
    begin(shelf, old, f"{NAME}.sv.ass")
    assert visible(shelf) == {f"{NAME}.sv.ass": old, SRT: GOOD}


def test_nothing_to_compare_with_fetches_nothing(shelf: Shelf, judge: Any) -> None:
    judge[EARLY] = NOTHING_TO_COMPARE
    begin(shelf)
    assert (visible(shelf), shelf.site.asked) == ({SRT: EARLY}, [])


def test_one_built_into_the_video_is_enough(shelf: Shelf, judge: Any) -> None:
    judge[EARLY] = UNSURE
    put(shelf)
    with sessions_of(shelf.client).begin() as db:
        text = update(Track).where(Track.kind == TrackKind.SUBTITLE)
        db.execute(text.values(language="sv", tag="swe"))
        mark_changed(db, {shelf.file})
        refresh(db)
    arrived(shelf, 16)
    work(shelf)
    assert (visible(shelf), shelf.site.asked) == ({SRT: EARLY}, [])


def test_one_that_comes_while_the_gap_waits_is_judged(shelf: Shelf, judge: Any) -> None:
    shelf.site.candidates = []
    work(shelf)
    judge[EARLY] = corrected(FITS)
    put(shelf)
    later(shelf, 2)
    assert visible(shelf)[SRT] not in (EARLY, GOOD)
    assert shelf.site.fetched == []


def test_what_another_program_changes_back_is_left_alone(shelf: Shelf, judge: Any) -> None:
    judge[EARLY] = corrected(FITS)
    begin(shelf)
    again = EARLY + b"\n"
    judge[again] = corrected(FITS)
    put(shelf, again)
    service_of(shelf.client).downloads.automatic._subtitles_not_before.clear()
    later(shelf, 48)
    assert visible(shelf) == {SRT: again}


def test_one_that_the_owner_got_is_not_judged(shelf: Shelf, judge: Any) -> None:
    judge[GOOD] = corrected(FITS)
    shelf.site.content = FITS
    shelf.fetch()
    shelf.settle()
    arrived(shelf, 16)
    work(shelf)
    with sessions_of(shelf.client)() as db:
        assert db.scalars(select(TimingCheck)).all() == []


def test_bytes_that_changed_since_are_not_replaced(
    shelf: Shelf, judge: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    judge[EARLY] = UNSURE
    other = FITS + b"\nnew"
    fetch = shelf.site.fetch

    def changed(found: Any, *, timeout: float) -> bytes:
        (shelf.folder / SRT).write_bytes(other)
        return fetch(found, timeout=timeout)

    monkeypatch.setattr(shelf.site, "fetch", changed)
    begin(shelf)
    assert visible(shelf) == {SRT: other}


@pytest.mark.parametrize("count", [1, 2])
def test_one_of_several_is_not_touched(shelf: Shelf, judge: Any, count: int) -> None:
    judge[EARLY] = UNSURE
    if count == 2:
        put(shelf, FITS, f"{NAME}.sv.sdh.srt")
    begin(shelf)
    assert (visible(shelf)[SRT] == EARLY) is (count == 2)


def test_a_replacement_that_never_began(shelf: Shelf, judge: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    judge[EARLY] = UNSURE
    files = service_of(shelf.client).downloads._files
    real, calls = files.replace, list[object]()

    def cut(*args: Any) -> Any:
        calls.append(args)
        if len(calls) == 1:
            args[-1]("00000000-lost")
            return "folder_not_writable"
        return real(*args)

    monkeypatch.setattr(files, "replace", cut)
    begin(shelf)
    assert visible(shelf) == {SRT: EARLY}
    later(shelf, 2)
    assert visible(shelf) == {SRT: GOOD}


def test_killed_right_after_the_replacement(
    shelf: Shelf, judge: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    judge[EARLY] = UNSURE
    downloads = service_of(shelf.client).downloads
    real = downloads._files.replace

    def killed(*args: Any) -> Any:
        real(*args)
        raise KeyboardInterrupt

    with monkeypatch.context() as once:
        once.setattr(downloads._files, "replace", killed)
        with pytest.raises(KeyboardInterrupt):
            begin(shelf)
    assert states(shelf) == [DownloadState.SAVING]
    downloads.recover()
    work(shelf)
    assert (states(shelf), visible(shelf)) == ([DownloadState.SAVED], {SRT: GOOD})
    id = shelf.get("/downloads", file=shelf.file)["items"][0]["id"]
    shelf.ask("POST", f"/downloads/{id}/undo")
    assert visible(shelf) == {SRT: EARLY}


def test_the_profile_that_wants_it_no_more(shelf: Shelf, judge: Any) -> None:
    judge[EARLY] = UNSURE
    put(shelf)
    wants(shelf, "es")
    shelf.site.candidates = [candidate("11")]
    arrived(shelf, 16)
    work(shelf)
    assert visible(shelf) == {SRT: EARLY}
