"""One film, and up to three subtitle sites: one with an account, a free one and one with a key."""

import time
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select, update

from api import service_of, sessions_of
from fakes import FakeAccount, FakeOpenSubtitles, FakeSite
from gen.subtitles import to_srt, translate_cues
from shelf import IN_SYNC, SWEDISH, TRUTH, UNSURE, Shelf, account_of, candidate, end_waits
from submon.db.models import Batch, BatchItem, Download, DownloadState, ItemState, MediaTitle
from submon.downloads import older, run
from submon.downloads.accounts import Mark, Refused
from submon.downloads.search import query_for
from submon.providers.base import FailureKind, MediaKind, ProviderFailure, Quota
from submon.providers.sites import Credentials
from submon.sync.service import SyncResult
from submon.worker.schedule import change_settings
from test_automatic import arrived, wants
from test_automatic import later as time_goes_by
from test_batches import newest, outcomes, start
from test_older import another, rows, switch_both_on

pytestmark = pytest.mark.usefixtures("quick")

FREE, KEYED = "/providers/free", "/providers/keyed"
SPANISH = translate_cues(TRUTH, "es", seed=2)
GOOD = frozenset({"release_group", "source"})


@pytest.fixture
def free() -> FakeSite:
    return FakeSite([], content=to_srt(SWEDISH).encode())


@pytest.fixture
def keyed() -> FakeSite:
    return FakeSite([], id="keyed", accepted="k3y", content=to_srt(SWEDISH).encode())


@pytest.fixture
def site(free: FakeSite, keyed: FakeSite) -> FakeOpenSubtitles:
    return FakeOpenSubtitles([], content=to_srt(SWEDISH).encode(), others=[free, keyed])


def of(site: str, id: str, **values: Any) -> Any:
    return replace(candidate(id, **values), provider=site)


def both(shelf: Shelf) -> None:
    shelf.ask("PUT", FREE, {})


def work(shelf: Shelf) -> dict[str, str]:
    service_of(shelf.client).downloads.work_off()
    return outcomes(shelf)


def search(shelf: Shelf, language: str = "sv", *, status: int = 201) -> Any:
    return shelf.ask("POST", f"/files/{shelf.file}/searches", {"language": language}, status=status)


def due(shelf: Shelf, *, waits: bool = True) -> None:
    with sessions_of(shelf.client).begin() as db:
        db.execute(update(BatchItem).values(retry_at=None))
        db.execute(update(Batch).values(retry_at=None, held_by=None))
    if waits:
        end_waits(shelf)


def item(shelf: Shelf, language: str = "sv") -> BatchItem:
    with sessions_of(shelf.client)() as db:
        return db.scalars(select(BatchItem).where(BatchItem.language == language)).one()


def refuse(site: Any, kind: FailureKind, retry_after: float | None = None) -> list[str]:
    """Its downloads fail, but not its searches."""
    tried = list[str]()

    def fetch(found: Any, *, timeout: float) -> bytes:
        tried.append(found.id)
        raise ProviderFailure(kind, "no", retry_after=retry_after)

    site.fetch = fetch
    return tried


def test_what_there_is(shelf: Shelf) -> None:
    listed = shelf.get("/providers")["items"]
    assert [(each["id"], each["needs"], each["is_on"]) for each in listed] == [
        ("opensubtitlescom", "account", True),
        ("free", "nothing", False),
        ("keyed", "key", False),
    ]
    shelf.refused("PUT", "/providers/unknown", {}, 404, "not_found")
    shelf.refused("PUT", KEYED, {}, 422, "invalid_request")


def test_a_key_is_tried_and_trimmed(shelf: Shelf, keyed: FakeSite) -> None:
    shelf.refused("PUT", KEYED, {"secret": "wrong"}, 424, "auth")
    assert not shelf.get("/providers")["items"][2]["is_on"]
    keyed.failure = None
    assert shelf.ask("PUT", KEYED, {"secret": " k3y\n"})["is_on"]
    assert "k3y" not in "".join(shelf.answers)


def test_a_site_that_is_off_is_not_asked(shelf: Shelf, free: FakeSite) -> None:
    free.candidates = [of("free", "f")]
    assert search(shelf)["items"] == []
    assert free.calls == 0


def test_no_site_is_on(shelf: Shelf) -> None:
    shelf.ask("DELETE", "/providers/opensubtitlescom")
    shelf.refused("POST", f"/files/{shelf.file}/searches", {"language": "sv"}, 409, "no_account")


