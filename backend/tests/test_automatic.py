"""Subtitles for new videos without a click: when SubMon begins, tries again, asks and stops."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import insert, select, update

from api import service_of, sessions_of
from gen.subtitles import to_srt
from shelf import IN_SYNC, NAME, SWEDISH, UNSURE, Shelf, candidate
from submon.db.models import (
    Actor,
    Batch,
    BatchItem,
    Download,
    DownloadState,
    Event,
    Health,
    Identity,
    ItemState,
    MediaFile,
    MediaTitle,
    ProbeState,
    Profile,
    Root,
    Scan,
    ScanState,
)
from submon.downloads import automatic
from submon.downloads.standing import next_try
from submon.library.scan import run_scan
from submon.profiles.coverage import refresh, save_policy
from submon.profiles.model import Policy, Rule
from submon.providers.base import FailureKind, ProviderFailure, Quota
from submon.sync.service import SyncResult, Verdict
from submon.worker.schedule import change_settings

NOTHING_TO_COMPARE = SyncResult(Verdict.REFUSED, None, "nothing to compare with")
SAVED = f"{NAME}.sv.srt"


@pytest.fixture(autouse=True)
def say(quick: Any) -> Any:
    return quick


@pytest.fixture(autouse=True)
def on(shelf: Shelf) -> None:
    """Switched on an hour ago. The film came 16 minutes ago and lacks only Swedish."""
    now = datetime.now(UTC)
    shelf.change_root(automatic_since=now - timedelta(hours=1))
    wants(shelf, "sv")
    arrived(shelf, 16)


def wants(shelf: Shelf, *languages: str) -> None:
    with sessions_of(shelf.client).begin() as db:
        profile = db.scalars(select(Profile)).one()
        rules = tuple(Rule(language, (language,)) for language in languages)
        save_policy(db, profile.id, Policy(rules), version=profile.version)
        refresh(db)


def arrived(shelf: Shelf, minutes: float) -> None:
    then = datetime.now(UTC) - timedelta(minutes=minutes)
    with sessions_of(shelf.client).begin() as db:
        db.execute(update(MediaFile).values(version_changed_at=then))


def work(shelf: Shelf) -> None:
    downloads = service_of(shelf.client).downloads
    for _ in range(3):
        downloads.work_off()
        shelf.settle()


def later(shelf: Shelf, hours: float) -> None:
    """As if all that SubMon did was so much longer ago."""
    by = timedelta(hours=hours)
    with sessions_of(shelf.client).begin() as db:
        for item in db.scalars(select(BatchItem)):
            item.retry_at = item.retry_at and item.retry_at - by
            item.first_try = item.first_try and item.first_try - by
        for batch in db.scalars(select(Batch)):
            batch.retry_at = batch.retry_at and batch.retry_at - by
    accounts = service_of(shelf.client).accounts
    accounts._pauses.clear()
    accounts._left = None
    work(shelf)


def offer(shelf: Shelf, *ids: str) -> None:
    shelf.site.candidates = [candidate(id) for id in ids]


def item(shelf: Shelf) -> BatchItem:
    with sessions_of(shelf.client)() as db:
        return db.scalars(select(BatchItem)).one()


def states(shelf: Shelf) -> list[DownloadState]:
    with sessions_of(shelf.client)() as db:
        return list(db.scalars(select(Download.state).order_by(Download.id)))


def scan(shelf: Shelf) -> None:
    with sessions_of(shelf.client)() as db:
        queued = db.scalars(select(Scan.id).where(Scan.state == ScanState.QUEUED)).all()
    for id in queued:
        run_scan(sessions_of(shelf.client), id, stop=lambda: False)
    shelf.settle()


def replace_video(shelf: Shelf) -> None:
    with shelf.video.open("ab") as file:
        file.write(b"\0" * 100)


def test_a_new_film_gets_what_it_lacks(shelf: Shelf) -> None:
    arrived(shelf, 14)
    work(shelf)
    assert (shelf.beside, shelf.site.asked) == ({}, [])
    arrived(shelf, 15.1)
    work(shelf)
    assert set(shelf.beside) == {SAVED}
    with sessions_of(shelf.client)() as db:
        event = db.scalars(select(Event).where(Event.kind == "subtitle_saved")).one()
        assert (event.actor, event.detail["language"]) == (Actor.SCHEDULE, "sv")


@pytest.mark.parametrize(
    "change",
    [
        {"automatic_since": None},
        {"automatic_since": datetime(2100, 1, 1, tzinfo=UTC)},
        {"allowed_place": None},
        {"health": Health.UNAVAILABLE},
    ],
)
def test_what_is_left_alone(shelf: Shelf, change: dict[str, Any]) -> None:
    shelf.change_root(**change)
    work(shelf)
    assert (shelf.beside, shelf.site.asked) == ({}, [])


def test_nothing_begins_while_paused(shelf: Shelf) -> None:
    with sessions_of(shelf.client).begin() as db:
        change_settings(db, {"paused": True})
    work(shelf)
    assert shelf.site.asked == []


@pytest.mark.parametrize("unread", [{"identity": Identity.PENDING}, {"probe_state": ProbeState.PENDING}])
def test_a_video_that_is_not_read_yet(shelf: Shelf, unread: dict[str, Any]) -> None:
    with sessions_of(shelf.client).begin() as db:
        db.execute(update(MediaFile).values(**unread))
    service_of(shelf.client).downloads.work_off()
    assert shelf.site.asked == []


def test_a_file_that_still_grows_is_waited_for(shelf: Shelf) -> None:
    replace_video(shelf)
    work(shelf)
    assert shelf.site.asked == []
    scan(shelf)
    downloads = service_of(shelf.client).downloads
    downloads.automatic._not_before.clear()
    work(shelf)
    assert shelf.site.asked == []
    arrived(shelf, 16)
    work(shelf)
    assert set(shelf.beside) == {SAVED}


def test_it_tries_again_less_often() -> None:
    first = datetime(2026, 6, 1, tzinfo=UTC)

    def wait(tries: int, days: float) -> timedelta | None:
        now = first + timedelta(days=days)
        again = next_try(first, tries, now)
        return again and again - now

    assert [wait(tries, 0) for tries in (1, 2, 3)] == [timedelta(hours=n) for n in (1, 3, 8)]
    assert (wait(4, 0.5), wait(16, 13.9)) == (timedelta(days=1), timedelta(days=1))
    assert (wait(17, 14), wait(27, 89)) == (timedelta(days=7), timedelta(days=7))
    assert wait(28, 90) is None


def test_none_yet_and_one_later(shelf: Shelf) -> None:
    offer(shelf)
    work(shelf)
    assert (item(shelf).state, item(shelf).tries) == (ItemState.WAITING, 1)
    assert len(shelf.site.asked) == 1
    work(shelf)
    assert len(shelf.site.asked) == 1
    offer(shelf, "new")
    later(shelf, 1.1)
    assert set(shelf.beside) == {SAVED}


def test_five_in_the_first_day_then_one_a_try_and_none_twice(shelf: Shelf, say: Any) -> None:
    say(UNSURE)
    offer(shelf, *"abcdefgh")
    work(shelf)
    assert shelf.site.fetched == list("abcde")
    later(shelf, 2)
    assert shelf.site.fetched == list("abcde")
    later(shelf, 24)
    assert shelf.site.fetched == list("abcdef")
    later(shelf, 24)
    assert shelf.site.fetched == list("abcdefg")


def test_it_asks_only_after_a_day_and_goes_on(shelf: Shelf, say: Any) -> None:
    say(UNSURE)
    offer(shelf, "a")
    work(shelf)
    assert DownloadState.ASKING not in states(shelf)
    later(shelf, 25)
    assert states(shelf) == [DownloadState.ASKING]
    assert item(shelf).state is ItemState.WAITING
    say(IN_SYNC)
    offer(shelf, "a", "b")
    later(shelf, 25)
    assert states(shelf) == [DownloadState.REFUSED, DownloadState.SAVED]
    assert set(shelf.beside) == {SAVED}


@pytest.mark.parametrize("answer", ["save", "discard"])
def test_what_the_owner_answers(shelf: Shelf, say: Any, answer: str) -> None:
    say(UNSURE)
    offer(shelf, "a")
    work(shelf)
    later(shelf, 25)
    with sessions_of(shelf.client)() as db:
        id = db.scalars(select(Download.id)).one()
    shelf.answer(id, answer)
    shelf.settle()
    say(IN_SYNC)
    offer(shelf, "a", "b")
    later(shelf, 25)
    assert shelf.site.fetched == (["a"] if answer == "save" else ["a", "b"])
    assert set(shelf.beside) == {SAVED}


def test_a_video_that_nothing_can_be_compared_with(shelf: Shelf, say: Any) -> None:
    say(NOTHING_TO_COMPARE)
    offer(shelf, *"abc")
    work(shelf)
    later(shelf, 2)
    assert shelf.site.fetched == ["a"]
    later(shelf, 25)
    assert (shelf.site.fetched, states(shelf)) == (["a"], [DownloadState.ASKING])


def test_a_replaced_video_begins_anew(shelf: Shelf, say: Any) -> None:
    say(UNSURE)
    offer(shelf, "a")
    work(shelf)
    later(shelf, 25)
    replace_video(shelf)
    with sessions_of(shelf.client).begin() as db:
        automatic.scan_beside(db, 1, Path(f"{NAME}/{NAME}.mkv"))  # type: ignore[arg-type]
    scan(shelf)
    work(shelf)
    assert states(shelf) == [DownloadState.REFUSED]
    say(IN_SYNC)
    arrived(shelf, 16)
    work(shelf)
    assert shelf.site.fetched == ["a", "a"]
    assert (set(shelf.beside), item(shelf).tries) == ({SAVED}, 0)


def test_what_was_undone_is_not_got_again(shelf: Shelf) -> None:
    offer(shelf, "a", "b")
    work(shelf)
    with sessions_of(shelf.client)() as db:
        id = db.scalars(select(Download.id)).one()
    shelf.ask("POST", f"/downloads/{id}/undo")
    shelf.settle()
    later(shelf, 48)
    assert (shelf.beside, shelf.site.fetched) == ({}, ["a"])


def test_what_the_profile_wants_now(shelf: Shelf) -> None:
    offer(shelf)
    work(shelf)
    wants(shelf, "es")
    offer(shelf, "a")
    later(shelf, 2)
    assert shelf.site.fetched == []
    wants(shelf, "sv")
    work(shelf)
    assert shelf.site.fetched == ["a"]


def test_somebody_else_saved_one_meanwhile(shelf: Shelf) -> None:
    offer(shelf)
    work(shelf)
    (shelf.folder / SAVED).write_bytes(to_srt(SWEDISH).encode())
    with sessions_of(shelf.client).begin() as db:
        automatic.scan_beside(db, 1, Path(f"{NAME}/{NAME}.mkv"))  # type: ignore[arg-type]
    scan(shelf)
    offer(shelf, "a")
    later(shelf, 2)
    assert (shelf.site.fetched, item(shelf).state) == ([], ItemState.SKIPPED)


def start_by_hand(shelf: Shelf) -> None:
    with sessions_of(shelf.client)() as db:
        title = db.scalars(select(MediaTitle.id)).one()
    shelf.ask("POST", "/batches", {"titles": [title], "languages": ["sv"], "most": 1}, status=202)


@pytest.mark.parametrize(
    ("limit", "remaining", "reserve", "gets"),
    [(1000, 20, 20, False), (1000, 21, 20, True), (20, 5, 20, False), (20, 6, 20, True), (20, 1, 0, True)],
)
def test_the_reserve_is_left(shelf: Shelf, limit: int, remaining: int, reserve: int, gets: bool) -> None:
    with sessions_of(shelf.client).begin() as db:
        change_settings(db, {"reserve": reserve})
    shelf.site.allowance = Quota(remaining, limit, datetime.now(UTC) + timedelta(hours=5))
    work(shelf)
    assert bool(shelf.beside) is gets
    if gets:
        return
    with sessions_of(shelf.client)() as db:
        assert db.scalars(select(Batch.held_by)).one() == "reserve"
    start_by_hand(shelf)
    work(shelf)
    assert set(shelf.beside) == {SAVED}


def test_it_goes_on_after_the_reset(shelf: Shelf) -> None:
    shelf.site.allowance = Quota(3, 1000, datetime.now(UTC) + timedelta(minutes=5))
    work(shelf)
    shelf.site.allowance = Quota(1000, 1000, None)
    later(shelf, 0.2)
    assert set(shelf.beside) == {SAVED}


@pytest.mark.parametrize("kind", [FailureKind.TRANSIENT, FailureKind.RATE_LIMIT, FailureKind.AUTH])
def test_a_site_that_is_away_uses_up_no_try(shelf: Shelf, kind: FailureKind) -> None:
    shelf.site.failure = ProviderFailure(kind, "no")
    for _ in range(5):
        later(shelf, 48)
    assert (item(shelf).state, item(shelf).tries) == (ItemState.WAITING, 0)
    shelf.site.failure = None
    shelf.ask("PUT", "/providers/opensubtitles", {"user_name": "ann", "password": shelf.site.accepted})
    later(shelf, 1.1)
    assert set(shelf.beside) == {SAVED}


def test_a_disk_that_is_away_uses_up_no_try(shelf: Shelf) -> None:
    offer(shelf)
    work(shelf)
    away = shelf.films.with_name("away")
    shelf.films.rename(away)
    offer(shelf, "a")
    later(shelf, 2)
    assert (item(shelf).tries, shelf.site.fetched) == (1, [])
    away.rename(shelf.films)
    later(shelf, 1)
    assert set(shelf.beside) == {SAVED}


def test_it_goes_on_after_a_restart(shelf: Shelf) -> None:
    downloads = service_of(shelf.client).downloads
    while not downloads.batches.step():
        assert downloads.automatic.step()
    downloads._found.clear()
    downloads.recover()
    work(shelf)
    assert set(shelf.beside) == {SAVED}
    assert states(shelf) == [DownloadState.SAVED]


def more_videos(shelf: Shelf, count: int, minutes: float = 16) -> None:
    then = datetime.now(UTC) - timedelta(minutes=minutes)
    with sessions_of(shelf.client).begin() as db:
        root = db.scalars(select(Root.id)).one()
        db.execute(
            insert(MediaFile),
            [
                {
                    **{"root_id": root, "raw_path": f"{minutes}-{n}.mkv".encode(), "path": f"{n}.mkv"},
                    **{"size": 1, "mtime_ns": 1, "version_changed_at": then},
                    **{"identity": Identity.PENDING, "probe_state": ProbeState.PENDING},
                }
                for n in range(count)
            ],
        )


@pytest.mark.parametrize(("others", "begins"), [(99, True), (100, False)])
def test_very_many_at_once_ask_first(shelf: Shelf, others: int, begins: bool) -> None:
    more_videos(shelf, others)
    service_of(shelf.client).downloads.work_off()
    assert bool(shelf.beside) is begins


@pytest.mark.parametrize("get", [True, False])
def test_what_the_owner_says_to_very_many(shelf: Shelf, get: bool) -> None:
    more_videos(shelf, 100)
    with sessions_of(shelf.client).begin() as db:
        root = db.scalars(select(Root)).one()
        assert automatic.waiting(db, root.id) == 101
        automatic.answer(db, root, get=get)
        db.flush()
        assert automatic.waiting(db, root.id) == 0
    service_of(shelf.client).downloads.work_off()
    assert bool(shelf.beside) is get
