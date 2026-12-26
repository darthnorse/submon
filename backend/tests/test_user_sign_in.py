"""Signing in to Jellyfin and Emby with a user name and password, against fake servers."""

import json
import logging
import re
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import func, select

from api import sessions_of
from fake_media_server import TOKEN, USER_TOKEN, FakeMediaServer, FakeUser, Reply, own_certificate, serving
from home import Home, at_home, logged, read_server
from submon.api.routes import servers as server_routes
from submon.db.models import Event, Identity, MediaFile, MediaServer, Root
from submon.kinds import ServerKind
from submon.servers.base import ServerError
from submon.servers.user_sign_in import sign_in

USER = "pat-example"
RIGHT = 'r1ght "pass\\word" ñ'
WRONG = "wr0ng password"
PATH = "/Users/AuthenticateByName"


@pytest.fixture(params=["jellyfin", "emby"])
def home(request: pytest.FixtureRequest, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> Iterator[Home]:
    """Every test ends with a look for secrets in all that was answered and logged."""
    caplog.set_level(logging.DEBUG)
    with at_home(tmp_path, request.param) as found:
        found.fake.users = {USER: FakeUser(RIGHT)}
        yield found
    log = logged(caplog)
    assert log
    for secret in (TOKEN, USER_TOKEN, RIGHT, json.dumps(RIGHT)[1:-1], "r1ght", WRONG, USER):
        assert secret not in log
        assert not any(secret in answer for answer in found.answers)
    posts = [asked.path for asked in found.fake.asked if asked.method != "GET"]
    assert set(posts) <= {PATH}


def body(home: Home, **values: object) -> dict[str, object]:
    given = {"kind": home.fake.kind, "address": home.fake.address, "username": USER, "password": RIGHT}
    return given | values


def signed_in(home: Home, **values: object) -> Any:
    return home.ask("POST", "/servers/sign-in", body(home, **values))


def refused(home: Home, status: int, code: str, **values: object) -> str:
    return home.refused("POST", "/servers/sign-in", body(home, **values), status, code)


def stored(home: Home) -> MediaServer | None:
    with sessions_of(home.client)() as db:
        return db.scalars(select(MediaServer)).one_or_none()


def attempts(fake: FakeMediaServer) -> int:
    return sum(asked.path == PATH for asked in fake.asked)


def device(headers: dict[str, str]) -> str:
    found = re.search(r'DeviceId="([^"]+)"', headers["authorization"])
    assert found
    return found[1]


def test_the_right_password(home: Home, tmp_path: Path) -> None:
    server = signed_in(home, address=home.fake.address.removeprefix("http://"))
    assert server == home.get("/servers")["items"][0]
    assert (server["address"], server["token_stored"]) == (home.fake.address, True)
    row = stored(home)
    assert row
    assert (row.token, row.server_id) == (f"{USER_TOKEN}-0", "server-1")
    assert attempts(home.fake) == 1
    assert home.get("/servers/1/libraries")["total"] == 2
    files = [path for path in (tmp_path / "config").iterdir() if path.is_file()]
    content = b"".join(path.read_bytes() for path in files)
    for secret in (USER, "r1ght", USER_TOKEN):
        assert secret.encode() not in content
    with sessions_of(home.client)() as db:
        assert db.scalar(select(func.count(Event.id))) == 0


def test_the_server_is_asked_what_it_is_before_it_gets_the_password(home: Home) -> None:
    signed_in(home)
    first, *others = home.fake.asked
    assert (first.method, first.path, first.body) == ("GET", "/System/Info/Public", b"")
    assert "authorization" not in first.headers
    [post] = [asked for asked in others if asked.method == "POST"]
    assert (post.path, post.query) == (PATH, {})
    assert json.loads(post.body) == {"Username": USER, "Pw": RIGHT}


@pytest.mark.parametrize("password", [WRONG, ""])
def test_a_wrong_password_is_tried_once(home: Home, password: str) -> None:
    # Two of the addresses that this can mean are the same server.
    port = int(home.fake.address.rpartition(":")[2])
    usual = dict.fromkeys(server_routes.USUAL_PORTS, port)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(server_routes, "USUAL_PORTS", usual)
        refused(home, 424, "refused", address="127.0.0.1", password=password)
    assert attempts(home.fake) == 1
    assert stored(home) is None


def test_an_empty_password_can_be_right(home: Home) -> None:
    home.fake.users[USER].password = ""
    signed_in(home, password="")


@pytest.mark.parametrize("username", ["", "  "])
def test_an_empty_user_name(home: Home, username: str) -> None:
    refused(home, 422, "invalid_request", username=username)
    assert home.fake.asked == []


def test_a_disabled_user(home: Home) -> None:
    home.fake.users[USER].disabled = True
    refused(home, 424, "refused")
    assert stored(home) is None


@pytest.mark.parametrize("missing", ["administrator", "all_folders"])
def test_a_user_who_does_not_see_everything(home: Home, missing: str) -> None:
    setattr(home.fake.users[USER], missing, False)
    message = refused(home, 424, "not_administrator")
    assert "administrator" in message
    assert stored(home) is None


@pytest.mark.parametrize("reply", [Reply(body=b"[]"), Reply(body=b'{"AccessToken": "x"}'), Reply(404)])
def test_an_answer_of_another_shape(home: Home, reply: Reply) -> None:
    home.fake.replies[PATH] = reply
    refused(home, 424, "bad_answer")
    assert stored(home) is None


def test_a_server_that_is_off(home: Home) -> None:
    refused(home, 424, "unreachable", address="http://127.0.0.1:1")


@pytest.mark.parametrize("host", ["a..b", "a" * 64 + ".test"])
def test_a_name_that_cannot_exist(home: Home, host: str) -> None:
    refused(home, 424, "unreachable", address=f"http://{host}:1")


def test_the_password_goes_to_no_other_kind_of_server(home: Home) -> None:
    other = {"jellyfin": "emby", "emby": "jellyfin"}[home.fake.kind]
    for kind in (other, "plex"):
        with serving(FakeMediaServer(kind)) as fake:
            refused(home, 424, "wrong_server", address=fake.address)
            assert [asked.method for asked in fake.asked] == ["GET"]
    refused(home, 422, "invalid_request", kind="plex")


def test_the_password_follows_no_redirect(home: Home) -> None:
    with serving(FakeMediaServer(home.fake.kind)) as other:
        home.fake.replies[PATH] = Reply(307, headers={"Location": f"{other.address}{PATH}"})
        refused(home, 424, "bad_answer")
        assert other.asked == []


def test_every_attempt_is_a_device_of_its_own(home: Home) -> None:
    signed_in(home)
    refused(home, 424, "refused", password=WRONG, id=1)
    signed_in(home, id=1)
    devices = [device(asked.headers) for asked in home.fake.asked if asked.path == PATH]
    assert len(set(devices)) == 3
    assert min(map(len, devices)) >= 32
    assert len(home.fake.issued) == 2


def test_a_failed_attempt_keeps_the_connection(home: Home) -> None:
    signed_in(home)
    refused(home, 424, "refused", password=WRONG, id=1)
    home.fake.users[USER].administrator = False
    refused(home, 424, "not_administrator", id=1)
    row = stored(home)
    assert row
    assert row.token == f"{USER_TOKEN}-0"
    assert home.get("/servers/1/libraries")["total"] == 2


def test_the_new_connection_must_work_before_it_is_stored(home: Home) -> None:
    home.connect()
    home.fake.replies["/System/Info"] = Reply(503)
    refused(home, 424, "busy", id=1)
    row = stored(home)
    assert row
    assert row.token == TOKEN


def test_a_second_server_is_refused_before_it_is_asked(home: Home) -> None:
    home.connect()
    home.fake.asked.clear()
    refused(home, 409, "one_server")
    refused(home, 404, "not_found", id=7)
    assert home.fake.asked == []


def test_another_server_needs_a_confirmation_before_it_gets_the_password(home: Home) -> None:
    home.connect()
    root = home.add()
    users = {USER: FakeUser(RIGHT)}
    with serving(FakeMediaServer(home.fake.kind, id="server-2", users=users)) as other:
        refused(home, 409, "another_server", address=other.address, id=1)
        assert attempts(other) == 0
        saved = signed_in(home, address=other.address, id=1, confirm=True)
        assert [each["id"] for each in saved["roots_to_link"]] == [root]
    with sessions_of(home.client)() as db:
        assert db.scalars(select(Root.library_id)).all() == [""]


def test_two_that_sign_in_at_the_same_time(home: Home) -> None:
    both = threading.Barrier(2)

    def together(asked: Any, answer: Any) -> Any:
        if asked.path == PATH:
            both.wait(10)
        return answer

    home.fake.change = together
    with ThreadPoolExecutor(2) as pool:
        answers = pool.map(lambda _: home.client.post("/api/v1/servers/sign-in", json=body(home)), range(2))
        assert sorted(answer.status_code for answer in answers) == [200, 409]


def test_the_password_is_not_sent_around_a_certificate(home: Home, tmp_path: Path) -> None:
    with serving(FakeMediaServer(home.fake.kind), own_certificate(tmp_path)) as between:
        message = refused(home, 424, "unreachable", address=between.address.removeprefix("http://"))
        assert "certificate" in message
        assert between.asked == []


def test_a_token_that_is_refused_later(home: Home) -> None:
    signed_in(home)
    home.add()
    home.scan()
    read_server(home)

    def known() -> list[tuple[str, Identity]]:
        with sessions_of(home.client)() as db:
            files = db.scalars(select(MediaFile).order_by(MediaFile.path))
            return [(file.path, file.identity) for file in files]

    before = known()
    assert {identity for _, identity in before} == {Identity.KNOWN}
    home.fake.issued.clear()
    read_server(home)
    [server] = home.get("/servers")["items"]
    assert (server["problem"], server["token_stored"]) == ("refused", True)
    assert known() == before

    saved = signed_in(home, id=1)
    assert (saved["problem"], saved["problem_message"], saved["roots_to_link"]) == (None, None, [])
    read_server(home)
    assert home.get("/servers")["items"][0]["problem"] is None
    assert known() == before


@pytest.mark.parametrize("kind", [ServerKind.JELLYFIN, ServerKind.EMBY])
def test_sign_in_gives_the_token(kind: Any) -> None:
    with serving(FakeMediaServer(kind, users={USER: FakeUser(RIGHT)})) as fake:
        assert sign_in(kind, fake.address, USER, RIGHT) == f"{USER_TOKEN}-0"
        with pytest.raises(ServerError) as raised:
            sign_in(kind, fake.address, USER, WRONG)
        assert raised.value.code == "refused"
        assert WRONG not in str(raised.value)


@pytest.mark.parametrize("kind", [ServerKind.JELLYFIN, ServerKind.EMBY])
def test_sign_in_itself_asks_first_what_the_server_is(kind: Any) -> None:
    with serving(FakeMediaServer("plex")) as fake:
        with pytest.raises(ServerError) as raised:
            sign_in(kind, fake.address, USER, RIGHT)
        assert raised.value.code == "wrong_server"
        assert [asked.method for asked in fake.asked] == ["GET"]
