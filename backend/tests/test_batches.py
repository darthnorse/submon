"""Several missing subtitles with one press: what is taken, what is left to the owner, and how it goes on."""

import shutil
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import numpy as np
import pytest
from sqlalchemy import delete, select, update
from sqlalchemy.exc import OperationalError

from api import service_of, sessions_of
from gen.subtitles import make_cues, to_srt, translate_cues
from shelf import IN_SYNC, NAME, SWEDISH, TRUTH, UNSURE, Shelf, account_of, candidate, end_waits
from submon.api.routes import batches as batch_routes
from submon.db.models import (
    Actor,
    Batch,
    BatchItem,
    Download,
    DownloadState,
    Episode,
    Event,
    Health,
    MediaFile,
    MediaFileTitle,
    MediaTitle,
    Profile,
    Root,
)
from submon.downloads import accounts as account_module
from submon.downloads import batches as batches_module
from submon.downloads import queue as queue_module
from submon.downloads import run
from submon.downloads.run import Heard
from submon.kinds import MediaKind as TitleKind
from submon.library.scan import run_scan
from submon.library.walk import Seen
from submon.profiles.coverage import refresh, save_policy
from submon.profiles.model import HearingImpaired, Policy, Rule
from submon.providers.base import FailureKind, ProviderFailure, Quota, Work
from submon.sync.service import (
    TOO_FEW_LINES,
    Reference,
    ReferenceKind,
    Suggestion,
    SyncResult,
    Verdict,
)
from submon.worker.schedule import request_scan

SPANISH = translate_cues(TRUTH, "es", seed=2)
GOOD = frozenset({"source", "release_group"})

type Say = Callable[[SyncResult], None]


@pytest.fixture(autouse=True)
def say(quick: Say) -> Say:
    return quick


@pytest.fixture(autouse=True)
def both(shelf: Shelf) -> None:
    """For Swedish and Spanish there is one good subtitle each."""
    offer(shelf, candidate("sv1", matches=GOOD), candidate("es1", "es", matches=GOOD))
    texts = {"sv": SWEDISH, "es": SPANISH}
    fetch = shelf.site.fetch
    shelf.site.fetch = (
        lambda found, *, timeout: (  # type: ignore[method-assign]
            fetch(found, timeout=timeout),
            shelf.site.content
            if shelf.site.content != b"own"
            else to_srt(texts[found.language[:2]]).encode(),
        )[1]
    )
    shelf.site.content = b"own"


def offer(shelf: Shelf, *candidates: Any) -> None:
    shelf.site.candidates = list(candidates)


def title(shelf: Shelf) -> int:
    with sessions_of(shelf.client)() as db:
        return db.scalars(select(MediaTitle.id)).first() or 0


def start(shelf: Shelf, *, status: int = 202, **body: Any) -> Any:
    asked = {"titles": [title(shelf)], "languages": ["sv", "es"], "most": 2} | body
    return shelf.ask("POST", "/batches", asked, status=status)


def again(shelf: Shelf) -> None:
    """As if the time had come for all that was put off or held up."""
    with sessions_of(shelf.client).begin() as db:
        db.execute(update(BatchItem).values(retry_at=None))
        db.execute(update(Batch).values(retry_at=None))
    end_waits(shelf)


def work(shelf: Shelf) -> dict[str, Any]:
    """Until nothing goes on. Gives what became of each language."""
    downloads = service_of(shelf.client).downloads
    for _ in range(6):
        downloads.work_off()
        shelf.settle()
        with sessions_of(shelf.client).begin() as db:
            db.execute(update(BatchItem).values(retry_at=None))
    return items(shelf)


def items(shelf: Shelf, show: str = "all") -> dict[str, Any]:
    newest = shelf.get("/batches")["items"][0]["id"]
    return {each["language"]: each for each in shelf.get(f"/batches/{newest}/items", show=show)["items"]}


def outcomes(shelf: Shelf) -> dict[str, str]:
    return {language: item["outcome"] for language, item in items(shelf).items()}


def newest(shelf: Shelf) -> Any:
    return shelf.get("/batches")["items"][0]


def test_a_film_gets_all_that_it_lacks(shelf: Shelf) -> None:
    preview = shelf.ask("POST", "/batches/preview", {"titles": [title(shelf)]})
    assert preview == {
        "languages": [
            {"language": "sv", "missing": 1, "required": True},
            {"language": "es", "missing": 1, "required": True},
        ],
        "most_each": 5,
        "not_allowed": 0,
        "under_way": 0,
        "media": ["movie"],
    }
    begun = start(shelf)
    assert (begun["name"], begun["season"], begun["counts"]["waiting"]) == ("The Matrix", None, 2)
    assert shelf.get("/progress")["subtitles"] == 2
    done = work(shelf)
    assert {language: item["outcome"] for language, item in done.items()} == {"sv": "saved", "es": "saved"}
    assert newest(shelf)["last_saved"] == [done["sv"]["place"]]
    assert set(shelf.beside) == {f"{NAME}.sv.srt", f"{NAME}.es.srt"}
    assert newest(shelf)["counts"] == {
        **{"waiting": 0, "later": 0, "working": 0, "for_you": 0},
        **{"saved": 2, "not_saved": 0},
    }
    assert shelf.get("/progress")["subtitles"] == 0
    with sessions_of(shelf.client)() as db:
        saved = db.scalars(select(Event).where(Event.kind == "subtitle_saved")).all()
        assert [event.detail["batch"] for event in saved] == [begun["id"]] * 2

    shelf.ask("POST", f"/downloads/{done['sv']['download']['id']}/undo")
    assert set(shelf.beside) == {f"{NAME}.es.srt"}
    assert outcomes(shelf) == {"sv": "undone", "es": "saved"}


def test_only_the_languages_that_were_chosen(shelf: Shelf) -> None:
    start(shelf, languages=["es"], most=1)
    assert set(work(shelf)) == {"es"}


