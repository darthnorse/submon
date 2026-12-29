"""The account at OpenSubtitles.com and searches, as the pages use them."""

import json
import re
import sqlite3
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import requests
import responses
from sqlalchemy.exc import OperationalError

from api import config_in, service_of, sessions_of, signed_in
from fakes import FakeOpenSubtitles
from home import Owner, logged
from submon.api.service import Service
from submon.db.models import Provider
from submon.downloads import accounts as account_module
from submon.downloads.accounts import stored
from submon.providers import sites as provider_sites
from submon.providers.base import Candidate, FailureKind, MediaKind, ProviderFailure, Quota, Work
from submon.providers.sites import SITES
from test_subliminal_adapter import OPENSUBTITLES, os_item
from world import World

KEY, PASSWORD, TOKEN, LINK = "key-s3cret", "password-s3cret", "token-s3cret", "https://dl.example/s3cret"
ACCOUNT = {"user_name": "ann", "secret": PASSWORD}
ADDRESS = "/providers/opensubtitlescom"
NOTHING = {"problem": None, "user_name": None, "vip": False}


@dataclass
class Place(Owner):
    site: FakeOpenSubtitles
    world: World
    film: int

    def search(self, *, status: int = 201) -> Any:
        return self.ask("POST", f"/files/{self.film}/searches", {"language": "es"}, status=status)

    def stored(self) -> Provider | None:
        with sessions_of(self.client)() as db:
            return stored(db, provider_sites.OPENSUBTITLES)


def shown(place: Place) -> dict[str, Any]:
    item = place.get("/providers")["items"][0]
    assert item["id"] == "opensubtitlescom"
    assert item["is_on"] is (item["user_name"] is not None)
    return {name: item[name] for name in NOTHING}


def candidate() -> Candidate:
    work = Work(MediaKind.MOVIE, "The Matrix", 1999, imdb_id="tt0133093")
    about: dict[str, Any] = {"hearing_impaired": None, "forced": False, "matches": frozenset()}
    return Candidate("opensubtitlescom", "11", "es", "A.Release", handle=LINK, work=work, **about)


@pytest.fixture
def site() -> FakeOpenSubtitles:
    return FakeOpenSubtitles([candidate()], accepted=PASSWORD, allowance=Quota(98, 100, None))


def at(tmp_path: Path, site: FakeOpenSubtitles | None, key: str | None = KEY) -> Iterator[Place]:
    config = replace(config_in(tmp_path), opensubtitles_key=key)
    with signed_in(config, sites=site.sites if site else SITES) as client:
        world = World(sessions_of(client), tmp_path)
        world.root()
        film = world.film(name="The Matrix", year=1999, imdb_id="tt0133093").id
        yield Place(client, site or FakeOpenSubtitles([]), world, film)


@pytest.fixture
def place(tmp_path: Path, site: FakeOpenSubtitles, caplog: pytest.LogCaptureFixture) -> Iterator[Place]:
    caplog.set_level("DEBUG")
    for place in at(tmp_path, site):
        yield place
        assert "s3cret" not in "".join(place.answers)
        assert "s3cret" not in logged(caplog)


def test_an_account_is_stored_after_it_signed_in(place: Place, tmp_path: Path) -> None:
    assert shown(place) == NOTHING
    kept = {"problem": None, "user_name": "ann", "vip": True}
    assert place.ask("PUT", ADDRESS, ACCOUNT | {"vip": True})["is_on"]
    assert shown(place) == kept
    assert place.site.accounts == [(KEY, "ann", PASSWORD, True)]
    with closing(sqlite3.connect(tmp_path / "config/submon.db")) as database:
        [row] = database.execute("SELECT * FROM provider")
    assert PASSWORD.encode() not in repr(row).encode()
    place.search()
    assert len(place.site.accounts) == 1


def test_a_refused_account_is_not_stored(place: Place) -> None:
    said = place.refused("PUT", ADDRESS, ACCOUNT | {"secret": "wrong-s3cret"}, 424, "auth")
    assert "refused the user name, the password or the key" in said
    assert shown(place) == NOTHING
    place.ask("PUT", ADDRESS, ACCOUNT)
    place.refused("PUT", ADDRESS, {"user_name": "bob", "secret": "wrong-s3cret"}, 424, "auth")
    assert shown(place)["user_name"] == "ann"
    place.search()