def test_sites_are_asked_side_by_side(shelf: Shelf, free: FakeSite, keyed: FakeSite) -> None:
    both(shelf)
    shelf.ask("PUT", KEYED, {"secret": "k3y"})
    free.slow = keyed.slow = 0.6
    free.candidates, keyed.candidates = [of("free", "1")], [of("keyed", "2")]
    began = time.monotonic()
    assert len(search(shelf)["items"]) == 2
    assert time.monotonic() - began < 1.1


def test_equal_ids_are_two_results(shelf: Shelf, free: FakeSite) -> None:
    both(shelf)
    shelf.site.candidates, free.candidates = [candidate("1")], [of("free", "1")]
    items = search(shelf)["items"]
    assert {(each["id"], each["site"]) for each in items} == {
        ("opensubtitlescom:1", "OpenSubtitles.com"),
        ("free:1", "Free"),
    }
    assert shelf.fetch("free:1", "sv")["state"] == "saved"
    assert (free.fetched, shelf.site.fetched) == (["1"], [])


def test_the_results_of_the_others_are_shown(shelf: Shelf, free: FakeSite) -> None:
    both(shelf)
    shelf.site.candidates = [candidate("1")]
    free.failure = ProviderFailure(FailureKind.TRANSIENT, "answered 502")
    found = search(shelf)
    assert [each["id"] for each in found["items"]] == ["opensubtitlescom:1"]
    assert {each["id"]: each["problem"] for each in found["sites"]} == {
        "opensubtitlescom": None,
        "free": "transient",
    }
    # By hand it is asked each time.
    free.failure, free.candidates = None, [of("free", "2")]
    assert len(search(shelf)["items"]) == 2


def test_none_answers(shelf: Shelf, free: FakeSite) -> None:
    both(shelf)
    shelf.site.failure = ProviderFailure(FailureKind.RATE_LIMIT, "no", retry_after=60)
    free.failure = ProviderFailure(FailureKind.TRANSIENT, "no")
    search(shelf, status=424)


def test_a_discarded_one_does_not_hide_that_of_another_site(
    shelf: Shelf, free: FakeSite, quick: Callable[[SyncResult], None]
) -> None:
    both(shelf)
    shelf.site.candidates = [candidate("1", matches=GOOD)]
    quick(UNSURE)
    asked = shelf.fetch("1", "sv")
    assert shelf.answer(asked["id"], "discard")["error"] == "discarded"
    quick(IN_SYNC)
    free.candidates = [of("free", "1")]
    start(shelf, languages=["sv"])
    assert work(shelf) == {"sv": "saved"}
    assert free.fetched == ["1"]


def test_used_up_takes_the_next_site(shelf: Shelf, free: FakeSite) -> None:
    both(shelf)
    shelf.site.candidates, free.candidates = [candidate("1", matches=GOOD)], [of("free", "2")]
    tried = refuse(shelf.site, FailureKind.RATE_LIMIT, 5 * 3600)
    start(shelf, languages=["sv"])
    assert work(shelf) == {"sv": "saved"}
    assert (tried, free.fetched) == (["1"], ["2"])
    assert (newest(shelf)["held_by"], item(shelf).tries) == (None, 0)


def test_only_the_site_that_is_used_up_has_it(shelf: Shelf, free: FakeSite) -> None:
    both(shelf)
    shelf.site.candidates = [candidate("1")]
    free.candidates = [of("free", "2", language="es")]
    free.content = to_srt(SPANISH).encode()
    refuse(shelf.site, FailureKind.RATE_LIMIT, 5 * 3600)
    start(shelf)
    assert work(shelf) == {"sv": "waiting", "es": "saved"}
    left = item(shelf).retry_at
    assert left is not None
    assert timedelta(hours=4.9) < left - datetime.now(UTC) < timedelta(hours=5.1)
    assert (item(shelf).tries, item(shelf).error_code) == (0, "rate_limit")


def test_all_that_are_used_up_hold_the_batch_until_the_first_reset(shelf: Shelf, free: FakeSite) -> None:
    both(shelf)
    shelf.site.candidates, free.candidates = [candidate("1", matches=GOOD)], [of("free", "2")]
    refuse(shelf.site, FailureKind.RATE_LIMIT, 5 * 3600)
    refuse(free, FailureKind.RATE_LIMIT, 2 * 3600)
    start(shelf, languages=["sv"])
    assert work(shelf) == {"sv": "waiting"}
    batch = newest(shelf)
    assert batch["held_by"] == "rate_limit"
    left = datetime.fromisoformat(batch["retry_at"]) - datetime.now(UTC)
    assert timedelta(hours=1.9) < left < timedelta(hours=2.1)


