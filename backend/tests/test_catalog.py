import os
import shutil
import sqlite3
import time
import unicodedata
from collections.abc import Callable, Iterator
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, sessionmaker

from fake_media_server import (
    JPEG,
    TOKEN,
    FakeEpisode,
    FakeLibrary,
    FakeMediaServer,
    FakeTitle,
    Reply,
    serving,
)
from gen.library import die_hard, make_library
from library_db import add_root, connect_to, opened
from submon.db.models import (
    Actor,
    Episode,
    Event,
    MediaFile,
    MediaFileTitle,
    MediaKind,
    MediaTitle,
    Root,
    Scan,
    TitleKey,
)
from submon.library.artwork import refresh_artwork
from submon.library.catalog import CatalogResult, read_catalog
from submon.library.scan import run_scan
from submon.names.fold import fold
from submon.servers.base import (
    Entry,
    LeftOut,
    Library,
    MediaServer,
    ServerError,
    ServerInfo,
    Title,
    connect,
    make_title,
)

type Sessions = sessionmaker[Session]
type Shown = tuple[str, int | None, int | None]

KINDS = ["plex", "jellyfin", "emby"]
FILMS, SHOWS = "/data/films", "/data/shows"


def never() -> bool:
    return False


@pytest.fixture
def sessions(tmp_path: Path) -> Iterator[Sessions]:
    with opened(tmp_path / "config") as factory:
        yield factory


@pytest.fixture(params=KINDS)
def fake(request: pytest.FixtureRequest) -> Iterator[FakeMediaServer]:
    libraries = [
        FakeLibrary("1", "Films", "movie", (FILMS,)),
        FakeLibrary("2", "Shows", "series", (SHOWS,)),
        FakeLibrary("3", "More films", "movie", ("/data/more",)),
    ]
    with serving(FakeMediaServer(request.param, libraries)) as server:
        yield server


def client(fake: FakeMediaServer) -> MediaServer:
    return connect(fake.kind, fake.address, TOKEN)  # type: ignore[arg-type]


def film(ref: str, name: str, *files: str, folder: str = FILMS, **values: Any) -> FakeTitle:
    return FakeTitle(ref, name, files=tuple(f"{folder}/{file}" for file in files), **values)


def show(ref: str, name: str, *episodes: FakeEpisode, **values: Any) -> FakeTitle:
    return FakeTitle(ref, name, episodes=list(episodes), **values)


def episode(ref: str, season: int | None, number: int | None, file: str, *names: str) -> FakeEpisode:
    return FakeEpisode(ref, season, number, names or ("",), (f"{SHOWS}/{file}",))


def scan(sessions: Sessions, root_id: int) -> None:
    with sessions.begin() as db:
        row = Scan(root_id=root_id, started_by=Actor.SCHEDULE, accept_changes=True)
        db.add(row)
        db.flush()
        scan_id = row.id
    run_scan(sessions, scan_id, stop=never)


def add_films(sessions: Sessions, tmp_path: Path, *files: str, **values: Any) -> int:
    folder = make_library(tmp_path / "films", dict.fromkeys(files, b"video"))
    root_id = add_root(sessions, folder, **values)
    scan(sessions, root_id)
    return root_id


def add_shows(sessions: Sessions, tmp_path: Path, *files: str) -> int:
    folder = make_library(tmp_path / "shows", dict.fromkeys(files, b"video"))
    root_id = add_root(sessions, folder, kind=MediaKind.SERIES, library_id="2", server_folder=SHOWS)
    scan(sessions, root_id)
    return root_id


def add_more(sessions: Sessions, tmp_path: Path, *files: str) -> int:
    folder = make_library(tmp_path / "more", dict.fromkeys(files, b"video"))
    root_id = add_root(sessions, folder, library_id="3", server_folder="/data/more")
    scan(sessions, root_id)
    return root_id


def read(sessions: Sessions, fake: FakeMediaServer) -> CatalogResult:
    return read_catalog(sessions, client(fake), stop=never)


def known(sessions: Sessions) -> dict[str, tuple[str, list[Shown]]]:
    with sessions() as db:
        found: dict[str, tuple[str, list[Shown]]] = {}
        for file in db.scalars(select(MediaFile).order_by(MediaFile.path)):
            links = db.execute(
                select(MediaTitle.name, Episode.season, Episode.number)
                .select_from(MediaFileTitle)
                .join(MediaTitle, MediaTitle.id == MediaFileTitle.title_id)
                .outerjoin(Episode, Episode.id == MediaFileTitle.episode_id)
                .where(MediaFileTitle.media_file_id == file.id)
                .order_by(MediaTitle.name, Episode.season, Episode.number)
            )
            found[file.path] = (file.identity.value, [(n, s, e) for n, s, e in links])
        return found


def movies(*names: str) -> tuple[str, list[Shown]]:
    return "known", [(name, None, None) for name in names]


UNKNOWN: tuple[str, list[Shown]] = ("unknown", [])
PENDING: tuple[str, list[Shown]] = ("pending", [])


def titles(sessions: Sessions) -> list[MediaTitle]:
    with sessions() as db:
        return list(db.scalars(select(MediaTitle).order_by(MediaTitle.id)))


def keys(sessions: Sessions) -> dict[str, int]:
    with sessions() as db:
        return {row.key: row.title_id for row in db.scalars(select(TitleKey))}


def events(sessions: Sessions) -> list[tuple[str, str | None]]:
    with sessions() as db:
        rows = db.scalars(select(Event).where(Event.actor == Actor.SERVER).order_by(Event.id))
        return [(row.kind, row.reason) for row in rows]


def settle(sessions: Sessions) -> None:
    with sessions.begin() as db:
        db.execute(update(MediaFile).values(coverage_stale=False))


def stale(sessions: Sessions) -> list[str]:
    with sessions() as db:
        return list(
            db.scalars(select(MediaFile.path).where(MediaFile.coverage_stale).order_by(MediaFile.path))
        )


def dump(sessions: Sessions) -> list[str]:
    """Everything stored, but when each root was last read."""
    with sessions.begin() as db:
        db.execute(update(Root).values(last_read=datetime(2026, 12, 25, tzinfo=UTC)))
    with closing(sqlite3.connect(sessions.kw["bind"].url.database)) as connection:
        return list(connection.iterdump())


@pytest.mark.parametrize(
    ("text", "folded"),
    [
        ("Amélie", "amelie"),
        ("Ame\u0301lie", "amelie"),
        ("Søren & Łódź", "soren lodz"),
        ("STRASSE", "strasse"),
        ("Straße", "strasse"),
        ("WALL·E", "wall e"),
        ("Ocean's  Eleven", "oceans eleven"),
        ("Ocean’s Eleven", "oceans eleven"),
        ("Spider-Man: No Way Home", "spider man no way home"),
        ("Čapek\tŽižek", "capek zizek"),
        ("İstanbul", "istanbul"),
        ("ガンダム", "ガンダム"),
        ("カンタム", "カンタム"),
        ("기생충", "기생충"),
        ("हिन्दी", "हिन्दी"),
        ("Ёлки", "елки"),
        ("８½", "81 2"),
        ("100% Wolf", "100 wolf"),
        ("%", "%"),
        ("!!!", "!!!"),
        ("  ", ""),
    ],
)
def test_fold(text: str, folded: str) -> None:
    assert fold(text) == folded
    assert fold(folded) == folded