@pytest.mark.parametrize(
    ("found", "why"),
    [
        ({"work": Work(title="The Matrix", year=1999)}, "title_only"),
        ({"machine_translated": True}, "machine_translated"),
        ({"forced": True}, "forced_only"),
    ],
)
def test_what_is_doubtful_is_not_even_fetched(shelf: Shelf, found: dict[str, Any], why: str) -> None:
    offer(shelf, replace(candidate("sv1", matches=GOOD), **found))
    start(shelf, languages=["sv"])
    unsure = work(shelf)["sv"]
    assert (unsure["outcome"], unsure["error"]) == ("unsure", why)
    assert shelf.site.fetched == []
    assert set(items(shelf, "for_you")) == {"sv"}


@pytest.mark.parametrize("matches", [frozenset(), frozenset({"source"})])
def test_one_of_another_release_is_judged_by_its_timing(
    shelf: Shelf, say: Say, matches: frozenset[str]
) -> None:
    offer(shelf, candidate("sv1", matches=matches))
    start(shelf, languages=["sv"])
    assert work(shelf)["sv"]["outcome"] == "saved"
    shelf.ask("POST", f"/downloads/{items(shelf)['sv']['download']['id']}/undo")
    shelf.settle()
    offer(shelf, candidate("sv2", matches=matches))
    say(UNSURE)
    start(shelf, languages=["sv"])
    assert work(shelf)["sv"]["outcome"] == "asking"
    assert shelf.beside == {}


def test_a_region_that_the_profile_does_not_take(shelf: Shelf) -> None:
    offer(shelf, candidate("es1", "es-ES", matches=GOOD))
    start(shelf)
    assert {language: item["outcome"] for language, item in work(shelf).items()} == {
        "sv": "nothing_found",
        "es": "unsure",
    }
    assert items(shelf)["es"]["error"] == "other_region"
    assert shelf.site.fetched == []


@pytest.mark.parametrize("said", [None, False])
def test_the_form_that_the_profile_requires(shelf: Shelf, said: bool | None) -> None:
    with sessions_of(shelf.client).begin() as db:
        profile = db.scalars(select(Profile)).one()
        rules = (Rule("sv", ("sv",)),)
        save_policy(db, profile.id, Policy(rules, hearing_impaired="require"), version=profile.version)  # type: ignore[arg-type]
        refresh(db)
    offer(shelf, candidate("sv1", matches=GOOD, hearing_impaired=said))
    start(shelf, languages=["sv"])
    unsure = work(shelf)["sv"]
    assert (unsure["outcome"], unsure["error"]) == ("unsure", "other_form")
    assert shelf.site.fetched == []


def test_the_first_that_is_sure_is_taken_and_not_the_first(shelf: Shelf) -> None:
    offer(
        shelf,
        replace(candidate("title only", same_file=True), work=Work(title="The Matrix", year=1999)),
        candidate("good", matches=GOOD),
    )
    start(shelf, languages=["sv"])
    work(shelf)
    assert shelf.site.fetched == ["good"]


def timings(monkeypatch: pytest.MonkeyPatch, shelf: Shelf, said: dict[str, SyncResult]) -> None:
    """What the comparison says of each result that is fetched."""
    monkeypatch.setattr(run, "check_timing", lambda *_, **__: said[shelf.site.fetched[-1]])


def kept(shelf: Shelf) -> int:
    """How many texts are still in the database."""
    with sessions_of(shelf.client)() as db:
        return len(db.scalars(select(Download.id).where(Download.content.is_not(None))).all())


def several(count: int) -> list[Any]:
    return [candidate(f"sv{number}", matches=GOOD) for number in range(1, count + 1)]


def test_the_next_is_tried_when_the_timing_does_not_fit(
    shelf: Shelf, monkeypatch: pytest.MonkeyPatch
) -> None:
    offer(shelf, *several(4))
    timings(monkeypatch, shelf, {"sv1": UNSURE, "sv2": UNSURE, "sv3": IN_SYNC})
    start(shelf, languages=["sv"])
    done = work(shelf)["sv"]
    assert (done["outcome"], done["others_tried"]) == ("saved", 2)
    assert shelf.site.fetched == ["sv1", "sv2", "sv3"]
    assert [each["state"] for each in shelf.get("/downloads", file=shelf.file)["items"]] == ["saved"]
    assert kept(shelf) == 0


def test_after_five_the_owner_is_asked_about_the_best(shelf: Shelf, monkeypatch: pytest.MonkeyPatch) -> None:
    likely = replace(UNSURE, confidence=0.6, suggestion=Suggestion(-2.0, 1.0, b"moved"))
    better = replace(UNSURE, confidence=0.4)
    offer(shelf, *several(7))
    timings(
        monkeypatch,
        shelf,
        {"sv1": UNSURE, "sv2": better, "sv3": likely, "sv4": UNSURE, "sv5": better},
    )
    start(shelf, languages=["sv"])
    asked = work(shelf)["sv"]
    assert (asked["outcome"], asked["others_tried"]) == ("asking", 4)
    assert asked["download"]["timing"]["suggestion"]["offset"] == -2.0
    assert shelf.site.fetched == ["sv1", "sv2", "sv3", "sv4", "sv5"]
    assert len(shelf.site.asked) == 5
    assert kept(shelf) == 1
    shelf.answer(asked["download"]["id"], "save_corrected")
    assert shelf.beside == {f"{NAME}.sv.srt": b"moved"}
    assert kept(shelf) == 0


def test_a_right_language_is_better_than_a_wrong_one(shelf: Shelf, monkeypatch: pytest.MonkeyPatch) -> None:
    offer(shelf, *several(2))
    fetch, english = shelf.site.fetch, to_srt(make_cues("en", count=140, seed=1)).encode()
    shelf.site.fetch = lambda found, *, timeout: (  # type: ignore[method-assign]
        fetch(found, timeout=timeout),
        english if found.id == "sv2" else to_srt(SWEDISH).encode(),
    )[1]
    timings(monkeypatch, shelf, {"sv1": UNSURE, "sv2": IN_SYNC})
    start(shelf, languages=["sv"])
    asked = work(shelf)["sv"]["download"]
    assert (asked["question"], shelf.site.fetched) == ("timing_unconfirmed", ["sv1", "sv2"])


