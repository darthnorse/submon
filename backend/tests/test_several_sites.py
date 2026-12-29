"""One film, and up to three subtitle sites: one with an account, a free one and one with a key."""

import time
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select, update

from api import service_of, sessions_of
from fakes import FakeOpenSubtitles, FakeSite
from gen.subtitles import to_srt, translate_cues
from shelf import IN_SYNC, SWEDISH, TRUTH, UNSURE, Shelf, account_of, candidate, end_waits
from submon.db.models import Batch, BatchItem, Download
from submon.downloads import run
from submon.downloads.accounts import Refused
from submon.downloads.search import query_for
from submon.providers.base import FailureKind, ProviderFailure, Quota
from submon.sync.service import SyncResult
from submon.worker.schedule import change_settings
from test_automatic import arrived, wants
from test_batches import newest, outcomes, start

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
    shelf.ask("DELETE", "/providers/opensubtitlescom", status=204)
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
    assert waits == [pytest.approx(60, abs=5), pytest.approx(120, abs=5)]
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
    shelf.ask("DELETE", FREE, status=204)
    done = shelf.work()
    assert (done["state"], done["error"]) == ("failed", "no_account")
    both(shelf)
    start(shelf, languages=["sv"])
    assert service_of(shelf.client).downloads.batches.step()
    assert outcomes(shelf) == {"sv": "working"}
    shelf.ask("DELETE", FREE, status=204)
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


def test_a_search_without_a_language_that_any_site_has(shelf: Shelf) -> None:
    sites = service_of(shelf.client).sites
    with sessions_of(shelf.client)() as db:
        query = query_for(db, shelf.file)
    with pytest.raises(Refused) as caught:
        sites.search(query, frozenset({"ja"}))
    assert caught.value.code == "language_not_offered"