def test_die_hard(tmp_path: Path, sessions: Sessions, fake: FakeMediaServer) -> None:
    root_id = add_root(sessions, die_hard(tmp_path / "films"))
    scan(sessions, root_id)
    path = "Die Hard (1988)/Die Hard (1988).mkv"
    ids = {"imdb": "tt0095016", "tmdb": "562"}
    fake.libraries[0].titles = [
        film("7", "Die Hard", path, year=1988, ids=ids, summary="A tower.", poster="5", background="6")
    ]
    for ref in ("7/Primary/5", "7/Backdrop/6", "/library/metadata/7/thumb/5", "/library/metadata/7/art/6"):
        fake.images[ref] = JPEG + ref.encode()
    result = read(sessions, fake)
    assert (result.known, result.unknown, result.not_on_disk) == (1, 0, 0)
    assert known(sessions) == {path: movies("Die Hard")}
    [title] = titles(sessions)
    assert (title.kind, title.name, title.year) == (MediaKind.MOVIE, "Die Hard", 1988)
    assert title.summary == "A tower."
    assert (title.imdb_id, title.tmdb_id, title.tvdb_id) == ("tt0095016", "562", None)
    assert title.search_name == "die hard"
    assert keys(sessions) == {"server:server-1:7": title.id}

    folder = tmp_path / "config/artwork"
    assert refresh_artwork(sessions, client(fake), folder, stop=never) == 2
    [title] = titles(sessions)
    assert title.poster_file
    assert title.background_file
    assert b"5" in (folder / title.poster_file).read_bytes()
    assert b"6" in (folder / title.background_file).read_bytes()
    assert {asked.method for asked in fake.asked} == {"GET"}


@pytest.mark.parametrize("server_folder", ["/data/movies", "D:\\Movies", "/", "/data/movies/"])
def test_mount_path_differs_from_the_servers(
    tmp_path: Path, sessions: Sessions, fake: FakeMediaServer, server_folder: str
) -> None:
    add_films(sessions, tmp_path, "A/a.mkv", server_folder=server_folder)
    windows = "\\" in server_folder
    file = "D:\\Movies\\A\\a.mkv" if windows else server_folder.rstrip("/") + "/A/a.mkv"
    fake.libraries[0].folders = (server_folder,)
    fake.libraries[0].titles = [FakeTitle("1", "A", files=(file,))]
    read(sessions, fake)
    assert known(sessions) == {"A/a.mkv": movies("A")}


def test_unicode_forms(tmp_path: Path, sessions: Sessions, fake: FakeMediaServer) -> None:
    composed, apart = (unicodedata.normalize(form, "é") for form in ("NFC", "NFD"))
    add_films(
        sessions, tmp_path, f"One/{apart}.mkv", f"Both/{composed}.mkv", f"Both/{apart}.mkv", "Case/a.mkv"
    )
    fake.libraries[0].titles = [
        film("1", "One", f"One/{composed}.mkv"),
        film("2", "Composed", f"Both/{composed}.mkv"),
        film("3", "Case", "Case/A.mkv"),
    ]
    result = read(sessions, fake)
    assert known(sessions) == {
        f"One/{apart}.mkv": movies("One"),
        f"Both/{composed}.mkv": movies("Composed"),
        f"Both/{apart}.mkv": UNKNOWN,
        "Case/a.mkv": UNKNOWN,
    }
    assert result.not_on_disk == 1


def test_two_files_that_differ_only_in_form_are_not_guessed(
    tmp_path: Path, sessions: Sessions, fake: FakeMediaServer
) -> None:
    add_films(sessions, tmp_path, "\u212b.mkv", "A\u030a.mkv")
    fake.libraries[0].titles = [film("1", "Which", "\u00c5.mkv")]
    read(sessions, fake)
    assert set(map(str, known(sessions).values())) == {str(UNKNOWN)}


def test_name_that_is_not_utf8_stays_unknown(
    tmp_path: Path, sessions: Sessions, fake: FakeMediaServer
) -> None:
    add_films(sessions, tmp_path, os.fsdecode(b"caf\xe9.mkv"), "b.mkv")
    fake.libraries[0].titles = [film("1", "Café", "caf\ufffd.mkv", "caf\udce9.mkv"), film("2", "B", "b.mkv")]
    assert read(sessions, fake).unknown == 1
    assert known(sessions) == {"caf\ufffd.mkv": UNKNOWN, "b.mkv": movies("B")}


def test_text_no_database_accepts(tmp_path: Path, sessions: Sessions, fake: FakeMediaServer) -> None:
    add_shows(sessions, tmp_path, "a.mkv")
    fake.libraries[1].titles = [
        show("1", "Half \ud83d", episode("9", 1, 1, "a.mkv", "Also \udc00"), summary="And \udfff")
    ]
    read(sessions, fake)
    [title] = titles(sessions)
    assert (title.name, title.summary) == ("Half ?", "And ?")
    with sessions() as db:
        assert db.scalars(select(Episode.name)).all() == ["Also ?"]


def test_series(tmp_path: Path, sessions: Sessions, fake: FakeMediaServer) -> None:
    add_shows(
        sessions, tmp_path, "H/0.mkv", "H/1.mkv", "H/1 4k.mkv", "H/2-3.mkv", "H/lost.mkv", "H/other.mkv"
    )
    pilot = episode("101", 1, 1, "H/1.mkv", "Pilot")
    pilot.files += (f"{SHOWS}/H/1 4k.mkv",)
    fake.libraries[1].titles = [
        show(
            "20", "Harbor",
            episode("100", 0, 1, "H/0.mkv", "Making of"),
            pilot,
            episode("102", 1, 2, "H/2-3.mkv", "Storm", "Calm"),
            episode("103", 1, None, "H/lost.mkv", "Lost reel"),
            episode("105", 1, 9, "H/9.mkv", "Not here"),
        )
    ]  # fmt: skip
    result = read(sessions, fake)
    assert (result.known, result.unknown, result.not_on_disk) == (5, 1, 1)
    assert known(sessions) == {
        "H/0.mkv": ("known", [("Harbor", 0, 1)]),
        "H/1.mkv": ("known", [("Harbor", 1, 1)]),
        "H/1 4k.mkv": ("known", [("Harbor", 1, 1)]),
        "H/2-3.mkv": ("known", [("Harbor", 1, 2), ("Harbor", 1, 3)]),
        "H/lost.mkv": ("known", [("Harbor", None, None)]),
        "H/other.mkv": UNKNOWN,
    }
    with sessions() as db:
        names = db.execute(select(Episode.season, Episode.number, Episode.name).order_by(Episode.id)).all()
    third = "Calm" if fake.kind == "plex" else None
    assert sorted(map(tuple, names)) == [(0, 1, "Making of"), (1, 1, "Pilot"), (1, 2, "Storm"), (1, 3, third)]