@pytest.mark.parametrize("change", [{"secret": ""}, {"user_name": " "}, {"secret": "\ud800s3cret"}])
def test_an_incomplete_account_is_not_tried(place: Place, change: dict[str, str]) -> None:
    body = json.dumps(ACCOUNT | change)
    answer = place.client.put(f"/api/v1{ADDRESS}", content=body, headers={"Content-Type": "application/json"})
    place.answers.append(answer.text)
    assert answer.status_code == 422
    assert place.site.accounts == []


def test_a_removed_account_is_gone(place: Place) -> None:
    place.ask("PUT", ADDRESS, ACCOUNT)
    for _ in range(2):
        place.ask("DELETE", ADDRESS, status=204)
    assert shown(place) == NOTHING
    place.refused("POST", f"/files/{place.film}/searches", {"language": "es"}, 409, "no_account")


def test_without_an_app_key_nothing_can_be_entered(tmp_path: Path, site: FakeOpenSubtitles) -> None:
    for place in at(tmp_path, site, key=None):
        assert shown(place) == NOTHING | {"problem": "no_app_key"}
        place.refused("PUT", ADDRESS, ACCOUNT, 409, "no_app_key")
        place.refused("POST", f"/files/{place.film}/searches", {"language": "es"}, 409, "no_account")
        assert site.accounts == []


def test_a_search_answers_without_the_link(place: Place) -> None:
    place.ask("PUT", ADDRESS, ACCOUNT)
    found = place.search()
    assert found.keys() == {"id", "expires_at", "sites", "items"}
    assert found["sites"] == [
        {
            **{"id": "opensubtitlescom", "name": "OpenSubtitles.com", "left": 98, "limit": 100},
            **{"problem": None, "retry_at": None},
        }
    ]
    assert found["items"] == [
        {
            "id": "opensubtitlescom:11",
            "site": "OpenSubtitles.com",
            "release": "A.Release",
            "fit": "other",
            "title_only": False,
            "language": "es",
            "language_name": "Spanish",
            "apart": None,
            "hearing_impaired": None,
            "forced": False,
            "machine_translated": None,
            "trusted": None,
            "downloads": None,
        }
    ]


def test_what_cannot_be_searched(place: Place) -> None:
    place.ask("PUT", ADDRESS, ACCOUNT)
    unknown = place.world.film(name="x").id
    with sessions_of(place.client).begin() as db:
        db.connection().exec_driver_sql("DELETE FROM media_file_title WHERE media_file_id = ?", (unknown,))
    for file, language, status, code in (
        (unknown, "es", 409, "not_identified"),
        (999, "es", 404, "unknown_file"),
        (place.film, "cy", 409, "language_not_offered"),
        (place.film, "es-419", 422, "invalid_request"),
    ):
        place.refused("POST", f"/files/{file}/searches", {"language": language}, status, code)


def fail(place: Place, kind: FailureKind, retry_after: float | None = None) -> None:
    place.site.failure = ProviderFailure(kind, "failed", retry_after=retry_after)


def test_a_limit_says_when_to_try_again_and_is_kept(place: Place, monkeypatch: pytest.MonkeyPatch) -> None:
    place.ask("PUT", ADDRESS, ACCOUNT)
    fail(place, FailureKind.RATE_LIMIT, 7200)
    for _ in range(2):
        error = place.search(status=424)["error"]
        assert (error["code"], error["retryable"]) == ("rate_limit", True)
        wait = datetime.fromisoformat(error["retry_at"]) - datetime.now(UTC)
        assert wait == pytest.approx(timedelta(hours=2), abs=timedelta(seconds=30))
    assert place.site.calls == 1
    now = account_module.monotonic()
    monkeypatch.setattr(account_module, "monotonic", lambda: now + 7201)
    place.site.failure = None
    assert place.search()["items"]