def test_nothing_found_needs_the_answer_of_all(shelf: Shelf, free: FakeSite) -> None:
    both(shelf)
    free.failure = ProviderFailure(FailureKind.TRANSIENT, "answered 502")
    start(shelf, languages=["sv"])
    waits = []
    for tries in (1, 2):
        assert work(shelf) == {"sv": "waiting"}
        assert (item(shelf).tries, item(shelf).error_code) == (tries, "transient")
        waits.append(account_of(shelf, "free").wait_for_batch("batch")[0])
        due(shelf)
    assert waits == [pytest.approx(60, abs=20), pytest.approx(120, abs=20)]
    assert work(shelf) == {"sv": "failed"}
    assert item(shelf).error_code == "transient"


def test_a_site_that_does_not_answer_is_left_alone_for_a_while(shelf: Shelf, free: FakeSite) -> None:
    both(shelf)
    shelf.site.candidates = [candidate("1", language="es")]
    shelf.site.content = to_srt(SPANISH).encode()
    free.failure = ProviderFailure(FailureKind.TRANSIENT, "answered 502")
    calls = free.calls
    start(shelf)
    # The others go on meanwhile.
    assert work(shelf) == {"sv": "waiting", "es": "saved"}
    assert free.calls == calls + 1


def test_nothing_found_when_all_answered(shelf: Shelf, free: FakeSite) -> None:
    both(shelf)
    free.failure = ProviderFailure(FailureKind.TRANSIENT, "answered 502")
    start(shelf, languages=["sv"])
    assert work(shelf) == {"sv": "waiting"}
    free.failure = None
    due(shelf)
    assert work(shelf) == {"sv": "nothing_found"}


def test_a_site_that_gives_no_file(shelf: Shelf, free: FakeSite) -> None:
    both(shelf)
    shelf.site.candidates, free.candidates = [candidate("1", matches=GOOD)], [of("free", "2")]
    tried = refuse(shelf.site, FailureKind.TRANSIENT)
    start(shelf, languages=["sv"])
    assert work(shelf) == {"sv": "saved"}
    assert (tried, free.fetched) == (["1"], ["2"])


def test_a_refused_key_stops_only_its_site(shelf: Shelf, keyed: FakeSite) -> None:
    shelf.ask("PUT", KEYED, {"secret": "k3y"})
    keyed.failure = ProviderFailure(FailureKind.AUTH, "answered 403")
    start(shelf, languages=["sv"])
    # What a site with a refused key has is not waited for.
    assert work(shelf) == {"sv": "nothing_found"}
    [other] = [each for each in shelf.get("/providers")["items"] if each["id"] == "keyed"]
    assert (other["is_on"], other["problem"]) == (True, "auth")
    calls = keyed.calls
    search(shelf)
    assert keyed.calls == calls


def test_a_site_that_needs_an_id_does_not_answer_without_one(shelf: Shelf, free: FakeSite) -> None:
    both(shelf)
    free.capabilities = replace(free.capabilities, needs_id=True)
    assert [each["id"] for each in search(shelf)["sites"]] == ["opensubtitlescom", "free"]
    with sessions_of(shelf.client).begin() as db:
        db.execute(update(MediaTitle).values(imdb_id=None, tmdb_id=None))
    calls = free.calls
    assert [each["id"] for each in search(shelf)["sites"]] == ["opensubtitlescom"]
    assert free.calls == calls


def test_the_better_fit_wins_over_the_site_without_a_limit(shelf: Shelf, free: FakeSite) -> None:
    both(shelf)
    shelf.site.candidates, free.candidates = [candidate("1", matches=GOOD)], [of("free", "2")]
    assert [each["site"] for each in search(shelf)["items"]] == ["OpenSubtitles.com", "Free"]


def test_between_equals_the_site_that_can_be_used_most_freely(
    shelf: Shelf, free: FakeSite, keyed: FakeSite
) -> None:
    both(shelf)
    shelf.ask("PUT", KEYED, {"secret": "k3y"})
    shelf.site.allowance = Quota(700, 1000, None)
    shelf.site.candidates = [candidate("1")]
    free.candidates, keyed.candidates = [of("free", "2")], [of("keyed", "3")]
    search(shelf)
    assert [each["site"] for each in search(shelf)["items"]] == ["Free", "OpenSubtitles.com", "Keyed"]


