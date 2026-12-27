"""Signing in with a Plex account, against a fake plex.tv and fake media servers."""

import logging
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
import requests.adapters
from httpx2 import Response
from sqlalchemy import func, select

from api import PASSWORD, browser, sessions_of
from fake_media_server import TOKEN, USER_TOKEN, FakeMediaServer, Reply, own_certificate, serving
from fake_plex_tv import ACCOUNT_TOKEN, FIRST_PIN, FakePlexTv, connection, resource
from home import OTHER_TOKEN, Home, Owner, at_home, logged, stored
from submon.api.routes import sign_in as routes
from submon.db.engine import lock_writes
from submon.db.models import Event, Root, Setting
from submon.servers import plex_account
from submon.servers.base import ServerError, ServerInfo, UntrustedCertificate
from submon.servers.plex_account import PlexAccount, PlexChoice, SignIn, SignInExpired, reach

DEAD = connection("http://127.0.0.1:1")
LOCAL, LOCAL_2, PLAIN, FAR = "https://a.test", "https://b.test", "http://a.test", "https://far.test"
SECRETS = (TOKEN, OTHER_TOKEN, USER_TOKEN, ACCOUNT_TOKEN, str(FIRST_PIN)[:-1])


@dataclass
class PlexHome(Home):
    plex: FakePlexTv

    def start(self, *, link: bool = False) -> Any:
        return self.ask("POST", "/servers/plex/sign-in", {"link": link}, status=201)

    def state(self, id: str) -> Any:
        return self.get(f"/servers/plex/sign-in/{id}")

    def signed_in(self) -> str:
        id: str = self.start()["id"]
        self.plex.allow()
        assert self.state(id)["state"] == "ready"
        return id

    def choice(self, sign_in: str, **values: object) -> dict[str, object]:
        return {"sign_in": sign_in, "server_id": "server-1"} | values

    def choose(self, sign_in: str, **values: object) -> Any:
        return self.ask("POST", "/servers/plex/choose", self.choice(sign_in, **values))


@pytest.fixture
def plex() -> Iterator[FakePlexTv]:
    with serving(FakePlexTv()) as found:
        yield found


