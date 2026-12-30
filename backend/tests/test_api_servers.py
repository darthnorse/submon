"""Connecting a media server, its folders, scans, progress and settings, against a fake server."""

import errno
import json
import os
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager, suppress
from dataclasses import replace
from pathlib import Path
from typing import Any, get_args

import pytest
from sqlalchemy import delete, event, func, insert, select, text, update

from api import config_in, running, service_of, sessions_of
from fake_media_server import (
    TOKEN,
    Asked,
    FakeLibrary,
    FakeMediaServer,
    Reply,
    own_certificate,
    serving,
)
from fakes import refuse_new_files, stopped_at
from gen.library import make_library
from home import API, FILMS, OTHER_TOKEN, Home, at_home, films, read_server, stored
from library_db import before_statement
from submon.api.errors import ApiError
from submon.api.routes import roots as root_routes
from submon.api.routes import servers as server_routes
from submon.db.models import (
    Actor,
    Base,
    Coverage,
    Health,
    Identity,
    MediaFile,
    MediaServer,
    Root,
    Scan,
    ScanState,
    Setting,
    SubtitleFile,
)
from submon.downloads.permission import LibraryFiles, NotAllowed
from submon.files.journal import Journal, JournalUnusable, State
from submon.files.primitives import fingerprint
from submon.files.service import FileService
from submon.kinds import ServerKind
from submon.library import connection
from submon.library.folders import MOST_LOOKS
from submon.library.roots import FolderProblem
from submon.library.scan import run_scan
from submon.servers.base import ServerError, ServerInfo
from submon.servers.http import plain_forms
from submon.worker.schedule import SCHEDULES, read_settings, request_scan


@pytest.fixture
def home(tmp_path: Path) -> Iterator[Home]:
    with at_home(tmp_path) as found:
        yield found


def last_scan(home: Home) -> dict[str, int]:
    """As the page sends it to accept what that scan found."""
    return {"scan_id": home.get("/scans")["items"][0]["id"]}


def asks(home: Home) -> list[str]:
    """What the worker was told: to look at the server, or only to wake up."""
    worker = service_of(home.client).worker
    told = ["server"] if worker._server_due else ["wake"] if worker._wake.is_set() else []
    worker._server_due = False
    worker._wake.clear()
    return told


def received(fake: FakeMediaServer) -> str:
    return str([(asked.path, asked.query, asked.headers) for asked in fake.asked])


@pytest.mark.parametrize("kind", ["plex", "jellyfin", "emby"])
def test_connect_a_server_and_scan_its_folders(tmp_path: Path, kind: str) -> None:
    with at_home(tmp_path, kind) as home:
        tested = home.ask("POST", "/servers/test", home.server())
        assert tested == {"address": home.fake.address, "name": "Living room"}
        assert home.ask("GET", "/servers")["items"] == []
        server = home.ask("POST", "/servers", home.server(), status=201)
        assert server == home.ask("GET", "/servers")["items"][0]
        assert server == {
            "id": 1,
            "kind": kind,
            "address": home.fake.address,
            "name": "Living room",
            "token_stored": True,
            "last_read": None,
            "reading": False,
            "problem": None,
            "problem_message": None,
            "roots": 0,
            "roots_to_link": [],
        }

        found = home.ask("GET", "/servers/1/libraries")["items"]
        assert [(each["id"], each["name"], each["kind"], each["problem"]) for each in found] == [
            ("1", "Films", "movie", None),
            ("2", "Shows", "series", None),
        ]
        assert [each["size"] for each in found] == [
            {"titles": 10, "episodes": None},
            {"titles": 1, "episodes": 4},
        ]
        chosen = [(each["id"], folder) for each in found for folder in each["folders"]]
        assert [folder["suggestion"]["path"] for _, folder in chosen] == [
            str(home.media / "films"),
            str(home.media / "tv"),
        ]
        assert [folder["suggestion"]["found"] for _, folder in chosen] == [10, 4]
        for id, folder in chosen:
            assert folder["suggestion"]["confirmed"]
            home.add(library_id=id, server_folder=folder["server_folder"], path=folder["suggestion"]["path"])

        worker = service_of(home.client).worker
        worker.start()
        try:
            deadline = time.monotonic() + 60
            while (progress := home.ask("GET", "/progress"))["scans"] or progress["waiting"]:
                assert time.monotonic() < deadline
                time.sleep(0.05)
        finally:
            worker.stop()
        roots = home.ask("GET", "/roots")
        assert [(root["name"], root["videos"], root["scan"]["state"]) for root in roots["items"]] == [
            ("Films", 10, "done"),
            ("Shows", 4, "done"),
        ]
        with sessions_of(home.client)() as db:
            assert db.scalar(select(func.count()).where(MediaFile.identity == Identity.KNOWN)) == 14


@pytest.mark.parametrize(
    ("prepare", "code"),
    [
        (lambda fake: fake.replies.update({"/System/Info/Public": Reply(302)}), "wrong_server"),
        (lambda fake: fake.replies.update({"/System/Info": Reply(401)}), "refused"),
        (lambda fake: fake.replies.update({"/System/Info/Public": Reply(503)}), "busy"),
    ],
)
def test_a_server_that_cannot_be_used_is_not_stored(
    home: Home, prepare: Callable[[FakeMediaServer], None], code: str
) -> None:
    prepare(home.fake)
    home.refused("POST", "/servers/test", home.server(), 424, code)
    home.refused("POST", "/servers", home.server(), 424, code)
    assert home.ask("GET", "/servers")["total"] == 0


@pytest.mark.parametrize(
    "address",
    [
        *("", "ftp://host", "http://", "http://a:b@host", "http://127.0.0.1:1", "::1"),
        *("http://a..b:1", f"http://{'a' * 64}.test:1"),
    ],
)
def test_an_address_without_a_server_is_unreachable(home: Home, address: str) -> None:
    home.refused("POST", "/servers/test", home.server(address=address), 424, "unreachable")


def test_what_works_is_stored_instead_of_what_was_typed(home: Home) -> None:
    host = home.fake.address.removeprefix("http://")
    for typed in (host, f" {host}/ ", f"HTTP://{host}/?api_key={TOKEN}#x"):
        assert home.ask("POST", "/servers/test", home.server(address=typed))["address"] == home.fake.address


def test_the_usual_port_is_tried_first(home: Home, monkeypatch: pytest.MonkeyPatch) -> None:
    port = int(home.fake.address.rpartition(":")[2])
    monkeypatch.setitem(server_routes.USUAL_PORTS, "jellyfin", port)
    assert home.ask("POST", "/servers/test", home.server(address="127.0.0.1"))["address"] == home.fake.address