def test_the_same_release_from_another_site_comes_later(
    shelf: Shelf, free: FakeSite, quick: Callable[[SyncResult], None]
) -> None:
    both(shelf)
    quick(UNSURE)
    shelf.site.candidates = [candidate("1", release="Same", matches=GOOD)]
    free.candidates = [of("free", "2", release="same", matches=GOOD), of("free", "3", release="Other")]
    start(shelf, languages=["sv"])
    work(shelf)
    with sessions_of(shelf.client)() as db:
        order = db.scalars(select(Download.candidate_id).order_by(Download.id)).all()
    assert order == ["2", "3", "1"]


def test_the_same_text_is_compared_with_the_video_once(
    shelf: Shelf, free: FakeSite, monkeypatch: pytest.MonkeyPatch
) -> None:
    both(shelf)
    checks = []

    def check(*_: Any, **__: Any) -> SyncResult:
        checks.append(1)
        return UNSURE

    monkeypatch.setattr(run, "check_timing", check)
    shelf.site.candidates = [candidate("1", matches=GOOD)]
    free.candidates = [of("free", "2")]
    start(shelf, languages=["sv"])
    assert work(shelf) == {"sv": "asking"}
    assert len(checks) == 1
    with sessions_of(shelf.client)() as db:
        codes = dict(db.execute(select(Download.candidate_id, Download.error_code)).tuples().all())
    assert codes == {"1": None, "2": "same_text"}


def test_five_downloads_in_all(shelf: Shelf, free: FakeSite, quick: Callable[[SyncResult], None]) -> None:
    both(shelf)
    quick(UNSURE)
    shelf.site.candidates = [candidate(f"a{n}") for n in range(4)]
    free.candidates = [of("free", f"b{n}", release=f"B{n}") for n in range(4)]
    free.content = free.content + b"\n"
    start(shelf, languages=["sv"])
    assert work(shelf) == {"sv": "asking"}
    assert len(shelf.site.fetched) + len(free.fetched) == 5


def test_a_site_is_switched_off_while_a_download_waits(shelf: Shelf, free: FakeSite) -> None:
    both(shelf)
    shelf.site.candidates, free.candidates = [candidate("1")], [of("free", "2", matches=GOOD)]
    shelf.request("free:2", "sv")
    shelf.ask("DELETE", FREE)
    done = shelf.work()
    assert (done["state"], done["error"]) == ("failed", "no_account")
    both(shelf)
    start(shelf, languages=["sv"])
    assert service_of(shelf.client).downloads.batches.step()
    assert outcomes(shelf) == {"sv": "working"}
    shelf.ask("DELETE", FREE)
    assert work(shelf) == {"sv": "saved"}
    assert (shelf.site.fetched, free.fetched) == (["1"], [])


def test_it_goes_on_after_a_restart(shelf: Shelf, free: FakeSite) -> None:
    both(shelf)
    shelf.site.candidates, free.candidates = [candidate("1", matches=GOOD)], [of("free", "2")]
    refuse(shelf.site, FailureKind.RATE_LIMIT, 5 * 3600)
    start(shelf, languages=["sv"])
    downloads = service_of(shelf.client).downloads
    assert downloads.batches.step()
    downloads._found.clear()
    end_waits(shelf)
    downloads.recover()
    assert work(shelf) == {"sv": "saved"}


def automatic(shelf: Shelf) -> None:
    """For the film, which came a while ago and lacks only Swedish."""
    shelf.change_root(automatic_since=datetime.now(UTC) - timedelta(hours=1))
    wants(shelf, "sv")
    arrived(shelf, 16)


def test_the_automation_counts_a_try_when_a_site_answered(shelf: Shelf, free: FakeSite) -> None:
    both(shelf)
    free.failure = ProviderFailure(FailureKind.TRANSIENT, "answered 502")
    automatic(shelf)
    work(shelf)
    assert item(shelf).tries == 1


def test_the_reserve_is_for_each_site(shelf: Shelf, free: FakeSite) -> None:
    both(shelf)
    with sessions_of(shelf.client).begin() as db:
        change_settings(db, {"reserve": 20})
    shelf.site.allowance = Quota(20, 1000, datetime.now(UTC) + timedelta(hours=5))
    shelf.site.candidates, free.candidates = [candidate("1", matches=GOOD)], [of("free", "2")]
    automatic(shelf)
    work(shelf)
    assert (shelf.site.fetched, free.fetched) == ([], ["2"])
    assert account_of(shelf).wait_for_batch("batch")[0] == 0