@pytest.mark.parametrize(
    "result",
    [
        SyncResult(Verdict.REFUSED, None, "nothing to compare with"),
        SyncResult(Verdict.REFUSED, ReferenceKind.AUDIO, "the film could not be read fully"),
    ],
)
def test_a_video_that_nothing_can_be_compared_with_costs_one_download(
    shelf: Shelf, say: Say, result: SyncResult
) -> None:
    offer(shelf, *several(3))
    say(result)
    start(shelf, languages=["sv"])
    assert work(shelf)["sv"]["outcome"] == "asking"
    assert shelf.site.fetched == ["sv1"]


def test_what_is_no_subtitle_is_followed_by_the_next(shelf: Shelf) -> None:
    offer(shelf, *several(2))
    fetch = shelf.site.fetch
    shelf.site.fetch = lambda found, *, timeout: (  # type: ignore[method-assign]
        fetch(found, timeout=timeout),
        b"<html>" if found.id == "sv1" else to_srt(SWEDISH).encode(),
    )[1]
    start(shelf, languages=["sv"])
    assert work(shelf)["sv"]["outcome"] == "saved"
    assert shelf.site.fetched == ["sv1", "sv2"]


@pytest.mark.parametrize("kind", [FailureKind.TRANSIENT, FailureKind.PERMANENT])
@pytest.mark.parametrize("place", ["search", "fetch"])
def test_a_site_that_fails_later_does_not_lose_what_is_there(
    shelf: Shelf, say: Say, kind: FailureKind, place: str
) -> None:
    offer(shelf, *several(3))
    say(UNSURE)
    real = getattr(shelf.site, place)

    def failing(*args: Any, **kwargs: Any) -> Any:
        if shelf.site.fetched:
            raise ProviderFailure(kind, "answered 502")
        return real(*args, **kwargs)

    setattr(shelf.site, place, failing)
    start(shelf, languages=["sv"])
    for _ in range(4):
        work(shelf)
        again(shelf)
    assert work(shelf)["sv"]["outcome"] == "asking"
    assert kept(shelf) == 1


def test_a_cancelled_batch_tries_no_other(shelf: Shelf, say: Say) -> None:
    offer(shelf, *several(3))
    say(UNSURE)
    downloads = service_of(shelf.client).downloads
    batch = start(shelf, languages=["sv"])
    assert downloads.batches.step()
    shelf.ask("POST", f"/batches/{batch['id']}/cancel")
    assert work(shelf)["sv"]["outcome"] == "asking"
    assert shelf.site.fetched == ["sv1"]


def test_cancel_between_two_tries_keeps_no_text(shelf: Shelf, say: Say) -> None:
    offer(shelf, *several(3))
    say(UNSURE)
    downloads = service_of(shelf.client).downloads
    batch = start(shelf, languages=["sv"])
    assert downloads.batches.step()
    assert downloads._step()
    assert (outcomes(shelf), kept(shelf)) == ({"sv": "waiting"}, 1)
    shelf.ask("POST", f"/batches/{batch['id']}/cancel")
    assert (outcomes(shelf), kept(shelf)) == ({"sv": "cancelled"}, 0)


def test_the_tries_outlive_a_restart(shelf: Shelf, say: Say) -> None:
    offer(shelf, *several(2))
    say(UNSURE)
    downloads = service_of(shelf.client).downloads
    start(shelf, languages=["sv"])
    assert downloads.batches.step()
    assert downloads._step()
    downloads._found.clear()
    downloads.recover()
    assert work(shelf)["sv"]["outcome"] == "asking"
    assert shelf.site.fetched == ["sv1", "sv2"]


@pytest.mark.parametrize("says_little", [False, True])
def test_a_subtitle_that_cannot_be_compared_with_anything_is_followed_by_the_next(
    shelf: Shelf, monkeypatch: pytest.MonkeyPatch, says_little: bool
) -> None:
    bad = SyncResult(Verdict.REFUSED, None, TOO_FEW_LINES, bad_subtitle=True)
    offer(shelf, *several(2))
    timings(monkeypatch, shelf, {"sv1": bad, "sv2": IN_SYNC})
    if says_little:
        fetch = shelf.site.fetch
        numbers = "".join(f"{n}\n00:00:{n:02},000 --> 00:00:{n:02},900\n{n}\n\n" for n in range(1, 9))
        shelf.site.fetch = lambda found, *, timeout: (  # type: ignore[method-assign]
            fetch(found, timeout=timeout),
            numbers.encode() if found.id == "sv1" else to_srt(SWEDISH).encode(),
        )[1]
    start(shelf, languages=["sv"])
    assert work(shelf)["sv"]["outcome"] == "saved"
    assert shelf.site.fetched == ["sv1", "sv2"]


def test_what_was_no_subtitle_counts_as_a_try(shelf: Shelf, say: Say) -> None:
    offer(shelf, *several(2), candidate("es1", "es", matches=GOOD))
    fetch = shelf.site.fetch
    shelf.site.fetch = lambda found, *, timeout: (  # type: ignore[method-assign]
        fetch(found, timeout=timeout),
        b"<html>",
    )[1]
    start(shelf)
    work(shelf)
    assert shelf.site.fetched == ["sv1", "es1", "sv2"]


def test_a_new_video_does_not_begin_the_count_anew(shelf: Shelf, say: Say) -> None:
    offer(shelf, *several(9))
    say(UNSURE)
    downloads = service_of(shelf.client).downloads
    start(shelf, languages=["sv"])
    for _ in range(3):
        assert downloads.batches.step()
        assert downloads._step()
    with sessions_of(shelf.client).begin() as db:
        db.execute(update(MediaFile).values(version=MediaFile.version + 1))
    shelf.settle()
    assert work(shelf)["sv"]["outcome"] == "asking"
    # What did not fit the video before may fit this one.
    assert shelf.site.fetched == ["sv1", "sv2", "sv3", "sv1", "sv2"]