@pytest.fixture
def home(
    tmp_path: Path, plex: FakePlexTv, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> Iterator[PlexHome]:
    """Every test ends with a look for secrets in all that was answered and logged."""
    monkeypatch.setattr(routes, "ASK_EVERY", 0.0)
    caplog.set_level(logging.DEBUG)
    with at_home(tmp_path, "plex", plex=plex.hosts) as found:
        home = PlexHome(found.client, found.fake, found.media, plex)
        plex.resources = [resource(connection(home.fake.address))]
        yield home
    log = logged(caplog)
    assert log
    for secret in SECRETS:
        assert secret not in log
        assert not any(secret in answer for answer in home.answers)


def eventually(happened: Callable[[], object]) -> None:
    deadline = time.monotonic() + 10
    while not happened():
        assert time.monotonic() < deadline
        time.sleep(0.01)


def test_a_window_of_plex(home: PlexHome) -> None:
    started = home.start()
    window = urlsplit(started["window"])
    assert (window.scheme, window.netloc, window.path) == ("https", "app.plex.tv", "/auth")
    values = {name: value for name, [value] in parse_qs(window.fragment.removeprefix("?")).items()}
    [pin] = home.plex.pins.values()
    assert values == {"clientID": pin.client, "code": pin.code, "context[device][product]": "SubMon"}
    assert started["code"] is None
    assert home.plex.asked[0].query == {"strong": "true"}

    assert home.state(started["id"]) == {
        "state": "waiting",
        "expires_at": started["expires_at"],
        "servers": [],
    }
    home.plex.allow()
    ready = home.state(started["id"])
    assert ready["state"] == "ready"
    assert ready["servers"] == [
        {"server_id": "server-1", "name": "Living room", "owned": True, "addresses": [home.fake.address]}
    ]
    assert home.get("/servers")["total"] == 0

    server = home.choose(started["id"])
    assert server == home.get("/servers")["items"][0]
    assert (server["kind"], server["address"], server["name"]) == ("plex", home.fake.address, "Living room")
    row = stored(home)
    assert row
    assert (row.token, row.server_id) == (TOKEN, "server-1")


def test_a_code_to_type(home: PlexHome) -> None:
    started = home.start(link=True)
    assert (started["window"], started["code"]) == (None, "AB00")
    assert home.plex.asked[0].query == {}
    home.plex.allow()
    assert home.state(started["id"])["state"] == "ready"
    home.choose(started["id"])


def test_what_plex_is_told(home: PlexHome) -> None:
    home.signed_in()
    home.signed_in()
    allowed = {
        *("host", "accept", "accept-encoding", "connection", "content-length", "user-agent"),
        *("x-plex-product", "x-plex-version", "x-plex-client-identifier", "x-plex-token"),
    }
    for asked in home.plex.asked:
        assert set(asked.headers) <= allowed
        assert (asked.headers["user-agent"], asked.headers["x-plex-product"]) == ("SubMon", "SubMon")
        assert asked.body == b""
        assert ("x-plex-token" in asked.headers) == asked.path.endswith("/resources")
    [client] = {asked.headers["x-plex-client-identifier"] for asked in home.plex.asked}
    with sessions_of(home.client)() as db:
        assert db.scalar(select(Setting.value).where(Setting.name == "plex_client_id")) == client
    assert len(client) >= 32


def test_sign_ins_that_start_together_have_one_client_id(home: PlexHome) -> None:
    with ThreadPoolExecutor(4) as pool:
        answers = pool.map(
            lambda _: home.client.post("/api/v1/servers/plex/sign-in", json={}).status_code, range(4)
        )
        # Each replaces the ones before it.
        assert set(answers) <= {201, 409}
    assert len({pin.client for pin in home.plex.pins.values()}) == 1


def test_plex_is_not_asked_without_a_sign_in(home: PlexHome) -> None:
    home.connect()
    home.get("/servers/1/libraries")
    assert home.plex.asked == []


def test_plex_is_asked_at_most_every_two_seconds(home: PlexHome, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.undo()
    assert routes.ASK_EVERY == 2.0
    monkeypatch.setattr(routes, "ASK_EVERY", 0.5)
    id = home.start()["id"]
    began = time.monotonic()
    while time.monotonic() - began < 1.2:
        assert home.state(id)["state"] == "waiting"
    assert 1 <= home.plex.count("GET", "/pins/") <= 3


def test_plex_is_not_asked_again_after_it_answered(home: PlexHome) -> None:
    id = home.start()["id"]
    home.plex.allow()
    home.plex.replies["resources"] = Reply(503)
    home.refused("GET", f"/servers/plex/sign-in/{id}", None, 424, "busy")
    del home.plex.replies["resources"]
    for _ in range(3):
        assert home.state(id)["state"] == "ready"
    assert (home.plex.count("GET", "/pins/"), home.plex.count("GET", "/resources")) == (1, 2)


def test_browsers_that_ask_together(home: PlexHome) -> None:
    id = home.start()["id"]
    release = threading.Event()
    home.plex.before = lambda asked: release.wait(10) and None
    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(home.state, id)
        eventually(lambda: home.plex.count("GET", "/pins/"))
        assert home.state(id)["state"] == "waiting"
        release.set()
        assert first.result()["state"] == "waiting"
    assert home.plex.count("GET", "/pins/") == 1


def test_plex_does_not_accept_the_sign_in(home: PlexHome) -> None:
    id = home.start()["id"]
    home.plex.allow()
    home.plex.replies["resources"] = Reply(401)
    home.refused("GET", f"/servers/plex/sign-in/{id}", None, 424, "refused")


def test_an_error_stays_until_plex_is_asked_again(home: PlexHome, monkeypatch: pytest.MonkeyPatch) -> None:
    id = home.start()["id"]
    home.plex.replies["pin"] = Reply(500)
    home.refused("GET", f"/servers/plex/sign-in/{id}", None, 424, "busy")
    monkeypatch.setattr(routes, "ASK_EVERY", 100.0)
    home.refused("GET", f"/servers/plex/sign-in/{id}", None, 424, "busy")
    assert home.plex.count("GET", "/pins/") == 1


@pytest.mark.parametrize(
    ("reply", "code"),
    [
        (Reply(500), "busy"),
        (Reply(429), "busy"),
        (Reply(400), "bad_answer"),
        (Reply(302, headers={"Location": "http://127.0.0.1:1/"}), "bad_answer"),
        (Reply(201, b"<html>"), "bad_answer"),
        (Reply(201, b"[]"), "bad_answer"),
        (Reply(201, b'{"id": 5}'), "bad_answer"),
        (Reply(201, b'{"id": "../5", "code": "a"}'), "bad_answer"),
    ],
)
def test_a_sign_in_that_cannot_start(home: PlexHome, reply: Reply, code: str) -> None:
    home.plex.replies["pins"] = reply
    home.refused("POST", "/servers/plex/sign-in", {}, 424, code)


def test_plex_cannot_be_reached(tmp_path: Path) -> None:
    with at_home(tmp_path) as home:
        message = home.refused("POST", "/servers/plex/sign-in", {}, 424, "unreachable")
        assert "could not be reached" in message


def test_plex_says_the_code_expired(home: PlexHome) -> None:
    id = home.start()["id"]
    home.plex.pins.clear()
    for _ in range(2):
        home.refused("GET", f"/servers/plex/sign-in/{id}", None, 410, "expired")
    home.refused("POST", "/servers/plex/choose", home.choice(id), 410, "expired")
    assert home.plex.count("GET", "/pins/") == 1


def test_a_sign_in_expires_by_itself(home: PlexHome) -> None:
    home.plex.expires_in = 1
    id = home.start()["id"]
    [entry] = home.client.app.state.sign_ins._entries.values()  # type: ignore[attr-defined]
    eventually(lambda: entry.expired)
    assert entry.account is None
    home.refused("GET", f"/servers/plex/sign-in/{id}", None, 410, "expired")
    assert home.plex.count("GET", "/pins/") == 0


def test_tokens_of_a_forgotten_choice_are_dropped(home: PlexHome, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(routes, "CHOOSE_WITHIN", 0.5)
    id = home.signed_in()
    [entry] = home.client.app.state.sign_ins._entries.values()  # type: ignore[attr-defined]
    assert entry.account is None
    eventually(lambda: entry.expired)
    assert entry.choices is None
    home.refused("POST", "/servers/plex/choose", home.choice(id), 410, "expired")


def test_time_to_choose_begins_when_plex_answered(home: PlexHome) -> None:
    home.plex.expires_in = 5
    started = home.start()
    home.plex.allow()
    assert home.state(started["id"])["expires_at"] > started["expires_at"]


def another_browser(home: Home) -> Owner:
    other = Owner(browser(home.client.app))  # type: ignore[arg-type]
    other.ask("POST", "/login", {"password": PASSWORD})
    return other


def test_a_sign_in_belongs_to_its_session(home: PlexHome) -> None:
    id = home.signed_in()
    other = another_browser(home)
    unknown = other.refused("GET", "/servers/plex/sign-in/none", None, 404, "not_found")
    assert other.refused("GET", f"/servers/plex/sign-in/{id}", None, 404, "not_found") == unknown
    assert other.refused("POST", "/servers/plex/choose", home.choice(id), 404, "not_found") == unknown
    assert stored(home) is None
    other.ask("POST", "/servers/plex/sign-in", {}, status=201)
    home.choose(id)


def test_a_new_sign_in_replaces_the_last(home: PlexHome) -> None:
    first, second = home.signed_in(), home.start()["id"]
    assert first != second
    assert len(second) >= 22
    home.refused("GET", f"/servers/plex/sign-in/{first}", None, 404, "not_found")
    assert home.state(second)["state"] == "waiting"


def test_signing_out_ends_a_sign_in(home: PlexHome) -> None:
    home.signed_in()
    home.ask("POST", "/logout")
    assert not home.client.app.state.sign_ins._entries  # type: ignore[attr-defined]


def test_no_sign_in_outlives_the_app(tmp_path: Path, plex: FakePlexTv) -> None:
    before = set(threading.enumerate())
    with at_home(tmp_path, "plex", plex=plex.hosts) as home:
        home.ask("POST", "/servers/plex/sign-in", {}, status=201)
        [entry] = home.client.app.state.sign_ins._entries.values()  # type: ignore[attr-defined]
        assert entry.timer in threading.enumerate()
    assert entry.account is None
    eventually(lambda: entry.timer not in threading.enumerate())
    assert not [each for each in set(threading.enumerate()) - before if isinstance(each, threading.Timer)]


def test_few_sign_ins_are_kept(home: PlexHome, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(routes, "_MOST_SIGN_INS", 2)
    first = home.start()["id"]
    for _ in range(2):
        another_browser(home).ask("POST", "/servers/plex/sign-in", {}, status=201)
    home.refused("GET", f"/servers/plex/sign-in/{first}", None, 404, "not_found")
    assert len(home.client.app.state.sign_ins._entries) == 2  # type: ignore[attr-defined]


def test_a_sign_in_works_once(home: PlexHome) -> None:
    id = home.signed_in()
    home.choose(id)
    home.refused("POST", "/servers/plex/choose", home.choice(id, id=1), 404, "not_found")
    home.refused("GET", f"/servers/plex/sign-in/{id}", None, 404, "not_found")


def test_choosing_twice_at_the_same_time(home: PlexHome) -> None:
    id = home.signed_in()
    release = threading.Event()
    home.fake.change = lambda asked, answer: (release.wait(10), answer)[1]
    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(home.choose, id)
        eventually(lambda: home.fake.asked)
        home.refused("POST", "/servers/plex/choose", home.choice(id), 409, "changed")
        release.set()
        assert first.result()["id"] == 1


def test_choosing_before_plex_answered(home: PlexHome) -> None:
    id = home.start()["id"]
    home.refused("POST", "/servers/plex/choose", home.choice(id), 409, "waiting")


@contextmanager
def held_choice(home: PlexHome, id: str) -> Iterator[Callable[[], Response]]:
    """A choice whose server does not answer until its result is asked for."""
    release = threading.Event()
    home.fake.change = lambda asked, answer: (release.wait(10), answer)[1]
    body = home.choice(id)
    with ThreadPoolExecutor(1) as pool:
        choosing = pool.submit(home.client.post, "/api/v1/servers/plex/choose", json=body)
        eventually(lambda: home.fake.asked)

        def result() -> Response:
            release.set()
            return choosing.result()

        try:
            yield result
        finally:
            release.set()


def test_starting_anew_while_a_choice_runs(home: PlexHome) -> None:
    with held_choice(home, home.signed_in()) as result:
        new = home.start()["id"]
        answer = result()
    assert (answer.status_code, answer.json()["error"]["code"]) == (404, "not_found")
    assert stored(home) is None
    home.plex.allow()
    assert home.state(new)["state"] == "ready"
    home.choose(new)


def test_signing_out_while_a_choice_runs(home: PlexHome) -> None:
    with held_choice(home, home.signed_in()) as result:
        home.ask("POST", "/logout")
        answer = result()
    assert (answer.status_code, answer.json()["error"]["code"]) == (401, "signed_out")
    assert stored(home) is None


def test_the_time_ends_while_a_choice_runs(home: PlexHome, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(routes, "CHOOSE_WITHIN", 0.5)
    id = home.signed_in()
    [entry] = home.client.app.state.sign_ins._entries.values()  # type: ignore[attr-defined]
    with held_choice(home, id) as result:
        eventually(lambda: entry.expired)
        answer = result()
    assert (answer.status_code, answer.json()["error"]["code"]) == (410, "expired")
    assert stored(home) is None


def test_a_choice_that_is_over_ends_only_its_own_sign_in(
    home: PlexHome, monkeypatch: pytest.MonkeyPatch
) -> None:
    new = []

    def store(*args: Any, **options: Any) -> Any:
        item = real(*args, **options)
        new.append(home.start()["id"])
        return item

    real = routes.store_server
    monkeypatch.setattr(routes, "store_server", store)
    home.choose(home.signed_in())
    assert home.state(new[0])["state"] == "waiting"


def test_signing_out_while_a_sign_in_starts(home: PlexHome) -> None:
    release = threading.Event()
    home.plex.before = lambda asked: release.wait(10) and None
    with ThreadPoolExecutor(1) as pool:
        starting = pool.submit(home.client.post, "/api/v1/servers/plex/sign-in", json={})
        eventually(lambda: home.plex.asked)
        home.ask("POST", "/logout")
        release.set()
        assert starting.result().json()["error"]["code"] == "changed"
    assert not home.client.app.state.sign_ins._entries  # type: ignore[attr-defined]


def test_signing_out_just_before_a_sign_in_starts(home: PlexHome, monkeypatch: pytest.MonkeyPatch) -> None:
    def client_id(sessions: Any) -> str:
        home.ask("POST", "/logout")
        return "client"

    monkeypatch.setattr(routes, "_client_id", client_id)
    home.refused("POST", "/servers/plex/sign-in", {}, 401, "signed_out")
    assert home.plex.asked == []
    assert not home.client.app.state.sign_ins._entries  # type: ignore[attr-defined]


@pytest.mark.parametrize("failing", [False, True])
def test_a_sign_in_that_is_replaced_while_plex_is_asked(home: PlexHome, failing: bool) -> None:
    id = home.start()["id"]
    release = threading.Event()
    home.plex.before = lambda asked: "/pins/" in asked.path and release.wait(10) and None
    if failing:
        home.plex.replies["pin"] = Reply(500)
    with ThreadPoolExecutor(1) as pool:
        polling = pool.submit(home.client.get, f"/api/v1/servers/plex/sign-in/{id}")
        eventually(lambda: home.plex.count("GET", "/pins/"))
        home.start()
        release.set()
        answer = polling.result()
    assert (answer.status_code, answer.json()["error"]["code"]) == (404, "not_found")


def test_a_poll_after_the_time_ended_meanwhile(home: PlexHome) -> None:
    id = home.start()["id"]
    sign_ins = home.client.app.state.sign_ins  # type: ignore[attr-defined]
    [entry] = sign_ins._entries.values()
    home.plex.before = lambda asked: sign_ins._expire(entry)
    home.refused("GET", f"/servers/plex/sign-in/{id}", None, 410, "expired")


def test_only_the_first_sign_in_writes(home: PlexHome) -> None:
    home.start()
    with sessions_of(home.client).begin() as db:
        lock_writes(db)
        home.start()


def test_a_server_that_requires_encryption_never_gets_the_token_in_the_clear(home: PlexHome) -> None:
    home.plex.resources[0]["httpsRequired"] = True
    id = home.signed_in()
    typed = home.choice(id, address=home.fake.address)
    message = home.refused("POST", "/servers/plex/choose", typed, 424, "encryption_required")
    assert "encrypt" in message
    host = home.fake.address.removeprefix("http://")
    home.refused("POST", "/servers/plex/choose", home.choice(id, address=host), 424, "encryption_required")
    assert TOKEN not in str(home.fake.asked)


def test_an_account_without_servers(home: PlexHome) -> None:
    home.plex.resources = [resource(connection(home.fake.address), provides="client,player")]
    id = home.signed_in()
    assert home.state(id)["servers"] == []
    home.refused("POST", "/servers/plex/choose", home.choice(id), 422, "not_listed")


def test_a_server_that_is_off_can_be_chosen_again(home: PlexHome) -> None:
    home.plex.resources = [resource(DEAD, presence=False)]
    id = home.signed_in()
    home.refused("POST", "/servers/plex/choose", home.choice(id), 424, "unreachable")
    assert stored(home) is None
    assert home.choose(id, address=home.fake.address)["address"] == home.fake.address


def test_a_server_of_somebody_else(home: PlexHome) -> None:
    home.plex.resources = [resource(connection(home.fake.address), owned=False, sourceTitle="Somebody")]
    id = home.signed_in()
    [server] = home.state(id)["servers"]
    assert server["owned"] is False
    assert "Somebody" not in str(server)
    for more in ({}, {"address": home.fake.address}):
        home.refused("POST", "/servers/plex/choose", home.choice(id, **more), 424, "not_administrator")
    assert home.fake.asked == []


def test_a_token_that_is_refused_goes_to_no_other_address(home: PlexHome) -> None:
    with serving(FakeMediaServer("plex")) as other:
        home.plex.resources = [
            resource(connection(home.fake.address), connection(other.address), accessToken=OTHER_TOKEN)
        ]
        id = home.signed_in()
        home.refused("POST", "/servers/plex/choose", home.choice(id), 424, "refused")
        assert OTHER_TOKEN in str(home.fake.asked)
        assert OTHER_TOKEN not in str(other.asked)


def test_the_token_goes_to_the_chosen_server_only(home: PlexHome) -> None:
    with serving(FakeMediaServer("plex", id="server-2")) as other, serving(FakeMediaServer("emby")) as emby:
        home.plex.resources = [
            resource(connection(other.address), connection(emby.address), connection(home.fake.address))
        ]
        id = home.signed_in()
        for wrong in (other, emby):
            choice = home.choice(id, address=wrong.address)
            home.refused("POST", "/servers/plex/choose", choice, 424, "wrong_server")
        assert home.choose(id)["address"] == home.fake.address
        assert TOKEN not in str([asked.headers for asked in (*other.asked, *emby.asked)])


def test_the_token_follows_no_redirect(home: PlexHome) -> None:
    with serving(FakeMediaServer("plex")) as other:
        home.fake.replies["/"] = Reply(302, headers={"Location": f"{other.address}/"})
        id = home.signed_in()
        home.refused("POST", "/servers/plex/choose", home.choice(id), 424, "wrong_server")
        assert other.asked == []


def test_the_token_goes_to_the_address_behind_a_redirect(home: PlexHome) -> None:
    question = "/identity"
    with (
        serving(FakeMediaServer("plex")) as final,
        serving(FakeMediaServer("plex", id="server-2")) as wrong,
    ):
        id = home.signed_in()
        for typed in ({}, {"address": home.fake.address}):
            home.fake.replies = {question: Reply(302, headers={"Location": wrong.address + question})}
            code = "wrong_server" if typed else "unreachable"
            home.refused("POST", "/servers/plex/choose", home.choice(id, **typed), 424, code)
        home.fake.replies = {question: Reply(302, headers={"Location": final.address + question})}
        assert home.choose(id)["address"] == final.address
        assert TOKEN not in str((home.fake.asked, wrong.asked))


def test_a_server_that_requires_encryption_may_send_there(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    context = own_certificate(tmp_path)
    monkeypatch.setattr(requests.adapters, "DEFAULT_CA_BUNDLE_PATH", str(tmp_path / "certificate.pem"))
    with serving(FakeMediaServer("plex")) as plain, serving(FakeMediaServer("plex"), context) as fake:
        address = fake.address.replace("http://127.0.0.1", "https://localhost")
        plain.replies = {"/identity": Reply(302, headers={"Location": f"{address}/identity"})}
        named = plain.address.replace("127.0.0.1", "localhost")
        assert reach(choice(encrypted_only=True), [named], within=20)[0] == address
        assert reach(choice(address, encrypted_only=True), [plain.address], within=20)[0] == address
        assert TOKEN not in str(plain.asked)
        fake.asked.clear()
        # Its certificate is good, and it repeats the id, but nobody says that it is the server's.
        for target in (address, fake.address, named, "http://localhost:1"):
            plain.replies = {"/identity": Reply(302, headers={"Location": f"{target}/identity"})}
            with pytest.raises(ServerError) as raised:
                reach(choice(LOCAL, encrypted_only=True), [plain.address], within=20)
            assert raised.value.code == "encryption_required"
        plain.replies = {"/identity": Reply(302, headers={"Location": f"{address}/login"})}
        with pytest.raises(ServerError) as raised:
            reach(choice(encrypted_only=True), [named], within=20)
        assert raised.value.code == "encryption_required"
        assert fake.asked == []


def test_a_certificate_behind_a_redirect_rules_out_its_plain_form(tmp_path: Path) -> None:
    with (
        serving(FakeMediaServer("plex")) as first,
        serving(FakeMediaServer("plex"), own_certificate(tmp_path)) as between,
    ):
        encrypted = between.address.replace("http:", "https:")
        first.replies = {"/identity": Reply(302, headers={"Location": f"{encrypted}/identity"})}
        with pytest.raises(ServerError, match="certificate"):
            reach(choice(), [first.address, between.address], within=20)
        assert TOKEN not in str((first.asked, between.asked))


def test_a_certificate_behind_a_redirect_rules_out_the_plain_form_of_what_was_asked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def locate(kind: Any, address: str, **_: Any) -> tuple[str, ServerInfo]:
        if address in (LOCAL, LOCAL_2):
            raise UntrustedCertificate(FAR)
        return address, ServerInfo("", "server-1")

    given: list[str] = []
    monkeypatch.setattr(plex_account, "locate", locate)
    monkeypatch.setattr(plex_account, "connect", lambda _, address, *__, **___: given.append(address))
    listed = replace(
        choice(LOCAL, LOCAL_2, PLAIN, "http://10.0.0.9"), plain_forms={LOCAL_2: "http://10.0.0.9"}
    )
    for typed in ((), (LOCAL, PLAIN)):
        with pytest.raises(ServerError):
            reach(listed, typed, within=2)
    assert given == []


@pytest.mark.parametrize("first", [LOCAL, PLAIN])
def test_a_plain_address_that_is_ruled_out_leads_nowhere_else(
    first: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def locate(kind: Any, address: str, **_: Any) -> tuple[str, ServerInfo]:
        if address != first:
            time.sleep(0.2)
        if address == LOCAL:
            raise UntrustedCertificate(LOCAL)
        return FAR, ServerInfo("", "server-1")

    given: list[str] = []
    monkeypatch.setattr(plex_account, "locate", locate)
    monkeypatch.setattr(plex_account, "connect", lambda _, address, *__, **___: given.append(address))
    with pytest.raises(ServerError, match="certificate"):
        reach(choice(), (LOCAL, PLAIN), within=2)
    assert given == []


def test_a_second_server_is_refused_before_it_is_asked(home: PlexHome) -> None:
    home.connect()
    id = home.signed_in()
    home.fake.asked.clear()
    home.refused("POST", "/servers/plex/choose", home.choice(id), 409, "one_server")
    home.refused("POST", "/servers/plex/choose", home.choice(id, id=7), 404, "not_found")
    assert home.fake.asked == []
    assert home.choose(id, id=1)["id"] == 1


def test_another_server_needs_a_confirmation(home: PlexHome) -> None:
    home.connect()
    root = home.add()
    with serving(FakeMediaServer("plex", id="server-2")) as other:
        home.plex.resources = [resource(connection(other.address), id="server-2")]
        id = home.signed_in()
        choice = home.choice(id, server_id="server-2", id=1)
        home.refused("POST", "/servers/plex/choose", choice, 409, "another_server")
        assert other.asked == []
        saved = home.ask("POST", "/servers/plex/choose", choice | {"confirm": True})
        assert [each["id"] for each in saved["roots_to_link"]] == [root]
    row = stored(home)
    assert row
    assert row.server_id == "server-2"
    with sessions_of(home.client)() as db:
        assert db.scalars(select(Root.library_id)).all() == [""]


def test_nothing_about_the_account_is_stored(home: PlexHome, tmp_path: Path) -> None:
    home.plex.resources[0] |= {"sourceTitle": "Pat Example", "publicAddress": "203.0.113.9"}
    before = [entry for entry in (tmp_path / "config").iterdir() if entry.name != "secret.key"]
    home.choose(home.signed_in())
    content = b"".join(path.read_bytes() for path in before if path.is_file())
    assert b"plex_client_id" in content
    for secret in (*SECRETS, "Pat Example", "203.0.113.9", "l0ngc0de"):
        assert secret.encode() not in content
    with sessions_of(home.client)() as db:
        assert db.scalar(select(func.count(Event.id))) == 0


def test_no_transaction_while_plex_or_the_server_is_asked(home: PlexHome) -> None:
    held = []
    pool = sessions_of(home.client).kw["bind"].pool
    home.plex.before = lambda asked: held.append(pool.checkedout())
    home.fake.change = lambda asked, answer: (held.append(pool.checkedout()), answer)[1]
    home.choose(home.signed_in())
    assert len(held) > 4
    assert set(held) == {0}


def choices(plex: FakePlexTv, *resources: Any) -> list[PlexChoice]:
    plex.resources = list(resources)
    account = PlexAccount("client", plex.hosts)
    sign_in = account.start(link=True)
    plex.allow()
    found = account.finish(sign_in)
    assert found is not None
    return found


def test_the_order_of_the_addresses(plex: FakePlexTv) -> None:
    def listed() -> list[dict[str, Any]]:
        home = {"address": "192.0.2.5", "port": 32400}
        far = {"address": "203.0.113.5", "port": 1234}
        six = {"address": "2001:db8::5", "port": 32400}
        return [
            connection("https://relay.example:8443", local=False, relay=True),
            connection("https://far.example:1234", local=False) | far,
            connection("https://home.example:32400") | home,
            connection("https://six.example:32400") | six,
        ]

    [either, encrypted] = choices(
        plex, resource(*listed()), resource(*listed(), id="server-2", httpsRequired=True)
    )
    assert either.addresses == (
        "https://home.example:32400",
        "https://six.example:32400",
        "http://192.0.2.5:32400",
        "http://[2001:db8::5]:32400",
        "https://far.example:1234",
        "https://relay.example:8443",
    )
    assert encrypted.addresses == (
        "https://home.example:32400",
        "https://six.example:32400",
        "https://far.example:1234",
        "https://relay.example:8443",
    )


def test_a_plain_address_of_a_server_without_encryption(plex: FakePlexTv) -> None:
    far = connection("http://203.0.113.5:1234", local=False)
    [plain, encrypted] = choices(plex, resource(far), resource(far, id="2", httpsRequired=True))
    assert (plain.addresses, encrypted.addresses) == (("http://203.0.113.5:1234",), ())


def test_resources_of_another_shape(plex: FakePlexTv) -> None:
    odd = {"provides": "player,server", "clientIdentifier": "7", "connections": [{"uri": 5}, {}]}
    broken = [{"provides": "server", "clientIdentifier": "8", "connections": value} for value in (5, ["x"])]
    found = choices(plex, {}, {"provides": None}, {"provides": "server"}, *broken, odd)
    assert found == [
        PlexChoice(name="Plex", server_id="7", addresses=(), encrypted_only=True, owned=False, token="")
    ]
    for answer in ({"errors": []}, ["x"]):
        with pytest.raises(ServerError) as raised:
            choices_from(plex, answer)
        assert raised.value.code == "bad_answer"


def choices_from(plex: FakePlexTv, answer: Any) -> None:
    account = PlexAccount("client", plex.hosts)
    sign_in = account.start(link=True)
    plex.allow()
    plex.resources = answer
    account.finish(sign_in)


@pytest.mark.parametrize("seconds", [None, 0, -5, "soon", 10**9])
def test_a_sign_in_always_has_an_end(plex: FakePlexTv, seconds: object) -> None:
    plex.expires_in = seconds
    left = PlexAccount("client", plex.hosts).start(link=True).expires_at.timestamp() - time.time()
    assert 60 < left <= 1800


def test_an_unknown_pin_has_expired(plex: FakePlexTv) -> None:
    account = PlexAccount("client", plex.hosts)
    sign_in = account.start(link=False)
    assert account.finish(sign_in) is None
    plex.pins.clear()
    with pytest.raises(SignInExpired):
        account.finish(sign_in)


def test_secrets_are_not_in_a_repr(plex: FakePlexTv) -> None:
    account = PlexAccount("client", plex.hosts)
    sign_in: SignIn = account.start(link=False)
    plex.allow()
    plex.resources = [resource(DEAD)]
    shown = repr([sign_in, account.finish(sign_in), account])
    assert "Living room" in shown
    assert not any(secret in shown for secret in (*SECRETS, "l0ngc0de"))


def choice(*addresses: str, encrypted_only: bool = False) -> PlexChoice:
    return PlexChoice(
        name="",
        server_id="server-1",
        addresses=addresses,
        encrypted_only=encrypted_only,
        owned=True,
        token=TOKEN,
    )


def silent() -> FakeMediaServer:
    return FakeMediaServer("plex", replies={"/identity": Reply(body=b"x" * 100, pause=1)})


def test_silent_addresses_do_not_use_up_the_time(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(plex_account, "_MOMENT", 0.3)
    with serving(FakeMediaServer("plex")) as fake, serving(silent()) as slow:
        began = time.monotonic()
        address, info = reach(choice(*(f"{slow.address}/{n}" for n in range(8)), fake.address), within=20)
        assert time.monotonic() - began < 3
        assert (address, info.name) == (fake.address, "Living room")
        assert TOKEN not in str(slow.asked)


def test_the_best_address_wins_also_when_it_is_slower() -> None:
    def slowly(asked: Any, answer: Any) -> Any:
        time.sleep(0.2)
        return answer

    with serving(FakeMediaServer("plex", change=slowly)) as best, serving(FakeMediaServer("plex")) as quick:
        assert reach(choice(best.address, quick.address), within=20)[0] == best.address
        assert TOKEN not in str(quick.asked)


def test_the_next_address_when_the_best_one_fails() -> None:
    with (
        serving(FakeMediaServer("plex", replies={"/": Reply(503)})) as failing,
        serving(FakeMediaServer("plex")) as fake,
    ):
        assert reach(choice(failing.address, fake.address), within=20)[0] == fake.address
        with pytest.raises(ServerError) as raised:
            reach(choice(failing.address), within=20)
        assert raised.value.code == "busy"


def test_a_typed_address_whose_certificate_cannot_be_verified(home: PlexHome, tmp_path: Path) -> None:
    id = home.signed_in()
    with serving(FakeMediaServer("plex"), own_certificate(tmp_path)) as between:
        choice = home.choice(id, address=between.address.removeprefix("http://"))
        message = home.refused("POST", "/servers/plex/choose", choice, 424, "unreachable")
        assert "certificate" in message
        assert "http://" in message
        assert TOKEN not in str(between.asked)
        assert home.choose(id, address=between.address)["address"] == between.address


def test_a_listed_certificate_that_cannot_be_verified_rules_out_its_plain_form(
    plex: FakePlexTv, tmp_path: Path
) -> None:
    with (
        serving(FakeMediaServer("plex"), own_certificate(tmp_path)) as between,
        serving(FakeMediaServer("plex")) as fake,
    ):
        ports = [int(each.address.rpartition(":")[2]) for each in (between, fake)]
        listed = [
            connection(f"https://localhost:{port}") | {"address": "127.0.0.1", "port": port} for port in ports
        ]
        [both, one] = choices(plex, resource(*listed), resource(listed[0], id="server-2"))
        assert both.addresses[2:] == (between.address, fake.address)
        assert reach(both, within=20)[0] == fake.address
        with pytest.raises(ServerError):
            reach(one, within=20)
        assert TOKEN not in str(between.asked)


def test_another_typed_port_of_a_machine_with_an_untrusted_certificate(tmp_path: Path) -> None:
    with (
        serving(FakeMediaServer("plex"), own_certificate(tmp_path)) as page,
        serving(FakeMediaServer("plex")) as fake,
    ):
        hosts = [each.address.removeprefix("http://") for each in (fake, page)]
        meant = [f"{scheme}://{host}" for scheme in ("https", "http") for host in hosts]
        assert reach(choice(), meant, within=20)[0] == fake.address
        fake.replies = {"/": Reply(503)}
        with pytest.raises(ServerError, match="certificate"):
            reach(choice(), meant, within=20)
        assert TOKEN not in str(page.asked)


def test_a_certificate_of_a_server_that_requires_encryption(tmp_path: Path) -> None:
    with serving(FakeMediaServer("plex"), own_certificate(tmp_path)) as fake:
        address = fake.address.replace("http:", "https:")
        with pytest.raises(ServerError, match="certificate") as raised:
            reach(choice(encrypted_only=True), [address], within=20)
    assert "http://" not in str(raised.value)
    assert "Plex's list" in str(raised.value)


def test_a_certificate_that_fails_only_later_rules_out_its_plain_form_too(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(kind: Any, address: str, token: str, *, within: float) -> Any:
        given.append(address)
        raise UntrustedCertificate(address)

    given: list[str] = []
    monkeypatch.setattr(
        plex_account, "locate", lambda _, address, **__: (address, ServerInfo("", "server-1"))
    )
    monkeypatch.setattr(plex_account, "connect", fail)
    with pytest.raises(ServerError, match="http://"):
        reach(choice(), [LOCAL, PLAIN], within=2)
    assert given == [LOCAL]


def test_reaching_a_server_ends_in_time() -> None:
    with serving(silent()) as slow:
        began = time.monotonic()
        with pytest.raises(ServerError):
            reach(choice(slow.address), within=0.5)
        with pytest.raises(ServerError):
            reach(choice(), within=0.5)
        assert time.monotonic() - began < 2


@pytest.fixture
def tried(monkeypatch: pytest.MonkeyPatch) -> Callable[..., list[tuple[str, float]]]:
    """Which addresses got the token, and the seconds each had for it."""

    def run(
        answers: Mapping[str, float | None], *failing: str, hanging: bool = False
    ) -> list[tuple[str, float]]:
        """`answers` has the seconds until each says who it is. None never does."""
        given = []

        def locate(kind: Any, address: str, *, within: float, **_: Any) -> tuple[str, ServerInfo]:
            seconds = answers[address]
            time.sleep(within if seconds is None else seconds)
            if seconds is None:
                raise ServerError("busy", "")
            return address, ServerInfo("", "server-1")

        class Server:
            def __init__(self, kind: Any, address: str, token: str, *, within: float) -> None:
                self.address, self.within = address, within
                given.append((address, within))

            def check(self) -> ServerInfo:
                if self.address in failing:
                    time.sleep(self.within if hanging else 0)
                    raise ServerError("busy", "")
                return ServerInfo("", "server-1")

        monkeypatch.setattr(plex_account, "locate", locate)
        monkeypatch.setattr(plex_account, "connect", Server)
        monkeypatch.setattr(plex_account, "_MOMENT", 0.1)
        monkeypatch.setattr(plex_account, "_PATIENCE", 0.6)
        reach(choice(*answers), within=2)
        return given

    return run


Tried = Callable[..., list[tuple[str, float]]]


def test_a_plain_address_waits_for_the_encrypted_ones(tried: Tried) -> None:
    assert [each for each, _ in tried({LOCAL: 0.4, LOCAL_2: None, PLAIN: 0, FAR: 0})] == [LOCAL]


def test_a_plain_address_when_no_encrypted_one_answers(tried: Tried) -> None:
    began = time.monotonic()
    assert [each for each, _ in tried({LOCAL: None, PLAIN: 0})] == [PLAIN]
    assert 0.6 <= time.monotonic() - began < 1.5


def test_a_plain_address_when_the_encrypted_ones_failed(tried: Tried) -> None:
    began = time.monotonic()
    assert [each for each, _ in tried({LOCAL: 0, PLAIN: 0}, LOCAL)] == [LOCAL, PLAIN]
    assert time.monotonic() - began < 0.4


def test_encrypted_addresses_wait_only_a_moment_for_each_other(tried: Tried) -> None:
    began = time.monotonic()
    assert [each for each, _ in tried({LOCAL: None, LOCAL_2: 0, PLAIN: 0})] == [LOCAL_2]
    assert time.monotonic() - began < 0.4


def test_answers_that_came_during_a_check_count_before_a_plain_address(tried: Tried) -> None:
    given = tried({LOCAL: 0.1, LOCAL_2: 0.3, PLAIN: 0}, LOCAL, hanging=True)
    assert given[0][1] > 0.5, "the check must outlast the patience for encrypted addresses"
    assert [each for each, _ in given] == [LOCAL, LOCAL_2]


def test_an_address_that_hangs_later_leaves_time_for_the_others(tried: Tried) -> None:
    [(first, share), (second, rest)] = tried({LOCAL: 0, LOCAL_2: 0}, LOCAL)
    assert (first, second) == (LOCAL, LOCAL_2)
    assert share <= 1 < rest


def test_every_address_reports_what_happened(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(*args: object, **options: object) -> ServerInfo:
        raise RuntimeError("unexpected")

    monkeypatch.setattr(plex_account, "locate", broken)
    began = time.monotonic()
    with pytest.raises(ServerError):
        reach(choice(LOCAL), within=5)
    assert time.monotonic() - began < 1
    assert "unexpected" in caplog.text


@pytest.mark.parametrize("host", ["a..b", "a" * 64 + ".test"])
def test_a_listed_name_that_cannot_exist(host: str) -> None:
    began = time.monotonic()
    with pytest.raises(ServerError):
        reach(choice(f"https://{host}:1"), within=5)
    assert time.monotonic() - began < 1
