"""What the pages are told of the subtitles that SubMon gets by itself."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select, update

from api import service_of, sessions_of
from shelf import UNSURE, Shelf
from submon.api.routes import batches as batch_routes
from submon.db.models import Batch, Event
from submon.providers.base import Quota
from test_automatic import (
    SAVED,
    later,
    more_videos,
    offer,
    on,
    say,
    start_by_hand,
    wants,
    work,
)
from test_automatic_beside import SRT, begin, good, judge
from test_timing_checks import EARLY, visible

__all__ = ["good", "judge", "on", "say"]


def root_of(shelf: Shelf) -> dict[str, Any]:
    root: dict[str, Any] = shelf.get("/roots")["items"][0]
    # Only the routes of the folders themselves tell where these are.
    shelf.answers.pop()
    return root


def standing(shelf: Shelf) -> dict[str, Any]:
    batch: dict[str, Any] = shelf.get("/batches")["items"][0]
    return batch


def counts(shelf: Shelf) -> dict[str, int]:
    return {name: number for name, number in standing(shelf)["counts"].items() if number}


def item(shelf: Shelf, show: str = "all") -> Any:
    items = shelf.get(f"/batches/{standing(shelf)['id']}/items", show=show)["items"]
    return items[0] if items else None


@pytest.mark.parametrize("get", [True, False])
def test_the_question_whether_to_get_very_many(shelf: Shelf, get: bool) -> None:
    more_videos(shelf, 99)
    root = root_of(shelf)
    path = f"/roots/{root['id']}/new-videos"
    assert root["new_videos_waiting"] is None
    error = shelf.ask("POST", path, {"get": get}, status=409)["error"]
    assert error["code"] == "nothing_to_accept"
    more_videos(shelf, 1, minutes=17)
    assert root_of(shelf)["new_videos_waiting"] == 101
    shelf.ask("POST", path, {}, status=422)
    assert shelf.ask("POST", path, {"get": get})["new_videos_waiting"] is None
    shelf.answers.pop()
    shelf.ask("POST", path, {"get": True}, status=409)
    service_of(shelf.client).downloads.work_off()
    assert bool(shelf.beside) is get
    shelf.ask("POST", "/roots/99/new-videos", {"get": get}, status=404)


def test_nothing_is_asked_where_it_is_off(shelf: Shelf) -> None:
    more_videos(shelf, 100)
    shelf.change_root(automatic_since=None)
    assert root_of(shelf)["new_videos_waiting"] is None


def test_the_list_of_a_folder(shelf: Shelf) -> None:
    work(shelf)
    batch, root = standing(shelf), root_of(shelf)
    assert (batch["root_id"], batch["name"], batch["goes_on"]) == (root["id"], root["name"], True)
    assert counts(shelf) == {"saved": 1}
    assert item(shelf)["download"]["replaced"] is False
    shelf.change_root(automatic_since=None)
    assert standing(shelf)["goes_on"] is False


def test_what_was_not_found_yet_is_tried_again_later(shelf: Shelf) -> None:
    offer(shelf)
    work(shelf)
    assert counts(shelf) == {"later": 1}
    found = item(shelf, "later")
    wait = datetime.fromisoformat(found["next_try"]) - datetime.now(UTC)
    assert timedelta(minutes=58) < wait < timedelta(minutes=61)
    assert (found["outcome"], found["download"]) == ("later", None)
    shelf.change_root(automatic_since=None)
    assert item(shelf)["next_try"] is None


@pytest.mark.parametrize("answer", ["save", "discard"])
def test_a_question_is_told_while_it_goes_on(shelf: Shelf, say: Any, answer: str) -> None:
    say(UNSURE)
    offer(shelf, "a")
    work(shelf)
    assert counts(shelf) == {"later": 1}
    later(shelf, 25)
    assert counts(shelf) == {"for_you": 1}
    asked = item(shelf, "for_you")
    assert (asked["outcome"], asked["download"]["state"]) == ("asking", "asking")
    assert asked["next_try"] is not None
    assert item(shelf, "later") is None
    shelf.answer(asked["download"]["id"], answer)
    shelf.settle()
    work(shelf)
    assert counts(shelf) == ({"saved": 1} if answer == "save" else {"later": 1})


def test_the_list_of_a_folder_is_always_listed_first(shelf: Shelf, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(batch_routes, "_MOST_SHOWN", 1)
    work(shelf)
    shelf.ask("POST", f"/downloads/{item(shelf)['download']['id']}/undo")
    shelf.settle()
    for _ in range(2):
        start_by_hand(shelf)
        work(shelf)
    listed = [each["root_id"] is None for each in shelf.get("/batches")["items"]]
    assert listed == [False, True]


def test_the_newest_of_a_folder_is_first(shelf: Shelf) -> None:
    wants(shelf, "sv", "es")
    work(shelf)
    items = shelf.get(f"/batches/{standing(shelf)['id']}/items")["items"]
    assert [each["id"] for each in items] == [2, 1]


def test_what_was_saved_last_is_named(shelf: Shelf) -> None:
    work(shelf)
    assert standing(shelf)["last_saved"] == [item(shelf)["place"]]


def test_what_was_not_saved_is_not_named(shelf: Shelf) -> None:
    offer(shelf)
    work(shelf)
    assert standing(shelf)["last_saved"] == []


def test_another_reserve_counts_at_once(shelf: Shelf) -> None:
    shelf.site.allowance = Quota(15, 1000, datetime.now(UTC) + timedelta(hours=5))
    work(shelf)
    assert (standing(shelf)["held_by"], shelf.beside) == ("reserve", {})
    shelf.ask("PATCH", "/settings", {"reserve": 10})
    work(shelf)
    assert (standing(shelf)["held_by"], set(shelf.beside)) == (None, {SAVED})


@pytest.mark.parametrize(("hours", "is_told"), [(1, True), (-1, False)])
def test_what_held_it_once_is_not_told_of_what_waits_for_its_time(
    shelf: Shelf, hours: int, is_told: bool
) -> None:
    offer(shelf)
    work(shelf)
    with sessions_of(shelf.client).begin() as db:
        until = datetime.now(UTC) + timedelta(hours=hours)
        db.execute(update(Batch).values(held_by="reserve", retry_at=until))
    assert (standing(shelf)["held_by"] == "reserve") is is_told


def test_one_that_took_the_place_of_another_says_so(shelf: Shelf, judge: Any) -> None:
    judge[EARLY] = UNSURE
    begin(shelf)
    assert set(visible(shelf)) == {SRT}
    assert item(shelf)["download"]["replaced"] is True
    with sessions_of(shelf.client)() as db:
        saved = db.scalars(select(Event).where(Event.kind == "subtitle_saved")).one()
    assert saved.detail["replaced"] is True