def test_what_a_stopped_batch_set_aside_can_be_tried_again(shelf: Shelf, say: Say) -> None:
    offer(shelf, *several(1))
    say(UNSURE)
    downloads = service_of(shelf.client).downloads
    batch = start(shelf, languages=["sv"])
    assert downloads.batches.step()
    assert downloads._step()
    shelf.ask("POST", f"/batches/{batch['id']}/cancel")
    start(shelf, languages=["sv"])
    done = work(shelf)["sv"]
    assert (done["outcome"], done["others_tried"]) == ("asking", 0)
    [old] = shelf.get(f"/batches/{batch['id']}/items")["items"]
    assert (old["outcome"], old["others_tried"]) == ("cancelled", 1)


def test_a_correction_of_what_another_wish_chose_is_not_used_by_itself(
    shelf: Shelf, say: Say, monkeypatch: pytest.MonkeyPatch
) -> None:
    offer(shelf, *several(2))
    say(replace(UNSURE, suggestion=Suggestion(-2.0, 1.0, b"moved")))
    downloads = service_of(shelf.client).downloads
    start(shelf, languages=["sv"])
    assert downloads.batches.step()
    assert downloads._step()
    with sessions_of(shelf.client).begin() as db:
        db.execute(update(Download).values(wish={"another": "wish"}))
    monkeypatch.setattr(batches_module, "confirmed_by_another", lambda *_: True)
    say(IN_SYNC)
    assert work(shelf)["sv"]["outcome"] == "saved"
    assert shelf.site.fetched == ["sv1", "sv2"]


def test_what_was_heard_is_forgotten_when_it_takes_too_much(
    shelf: Shelf, monkeypatch: pytest.MonkeyPatch
) -> None:
    downloads = service_of(shelf.client).downloads
    monkeypatch.setattr(queue_module, "_MOST_HEARD", 25)
    for number in range(4):
        speech = np.zeros(10, dtype=np.bool_)
        heard: Heard = {None: Reference(shelf.video, ReferenceKind.AUDIO, speech)}
        downloads._heard[Seen(shelf.video, number, 0)] = heard
        downloads._forget_heard()
    assert len(downloads._heard) == 2
    monkeypatch.setattr(queue_module, "_MOST_HEARD", 1)
    downloads._forget_heard()
    assert len(downloads._heard) == 1
    downloads._heard[Seen(shelf.video, 9, 0)] = {None: Reference(shelf.video, ReferenceKind.AUDIO)}
    downloads._forget_heard()
    assert [video.size for video in downloads._heard] == [3]


def test_each_gap_has_its_first_try_before_one_has_its_second(shelf: Shelf, say: Say) -> None:
    offer(shelf, *several(2), candidate("es1", "es", matches=GOOD))
    say(UNSURE)
    start(shelf)
    work(shelf)
    assert shelf.site.fetched == ["sv1", "es1", "sv2"]


def test_an_old_failed_one_does_not_take_what_a_newer_batch_tries(shelf: Shelf, say: Say) -> None:
    fetch = shelf.site.fetch
    refuse(shelf, FailureKind.PERMANENT, times=1)
    start(shelf, languages=["sv"])
    assert work(shelf)["sv"]["outcome"] == "failed"
    shelf.site.fetch = fetch  # type: ignore[method-assign]
    offer(shelf, *several(2))
    say(UNSURE)
    start(shelf, languages=["sv"])
    assert work(shelf)["sv"]["outcome"] == "asking"
    old = shelf.get("/batches")["items"][1]
    assert old["counts"]["not_saved"] == 1


def test_a_timing_that_is_not_confirmed_waits_for_the_owner(shelf: Shelf, say: Say) -> None:
    say(UNSURE)
    start(shelf, languages=["sv"])
    asked = work(shelf)["sv"]
    assert (asked["outcome"], asked["download"]["question"]) == ("asking", "timing_unconfirmed")
    assert shelf.beside == {}
    assert newest(shelf)["counts"]["for_you"] == 1
    shelf.answer(asked["download"]["id"], "save")
    assert outcomes(shelf) == {"sv": "saved"}


@pytest.mark.parametrize("setting", ["never", "unless_exact_file"])
def test_the_timing_is_checked_whatever_the_setting(shelf: Shelf, say: Say, setting: str) -> None:
    say(UNSURE)
    offer(shelf, candidate("sv1", same_file=True))
    shelf.ask("PATCH", "/settings", {"timing_check": setting})
    start(shelf, languages=["sv"])
    assert work(shelf)["sv"]["outcome"] == "asking"


def test_a_language_that_the_text_does_not_confirm(shelf: Shelf) -> None:
    shelf.site.content = to_srt([replace(cue, text="♪") for cue in SWEDISH]).encode()
    start(shelf, languages=["sv"])
    asked = work(shelf)["sv"]
    assert (asked["outcome"], asked["download"]["question"]) == ("asking", "language_unconfirmed")
    assert shelf.beside == {}


def test_another_language_waits_for_the_owner(shelf: Shelf) -> None:
    shelf.site.content = to_srt(make_cues("en", count=140, seed=1)).encode()
    start(shelf, languages=["sv"])
    assert work(shelf)["sv"]["download"]["question"] == "other_language"


def test_the_allowance_ends_in_the_middle(shelf: Shelf) -> None:
    fetch, fetched = shelf.site.fetch, list[str]()

    def once(found: Any, *, timeout: float) -> bytes:
        fetched.append(found.id)
        if len(fetched) == 2:
            raise ProviderFailure(FailureKind.RATE_LIMIT, "answered 406", retry_after=7200)
        return fetch(found, timeout=timeout)

    shelf.site.fetch = once  # type: ignore[method-assign]
    start(shelf)
    work(shelf)
    batch = newest(shelf)
    assert (batch["counts"]["saved"], batch["counts"]["waiting"], batch["held_by"]) == (1, 1, "rate_limit")
    left = datetime.fromisoformat(batch["retry_at"]) - datetime.now(UTC)
    assert timedelta(minutes=110) < left < timedelta(minutes=121)
    assert shelf.get("/progress")["subtitles"] == 0
    asked = len(shelf.site.asked)
    # After a restart nothing but the database knows of it.
    end_waits(shelf)
    work(shelf)
    assert (len(shelf.site.asked), fetched) == (asked, ["sv1", "es1"])
    assert all(each["error"] != "rate_limit" for each in shelf.get("/downloads", file=shelf.file)["items"])

    again(shelf)
    work(shelf)
    assert outcomes(shelf) == {"sv": "saved", "es": "saved"}
    assert fetched == ["sv1", "es1", "es1"]
    assert newest(shelf)["held_by"] is None