def test_show_in_two_parts(tmp_path: Path, sessions: Sessions, fake: FakeMediaServer) -> None:
    add_shows(sessions, tmp_path, "1.mkv", "1 again.mkv", "2.mkv")
    fake.libraries[1].titles = [
        show("8", "Harbor", episode("1", 1, 1, "1.mkv", "Pilot"), ids={"tvdb": "5"}),
        show(
            "9", "Harbour",
            episode("2", 1, 1, "1 again.mkv", "Begin"), episode("3", 1, 2, "2.mkv", "Storm"),
            ids={"tvdb": "5"},
        ),
    ]  # fmt: skip
    for _ in range(2):
        read(sessions, fake)
        assert known(sessions) == {
            "1 again.mkv": ("known", [("Harbor", 1, 1)]),
            "1.mkv": ("known", [("Harbor", 1, 1)]),
            "2.mkv": ("known", [("Harbor", 1, 2)]),
        }
        with sessions() as db:
            assert set(db.scalars(select(Episode.name))) == {"Pilot", "Storm"}
        fake.libraries[1].titles.reverse()


def test_file_of_two_titles_of_which_one_is_not_listed(tmp_path: Path, sessions: Sessions) -> None:
    add_films(sessions, tmp_path, "a.mkv")
    server = stub("a", "b")
    server._entries[1] = replace(server._entries[1], file=server._entries[0].file)
    read_catalog(sessions, server, stop=never)
    assert known(sessions) == {"a.mkv": movies("a", "b")}
    server._titles.pop()
    read_catalog(sessions, server, stop=never)
    assert known(sessions) == {"a.mkv": movies("a", "b")}
    server._entries.pop()
    read_catalog(sessions, server, stop=never)
    assert known(sessions) == {"a.mkv": movies("a")}


def test_title_without_a_file_here_is_not_added(
    tmp_path: Path, sessions: Sessions, fake: FakeMediaServer
) -> None:
    add_films(sessions, tmp_path, "a.mkv", "Extras/x.mkv", exclusions=("skip",))
    fake.libraries[0].titles = [
        film("1", "A", "a.mkv"),
        film("2", "Gone", "gone.mkv", "gone too.mkv"),
        film("3", "Not looked for", "skip/s.mkv", "disc.iso"),
        FakeTitle("4", "Elsewhere", files=("/other/e.mkv",)),
    ]
    assert read(sessions, fake).not_on_disk == 2
    assert [title.name for title in titles(sessions)] == ["A"]


def test_trailers_a_scan_leaves_out_are_not_off_the_disk(
    tmp_path: Path, sessions: Sessions, fake: FakeMediaServer
) -> None:
    add_films(sessions, tmp_path, "A/A.mkv", "A/A trailer.mkv", "b.mkv")
    files = ("A/A.mkv", "A/A trailer.mkv", "B/B trailer.mkv", "b trailer.mkv")
    fake.libraries[0].titles = [film("1", "A", *files), film("2", "B", "b.mkv")]
    assert read(sessions, fake).not_on_disk == 2


def test_episodes_named_like_trailers_can_be_off_the_disk(
    tmp_path: Path, sessions: Sessions, fake: FakeMediaServer
) -> None:
    add_shows(sessions, tmp_path, "S/1.mkv")
    fake.libraries[1].titles = [
        show("1", "S", episode("8", 1, 1, "S/1.mkv", "One"), episode("9", 1, 2, "S/2 trailer.mkv", "Two"))
    ]
    assert read(sessions, fake).not_on_disk == 1


def test_second_reading_changes_nothing(tmp_path: Path, sessions: Sessions, fake: FakeMediaServer) -> None:
    add_films(sessions, tmp_path, "a.mkv", "b.mkv", "c.mkv")
    add_shows(sessions, tmp_path, "1.mkv")
    fake.libraries[0].titles = [film("1", "A", "a.mkv", ids={"imdb": "tt1"}), film("2", "B", "b.mkv")]
    fake.libraries[1].titles = [show("3", "S", episode("4", 1, 1, "1.mkv", "One"))]
    first = read(sessions, fake)
    before = dump(sessions)
    assert read(sessions, fake) == first
    assert dump(sessions) == before
    assert events(sessions) == []


def test_versions_of_one_movie(tmp_path: Path, sessions: Sessions, fake: FakeMediaServer) -> None:
    """Emby lists each as a title of its own, the others list one title with two files."""
    add_films(sessions, tmp_path, "A/a.mkv", "A/a 4k.mkv")
    ids = {"imdb": "tt1", "tmdb": "5"}
    first = film("8", "A", "A/a.mkv", ids=ids, summary="One", poster="1")
    if fake.kind == "emby":
        fake.libraries[0].titles = [
            first, film("9", "A in 4k", "A/a 4k.mkv", ids=ids, summary="Two", poster="2")
        ]  # fmt: skip
    else:
        first.files += (f"{FILMS}/A/a 4k.mkv",)
        fake.libraries[0].titles = [first]
    read(sessions, fake)
    assert known(sessions) == {"A/a.mkv": movies("A"), "A/a 4k.mkv": movies("A")}
    [title] = titles(sessions)
    assert title.summary == "One"
    fake.libraries[0].titles.reverse()
    read(sessions, fake)
    assert [(row.id, row.name, row.poster_ref) for row in titles(sessions)] == [
        (title.id, "A", title.poster_ref)
    ]
    assert events(sessions) == []


def test_film_in_two_libraries(tmp_path: Path, sessions: Sessions, fake: FakeMediaServer) -> None:
    add_films(sessions, tmp_path, "a.mkv", "b.mkv")
    add_more(sessions, tmp_path, "a.mkv", "b.mkv")
    fake.libraries[0].titles = [film("1", "A", "a.mkv", ids={"imdb": "tt1"}), film("2", "Same", "b.mkv")]
    fake.libraries[2].titles = [
        film("3", "A, en français", "a.mkv", folder="/data/more", ids={"imdb": "tt1", "tmdb": "5"}),
        film("4", "Same", "b.mkv", folder="/data/more"),
    ]
    read(sessions, fake)
    assert [title.name for title in titles(sessions)] == ["A", "Same", "Same"]
    assert titles(sessions)[0].tmdb_id == "5"
    with sessions() as db:
        shared = select(func.count()).select_from(MediaFileTitle).where(MediaFileTitle.title_id == 1)
        assert db.scalar(shared) == 2


def test_name_stays_while_the_library_it_came_from_cannot_be_read(
    tmp_path: Path, sessions: Sessions, fake: FakeMediaServer
) -> None:
    add_films(sessions, tmp_path, "a.mkv")
    add_more(sessions, tmp_path, "a.mkv")
    fake.libraries[0].titles = [film("1", "A", "a.mkv", ids={"imdb": "tt1"})]
    fake.libraries[2].titles = [film("3", "Other", "a.mkv", folder="/data/more", ids={"imdb": "tt1"})]
    read(sessions, fake)
    kept, fake.libraries[0].titles = fake.libraries[0].titles, []
    read(sessions, fake)
    assert [title.name for title in titles(sessions)] == ["A"]
    fake.libraries[0].titles = [film("8", "Unrelated", "u.mkv")]
    read(sessions, fake)
    assert [title.name for title in titles(sessions)] == ["Other"]
    fake.libraries[0].titles = kept
    read(sessions, fake)
    assert [title.name for title in titles(sessions)] == ["Other"]


