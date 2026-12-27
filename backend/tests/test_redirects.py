"""A media server that sends visitors to another address."""

import ssl
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import requests.adapters

from api import sessions_of
from fake_media_server import TOKEN, FakeMediaServer, FakeUser, Reply, own_certificate, serving
from home import Home, at_home, read_server, stored
from submon.api.routes import servers as server_routes
from submon.db.models import MediaServer
from submon.kinds import ServerKind
from submon.servers.base import ServerError, ServerInfo
from submon.servers.locate import locate

QUESTION = {"plex": "/identity", "jellyfin": "/System/Info/Public", "emby": "/System/Info/Public"}
PASSWORD = "c0rrect-Horse"  # noqa: S105


@pytest.fixture(params=["plex", "jellyfin", "emby"])
def home(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Home]:
    with at_home(tmp_path, request.param) as found:
        yield found


@pytest.fixture
def tls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ssl.SSLContext:
    """With a certificate for localhost that is trusted here."""
    context = own_certificate(tmp_path)
    monkeypatch.setattr(requests.adapters, "DEFAULT_CA_BUNDLE_PATH", str(tmp_path / "certificate.pem"))
    return context


def like(home: Home, **values: Any) -> FakeMediaServer:
    return FakeMediaServer(home.fake.kind, home.fake.libraries, **values)


def named(fake: FakeMediaServer, scheme: str = "http") -> str:
    return fake.address.replace("http://127.0.0.1", f"{scheme}://localhost")


def send(fake: FakeMediaServer, location: str, status: int = 302) -> None:
    """Every question goes on to `location`, whose {} is what was asked."""
    fake.asked.clear()

    class Moving(dict[str, Reply]):
        def __contains__(self, path: object) -> bool:
            return True

        def __getitem__(self, path: str) -> Reply:
            return Reply(status, headers={"Location": location.format(path)})

    fake.replies = Moving()


def got_no_secret(*fakes: FakeMediaServer) -> bool:
    asked = [each for fake in fakes for each in fake.asked]
    return not any(secret in str(asked) for secret in (TOKEN, PASSWORD))


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_from_http_to_https(home: Home, tls: ssl.SSLContext, status: int) -> None:
    with serving(like(home), tls) as other:
        final = named(other, "https")
        send(home.fake, f"{final}{{}}", status)
        assert home.ask("POST", "/servers/test", home.server())["address"] == final
        assert home.ask("POST", "/servers", home.server(), status=201)["address"] == final
        assert home.ask("PUT", "/servers/1", home.server())["address"] == final
        assert got_no_secret(home.fake)
        assert TOKEN in str(other.asked)


@pytest.mark.parametrize("home", ["jellyfin", "emby"], indirect=True)
def test_the_password_goes_to_the_final_address_only(home: Home, tls: ssl.SSLContext) -> None:
    with serving(like(home, users={"ann": FakeUser(PASSWORD)}), tls) as other:
        final = named(other, "https")
        send(home.fake, f"{final}{{}}")
        body = {"kind": home.fake.kind, "address": home.fake.address, "username": "ann", "password": PASSWORD}
        assert home.ask("POST", "/servers/sign-in", body)["address"] == final
        assert got_no_secret(home.fake)
        assert [asked.method for asked in other.asked].count("POST") == 1


def test_another_port_and_a_base_path(home: Home) -> None:
    """The host is another one too: 127.0.0.1 and localhost."""
    with serving(like(home, prefix="/media")) as other:
        final = named(other)
        assert final.endswith("/media")
        send(home.fake, f"{final}{{}}")
        assert home.ask("POST", "/servers", home.server(), status=201)["address"] == final
        assert got_no_secret(home.fake)


@pytest.mark.parametrize("location", ["/media{}", "media{}", "//{host}/media{}"])
def test_a_relative_location(home: Home, location: str, monkeypatch: pytest.MonkeyPatch) -> None:
    if home.fake.kind != "plex" and location.startswith("media"):
        location = "../../media{}"
    fake = home.fake
    fake.prefix = "/media"
    question = QUESTION[fake.kind]
    host = fake.address.removeprefix("http://")
    moved = Reply(302, headers={"Location": location.format(question, host=host)})
    usual = fake.answer
    monkeypatch.setattr(fake, "answer", lambda asked: moved if asked.path == question else usual(asked))
    assert home.ask("POST", "/servers/test", home.server())["address"] == f"{fake.address}/media"