def test_an_allowance_that_a_download_by_hand_used_up(shelf: Shelf) -> None:
    account_of(shelf)._pauses["download"] = account_module.monotonic() + 3600
    start(shelf)
    work(shelf)
    assert (newest(shelf)["held_by"], shelf.site.asked) == ("rate_limit", [])


def test_a_restart_before_and_during_a_download(shelf: Shelf) -> None:
    downloads = service_of(shelf.client).downloads
    start(shelf)
    assert downloads.batches.step()
    assert outcomes(shelf) == {"sv": "working", "es": "waiting"}
    assert shelf.get("/progress")["subtitles"] == 2
    downloads._found.clear()
    downloads.recover()
    assert outcomes(shelf) == {"sv": "waiting", "es": "waiting"}
    assert shelf.get("/downloads", file=shelf.file)["items"] == []

    assert downloads.batches.step()
    with sessions_of(shelf.client).begin() as db:
        db.execute(update(Download).values(state=DownloadState.FETCHING))
    downloads._found.clear()
    downloads.recover()
    done = work(shelf)
    # Whether it was counted is not known, so it is not fetched once more.
    assert (done["sv"]["outcome"], done["sv"]["download"]["error"]) == ("failed", "interrupted")
    assert done["es"]["outcome"] == "saved"


def test_cancel_leaves_what_is_worked_on(shelf: Shelf) -> None:
    downloads = service_of(shelf.client).downloads
    batch = start(shelf)
    assert downloads.batches.step()
    shelf.ask("POST", f"/batches/{batch['id']}/cancel")
    work(shelf)
    assert outcomes(shelf) == {"sv": "saved", "es": "cancelled"}
    assert shelf.ask("POST", f"/batches/{batch['id']}/cancel")["counts"]["not_saved"] == 1


def test_cancel_during_the_search(shelf: Shelf) -> None:
    batch, search = start(shelf), shelf.site.search

    def cancelled(*args: Any, **kwargs: Any) -> Any:
        shelf.ask("POST", f"/batches/{batch['id']}/cancel")
        return search(*args, **kwargs)

    shelf.site.search = cancelled  # type: ignore[method-assign]
    assert {each["outcome"] for each in work(shelf).values()} == {"cancelled"}
    assert shelf.site.fetched == []


def test_what_came_by_another_way_is_left_out(shelf: Shelf) -> None:
    start(shelf)
    (shelf.folder / f"{NAME}.sv.srt").write_bytes(to_srt(SWEDISH).encode())
    with sessions_of(shelf.client).begin() as db:
        scan = request_scan(db, db.scalars(select(Root.id)).one(), Actor.OWNER).id
    run_scan(sessions_of(shelf.client), scan, stop=lambda: False)
    shelf.settle()
    done = work(shelf)
    assert (done["sv"]["outcome"], done["sv"]["error"]) == ("skipped", "not_missing")
    assert done["es"]["outcome"] == "saved"
    assert shelf.site.fetched == ["es1"]


def test_a_profile_that_wants_it_no_more_before_it_is_saved(shelf: Shelf) -> None:
    downloads = service_of(shelf.client).downloads
    start(shelf, languages=["sv"])
    fetch = shelf.site.fetch

    def changed(found: Any, *, timeout: float) -> bytes:
        with sessions_of(shelf.client).begin() as db:
            profile = db.scalars(select(Profile)).one()
            save_policy(db, profile.id, Policy((Rule("es", ("es",)),)), version=profile.version)
        return fetch(found, timeout=timeout)

    shelf.site.fetch = changed  # type: ignore[method-assign]
    downloads.work_off()
    assert shelf.beside == {}
    shelf.settle()
    downloads._not_before.clear()
    done = work(shelf)["sv"]
    assert (done["outcome"], done["download"]["error"]) == ("refused", "not_wanted")
    assert shelf.beside == {}


def test_what_the_owner_did_not_keep_is_not_fetched_again(shelf: Shelf, say: Say) -> None:
    start(shelf, languages=["sv"])
    shelf.ask("POST", f"/downloads/{work(shelf)['sv']['download']['id']}/undo")
    shelf.settle()
    start(shelf, languages=["sv"])
    none = work(shelf)["sv"]
    assert (none["outcome"], none["error"]) == ("nothing_found", "none_left")

    offer(shelf, candidate("sv1", matches=GOOD), candidate("sv2", matches=GOOD))
    say(UNSURE)
    start(shelf, languages=["sv"])
    shelf.answer(work(shelf)["sv"]["download"]["id"], "discard")
    say(IN_SYNC)
    start(shelf, languages=["sv"])
    assert work(shelf)["sv"]["outcome"] == "nothing_found"
    assert shelf.site.fetched == ["sv1", "sv2"]


def test_nothing_is_taken_twice(shelf: Shelf, say: Say) -> None:
    start(shelf)
    preview = shelf.ask("POST", "/batches/preview", {"titles": [title(shelf)]})
    assert (preview["languages"], preview["under_way"], preview["media"]) == ([], 2, [])
    assert start(shelf, status=409)["error"]["code"] == "nothing_missing"
    say(UNSURE)
    work(shelf)
    # Both ask something now.
    assert shelf.ask("POST", "/batches/preview", {"titles": [title(shelf)]})["under_way"] == 2