def test_two_different_ids_of_one_kind_are_two_titles(
    tmp_path: Path, sessions: Sessions, fake: FakeMediaServer
) -> None:
    add_films(sessions, tmp_path, "a.mkv", "b.mkv")
    fake.libraries[0].titles = [
        film("1", "Same", "a.mkv", ids={"imdb": "tt1", "tmdb": "5"}),
        film("2", "Same", "b.mkv", ids={"imdb": "tt2", "tmdb": "5"}),
    ]
    read(sessions, fake)
    assert [title.imdb_id for title in titles(sessions)] == ["tt1", "tt2"]
    before = known(sessions), keys(sessions)
    fake.libraries[0].titles.reverse()
    read(sessions, fake)
    assert (known(sessions), keys(sessions)) == before
    assert events(sessions) == []


def test_error_halfway_changes_nothing(tmp_path: Path, sessions: Sessions, fake: FakeMediaServer) -> None:
    add_shows(sessions, tmp_path, "1.mkv", "2.mkv")
    fake.libraries[1].titles = [show("1", "S", episode("9", 1, 1, "1.mkv", "One"))]
    read(sessions, fake)
    before = dump(sessions)
    fake.libraries[1].titles = [show("1", "Renamed", episode("9", 1, 2, "1.mkv", "One"))]
    entries = {"type": "4", "IncludeItemTypes": "Episode"}

    def broken(asked: Any, answer: Any) -> Any:
        return [] if any(asked.query.get(name) == value for name, value in entries.items()) else answer

    fake.change = broken
    with pytest.raises(ServerError):
        read(sessions, fake)
    assert dump(sessions) == before


def test_other_libraries_are_read_when_one_fails(
    tmp_path: Path, sessions: Sessions, fake: FakeMediaServer
) -> None:
    add_films(sessions, tmp_path, "a.mkv")
    add_shows(sessions, tmp_path, "1.mkv")
    fake.libraries[0].titles = [film("1", "A", "a.mkv")]
    fake.libraries[1].titles = [show("2", "S", episode("9", 1, 1, "1.mkv", "One"))]
    first = {"/library/sections/1/all": "1", "/Items": fake.libraries[0].id}

    def broken(asked: Any, answer: Any) -> Any:
        wanted = first.get(asked.path)
        return [] if wanted and asked.query.get("ParentId", "1") == wanted else answer

    fake.change = broken
    with pytest.raises(ServerError):
        read(sessions, fake)
    assert known(sessions) == {"1.mkv": ("known", [("S", 1, 1)]), "a.mkv": PENDING}


def test_server_off_then_back(tmp_path: Path, sessions: Sessions) -> None:
    add_films(sessions, tmp_path, "a.mkv", "b.mkv")
    fake = FakeMediaServer("jellyfin", [FakeLibrary("1", "Films", "movie", (FILMS,))])
    fake.libraries[0].titles = [film("1", "A", "a.mkv")]
    with serving(fake):
        read(sessions, fake)
        server = client(fake)
    make_library(tmp_path / "films", {"c.mkv": b"new"})
    scan(sessions, 1)
    before = dump(sessions)
    with pytest.raises(ServerError) as error:
        read_catalog(sessions, server, stop=never)
    assert error.value.code == "unreachable"
    assert dump(sessions) == before
    assert known(sessions) == {"a.mkv": movies("A"), "b.mkv": UNKNOWN, "c.mkv": PENDING}
    fake.libraries[0].titles += [film("2", "B", "b.mkv"), film("3", "C", "c.mkv")]
    with serving(fake):
        read(sessions, fake)
    assert known(sessions) == {"a.mkv": movies("A"), "b.mkv": movies("B"), "c.mkv": movies("C")}
    assert events(sessions) == [("identified", "found_on_server")] * 2


def test_empty_answer_removes_nothing(tmp_path: Path, sessions: Sessions, fake: FakeMediaServer) -> None:
    add_films(sessions, tmp_path, "a.mkv")
    fake.libraries[0].titles = [film("1", "A", "a.mkv")]
    read(sessions, fake)
    make_library(tmp_path / "films", {"b.mkv": b"new"})
    scan(sessions, 1)
    before = dump(sessions)
    for answer in ([], [FakeTitle("1", "A")], [FakeTitle("1", "A", files=("/elsewhere/a.mkv",))]):
        fake.libraries[0].titles = answer
        assert read(sessions, fake).known == 1
        assert dump(sessions) == before


def test_title_removed_on_the_server(tmp_path: Path, sessions: Sessions, fake: FakeMediaServer) -> None:
    add_films(sessions, tmp_path, "a.mkv", "b.mkv")
    both = [film("1", "A", "a.mkv"), film("2", "B", "b.mkv")]
    fake.libraries[0].titles = both
    read(sessions, fake)
    settle(sessions)
    before = dump(sessions)
    fake.libraries[0].titles = both[1:]
    assert read(sessions, fake).known == 2
    fake.libraries[0].titles = both
    read(sessions, fake)
    assert known(sessions) == {"a.mkv": movies("A"), "b.mkv": movies("B")}
    assert stale(sessions) == []
    assert dump(sessions) == before


def test_items_the_server_counts_but_does_not_list(
    tmp_path: Path, sessions: Sessions, fake: FakeMediaServer
) -> None:
    add_shows(sessions, tmp_path, "1.mkv", "2.mkv", "3.mkv")
    joined = episode("9", 1, 1, "1.mkv", "One", "Two")
    fake.libraries[1].titles = [show("1", "S", joined)]

    def miscount(asked: Any, answer: Any) -> Any:
        container = answer.get("MediaContainer", answer) if isinstance(answer, dict) else {}
        for name in ("totalSize", "TotalRecordCount"):
            # Emby's 0 after the end is not a count.
            if container.get(name):
                container[name] += 1
        return answer

    fake.change = miscount
    result = read(sessions, fake)
    assert result.unaccounted > 0
    assert known(sessions) == {
        "1.mkv": ("known", [("S", 1, 1), ("S", 1, 2)]), "2.mkv": PENDING, "3.mkv": PENDING
    }  # fmt: skip
    joined.names = ("One",)
    read(sessions, fake)
    assert known(sessions)["1.mkv"] == ("known", [("S", 1, 1), ("S", 1, 2)])
    joined.number = 2
    joined.names = ("Two", "Three")
    read(sessions, fake)
    assert known(sessions)["1.mkv"] == ("known", [("S", 1, 2), ("S", 1, 3)])
    joined.number = 1
    joined.names = ("One",)
    fake.change = lambda asked, answer: answer
    assert read(sessions, fake).unaccounted == 0
    assert known(sessions) == {"1.mkv": ("known", [("S", 1, 1)]), "2.mkv": UNKNOWN, "3.mkv": UNKNOWN}