@pytest.mark.parametrize(("said", "seconds"), [(None, 60), (float("inf"), 48 * 3600)])
def test_a_limit_without_a_usable_time(place: Place, said: float | None, seconds: float) -> None:
    place.ask("PUT", ADDRESS, ACCOUNT)
    fail(place, FailureKind.RATE_LIMIT, said)
    wait = datetime.fromisoformat(place.search(status=424)["error"]["retry_at"]) - datetime.now(UTC)
    assert wait == pytest.approx(timedelta(seconds=seconds), abs=timedelta(seconds=30))


def test_a_refused_account_is_marked_and_not_used_again(place: Place) -> None:
    place.ask("PUT", ADDRESS, ACCOUNT)
    fail(place, FailureKind.AUTH)
    assert place.search(status=424)["error"]["code"] == "auth"
    assert shown(place) == NOTHING | {"user_name": "ann", "problem": "auth"}
    place.site.failure = None
    place.refused("POST", f"/files/{place.film}/searches", {"language": "es"}, 409, "auth")
    assert place.site.calls == 1
    place.ask("PUT", ADDRESS, ACCOUNT)
    assert shown(place)["problem"] is None
    place.search()


@pytest.mark.parametrize(
    ("kind", "retryable"), [(FailureKind.TRANSIENT, True), (FailureKind.PERMANENT, False)]
)
def test_a_failure_is_not_an_empty_result(place: Place, kind: FailureKind, retryable: bool) -> None:
    place.ask("PUT", ADDRESS, ACCOUNT)
    fail(place, kind)
    error = place.search(status=424)["error"]
    assert (error["code"], error["retryable"], "retry_at" in error) == (kind, retryable, False)
    assert shown(place)["problem"] is None
    place.site.failure = None
    place.site.candidates = []
    assert place.search()["items"] == []


def test_a_password_that_cannot_be_read_must_be_entered_again(place: Place, tmp_path: Path) -> None:
    place.ask("PUT", ADDRESS, ACCOUNT)
    with closing(sqlite3.connect(tmp_path / "config/submon.db")) as database, database:
        database.execute("UPDATE provider SET secret = x'00'")
    assert shown(place)["problem"] == "password_lost"
    place.refused("POST", f"/files/{place.film}/searches", {"language": "es"}, 409, "password_lost")


def test_one_sign_in_at_a_time_and_other_requests_go_on(
    place: Place, monkeypatch: pytest.MonkeyPatch
) -> None:
    inside, go_on, most = threading.Semaphore(0), threading.Event(), []
    now = 0

    def quota() -> None:
        nonlocal now
        now += 1
        most.append(now)
        inside.release()
        assert go_on.wait(10)
        now -= 1

    monkeypatch.setattr(place.site, "quota", quota)
    with ThreadPoolExecutor(3) as pool:
        waiting = [pool.submit(place.client.put, f"/api/v1{ADDRESS}", json=ACCOUNT) for _ in range(3)]
        assert inside.acquire(timeout=10)
        assert shown(place) == NOTHING
        go_on.set()
        assert [each.result().status_code for each in waiting] == [200] * 3
    assert most == [1, 1, 1]