def test_more_is_missing_than_the_owner_agreed_to(shelf: Shelf) -> None:
    assert start(shelf, most=1, status=409)["error"]["code"] == "more_missing"
    assert shelf.get("/batches")["items"] == []


def test_a_folder_where_nothing_may_be_saved(shelf: Shelf) -> None:
    start(shelf, languages=["sv"])
    shelf.change_root(allowed_place=None)
    preview = shelf.ask("POST", "/batches/preview", {"titles": [title(shelf)]})
    assert (preview["languages"], preview["not_allowed"], preview["media"]) == ([], 2, [])
    done = work(shelf)["sv"]
    assert (done["outcome"], done["error"]) == ("failed", "not_allowed")
    assert shelf.site.asked == []


def test_a_disk_that_is_away_holds_up_only_its_own(shelf: Shelf) -> None:
    start(shelf, languages=["sv"])
    shelf.change_root(health=Health.UNAVAILABLE)
    service_of(shelf.client).downloads.work_off()
    assert (outcomes(shelf), shelf.site.asked) == ({"sv": "waiting"}, [])
    shelf.change_root(health=Health.OK)
    assert work(shelf)["sv"]["outcome"] == "saved"


def test_an_account_that_is_refused(shelf: Shelf) -> None:
    right, shelf.site.accepted = shelf.site.accepted, "another"
    start(shelf)
    work(shelf)
    batch = newest(shelf)
    assert (batch["held_by"], batch["counts"]["waiting"]) == ("auth", 2)
    again(shelf)
    work(shelf)
    assert newest(shelf)["held_by"] == "auth"
    shelf.site.accepted = right
    shelf.ask("PUT", "/providers/opensubtitlescom", {"user_name": "ann", "secret": right})
    assert {each["outcome"] for each in work(shelf).values()} == {"saved"}


def test_a_site_that_does_not_answer(shelf: Shelf) -> None:
    shelf.site.failure = ProviderFailure(FailureKind.TRANSIENT, "answered 502")
    start(shelf, languages=["sv"])
    waits = []
    for _ in range(2):
        service_of(shelf.client).downloads.work_off()
        batch = newest(shelf)
        assert (batch["held_by"], batch["counts"]["waiting"]) == ("transient", 1)
        waits.append(datetime.fromisoformat(batch["retry_at"]) - datetime.now(UTC))
        again(shelf)
    assert waits[1] > 1.5 * waits[0]
    service_of(shelf.client).downloads.work_off()
    assert (outcomes(shelf), newest(shelf)["held_by"]) == ({"sv": "failed"}, None)


def test_a_mistake_of_submon_ends_only_its_own_gap(shelf: Shelf, monkeypatch: pytest.MonkeyPatch) -> None:
    real, seen = batches_module.why_unsure, list[str]()

    def broken(found: Any, wish: Any) -> Any:
        seen.append(found.language)
        if found.language == "sv":
            raise RuntimeError
        return real(found, wish)

    monkeypatch.setattr(batches_module, "why_unsure", broken)
    start(shelf)
    done = work(shelf)
    assert (done["sv"]["outcome"], done["sv"]["error"], done["es"]["outcome"]) == (
        *("failed", "unexpected"),
        "saved",
    )


def test_an_unsure_one_is_settled_once_the_owner_found_something(shelf: Shelf) -> None:
    offer(shelf, candidate("sv1", machine_translated=True))
    start(shelf, languages=["sv"])
    assert work(shelf)["sv"]["outcome"] == "unsure"
    shelf.fetch("sv1")
    shelf.settle()
    assert outcomes(shelf) == {"sv": "settled"}
    assert newest(shelf)["counts"]["for_you"] == 0


def test_a_removed_folder_takes_its_gaps_along(shelf: Shelf) -> None:
    start(shelf)
    with sessions_of(shelf.client).begin() as db:
        db.execute(delete(Root))
    service_of(shelf.client).downloads.work_off()
    assert newest(shelf)["counts"]["waiting"] == 0


def test_a_season_has_only_its_own_episodes(shelf: Shelf) -> None:
    with sessions_of(shelf.client).begin() as db:
        film = db.get_one(MediaFile, shelf.file)
        show = MediaTitle(
            kind=TitleKind.SERIES, name="Show", year=2001, imdb_id="tt1", search_name="show", sort_name="show"
        )
        db.add(show)
        db.flush()
        for season, number in ((1, 2), (1, 1), (2, 1), (0, 1), (None, None)):
            path = f"{NAME}/S{season}E{number}.mkv".encode()
            file = MediaFile(
                **{name: getattr(film, name) for name in ("root_id", "size", "mtime_ns", "identity")},
                **{name: getattr(film, name) for name in ("probe_state", "tracks_version", "version")},
                raw_path=path,
            )
            db.add(file)
            episode = None
            if season is not None:
                episode = Episode(title_id=show.id, season=season, number=number, name=None)
                db.add(episode)
            db.flush()
            link = MediaFileTitle(media_file_id=file.id, title_id=show.id, episode_id=episode and episode.id)
            db.add(link)
        refresh(db)
        id, film_id = show.id, title(shelf)
        second = db.scalars(select(Episode.id).where(Episode.season == 1, Episode.number == 2)).one()

    def missing(**body: Any) -> int:
        gaps = shelf.ask("POST", "/batches/preview", {"titles": [id]} | body)["languages"]
        return next((each["missing"] for each in gaps if each["language"] == "sv"), 0)

    assert [missing(season=1), missing(season=2), missing(season=0), missing(season=9)] == [2, 1, 1, 0]
    assert missing() == 4
    assert missing(titles=[id, film_id]) == 5
    assert missing(titles={"kind": "movie", "without": [id]}) == 1
    batch = start(shelf, titles=[id], season=1, languages=["sv"])
    assert (batch["season"], batch["counts"]["waiting"]) == (1, 2)
    listed = shelf.get(f"/batches/{batch['id']}/items")["items"]
    assert [each["place"]["episode"] for each in listed] == [1, 2]
    shelf.ask("POST", "/batches/preview", {"titles": [id, film_id], "season": 1}, status=422)

    everything = {"kind": "show", "without": []}
    for wrong in ({"titles": [id, film_id]}, {"titles": everything}, {"titles": [id], "season": 1}):
        shelf.ask("POST", "/batches/preview", {"episode": second} | wrong, status=422)
    assert [missing(episode=second), missing(titles=[film_id], episode=second)] == [0, 0]
    shelf.ask("POST", f"/batches/{batch['id']}/cancel")
    assert [missing(episode=second), missing(titles=[film_id], episode=second)] == [1, 0]
    body = {"titles": [film_id], "episode": second, "languages": ["sv"], "most": 1}
    shelf.refused("POST", "/batches", body, 409, "nothing_missing")
    alone = start(shelf, titles=[id], episode=second, languages=["sv"], most=1)
    assert (alone["season"], alone["counts"]["waiting"]) == (1, 1)
    [item] = shelf.get(f"/batches/{alone['id']}/items")["items"]
    assert (item["place"]["season"], item["place"]["episode"]) == (1, 2)


