"""Subtitles that only the media server has: listed, judged where a language is missing, and counted."""

import threading
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from sqlalchemy import select, update

from api import service_of, sessions_of
from fake_media_server import (
    TOKEN,
    FakeLibrary,
    FakeMediaServer,
    FakeSubtitle,
    FakeTitle,
    Reply,
    serving,
)
from gen.subtitles import to_ass, to_srt
from gen.timing import shift
from shelf import IN_SYNC, NAME, SWEDISH, TRUTH, UNSURE, Shelf
from submon.db.models import MediaFile, MediaServer, ServerSubtitle
from submon.downloads import run, server_subtitles
from submon.downloads.gaps import find_gaps
from submon.kinds import OnServer, ServerKind
from submon.library.catalog import read_catalog
from submon.library.connection import open_stored
from submon.process import Cancelled
from submon.servers.base import Library, MediaKind, connect
from submon.sync.service import ReferenceKind, Suggestion, SyncResult, Verdict
from submon.worker.schedule import change_settings
from test_timing_checks import scan

FITS = to_srt(SWEDISH).encode()
FILE = f"/data/films/{NAME}/{NAME}.mkv"
KINDS = ["plex", "jellyfin", "emby"]
OFF = SyncResult(Verdict.CORRECTED, ReferenceKind.SUBTITLE, "corrected", 0.9, 3.0, 1.0, content=b"x")
LIKELY = SyncResult(Verdict.REFUSED, ReferenceKind.AUDIO, "x", 0.4, suggestion=Suggestion(3.0, 1.0, b"x"))

type Say = Callable[[SyncResult], None]


@pytest.fixture(params=KINDS)
def fake(request: pytest.FixtureRequest) -> Iterator[FakeMediaServer]:
    title = FakeTitle("m1", "The Matrix", 1999, {"imdb": "tt0133093"}, files=(FILE,))
    library = FakeLibrary("1", "Films", "movie", ("/data/films",), [title])
    with serving(FakeMediaServer(request.param, [library])) as server:
        yield server


@pytest.fixture
def plex(fake: FakeMediaServer) -> FakeMediaServer:
    if fake.kind != "plex":
        pytest.skip("only Plex cannot tell")
    return fake


def listed(shelf: Shelf, fake: FakeMediaServer, *subtitles: FakeSubtitle) -> None:
    fake.subtitles[FILE] = list(subtitles)
    sessions = sessions_of(shelf.client)
    with sessions.begin() as db:
        same = {"kind": ServerKind(fake.kind), "address": fake.address, "token": TOKEN}
        db.execute(update(MediaServer).values(same))
    with sessions() as db:
        row = db.scalars(select(MediaServer)).one()
    read_catalog(sessions, open_stored(sessions, row), stop=lambda: False)
    shelf.settle()


def judge(shelf: Shelf) -> None:
    service_of(shelf.client).downloads.work_off()
    shelf.settle()


def state(shelf: Shelf) -> OnServer:
    with sessions_of(shelf.client)() as db:
        return db.scalars(select(ServerSubtitle.state)).one()


def told(shelf: Shelf, language: str = "sv") -> tuple[Any, Any]:
    """The file and its language on the page of the title.

    Not asked by `shelf`, which allows no answer with the path of its folder."""
    [title] = shelf.client.get("/api/v1/titles").json()["items"]
    [file] = shelf.client.get(f"/api/v1/titles/{title['id']}").json()["files"]
    return file, next(each for each in file["languages"] if each["language"] == language)


def status(shelf: Shelf, language: str = "sv") -> tuple[str, str]:
    _, its = told(shelf, language)
    return its["status"], its["reason"]


def missing(shelf: Shelf) -> list[str]:
    [title] = shelf.client.get("/api/v1/titles").json()["items"]
    with sessions_of(shelf.client)() as db:
        return [gap.language for gap in find_gaps(db, [title["id"]]).open]


def asked(fake: FakeMediaServer) -> int:
    return sum("/streams/" in each.path or "/Subtitles/" in each.path for each in fake.asked)


