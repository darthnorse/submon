import hashlib
import io
import json
import logging
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any

import anyio.to_thread
import httpx2
import pytest
from fastapi import Body, WebSocket, WebSocketDisconnect
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError
from starlette.exceptions import HTTPException

from api import (
    ORIGIN,
    PASSWORD,
    api_routes,
    browser,
    config_in,
    running,
    service_of,
    sessions_of,
    signed_in,
)
from submon import cli
from submon.api import auth, service
from submon.api.app import create_app
from submon.api.auth import Attempts
from submon.api.errors import ApiError
from submon.api.schemas import SessionState
from submon.api.service import Background, Database, Service
from submon.config import Config, ConfigError, load_config
from submon.db.engine import lock_writes, open_database
from submon.db.migrate import MigrationFailed, migrate
from submon.db.models import Account, LoginSession, Profile, Setting

OPEN = {
    ("GET", "/api/v1/session"),
    ("POST", "/api/v1/setup"),
    ("POST", "/api/v1/login"),
    ("POST", "/api/v1/logout"),
}


@pytest.fixture(autouse=True)
def quick_password() -> None:
    """Here it is the real one."""


@pytest.fixture
def config(tmp_path: Path) -> Config:
    return config_in(tmp_path)


@pytest.fixture
def new(config: Config) -> Iterator[TestClient]:
    with running(config) as client:
        yield client


@pytest.fixture
def owner(config: Config) -> Iterator[TestClient]:
    with signed_in(config) as client:
        yield client


@pytest.fixture
def web(tmp_path: Path) -> Path:
    folder = tmp_path / "web"
    (folder / "assets").mkdir(parents=True)
    (folder / "index.html").write_text("<title>SubMon</title>")
    (folder / "assets/app-1a2b.js").write_text("start()")
    (folder / "icon.svg").write_text("<svg/>")
    (tmp_path / "secret.txt").write_text("outside")
    (folder / "link.txt").symlink_to(tmp_path / "secret.txt")
    (folder / "linked").symlink_to(tmp_path)
    return folder


def error(response: Any, status: int, code: str) -> dict[str, Any]:
    assert response.status_code == status, response.text
    body = response.json()
    assert set(body) == {"error"}
    assert set(body["error"]) == {"code", "message", "retryable", "correlation_id"}
    assert body["error"]["code"] == code
    assert body["error"]["correlation_id"]
    assert body["error"]["message"]
    assert response.headers["cache-control"] == "no-store"
    found: dict[str, Any] = body["error"]
    return found


def login(client: TestClient, password: str = PASSWORD) -> Any:
    return client.post("/api/v1/login", json={"password": password})


def state(client: TestClient) -> str:
    found: str = client.get("/api/v1/session").json()["state"]
    return found


def count_sessions(client: TestClient) -> int:
    with sessions_of(client)() as db:
        return db.scalar(select(func.count(LoginSession.id))) or 0


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(owner: TestClient) -> Clock:
    found = Clock()
    owner.app.state.attempts = Attempts(found)  # type: ignore[attr-defined]
    return found


def test_every_route_but_four_needs_a_session(new: TestClient) -> None:
    app: Any = new.app
    app.add_api_route("/api/v1/added", lambda: "seen", methods=["GET", "DELETE"])
    app.add_api_route("/api/v1/session", lambda: "seen", methods=["DELETE"])
    app.add_route("/api/v1/plain", lambda request: None, methods=["GET"])
    routes = api_routes(app)
    assert routes >= OPEN | {("DELETE", "/api/v1/added"), ("GET", "/api/v1/plain")}
    assert all(path.startswith("/api/v1/") for _, path in routes)
    for method, path in routes - OPEN:
        answer = new.request(method, re.sub(r"\{[^}]*\}", "1", path))
        assert answer.status_code == 401, (method, path)
        if method != "HEAD":
            error(answer, 401, "signed_out")
    for method, path in OPEN:
        assert new.request(method, path, json={"password": ""}).status_code != 401


def test_first_visit_sets_the_password_and_signs_in(new: TestClient) -> None:
    assert state(new) == "setup"
    error(login(new), 409, "not_set_up")
    answer = new.post("/api/v1/setup", json={"password": PASSWORD})
    assert (answer.status_code, answer.json()) == (200, {"state": "signed_in"})
    assert state(new) == "signed_in"
    error(new.post("/api/v1/setup", json={"password": "another password"}), 409, "already_set_up")
    stranger = browser(new.app)  # type: ignore[arg-type]
    assert state(stranger) == "signed_out"
    error(login(stranger, "another password"), 401, "wrong_password")
    assert login(stranger).json() == {"state": "signed_in"}
    assert state(stranger) == "signed_in"