def test_what_is_left_of_the_allowance(shelf: Shelf) -> None:
    shelf.site.allowance = Quota(12, 1000, None)
    assert shelf.get("/providers/opensubtitlescom/allowance") == {
        "left": 12,
        "limit": 1000,
        "resets_at": None,
    }


def test_the_thread_wakes_up_when_something_was_put_off(shelf: Shelf) -> None:
    batches = service_of(shelf.client).downloads.batches
    assert batches.seconds_until_next(30) == 30
    start(shelf)
    with sessions_of(shelf.client).begin() as db:
        now = datetime.now(UTC)
        db.execute(update(BatchItem).values(retry_at=now - timedelta(hours=1)))
    assert batches.seconds_until_next(30) == 30
    with sessions_of(shelf.client).begin() as db:
        db.execute(update(BatchItem).values(retry_at=datetime.now(UTC) + timedelta(seconds=5)))
    assert 0 < batches.seconds_until_next(30) <= 5


def refuse(shelf: Shelf, kind: FailureKind, *, times: int) -> list[str]:
    """The first downloads fail. Gives those that were tried."""
    fetch, tried = shelf.site.fetch, list[str]()

    def refused(found: Any, *, timeout: float) -> bytes:
        tried.append(found.id)
        if len(tried) <= times:
            raise ProviderFailure(kind, "no", retry_after=3600 if kind is FailureKind.RATE_LIMIT else None)
        return fetch(found, timeout=timeout)

    shelf.site.fetch = refused  # type: ignore[method-assign]
    return tried


def test_downloads_that_get_no_answer_do_not_use_up_the_allowance(shelf: Shelf) -> None:
    tried = refuse(shelf, FailureKind.TRANSIENT, times=1)
    start(shelf)
    work(shelf)
    batch = newest(shelf)
    # It may have been counted, so it is not tried again, and the next one waits.
    assert (tried, batch["held_by"], batch["counts"]["waiting"]) == (["sv1"], "transient", 1)
    again(shelf)
    done = work(shelf)
    assert (done["sv"]["outcome"], done["sv"]["download"]["error"]) == ("failed", "transient")
    assert done["es"]["outcome"] == "saved"
    assert tried == ["sv1", "es1"]


@pytest.mark.parametrize("is_restarted", [False, True])
def test_what_was_cancelled_does_not_come_back(shelf: Shelf, is_restarted: bool) -> None:
    downloads = service_of(shelf.client).downloads
    tried = refuse(shelf, FailureKind.RATE_LIMIT, times=1)
    batch = start(shelf)
    assert downloads.batches.step()
    shelf.ask("POST", f"/batches/{batch['id']}/cancel")
    if is_restarted:
        downloads._found.clear()
        downloads.recover()
    for _ in range(2):
        work(shelf)
        again(shelf)
    assert outcomes(shelf) == {"sv": "cancelled", "es": "cancelled"}
    assert tried == ([] if is_restarted else ["sv1"])


def test_one_by_hand_during_the_search_is_not_fetched_twice(shelf: Shelf) -> None:
    downloads, search = service_of(shelf.client).downloads, shelf.site.search
    offer(shelf, candidate("sv1", matches=GOOD), candidate("sv2"))
    by_hand = shelf.ask("POST", f"/files/{shelf.file}/searches", {"language": "sv"}, status=201)
    start(shelf, languages=["sv"])

    def meanwhile(*args: Any, **kwargs: Any) -> Any:
        body = {"search_id": by_hand["id"], "result_id": "opensubtitlescom:sv2"}
        shelf.ask("POST", "/downloads", body, status=202)
        return search(*args, **kwargs)

    shelf.site.search = meanwhile  # type: ignore[method-assign]
    assert downloads.batches.step()
    done = work(shelf)["sv"]
    assert (done["outcome"], done["error"]) == ("skipped", "under_way")
    assert shelf.site.fetched == ["sv2"]


def test_a_hold_is_told_of_every_batch(shelf: Shelf) -> None:
    shelf.site.accepted = "another"
    start(shelf, languages=["sv"])
    start(shelf, languages=["es"])
    work(shelf)
    assert [each["held_by"] for each in shelf.get("/batches")["items"]] == ["auth", "auth"]
    assert shelf.get("/progress")["subtitles"] == 0
    past = datetime.now(UTC) - timedelta(minutes=1)
    with sessions_of(shelf.client).begin() as db:
        db.execute(update(Batch).values(retry_at=past))
    work(shelf)
    until = [datetime.fromisoformat(each["retry_at"]) for each in shelf.get("/batches")["items"]]
    assert min(until) > datetime.now(UTC)


def test_a_disk_that_went_away_before_submon_noticed(shelf: Shelf) -> None:
    start(shelf, languages=["sv"])
    away = shelf.films.with_name("away")
    shelf.films.rename(away)
    service_of(shelf.client).downloads.work_off()
    waiting = items(shelf)["sv"]
    assert (waiting["outcome"], waiting["error"], shelf.site.asked) == ("waiting", "folder_away", [])
    assert shelf.get("/progress")["subtitles"] == 0
    away.rename(shelf.films)
    assert work(shelf)["sv"]["outcome"] == "saved"