def test_waiting_for_a_turn_has_a_limit(place: Place, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(account_module, "SIGN_IN_LIMIT", 0.05)
    account = service_of(place.client).sites.account("opensubtitlescom")
    with account._asking:
        place.refused("PUT", ADDRESS, ACCOUNT, 424, "transient")


def test_an_account_removed_while_it_signs_in_stays_removed(
    place: Place, monkeypatch: pytest.MonkeyPatch
) -> None:
    def remove() -> None:
        place.ask("DELETE", ADDRESS, status=204)

    monkeypatch.setattr(place.site, "quota", remove)
    place.refused("PUT", ADDRESS, ACCOUNT, 409, "no_account")
    assert shown(place) == NOTHING


def test_the_connection_of_an_account_removed_meanwhile_is_not_kept(
    place: Place, monkeypatch: pytest.MonkeyPatch
) -> None:
    place.ask("PUT", ADDRESS, ACCOUNT)
    account = service_of(place.client).sites.account("opensubtitlescom")
    account._open = None
    real = place.site.connect

    def remove_and_connect(*values: Any) -> Any:
        place.ask("DELETE", ADDRESS, status=204)
        return real(*values)

    monkeypatch.setattr(account, "site", replace(account.site, connect=remove_and_connect))
    place.search()
    assert account._open is None


def test_removing_does_not_wait_for_a_request(place: Place) -> None:
    place.ask("PUT", ADDRESS, ACCOUNT)
    account = service_of(place.client).sites.account("opensubtitlescom")
    with account._asking:
        place.ask("DELETE", ADDRESS, status=204)
    assert shown(place) == NOTHING


@pytest.mark.parametrize(
    ("change", "status"),
    [({"user_name": "bob"}, 201), ({"vip": True}, 201), ({}, 424)],
)
def test_a_limit_is_that_of_one_account(place: Place, change: dict[str, object], status: int) -> None:
    place.ask("PUT", ADDRESS, ACCOUNT)
    fail(place, FailureKind.RATE_LIMIT, 7200)
    place.search(status=424)
    place.site.failure = None
    place.ask("DELETE", ADDRESS, status=204)
    place.ask("PUT", ADDRESS, ACCOUNT | change)
    place.search(status=status)


def test_a_busy_database_does_not_hide_what_the_provider_said(
    place: Place, monkeypatch: pytest.MonkeyPatch
) -> None:
    place.ask("PUT", ADDRESS, ACCOUNT)
    fail(place, FailureKind.AUTH)

    def busy(_: object) -> None:
        raise OperationalError("x", {}, Exception("database is locked"))

    monkeypatch.setattr(account_module, "lock_writes", busy)
    assert place.search(status=424)["error"]["code"] == "auth"


def test_without_a_way_to_change_files_there_are_no_downloads(tmp_path: Path) -> None:
    service = Service(config_in(tmp_path), worker=False)
    service.start()
    service.wait(30)
    try:
        with pytest.raises(RuntimeError, match="without a way to change files"):
            _ = service.downloads
    finally:
        service.stop()


@pytest.fixture
def web() -> Iterator[responses.RequestsMock]:
    with responses.RequestsMock(assert_all_requests_are_fired=False) as mock:
        yield mock


def echo(request: requests.PreparedRequest) -> tuple[int, dict[str, str], str]:
    return 401, {}, f"{request.body!r} {request.headers}"


def accept(web: responses.RequestsMock) -> None:
    web.post(f"{OPENSUBTITLES}/login", json={"token": TOKEN})
    data = {"allowed_downloads": 100, "remaining_downloads": 98}
    web.get(f"{OPENSUBTITLES}/infos/user", json={"data": data})
    details = {"feature_type": "Movie", "title": "The Matrix", "year": 1999, "imdb_id": 133093}
    item = os_item(1, "ea", feature_details=details, url=LINK, foreign_parts_only=False)
    web.get(f"{OPENSUBTITLES}/subtitles", json={"data": [item], "total_pages": 1})


def refuse(web: responses.RequestsMock) -> None:
    web.add_callback("POST", f"{OPENSUBTITLES}/login", callback=echo)


@pytest.mark.parametrize(("answers", "status"), [(accept, 200), (refuse, 424)])
def test_nothing_secret_is_shown_by_the_real_adapter(
    tmp_path: Path,
    web: responses.RequestsMock,
    caplog: pytest.LogCaptureFixture,
    answers: Callable[[responses.RequestsMock], None],
    status: int,
) -> None:
    caplog.set_level("DEBUG")
    answers(web)
    for place in at(tmp_path, None):
        place.ask("PUT", ADDRESS, ACCOUNT, status=status)
        shown(place)
        if status == 200:
            [item] = place.search()["items"]
            assert (item["language"], item["title_only"], item["fit"]) == ("es-419", False, "other")
            web.replace("GET", f"{OPENSUBTITLES}/subtitles", status=401, body=f"{KEY} {TOKEN}")
            assert place.search(status=424)["error"]["code"] == "auth"
        assert "s3cret" not in "".join(place.answers)
    assert "s3cret" not in logged(caplog)
    assert not re.search("s3cret", "".join(str(record.__dict__) for record in caplog.records))