def test_entry_without_its_title(tmp_path: Path, sessions: Sessions, fake: FakeMediaServer) -> None:
    add_shows(sessions, tmp_path, "1.mkv", "2.mkv")
    harbor = show("1", "Harbor", episode("9", 1, 1, "1.mkv", "One"))
    other = show("2", "Other", episode("8", 1, 1, "other.mkv", "One"))
    fake.libraries[1].titles = [harbor, other]
    read(sessions, fake)
    harbor.episodes.append(episode("10", 1, 2, "2.mkv", "Two"))

    def lost(asked: Any, answer: Any) -> Any:
        container = answer.get("MediaContainer", answer) if isinstance(answer, dict) else {}
        if asked.query.get("type") == "2" or asked.query.get("IncludeItemTypes") == "Series":
            for rows, id, total in (
                ("Metadata", "ratingKey", "totalSize"),
                ("Items", "Id", "TotalRecordCount"),
            ):
                if total in container:
                    # What is left is all on the first page.
                    is_first = "0" in (
                        asked.query.get("X-Plex-Container-Start"),
                        asked.query.get("StartIndex"),
                    )
                    left = [row for row in container.get(rows, ()) if is_first and row[id] != "1"]
                    container |= {rows: left, total: 1}
        return answer

    fake.change = lost
    read(sessions, fake)
    assert known(sessions) == {"1.mkv": ("known", [("Harbor", 1, 1)]), "2.mkv": UNKNOWN}


def test_rename_on_the_server(tmp_path: Path, sessions: Sessions, fake: FakeMediaServer) -> None:
    add_films(sessions, tmp_path, "a.mkv", "b.mkv")
    fake.libraries[0].titles = [film("1", "Old", "a.mkv"), film("2", "B", "b.mkv", ids={"imdb": "tt2"})]
    read(sessions, fake)
    settle(sessions)
    [first, second] = titles(sessions)
    fake.libraries[0].titles = [
        film("1", "Néw", "a.mkv", year=1999, poster="3", summary="Text"),
        film("2", "B", "b.mkv", ids={"imdb": "tt2", "tmdb": "7"}),
    ]
    read(sessions, fake)
    [after, other] = titles(sessions)
    assert (after.id, after.name, after.year, after.search_name) == (first.id, "Néw", 1999, "new")
    assert (other.id, other.tmdb_id) == (second.id, "7")
    assert stale(sessions) == []
    with sessions() as db:
        [event] = db.scalars(select(Event).where(Event.actor == Actor.SERVER))
        assert (event.kind, event.reason, event.title_id) == ("renamed", "name_changed", first.id)
        assert event.detail == {
            "type": "title", "from": {"name": "Old", "year": None}, "to": {"name": "Néw", "year": 1999}
        }  # fmt: skip


def test_file_moved_to_another_title_and_episode(
    tmp_path: Path, sessions: Sessions, fake: FakeMediaServer
) -> None:
    add_shows(sessions, tmp_path, "1.mkv", "2.mkv", "3.mkv")
    first, second, third = (episode(str(90 + n), 1, n, f"{n}.mkv", f"E{n}") for n in (1, 2, 3))
    fake.libraries[1].titles = [show("1", "One", first, second, third), show("2", "Two")]
    read(sessions, fake)
    settle(sessions)
    fake.libraries[1].titles = [show("1", "One", first, replace(second, number=5)), show("2", "Two", third)]
    read(sessions, fake)
    assert known(sessions) == {
        "1.mkv": ("known", [("One", 1, 1)]),
        "2.mkv": ("known", [("One", 1, 5)]),
        "3.mkv": ("known", [("Two", 1, 3)]),
    }
    assert stale(sessions) == ["2.mkv", "3.mkv"]
    assert events(sessions) == [("moved", "episode_changed"), ("moved", "title_changed")]
    with sessions() as db:
        event = db.scalars(select(Event).order_by(Event.id.desc())).first()
        assert event
        assert event.detail == {
            "type": "video", "path": "3.mkv",
            "from": [{"title": "One", "season": 1, "episode": 3}],
            "to": [{"title": "Two", "season": 1, "episode": 3}],
        }  # fmt: skip
        assert (event.media_file_id, event.title_id) == (3, 2)
        assert event.episode_id


def test_id_corrected_on_the_server(tmp_path: Path, sessions: Sessions, fake: FakeMediaServer) -> None:
    add_films(sessions, tmp_path, "a.mkv")
    fake.libraries[0].titles = [film("1", "Wrong", "a.mkv", ids={"imdb": "tt1", "tmdb": "1"})]
    read(sessions, fake)
    fake.libraries[0].titles = [film("1", "Right", "a.mkv", ids={"imdb": "tt2"})]
    read(sessions, fake)
    [title] = titles(sessions)
    assert (title.id, title.name) == (1, "Right")
    assert (title.imdb_id, title.tmdb_id) == ("tt2", None)
    assert set(keys(sessions)) == {"server:server-1:1"}
    assert events(sessions) == [("corrected", "ids_changed")]

    make_library(tmp_path / "films", {"b.mkv": b"video"})
    scan(sessions, 1)
    fake.libraries[0].titles.append(film("2", "Wrong", "b.mkv", ids={"imdb": "tt1"}))
    read(sessions, fake)
    assert known(sessions) == {"a.mkv": movies("Right"), "b.mkv": movies("Wrong")}


def test_id_corrected_for_one_of_two_files(tmp_path: Path, sessions: Sessions, fake: FakeMediaServer) -> None:
    add_films(sessions, tmp_path, "a.mkv", "b.mkv")
    one, two = film("1", "A", "a.mkv", ids={"imdb": "tt1"}), film("2", "A", "b.mkv", ids={"imdb": "tt1"})
    fake.libraries[0].titles = [one, two]
    read(sessions, fake)
    assert len(titles(sessions)) == 1
    fake.libraries[0].titles = [replace(one, name="B", ids={"imdb": "tt2"}), two]
    read(sessions, fake)
    assert known(sessions) == {"a.mkv": movies("B"), "b.mkv": movies("A")}
    assert [(row.id, row.imdb_id) for row in titles(sessions)] == [(1, "tt2"), (2, "tt1")]


def test_titles_that_turn_out_to_be_one(tmp_path: Path, sessions: Sessions, fake: FakeMediaServer) -> None:
    add_films(sessions, tmp_path, "a.mkv", "b.mkv")
    fake.libraries[0].titles = [
        film("1", "A", "a.mkv", ids={"imdb": "tt1"}), film("2", "A", "b.mkv", ids={"tmdb": "5"})
    ]  # fmt: skip
    read(sessions, fake)
    assert len(titles(sessions)) == 2
    settle(sessions)
    fake.libraries[0].titles[0].ids = {"imdb": "tt1", "tmdb": "5"}
    read(sessions, fake)
    with sessions() as db:
        assert set(db.scalars(select(MediaFileTitle.title_id))) == {1}
    assert stale(sessions) == ["b.mkv"]