def test_a_profile_that_asks_for_another_form_before_it_is_saved(shelf: Shelf) -> None:
    downloads, fetch = service_of(shelf.client).downloads, shelf.site.fetch
    start(shelf, languages=["sv"])

    def changed(found: Any, *, timeout: float) -> bytes:
        with sessions_of(shelf.client).begin() as db:
            profile = db.scalars(select(Profile)).one()
            policy = Policy((Rule("sv", ("sv",)),), hearing_impaired=HearingImpaired.REQUIRE)
            save_policy(db, profile.id, policy, version=profile.version)
            refresh(db)
        return fetch(found, timeout=timeout)

    shelf.site.fetch = changed  # type: ignore[method-assign]
    downloads.work_off()
    done = items(shelf)["sv"]
    assert (done["outcome"], done["download"]["error"], shelf.beside) == ("refused", "not_wanted", {})


def test_a_text_is_no_gap_where_only_pictures_count(shelf: Shelf) -> None:
    with sessions_of(shelf.client).begin() as db:
        profile = db.scalars(select(Profile)).one()
        policy = Policy((Rule("sv", ("sv",)),), count_text=False)
        save_policy(db, profile.id, policy, version=profile.version)
        refresh(db)
    assert shelf.ask("POST", "/batches/preview", {"titles": [title(shelf)]})["languages"] == []


def test_an_old_batch_that_waits_for_the_owner_stays_listed(
    shelf: Shelf, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(batch_routes, "_MOST_SHOWN", 1)
    offer(shelf, candidate("sv1", machine_translated=True))
    start(shelf, languages=["sv"])
    work(shelf)
    for _ in range(2):
        start(shelf, languages=["es"])
        work(shelf)
    assert [each["id"] for each in shelf.get("/batches")["items"]] == [3, 1]


def test_the_three_that_were_saved_last_are_named(shelf: Shelf) -> None:
    start(shelf)
    work(shelf)
    now = datetime.now(UTC)

    def copied(row: Any, **values: Any) -> dict[str, Any]:
        kept = {column.key: getattr(row, column.key) for column in type(row).__table__.columns}
        return {name: value for name, value in kept.items() if name != "id"} | values

    with sessions_of(shelf.client).begin() as db:
        film = db.get_one(MediaFile, shelf.file)
        item = db.scalars(select(BatchItem).limit(1)).one()
        download = db.get_one(Download, item.download_id)
        for name, minutes in (("A", 3), ("B", 1), ("C", 4), ("D", 2)):
            file = MediaFile(**copied(film, raw_path=f"{name}.mkv".encode(), path=f"{name}.mkv"))
            its = MediaTitle(kind=TitleKind.MOVIE, name=name, search_name=name, sort_name=name)
            db.add_all([file, its])
            db.flush()
            db.add(MediaFileTitle(media_file_id=file.id, title_id=its.id))
            ended = now + timedelta(minutes=minutes)
            saved = Download(**copied(download, media_file_id=file.id, ended_at=ended, batch_item_id=None))
            db.add(saved)
            db.flush()
            db.add(BatchItem(**copied(item, media_file_id=file.id, download_id=saved.id)))
    assert [place["name"] for place in newest(shelf)["last_saved"]] == ["C", "A", "D"]


def test_a_search_of_a_batch_does_not_ask_for_the_allowance(shelf: Shelf) -> None:
    shelf.site.allowance = Quota(12, 1000, None)
    results = service_of(shelf.client).downloads.batches._results
    asked = []
    quota = shelf.site.quota
    shelf.site.quota = lambda **about: (asked.append(1), quota(**about))[1]  # type: ignore[method-assign]
    results.find(shelf.file, "sv")
    assert asked == []
    results.search(shelf.file, "sv")
    assert asked == [1]


def test_the_thread_outlives_an_error_while_it_works_out_its_pause(shelf: Shelf) -> None:
    downloads = service_of(shelf.client).downloads
    calls = []

    def broken(most: float) -> float:
        calls.append(most)
        downloads._stopping.set()
        raise OperationalError("select", {}, Exception("disk I/O error"))

    downloads.batches.seconds_until_next = broken  # type: ignore[method-assign]
    downloads._stopping.clear()
    downloads._run()
    assert len(calls) == 1


def test_a_saved_file_that_somebody_removed_is_told_of_no_more(shelf: Shelf) -> None:
    start(shelf)
    work(shelf)
    assert len(shelf.get("/downloads", file=shelf.file)["items"]) == 2
    (shelf.folder / f"{NAME}.sv.srt").unlink()
    scan_the_title(shelf)
    [left] = shelf.get("/downloads", file=shelf.file)["items"]
    assert left["language"] == "es"
    undone = shelf.ask("POST", f"/downloads/{left['id']}/undo")
    assert [each["id"] for each in shelf.get("/downloads", file=shelf.file)["items"]] == [undone["id"]]


def scan_the_title(shelf: Shelf) -> list[Any]:
    scans = shelf.ask("POST", f"/titles/{title(shelf)}/scans")["items"]
    for scan in scans:
        run_scan(sessions_of(shelf.client), scan["id"], stop=lambda: False)
    shelf.settle()
    return [shelf.get(f"/scans/{scan['id']}") for scan in scans]


def test_a_scan_of_a_title_says_what_it_found(shelf: Shelf) -> None:
    (shelf.folder / f"{NAME}.sv.srt").write_bytes(to_srt(SWEDISH).encode())
    (shelf.films / "Other").mkdir()
    shutil.copy2(shelf.video, shelf.films / "Other")
    [scan] = scan_the_title(shelf)
    assert (scan["state"], scan["folders"], scan["added"]) == ("done", [NAME], 1)
    shelf.refused("POST", "/titles/99/scans", None, 404, "not_found")
    shelf.refused("GET", "/scans/99", None, 404, "not_found")