def test_two_setups_at_once_make_one_account(new: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    both = threading.Barrier(2, timeout=10)
    real = auth.hash_password

    def together(password: str) -> str:
        both.wait()
        return real(password)

    monkeypatch.setattr(auth, "hash_password", together)
    with ThreadPoolExecutor() as pool:
        answers = list(
            pool.map(lambda name: new.post("/api/v1/setup", json={"password": name * 10}), ("a", "b"))
        )
    assert sorted(answer.status_code for answer in answers) == [200, 409]
    assert count_sessions(new) == 1


def test_database_holds_one_account(new: TestClient) -> None:
    for id in (1, 2):
        with sessions_of(new)() as db:
            db.add_all([Account(id=id, password_hash="x"), Account(password_hash="y")])
            with pytest.raises(IntegrityError):
                db.flush()


@pytest.mark.parametrize(("length", "status"), [(9, 422), (10, 200), (1024, 200), (1025, 422)])
def test_length_of_the_password(new: TestClient, length: int, status: int) -> None:
    answer = new.post("/api/v1/setup", json={"password": "å" * length})
    assert answer.status_code == status
    if status == 422:
        assert "10" in error(answer, 422, "password_length")["message"]
        assert state(new) == "setup"
    else:
        assert login(new, "å" * length).status_code == 200


def test_password_typed_on_another_system(new: TestClient) -> None:
    """macOS may send "é" as two characters."""
    new.post("/api/v1/setup", json={"password": "caf\u00e9 caf\u00e9 caf\u00e9"})
    assert login(new, "cafe\u0301 cafe\u0301 cafe\u0301").status_code == 200


def test_what_is_stored(owner: TestClient) -> None:
    token = owner.cookies["submon_session"]
    assert len(token) >= 43
    with sessions_of(owner)() as db:
        stored = db.scalars(select(Account.password_hash)).one()
        row = db.scalars(select(LoginSession)).one()
    assert stored.startswith("scrypt$131072$8$1$")
    assert PASSWORD not in stored
    assert auth.hash_password(PASSWORD) != stored
    assert row.token_hash == hashlib.sha256(token.encode()).hexdigest()
    assert abs(row.expires - datetime.now(UTC) - timedelta(days=30)) < timedelta(minutes=1)


def test_parameters_come_from_the_stored_hash() -> None:
    salt = b"0123456789abcdef"
    key = hashlib.scrypt(b"old password", salt=salt, n=1024, r=8, p=2, dklen=32)
    stored = f"scrypt$1024$8$2${salt.hex()}${key.hex()}"
    assert auth.is_password("old password", stored)
    assert not auth.is_password("new password", stored)


def test_at_most_two_passwords_are_hashed_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    lock = threading.Lock()
    now = most = 0

    def scrypt(*_: object, **__: object) -> bytes:
        nonlocal now, most
        with lock:
            now += 1
            most = max(most, now)
        time.sleep(0.05)
        with lock:
            now -= 1
        return b"key"

    monkeypatch.setattr(hashlib, "scrypt", scrypt)
    with ThreadPoolExecutor(6) as pool:
        list(pool.map(auth.hash_password, ["password"] * 6))
    assert most == 2


@pytest.mark.parametrize("origin", ["http://submon.lan", "https://submon.lan"])
def test_cookie(config: Config, origin: str) -> None:
    with running(config) as client:
        visitor = browser(client.app, origin=origin)  # type: ignore[arg-type]
        made = visitor.post("/api/v1/setup", json={"password": PASSWORD}).headers["set-cookie"]
        ended = visitor.post("/api/v1/logout").headers["set-cookie"]
    for cookie, age in ((made, 30 * 24 * 3600), (ended, 0)):
        attributes = {part.strip().lower() for part in cookie.split(";")[1:]}
        assert {"httponly", "samesite=strict", "path=/", f"max-age={age}"} <= attributes
        assert ("secure" in attributes) == origin.startswith("https")


def test_every_sign_in_has_its_own_token(owner: TestClient) -> None:
    stranger = browser(owner.app)  # type: ignore[arg-type]
    stranger.cookies.set("submon_session", "chosen-by-someone-else")
    assert state(stranger) == "signed_out"
    given = login(stranger).headers["set-cookie"].partition("=")[2].partition(";")[0]
    assert given not in ("chosen-by-someone-else", owner.cookies["submon_session"])
    assert count_sessions(owner) == 2


def test_logout_ends_the_session(owner: TestClient) -> None:
    token = owner.cookies["submon_session"]
    assert owner.post("/api/v1/logout").json() == {"state": "signed_out"}
    assert "submon_session" not in owner.cookies
    assert count_sessions(owner) == 0
    owner.cookies.set("submon_session", token)
    assert state(owner) == "signed_out"
    assert owner.post("/api/v1/logout").status_code == 200


def test_expired_session_is_refused_and_deleted_at_the_next_sign_in(owner: TestClient) -> None:
    with sessions_of(owner).begin() as db:
        db.execute(update(LoginSession).values(expires=datetime.now(UTC) - timedelta(seconds=1)))
    assert state(owner) == "signed_out"
    error(owner.get("/api/v1/anything"), 401, "signed_out")
    assert login(owner).status_code == 200
    assert count_sessions(owner) == 1


def test_five_wrong_passwords_delay_the_next(owner: TestClient, clock: Clock) -> None:
    for _ in range(5):
        error(login(owner, "wrong"), 401, "wrong_password")
    clock.now += 10.5
    answer = login(owner)
    assert error(answer, 429, "too_many_attempts")["retryable"] is True
    assert answer.headers["retry-after"] == "20"
    neighbour = browser(owner.app, address="192.0.2.2")  # type: ignore[arg-type]
    assert login(neighbour).status_code == 200

    clock.now += 20
    error(login(owner, "wrong"), 401, "wrong_password")
    error(login(owner), 429, "too_many_attempts")
    clock.now += 30
    assert login(owner).status_code == 200
    for _ in range(5):
        error(login(owner, "wrong"), 401, "wrong_password")


def test_attempts_at_the_same_time_all_count() -> None:
    attempts = Attempts(Clock())
    for _ in range(5):
        attempts.begin("a")
    with pytest.raises(ApiError):
        attempts.begin("a")


@pytest.mark.parametrize(
    ("first", "second", "same"),
    [
        ("2001:db8:1:2::1", "2001:db8:1:2:ffff::9", True),
        ("fe80::1%eth0", "fe80::2%eth0", True),
        ("2001:db8:1:2::1", "2001:db8:1:3::1", False),
        ("192.0.2.1", "192.0.2.2", False),
        ("::ffff:192.0.2.1", "::ffff:192.0.2.2", False),
        ("::ffff:192.0.2.1", "192.0.2.1", True),
    ],
)
def test_addresses_of_one_device_count_together(first: str, second: str, same: bool) -> None:
    attempts = Attempts(Clock())
    for _ in range(5):
        attempts.begin(first)
    if same:
        with pytest.raises(ApiError):
            attempts.begin(second)
        attempts.clear(second)
        attempts.begin(first)
    else:
        attempts.begin(second)


def test_attempts_of_a_limited_number_of_addresses_are_kept() -> None:
    attempts = Attempts(Clock(), most=3)
    for _ in range(5):
        attempts.begin("guesser")
    for number in range(10):
        attempts.begin(f"other {number}")
    assert len(attempts) == 3
    with pytest.raises(ApiError):
        attempts.begin("guesser")
    for number in range(10):
        for _ in range(5):
            attempts.begin(f"many {number}")
    assert len(attempts) == 3


@pytest.mark.parametrize(
    "origin",
    [
        None,
        "null",
        "",
        "http://evil.test",
        "http://submon.lan:8383",
        "http://submon.lan.evil.test",
        "http://submon.lan@evil.test",
        "http://evil.test#submon.lan",
        "http://submon.lan/",
        "submon.lan",
        "file://submon.lan",
        "http://submon.lan:x",
        "http://submon.lan http://submon.lan",
    ],
)
def test_changing_requests_need_the_origin(new: TestClient, origin: str | None) -> None:
    del new.headers["origin"]
    headers = {} if origin is None else {"Origin": origin}
    for path in ("setup", "login", "logout", "anything"):
        for method in ("POST", "PUT", "PATCH", "DELETE", "PROPFIND"):
            answer = new.request(method, f"/api/v1/{path}", json={"password": PASSWORD}, headers=headers)
            error(answer, 403, "wrong_origin")
    assert new.get("/api/v1/session", headers=headers).json() == {"state": "setup"}


@pytest.mark.parametrize(
    ("origin", "host", "same"),
    [
        ("https://nas.example", "nas.example", True),
        ("https://nas.example", "nas.example:443", True),
        ("http://NAS.example:80", "nas.example", True),
        ("http://192.168.1.2:8383", "192.168.1.2:8383", True),
        ("http://[fd00::1]:8383", "[fd00::1]:8383", True),
        ("https://nas.example:8443", "nas.example:8443", True),
        ("https://nas.example", "nas.example:80", False),
        ("http://nas.example:8384", "nas.example:8383", False),
        ("http://nas.example", "", False),
    ],
)
def test_origin_and_host(new: TestClient, origin: str, host: str, same: bool) -> None:
    answer = new.post("/api/v1/logout", headers={"Origin": origin, "Host": host})
    assert answer.status_code == (200 if same else 403)


@pytest.mark.parametrize(
    ("host", "accepted"),
    [
        *((host, True) for host in ("192.168.1.2:8383", "8.8.8.8", "[fd00::1]:8383", "192.168.1.2.")),
        *((host, True) for host in ("localhost:8383", "LocalHost.", "NAS:8383", "nas.local", "Nas.LAN.")),
        *((host, True) for host in ("nas.home", "nas.internal", "a.nas.home.arpa:8383")),
        *((host, False) for host in ("evil.test", "evil.test:8383", "EVIL.test.", "nas.local.evil.test")),
        *((host, False) for host in ("192.168.1.2.evil.test", "nas.arpa", "nas.home.arpa.test")),
    ],
)  # fmt: skip
def test_first_setup_only_at_an_address_of_the_home(new: TestClient, host: str, accepted: bool) -> None:
    """Another website can have its name lead to SubMon, and then Origin and Host are the same."""
    visitor = browser(new.app, origin=f"http://{host}")  # type: ignore[arg-type]
    headers = {"Host": host}
    answer = visitor.post("/api/v1/setup", json={"password": PASSWORD}, headers=headers)
    if accepted:
        assert answer.status_code == 200
        return
    assert "IP address" in error(answer, 403, "setup_not_here")["message"]
    assert state(new) == "setup"
    assert new.post("/api/v1/setup", json={"password": PASSWORD}).status_code == 200
    answer = visitor.post("/api/v1/login", json={"password": PASSWORD}, headers=headers)
    assert answer.status_code == 200


def test_two_origins_are_refused(new: TestClient) -> None:
    del new.headers["origin"]
    answer = new.post("/api/v1/logout", headers=[("Origin", ORIGIN), ("Origin", "http://evil.test")])
    error(answer, 403, "wrong_origin")


def test_no_other_site_is_let_in(owner: TestClient) -> None:
    answer = owner.options(
        "/api/v1/session", headers={"Origin": "http://evil.test", "Access-Control-Request-Method": "POST"}
    )
    assert not [name for name in answer.headers if name.startswith("access-control")]


def test_validation_names_the_field_and_repeats_nothing(owner: TestClient) -> None:
    def change(name: Annotated[str, Body()], amounts: Annotated[dict[str, int], Body()], page: int) -> None:
        raise AssertionError

    owner.app.post("/api/v1/change")(change)  # type: ignore[attr-defined]
    sent = {"name": ["s3cret-value"], "amounts": {"s3cret-key": "s3cret-amount"}}
    answer = owner.post("/api/v1/change?page=s3cret-page", json=sent)
    message = error(answer, 422, "invalid_request")["message"]
    assert all(field in message for field in ("name", "amounts", "page"))
    assert "s3cret" not in answer.text
    for body in ({"password": ["s3cret"]}, {"s3cret": 1}, "s3cret", {"password": "s3cret \ud800"}):
        answer = owner.post(
            "/api/v1/login", content=json.dumps(body), headers={"Content-Type": "application/json"}
        )
        error(answer, 422, "invalid_request")
        assert "s3cret" not in answer.text


@pytest.mark.parametrize("content", [b'{"password": s3cret', b'{"password": "\xff"}', b"[" * 200_000])
def test_malformed_json(new: TestClient, content: bytes) -> None:
    answer = new.post("/api/v1/login", content=content, headers={"Content-Type": "application/json"})
    assert answer.status_code in (400, 422)
    error(answer, answer.status_code, {400: "bad_request", 422: "invalid_request"}[answer.status_code])
    assert "s3cret" not in answer.text


def test_errors_of_the_framework_have_the_same_format(owner: TestClient) -> None:
    for path in ("/api", "/api/", "/api/x", "/api/v1/x", "/api/v2/session", "/api/v1/session/"):
        error(owner.get(path, headers={"Accept": "text/html"}), 404, "not_found")
    answer = owner.get("/api/v1/login")
    error(answer, 405, "method_not_allowed")
    assert answer.headers["allow"] == "POST"

    def refuse() -> None:
        raise HTTPException(418, "s3cret detail")

    owner.app.get("/api/v1/refuse")(refuse)  # type: ignore[attr-defined]
    answer = owner.get("/api/v1/refuse")
    error(answer, 418, "bad_request")
    assert "s3cret" not in answer.text


def test_large_request_is_refused(new: TestClient) -> None:
    def parts() -> Iterator[bytes]:
        yield b'{"password": "'
        for _ in range(1100):
            yield b"x" * 1000
        yield b'"}'

    headers = {"Content-Type": "application/json"}
    whole = b"".join(parts())
    for content in (whole, parts()):
        answer = new.post("/api/v1/login", content=content, headers=headers)
        assert ("content-length" in answer.request.headers) == (content is whole)
        error(answer, 413, "too_large")


def test_unexpected_error_shows_an_id_only(owner: TestClient, caplog: pytest.LogCaptureFixture) -> None:
    def fail(db: Database) -> None:
        db.execute(text("SELECT s3cret FROM nothing"))

    def crash() -> None:
        raise RuntimeError("/config/s3cret")

    owner.app.get("/api/v1/fail")(fail)  # type: ignore[attr-defined]
    owner.app.get("/api/v1/crash")(crash)  # type: ignore[attr-defined]
    for path in ("fail", "crash"):
        caplog.clear()
        answer = owner.get(f"/api/v1/{path}")
        found = error(answer, 500, "internal_error")
        assert not re.search(r"s3cret|Traceback|SELECT|\.py|/config", answer.text)
        [record] = [record for record in caplog.records if record.levelno == logging.ERROR]
        assert found["correlation_id"] in record.getMessage()
        assert record.exc_info
        assert "s3cret" in str(record.exc_info[1])


def test_log_does_not_repeat_what_a_handler_returned(
    owner: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    # Not inside the handlers: a traceback shows their lines.
    unfit: Any = {"state": "s3cret"}

    def returns() -> SessionState:
        return unfit  # type: ignore[no-any-return]

    def builds() -> SessionState:
        return SessionState.model_validate(unfit)

    for handler in (returns, builds):
        owner.app.get(f"/api/v1/{handler.__name__}")(handler)  # type: ignore[attr-defined]
        caplog.clear()
        found = error(owner.get(f"/api/v1/{handler.__name__}"), 500, "internal_error")
        assert "s3cret" not in caplog.text
        assert found["correlation_id"] in caplog.text
        assert handler.__name__ in caplog.text
        assert "literal_error" in caplog.text


def test_websocket_is_refused(owner: TestClient) -> None:
    reached = []

    async def talk(websocket: WebSocket) -> None:
        reached.append(True)
        await websocket.accept()

    owner.app.websocket("/api/v1/talk")(talk)  # type: ignore[attr-defined]
    with pytest.raises(WebSocketDisconnect), owner.websocket_connect("/api/v1/talk"):
        pass
    assert reached == []


def test_change_is_stored_before_the_answer_and_undone_by_an_error(owner: TestClient) -> None:
    def store(name: str, db: Database) -> str:
        db.add(Setting(name=name, value=1))
        db.flush()
        if name == "bad":
            raise ApiError(409, "refused", "No.")
        return name

    owner.app.put("/api/v1/store")(store)  # type: ignore[attr-defined]
    sessions = sessions_of(owner)
    seen: list[list[str]] = []
    app: Any = owner.app

    async def watch(scope: Any, receive: Any, send: Any) -> None:
        async def sending(message: Any) -> None:
            if message["type"] == "http.response.start":
                with sessions() as db:
                    names = db.scalars(select(Setting.name).where(Setting.name.in_(("good", "bad"))))
                    seen.append(list(names))
            await send(message)

        await app(scope, receive, sending)

    outside = TestClient(watch, base_url=ORIGIN, headers={"Origin": ORIGIN}, cookies=owner.cookies)
    error(outside.put("/api/v1/store?name=bad"), 409, "refused")
    assert outside.put("/api/v1/store?name=good").status_code == 200
    # The same name again fails when it is written.
    error(outside.put("/api/v1/store?name=good"), 500, "internal_error")
    assert seen == [[], ["good"], ["good"]]


def test_worker_is_there_for_handlers(owner: TestClient) -> None:
    def progress(db: Database, worker: Background) -> int:
        db.add(Setting(name="made", value=1))
        db.commit()
        worker.wake()
        return worker.progress(db).scans

    owner.app.post("/api/v1/scan")(progress)  # type: ignore[attr-defined]
    assert owner.post("/api/v1/scan").json() == 0
    with sessions_of(owner)() as db:
        assert db.scalar(select(Setting.id).where(Setting.name == "made"))


def test_busy_database(owner: TestClient) -> None:
    def write(db: Database) -> None:
        db.execute(text("PRAGMA busy_timeout=0"))
        lock_writes(db)

    owner.app.post("/api/v1/write")(write)  # type: ignore[attr-defined]
    with sessions_of(owner)() as other:
        lock_writes(other)
        assert error(owner.post("/api/v1/write"), 503, "busy")["retryable"] is True


def test_many_requests_at_once(owner: TestClient) -> None:
    """The threads of the API and the connections to the database must not wait for each other."""
    lock = threading.Lock()
    now = most = 0

    def slow(db: Database, worker: Background) -> dict[str, str]:
        nonlocal now, most
        db.scalar(select(func.count(Setting.id)))
        with lock:
            now += 1
            most = max(most, now)
        time.sleep(0.02)
        worker.progress(db)
        with lock:
            now -= 1
        return {"state": "seen"}

    for path in ("one", "two"):
        owner.app.get(f"/api/v1/{path}")(slow)  # type: ignore[attr-defined]
    paths = [f"/api/v1/{name}" for name in ("session", "one", "two")] * 40
    begin = time.monotonic()
    with ThreadPoolExecutor(len(paths)) as pool:
        answers = list(pool.map(owner.get, paths))
    assert {answer.status_code for answer in answers} == {200}
    assert time.monotonic() - begin < 15
    assert most == service.MOST_SESSIONS


def test_sessions_leave_connections_and_threads_for_others(owner: TestClient) -> None:
    async def threads() -> float:
        return anyio.to_thread.current_default_thread_limiter().total_tokens

    assert owner.portal
    pool = sessions_of(owner).kw["bind"].pool
    # The session check, the worker's threads and the artwork take connections of their own.
    assert pool.size() + pool._max_overflow >= service.MOST_SESSIONS + 5
    assert owner.portal.call(threads) > service.MOST_SESSIONS


@pytest.fixture
def halted(config: Config, monkeypatch: pytest.MonkeyPatch) -> tuple[Service, threading.Event, list[str]]:
    """One whose upgrade goes on until the event is set, and what its worker was told."""
    go = threading.Event()
    calls: list[str] = []

    def slow(config: Config) -> None:
        assert go.wait(20)
        migrate(config)

    class Fake:
        def __init__(self, *_: object) -> None:
            pass

        def start(self) -> None:
            calls.append("start")

        def stop(self, timeout: float) -> None:
            calls.append("stop")

    monkeypatch.setattr(service, "migrate", slow)
    monkeypatch.setattr(service, "Worker", Fake)
    return Service(config, worker=True), go, calls


def test_stop_while_starting(halted: tuple[Service, threading.Event, list[str]]) -> None:
    starting, go, calls = halted
    starting.start()
    stopping = threading.Thread(target=starting.stop)
    stopping.start()
    stopping.join(0.3)
    assert stopping.is_alive()
    go.set()
    stopping.join(20)
    assert not stopping.is_alive()
    assert calls == []
    assert starting.sessions.kw["bind"].pool.checkedin() == 0


def test_stop_does_not_wait_for_a_long_upgrade(
    halted: tuple[Service, threading.Event, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    starting, go, calls = halted
    monkeypatch.setattr(service, "_STOP_LIMIT", 0.1)
    starting.start()
    begin = time.monotonic()
    starting.stop()
    assert time.monotonic() - begin < 5
    go.set()
    starting.wait(20)
    assert calls == []


def test_start_that_ends_during_the_look(config: Config, monkeypatch: pytest.MonkeyPatch) -> None:
    looks = iter([("starting", "SubMon is starting.", True), None])
    problem = property(lambda self: next(looks), lambda self, value: None)
    monkeypatch.setattr(Service, "_problem", problem, raising=False)
    with pytest.raises(ApiError):
        Service(config, worker=False).check_ready()


def test_starting(config: Config, monkeypatch: pytest.MonkeyPatch) -> None:
    go = threading.Event()

    def slow(config: Config) -> None:
        assert go.wait(20)
        migrate(config)

    monkeypatch.setattr(service, "migrate", slow)
    with browser(create_app(config, worker=False)) as client:
        assert client.get("/healthz").status_code == 200
        assert error(client.get("/readyz"), 503, "starting")["retryable"] is True
        for path in ("session", "anything"):
            assert error(client.get(f"/api/v1/{path}"), 503, "starting")["retryable"] is True
        go.set()
        deadline = time.monotonic() + 20
        while client.get("/readyz").status_code != 200:
            assert time.monotonic() < deadline
        assert state(client) == "setup"
        with sessions_of(client)() as db:
            assert db.scalars(select(Profile.name)).all() == ["Default"]


@pytest.mark.parametrize("worker", [True, False])
def test_worker_runs_from_start_to_stop(
    config: Config, monkeypatch: pytest.MonkeyPatch, worker: bool
) -> None:
    calls: list[str] = []

    class Fake:
        def __init__(self, *_: object) -> None:
            pass

        def start(self) -> None:
            with open_database(config.database)() as db:
                assert db.scalar(select(func.count(Profile.id))) == 1
            calls.append("start")

        def stop(self, timeout: float) -> None:
            assert 0 < timeout <= 20
            calls.append("stop")

    monkeypatch.setattr(service, "Worker", Fake)
    with browser(create_app(config, worker=worker)) as client:
        deadline = time.monotonic() + 20
        while client.get("/readyz").status_code != 200:
            assert time.monotonic() < deadline
    assert calls == (["start", "stop"] if worker else [])


def test_failed_migration(
    config: Config, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    message = (
        f"Could not upgrade {config.database}: disk full: '{config.backups}/a.partial'. "
        f"Nothing was changed. A backup is at {config.backups / 'submon-upgrade-1.db'}. "
        f"Look at the config folder {config.folder}: x."
    )

    def fail(config: Config) -> None:
        raise MigrationFailed(message)

    monkeypatch.setattr(service, "migrate", fail)
    monkeypatch.setattr(service, "Worker", None)
    with browser(create_app(config)) as client:
        service_of(client).wait(20)
        assert client.get("/healthz").status_code == 200
        for path in ("/readyz", "/api/v1/session", "/api/v1/anything"):
            answer = client.get(path)
            found = error(answer, 503, "migration_failed")
            assert found["retryable"] is False
            assert "submon-upgrade-1.db" in found["message"]
            assert "the config folder: x" in found["message"]
            assert str(config.folder.parent) not in answer.text
    assert message in caplog.text


def test_start_that_fails_for_another_reason(
    config: Config, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def fail(path: Path, vault: object) -> None:
        raise PermissionError(13, "s3cret", str(path))

    monkeypatch.setattr(service, "open_database", fail)
    with browser(create_app(config)) as client:
        service_of(client).wait(20)
        answer = client.get("/readyz")
        error(answer, 503, "start_failed")
        assert "s3cret" not in answer.text
        assert str(config.folder) not in answer.text
    assert "s3cret" in caplog.text


def test_web_files(config: Config, web: Path) -> None:
    with running(Config(config.folder, 8383, web)) as client:
        page = {"Accept": "text/html,*/*;q=0.8"}
        for path in ("/", "/index.html", "/titles/3?q=x"):
            answer = client.get(path, headers=page)
            assert (answer.status_code, answer.text) == (200, "<title>SubMon</title>")
            assert answer.headers["cache-control"] == "no-cache"
        script = client.get("/assets/app-1a2b.js")
        assert (script.status_code, script.text) == (200, "start()")
        assert script.headers["cache-control"] == "public, max-age=31536000, immutable"
        assert client.get("/icon.svg").headers["cache-control"] == "no-cache"
        # Old files after an upgrade: the page must not be kept in their place.
        error(client.get("/assets/app-old.js"), 404, "not_found")
        assert client.get("/assets/app-old.js", headers=page).headers["cache-control"] == "no-cache"
        etag = client.get("/", headers=page).headers["etag"]
        again = client.get("/assets/app-old.js", headers=page | {"If-None-Match": etag})
        assert again.status_code == 304
        assert "cache-control" not in again.headers
        error(client.get("/api/x", headers=page), 404, "not_found")
        for answer in (script, client.get("/", headers=page), client.get("/api/v1/session"), again):
            assert answer.headers["content-security-policy"] == "default-src 'self'; frame-ancestors 'none'"
            assert answer.headers["x-content-type-options"] == "nosniff"
            assert answer.headers["referrer-policy"] == "same-origin"
        for path in ("/link.txt", "/linked/secret.txt"):
            assert "outside" not in client.get(path).text


def test_without_web_files(new: TestClient) -> None:
    answer = new.get("/")
    assert answer.status_code == 404
    assert answer.headers["content-type"].startswith("text/plain")
    assert "SUBMON_WEB" in answer.text
    error(new.get("/titles"), 404, "not_found")


def test_web_folder_without_a_page_is_refused_at_the_start(config: Config, tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="SUBMON_WEB"):
        create_app(Config(config.folder, 8383, tmp_path / "nothing"))


def test_schema_for_the_web_app(config: Config) -> None:
    app = create_app(config, worker=False)
    schema = app.openapi()
    assert {("GET", "/api/v1/session"), ("POST", "/api/v1/login")} <= {
        (method.upper(), path) for path, methods in schema["paths"].items() for method in methods
    }
    login = schema["paths"]["/api/v1/login"]["post"]["responses"]
    assert set(login) == {"200", "default"}
    assert login["default"]["content"]["application/json"]["schema"]["$ref"].endswith("/ErrorBody")
    assert schema["components"]["schemas"]["SessionState"]["properties"]["state"]["enum"] == [
        "setup",
        "signed_out",
        "signed_in",
    ]
    client = browser(app)
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 404


def reset(monkeypatch: pytest.MonkeyPatch, config: Config, typed: str) -> int:
    monkeypatch.setenv("SUBMON_CONFIG", str(config.folder))
    monkeypatch.setattr(sys, "stdin", io.StringIO(typed))
    return cli.main(["reset-password"])


def test_reset_password_ends_all_sessions(
    owner: TestClient, config: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("SUBMON_PORT", "not a port")
    assert reset(monkeypatch, config, "a new password\na new password\n") == 0
    assert "a new password" not in "".join(capsys.readouterr())
    assert state(owner) == "signed_out"
    assert count_sessions(owner) == 0
    error(login(owner), 401, "wrong_password")
    assert login(owner, "a new password").status_code == 200


@pytest.mark.parametrize("typed", ["", "short\nshort\n", "a new password\nanother password\n"])
def test_reset_password_that_is_refused_changes_nothing(
    owner: TestClient, config: Config, monkeypatch: pytest.MonkeyPatch, capsys: Any, typed: str
) -> None:
    assert reset(monkeypatch, config, typed) == 1
    assert capsys.readouterr().err.startswith("submon: ")
    assert state(owner) == "signed_in"
    assert login(owner).status_code == 200


def test_reset_password_asks_twice_at_a_terminal(
    owner: TestClient, config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Terminal(io.StringIO):
        def isatty(self) -> bool:
            return True

    monkeypatch.setenv("SUBMON_CONFIG", str(config.folder))
    monkeypatch.setattr(sys, "stdin", Terminal())
    answers = ["a new password", "a new passwort", "a new password", "a new password"]
    monkeypatch.setattr(cli, "getpass", lambda prompt: answers.pop(0))
    assert cli.main(["reset-password"]) == 1
    assert cli.main(["reset-password"]) == 0
    assert answers == []
    assert login(owner, "a new password").status_code == 200


@pytest.mark.parametrize("migrated", [True, False])
def test_reset_password_without_an_account(
    config: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], migrated: bool
) -> None:
    if migrated:
        migrate(config)
    assert reset(monkeypatch, config, "a new password\n") == 1
    assert "setup page" in capsys.readouterr().err
    assert config.database.exists() == migrated


def test_old_password_checked_during_a_reset_signs_nobody_in(
    owner: TestClient, config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = auth.is_password

    def slow(password: str, stored: str) -> bool:
        right = real(password, stored)
        assert reset(monkeypatch, config, "a new password\n") == 0
        return right

    monkeypatch.setattr(auth, "is_password", slow)
    error(login(owner), 401, "wrong_password")
    assert count_sessions(owner) == 0


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
        return port


@pytest.fixture
def serve(tmp_path: Path, web: Path) -> Iterator[Callable[..., tuple[subprocess.Popen[bytes], int]]]:
    started: list[subprocess.Popen[bytes]] = []

    def start(**more: str) -> tuple[subprocess.Popen[bytes], int]:
        port = free_port()
        environment = os.environ | {
            "SUBMON_CONFIG": str(tmp_path / "config"),
            "SUBMON_PORT": str(port),
            "SUBMON_WEB": str(web),
            **more,
        }
        with (tmp_path / "log").open("wb") as log:
            command = [
                sys.executable,
                "-c",
                "import sys; from submon.cli import main; sys.exit(main())",
                "serve",
            ]
            process = subprocess.Popen(command, env=environment, stdout=log, stderr=log)
        started.append(process)
        deadline = time.monotonic() + 60
        while True:
            assert process.poll() is None, (tmp_path / "log").read_text()
            assert time.monotonic() < deadline
            try:
                if httpx2.get(f"http://127.0.0.1:{port}/readyz").status_code == 200:
                    return process, port
            except httpx2.TransportError:
                pass
            time.sleep(0.05)

    yield start
    for process in started:
        process.kill()
        process.wait()


def raw(port: int, request: bytes) -> bytes:
    with socket.create_connection(("127.0.0.1", port), timeout=20) as connection:
        connection.sendall(request)
        connection.settimeout(20)
        return b"".join(iter(lambda: connection.recv(65536), b""))


def test_real_program(serve: Callable[[], tuple[subprocess.Popen[bytes], int]], tmp_path: Path) -> None:
    process, port = serve()
    host = b"Host: localhost\r\nConnection: close\r\nAccept: text/html\r\n\r\n"
    for path in (
        "/../secret.txt",
        "/%2e%2e/secret.txt",
        "/..%2fsecret.txt",
        "/assets/../../secret.txt",
        "/assets/..%5c..%5csecret.txt",
        "/%252e%252e/secret.txt",
        f"/{tmp_path}/secret.txt",
        f"//{tmp_path}/secret.txt",
        f"/%2f{str(tmp_path).replace('/', '%2f')}%2fsecret.txt",
        "/link.txt",
        "/linked/secret.txt",
        "/secret.txt%00.js",
        "/" + "x" * 5000,
    ):
        answer = raw(port, b"GET " + path.encode() + b" HTTP/1.1\r\n" + host)
        assert answer.startswith((b"HTTP/1.1 200", b"HTTP/1.1 404", b"HTTP/1.1 400")), answer
        assert b"outside" not in answer
    forwarded = b"GET /api/v1/x?token=s3cret HTTP/1.1\r\nX-Forwarded-For: 192.0.2.9\r\n" + host
    assert raw(port, forwarded).startswith(b"HTTP/1.1 401")

    idle = socket.create_connection(("127.0.0.1", port))
    idle.sendall(b"GET /healthz HTTP/1.1\r\nHost: localhost\r\n\r\n")
    assert idle.recv(65536).startswith(b"HTTP/1.1 200")
    unfinished = socket.create_connection(("127.0.0.1", port))
    unfinished.sendall(
        b"POST /api/v1/login HTTP/1.1\r\nHost: localhost\r\nOrigin: http://localhost\r\n"
        b"Content-Type: application/json\r\nContent-Length: 50\r\n\r\n{"
    )
    time.sleep(0.3)
    begin = time.monotonic()
    process.send_signal(signal.SIGTERM)
    process.wait(30)
    assert time.monotonic() - begin < 15
    idle.close()
    unfinished.close()
    log = (tmp_path / "log").read_text()
    assert "s3cret" not in log
    assert process.returncode in (0, -signal.SIGTERM)


def test_only_a_listed_proxy_says_who_the_visitor_is(
    serve: Callable[..., tuple[subprocess.Popen[bytes], int]],
) -> None:
    _, port = serve(SUBMON_TRUSTED_PROXIES=" 127.0.0.2, fd00::/64 ")
    host = "nas.example"

    def visit(peer: str, path: str, password: str, **headers: str) -> Any:
        headers = {name.replace("_", "-"): value for name, value in headers.items()}
        with httpx2.Client(transport=httpx2.HTTPTransport(local_address=peer)) as client:
            return client.post(
                f"http://127.0.0.1:{port}/api/v1/{path}",
                json={"password": password},
                headers={"Host": host, "Origin": f"https://{host}"} | headers,
            )

    def codes(peer: str, visitors: Iterable[str]) -> list[int]:
        return [visit(peer, "login", "wrong", X_Forwarded_For=each).status_code for each in visitors]

    home = {"Host": "localhost", "Origin": "http://localhost"}
    assert visit("127.0.0.1", "setup", PASSWORD, **home).status_code == 200
    # The proxy adds the visitor at the end. What comes before is what the visitor sent.
    forged = [f"198.51.100.{number}, 203.0.113.1" for number in range(6)]
    assert codes("127.0.0.2", forged) == [401] * 5 + [429]
    assert codes("127.0.0.2", ["203.0.113.2"]) == [401]
    assert codes("127.0.0.1", [f"198.51.100.{number}" for number in range(6)]) == [401] * 5 + [429]

    proxied = {"X_Forwarded_For": "203.0.113.3", "X_Forwarded_Proto": "https"}
    answer = visit("127.0.0.2", "login", PASSWORD, **proxied)
    assert answer.status_code == 200
    assert "secure" in answer.headers["set-cookie"].lower()
    evil = {"Origin": "https://evil.test", "X_Forwarded_Host": "evil.test"}
    error(visit("127.0.0.2", "login", PASSWORD, **proxied, **evil), 403, "wrong_origin")


@pytest.mark.parametrize("value", ["proxy", "*", "10.0.0.1/8", "10.0.0.1,,10.0.0.2", "10.0.0.1 10.0.0.2"])
def test_trusted_proxies_that_are_no_addresses_stop_the_start(
    monkeypatch: pytest.MonkeyPatch, config: Config, value: str
) -> None:
    monkeypatch.setenv("SUBMON_CONFIG", str(config.folder))
    monkeypatch.setenv("SUBMON_TRUSTED_PROXIES", value)
    monkeypatch.setattr("uvicorn.run", lambda app, **options: None)
    with pytest.raises(ConfigError, match="SUBMON_TRUSTED_PROXIES"):
        cli.main(["serve"])
    load_config(serving=False)


def test_forwarded_headers_are_not_trusted(monkeypatch: pytest.MonkeyPatch, config: Config) -> None:
    import uvicorn

    given: dict[str, Any] = {}
    monkeypatch.setattr(uvicorn, "run", lambda app, **options: given.update(options))
    monkeypatch.setenv("SUBMON_CONFIG", str(config.folder))
    monkeypatch.setenv("SUBMON_PORT", "9000")
    monkeypatch.delenv("SUBMON_WEB", raising=False)
    monkeypatch.delenv("SUBMON_TRUSTED_PROXIES", raising=False)
    assert cli.main(["serve"]) == 0
    assert given["port"] == 9000
    assert given["proxy_headers"] is False
    assert given["access_log"] is False