def test_the_way_through(shelf: Shelf, fake: FakeMediaServer) -> None:
    assert status(shelf) == ("missing", "none")
    listed(shelf, fake, FakeSubtitle(7, FITS))
    assert status(shelf) == ("unknown", "server_waiting")
    assert missing(shelf) == ["es"]
    judge(shelf)
    file, swedish = told(shelf)
    assert (swedish["status"], swedish["reason"], swedish["choice"]) == ("external", "present", "sv")
    [held] = file["on_server"]
    assert (held["server"], held["state"], held["language"], held["tag"]) == (fake.kind, "right", "sv", "swe")
    assert (swedish["on_server"], swedish["subtitles"], swedish["tracks"]) == ([held["id"]], [], [])
    assert shelf.beside == {}

    times = asked(fake)
    listed(shelf, fake, FakeSubtitle(7, FITS))
    judge(shelf)
    assert (status(shelf), asked(fake)) == (("external", "present"), times)

    listed(shelf, fake)
    assert status(shelf) == ("missing", "none")
    assert told(shelf)[0]["on_server"] == []


def test_a_shifted_one_does_not_count(shelf: Shelf, fake: FakeMediaServer) -> None:
    listed(shelf, fake, FakeSubtitle(7, to_srt(shift(SWEDISH, -4)).encode()))
    judge(shelf)
    assert status(shelf) == ("missing", "server_wrong_timing")
    assert missing(shelf) == ["sv", "es"]


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        (IN_SYNC, ("external", "present")),
        (OFF, ("missing", "server_wrong_timing")),
        (LIKELY, ("missing", "server_wrong_timing")),
        (UNSURE, ("missing", "server_unconfirmed")),
    ],
)
def test_the_timing_decides(
    shelf: Shelf, fake: FakeMediaServer, quick: Say, result: SyncResult, expected: tuple[str, str]
) -> None:
    quick(result)
    listed(shelf, fake, FakeSubtitle(7, FITS))
    judge(shelf)
    assert status(shelf) == expected


def test_the_text_decides_the_language(shelf: Shelf, fake: FakeMediaServer, quick: Say) -> None:
    listed(shelf, fake, FakeSubtitle(7, to_srt(TRUTH).encode()))
    judge(shelf)
    assert status(shelf) == ("missing", "server_wrong_language")
    listed(shelf, fake, FakeSubtitle(8, FITS, tag=None, path="/config/x/film.srt"))
    assert status(shelf) == ("unknown", "server_waiting")
    judge(shelf)
    assert status(shelf) == ("external", "present")
    assert status(shelf, "es") == ("missing", "none")


@pytest.mark.parametrize(("content", "expected"), [(b"", "server_unreadable"), (b"x", "server_unreadable")])
def test_one_that_cannot_be_read(
    shelf: Shelf, fake: FakeMediaServer, quick: Say, content: bytes, expected: str
) -> None:
    listed(shelf, fake, FakeSubtitle(7, content))
    judge(shelf)
    assert status(shelf) == ("missing", expected)


def test_nothing_is_fetched_that_no_language_needs(shelf: Shelf, fake: FakeMediaServer, quick: Say) -> None:
    german = FakeSubtitle(7, FITS, "ger", path="/config/a.srt")
    forced = FakeSubtitle(8, FITS, forced=True, path="/config/b.srt")
    listed(shelf, fake, german, forced)
    judge(shelf)
    assert asked(fake) == 0
    assert status(shelf) == ("missing", "forced_only")
    shown = [(each["language"], each["state"]) for each in told(shelf)[0]["on_server"]]
    assert shown == ([] if fake.kind == "plex" else [("de", "waiting"), ("sv", "waiting")])


def test_one_that_waits_for_no_language_keeps_nobody_waiting(
    shelf: Shelf, fake: FakeMediaServer, quick: Say
) -> None:
    """The second is not needed once the first is right."""
    listed(
        shelf,
        fake,
        FakeSubtitle(7, FITS, path="/config/a.srt"),
        FakeSubtitle(8, FITS, path="/config/b.srt"),
    )
    judge(shelf)
    assert asked(fake) == 1


def test_a_file_that_plex_also_lists_is_not_one_of_its_own(
    shelf: Shelf, plex: FakeMediaServer, quick: Say
) -> None:
    (shelf.folder / f"{NAME}.de.srt").write_bytes(FITS.replace(b"\n", b"\r\n"))
    scan(shelf)
    listed(shelf, plex, FakeSubtitle(7, FITS))
    judge(shelf)
    assert state(shelf) is OnServer.BESIDE
    assert status(shelf)[0] != "external"
    assert told(shelf)[0]["on_server"] == []