def test_a_new_site_is_a_reason_to_look_again(shelf: Shelf, free: FakeSite) -> None:
    free.candidates = [of("free", "2")]
    automatic(shelf)
    work(shelf)
    waits = item(shelf).retry_at
    assert waits is not None
    assert waits > datetime.now(UTC) + timedelta(minutes=30)
    shelf.ask("PUT", "/providers/opensubtitlescom", {"user_name": "ann", "secret": shelf.site.accepted})
    assert item(shelf).retry_at == waits
    both(shelf)
    work(shelf)
    assert free.fetched == ["2"]


def test_what_the_automation_got_no_answer_to_does_not_hold_up_the_owner(shelf: Shelf) -> None:
    account = account_of(shelf)
    account._rests["search", True] = (3, time.monotonic() + 600)
    assert account.wait_for_batch("batch")[0] == 0
    assert account.wait_for_batch("automation")[0] > 500


def only_there(shelf: Shelf, free: FakeSite) -> None:
    """Swedish is only at the first site, and the free one has Spanish."""
    both(shelf)
    free.capabilities = replace(free.capabilities, languages=frozenset({"es"}))
    free.candidates = [of("free", "2", language="es")]
    free.content = to_srt(SPANISH).encode()


@pytest.mark.parametrize(
    ("kind", "outcome"),
    [
        (FailureKind.RATE_LIMIT, "waiting"),
        (FailureKind.TRANSIENT, "waiting"),
        (FailureKind.AUTH, "failed"),
    ],
)
def test_one_site_in_trouble_holds_up_only_what_it_alone_offers(
    shelf: Shelf, free: FakeSite, kind: FailureKind, outcome: str
) -> None:
    only_there(shelf, free)
    shelf.site.failure = ProviderFailure(kind, "no", retry_after=5 * 3600)
    start(shelf)
    assert work(shelf) == {"sv": outcome, "es": "saved"}
    assert (newest(shelf)["held_by"], item(shelf).error_code) == (None, kind.value)
    assert item(shelf).tries == (kind is FailureKind.TRANSIENT)


def test_the_batch_goes_on_when_the_first_site_does(shelf: Shelf, free: FakeSite) -> None:
    only_there(shelf, free)
    search(shelf, "es")
    account_of(shelf, "free")._pauses["search"] = time.monotonic() + 2 * 3600
    shelf.site.failure = ProviderFailure(FailureKind.RATE_LIMIT, "no", retry_after=5 * 3600)
    start(shelf)
    work(shelf)
    held, gap = datetime.fromisoformat(newest(shelf)["retry_at"]), item(shelf).retry_at
    assert gap is not None
    hours = [(each - datetime.now(UTC)).total_seconds() / 3600 for each in (held, gap)]
    assert hours == [pytest.approx(2, abs=0.1), pytest.approx(5, abs=0.1)]


def test_what_waits_for_a_site_is_not_left_to_do(shelf: Shelf, free: FakeSite) -> None:
    only_there(shelf, free)
    shelf.site.failure = ProviderFailure(FailureKind.RATE_LIMIT, "no", retry_after=5 * 3600)
    start(shelf)
    work(shelf)
    with sessions_of(shelf.client)() as db:
        assert service_of(shelf.client).downloads.batches.left(db) == 0
        db.execute(update(BatchItem).values(retry_at=datetime.now(UTC)))
        assert service_of(shelf.client).downloads.batches.left(db) == 1


def test_a_site_that_says_how_long_it_is_away_is_left_alone_as_long(shelf: Shelf) -> None:
    shelf.site.failure = ProviderFailure(FailureKind.TRANSIENT, "answered 503", retry_after=3600)
    start(shelf, languages=["sv"])
    work(shelf)
    assert account_of(shelf).wait_for_batch("batch")[0] == pytest.approx(3600, abs=5)


def test_a_site_for_the_other_kind_of_video_is_free(shelf: Shelf, free: FakeSite) -> None:
    both(shelf)
    account = account_of(shelf, "free")
    account.site = replace(account.site, media=frozenset({MediaKind.EPISODE}))
    shelf.site.failure = ProviderFailure(FailureKind.RATE_LIMIT, "no", retry_after=5 * 3600)
    start(shelf)
    assert work(shelf) == {"sv": "waiting", "es": "waiting"}
    assert newest(shelf)["held_by"] is None