@pytest.mark.parametrize(
    "location",
    [
        "{other}/login?next={}",
        "{other}/login?{}",
        "{other}/login#{}",
        "{other}/",
        "{other}{}/",
        "http://user:word@{host}{}",
        "ftp://{host}{}",
        "http://[{}",
        "",
    ],
)
def test_anything_but_the_same_question_is_not_followed(home: Home, location: str) -> None:
    with serving(like(home)) as other:
        host = other.address.removeprefix("http://")
        question = QUESTION[home.fake.kind]
        target = location.replace("{other}", other.address).replace("{host}", host).replace("{}", question)
        home.fake.replies = {question: Reply(302, headers={"Location": target})}
        message = home.refused("POST", "/servers/test", home.server(), 424, "wrong_server")
        assert message == f"{home.fake.address} sends visitors to another address. Enter that one."
        assert other.asked == []
        assert got_no_secret(home.fake)


@pytest.mark.parametrize("end", ["?", "#", "?#"])
def test_an_empty_query_does_not_belong_to_the_address(home: Home, end: str) -> None:
    with serving(like(home)) as other:
        send(home.fake, f"{other.address}{{}}{end}")
        assert home.ask("POST", "/servers/test", home.server())["address"] == other.address


@pytest.mark.parametrize("character", ["\t", "\x1b[31m", "\x7f", "\x9b"])
def test_a_location_with_unprintable_characters(home: Home, character: str) -> None:
    with serving(like(home)) as other:
        for target in (f"/a{character}{{}}", f"{other.address}/{character}{{}}"):
            send(home.fake, target)
            message = home.refused("POST", "/servers/test", home.server(), 424, "wrong_server")
            assert message == f"{home.fake.address} sends visitors to another address. Enter that one."
        assert other.asked == []


def test_never_from_https_to_http(home: Home, tls: ssl.SSLContext) -> None:
    with serving(like(home), tls) as other:
        send(other, f"{home.fake.address}{{}}")
        body = home.server(address=named(other, "https"))
        message = home.refused("POST", "/servers/test", body, 424, "wrong_server")
        assert "without encryption" in message
        assert home.fake.asked == []
        assert got_no_secret(other)


def test_a_loop(home: Home) -> None:
    with serving(like(home)) as other:
        send(home.fake, f"{other.address}{{}}")
        send(other, f"{home.fake.address}{{}}")
        message = home.refused("POST", "/servers/test", home.server(), 424, "wrong_server")
        assert "circle" in message
        assert (len(home.fake.asked), len(other.asked)) == (1, 1)


def test_at_most_three_hops(home: Home) -> None:
    with serving(like(home)) as one, serving(like(home)) as two, serving(like(home)) as three:
        send(home.fake, f"{one.address}{{}}")
        send(one, f"{two.address}{{}}")
        send(two, f"{three.address}{{}}")
        assert home.ask("POST", "/servers/test", home.server())["address"] == three.address
        three.asked.clear()
        with serving(like(home)) as four:
            send(three, f"{four.address}{{}}")
            message = home.refused("POST", "/servers/test", home.server(), 424, "wrong_server")
            assert "too many" in message
            assert four.asked == []
        assert got_no_secret(home.fake, one, two, three)


def test_all_hops_share_the_time(home: Home) -> None:
    with serving(like(home)) as other:
        send(home.fake, f"{other.address}{{}}")
        other.replies = {QUESTION[home.fake.kind]: Reply(body=b"x" * 1000, pause=0.05)}
        with pytest.raises(ServerError) as raised:
            locate(ServerKind(home.fake.kind), home.fake.address, within=0.4)
        assert raised.value.code == "busy"


def test_a_certificate_that_fails_after_a_hop(home: Home, tmp_path: Path) -> None:
    with serving(like(home), own_certificate(tmp_path)) as other:
        send(home.fake, f"{named(other, 'https')}{{}}")
        message = home.refused("POST", "/servers/test", home.server(), 424, "unreachable")
        assert f"certificate of {named(other, 'https')}" in message
        assert "http://" not in message
        assert other.asked == []
        assert got_no_secret(home.fake)


def test_a_certificate_that_fails_after_a_hop_between_encrypted_addresses(
    home: Home, tls: ssl.SSLContext, tmp_path: Path
) -> None:
    """The plain address was not asked, so typing it can help."""
    folder = tmp_path / "other"
    folder.mkdir()
    with serving(like(home), tls) as asked, serving(like(home), own_certificate(folder)) as other:
        send(asked, f"{named(other, 'https')}{{}}")
        body = home.server(address=named(asked, "https"))
        message = home.refused("POST", "/servers/test", body, 424, "unreachable")
        assert f"certificate of {named(other, 'https')}" in message
        assert "type yours with http://" in message