@pytest.mark.parametrize("path", [f"/data/films/{NAME}/Subs/a.srt", "/data/films/a.srt"])
def test_jellyfin_and_emby_say_which_are_files(shelf: Shelf, fake: FakeMediaServer, path: str) -> None:
    if fake.kind == "plex":
        pytest.skip("it gives no place")
    listed(shelf, fake, FakeSubtitle(7, FITS, path=path))
    assert told(shelf)[0]["on_server"] == []
    assert status(shelf) == ("missing", "none")


def test_another_version_of_the_video_is_judged_anew(shelf: Shelf, fake: FakeMediaServer, quick: Say) -> None:
    listed(shelf, fake, FakeSubtitle(7, FITS))
    judge(shelf)
    with sessions_of(shelf.client).begin() as db:
        file = db.scalars(select(MediaFile)).one()
        file.version, file.tracks_version, file.coverage_stale = 2, 2, True
    shelf.settle()
    assert status(shelf) == ("unknown", "server_waiting")
    quick(OFF)
    judge(shelf)
    assert status(shelf) == ("missing", "server_wrong_timing")


def test_a_server_that_does_not_answer_leaves_it_open(
    shelf: Shelf, fake: FakeMediaServer, quick: Say, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(server_subtitles, "_SERVER_AGAIN", 0.0)
    listed(shelf, fake, FakeSubtitle(7, FITS))
    ref = "/library/streams/7" if fake.kind == "plex" else "/Items"
    fake.replies[ref] = Reply(503)
    judging = service_of(shelf.client).downloads.on_server
    assert judging.step()
    shelf.settle()
    assert status(shelf) == ("unknown", "server_waiting")
    fake.replies.clear()
    judge(shelf)
    assert status(shelf) == ("external", "present")


def test_what_the_owner_asks_for_comes_first(
    shelf: Shelf, fake: FakeMediaServer, quick: Say, monkeypatch: pytest.MonkeyPatch
) -> None:
    listed(shelf, fake, FakeSubtitle(7, FITS))
    downloads = service_of(shelf.client).downloads
    given: list[threading.Event] = []

    def interrupted(*_: object, cancel: threading.Event, **__: object) -> SyncResult:
        given.append(cancel)
        downloads.checks._wake()
        assert cancel.is_set()
        raise Cancelled

    monkeypatch.setattr(run, "check_timing", interrupted)
    assert downloads.on_server.step()
    assert state(shelf) is OnServer.WAITING
    assert len(given) == 1


def test_nothing_is_judged_while_the_work_is_paused(shelf: Shelf, fake: FakeMediaServer, quick: Say) -> None:
    listed(shelf, fake, FakeSubtitle(7, FITS))
    with sessions_of(shelf.client).begin() as db:
        change_settings(db, {"paused": True})
    judge(shelf)
    assert (state(shelf), asked(fake)) == (OnServer.WAITING, 0)


def test_what_a_server_lists(fake: FakeMediaServer) -> None:
    fake.subtitles[FILE] = [
        FakeSubtitle(1, b"a", "es-419", "Latin", path="/config/1.srt"),
        FakeSubtitle(2, b"b", "spa", "Latino", codec="ass", path="/config/2.ass", hearing_impaired=True),
        FakeSubtitle(3, b"c", "eng", codec="pgs", path="/config/3.sup"),
        FakeSubtitle(4, b"d", None, "es-mx", path="/config/å 4.srt", forced=True),
    ]
    server = connect(ServerKind(fake.kind), fake.address, TOKEN)
    [entry] = server.entries(Library("1", "Films", MediaKind.MOVIE, ("/data/films",)))
    assert [(each.tag, each.form, each.ending) for each in entry.subtitles] == [
        ("es-419", "full", "srt"),
        ("spa", "sdh", "ass"),
        (None if fake.kind == "plex" else "es-mx", "forced", "srt"),
    ]
    assert [server.subtitle(each.ref) for each in entry.subtitles] == [b"a", b"b", b"d"]


def test_styles_are_compared_too(shelf: Shelf, fake: FakeMediaServer) -> None:
    content = to_ass(SWEDISH).encode()
    listed(shelf, fake, FakeSubtitle(7, content, codec="ass", path="/config/film.swe.ass"))
    judge(shelf)
    assert status(shelf) == ("external", "present")