def test_what_holds_the_automation_does_not_hold_the_owner(shelf: Shelf, free: FakeSite) -> None:
    both(shelf)
    automatic(shelf)
    free.candidates = [of("free", "2", language="es")]
    free.content = to_srt(SPANISH).encode()
    until = datetime.now(UTC) + timedelta(hours=5)
    work(shelf)
    # The gap of the standing batch is due, but the batch is held.
    due(shelf)
    with sessions_of(shelf.client).begin() as db:
        held = update(Batch).where(Batch.root_id.is_not(None))
        assert db.execute(held.values(held_by="rate_limit", retry_at=until).returning(Batch.id)).all()
    wants(shelf, "sv", "es")
    start(shelf, languages=["es"], most=1)
    service_of(shelf.client).downloads.work_off()
    assert free.fetched == ["2"]


@pytest.mark.parametrize("first", [2, 5])
def test_a_download_that_was_refused_waits_for_the_first_reset(
    shelf: Shelf, free: FakeSite, first: int
) -> None:
    both(shelf)
    shelf.site.candidates, free.candidates = [candidate("1", matches=GOOD)], [of("free", "2")]
    refuse(shelf.site, FailureKind.RATE_LIMIT, first * 3600)
    refuse(free, FailureKind.RATE_LIMIT, (7 - first) * 3600)
    start(shelf, languages=["sv"])
    work(shelf)
    left = datetime.fromisoformat(newest(shelf)["retry_at"]) - datetime.now(UTC)
    assert timedelta(hours=1.9) < left < timedelta(hours=2.1)


def test_a_new_site_does_not_bring_back_what_failed_long_ago(shelf: Shelf, free: FakeSite) -> None:
    shelf.site.candidates, free.candidates = [candidate("1")], [of("free", "2")]
    refuse(shelf.site, FailureKind.TRANSIENT)
    start(shelf, languages=["sv"])
    assert work(shelf) == {"sv": "failed"}
    both(shelf)
    assert work(shelf) == {"sv": "failed"}
    assert free.fetched == []


@pytest.mark.parametrize("kind", [FailureKind.RATE_LIMIT, FailureKind.TRANSIENT])
def test_what_waits_for_a_site_goes_on_when_the_owner_changes_the_sites(
    shelf: Shelf, free: FakeSite, keyed: FakeSite, kind: FailureKind
) -> None:
    only_there(shelf, free)
    shelf.site.failure = ProviderFailure(kind, "no", retry_after=5 * 3600)
    start(shelf, languages=["sv"])
    assert work(shelf) == {"sv": "waiting"}
    keyed.candidates = [of("keyed", "3")]
    shelf.ask("PUT", KEYED, {"secret": "k3y"})
    assert work(shelf) == {"sv": "saved"}


@pytest.mark.parametrize("kind", [FailureKind.RATE_LIMIT, FailureKind.TRANSIENT])
def test_a_site_that_does_not_say_what_is_left_is_not_asked_each_time(
    shelf: Shelf, monkeypatch: pytest.MonkeyPatch, kind: FailureKind
) -> None:
    asked = []

    def quota(*_: Any, **__: Any) -> Quota:
        asked.append(1)
        raise ProviderFailure(kind, "no", retry_after=3600 if kind is FailureKind.RATE_LIMIT else None)

    monkeypatch.setattr(FakeAccount, "quota", quota)
    sites = service_of(shelf.client).sites
    waits = [sites.waits("automation", Mark(20, 4))["opensubtitlescom"] for _ in range(3)]
    assert len(asked) == 1
    assert [hold and hold.code for hold in waits] == [kind.value] * 3
    account_of(shelf)._rests = {what: (n, 0.0) for what, (n, _) in account_of(shelf)._rests.items()}
    # Only the reserve needs to know it.
    assert sites.waits("batch") == {"opensubtitlescom": None}
    if kind is FailureKind.TRANSIENT:
        search(shelf)
        again = sites.waits("automation", Mark(20, 4))["opensubtitlescom"]
        assert again is not None
        assert again.seconds == pytest.approx(120, abs=5)