def test_second_server_replaces_the_first(tmp_path: Path, sessions: Sessions) -> None:
    add_films(sessions, tmp_path, "a.mkv", "b.mkv", "home.mkv")
    first = FakeMediaServer("plex", [FakeLibrary("1", "Films", "movie", (FILMS,))], id="first")
    first.libraries[0].titles = [
        film("12", "A", "a.mkv", ids={"imdb": "tt1"}, poster="1"),
        film("13", "B", "b.mkv", ids={"imdb": "tt2"}),
        film("14", "Home", "home.mkv"),
    ]
    connect_to(sessions, "first")
    with serving(first):
        read(sessions, first)
    settle(sessions)
    second = FakeMediaServer("plex", [FakeLibrary("1", "Films", "movie", (FILMS,))], id="second")
    second.libraries[0].titles = [
        film("12", "B", "b.mkv", ids={"imdb": "tt2"}),
        film("13", "Home", "home.mkv"),
        film("14", "A", "a.mkv", ids={"imdb": "tt1"}, poster="9"),
    ]
    connect_to(sessions, "second")
    with serving(second):
        read(sessions, second)
    assert known(sessions) == {"a.mkv": movies("A"), "b.mkv": movies("B"), "home.mkv": movies("Home")}
    assert [row.name for row in titles(sessions)] == ["A", "B", "Home"]
    assert stale(sessions) == []
    assert events(sessions) == []
    assert keys(sessions)["server:second:12"] == 2


def test_reference_used_again_for_another_film(
    tmp_path: Path, sessions: Sessions, fake: FakeMediaServer
) -> None:
    """A server whose own database was rebuilt keeps its id and counts from the beginning."""
    add_films(sessions, tmp_path, "a.mkv", "b.mkv")
    fake.libraries[0].titles = [film("1", "A", "a.mkv")]
    read(sessions, fake)
    fake.libraries[0].titles = [film("1", "B", "b.mkv")]
    read(sessions, fake)
    assert known(sessions) == {"a.mkv": movies("A"), "b.mkv": movies("B")}


def test_files_come_back_to_their_title(tmp_path: Path, sessions: Sessions, fake: FakeMediaServer) -> None:
    root_id = add_films(sessions, tmp_path, "a.mkv", "b.mkv")
    fake.libraries[0].titles = [film("1", "A", "a.mkv", ids={"imdb": "tt1"}), film("2", "B", "b.mkv")]
    read(sessions, fake)
    (tmp_path / "films/a.mkv").unlink()
    scan(sessions, root_id)
    assert read(sessions, fake).not_on_disk == 1
    fake.libraries[0].titles = [film("2", "B", "b.mkv")]
    read(sessions, fake)
    make_library(tmp_path / "films", {"A new.mkv": b"new"})
    scan(sessions, root_id)
    fake.libraries[0].titles = [film("9", "A", "A new.mkv", ids={"imdb": "tt1"}), film("2", "B", "b.mkv")]
    read(sessions, fake)
    assert known(sessions)["A new.mkv"] == movies("A")
    assert [row.name for row in titles(sessions)] == ["A", "B"]


class Stub:
    """Answers at once, and does what it is told while it is being read."""

    def __init__(self, library: Library, titles: list[Title], entries: list[Entry]) -> None:
        self._library, self._titles, self._entries = library, titles, entries
        self.meanwhile: Callable[[], None] = lambda: None
        self.pictures: Callable[[str], bytes] = lambda ref: JPEG + ref.encode()
        self.asked: list[str] = []
        self.is_away = False
        self.id = "server-1"
        self.checks = 0

    def check(self) -> ServerInfo:
        self.checks += 1
        if self.is_away:
            raise ServerError("busy", "No")
        return ServerInfo("Stub", self.id)

    def libraries(self) -> list[Library]:
        return [self._library]

    def left_out(self) -> list[LeftOut]:
        return []

    def sample_files(self, library: Library) -> Iterator[list[str]]:
        raise NotImplementedError

    def titles(self, library: Library) -> Iterator[Title]:
        return iter(self._titles)

    def entries(self, library: Library) -> Iterator[Entry]:
        self.meanwhile()
        return iter(self._entries)

    def unaccounted(self, library: Library) -> int:
        return 0

    def image(self, ref: str, *, width: int) -> bytes:
        self.asked.append(ref)
        return self.pictures(ref)


def a_title(ref: str, name: str, *, poster: str | None = None, background: str | None = None) -> Title:
    return make_title(
        ref=ref,
        name=name,
        year=None,
        ids={},
        summary=None,
        poster=poster,
        background=background,
    )


def stub(*names: str, poster: str | None = None) -> Stub:
    return Stub(
        Library("1", "Films", "movie", (FILMS,)),
        [a_title(name, name, poster=poster and f"{poster}{name}") for name in names],
        [Entry(f"{FILMS}/{name}.mkv", name, None, None, None) for name in names],
    )


@pytest.mark.parametrize("problem", [None, "refused"])
def test_another_server_answers_in_the_middle_of_a_reading(
    tmp_path: Path, sessions: Sessions, problem: Any
) -> None:
    add_films(sessions, tmp_path, "a.mkv", "b.mkv")
    server = stub("a", "b")
    read_catalog(sessions, server, stop=never)
    before = dump(sessions)
    server._titles[0] = a_title("a", "Something else")

    def switch() -> None:
        server.id = "other"

    server.meanwhile = switch
    if problem:
        # The first library can be read, the second no longer.
        server.libraries = lambda: [server._library] * 2  # type: ignore[method-assign]
        lists = [iter(server._titles), ServerError(problem, "No")]
        server.titles = Mock(side_effect=lists)  # type: ignore[method-assign]
    server.checks = 0
    with pytest.raises(ServerError) as error:
        read_catalog(sessions, server, stop=never)
    assert error.value.code == "another_server"
    assert dump(sessions) == before
    assert server.checks == 2


def test_a_library_is_not_called_gone_by_another_server(tmp_path: Path, sessions: Sessions) -> None:
    add_films(sessions, tmp_path, "a.mkv")
    server = stub("a")

    def others() -> list[Library]:
        server.id = "other"
        return []

    server.libraries = others  # type: ignore[method-assign]
    with pytest.raises(ServerError):
        read_catalog(sessions, server, stop=never)
    with sessions() as db:
        assert not db.scalars(select(Root.library_gone)).one()


def test_database_changes_while_the_server_is_read(tmp_path: Path, sessions: Sessions) -> None:
    root_id = add_films(sessions, tmp_path, "a.mkv", "b.mkv")
    server = stub("a", "b", "c")

    def meanwhile() -> None:
        with sessions.begin() as db:
            db.execute(update(Root).values(name="Free to write"))
        (tmp_path / "films/b.mkv").unlink()
        make_library(tmp_path / "films", {"a.mkv": b"replaced", "c.mkv": b"added"})
        scan(sessions, root_id)

    server.meanwhile = meanwhile
    result = read_catalog(sessions, server, stop=never)
    assert (result.known, result.unknown, result.not_on_disk) == (2, 0, 1)
    assert known(sessions) == {"a.mkv": movies("a"), "b.mkv": PENDING, "c.mkv": movies("c")}
    with sessions() as db:
        assert db.scalars(select(MediaFile.version).order_by(MediaFile.path)).all() == [2, 1, 1]


