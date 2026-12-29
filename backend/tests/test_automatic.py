"""Subtitles for new videos without a click: when SubMon begins, tries again, asks and stops."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import insert, select, update

from api import service_of, sessions_of
from gen.subtitles import to_srt, translate_cues
from shelf import IN_SYNC, NAME, SWEDISH, TRUTH, UNSURE, Shelf, candidate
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
from submon.downloads import automatic, run
from submon.downloads.standing import next_try, scan_beside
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
        scan_beside(db, db.scalars(select(MediaFile)).one())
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
        scan_beside(db, db.scalars(select(MediaFile)).one())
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


def ask_by_hand(shelf: Shelf, say: Any) -> None:
    """A download by hand that waits for an answer."""
    say(UNSURE)
    shelf.request("11")
    service_of(shelf.client).downloads._step()
    assert states(shelf) == [DownloadState.ASKING]
    say(IN_SYNC)


def test_it_rests_while_a_download_by_hand_asks(shelf: Shelf, say: Any) -> None:
    ask_by_hand(shelf, say)
    downloads = service_of(shelf.client).downloads
    steps = sum(downloads.batches.step() or downloads.automatic.step() for _ in range(20))
    assert steps < 10
    assert (item(shelf).state, item(shelf).tries) == (ItemState.WAITING, 0)
    shelf.answer(1, "discard")
    offer(shelf, "b")
    later(shelf, 1)
    assert set(shelf.beside) == {SAVED}


def during_the_check(shelf: Shelf, monkeypatch: pytest.MonkeyPatch, act: Callable[[], None]) -> None:
    def check(*_: Any, **__: Any) -> SyncResult:
        act()
        return IN_SYNC

    monkeypatch.setattr(run, "check_timing", check)


def test_switched_off_while_one_is_being_checked(shelf: Shelf, monkeypatch: pytest.MonkeyPatch) -> None:
    during_the_check(shelf, monkeypatch, lambda: shelf.change_root(automatic_since=None))
    work(shelf)
    assert (shelf.beside, states(shelf)) == ({}, [DownloadState.REFUSED])


def test_switched_off_before_the_download_was_begun(shelf: Shelf) -> None:
    downloads = service_of(shelf.client).downloads
    while not downloads.batches.step():
        assert downloads.automatic.step()
    shelf.change_root(automatic_since=None)
    downloads.work_off()
    assert (shelf.beside, shelf.site.fetched) == ({}, [])


def test_switched_off_and_on_while_a_video_is_looked_at(
    shelf: Shelf, monkeypatch: pytest.MonkeyPatch
) -> None:
    look = automatic.require_video

    def meanwhile(*args: Any) -> None:
        look(*args)
        with sessions_of(shelf.client).begin() as db:
            automatic.switch_on(db, db.scalars(select(Root)).one())

    monkeypatch.setattr(automatic, "require_video", meanwhile)
    work(shelf)
    assert (shelf.beside, shelf.site.asked) == ({}, [])


def test_switched_on_again_it_leaves_what_was_there(shelf: Shelf, say: Any) -> None:
    say(UNSURE)
    offer(shelf, "a")
    work(shelf)
    later(shelf, 25)
    with sessions_of(shelf.client)() as db:
        root = db.scalars(select(Root.id)).one()
    shelf.change_root(automatic_since=None)
    with sessions_of(shelf.client).begin() as db:
        automatic.switch_on(db, db.get_one(Root, root))
    say(IN_SYNC)
    offer(shelf, "a", "b")
    later(shelf, 48)
    assert (shelf.site.fetched, states(shelf)) == (["a"], [DownloadState.REFUSED])
    arrived(shelf, -1)
    with sessions_of(shelf.client).begin() as db:
        db.execute(update(Root).values(automatic_since=datetime.now(UTC) - timedelta(hours=1)))
    arrived(shelf, 16)
    work(shelf)
    assert set(shelf.beside) == {SAVED}


def test_an_answer_that_was_undone_before_the_next_try(shelf: Shelf, say: Any) -> None:
    say(UNSURE)
    offer(shelf, "a")
    work(shelf)
    later(shelf, 25)
    shelf.ask("POST", "/downloads/1/answer", {"answer": "save"})
    service_of(shelf.client).downloads._step()
    shelf.ask("POST", "/downloads/1/undo")
    shelf.settle()
    say(IN_SYNC)
    offer(shelf, "a", "b")
    later(shelf, 48)
    assert (shelf.beside, shelf.site.fetched) == ({}, ["a"])


def failing(shelf: Shelf, monkeypatch: pytest.MonkeyPatch, kinds: dict[str, FailureKind]) -> list[str]:
    """Gives all that were asked for, with those whose file cannot be had."""
    asked: list[str] = []
    fetch = shelf.site.fetch

    def fail(found: Any, *, timeout: float) -> bytes:
        asked.append(found.id)
        if kind := kinds.get(found.id):
            raise ProviderFailure(kind, "no")
        return fetch(found, timeout=timeout)

    monkeypatch.setattr(shelf.site, "fetch", fail)
    return asked


@pytest.mark.parametrize("kind", [FailureKind.TRANSIENT, FailureKind.PERMANENT])
def test_a_file_that_cannot_be_had_makes_room_for_the_next(
    shelf: Shelf, monkeypatch: pytest.MonkeyPatch, kind: FailureKind
) -> None:
    asked = failing(shelf, monkeypatch, {"a": kind})
    offer(shelf, "a", "b")
    work(shelf)
    later(shelf, 1.1)
    assert (asked, set(shelf.beside)) == (["a", "b"], {SAVED})


def test_the_only_file_fails_each_time(shelf: Shelf, monkeypatch: pytest.MonkeyPatch) -> None:
    asked = failing(shelf, monkeypatch, {"a": FailureKind.TRANSIENT})
    offer(shelf, "a")
    work(shelf)
    for _ in range(24 * 6):
        later(shelf, 1 / 6)
    assert 5 < len(asked) < 10
    assert item(shelf).tries == 0


def test_a_site_that_gave_no_files_uses_up_none_of_the_five(
    shelf: Shelf, monkeypatch: pytest.MonkeyPatch
) -> None:
    failures = dict.fromkeys("abcde", FailureKind.TRANSIENT)
    failing(shelf, monkeypatch, failures)
    offer(shelf, *"abcde")
    work(shelf)
    for _ in range(4):
        later(shelf, 3)
    failures.clear()
    later(shelf, 6)
    assert set(shelf.beside) == {SAVED}


def test_a_search_that_always_fails_holds_up_no_other(shelf: Shelf, monkeypatch: pytest.MonkeyPatch) -> None:
    wants(shelf, "sv", "es")
    shelf.site.candidates = [candidate("a", "es")]
    shelf.site.content = to_srt(translate_cues(TRUTH, "es", seed=3)).encode()
    search = shelf.site.search

    def fail(video: Any, languages: frozenset[str], *, timeout: float) -> Any:
        if "sv" in languages:
            raise ProviderFailure(FailureKind.TRANSIENT, "no")
        return search(video, languages, timeout=timeout)

    monkeypatch.setattr(shelf.site, "search", fail)
    work(shelf)
    later(shelf, 0.02)
    assert set(shelf.beside) == {f"{NAME}.es.srt"}


def test_a_failure_of_its_own_does_not_hold_the_owners(shelf: Shelf) -> None:
    shelf.site.failure = ProviderFailure(FailureKind.TRANSIENT, "no")
    work(shelf)
    shelf.site.failure = None
    start_by_hand(shelf)
    work(shelf)
    assert set(shelf.beside) == {SAVED}


def test_a_question_ends_when_something_else_filled_the_gap(shelf: Shelf, say: Any) -> None:
    say(UNSURE)
    offer(shelf, "a")
    work(shelf)
    later(shelf, 25)
    assert states(shelf) == [DownloadState.ASKING]
    say(IN_SYNC)
    (shelf.folder / SAVED).write_bytes(to_srt(SWEDISH).encode())
    with sessions_of(shelf.client).begin() as db:
        scan_beside(db, db.scalars(select(MediaFile)).one())
    scan(shelf)
    work(shelf)
    assert (item(shelf).state, states(shelf)) == (ItemState.SKIPPED, [DownloadState.REFUSED])


def test_the_owner_is_asked_about_what_it_tried(shelf: Shelf, say: Any) -> None:
    say(UNSURE)
    offer(shelf, "a")
    work(shelf)
    start_by_hand(shelf)
    work(shelf)
    with sessions_of(shelf.client)() as db:
        by_hand = select(BatchItem.id).join(Batch).where(Batch.root_id.is_(None))
        asks = db.scalars(select(Download.state).where(Download.batch_item_id.in_(by_hand))).all()
    assert asks == [DownloadState.ASKING]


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