def test_copies_of_one_text_are_not_fetched_without_end(
    shelf: Shelf, free: FakeSite, quick: Callable[[SyncResult], None]
) -> None:
    both(shelf)
    quick(UNSURE)
    shelf.site.candidates = [candidate("1", matches=GOOD)]
    free.candidates = [of("free", f"b{n}", release=f"B{n}") for n in range(10)]
    start(shelf, languages=["sv"])
    assert work(shelf) == {"sv": "asking"}
    assert len(free.fetched) == 5
    [shown] = shelf.get(f"/downloads?file={shelf.file}")["items"]
    assert (shown["state"], shown["site"]) == ("asking", "OpenSubtitles.com")


def test_a_site_is_removed_during_a_search(
    shelf: Shelf, free: FakeSite, monkeypatch: pytest.MonkeyPatch
) -> None:
    both(shelf)
    shelf.site.candidates = [candidate("1")]
    sites = service_of(shelf.client).sites
    on = sites.on()
    monkeypatch.setattr(sites, "on", lambda: on)
    shelf.ask("DELETE", FREE)
    found = search(shelf)
    assert [each["id"] for each in found["sites"]] == ["opensubtitlescom"]
    shelf.ask("DELETE", "/providers/opensubtitlescom")
    shelf.refused("POST", f"/files/{shelf.file}/searches", {"language": "sv"}, 409, "no_account")


def test_a_site_switched_on_during_a_search_is_first_asked_what_is_left(
    shelf: Shelf, free: FakeSite, monkeypatch: pytest.MonkeyPatch
) -> None:
    both(shelf)
    free.candidates = [of("free", "2")]
    automatic(shelf)
    batches = service_of(shelf.client).downloads.batches
    monkeypatch.setattr(batches, "_waits", lambda _: {"opensubtitlescom": None})
    work(shelf)
    assert free.fetched == []
    monkeypatch.undo()
    due(shelf)
    work(shelf)
    assert free.fetched == ["2"]


def test_a_removed_site_leaves_no_key_in_memory(shelf: Shelf, keyed: FakeSite) -> None:
    shelf.ask("PUT", KEYED, {"secret": "k3y"})
    search(shelf)
    shelf.ask("DELETE", KEYED)
    kept = {name: value for name, value in vars(account_of(shelf, "keyed")).items() if name != "site"}
    assert "k3y" not in str(kept)
    assert not any(isinstance(value, Credentials) for value in kept.values())


def test_a_site_that_is_switched_off_keeps_its_key(shelf: Shelf, keyed: FakeSite) -> None:
    def shown() -> tuple[bool, bool]:
        [its] = [each for each in shelf.get("/providers")["items"] if each["id"] == "keyed"]
        return its["is_on"], its["is_stored"]

    assert shown() == (False, False)
    shelf.refused("POST", f"{KEYED}/on", None, 409, "no_account")
    shelf.ask("PUT", KEYED, {"secret": "k3y"})
    assert shown() == (True, True)
    keyed.candidates = [of("keyed", "1")]
    shelf.ask("POST", f"{KEYED}/off")
    assert shown() == (False, True)
    calls = keyed.calls
    assert search(shelf)["items"] == []
    shelf.refused("GET", f"{KEYED}/allowance", None, 409, "no_account")
    assert keyed.calls == calls
    shelf.ask("POST", f"{KEYED}/on")
    assert len(search(shelf)["items"]) == 1
    shelf.ask("DELETE", KEYED)
    assert shown() == (False, False)
    shelf.refused("POST", f"{KEYED}/on", None, 409, "no_account")


def test_what_waits_for_a_site_that_is_switched_off_goes_elsewhere(shelf: Shelf, free: FakeSite) -> None:
    both(shelf)
    shelf.site.candidates = [candidate("1")]
    shelf.site.failure = ProviderFailure(FailureKind.TRANSIENT, "answered 503")
    start(shelf, languages=["sv"])
    assert work(shelf) == {"sv": "waiting"}
    shelf.ask("POST", "/providers/opensubtitlescom/off")
    assert work(shelf) == {"sv": "nothing_found"}


def test_an_answer_that_will_not_change_is_not_waited_for(shelf: Shelf, free: FakeSite) -> None:
    both(shelf)
    free.failure = ProviderFailure(FailureKind.PERMANENT, "answered 400")
    start(shelf, languages=["sv"])
    assert work(shelf) == {"sv": "failed"}
    assert (item(shelf).error_code, item(shelf).tries) == ("permanent", 0)