def test_a_certificate_that_fails_after_a_hop_rules_out_the_plain_form_of_what_was_asked(
    home: Home, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One address answers with and without encryption, as from somebody in between who shows a redirect."""
    context = own_certificate(tmp_path)
    with serving(like(home), context) as bad:
        asked = ["https://nas.test", "http://nas.test"]
        tried = []

        def answer(kind: ServerKind, address: str, **options: Any) -> tuple[str, ServerInfo]:
            tried.append(address)
            if address == asked[0]:
                return locate(kind, named(bad, "https"), **options)
            return address, ServerInfo("", "server-1")

        monkeypatch.setattr(server_routes, "locate", answer)
        monkeypatch.setattr(server_routes, "meant_addresses", lambda kind, typed: asked)
        message = home.refused("POST", "/servers/test", home.server(address="nas.test"), 424, "unreachable")
        assert "certificate" in message
        assert tried == asked[:1]


def test_another_server_after_a_hop_must_be_confirmed(home: Home) -> None:
    home.connect()
    with serving(like(home, id="server-2")) as other:
        send(home.fake, f"{other.address}{{}}")
        home.refused("PUT", "/servers/1", home.server(), 409, "another_server")
        body = home.server() | {"confirm": True}
        assert home.ask("PUT", "/servers/1", body)["address"] == other.address


@pytest.fixture
def connected(home: Home) -> Home:
    """At its name, for which the certificate is."""
    home.ask("POST", "/servers", home.server(address=named(home.fake)), status=201)
    return home


def row(home: Home) -> MediaServer:
    found = stored(home)
    assert found
    return found


def test_a_connected_server_begins_to_encrypt(connected: Home, tls: ssl.SSLContext) -> None:
    home = connected
    home.add()
    with serving(like(home), tls) as other:
        send(home.fake, f"{named(other, 'https')}{{}}")
        read_server(home)
        now = row(home)
        assert (now.address, now.problem_code, now.token) == (named(other, "https"), None, TOKEN)
        assert now.last_read
        assert got_no_secret(home.fake)
        assert TOKEN in str(other.asked)


def test_the_page_finds_it_too(connected: Home, tls: ssl.SSLContext) -> None:
    home = connected
    with serving(like(home), tls) as other:
        final = named(other, "https")
        send(home.fake, f"{final}{{}}")
        # Adding a folder compares the connection with the one that was asked.
        home.add()
        assert row(home).address == final
        assert home.get("/servers/1/libraries")["items"]
        assert got_no_secret(home.fake)


def test_changing_it_without_a_token(connected: Home, tls: ssl.SSLContext) -> None:
    home = connected
    with serving(like(home), tls) as other:
        final = named(other, "https")
        send(home.fake, f"{final}{{}}")
        body = home.server(address=named(home.fake), token="")
        assert home.ask("POST", "/servers/test", body)["address"] == final
        assert row(home).address == named(home.fake)
        assert home.ask("PUT", "/servers/1", body)["address"] == final
        assert got_no_secret(home.fake)


@pytest.mark.parametrize("where", ["host", "port", "id", "certificate"])
def test_a_stored_token_goes_nowhere_else(
    connected: Home, where: str, tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    """Another host, the same without encryption, another server, and one that cannot show who it is."""
    home = connected
    context = own_certificate(tmp_path) if where == "certificate" else request.getfixturevalue("tls")
    before = row(home).connection
    with serving(like(home, id="server-2" if where == "id" else home.fake.id), context) as other:
        target = {"host": other.address, "port": named(other)}.get(where, named(other, "https"))
        send(home.fake, f"{target}{{}}")
        read_server(home)
        now = row(home)
        code = {"id": "another_server", "certificate": "unreachable"}.get(where, "wrong_server")
        assert (now.connection, now.problem_code) == (before, code)
        home.refused("GET", "/servers/1/libraries", None, 409 if where == "id" else 424, code)
        body = home.server(address=named(home.fake), token="")
        for method, path in (("POST", "/servers/test"), ("PUT", "/servers/1")):
            if where == "id":
                confirmed = body | ({"confirm": True} if method == "PUT" else {})
                home.refused(method, path, confirmed, 422, "token_needed")
            else:
                home.refused(method, path, body, 424, code)
        assert row(home).connection == before
        assert got_no_secret(home.fake, other)
        if where in ("host", "port"):
            assert other.asked == []


def test_a_reading_that_cannot_start(connected: Home) -> None:
    home = connected
    home.fake.replies = {QUESTION[home.fake.kind]: Reply(body=b"x" * 100, sent=10)}
    read_server(home)
    now = row(home)
    assert (now.problem_code, now.last_read) == ("bad_answer", None)
    assert home.fake.asked[-1].path == QUESTION[home.fake.kind]


def test_a_connection_that_changed_meanwhile_is_kept(connected: Home, tls: ssl.SSLContext) -> None:
    home = connected

    def meanwhile(asked: Any, answer: Any) -> Any:
        with sessions_of(home.client).begin() as db:
            found = db.get(MediaServer, 1)
            assert found
            found.address = "http://new.test"
        return answer

    with serving(like(home, change=meanwhile), tls) as other:
        send(home.fake, f"{named(other, 'https')}{{}}")
        read_server(home)
        now = row(home)
        assert (now.address, now.last_read, now.problem_code) == ("http://new.test", None, None)