@pytest.mark.parametrize("change", ["removed", "moved"])
def test_root_changes_while_the_server_is_read(tmp_path: Path, sessions: Sessions, change: str) -> None:
    root_id = add_films(sessions, tmp_path, "a.mkv", "b.mkv")

    def meanwhile() -> None:
        with sessions.begin() as db:
            root = db.get_one(Root, root_id)
            if change == "removed":
                db.delete(root)
            else:
                root.server_folder = "/data/elsewhere"

    server = stub("a", "b")
    server.meanwhile = meanwhile
    read_catalog(sessions, server, stop=never)
    assert known(sessions) == ({} if change == "removed" else {"a.mkv": PENDING, "b.mkv": PENDING})


def test_stopping_and_reading_again(tmp_path: Path, sessions: Sessions) -> None:
    add_films(sessions, tmp_path, "a.mkv", "b.mkv")
    for allowed in range(5):
        calls = iter(range(100))
        read_catalog(sessions, stub("a", "b"), stop=lambda calls=calls, n=allowed: next(calls) >= n)
        assert (known(sessions), titles(sessions)) == ({"a.mkv": PENDING, "b.mkv": PENDING}, [])
    read_catalog(sessions, stub("a", "b"), stop=never)
    assert known(sessions) == {"a.mkv": movies("a"), "b.mkv": movies("b")}
    assert len(titles(sessions)) == 2
    assert events(sessions) == []


def test_library_no_root_uses_is_not_read(tmp_path: Path, sessions: Sessions, fake: FakeMediaServer) -> None:
    add_films(sessions, tmp_path, "a.mkv")
    fake.libraries[0].titles = [film("1", "A", "a.mkv")]
    read(sessions, fake)
    assert not [a for a in fake.asked if "sections/2" in a.path or a.query.get("ParentId") in ("2", "3")]