def test_a_search_without_a_language_that_any_site_has(shelf: Shelf) -> None:
    sites = service_of(shelf.client).sites
    with sessions_of(shelf.client)() as db:
        query = query_for(db, shelf.file)
    with pytest.raises(Refused) as caught:
        sites.search(query, frozenset({"ja"}))
    assert caught.value.code == "language_not_offered"


@pytest.fixture
def older_on(shelf: Shelf, monkeypatch: pytest.MonkeyPatch) -> None:
    switch_both_on(shelf, monkeypatch)


@pytest.mark.usefixtures("older_on")
def test_only_so_many_older_ones_wait_for_a_site(shelf: Shelf, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(older, "MOST_WAITING", 2)
    both(shelf)
    for n in range(3):
        another(shelf, f"Film {n}", 20 + n)
    shelf.site.candidates = [candidate("1")]
    shelf.site.allowance = Quota(30, 1000, datetime.now(UTC) + timedelta(hours=5))
    work(shelf)
    assert [(row.state, row.error_code) for row in rows(shelf)] == [(ItemState.WAITING, "rate_limit")] * 2
    shelf.site.allowance = Quota(1000, 1000, None)
    time_goes_by(shelf, 2)
    assert [row.state for row in rows(shelf)] == [ItemState.TAKEN] * 4


@pytest.mark.usefixtures("older_on")
def test_a_site_that_did_not_answer_for_an_older_one(
    shelf: Shelf, free: FakeSite, quick: Callable[[SyncResult], None]
) -> None:
    quick(UNSURE)
    both(shelf)
    shelf.site.candidates = [candidate("1")]
    free.failure = ProviderFailure(FailureKind.TRANSIENT, "no")
    for _ in range(3):
        time_goes_by(shelf, 24.1)
        [row] = rows(shelf)
        assert (row.state, row.tries, row.error_code) == (ItemState.WAITING, 0, "transient")
        assert row.retry_at is not None
        assert timedelta(hours=23) < row.retry_at - datetime.now(UTC) < timedelta(hours=25)
    time_goes_by(shelf, 24.1)
    [row] = rows(shelf)
    assert row.tries == 1
    assert row.retry_at is not None
    assert row.retry_at - datetime.now(UTC) > timedelta(days=29)
    with sessions_of(shelf.client)() as db:
        assert db.scalars(select(Download.state)).one() is DownloadState.ASKING


@pytest.mark.usefixtures("older_on")
@pytest.mark.parametrize("kind", [FailureKind.TRANSIENT, FailureKind.RATE_LIMIT])
def test_only_so_many_wait_for_a_site_that_does_not_say_what_is_left(
    shelf: Shelf, monkeypatch: pytest.MonkeyPatch, kind: FailureKind
) -> None:
    monkeypatch.setattr(older, "MOST_WAITING", 2)

    def quota(*_: Any, **__: Any) -> Quota:
        raise ProviderFailure(kind, "no")

    monkeypatch.setattr(FakeAccount, "quota", quota)
    both(shelf)
    for n in range(4):
        another(shelf, f"Film {n}", 20 + n)
    shelf.site.candidates = [candidate("1")]
    work(shelf)
    assert len(rows(shelf)) == 2


@pytest.mark.usefixtures("older_on")
@pytest.mark.parametrize("wait", [1800, 4 * 3600])
def test_only_so_many_wait_for_a_site_that_refuses_searches(
    shelf: Shelf, free: FakeSite, monkeypatch: pytest.MonkeyPatch, wait: int
) -> None:
    monkeypatch.setattr(older, "MOST_WAITING", 2)
    both(shelf)
    for n in range(4):
        another(shelf, f"Film {n}", 20 + n)
    free.failure = ProviderFailure(FailureKind.RATE_LIMIT, "no", retry_after=wait)
    work(shelf)
    assert [(row.error_code, row.tries) for row in rows(shelf)] == [("rate_limit", 0)] * 2


@pytest.mark.usefixtures("older_on")
def test_a_site_that_did_not_answer_at_a_later_try(shelf: Shelf, free: FakeSite) -> None:
    both(shelf)
    work(shelf)
    assert rows(shelf)[0].tries == 1
    free.failure = ProviderFailure(FailureKind.TRANSIENT, "no")
    time_goes_by(shelf, 24 * 30 + 1)
    assert (rows(shelf)[0].tries, rows(shelf)[0].error_code) == (1, "transient")
    time_goes_by(shelf, 25)
    assert rows(shelf)[0].tries == 2