@pytest.fixture
def tried(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The addresses that are asked."""
    addresses = []

    def locate(kind: Any, address: str, **how: Any) -> Any:
        addresses.append(address)
        return real(kind, address, **how)

    real = server_routes.locate
    monkeypatch.setattr(server_routes, "locate", locate)
    monkeypatch.setattr(connection, "locate", locate)
    return addresses


def test_an_address_with_its_scheme_is_the_only_one_tried(home: Home, tried: list[str]) -> None:
    home.refused("POST", "/servers/test", home.server(address="https://127.0.0.1:1"), 424, "unreachable")
    assert tried == ["https://127.0.0.1:1"]
    tried.clear()
    home.refused("POST", "/servers/test", home.server(address="127.0.0.1:1"), 424, "unreachable")
    assert tried == ["https://127.0.0.1:1", "http://127.0.0.1:1"]


def test_a_certificate_that_cannot_be_verified_rules_out_its_plain_form(home: Home, tmp_path: Path) -> None:
    """Who has put himself in between could otherwise read the token by showing any certificate."""
    id = home.connect()
    with serving(FakeMediaServer("jellyfin"), own_certificate(tmp_path)) as between:
        host = between.address.removeprefix("http://")
        for method, path in (("POST", "/servers/test"), ("PUT", f"/servers/{id}")):
            for typed in (host, f"https://{host}"):
                message = home.refused(method, path, home.server(address=typed), 424, "unreachable")
                assert "certificate" in message
                assert "http://" in message
        home.ask("DELETE", f"/servers/{id}", status=204)
        home.refused("POST", "/servers", home.server(address=host), 424, "unreachable")
        assert between.asked == []
        assert home.ask("POST", "/servers/test", home.server(address=between.address))


def test_another_port_of_a_machine_with_an_untrusted_certificate(
    home: Home, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As a NAS with a page of its own at https://nas and the media server at http://nas:8096."""
    fake = home.fake
    with serving(FakeMediaServer("jellyfin"), own_certificate(tmp_path)) as page:
        hosts = [each.address.removeprefix("http://") for each in (fake, page)]
        meant = [f"{scheme}://{host}" for scheme in ("https", "http") for host in hosts]
        monkeypatch.setattr(server_routes, "meant_addresses", lambda kind, typed: meant)
        assert home.ask("POST", "/servers/test", home.server(address="nas"))["address"] == fake.address
        fake.replies = {"/System/Info": Reply(401)}
        home.refused("POST", "/servers/test", home.server(address="nas"), 424, "refused")
        for status in (404, 503):
            fake.replies = {"/System/Info/Public": Reply(status)}
            message = home.refused("POST", "/servers/test", home.server(address="nas"), 424, "unreachable")
            assert f"certificate of https://{hosts[1]}" in message
        assert page.asked == []


@pytest.mark.parametrize(
    ("address", "plain"),
    [
        ("https://nas:8096", {"http://nas:8096"}),
        ("https://nas:80/x", {"http://nas/x"}),
        ("https://nas", {"http://nas", "http://nas:443"}),
        ("https://[fd00::1]/x", {"http://[fd00::1]/x", "http://[fd00::1]:443/x"}),
        ("http://nas", set()),
    ],
)
def test_plain_forms_of_an_address(address: str, plain: set[str]) -> None:
    assert plain_forms(address) == plain


@pytest.mark.parametrize("kind", ["plex", "jellyfin", "emby"])
def test_encrypted_forms_of_an_address_come_before_the_plain_ones(kind: str) -> None:
    port = server_routes.USUAL_PORTS[ServerKind(kind)]
    assert server_routes.meant_addresses(ServerKind(kind), "nas.test") == [
        f"https://nas.test:{port}",
        "https://nas.test",
        f"http://nas.test:{port}",
        "http://nas.test",
    ]


@pytest.mark.parametrize(
    ("typed", "meant"),
    [
        ("nas:80", ["https://nas:80", "http://nas"]),
        ("nas:443", ["https://nas", "http://nas:443"]),
        ("nas/plex/", ["https://nas/plex", "http://nas/plex"]),
        ("[::1]:/", ["https://[::1]:8096", "https://[::1]", "http://[::1]:8096", "http://[::1]"]),
        ("http://nas", ["http://nas"]),
    ],
)
def test_what_an_address_can_mean(typed: str, meant: list[str]) -> None:
    assert server_routes.meant_addresses(ServerKind.EMBY, typed) == meant


def test_an_address_that_does_not_answer_leaves_time_for_the_others(monkeypatch: pytest.MonkeyPatch) -> None:
    shares = []

    def locate(kind: Any, address: str, *, within: float) -> tuple[str, ServerInfo]:
        shares.append(within)
        if address != "last":
            time.sleep(within)
            raise ServerError("unreachable", "")
        return address, ServerInfo("", "")

    monkeypatch.setattr(server_routes, "locate", locate)
    found = server_routes.first_answer(ServerKind.EMBY, ["a", "b", "c", "last"], within=0.8)
    assert found[0] == "last"
    assert min(shares) > 0.15


def test_a_stored_token_is_not_tried_at_what_else_was_meant(home: Home, tried: list[str]) -> None:
    home.connect()
    tried.clear()
    body = home.server(address=home.fake.address.removeprefix("http://"), token="")
    home.ask("POST", "/servers/test", body)
    home.ask("PUT", "/servers/1", body)
    assert tried == [home.fake.address] * 2


def test_a_second_server_is_refused(home: Home) -> None:
    home.connect()
    home.fake.asked.clear()
    home.refused("POST", "/servers", home.server(), 409, "one_server")
    assert home.fake.asked == []


def test_two_servers_at_the_same_time(home: Home) -> None:
    def meanwhile(asked: Asked, answer: Any) -> Any:
        home.fake.change = lambda asked, answer: answer
        home.connect()
        return answer

    home.fake.change = meanwhile
    home.refused("POST", "/servers", home.server(), 409, "one_server")
    assert home.ask("GET", "/servers")["total"] == 1


@contextmanager
def elsewhere(home: Home, **values: Any) -> Iterator[FakeMediaServer]:
    """Another address that claims to be the same server, whose id anyone can ask for."""
    with serving(FakeMediaServer(home.fake.kind, [films()], **values)) as other:
        yield other


@pytest.mark.parametrize("token", ["", "  "])
def test_a_stored_token_is_not_sent_to_another_address(home: Home, token: str) -> None:
    home.connect()
    with elsewhere(home) as other:
        port = other.address.rpartition(":")[2]
        own = home.fake.address
        for address in (
            other.address,
            f"127.0.0.1:{port}",
            f"localhost:{port}",
            f"{own}@127.0.0.1:{port}",
            f"{own}/@127.0.0.1:{port}",
            f"{own}\\@127.0.0.1:{port}",
            f"{own}/other",
            f"{own}/..",
            f"{own}.",
            own.replace("http://", "https://"),
            own.replace("127.0.0.1", "localhost"),
            own.replace("127.0.0.1", "127.1"),
        ):
            home.fake.asked.clear()
            for method, path in (("POST", "/servers/test"), ("PUT", "/servers/1")):
                body = home.server(address=address, token=token, confirm=True)
                if path == "/servers/test":
                    del body["confirm"]
                error = home.client.request(method, f"{API}{path}", json=body)
                assert error.status_code in (422, 424), (address, error.text)
                assert error.json()["error"]["code"] in ("token_needed", "unreachable"), address
            assert (other.asked, home.fake.asked) == ([], []), address
    assert stored(home).address == home.fake.address


def test_a_stored_token_is_not_sent_as_that_of_another_kind(home: Home) -> None:
    home.connect()
    home.fake.asked.clear()
    for kind in ("plex", "emby"):
        body = home.server(kind=kind, token="")
        home.refused("POST", "/servers/test", body, 422, "token_needed")
        home.refused("PUT", "/servers/1", body, 422, "token_needed")
    assert home.fake.asked == []


def test_a_stored_token_does_not_follow_a_redirect(home: Home) -> None:
    home.connect()
    with elsewhere(home) as other:
        home.fake.replies["/System/Info"] = Reply(302, headers={"Location": f"{other.address}/System/Info"})
        home.refused("POST", "/servers/test", home.server(token=""), 424, "wrong_server")
        home.refused("GET", "/servers/1/libraries", None, 424, "wrong_server")
        assert other.asked == []


def test_replacing_the_address_never_sends_the_old_token_there(home: Home) -> None:
    home.connect()
    with elsewhere(home) as other:
        home.refused("PUT", "/servers/1", home.server(address=other.address, token="guess"), 424, "refused")
        assert stored(home).address == home.fake.address
        other.replies["/System/Info"] = other.answer(Asked("GET", "/System/Info/Public", {}, {}))
        home.ask("PUT", "/servers/1", home.server(address=other.address, token=OTHER_TOKEN))
        assert (stored(home).address, stored(home).token) == (other.address, OTHER_TOKEN)
        home.ask("POST", "/servers/test", home.server(address=other.address, token=""))
        assert TOKEN not in received(other)


def test_an_empty_token_keeps_the_stored_one(home: Home) -> None:
    home.connect()
    asks(home)
    host = home.fake.address.removeprefix("http://")
    for address in (home.fake.address, f"{home.fake.address}/", f"HTTP://{host}", host):
        body = home.server(address=address, token="")
        assert home.ask("POST", "/servers/test", body)["address"] == home.fake.address
        saved = home.ask("PUT", "/servers/1", body)
        assert (saved["address"], saved["roots_to_link"]) == (home.fake.address, [])
        assert asks(home) == ["server"]
    assert stored(home).token == TOKEN


def test_a_server_that_moved_is_the_same(home: Home) -> None:
    home.connect()
    home.add()
    with elsewhere(home) as other:
        body = home.server(address=other.address)
        saved = home.ask("PUT", "/servers/1", body)
        assert (saved["address"], saved["roots_to_link"]) == (other.address, [])


def test_few_requests_wait_for_the_server_and_others_go_on(home: Home) -> None:
    home.connect()
    release = threading.Event()
    waiting: list[int] = []

    def wait(asked: Asked, answer: Any) -> Any:
        waiting.append(1)
        release.wait(20)
        return answer

    home.fake.change = wait
    with ThreadPoolExecutor(12) as pool:
        tests = [pool.submit(home.ask, "POST", "/servers/test", home.server(token="")) for _ in range(12)]
        deadline = time.monotonic() + 10
        while len(waiting) < 4 and time.monotonic() < deadline:
            time.sleep(0.01)
        for _ in range(20):
            home.ask("GET", "/servers")
            home.ask("GET", "/progress")
        assert len(waiting) == 4
        release.set()
        assert {test.result()["name"] for test in tests} == {"Living room"}


def test_a_failed_change_keeps_the_connection(home: Home) -> None:
    home.connect()
    home.refused("PUT", "/servers/1", home.server(token=OTHER_TOKEN), 424, "refused")
    assert (stored(home).token, stored(home).address) == (TOKEN, home.fake.address)


def known(home: Home) -> list[tuple[str, str]]:
    with sessions_of(home.client)() as db:
        return [(file.path, file.identity) for file in db.scalars(select(MediaFile).order_by(MediaFile.path))]


def test_another_server_needs_a_confirmation_and_loses_nothing(home: Home) -> None:
    home.connect()
    root = home.add()
    home.scan()
    read_server(home)
    before = known(home)
    assert {identity for _, identity in before} == {"known"}

    # Its library with the same id holds one of the films, and would make the others unknown.
    with serving(FakeMediaServer("plex", [films(FILMS[:1]), films(id="7")], id="server-2")) as other:
        body = {"kind": "plex", "address": other.address, "token": TOKEN}
        home.refused("PUT", "/servers/1", body, 409, "another_server")
        assert stored(home).kind == "jellyfin"
        saved = home.ask("PUT", "/servers/1", body | {"confirm": True})
        to_link = [{"id": root, "name": "Films", "path": str(home.media / "films"), "kind": "movie"}]
        assert (saved["id"], saved["kind"], saved["roots_to_link"]) == (1, "plex", to_link)
        assert home.ask("GET", "/servers")["items"] == [saved]
        assert home.ask("GET", "/roots")["items"][0]["library_state"] == "not_set"

        read_server(home)
        assert known(home) == before

        # The folder of a root that must be set again is suggested like a new one.
        libraries = home.ask("GET", "/servers/1/libraries")["items"]
        suggestion = libraries[1]["folders"][0]["suggestion"]
        assert (suggestion["path"], suggestion["confirmed"]) == (str(home.media / "films"), True)
        asks(home)
        link = {"library_id": "7", "server_folder": "/data/films"}
        changed = home.ask("PATCH", f"/roots/{root}", {"link": link})
        assert (changed["library_id"], changed["library_state"]) == ("7", "ok")
        assert asks(home) == ["server"]
        assert home.ask("GET", "/servers")["items"][0]["roots_to_link"] == []
        read_server(home)
        assert known(home) == before


def test_a_server_with_folders_is_not_removed(home: Home) -> None:
    home.connect()
    root = home.add()
    home.refused("DELETE", "/servers/1", None, 409, "has_libraries")
    home.ask("DELETE", f"/roots/{root}", status=204)
    home.ask("DELETE", "/servers/1", status=204)
    home.refused("DELETE", "/servers/1", None, 404, "not_found")
    assert home.ask("GET", "/servers")["total"] == 0
    home.connect()


def test_libraries_that_are_left_out_are_listed_with_a_code(home: Home) -> None:
    home.fake.libraries += [
        FakeLibrary("3", "Music", "music", ("/data/music",)),
        FakeLibrary("4", "All", "", ("/data/all",)),
    ]
    home.connect()
    left_out = home.ask("GET", "/servers/1/libraries")["items"][2:]
    assert left_out == [
        {"id": None, "name": "Music", "kind": None, "problem": "other_kind", "size": None, "folders": []},
        {"id": None, "name": "All", "kind": None, "problem": "mixed", "size": None, "folders": []},
    ]


def test_a_library_folder_without_a_match_or_videos(home: Home) -> None:
    home.fake.libraries = [films(("Gone/a.mkv", "Gone/b.mkv"))]
    home.fake.libraries[0].folders = ("/data/films", "/data/empty")
    home.connect()
    [library] = home.ask("GET", "/servers/1/libraries")["items"]
    assert library["folders"] == [
        {
            "server_folder": "/data/films",
            "root_id": None,
            "sampled": 2,
            "problem": "not_found",
            "suggestion": None,
        },
        {
            "server_folder": "/data/empty",
            "root_id": None,
            "sampled": 0,
            "problem": "nothing_to_compare",
            "suggestion": None,
        },
    ]


def test_an_added_library_folder_names_its_root(home: Home) -> None:
    home.connect()
    root = home.add()
    home.fake.asked.clear()
    folder = home.ask("GET", "/servers/1/libraries")["items"][0]["folders"][0]
    assert (folder["root_id"], folder["problem"], folder["suggestion"]) == (root, None, None)
    pages = [asked.query["Limit"] for asked in home.fake.asked if asked.query.get("ParentId") == "1"]
    assert pages == ["1"]


def test_a_size_the_server_does_not_tell_is_left_out(home: Home) -> None:
    def tells_no_total(asked: Asked, answer: Any) -> Any:
        if asked.query.get("ParentId") == "1" and asked.query.get("Limit") == "1":
            del answer["TotalRecordCount"]
        return answer

    home.connect()
    home.fake.change = tells_no_total
    first, second = home.ask("GET", "/servers/1/libraries")["items"]
    assert (first["size"], first["problem"]) == (None, None)
    assert first["folders"][0]["suggestion"]["confirmed"]
    assert second["size"] == {"titles": 1, "episodes": 4}


def test_a_server_that_is_slow_to_tell_sizes_holds_nothing_up(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    def is_slow(asked: Asked, answer: Any) -> Any:
        if asked.query.get("Limit") == "1":
            time.sleep(3)
        return answer

    monkeypatch.setattr(server_routes, "_SIZE_LIMIT", 0.3)
    home.connect()
    home.fake.change = is_slow
    begin = time.monotonic()
    found = home.ask("GET", "/servers/1/libraries")["items"]
    assert time.monotonic() - begin < 2
    assert [each["size"] for each in found] == [None, None]
    assert all(each["folders"][0]["suggestion"]["confirmed"] for each in found)
    assert home.ask("GET", "/servers")["items"][0]["problem"] is None


def test_one_library_that_cannot_be_read_does_not_hide_the_others(home: Home) -> None:
    home.connect()
    home.fake.change = lambda asked, answer: [] if asked.query.get("ParentId") == "1" else answer
    first, second = home.ask("GET", "/servers/1/libraries")["items"]
    assert (first["problem"], first["folders"][0]["suggestion"]) == ("bad_answer", None)
    assert (second["problem"], second["folders"][0]["suggestion"]["found"]) == (None, 4)


def test_another_server_at_the_stored_address_gives_no_libraries(home: Home) -> None:
    home.connect()
    home.fake.id = "server-2"
    home.refused("GET", "/servers/1/libraries", None, 409, "another_server")
    home.refused("POST", "/roots/check", home.folder(), 409, "another_server")
    home.refused("POST", "/roots", home.folder(), 409, "another_server")


@pytest.mark.parametrize("kind", ["plex", "jellyfin", "emby"])
def test_another_server_at_the_stored_address_does_not_get_the_token(tmp_path: Path, kind: str) -> None:
    with at_home(tmp_path, kind) as home:
        home.connect()
        home.add()
        home.fake.id = "server-2"
        home.fake.asked.clear()
        read_server(home)
        home.refused("GET", "/servers/1/libraries", None, 409, "another_server")
        body = home.server(token="")
        for method, path, more in (
            ("POST", "/servers/test", {}),
            ("PUT", "/servers/1", {}),
            ("PUT", "/servers/1", {"confirm": True}),
        ):
            message = home.refused(method, path, body | more, 422, "token_needed")
            assert message.startswith("Another media server answers at this address. Enter its token")
        assert home.fake.asked
        assert TOKEN not in str(home.fake.asked)
        saved = home.ask("PUT", "/servers/1", home.server(confirm=True))
        assert (saved["id"], stored(home).server_id) == (1, "server-2")


def test_a_sample_does_not_read_the_whole_list(home: Home) -> None:
    many = tuple(f"Film {n}/Film {n}.mkv" for n in range(20_000))
    home.fake.libraries = [films(many)]
    home.connect()
    home.fake.asked.clear()
    check = home.ask("POST", "/roots/check", home.folder())
    assert check["sampled"] == 40
    pages = [int(asked.query["Limit"]) for asked in home.fake.asked if asked.path == "/Items"]
    assert sum(pages) <= 500


def test_no_transaction_while_the_server_is_asked(home: Home) -> None:
    engine = sessions_of(home.client).kw["bind"]
    held = []

    def look(asked: Asked, answer: Any) -> Any:
        held.append(engine.pool.checkedout())
        return answer

    home.fake.change = look
    home.connect()
    home.ask("POST", "/servers/test", home.server(token=""))
    home.ask("PUT", "/servers/1", home.server(token=""))
    home.ask("GET", "/servers/1/libraries")
    home.ask("POST", "/roots/check", home.folder())
    root = home.add()
    home.ask("PATCH", f"/roots/{root}", {"link": {"library_id": "1", "server_folder": "/data/films"}})
    assert set(held) == {0}


def test_check_of_a_folder(home: Home) -> None:
    home.connect()
    assert home.ask("POST", "/roots/check", home.folder()) == {
        "path": str(home.media / "films"),
        "confirmed": True,
        "problem": None,
        "sampled": 10,
        "found": 10,
        "examples": [],
    }
    wrong = home.ask("POST", "/roots/check", home.folder(path=str(home.media / "tv")))
    assert (wrong["confirmed"], wrong["problem"]) == (False, "few_files_found")
    assert (wrong["sampled"], wrong["found"], wrong["examples"]) == (10, 0, list(FILMS[:3]))


def test_a_folder_that_nothing_can_be_compared_with_is_not_confirmed(home: Home) -> None:
    home.fake.libraries = [films(())]
    home.connect()
    check = home.ask("POST", "/roots/check", home.folder())
    assert (check["confirmed"], check["problem"], check["sampled"]) == (False, "nothing_to_compare", 0)
    home.refused("POST", "/roots", home.folder(), 409, "nothing_to_compare")
    home.add(confirm=True)


def test_a_folder_with_few_files_needs_a_confirmation(home: Home) -> None:
    home.connect()
    body = home.folder(path=str(home.media / "tv"))
    home.refused("POST", "/roots", body, 409, "few_files_found")
    home.ask("POST", "/roots", body | {"confirm": True}, status=201)


@pytest.mark.parametrize(
    ("path", "code"),
    [
        ("films", "not_absolute"),
        ("", "not_absolute"),
        ("{media}/none", "missing"),
        ("{media}/films\0", "missing"),
        ("{media}/tv/A/0.mkv", "not_a_folder"),
        ("{media}/empty", "empty"),
        ("{media}/films/", "already_added"),
        ("{media}/films/Film 1", "inside_another"),
        ("{media}", "contains_another"),
    ],
)
def test_a_folder_that_cannot_be_added(home: Home, path: str, code: str) -> None:
    (home.media / "empty").mkdir()
    home.connect()
    home.add()
    body = home.folder(path=path.format(media=home.media), confirm=True)
    assert home.refused("POST", "/roots", body, 409, code)
    del body["confirm"]
    check = home.ask("POST", "/roots/check", body)
    assert (check["confirmed"], check["problem"]) == (False, code)
    assert home.ask("GET", "/roots")["total"] == 1


def test_a_root_needs_a_library_and_folder_the_server_has(home: Home) -> None:
    home.refused("POST", "/roots", home.folder(), 404, "not_found")
    home.connect()
    for path in ("/roots", "/roots/check"):
        home.refused("POST", path, home.folder(library_id="9"), 422, "library_not_found")
        home.refused("POST", path, home.folder(server_folder="/data"), 422, "folder_not_in_library")


def test_adding_a_root_queues_a_scan(home: Home) -> None:
    home.connect()
    asks(home)
    root = home.ask("POST", "/roots", home.folder(exclusions=[" *.tmp ", "", "*.tmp"]), status=201)
    assert root == {
        "id": 1,
        "server_id": 1,
        "library_id": "1",
        "library_state": "ok",
        "server_folder": "/data/films",
        "name": "Films",
        "kind": "movie",
        "path": str(home.media / "films"),
        "exclusions": ["*.tmp"],
        "may_write": False,
        "automatic": False,
        "older": False,
        "older_lacking": 0,
        "new_videos_waiting": None,
        "health": "ok",
        "health_message": None,
        "last_complete_scan": None,
        "videos": 0,
        "needs_accept": False,
        "scan": root["scan"],
    }
    assert (root["scan"]["state"], root["scan"]["started_by"]) == ("queued", "owner")
    assert asks(home) == ["wake"]
    assert home.ask("GET", "/roots")["items"] == [root]


def test_the_same_folder_twice_at_the_same_time(home: Home) -> None:
    home.connect()

    def meanwhile(asked: Asked, answer: Any) -> Any:
        home.fake.change = lambda asked, answer: answer
        home.add()
        return answer

    home.fake.change = meanwhile
    home.refused("POST", "/roots", home.folder(), 409, "changed")
    assert home.ask("GET", "/roots")["total"] == 1


def test_a_server_switched_while_a_folder_is_added(home: Home) -> None:
    home.connect()

    def meanwhile(asked: Asked, answer: Any) -> Any:
        home.fake.change = lambda asked, answer: answer
        with sessions_of(home.client).begin() as db:
            db.execute(update(MediaServer).values(server_id="server-2"))
        return answer

    home.fake.change = meanwhile
    home.refused("POST", "/roots", home.folder(), 409, "changed")


def test_change_a_root(home: Home) -> None:
    home.connect()
    root = home.add()
    home.scan()
    asks(home)
    assert home.ask("PATCH", f"/roots/{root}", {"name": "  Cinema "})["name"] == "Cinema"
    assert home.ask("GET", "/scans")["total"] == 1
    changed = home.ask("PATCH", f"/roots/{root}", {"exclusions": ["Film 1"]})
    assert (changed["exclusions"], changed["scan"]["state"]) == (["Film 1"], "queued")
    assert asks(home) == ["wake"]
    home.scan()
    assert home.ask("GET", "/roots")["items"][0]["videos"] == 9
    home.ask("PATCH", f"/roots/{root}", {"name": " "}, status=422)


def test_a_new_path_stops_the_scan_and_starts_another(home: Home) -> None:
    home.connect()
    root = home.add()
    home.scan()
    with sessions_of(home.client).begin() as db:
        running = Scan(root_id=root, state=ScanState.RUNNING, started_by=Actor.SCHEDULE)
        db.add(running)
        db.flush()
        old = running.id
    (home.media / "films").rename(home.media / "cinema")
    # The media server is not needed for this.
    home.fake.replies["/System/Info/Public"] = Reply(503)
    changed = home.ask("PATCH", f"/roots/{root}", {"path": str(home.media / "cinema")})
    assert (changed["path"], changed["scan"]["state"]) == (str(home.media / "cinema"), "queued")
    scans = {scan["id"]: scan["state"] for scan in home.ask("GET", "/scans")["items"]}
    assert scans[old] == "stopped"
    home.scan()
    after = home.ask("GET", "/roots")["items"][0]
    assert (after["scan"]["state"], after["videos"], after["scan"]["missing"]) == ("done", 10, 0)


def test_a_new_path_without_the_known_files_needs_a_confirmation(home: Home) -> None:
    home.connect()
    root = home.add()
    home.scan()
    body = {"path": str(home.media / "tv")}
    home.refused("PATCH", f"/roots/{root}", body, 409, "few_files_found")
    home.refused("PATCH", f"/roots/{root}", {"path": "/nowhere", "confirm": True}, 409, "missing")
    assert home.ask("PATCH", f"/roots/{root}", body | {"confirm": True})["path"] == body["path"]


def contents(folder: Path) -> dict[Path, bytes]:
    return {path: path.read_bytes() for path in folder.rglob("*") if path.is_file()}


def may_write(home: Home) -> list[bool]:
    return [root["may_write"] for root in home.ask("GET", "/roots")["items"]]


def allowing(home: Home, **more: object) -> dict[str, object]:
    return {"may_write": True, "shown_path": str(home.media / "films")} | more


def test_writing_is_allowed_for_one_folder_and_taken_back(home: Home) -> None:
    home.connect()
    root = home.add()
    home.add(library_id="2", server_folder="/data/shows", path=str(home.media / "tv"))
    home.scan()
    before = contents(home.media)
    assert may_write(home) == [False, False]
    assert home.ask("PATCH", f"/roots/{root}", allowing(home))["may_write"] is True
    assert may_write(home) == [True, False]
    home.ask("PATCH", f"/roots/{root}", {"name": "Cinema"})
    assert may_write(home) == [True, False]
    assert contents(home.media) == before
    # Also while its disk is away.
    (home.media / "films").rename(home.media / "away")
    home.ask("PATCH", f"/roots/{root}", {"may_write": False})
    assert may_write(home) == [False, False]


def test_a_folder_that_cannot_be_written_is_not_opened_for_it(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    home.connect()
    root = home.add()
    home.scan()
    before = home.ask("GET", "/roots")
    refuse_new_files(monkeypatch, errno.EROFS)
    home.refused("PATCH", f"/roots/{root}", allowing(home, name="New"), 409, "folder_read_only")
    assert home.ask("GET", "/roots") == before


@pytest.mark.parametrize("state", ["stored", "empty", "gone", "other files"])
def test_a_folder_that_is_away_is_not_opened_for_writing(home: Home, state: str) -> None:
    home.connect()
    root = home.add()
    home.scan()
    films = home.media / "films"
    if state == "stored":
        with sessions_of(home.client).begin() as db:
            db.execute(update(Root).values(health=Health.UNRECOGNIZED, health_detail="Only 1 of 9."))
    else:
        films.rename(home.media / "away")
    if state in ("empty", "other files"):
        films.mkdir()
    if state == "other files":
        (films / "other.mkv").touch()
    home.refused("PATCH", f"/roots/{root}", allowing(home), 409, "folder_away")
    assert may_write(home) == [False]
    assert not films.exists() or [path.name for path in films.glob(".*")] == []


def test_a_new_path_takes_the_permission_back(home: Home) -> None:
    home.connect()
    root = home.add()
    home.scan()
    home.ask("PATCH", f"/roots/{root}", allowing(home))
    path = str(home.media / "cinema")
    (home.media / "films").rename(path)
    home.refused("PATCH", f"/roots/{root}", allowing(home, path=path), 422, "invalid_request")
    home.ask("PATCH", f"/roots/{root}", {"path": path})
    assert may_write(home) == [False]


def test_a_folder_that_moves_while_writing_is_tried(home: Home, monkeypatch: pytest.MonkeyPatch) -> None:
    home.connect()
    root = home.add()
    home.scan()
    real = LibraryFiles.why_not_writable

    def move_meanwhile(files: LibraryFiles, root_id: int, place: Path) -> Any:
        with sessions_of(home.client).begin() as db:
            db.get_one(Root, root_id).raw_path = b"/elsewhere"
        return real(files, root_id, place)

    monkeypatch.setattr(LibraryFiles, "why_not_writable", move_meanwhile)
    home.refused("PATCH", f"/roots/{root}", allowing(home), 409, "changed")
    assert may_write(home) == [False]


def test_the_permission_is_for_the_path_that_was_shown(home: Home, monkeypatch: pytest.MonkeyPatch) -> None:
    home.connect()
    root = home.add()
    home.scan()
    monkeypatch.setattr(LibraryFiles, "why_not_writable", lambda *_: pytest.fail("was tried"))
    home.refused("PATCH", f"/roots/{root}", allowing(home, shown_path="/media/old"), 409, "changed")
    home.refused("PATCH", f"/roots/{root}", {"may_write": True}, 422, "invalid_request")
    assert may_write(home) == [False]


def test_a_folder_behind_a_link_is_allowed_for_where_it_leads(home: Home) -> None:
    home.connect()
    films, disk, link = home.media / "films", home.media / "disk1", home.media / "films-link"
    films.rename(disk)
    link.symlink_to(disk)
    root = home.add(path=str(link))
    home.scan()
    home.ask("PATCH", f"/roots/{root}", allowing(home, shown_path=str(link)))
    with sessions_of(home.client)() as db:
        assert db.get_one(Root, root).allowed_place == os.fsencode(disk)
    files = LibraryFiles(home.media.parent / "config" / "journals")
    files.service(root, link, disk).create(disk / "Film 1" / "Film 1.srt", b"x")
    outside = home.media / "outside"
    outside.mkdir()
    link.unlink()
    link.symlink_to(outside)
    with pytest.raises(NotAllowed) as refused:
        files.service(root, link, disk)
    assert refused.value.problem == "folder_elsewhere"
    assert may_write(home) == [True]
    home.ask("PATCH", f"/roots/{root}", {"may_write": False})
    with sessions_of(home.client)() as db:
        assert db.get_one(Root, root).allowed_place is None


def test_a_folder_swapped_for_a_link_after_the_look_is_not_written(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    home.connect()
    root = home.add()
    home.scan()
    films, outside, real = home.media / "films", home.media / "outside", root_routes.health_of
    outside.mkdir()
    before = outside.stat().st_mtime_ns

    def look_then_swap(*args: Any) -> Any:
        found = real(*args)
        films.rename(home.media / "away")
        films.symlink_to(outside)
        return found

    monkeypatch.setattr(root_routes, "health_of", look_then_swap)
    home.refused("PATCH", f"/roots/{root}", allowing(home), 409, "folder_not_writable")
    assert may_write(home) == [False]
    assert outside.stat().st_mtime_ns == before


def test_a_journal_that_cannot_be_used_is_not_an_error_of_the_library(home: Home) -> None:
    home.connect()
    root = home.add()
    home.scan()
    (home.media.parent / "config" / "journals").touch()
    home.refused("PATCH", f"/roots/{root}", allowing(home), 409, "folder_not_writable")


def interrupted_change(home: Home, root: int) -> Journal:
    """The film's subtitle has been taken away, and the new one is not there yet."""
    films, journal = home.media / "films", Journal(home.media.parent / "config" / "journals" / str(root))
    subtitle = films / "Film 1" / "Film 1.srt"
    subtitle.write_bytes(b"old")

    with pytest.raises(KeyboardInterrupt):
        FileService(films, journal, on_step=stopped_at(State.PUBLISHED)).replace(
            subtitle, b"new", fingerprint(subtitle)
        )
    assert not subtitle.exists()
    return journal


@pytest.mark.parametrize("removing", [False, True])
def test_what_was_interrupted_is_finished_before_the_folder_goes(home: Home, removing: bool) -> None:
    home.connect()
    root = home.add()
    home.scan()
    journal = interrupted_change(home, root)
    if removing:
        home.ask("DELETE", f"/roots/{root}", status=204)
    else:
        home.ask("PATCH", f"/roots/{root}", {"path": str(home.media / "tv"), "confirm": True})
    assert (home.media / "films" / "Film 1" / "Film 1.srt").read_bytes() == b"old"
    assert journal.unfinished() == []


@pytest.mark.parametrize("removing", [False, True])
def test_a_folder_with_an_unfinished_change_goes_only_when_the_owner_gives_that_up(
    home: Home, removing: bool, caplog: pytest.LogCaptureFixture
) -> None:
    home.connect()
    root = home.add()
    home.scan()
    journal = interrupted_change(home, root)
    films, address = home.media / "films", f"/roots/{root}"
    films.rename(home.media / "away")
    move = {"path": str(home.media / "tv"), "confirm": True}
    if removing:
        home.refused("DELETE", address, None, 409, "unfinished_changes")
        home.ask("DELETE", address, status=204, leave_unfinished=True)
    else:
        home.refused("PATCH", address, move, 409, "unfinished_changes")
        assert home.ask("GET", "/roots")["items"][0]["path"] == str(films)
        home.ask("PATCH", address, move | {"leave_unfinished": True})
        home.ask("PATCH", address, {"path": str(home.media / "away"), "confirm": True})
    assert journal.unfinished() == []
    assert len(journal.unfinished(with_given_up=True)) == 1
    assert "gave up 1 unfinished" in caplog.text
    assert str(films) not in caplog.text


def test_a_change_is_given_up_before_the_path_is_forgotten(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    home.connect()
    root = home.add()
    home.scan()
    interrupted_change(home, root)
    before, real = contents(home.media), root_routes.request_scan

    def recover_meanwhile(*args: Any, **kwargs: Any) -> Any:
        LibraryFiles(home.media.parent / "config" / "journals").recover(root)
        return real(*args, **kwargs)

    monkeypatch.setattr(root_routes, "request_scan", recover_meanwhile)
    body = {"path": str(home.media / "tv"), "confirm": True, "leave_unfinished": True}
    home.ask("PATCH", f"/roots/{root}", body)
    assert contents(home.media) == before


@pytest.mark.parametrize("removing", [False, True])
def test_a_change_is_finished_after_all_when_the_folder_stays(
    home: Home, monkeypatch: pytest.MonkeyPatch, removing: bool
) -> None:
    home.connect()
    root = home.add()
    home.scan()
    journal, address = interrupted_change(home, root), f"/roots/{root}"

    def refuse(*_: Any, **__: Any) -> None:
        raise ApiError(409, "changed", "Try again.")

    monkeypatch.setattr(root_routes, "delete" if removing else "request_scan", refuse)
    if removing:
        home.ask("DELETE", address, status=409, leave_unfinished=True)
    else:
        body = {"path": str(home.media / "tv"), "confirm": True, "leave_unfinished": True}
        home.refused("PATCH", address, body, 409, "changed")
    assert len(journal.unfinished()) == 1
    LibraryFiles(home.media.parent / "config" / "journals").recover(root)
    assert (home.media / "films" / "Film 1" / "Film 1.srt").read_bytes() == b"old"


@pytest.mark.parametrize("removing", [False, True])
def test_a_folder_stays_when_giving_up_cannot_be_noted(
    home: Home, monkeypatch: pytest.MonkeyPatch, removing: bool
) -> None:
    home.connect()
    root = home.add()
    home.scan()
    interrupted_change(home, root)
    before, address = home.ask("GET", "/roots"), f"/roots/{root}"

    def refuse(*_: Any) -> None:
        raise JournalUnusable("full")

    monkeypatch.setattr(Journal, "give_up", refuse)
    if removing:
        home.ask("DELETE", address, status=409, leave_unfinished=True)
    else:
        body = {"path": str(home.media / "tv"), "confirm": True, "leave_unfinished": True}
        home.refused("PATCH", address, body, 409, "unfinished_changes")
    assert home.ask("GET", "/roots") == before


def test_no_journal_is_read_while_nobody_else_can_write(home: Home, monkeypatch: pytest.MonkeyPatch) -> None:
    home.connect()
    root = home.add()
    home.scan()
    interrupted_change(home, root)
    real = root_routes.lock_writes

    def lock(db: Any) -> None:
        real(db)
        monkeypatch.setattr(Journal, "unfinished", lambda *_, **__: pytest.fail("was read"))

    monkeypatch.setattr(root_routes, "lock_writes", lock)
    home.ask("PATCH", f"/roots/{root}", {"path": str(home.media / "tv"), "confirm": True})
    monkeypatch.undo()
    monkeypatch.setattr(root_routes, "lock_writes", lock)
    home.ask("DELETE", f"/roots/{root}", status=204)


def test_a_disk_that_never_answers_can_still_be_given_up(home: Home, monkeypatch: pytest.MonkeyPatch) -> None:
    home.connect()
    root = home.add()
    home.scan()
    interrupted_change(home, root)
    release = threading.Event()
    monkeypatch.setattr(LibraryFiles, "recover", lambda *_: release.wait(30))
    monkeypatch.setattr(root_routes, "LOOK_LIMIT", 0.2)
    home.refused("DELETE", f"/roots/{root}", None, 409, "unfinished_changes")
    home.ask("DELETE", f"/roots/{root}", status=204, leave_unfinished=True)
    release.set()


def test_a_start_removes_what_a_killed_trial_left(tmp_path: Path) -> None:
    with at_home(tmp_path) as home:
        home.connect()
        root = home.add()
    films, config = home.media / "films", config_in(tmp_path)

    journal = Journal(config.journals / str(root))
    with pytest.raises(KeyboardInterrupt):
        FileService(films, journal, on_step=stopped_at(State.PUBLISHED)).can_write(films)
    assert len([*films.glob(".submon-*")]) == 1
    with running(config):
        deadline = time.monotonic() + 20
        while journal.unfinished():
            assert time.monotonic() < deadline
            time.sleep(0.01)
    assert [*films.glob(".submon-*")] == []


def test_a_root_cannot_change_to_a_library_of_another_kind(home: Home) -> None:
    home.connect()
    root = home.add()
    body = {"link": {"library_id": "2", "server_folder": "/data/shows"}, "confirm": True}
    home.refused("PATCH", f"/roots/{root}", body, 409, "other_kind")
    check = home.ask("POST", "/roots/check", home.folder(**body["link"], root_id=root))  # type: ignore[arg-type]
    assert (check["confirmed"], check["problem"]) == (False, "other_kind")
    home.refused("POST", "/roots/check", home.folder(root_id=99), 404, "not_found")


def test_a_library_the_server_no_longer_has(home: Home) -> None:
    home.connect()
    home.add()
    home.scan()
    libraries = home.fake.libraries
    for there, state in ((libraries[1:], "gone"), (libraries, "ok")):
        home.fake.libraries = there
        read_server(home)
        home.fake.asked.clear()
        root = home.ask("GET", "/roots")["items"][0]
        assert (root["library_state"], root["videos"]) == (state, 10)
        assert home.fake.asked == []
    assert {identity for _, identity in known(home)} == {"known"}


def test_removing_a_root_forgets_it_and_touches_no_file(home: Home) -> None:
    home.connect()
    root = home.add()
    home.scan()
    folder = home.media / "films"
    before = {path: path.stat().st_mtime_ns for path in folder.rglob("*")}
    worker = service_of(home.client).worker
    worker._unrecorded = False
    asks(home)
    home.ask("DELETE", f"/roots/{root}", status=204)
    assert asks(home) == ["wake"]
    assert worker._unrecorded
    assert {path: path.stat().st_mtime_ns for path in folder.rglob("*")} == before
    with sessions_of(home.client)() as db:
        for model in (Root, MediaFile, SubtitleFile, Scan, Coverage):
            assert db.scalar(select(func.count()).select_from(model)) == 0
    home.refused("DELETE", f"/roots/{root}", None, 404, "not_found")


def test_a_running_scan_ends_when_its_root_is_removed(home: Home) -> None:
    home.connect()
    root = home.add()
    with sessions_of(home.client)() as db:
        scan = db.scalars(select(Scan.id)).one()
    looked = []

    def stop() -> bool:
        if not looked:
            home.ask("DELETE", f"/roots/{root}", status=204)
        looked.append(1)
        return False

    run_scan(sessions_of(home.client), scan, stop=stop)
    assert len(looked) == 1
    assert known(home) == []


def test_a_busy_root_gives_the_scan_it_has(home: Home) -> None:
    home.connect()
    root = home.add()
    home.scan()
    asks(home)
    first = home.ask("POST", "/scans", {"root_id": root})
    assert asks(home) == ["wake"]
    assert home.ask("POST", "/scans", {"root_id": root}) == first
    assert first["root_name"] == "Films"
    home.refused("POST", "/scans", {"root_id": 99}, 404, "not_found")
    stopped = home.ask("POST", f"/scans/{first['id']}/stop")
    assert (stopped["state"], stopped["finished"] is None) == ("stopped", False)
    assert home.ask("POST", f"/scans/{first['id']}/stop") == stopped
    home.refused("POST", "/scans/99/stop", None, 404, "not_found")


def test_scans_come_in_parts_with_the_newest_first(home: Home) -> None:
    home.connect()
    root = home.add()
    with sessions_of(home.client).begin() as db:
        db.execute(
            insert(Scan),
            [{"root_id": root, "state": ScanState.DONE, "started_by": Actor.SCHEDULE} for _ in range(59)],
        )
    first = home.ask("GET", "/scans")
    assert (first["total"], first["skip"], len(first["items"])) == (60, 0, 25)
    assert [scan["id"] for scan in first["items"]] == list(range(60, 35, -1))
    last = home.ask("GET", "/scans?skip=99&limit=10")
    assert (last["skip"], [scan["id"] for scan in last["items"]]) == (50, list(range(10, 0, -1)))
    assert home.ask("GET", f"/scans?root_id={root}&at=20&before=2")["skip"] == 38
    none = home.ask("GET", "/scans?root_id=99")
    assert none == {"items": [], "total": 0, "skip": 0}


def test_names_that_are_not_text_do_not_break_the_answer(home: Home) -> None:
    home.connect()
    root = home.add()
    name = os.fsdecode(b"caf\xe9")
    with sessions_of(home.client).begin() as db:
        values = {"unreadable": [name] * 50, "vanished": [name], "last_folder": name}
        db.execute(update(Scan).values(values))
        db.execute(update(Root).values(raw_path=b"/m/\xe9", path="/m/�"))
    scan = home.ask("GET", "/scans")["items"][0]
    assert scan["unreadable"] == ["caf�"] * 20
    assert (scan["unreadable_total"], scan["vanished_total"], scan["last_folder"]) == (50, 1, "caf�")
    assert home.ask("GET", "/roots")["items"][0]["path"] == "/m/�"
    home.ask("PATCH", f"/roots/{root}", {"name": "Still", "path": "/m/�"})
    with sessions_of(home.client)() as db:
        assert db.scalars(select(Root.raw_path)).one() == b"/m/\xe9"


def test_a_sharp_drop_is_accepted(home: Home) -> None:
    home.connect()
    root = home.add()
    home.scan()
    home.refused("POST", f"/roots/{root}/accept", last_scan(home), 409, "nothing_to_accept")
    for name in FILMS[:4]:
        (home.media / "films" / name).unlink()
    home.ask("POST", "/scans", {"root_id": root})
    home.scan()
    [found] = home.ask("GET", "/roots")["items"]
    assert (found["needs_accept"], found["scan"]["state"], found["videos"]) == (
        True,
        "needs_confirmation",
        10,
    )

    asks(home)
    seen = last_scan(home)
    home.refused("POST", f"/roots/{root}/accept", None, 422, "invalid_request")
    queued = home.ask("POST", f"/roots/{root}/accept", seen)
    assert (queued["needs_accept"], queued["scan"]["state"]) == (False, "queued")
    assert asks(home) == ["wake"]
    # A second click does not accept what a later scan finds.
    with sessions_of(home.client).begin() as db:
        db.execute(update(Scan).where(Scan.id == queued["scan"]["id"]).values(state=ScanState.RUNNING))
    again = home.ask("POST", f"/roots/{root}/accept", seen)
    assert again["scan"]["id"] == queued["scan"]["id"]
    run_scan(sessions_of(home.client), queued["scan"]["id"], stop=lambda: False)
    [found] = home.ask("GET", "/roots")["items"]
    assert (found["needs_accept"], found["scan"]["state"], found["videos"]) == (False, "done", 6)


def test_an_unrecognized_folder_is_accepted(home: Home) -> None:
    home.connect()
    root = home.add()
    home.scan()
    (home.media / "films").rename(home.media / "old")
    make_library(home.media / "films", {"New/New.mkv": b"new"})
    home.ask("POST", "/scans", {"root_id": root})
    home.scan()
    [found] = home.ask("GET", "/roots")["items"]
    assert (found["health"], found["needs_accept"]) == ("unrecognized", True)
    assert "0 of 10" in found["health_message"]
    home.ask("POST", f"/roots/{root}/accept", last_scan(home))
    home.scan()
    [found] = home.ask("GET", "/roots")["items"]
    assert (found["health"], found["videos"], found["needs_accept"]) == ("ok", 1, False)
    home.refused("POST", "/roots/99/accept", {"scan_id": 1}, 404, "not_found")


def test_only_the_drop_that_the_owner_saw_is_accepted(home: Home) -> None:
    home.connect()
    root = home.add()
    home.scan()
    seen = []
    for gone in (FILMS[:4], FILMS[4:8]):
        for name in gone:
            (home.media / "films" / name).unlink()
        home.ask("POST", "/scans", {"root_id": root})
        home.scan()
        seen.append(last_scan(home))
    before = home.get("/scans")
    message = home.refused("POST", f"/roots/{root}/accept", seen[0], 409, "newer_scan")
    assert "scan" in message
    assert home.get("/scans") == before
    assert home.get("/roots")["items"][0]["videos"] == 10
    home.ask("POST", f"/roots/{root}/accept", seen[1])
    home.scan()
    assert home.get("/roots")["items"][0]["videos"] == 2


@pytest.mark.parametrize("what", ["start", "stop"])
def test_a_root_that_goes_just_before_its_scan_is_changed(home: Home, what: str) -> None:
    home.connect()
    root = home.add()
    sessions = sessions_of(home.client)
    gone = []

    def remove(connection: Any, cursor: Any, statement: str, *_: object) -> None:
        if statement.startswith("UPDATE") and not gone:
            gone.append(statement)
            with sessions.begin() as db:
                db.execute(delete(Root).where(Root.id == root))

    engine = sessions.kw["bind"]
    event.listen(engine, "before_cursor_execute", remove)
    path, body = (
        ("/scans", {"root_id": root})
        if what == "start"
        else (f"/scans/{last_scan(home)['scan_id']}/stop", None)
    )
    try:
        home.refused("POST", path, body, 404, "not_found")
    finally:
        event.remove(engine, "before_cursor_execute", remove)
    assert gone


def test_every_problem_of_a_folder_has_a_message() -> None:
    assert set(root_routes._PROBLEMS) == set(get_args(FolderProblem.__value__))


def test_progress(home: Home) -> None:
    empty = home.ask("GET", "/progress")
    counts = dict.fromkeys(("scans", "waiting", "probes", "checks", "evaluations", "on_server"), 0)
    assert empty == counts | {"subtitles": 0, "paused": False, "running": None}
    home.connect()
    root = home.add()
    home.scan()
    assert home.ask("GET", "/progress") == empty | {"waiting": 10, "probes": 10, "evaluations": 10}
    with sessions_of(home.client).begin() as db:
        db.add(Scan(root_id=root, state=ScanState.RUNNING, started_by=Actor.OWNER, files_seen=7))
    running = home.ask("GET", "/progress")
    expected = {"id": 2, "root_id": root, "root_name": "Films", "files_seen": 7}
    assert (running["scans"], running["running"]) == (1, expected)


def test_the_progress_is_of_one_moment(home: Home) -> None:
    home.connect()
    root = home.add()
    home.scan()
    sessions = sessions_of(home.client)
    with sessions.begin() as db:
        scan = Scan(root_id=root, state=ScanState.RUNNING, started_by=Actor.OWNER, files_seen=7)
        db.add(scan)
        db.flush()
        id = scan.id

    def turn(state: ScanState) -> None:
        with sessions.begin() as db:
            db.execute(update(Scan).where(Scan.id == id).values(state=state))

    during = home.ask("GET", "/progress")
    turn(ScanState.DONE)
    after = home.ask("GET", "/progress")
    assert ((during["scans"], after["scans"]), after["running"]) == ((1, 0), None)
    for number in range(1, 30):
        turn(ScanState.RUNNING)
        with before_statement(sessions, number, lambda: turn(ScanState.DONE)) as seen:
            found = home.ask("GET", "/progress")
        assert found in (during, after), seen[min(number, len(seen)) - 1]
        if len(seen) < number:
            break
    assert 3 < number < 29


def test_settings(home: Home) -> None:
    defaults = {"probe_workers": 4, "language_workers": 4, "schedule": "nightly", "paused": False} | {
        "timing_check": "always",
        "reserve": 20,
    }
    limits = {"most_probe_workers": 16, "most_language_workers": 8}
    assert home.ask("GET", "/settings") == defaults | limits
    asks(home)
    change = {"probe_workers": 16, "schedule": "manual", "paused": True}
    assert home.ask("PATCH", "/settings", change) == defaults | change | limits
    assert asks(home) == ["wake"]
    assert home.ask("PATCH", "/settings", {"paused": False})["schedule"] == "manual"
    assert home.ask("GET", "/progress")["paused"] is False
    for schedule in SCHEDULES:
        assert home.ask("PATCH", "/settings", {"schedule": schedule})["schedule"] == schedule


def test_a_changed_setting_is_an_event(home: Home) -> None:
    home.ask("PATCH", "/settings", {"schedule": "manual", "probe_workers": 4})
    home.ask("PATCH", "/settings", {"schedule": "manual"})
    home.ask("PATCH", "/settings", {"schedule": "nightly", "paused": True})
    second, first = home.get("/activity", type="settings")["items"]
    assert (first["kind"], first["actor"], first["reason"]) == ("settings_changed", "owner", None)
    assert first["detail"] == {
        "type": "settings",
        "from": {"schedule": "nightly"},
        "to": {"schedule": "manual"},
    }
    assert second["detail"] == {
        "type": "settings",
        "from": {"schedule": "manual", "paused": False},
        "to": {"schedule": "nightly", "paused": True},
    }


@pytest.mark.parametrize(
    "change",
    [
        {"probe_workers": 0},
        {"probe_workers": 17},
        {"timing_check": "sometimes"},
        {"language_workers": 9},
        {"language_workers": True},
        {"probe_workers": "4"},
        {"probe_workers": 10**30},
        {"schedule": "hourly"},
        {"paused": 1},
        {"first_profile_made": False},
    ],
)
def test_settings_that_make_no_sense(home: Home, change: dict[str, object]) -> None:
    error = home.ask("PATCH", "/settings", {"schedule": "manual"} | change, status=422)["error"]
    assert error["code"] == "invalid_request"
    with sessions_of(home.client)() as db:
        assert db.scalars(select(Setting.name)).all() == ["first_profile_made"]
        assert read_settings(db).schedule == "nightly"


def test_ids_that_do_not_fit_are_refused(home: Home) -> None:
    for id in ("0", "x", str(2**63)):
        home.refused("DELETE", f"/roots/{id}", None, 422, "invalid_request")
        home.refused("GET", f"/scans?root_id={id}", None, 422, "invalid_request")
    for skip in ("-1", "x"):
        home.refused("GET", f"/scans?skip={skip}", None, 422, "invalid_request")
    home.ask("GET", f"/scans?skip={10**30}")


def test_text_that_cannot_be_stored_is_refused(home: Home) -> None:
    home.connect()
    for name in ("name", "path", "library_id", "server_folder"):
        content = json.dumps(home.folder() | {name: "\ud800"})
        answer = home.client.post(f"{API}/roots", content=content)
        assert answer.status_code == 422, name


def two_folders(large: int, small: int) -> FakeLibrary:
    """The small folder comes last in the list, as one that was added later."""
    library = films(tuple(f"Film {n}/Film {n}.mkv" for n in range(large)))
    more = films(tuple(f"New {n}/New {n}.mkv" for n in range(small)), "/data/new")
    for title in more.titles:
        title.id = f"new-{title.id}"
    return replace(library, folders=("/data/films", "/data/new"), titles=library.titles + more.titles)


def unreachable_part(home: Home, first: int) -> None:
    """The server gives no page of the list from there on."""

    def change(asked: Asked, answer: Any) -> Any:
        if asked.path == "/Items" and int(asked.query["StartIndex"]) + len(answer["Items"]) > first:
            return []
        return answer

    home.fake.change = change


@pytest.mark.parametrize("small", [1, 2, 300])
def test_a_small_folder_of_a_large_library(home: Home, small: int) -> None:
    home.fake.libraries = [two_folders(6000, small)]
    make_library(home.media / "new", {f"New {n}/New {n}.mkv": b"x" for n in range(small)})
    home.connect()
    [library] = home.ask("GET", "/servers/1/libraries")["items"]
    folder = library["folders"][1]
    assert folder["problem"] is None
    assert folder["suggestion"]["path"] == str(home.media / "new")
    body = home.folder(server_folder="/data/new", path=str(home.media / "new"))
    check = home.ask("POST", "/roots/check", body)
    assert (check["confirmed"], check["problem"]) == (True, None)
    assert check["sampled"] == check["found"] >= min(small, 10)
    home.ask("POST", "/roots", body, status=201)


def test_a_folder_the_sample_did_not_reach_is_not_called_empty(home: Home) -> None:
    home.fake.libraries = [two_folders(6000, 50)]
    make_library(home.media / "new", {f"New {n}/New {n}.mkv": b"x" for n in range(50)})
    home.connect()
    unreachable_part(home, 6000)
    [library] = home.ask("GET", "/servers/1/libraries")["items"]
    assert library["problem"] is None
    folder = library["folders"][1]
    assert (folder["problem"], folder["sampled"], folder["suggestion"]) == ("not_in_sample", 0, None)
    body = home.folder(server_folder="/data/new", path=str(home.media / "new"))
    check = home.ask("POST", "/roots/check", body)
    assert (check["confirmed"], check["problem"]) == (False, "not_in_sample")
    home.refused("POST", "/roots", body, 409, "not_in_sample")
    home.ask("POST", "/roots", body | {"confirm": True}, status=201)


def test_one_hit_of_a_thin_sample_confirms_nothing(home: Home) -> None:
    home.fake.libraries = [two_folders(6000, 50)]
    # One of them is among the first pages.
    titles = home.fake.libraries[0].titles
    titles.insert(5, titles.pop())
    make_library(home.media / "new", {"New 49/New 49.mkv": b"x"})
    home.connect()
    unreachable_part(home, 6000)
    body = home.folder(server_folder="/data/new", path=str(home.media / "new"))
    check = home.ask("POST", "/roots/check", body)
    assert (check["sampled"], check["found"]) == (1, 1)
    assert (check["confirmed"], check["problem"]) == (False, "few_compared")
    [library] = home.ask("GET", "/servers/1/libraries")["items"]
    assert library["folders"][1]["suggestion"]["problem"] == "few_compared"
    home.refused("POST", "/roots", body, 409, "few_compared")


@pytest.fixture
def dead(home: Home, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A folder that never answers, as on a share whose machine is off."""
    folder = home.media / "z-dead"
    folder.mkdir()
    release = threading.Event()
    real = os.scandir

    def scandir(path: Any = ".") -> Any:
        if str(path) == str(folder):
            release.wait(60)
        return real(path)

    monkeypatch.setattr(os, "scandir", scandir)
    monkeypatch.setattr(server_routes, "LOOK_LIMIT", 0.5)
    yield folder
    release.set()


def took(work: Callable[[], object]) -> float:
    begin = time.monotonic()
    work()
    return time.monotonic() - begin


def test_a_folder_that_does_not_answer_holds_up_nothing(home: Home, dead: Path) -> None:
    home.connect()
    root = home.add()
    body = home.folder(path=str(dead))
    link = {"library_id": "2", "server_folder": "/data/shows"}
    assert took(lambda: home.refused("POST", "/roots", body, 424, "too_slow")) < 3
    home.refused("PATCH", f"/roots/{root}", {"path": str(dead)}, 424, "too_slow")

    with ThreadPoolExecutor(12) as pool:
        checks = [pool.submit(home.refused, "POST", "/roots/check", body, 424, "too_slow") for _ in range(12)]
        time.sleep(0.1)
        assert took(lambda: home.ask("PATCH", f"/roots/{root}", {"name": "New", "exclusions": ["x"]})) < 0.4
        assert took(lambda: home.ask("POST", "/servers/test", home.server(token=""))) < 0.4
        for check in checks:
            check.result()
    # As many are left behind as may be. The next ones do not wait.
    waiting = [thread for thread in threading.enumerate() if thread.name == "look"]
    assert len(waiting) == MOST_LOOKS
    assert all(thread.daemon for thread in waiting)
    assert took(lambda: home.refused("POST", "/roots/check", body, 424, "too_slow")) < 0.4
    home.refused("PATCH", f"/roots/{root}", {"link": link}, 424, "too_slow")


def test_looks_that_end_give_their_place_back(home: Home) -> None:
    home.connect()
    for _ in range(MOST_LOOKS + 2):
        home.ask("POST", "/roots/check", home.folder())
        home.ask("POST", "/roots/check", home.folder(path="films"))


def test_suggestions_that_were_found_survive_a_folder_that_does_not_answer(home: Home, dead: Path) -> None:
    make_library(home.media / "share/deep", dict.fromkeys(FILMS, b"x"))
    home.fake.libraries.append(films(("Gone/a.mkv",), "/data/gone", "9"))
    home.connect()
    home.ask("GET", "/servers/1/libraries")
    libraries = home.ask("GET", "/servers/1/libraries")["items"]
    folders = [library["folders"][0] for library in libraries]
    assert [folder["problem"] for folder in folders] == [None, None, "too_slow"]
    assert folders[1]["suggestion"]["path"] == str(home.media / "tv")


def test_the_problem_of_the_server_has_a_code(home: Home) -> None:
    home.connect()
    home.add()
    home.scan()
    home.fake.replies["/System/Info"] = Reply(401)
    read_server(home)
    [server] = home.ask("GET", "/servers")["items"]
    assert server["problem"] == "refused"
    assert "did not accept the token" in server["problem_message"]
    del home.fake.replies["/System/Info"]
    read_server(home)
    [server] = home.ask("GET", "/servers")["items"]
    assert (server["problem"], server["problem_message"]) == (None, None)


def everything(home: Home) -> list[object]:
    """All that is known, apart from the connection itself."""
    with sessions_of(home.client)() as db:
        tables = [table for table in Base.metadata.sorted_tables if table.name != "media_server"]
        return [(table.name, db.execute(select(table)).all()) for table in tables]


@pytest.mark.parametrize("kind", ["plex", "jellyfin", "emby"])
@pytest.mark.parametrize("id", ["server-2", ""])
def test_another_server_at_the_stored_address_changes_nothing(tmp_path: Path, kind: str, id: str) -> None:
    with at_home(tmp_path, kind) as home:
        home.connect()
        home.add()
        home.scan()
        read_server(home)
        before, libraries = everything(home), home.fake.libraries
        # Its library with the same number has one of the films, under another name.
        home.fake.id = id
        home.fake.libraries = [films(FILMS[:1])]
        home.fake.libraries[0].titles[0].name = "Something else"
        home.fake.asked.clear()
        read_server(home)
        about_itself = {"/", "/identity", "/System/Info", "/System/Info/Public"}
        assert {asked.path for asked in home.fake.asked} <= about_itself
        assert everything(home) == before
        [server] = home.ask("GET", "/servers")["items"]
        assert server["problem"] == ("another_server" if id else "wrong_server")

        home.fake.id, home.fake.libraries = "server-1", libraries
        read_server(home)
        assert home.ask("GET", "/servers")["items"][0]["problem"] is None
        assert {identity for _, identity in known(home)} == {"known"}


def test_a_reading_of_the_previous_server_is_not_stored(home: Home) -> None:
    home.connect()
    root = home.add()
    home.scan()
    read_server(home)
    link = {"library_id": "1", "server_folder": "/data/films"}
    with serving(FakeMediaServer("jellyfin", [films()], id="server-2")) as other:
        body = home.server(address=other.address, confirm=True)
        held: list[object] = []

        def switch(asked: Asked, answer: Any) -> Any:
            if asked.path == "/Items" and not held:
                held.append(None)
                home.ask("PUT", "/servers/1", body)
                home.ask("PATCH", f"/roots/{root}", {"link": link})
                held[0] = everything(home)
            return answer

        home.fake.change = switch
        home.fake.libraries = [films(FILMS[:1])]
        read_server(home)
        assert everything(home) == held[0]
        assert home.ask("GET", "/servers")["items"][0]["problem"] is None


def test_asking_for_the_libraries_updates_the_problem(home: Home) -> None:
    home.connect()

    def problem() -> str | None:
        found: str | None = home.ask("GET", "/servers")["items"][0]["problem"]
        return found

    home.fake.replies["/System/Info"] = Reply(401)
    home.refused("GET", "/servers/1/libraries", None, 424, "refused")
    assert problem() == "refused"
    del home.fake.replies["/System/Info"]
    home.fake.id = "server-2"
    home.refused("POST", "/roots/check", home.folder(), 409, "another_server")
    assert problem() == "another_server"
    home.fake.id = "server-1"
    home.ask("GET", "/servers/1/libraries")
    assert problem() is None
    # Only another reading shows whether the films can be listed again.
    with sessions_of(home.client).begin() as db:
        db.execute(update(MediaServer).values(problem_code="bad_answer", problem="No"))
    asks(home)
    home.ask("GET", "/servers/1/libraries")
    assert (problem(), asks(home)) == ("bad_answer", ["server"])
    # Entering the same server again reads no list either.
    for token in ({"token": ""}, {}):
        kept = home.ask("PUT", "/servers/1", home.server(**token))
        assert (kept["problem"], kept["problem_message"], asks(home)) == ("bad_answer", "No", ["server"])
    read_server(home)
    assert problem() is None


def test_a_server_says_that_it_is_read(home: Home) -> None:
    worker = service_of(home.client).worker

    def reading() -> bool:
        found: bool = home.get("/servers")["items"][0]["reading"]
        return found

    home.connect()
    assert reading() is False
    assert home.ask("PUT", "/servers/1", home.server())["reading"] is True
    assert reading() is True
    worker._server_due = False
    assert reading() is False


def test_another_server_does_not_get_the_problem_of_the_last(home: Home) -> None:
    home.connect()
    with sessions_of(home.client).begin() as db:
        db.execute(update(MediaServer).values(problem_code="bad_answer", problem="No"))
    with serving(FakeMediaServer("plex", [films()], id="server-2")) as other:
        body = {"kind": "plex", "address": other.address, "token": TOKEN, "confirm": True}
        assert home.ask("PUT", "/servers/1", body)["problem"] is None


def test_the_folder_of_a_library_that_is_gone_is_suggested_again(home: Home) -> None:
    home.connect()
    root = home.add()
    shows = home.add(library_id="2", server_folder="/data/shows", path=str(home.media / "tv"))
    home.fake.libraries[0].id = "7"
    read_server(home)
    assert [each["library_state"] for each in home.get("/roots")["items"]] == ["gone", "ok"]

    first, second = home.get("/servers/1/libraries")["items"]
    suggestion = first["folders"][0]["suggestion"]
    assert (suggestion["path"], suggestion["problem"]) == (str(home.media / "films"), None)
    assert suggestion["confirmed"]
    assert second["folders"][0]["root_id"] == shows
    link = {"library_id": "7", "server_folder": "/data/films"}
    linked = home.ask("PATCH", f"/roots/{root}", {"link": link})
    assert (linked["library_id"], linked["library_state"]) == ("7", "ok")


@pytest.mark.parametrize("known", [None, "refused"])
def test_a_refused_library_list_is_the_problem_of_the_server(home: Home, known: str | None) -> None:
    home.connect()
    home.fake.replies["/Library/VirtualFolders"] = Reply(403)
    if known:
        read_server(home)
    for method, path, body in (
        ("GET", "/servers/1/libraries", None),
        ("POST", "/roots/check", home.folder()),
    ):
        home.refused(method, path, body, 424, "refused")
        assert home.ask("GET", "/servers")["items"][0]["problem"] == "refused"
    del home.fake.replies["/Library/VirtualFolders"]
    home.ask("POST", "/roots/check", home.folder())
    assert home.ask("GET", "/servers")["items"][0]["problem"] is None


def test_a_busy_database_does_not_hold_up_what_the_server_said(home: Home, tmp_path: Path) -> None:
    home.connect()
    home.fake.replies["/System/Info"] = Reply(401)
    with closing(sqlite3.connect(tmp_path / "config/submon.db", isolation_level=None)) as other:
        other.execute("BEGIN IMMEDIATE")
        assert took(lambda: home.refused("GET", "/servers/1/libraries", None, 424, "refused")) < 2
        other.execute("ROLLBACK")
    assert home.ask("GET", "/servers")["items"][0]["problem"] is None
    home.refused("GET", "/servers/1/libraries", None, 424, "refused")
    assert home.ask("GET", "/servers")["items"][0]["problem"] == "refused"
    with sessions_of(home.client)() as db:
        assert db.scalar(text("PRAGMA busy_timeout")) == 30_000


def test_the_problem_of_a_connection_that_was_replaced_is_not_stored(home: Home) -> None:
    home.connect()

    def replace_token(asked: Asked, answer: Any) -> Any:
        with sessions_of(home.client).begin() as db:
            db.execute(update(MediaServer).values(token=OTHER_TOKEN))
        return {}

    home.fake.change = replace_token
    home.refused("GET", "/servers/1/libraries", None, 424, "wrong_server")
    assert home.ask("GET", "/servers")["items"][0]["problem"] is None


def test_new_exclusions_do_not_undo_a_new_path(home: Home, tmp_path: Path) -> None:
    home.connect()
    root = home.add()
    before, after = (os.fsencode(home.media / name) for name in ("films", "cinema"))
    wrote: list[int] = []

    def meanwhile() -> None:
        # Refused where nobody else can write any more.
        with (
            closing(sqlite3.connect(tmp_path / "config/submon.db", timeout=0)) as other,
            suppress(sqlite3.OperationalError),
            other,
        ):
            other.execute("UPDATE root SET raw_path = ?", (after,))
            wrote.append(number)

    for number in range(1, 40):
        with sessions_of(home.client).begin() as db:
            db.execute(update(Root).values(raw_path=before))
        with before_statement(sessions_of(home.client), number, meanwhile) as seen:
            home.ask("PATCH", f"/roots/{root}", {"exclusions": [f"x{number}"]})
        with sessions_of(home.client)() as db:
            stored = db.scalars(select(Root.raw_path)).one()
        assert stored == (after if number in wrote else before), number
        if len(seen) < number:
            break
    assert 0 < len(wrote) < number < 39


def test_a_server_folder_is_added_once(home: Home) -> None:
    home.connect()
    home.add()
    make_library(home.media / "copy", dict.fromkeys(FILMS, b"x"))
    body = home.folder(path=str(home.media / "copy"))
    check = home.ask("POST", "/roots/check", body)
    assert (check["confirmed"], check["problem"]) == (False, "server_folder_added")
    home.refused("POST", "/roots", body | {"confirm": True}, 409, "server_folder_added")
    home.fake.libraries.append(films(folder="/data/copy", id="9"))
    other = home.add(library_id="9", server_folder="/data/copy", path=str(home.media / "copy"))
    link = {"library_id": "1", "server_folder": "/data/films"}
    home.refused("PATCH", f"/roots/{other}", {"link": link, "confirm": True}, 409, "server_folder_added")


def test_a_path_is_stored_without_dots(home: Home, tmp_path: Path) -> None:
    home.connect()
    elsewhere = make_library(tmp_path / "elsewhere/films", dict.fromkeys(FILMS, b"x")).parent
    (elsewhere / "inner").mkdir()
    (home.media / "link").symlink_to(elsewhere / "inner")
    media = home.media
    for typed, kept in (
        (f"{media}/tv/../films", media / "films"),
        (f"{media}/./films/", media / "films"),
        (f"/{media}/films", media / "films"),
        # `..` of a link is the folder above what it leads to.
        (f"{media}/link/../films", elsewhere / "films"),
    ):
        assert home.ask("POST", "/roots/check", home.folder(path=typed))["path"] == str(kept)
        root = home.ask("POST", "/roots", home.folder(path=typed), status=201)
        assert root["path"] == str(kept)
        home.ask("DELETE", f"/roots/{root['id']}", status=204)
    home.refused("POST", "/roots", home.folder(path=f"{media}/none/../films"), 409, "missing")
    # A link without `..` stays as it was entered.
    (media / "shortcut").symlink_to(media / "films")
    root = home.ask("POST", "/roots", home.folder(path=f"{media}/shortcut"), status=201)
    assert root["path"] == f"{media}/shortcut"
    (media / "films").rename(media / "cinema")
    changed = home.ask("PATCH", f"/roots/{root['id']}", {"path": f"{media}/tv/../cinema", "confirm": True})
    assert changed["path"] == f"{media}/cinema"


def test_the_scan_that_runs_is_shown_before_the_one_that_waits(home: Home) -> None:
    home.connect()
    root = home.add()
    home.scan()
    for name in FILMS[:4]:
        (home.media / "films" / name).unlink()
    home.ask("POST", "/scans", {"root_id": root})
    home.scan()
    seen = last_scan(home)
    with sessions_of(home.client).begin() as db:
        running = request_scan(db, root, Actor.OWNER, folders=["A"])
        running.state = ScanState.RUNNING
    [found] = home.get("/roots")["items"]
    assert found["scan"]["id"] == running_id(home)
    with sessions_of(home.client).begin() as db:
        waiting = request_scan(db, root, Actor.OWNER, accept_changes=True).id
    [found] = home.get("/roots")["items"]
    assert found["scan"]["id"] == running_id(home) != waiting
    again = home.ask("POST", f"/roots/{root}/accept", seen)
    assert again["scan"]["id"] == running_id(home)
    assert len(home.get("/scans")["items"]) == 4


def running_id(home: Home) -> int:
    with sessions_of(home.client)() as db:
        return db.scalars(select(Scan.id).where(Scan.state == ScanState.RUNNING)).one()


def test_subtitles_for_new_videos_need_the_permission_to_save(home: Home) -> None:
    home.connect()
    root = home.add()
    home.scan()

    def since() -> object:
        with sessions_of(home.client)() as db:
            return db.get_one(Root, root).automatic_since

    assert home.ask("GET", "/roots")["items"][0]["automatic"] is False
    home.refused("PATCH", f"/roots/{root}", {"automatic": True}, 409, "not_allowed")
    assert home.ask("PATCH", f"/roots/{root}", allowing(home, automatic=True))["automatic"] is True
    first = since()
    home.ask("PATCH", f"/roots/{root}", {"automatic": True})
    assert since() == first
    home.ask("PATCH", f"/roots/{root}", {"automatic": False})
    assert since() is None
    home.ask("PATCH", f"/roots/{root}", {"automatic": True})
    assert home.ask("PATCH", f"/roots/{root}", {"may_write": False})["automatic"] is False