def test_fifty_thousand_entries(tmp_path: Path, sessions: Sessions) -> None:
    count = 50_000
    root_id = add_root(
        sessions, tmp_path / "shows", kind=MediaKind.SERIES, library_id="2", server_folder=SHOWS
    )
    with sessions.begin() as db:
        names = [f"Show {n // 50}/{n % 50}.mkv" for n in range(count)]
        db.execute(
            MediaFile.__table__.insert(),  # type: ignore[attr-defined]
            [
                {"root_id": root_id, "raw_path": name.encode(), "path": name, "size": 1, "mtime_ns": 1}
                for name in names
            ],
        )
    server = Stub(
        Library("2", "Shows", "series", (SHOWS,)),
        [replace(a_title(str(n), f"Show {n}"), ids={"tvdb": str(n)}) for n in range(count // 50)],
        [Entry(f"{SHOWS}/{name}", str(n // 50), 1, n % 50, f"Part {n}") for n, name in enumerate(names)],
    )
    start = time.monotonic()
    assert read_catalog(sessions, server, stop=never).known == count
    first = time.monotonic() - start
    assert read_catalog(sessions, server, stop=never).known == count
    print(f"first {first:.1f} s, again {time.monotonic() - start - first:.1f} s")
    assert first < 60
    with sessions() as db:
        assert db.scalar(select(func.count()).select_from(Episode)) == count


@pytest.fixture
def pictures(tmp_path: Path) -> Path:
    return tmp_path / "config/artwork"


def files(folder: Path) -> list[str]:
    return sorted(path.name for path in folder.iterdir())


def let_time_pass(folder: Path, seconds: float = 3601) -> None:
    for path in folder.iterdir():
        os.utime(path, (time.time() - seconds,) * 2)


def test_artwork_is_fetched_only_when_its_version_changed(
    tmp_path: Path, sessions: Sessions, pictures: Path
) -> None:
    add_films(sessions, tmp_path, "a.mkv", "b.mkv")
    server = stub("a", "b", poster="p1")
    read_catalog(sessions, server, stop=never)
    assert refresh_artwork(sessions, server, pictures, stop=never) == 2
    old = files(pictures)
    assert refresh_artwork(sessions, server, pictures, stop=never) == 0
    server._titles[0] = a_title("a", "a", poster="p2a")
    read_catalog(sessions, server, stop=never)
    let_time_pass(pictures)
    assert refresh_artwork(sessions, server, pictures, stop=never) == 1
    assert server.asked == ["p1a", "p1b", "p2a"]
    assert len(files(pictures)) == 2
    assert len(set(old) & set(files(pictures))) == 1
    (pictures / files(pictures)[0]).unlink()
    assert refresh_artwork(sessions, server, pictures, stop=never) == 1
    server._titles[0] = a_title("a", "a")
    read_catalog(sessions, server, stop=never)
    let_time_pass(pictures)
    assert refresh_artwork(sessions, server, pictures, stop=never) == 0
    assert len(files(pictures)) == 1
    assert titles(sessions)[0].poster_file is None


def test_one_bad_image_does_not_stop_the_rest(tmp_path: Path, sessions: Sessions, pictures: Path) -> None:
    add_films(sessions, tmp_path, "a.mkv", "b.mkv", "c.mkv")
    server = stub("a", "b", "c", poster="1")
    read_catalog(sessions, server, stop=never)
    working = server.pictures

    def bad(ref: str) -> bytes:
        if ref != "1c":
            raise ServerError("bad_answer" if ref == "1a" else "busy", "No")
        return working(ref)

    server.pictures = bad
    assert refresh_artwork(sessions, server, pictures, stop=never) == 1
    assert [bool(title.poster_file) for title in titles(sessions)] == [False, False, True]
    server.pictures = working
    assert refresh_artwork(sessions, server, pictures, stop=never) == 2


@pytest.mark.parametrize(
    ("code", "still_answers", "tried"),
    [
        ("unreachable", False, 1),
        ("unreachable", True, 8),
        ("refused", True, 1),
        ("busy", False, 5),
        ("busy", True, 8),
    ],
)
def test_artwork_gives_up_when_the_server_does(
    tmp_path: Path, sessions: Sessions, pictures: Path, code: Any, still_answers: bool, tried: int
) -> None:
    names = "abcdefgh"
    add_films(sessions, tmp_path, *(f"{name}.mkv" for name in names))
    server = stub(*names, poster="1")
    read_catalog(sessions, server, stop=never)

    def away(ref: str) -> bytes:
        server.is_away = not still_answers
        raise ServerError(code, "No")

    server.pictures = away
    if tried == len(names):
        assert refresh_artwork(sessions, server, pictures, stop=never) == 0
    else:
        with pytest.raises(ServerError):
            refresh_artwork(sessions, server, pictures, stop=never)
    assert len(server.asked) == tried


@pytest.mark.parametrize("fails", [False, True])
def test_pictures_of_another_server_are_not_kept(
    tmp_path: Path, sessions: Sessions, pictures: Path, fails: bool
) -> None:
    names = [f"{number:02}" for number in range(50)]
    add_films(sessions, tmp_path, *(f"{name}.mkv" for name in names))
    server = stub(*names, poster="p")
    read_catalog(sessions, server, stop=never)
    working = server.pictures

    def switched(ref: str) -> bytes:
        if ref >= "p25":
            server.id = "other"
            if fails:
                raise ServerError("unreachable", "No")
        return working(ref)

    server.pictures = switched
    server.checks = 0
    with pytest.raises(ServerError) as error:
        refresh_artwork(sessions, server, pictures, stop=never)
    assert error.value.code == "another_server"
    kept = [name for title in titles(sessions) if (name := title.poster_file)]
    assert files(pictures) == sorted(kept)
    assert 0 < len(kept) <= 25
    assert len(server.asked) <= 45

    server.id, server.pictures, server.checks = "server-1", working, 0
    assert refresh_artwork(sessions, server, pictures, stop=never) == 50 - len(kept)
    assert len(files(pictures)) == 50
    assert server.checks <= 4


def test_a_lost_picture_is_not_replaced_by_that_of_another_server(
    tmp_path: Path, sessions: Sessions, pictures: Path
) -> None:
    add_films(sessions, tmp_path, "a.mkv")
    server = stub("a", poster="p")
    read_catalog(sessions, server, stop=never)
    refresh_artwork(sessions, server, pictures, stop=never)
    (pictures / files(pictures)[0]).unlink()

    def switched(ref: str) -> bytes:
        server.id = "other"
        return JPEG + b"wrong"

    server.pictures = switched
    with pytest.raises(ServerError):
        refresh_artwork(sessions, server, pictures, stop=never)
    assert files(pictures) == []


def test_artwork_names_are_safe_and_strays_are_removed(
    tmp_path: Path, sessions: Sessions, pictures: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    add_films(sessions, tmp_path, "a.mkv")
    server = stub("a", poster="../../../etc/\n\x00" + "x" * 5000)
    read_catalog(sessions, server, stop=never)
    pictures.mkdir()
    others = ["owner.txt", "99-poster-0123456789abcdef.txt", "99-poster-0123456789abcdef.jpg.tmp"]
    stray = pictures / "99-poster-0123456789abcdef.jpg"
    for name in (stray.name, f"{stray.name}.0123456789abcdef0123456789abcdef.tmp", *others):
        (pictures / name).touch()
    (pictures / "folder").mkdir()
    let_time_pass(pictures)
    replaced = []
    real = Path.replace

    def rename(source: Path, target: Path) -> Path:
        replaced.append((source.parent, target.parent))
        assert source.read_bytes().startswith(JPEG)
        return real(source, target)

    monkeypatch.setattr(Path, "replace", rename)
    assert refresh_artwork(sessions, server, pictures, stop=never) == 1
    assert replaced == [(pictures, pictures)]
    [poster] = [title.poster_file for title in titles(sessions)]
    assert poster
    assert files(pictures) == sorted([poster, "folder", *others])
    assert len(poster) < 50


def test_a_picture_of_another_refresh_is_left_alone(
    tmp_path: Path, sessions: Sessions, pictures: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    add_films(sessions, tmp_path, "a.mkv")
    server = stub("a", poster="1")
    read_catalog(sessions, server, stop=never)
    written = []
    real = Path.replace

    def rename(source: Path, target: Path) -> Path:
        written.append(source.name)
        if len(written) == 1:
            other = stub("a", poster="1")
            assert refresh_artwork(sessions, other, pictures, stop=never) == 1
            assert source.exists()
        return real(source, target)

    monkeypatch.setattr(Path, "replace", rename)
    assert refresh_artwork(sessions, server, pictures, stop=never) == 1
    assert len(set(written)) == 2
    recent = pictures / "99-poster-0123456789abcdef.jpg"
    recent.touch()
    assert refresh_artwork(sessions, server, pictures, stop=never) == 0
    assert recent.exists()


def test_artwork_leaves_room_for_the_database(
    tmp_path: Path, sessions: Sessions, pictures: Path, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    add_films(sessions, tmp_path, "a.mkv", "b.mkv")
    server = stub("a", "b", poster="1")
    read_catalog(sessions, server, stop=never)
    free = [10**9, 10**9 - 1]
    usage = shutil.disk_usage(tmp_path)

    def disk_usage(path: Path) -> Any:
        assert path == pictures
        return usage._replace(free=free.pop(0))

    with monkeypatch.context() as patched:
        patched.setattr(shutil, "disk_usage", disk_usage)
        assert refresh_artwork(sessions, server, pictures, stop=never) == 1
    assert server.asked == ["1a"]
    assert "less than 1 GB is free" in caplog.text
    assert refresh_artwork(sessions, server, pictures, stop=never) == 1


def test_disk_full_leaves_no_half_picture(
    tmp_path: Path, sessions: Sessions, pictures: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    add_films(sessions, tmp_path, "a.mkv")
    server = stub("a", poster="1")
    read_catalog(sessions, server, stop=never)

    def full(source: Path, target: Path) -> Path:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(Path, "replace", full)
    with pytest.raises(OSError, match="No space"):
        refresh_artwork(sessions, server, pictures, stop=never)
    assert files(pictures) == []
    assert titles(sessions)[0].poster_file is None


def test_artwork_stops(tmp_path: Path, sessions: Sessions, pictures: Path) -> None:
    add_films(sessions, tmp_path, "a.mkv", "b.mkv")
    server = stub("a", "b", poster="1")
    read_catalog(sessions, server, stop=never)
    assert refresh_artwork(sessions, server, pictures, stop=lambda: bool(server.asked)) == 1
    assert refresh_artwork(sessions, server, pictures, stop=never) == 1


def test_artwork_of_another_server_is_kept_but_not_asked_for(
    tmp_path: Path, sessions: Sessions, pictures: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    add_films(sessions, tmp_path, "a.mkv", "b.mkv")
    server = stub("a", "b", poster="1")
    read_catalog(sessions, server, stop=never)
    assert refresh_artwork(sessions, server, pictures, stop=lambda: bool(server.asked)) == 1
    before = files(pictures)
    other = stub("b", poster="2")
    monkeypatch.setattr(other, "check", lambda: ServerInfo("Other", "other"))
    assert refresh_artwork(sessions, other, pictures, stop=never) == 0
    connect_to(sessions, "other")
    read_catalog(sessions, other, stop=never)
    assert refresh_artwork(sessions, other, pictures, stop=never) == 1
    before += [name for name in files(pictures) if name.startswith("2-")]
    assert files(pictures) == before
    assert other.asked == ["2b"]


def test_image_the_server_cannot_give(tmp_path: Path, sessions: Sessions, pictures: Path) -> None:
    add_films(sessions, tmp_path, "a.mkv", "b.mkv")
    fake = FakeMediaServer("jellyfin", [FakeLibrary("1", "Films", "movie", (FILMS,))])
    fake.libraries[0].titles = [film("1", "A", "a.mkv", poster="1"), film("2", "B", "b.mkv", poster="2")]
    fake.replies["/Items/1/Images/Primary"] = Reply(500)
    fake.images["2/Primary/2"] = JPEG
    with serving(fake):
        read(sessions, fake)
        assert refresh_artwork(sessions, client(fake), pictures, stop=never) == 1
