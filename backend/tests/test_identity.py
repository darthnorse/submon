"""Which film a file belongs to, and which picked profile it has, over several readings."""

import random
import threading
import time
from collections import Counter
from collections.abc import Callable, Collection, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import delete, insert, select, text, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from library_db import add_root, connect_to, opened
from submon.db.engine import open_database
from submon.db.models import (
    Actor,
    Event,
    EventKind,
    Identity,
    MediaFile,
    MediaFileTitle,
    MediaKind,
    MediaTitle,
    Profile,
    Root,
    TitleKey,
)
from submon.library.catalog import is_about, read_catalog
from submon.library.identity import Known, Offer, resolve
from submon.servers.base import Entry, LeftOut, Library, ServerInfo, Title, make_title

type Sessions = sessionmaker[Session]
type Film = tuple[str, dict[str, str]]
"""The server's reference, which is also the file's name, and the ids it gives now."""

WRONG = {"imdb": "tt1", "tmdb": "2"}
RIGHT = {"imdb": "tt1", "tmdb": "1"}
OTHER = {"tmdb": "2"}


def never() -> bool:
    return False


@pytest.fixture
def sessions(tmp_path: Path) -> Iterator[Sessions]:
    with opened(tmp_path / "config") as factory:
        yield factory


class Server:
    def __init__(self) -> None:
        self.found: list[tuple[Title, str]] = []
        self.missed = 0
        self.id = "server-1"
        self.before_the_end: Callable[[], None] = lambda: None

    def give(self, *films: Film) -> None:
        self.found = [(title(ref, ref, ids), f"{ref}.mkv") for ref, ids in films]

    def check(self) -> ServerInfo:
        return ServerInfo("Test", self.id)

    def libraries(self) -> list[Library]:
        return [Library("1", "Films", "movie", ("/data/films",))]

    def left_out(self) -> list[LeftOut]:
        return []

    def sample_files(self, library: Library) -> Iterator[list[str]]:
        raise NotImplementedError

    def titles(self, library: Library) -> Iterator[Title]:
        return iter([title for title, _ in self.found])

    def entries(self, library: Library) -> Iterator[Entry]:
        self.before_the_end()
        return iter([Entry(f"/data/films/{file}", title.ref, None, None, None) for title, file in self.found])

    def unaccounted(self, library: Library) -> int:
        return self.missed

    def image(self, ref: str, *, width: int) -> bytes:
        raise NotImplementedError


def title(ref: str, name: str, ids: dict[str, str]) -> Title:
    return make_title(ref=ref, name=name, year=None, ids=ids, summary=None, poster=None, background=None)


def add_files(sessions: Sessions, *names: str) -> None:
    with sessions.begin() as db:
        root_id = db.scalar(select(Root.id))
        rows = [
            {"root_id": root_id, "raw_path": name.encode(), "path": name, "size": 1, "mtime_ns": 1}
            for name in names
        ]
        db.execute(insert(MediaFile), rows)


def library(sessions: Sessions, tmp_path: Path, *names: str) -> Server:
    add_root(sessions, tmp_path / "films")
    add_files(sessions, *(f"{name}.mkv" for name in names))
    return Server()


def read(sessions: Sessions, server: Server, *films: Film) -> None:
    if films:
        server.give(*films)
    read_catalog(sessions, server, stop=never)


def all_titles(sessions: Sessions) -> dict[str, dict[int, str]]:
    """The titles of each file, without its ending, and their names."""
    found: dict[str, dict[int, str]] = {}
    with sessions() as db:
        rows = db.execute(
            select(MediaFile.path, MediaTitle.id, MediaTitle.name)
            .join(MediaFileTitle, MediaFileTitle.media_file_id == MediaFile.id)
            .join(MediaTitle, MediaTitle.id == MediaFileTitle.title_id)
        )
        for path, id, name in rows:
            found.setdefault(path.removesuffix(".mkv"), {})[id] = name
    return found


def titles(sessions: Sessions) -> dict[str, int]:
    """For files that have only one."""
    found = all_titles(sessions)
    assert all(len(ids) == 1 for ids in found.values())
    return {file: next(iter(ids)) for file, ids in found.items()}


def title_ids(sessions: Sessions) -> dict[int, set[tuple[str, str]]]:
    kinds = ("imdb", "tmdb", "tvdb")
    with sessions() as db:
        return {
            film.id: {(kind, id) for kind in kinds if (id := getattr(film, f"{kind}_id"))}
            for film in db.scalars(select(MediaTitle))
        }


def found_by_reference(sessions: Sessions, server: Server) -> set[int]:
    """The titles that a reference in the server's list leads to."""
    listed = {f"server:{server.id}:{item.ref}" for one in server.libraries() for item in server.titles(one)}
    with sessions() as db:
        return {row.title_id for row in db.scalars(select(TitleKey)) if row.key in listed}


def pin(sessions: Sessions, title_id: int, name: str | None) -> None:
    """Picks a profile for all files the title has now, also missing ones. None removes it."""
    with sessions.begin() as db:
        profile = Profile(name=name) if name else None
        if profile:
            db.add(profile)
            db.flush()
        files = select(MediaFileTitle.media_file_id).where(MediaFileTitle.title_id == title_id)
        picked = update(MediaFile).where(MediaFile.id.in_(files))
        db.execute(picked.values(pinned_profile_id=profile and profile.id))


def pins(sessions: Sessions) -> dict[str, str | None]:
    """The picked profile of each file."""
    with sessions() as db:
        rows = db.execute(
            select(MediaFile.path, Profile.name).outerjoin(Profile, Profile.id == MediaFile.pinned_profile_id)
        )
        return {path.removesuffix(".mkv"): name for path, name in rows}


def history(sessions: Sessions, title_id: int) -> list[str | None]:
    """The kinds of its events, and the text of those that `note` made."""
    with sessions() as db:
        events = db.scalars(select(Event).where(is_about(title_id)).order_by(Event.id))
        return [event.reason if event.actor is Actor.OWNER else event.kind for event in events]


def note(sessions: Sessions, title_id: int, text: str) -> None:
    about = {"kind": EventKind.PROFILE_PICKED, "reason": text, "title_id": title_id}
    with sessions.begin() as db:
        db.add(Event(at=datetime.now(UTC), actor=Actor.OWNER, **about))


def away(sessions: Sessions, name: str, *, gone: bool) -> None:
    with sessions.begin() as db:
        file = db.scalars(select(MediaFile).where(MediaFile.path == f"{name}.mkv")).one()
        file.missing_since = datetime.now(UTC) if gone else None


def test_id_the_server_removed_is_forgotten(sessions: Sessions, tmp_path: Path) -> None:
    server = library(sessions, tmp_path, "a", "b")
    read(sessions, server, ("a", WRONG))
    read(sessions, server, ("a", {"imdb": "tt1"}))
    read(sessions, server, ("a", {"imdb": "tt1"}), ("b", OTHER))
    found = titles(sessions)
    assert found["a"] != found["b"]
    with sessions() as db:
        assert db.get_one(MediaTitle, found["a"]).tmdb_id is None
        assert db.get_one(MediaTitle, found["b"]).name == "b"


def test_titles_joined_by_mistake_part_again(sessions: Sessions, tmp_path: Path) -> None:
    server = library(sessions, tmp_path, "a", "b")
    good: tuple[Film, Film] = ("a", {"imdb": "tt1"}), ("b", OTHER)
    read(sessions, server, *good)
    before = titles(sessions)
    pin(sessions, before["b"], "b")
    for _ in range(2):
        read(sessions, server, ("a", WRONG), ("b", OTHER))
        read(sessions, server)
        assert len(set(titles(sessions).values())) == 1
        read(sessions, server, *good)
        assert titles(sessions) == before
        read(sessions, server)
        assert titles(sessions) == before
        assert pins(sessions) == {"a": None, "b": "b"}


def test_title_joined_by_mistake_comes_back_with_a_new_reference(sessions: Sessions, tmp_path: Path) -> None:
    server = library(sessions, tmp_path, "a", "b")
    read(sessions, server, ("a", {"imdb": "tt1"}), ("b", OTHER))
    before = titles(sessions)
    pin(sessions, before["b"], "b")
    read(sessions, server, ("a", WRONG), ("b", OTHER))
    server.found = [(title("a", "a", {"imdb": "tt1"}), "a.mkv"), (title("b2", "b", OTHER), "b.mkv")]
    read(sessions, server)
    assert titles(sessions) == before
    assert pins(sessions) == {"a": None, "b": "b"}


def test_history_of_a_title_and_its_files(sessions: Sessions, tmp_path: Path) -> None:
    server = library(sessions, tmp_path, "a", "b")
    read(sessions, server, ("a", {"imdb": "tt1"}), ("b", OTHER))
    before = titles(sessions)
    note(sessions, before["a"], "about a")
    note(sessions, before["b"], "about b")
    read(sessions, server, ("a", {"imdb": "tt1"}), ("b", {"imdb": "tt1"}))
    assert set(titles(sessions).values()) == {before["a"]}
    assert history(sessions, before["a"]) == ["about a", "moved"]


def test_profile_picked_while_the_server_is_read(sessions: Sessions, tmp_path: Path) -> None:
    server = library(sessions, tmp_path, "a", "b")
    read(sessions, server, ("a", {"imdb": "tt1"}), ("b", OTHER))
    before = titles(sessions)
    pin(sessions, before["a"], "early")
    server.before_the_end = lambda: pin(sessions, before["b"], "late")
    read(sessions, server, ("a", WRONG), ("b", OTHER))
    assert pins(sessions) == {"a": "early", "b": "late"}


def test_version_that_is_left_when_the_first_is_deleted(sessions: Sessions, tmp_path: Path) -> None:
    server = library(sessions, tmp_path, "a", "b")
    read(sessions, server, ("a", {"imdb": "tt1"}), ("b", OTHER))
    same = {"imdb": "tt1", "tmdb": "2"}
    read(sessions, server, ("a", same), ("b", same))
    away(sessions, "a", gone=True)
    for _ in range(2):
        read(sessions, server, ("b", same))
        assert named(sessions) == {"a": "a", "b": "b"}


def test_joined_title_moves_straight_to_another(sessions: Sessions, tmp_path: Path) -> None:
    server = library(sessions, tmp_path, "a", "b", "d")
    a: Film = "a", {"imdb": "tt1"}
    d: Film = "d", {"tvdb": "4"}
    read(sessions, server, d)
    read(sessions, server, a, ("b", OTHER), d)
    before = titles(sessions)
    read(sessions, server, a, ("b", WRONG), d)
    read(sessions, server, a, ("b", {"tvdb": "4"}), d)
    found = titles(sessions)
    assert found["b"] == found["d"] != found["a"]
    read(sessions, server, a, ("b", OTHER), d)
    assert titles(sessions) == before


def test_title_without_ids_is_not_taken_for_another(sessions: Sessions, tmp_path: Path) -> None:
    server = library(sessions, tmp_path, "home", "b", "c")
    read(sessions, server, ("home", {}), ("b", {}))
    away(sessions, "home", gone=True)
    read(sessions, server, ("b", {}), ("c", {"imdb": "tt1"}))
    assert named(sessions) == {"home": "home", "b": "b", "c": "c"}


def test_new_file_and_name_under_the_same_reference(sessions: Sessions, tmp_path: Path) -> None:
    """The old file is still on the disk."""
    server = library(sessions, tmp_path, "a", "better")
    read(sessions, server, ("a", {"imdb": "tt1"}))
    pin(sessions, titles(sessions)["a"], "a")
    server.found = [(title("a", "Other name", {"imdb": "tt1"}), "better.mkv")]
    read(sessions, server)
    assert pins(sessions) == {"a": "a", "better": "a"}


def test_better_file_of_a_film_without_ids(sessions: Sessions, tmp_path: Path) -> None:
    """Only the reference and the name tell that it is the same."""
    server = library(sessions, tmp_path, "a", "better")
    read(sessions, server, ("a", {}))
    pin(sessions, titles(sessions)["a"], "a")
    away(sessions, "a", gone=True)
    server.found = [(title("a", "a", {}), "better.mkv")]
    read(sessions, server)
    assert pins(sessions) == {"a": "a", "better": "a"}


def test_reference_used_again_for_a_film_of_the_same_name(sessions: Sessions, tmp_path: Path) -> None:
    server = library(sessions, tmp_path, "old", "new")
    server.found = [(title("7", "Film", {"imdb": "tt1"}), "old.mkv")]
    read(sessions, server)
    pin(sessions, titles(sessions)["old"], "old")
    server.found = [(title("7", "Film", {"imdb": "tt2"}), "new.mkv")]
    read(sessions, server)
    assert pins(sessions) == {"old": "old", "new": None}


def test_film_that_shares_only_one_of_two_ids(sessions: Sessions, tmp_path: Path) -> None:
    server = library(sessions, tmp_path, "a", "b")
    read(sessions, server, ("a", RIGHT))
    pin(sessions, titles(sessions)["a"], "a")
    away(sessions, "a", gone=True)
    read(sessions, server, ("b", WRONG))
    assert pins(sessions) == {"a": "a", "b": None}


def test_added_again_with_the_ids_of_another_film(sessions: Sessions, tmp_path: Path) -> None:
    server = library(sessions, tmp_path, "a", "b")
    read(sessions, server, ("a", {"imdb": "tt1"}), ("b", OTHER))
    before = titles(sessions)
    pin(sessions, before["a"], "a")
    pin(sessions, before["b"], "b")
    away(sessions, "b", gone=True)
    server.found = [(title("9", "b", OTHER), "a.mkv")]
    read(sessions, server)
    assert (titles(sessions), pins(sessions)) == (before, {"a": "a", "b": "b"})


@pytest.mark.parametrize("gone", [False, True])
def test_film_that_comes_back(sessions: Sessions, tmp_path: Path, gone: bool) -> None:
    """Its file may be gone from the disk meanwhile, or only the server forgot it."""
    server = library(sessions, tmp_path, "a", "b", "c")
    a: Film = "a", {"imdb": "tt1"}
    c: Film = "c", {"tmdb": "3"}
    read(sessions, server, a, c)
    away(sessions, "a", gone=gone)
    read(sessions, server, ("b", {"imdb": "tt1"}), c)
    read(sessions, server, ("b", OTHER), c)
    if not gone:
        assert named(sessions)["a"] == "a"
    away(sessions, "a", gone=False)
    for _ in range(2):
        read(sessions, server, a, ("b", OTHER), c)
        assert named(sessions) == {"a": "a", "b": "b", "c": "c"}


@pytest.mark.parametrize("wrong", ["a", "b"])
@pytest.mark.parametrize("gone", [False, True])
def test_joined_film_that_comes_back(sessions: Sessions, tmp_path: Path, gone: bool, wrong: str) -> None:
    server = library(sessions, tmp_path, "a", "b")
    a: Film = "a", {"imdb": "tt1"}
    b: Film = "b", OTHER
    read(sessions, server, a, b)
    before = titles(sessions)
    mistaken: Film = wrong, WRONG
    read(sessions, server, mistaken, b if wrong == "a" else a)
    away(sessions, "a", gone=gone)
    read(sessions, server, mistaken if wrong == "b" else b)
    read(sessions, server, b)
    if not gone:
        assert named(sessions)["a"] == "a"
    away(sessions, "a", gone=False)
    read(sessions, server, a, b)
    assert named(sessions) == {"a": "a", "b": "b"}
    assert titles(sessions) == before


def file_state(sessions: Sessions, name: str) -> tuple[Identity, bool]:
    with sessions() as db:
        file = db.scalars(select(MediaFile).where(MediaFile.path == f"{name}.mkv")).one()
        return file.identity, file.coverage_stale


@pytest.mark.parametrize("gone", [False, True])
def test_unlisted_file_does_not_follow_a_corrected_title(
    sessions: Sessions, tmp_path: Path, gone: bool
) -> None:
    server = library(sessions, tmp_path, "a", "b")
    b: Film = "b", {"imdb": "tt2"}
    read(sessions, server, ("a", {"imdb": "tt2"}), b)
    old = titles(sessions)["b"]
    with sessions.begin() as db:
        db.execute(update(MediaFile).values(coverage_stale=False))
    away(sessions, "b", gone=gone)
    read(sessions, server, ("a", {"imdb": "tt1"}))
    assert titles(sessions) == {"a": old}
    assert file_state(sessions, "b") == (Identity.UNKNOWN, True)
    with sessions() as db:
        event = db.scalars(select(Event).where(Event.reason == "title_corrected")).one()
        assert (event.kind, event.title_id) == ("unidentified", old)
        assert event.detail["to"] == []
    away(sessions, "b", gone=False)
    read(sessions, server, ("a", {"imdb": "tt1"}), b)
    assert named(sessions) == {"a": "a", "b": "b"}
    assert file_state(sessions, "b")[0] is Identity.KNOWN


def test_unlisted_file_of_a_joined_title_does_not_follow_a_correction(
    sessions: Sessions, tmp_path: Path
) -> None:
    """The server was never wrong about b."""
    server = library(sessions, tmp_path, "a", "b")
    a: Film = "a", {"imdb": "tt1"}
    b: Film = "b", {"imdb": "tt2"}
    read(sessions, server, a, b)
    read(sessions, server, ("a", {"imdb": "tt2"}), b)
    read(sessions, server, a)
    assert named(sessions) == {"a": "a"}
    read(sessions, server, a, b)
    assert named(sessions) == {"a": "a", "b": "b"}


@pytest.mark.parametrize(
    ("ids", "later"),
    [({}, {"imdb": "tt1"}), ({"imdb": "tt1"}, {"imdb": "tt1", "tmdb": "1"}), (WRONG, RIGHT)],
    ids=["no ids before", "one more id", "one id stays"],
)
@pytest.mark.parametrize("missed", [0, 1])
def test_unlisted_file_keeps_its_title(
    sessions: Sessions, tmp_path: Path, ids: dict[str, str], later: dict[str, str], missed: int
) -> None:
    server = library(sessions, tmp_path, "a", "second")
    server.found = [(title("a", "a", ids), "a.mkv"), (title("a", "a", ids), "second.mkv")]
    read(sessions, server)
    before = titles(sessions)
    assert before["a"] == before["second"]
    server.missed = missed
    read(sessions, server, ("a", later))
    assert titles(sessions) == before


def test_contradiction_is_believed_when_the_list_is_not_complete(sessions: Sessions, tmp_path: Path) -> None:
    server = library(sessions, tmp_path, "a", "second")
    wrong = title("a", "Wrong", {"imdb": "tt2", "tmdb": "2"})
    server.found = [(wrong, "a.mkv"), (wrong, "second.mkv")]
    read(sessions, server)
    server.missed = 1
    read(sessions, server, ("a", {"imdb": "tt1"}))
    assert named(sessions) == {"a": "a"}
    assert file_state(sessions, "second")[0] is Identity.UNKNOWN
    with sessions() as db:
        film = db.scalars(select(MediaTitle)).one()
        assert (film.imdb_id, film.tmdb_id) == ("tt1", None)


@pytest.mark.parametrize("later", ["same read", "b first", "a first"])
@pytest.mark.parametrize(
    ("wrong", "right", "other"),
    [(WRONG, RIGHT, OTHER), ({"imdb": "tt2", "tmdb": "2"}, RIGHT, {"imdb": "tt2", "tmdb": "2"})],
)
def test_corrected_id_that_another_film_really_has(
    sessions: Sessions, tmp_path: Path, wrong: dict[str, str], right: dict[str, str],
    other: dict[str, str], later: str,
) -> None:  # fmt: skip
    server = library(sessions, tmp_path, "a", "b")
    read(sessions, server, ("a", wrong))
    first = titles(sessions)["a"]
    if later == "b first":
        read(sessions, server, ("a", wrong), ("b", other))
    elif later == "a first":
        read(sessions, server, ("a", right))
    films: list[Film] = [("a", right), ("b", other)]
    for order in (films, films[::-1]):
        read(sessions, server, *order)
        assert titles(sessions)["a"] == first
        assert named(sessions) == {"a": "a", "b": "b"}


def test_swapped_ids(sessions: Sessions, tmp_path: Path) -> None:
    server = library(sessions, tmp_path, "a", "b")
    read(sessions, server, ("a", OTHER), ("b", {"tmdb": "1"}))
    before = titles(sessions)
    read(sessions, server, ("a", {"tmdb": "1"}), ("b", OTHER))
    assert titles(sessions) == before


def test_name_waits_for_items_that_were_counted_but_not_listed(sessions: Sessions, tmp_path: Path) -> None:
    server = library(sessions, tmp_path, "a", "b")
    same = {"imdb": "tt1"}

    def name() -> str:
        with sessions() as db:
            return db.scalars(select(MediaTitle.name)).one()

    read(sessions, server, ("a", same), ("b", same))
    server.missed = 1
    read(sessions, server, ("b", same))
    assert name() == "a"
    server.missed = 0
    read(sessions, server)
    assert name() == "b"


def test_film_added_again_with_another_name_on_a_server_that_always_miscounts(
    sessions: Sessions, tmp_path: Path
) -> None:
    server = library(sessions, tmp_path, "a")
    server.missed = 1
    ids = {"imdb": "tt1"}
    server.found = [(title("1", "Wrong", ids), "a.mkv")]
    read(sessions, server)
    server.found = [(title("2", "Right", ids), "a.mkv")]
    read(sessions, server)
    assert named(sessions) == {"a": "Right"}


def test_file_moved_to_the_right_title_on_a_server_that_always_miscounts(
    sessions: Sessions, tmp_path: Path
) -> None:
    server = library(sessions, tmp_path, "a", "b")
    server.missed = 1
    wrong, right = title("a", "a", {"imdb": "tt1"}), title("b", "b", {"imdb": "tt2"})
    server.found = [(wrong, "a.mkv"), (wrong, "b.mkv")]
    read(sessions, server)
    assert named(sessions) == {"a": "a", "b": "a"}
    server.found[1] = right, "b.mkv"
    for _ in range(2):
        read(sessions, server)
        assert named(sessions) == {"a": "a", "b": "b"}


def test_stored_ids_wait_for_items_that_were_counted_but_not_listed(
    sessions: Sessions, tmp_path: Path
) -> None:
    server = library(sessions, tmp_path, "a", "b")

    def tmdb() -> str | None:
        with sessions() as db:
            return db.get_one(MediaTitle, 1).tmdb_id

    read(sessions, server, ("a", WRONG))
    server.missed = 1
    read(sessions, server, ("a", {"imdb": "tt1"}))
    assert tmdb() == "2"
    read(sessions, server, ("a", {"imdb": "tt1"}), ("b", OTHER))
    assert tmdb() is None
    assert len(set(titles(sessions).values())) == 2


def test_two_readings_at_once(sessions: Sessions, tmp_path: Path) -> None:
    names = [f"f{n}" for n in range(60)]
    server = library(sessions, tmp_path, *names)
    server.give(*((name, {"tmdb": name[1:]}) for name in names))
    barrier = threading.Barrier(2)
    server.before_the_end = lambda: (barrier.wait(10), None)[1]
    failures: list[BaseException] = []

    def work() -> None:
        # Its own connections, as another process has.
        own = open_database(Path(str(sessions.kw["bind"].url.database)))
        try:
            read_catalog(own, server, stop=never)
        except BaseException as error:
            failures.append(error)
        finally:
            own.kw["bind"].dispose()

    threads = [threading.Thread(target=work) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert failures == []
    with sessions() as db:
        assert len(db.scalars(select(MediaTitle.id)).all()) == len(names)
    assert len(titles(sessions)) == len(names)


def test_reading_that_another_one_overtakes(sessions: Sessions, tmp_path: Path) -> None:
    """The other one, which also pins, runs wholly while the server is read."""
    server = library(sessions, tmp_path, "a", "b")
    server.give(("a", {"tmdb": "1"}), ("b", OTHER))

    def other() -> None:
        server.before_the_end = lambda: None
        read(sessions, server)
        pin(sessions, titles(sessions)["a"], "a")

    server.before_the_end = other
    read(sessions, server)
    assert pins(sessions) == {"a": "a", "b": None}
    with sessions() as db:
        assert len(db.scalars(select(MediaTitle.id)).all()) == 2


@pytest.mark.parametrize("last", [False, True])
def test_stopping_while_writing(sessions: Sessions, tmp_path: Path, last: bool) -> None:
    server = library(sessions, tmp_path, "a", "b")
    read(sessions, server, ("a", {"tmdb": "1"}))
    before = stored(sessions)
    server.give(("a", {"tmdb": "5"}), ("b", OTHER))
    locked = []

    def stop() -> bool:
        with sessions() as db:
            db.execute(text("PRAGMA busy_timeout=0"))
            try:
                db.execute(text("BEGIN IMMEDIATE"))
                locked.append(False)
            except OperationalError:
                locked.append(True)
            finally:
                db.rollback()
                db.execute(text("PRAGMA busy_timeout=30000"))
        return locked == [False, False, True, True, True] if last else locked[-1]

    read_catalog(sessions, server, stop=stop)
    assert locked == [False, False, True, *([True, True] if last else [])]
    assert stored(sessions) == before


@dataclass
class Item:
    """One version of a film: what is true of it, and what the server says at the moment."""

    name: str
    film: str
    true: dict[str, str]
    ref: str
    given: dict[str, str]
    given_name: str
    listed: bool = True
    on_disk: bool = True
    added_again: bool = False
    last_given: dict[str, str] = field(default_factory=dict)
    last_right: bool = False
    """Whether the server was right when it last listed the file while that was on the disk."""
    also: Item | None = None
    """The server lists the file under this film too."""

    @property
    def right(self) -> bool:
        return (self.given, self.given_name) == (self.true, self.film)

    @property
    def second(self) -> Item | None:
        return self.also if self.also and self.also.listed else None

    @property
    def films(self) -> set[str]:
        return {self.film, self.second.film} if self.second else {self.film}

    def correct(self) -> None:
        self.given, self.given_name = dict(self.true), self.film


def stored(sessions: Sessions) -> list[tuple[object, ...]]:
    with sessions() as db:
        found: list[tuple[object, ...]] = []
        for model in (MediaTitle, TitleKey, MediaFileTitle, MediaFile, Event):
            found += [tuple(row) for row in db.execute(select(model.__table__).order_by(model.id))]
        return found


def named(sessions: Sessions) -> dict[str, str]:
    """The name of each file's title, for files that have only one."""
    titles(sessions)
    return {file: next(iter(names.values())) for file, names in all_titles(sessions).items()}


def expected_pins(
    before: Mapping[str, Collection[int]],
    pinned: dict[str, str | None],
    after: Mapping[str, Collection[int]],
    names: dict[str, str | None],
    ids_before: dict[int, set[tuple[str, str]]],
    ids: dict[int, set[tuple[str, str]]],
    referenced: set[int],
) -> dict[str, str | None]:
    """Every file keeps its own. One without gets what most of the others have in the titles it joins."""
    # The film was not at a title that was another one until now, when files come from a title that had its id
    # and could be used: it still has the id, a reference that the server lists, and no file.
    free = referenced.difference(*after.values())
    was = {title: title for title in ids}
    for title in ids:
        if not ids_before.get(title, set()) & ids[title]:
            come_from = {old for file in after if title in after[file] for old in before.get(file, ())}
            come_from &= free
            was[title] = min(
                (old for old in come_from if ids_before[old] & ids[old] & ids[title]), default=title
            )
    joined = {
        file: {title for title in after[file] if was[title] not in before.get(file, ())} for file in after
    }
    wanted = dict(pinned)
    for file in after:
        if not joined[file] or pinned[file]:
            continue
        others = Counter(
            pinned[other] for other in after if joined[file] & (set(after[other]) - joined[other])
        )
        if others:
            most = max(others.values())
            # Between two profiles it does not matter which.
            tied = {name for name, count in others.items() if count == most and name}
            if tied:
                assert names[file] in tied
                wanted[file] = names[file]
    return wanted


class World:
    """Films that come and go, on a server that makes mistakes, for an owner who picks profiles.

    Some servers always miscount, find the ids of some films late, or list a file under two films."""

    def __init__(self, sessions: Sessions, seed: int, order: int) -> None:
        self.sessions = sessions
        self.chance = random.Random(seed)
        self.shuffler = random.Random(order)
        self.server = Server()
        self.items: list[Item] = []
        self.mixed = False
        """Whether an item's ids ever changed without contradicting the ones before. Then its unlisted files
        stay, and one of them may be of another film."""
        for n in range(self.chance.randint(2, 4)):
            ids = {"imdb": f"tt{n}", "tmdb": str(n), "tvdb": str(n)}
            true = {kind: ids[kind] for kind in self.chance.sample(sorted(ids), self.chance.randint(1, 3))}
            for version in range(self.chance.choice([1, 1, 2])):
                name = f"f{n}v{version}"
                self.items.append(Item(name, f"f{n}", true, name, dict(true), f"f{n}", last_given=true))
        for item in self.items:
            item.listed = item.on_disk = self.chance.random() < 0.8
            if self.chance.random() < 0.2:
                item.given = {}
        self.server.missed = self.chance.choice([0, 0, 1])
        with sessions.begin() as db:
            for model in (Event, MediaFileTitle, TitleKey, MediaFile, MediaTitle, Profile):
                db.execute(delete(model))
        add_files(sessions, *(f"{item.name}.mkv" for item in self.items))

    def come_and_go(self) -> None:
        item = self.chance.choice(self.items)
        match self.chance.choice(["server", "disk", "both", "back", "added again"]):
            case "server":
                item.listed = not item.listed
            case "disk":
                item.on_disk = not item.on_disk
            case "both":
                item.listed = item.on_disk = not item.listed
            case "back":
                item.listed = item.on_disk = True
            case "added again":
                item.added_again = True

    def restore(self) -> None:
        for item in self.items:
            item.listed = item.on_disk = True

    def correct(self) -> None:
        for item in self.items:
            item.correct()
            item.also = None

    def mistake(self) -> None:
        item, other = self.chance.sample(self.items, 2)
        kind = self.chance.choice(["imdb", "tmdb", "tvdb"])
        match self.chance.choice(["add", "remove", "remove all", "swap", "swap", "take for", "two films"]):
            case "add":
                if kind in other.true:
                    item.given[kind] = other.true[kind]
            case "remove":
                item.given.pop(kind, None)
            case "remove all":
                item.given = {}
            case "two films":
                item.also = other if other.film != item.film and not item.also else None
            case "swap":
                item.given, other.given = other.given, item.given
                item.given_name, other.given_name = other.given_name, item.given_name
            case "take for":
                item.given, item.given_name = dict(other.true), other.film

    def items_of_others(self, item: Item) -> list[Item]:
        return [other for other in self.items if other.film != item.film]

    def is_right(self, item: Item) -> bool:
        """Also about the other versions, and without another film that carries its ids."""
        for other in self.items:
            if other.listed and other.film == item.film and not other.right:
                return False
            if other.listed and other.film != item.film and other.given.items() & item.true.items():
                return False
        return item.listed and item.on_disk

    def read(self) -> None:
        for item in self.items:
            away(self.sessions, item.name, gone=not item.on_disk)
            if item.added_again and item.listed and item.right:
                item.ref, item.added_again = f"{item.ref}+", False
                if self.chance.random() < 0.3:
                    item.given = {}
        listed = [item for item in self.items if item.listed]
        for item in listed:
            self.mixed |= item.given != item.last_given and not contradict(item.last_given, item.given)
            item.last_given = dict(item.given)
            if item.on_disk:
                item.last_right = item.right and not item.also
        self.shuffler.shuffle(listed)
        self.server.found = [
            (title(film.ref, film.given_name, film.given), f"{item.name}.mkv")
            for item in listed
            for film in (item, item.second)
            if film
        ]
        if listed:
            before, pinned, ids = all_titles(self.sessions), pins(self.sessions), title_ids(self.sessions)
            read(self.sessions, self.server)
            self.check_files(before)
            now = pins(self.sessions)
            after, ids_now = all_titles(self.sessions), title_ids(self.sessions)
            referenced = found_by_reference(self.sessions, self.server)
            assert now == expected_pins(before, pinned, after, now, ids, ids_now, referenced)

    def check_files(self, before: Mapping[str, Collection[int]]) -> None:
        found = all_titles(self.sessions)
        right = [item for item in self.items if self.is_right(item)]
        right = [item for item in right if not item.second or self.is_right(item.second)]
        for item in right:
            names, here = set(found[item.name].values()), set(found[item.name])
            if names != item.films:
                # It keeps a title that a server which miscounts may only have left out.
                assert self.server.missed
                assert names > item.films
                assert here == set(before[item.name])
                continue
            for other in right:
                there = set(found[other.name])
                if set(found[other.name].values()) == other.films:
                    assert bool(here & there) == bool(item.films & other.films)
            for other in self.items_of_others(item):
                if not self.mixed and not other.listed and other.last_right and other.film not in item.films:
                    assert here.isdisjoint(found.get(other.name, ()))

    def maybe_pin(self) -> None:
        found = sorted(set().union(*all_titles(self.sessions).values()))
        if found and self.chance.random() < 0.5:
            name = self.chance.choice([None, str(self.chance.random())])
            pin(self.sessions, self.chance.choice(found), name)

    def end(self) -> object:
        self.correct()
        self.restore()
        self.read()
        before = stored(self.sessions)
        self.read()
        assert stored(self.sessions) == before
        names = {file: sorted(names.values()) for file, names in all_titles(self.sessions).items()}
        return names, pins(self.sessions)


def many_mistakes(sessions: Sessions, seed: int, order: int) -> object:
    world = World(sessions, seed, order)
    world.read()
    for _ in range(world.chance.randint(2, 6)):
        for _ in range(world.chance.randint(1, 3)):
            world.chance.choice([world.mistake, world.come_and_go])()
        if world.chance.random() < 0.5:
            world.chance.choice([world.correct, world.chance.choice(world.items).correct])()
        world.read()
        world.maybe_pin()
    return world.end()


@dataclass
class Show:
    """What the server says of it at the moment. All of it is true, unless it is taken for another."""

    name: str
    ids: dict[str, str]
    refs: dict[str, str]
    """One in each library that has files of it."""
    files: dict[str, str]
    """The library of each."""
    listed: set[str]
    bare: bool = False
    """The server has found no ids for it yet."""
    corrected: bool = False
    """Whether its ids ever changed. Then a file the server does not list may have lost its title."""
    taken_for: Show | None = None
    """The server gives the name and ids of this one."""
    mistaken: bool = False
    """Whether it was ever taken for another, or another for it."""

    @property
    def given(self) -> Show:
        return self.taken_for or self


class ShowServer(Server):
    def __init__(self) -> None:
        super().__init__()
        self.shows: list[Show] = []
        self.kinds = ["tvdb"]
        self.connected = ["1", "2"]

    def libraries(self) -> list[Library]:
        return [Library(id, "Shows", "series", (f"/data/{id}",)) for id in self.connected]

    def ids(self, show: Show) -> dict[str, str]:
        return {} if show.bare else {kind: show.given.ids[kind] for kind in self.kinds}

    def in_library(self, show: Show, library: str) -> list[str]:
        return sorted(file for file in show.listed if show.files[file] == library)

    def titles(self, library: Library) -> Iterator[Title]:
        for show in self.shows:
            if self.in_library(show, library.id):
                ids = self.ids(show)
                yield make_title(
                    ref=show.refs[library.id],
                    name=show.given.name,
                    year=None,
                    ids=ids,
                    summary=None,
                    poster=None,
                    background=None,
                )

    def entries(self, library: Library) -> Iterator[Entry]:
        self.before_the_end()
        for show in self.shows:
            for file in self.in_library(show, library.id):
                number = int(file.partition("e")[2])
                yield Entry(f"/data/{library.id}/{file}.mkv", show.refs[library.id], 1, number, None)


def add_show_roots(sessions: Sessions, tmp_path: Path) -> None:
    for library in "12":
        add_root(
            *(sessions, tmp_path / library),
            kind=MediaKind.SERIES,
            library_id=library,
            server_folder=f"/data/{library}",
        )


def add_show_files(db: Session, files: dict[str, str]) -> None:
    roots = dict(db.execute(select(Root.library_id, Root.id)).all())
    rows = [
        {"root_id": roots[library], "raw_path": f"{file}.mkv".encode(), "path": f"{file}.mkv", "size": 1}
        for file, library in files.items()
    ]
    db.execute(insert(MediaFile), [row | {"mtime_ns": 1} for row in rows])


class Shows:
    """Shows of several files in two roots. The server is replaced, corrects ids and lists only a part."""

    def __init__(self, sessions: Sessions, seed: int, order: int) -> None:
        self.sessions = sessions
        self.chance = random.Random(seed)
        self.shuffler = random.Random(order)
        self.server = ShowServer()
        self.last_in: dict[str, tuple[Show, str]] = {}
        """The show of each file when it was last listed, and the name the server gave it then."""
        self.unproven: set[str] = set()
        """Files that may follow a show to a wrong name: without earlier ids nothing contradicts it, and of a
        library that was not read nobody knows what it says."""
        self.next_id = 100
        self.last_ref = 0
        self.elsewhere = False
        """Whether the folder of the second root is none that the server lists."""
        self.folder_changes = ""
        """The library whose root the owner changes while the server is read."""
        with sessions.begin() as db:
            for model in (Event, MediaFileTitle, TitleKey, MediaFile, MediaTitle, Profile):
                db.execute(delete(model))
            for n in range(self.chance.randint(2, 3)):
                files = {f"s{n}e{k}": self.chance.choice("112") for k in range(self.chance.randint(2, 5))}
                show = Show(f"s{n}", {}, {}, files, set(files))
                self.server.shows.append(show)
                self.new_ids(show)
                show.corrected, show.bare = False, self.chance.random() < 0.2
                add_show_files(db, files)
        self.server.missed = self.chance.choice([0, 0, 1])
        for library in "12":
            self.map_root(library, f"/data/{library}")
        self.new_refs()

    def new_ids(self, show: Show) -> None:
        self.next_id += 1
        show.ids = {"tvdb": str(self.next_id), "tmdb": str(self.next_id), "imdb": f"tt{self.next_id}"}
        show.corrected = True

    def new_refs(self) -> None:
        """All different from any before."""
        self.last_ref += 10
        refs = iter(self.chance.sample(range(self.last_ref - 9, self.last_ref + 1), 6))
        for show in sorted(self.server.shows, key=lambda show: show.name):
            show.refs = {library: str(next(refs)) for library in "12"}

    def list_a_part(self, show: Show) -> None:
        show.listed = set(self.chance.sample(sorted(show.files), self.chance.randint(1, len(show.files))))

    def is_compared(self, file: str) -> bool:
        library = next(show.files[file] for show in self.server.shows if file in show.files)
        skipped = {self.folder_changes, "2" if self.elsewhere else ""}
        has_some = any(self.server.in_library(show, library) for show in self.server.shows)
        return has_some and library in self.server.connected and library not in skipped

    def change(self) -> None:
        shows = sorted(self.server.shows, key=lambda show: show.name)
        show = self.chance.choice(shows)
        self.folder_changes = ""
        kinds = [
            "part",
            "part",
            "all",
            "refs",
            "server",
            "rebuilt",
            "bare",
            "ids",
            "away",
            "stray",
            "taken for",
        ]
        match self.chance.choice(kinds):
            case "part":
                self.list_a_part(show)
            case "all":
                show.listed, show.bare = set(show.files), False
            case "refs":
                if self.chance.random() < 0.5:
                    self.stray(show)
                self.new_refs()
            case "server":
                self.server.kinds = ["tmdb", "imdb"] if self.server.kinds == ["tvdb"] else ["tvdb"]
                self.server.id += "+"
                self.new_refs()
            case "rebuilt":
                self.new_ids(show)
                self.list_a_part(show)
                self.new_refs()
            case "bare":
                show.bare = not show.bare and show.given is show
            case "ids":
                self.new_ids(show)
                self.folder_changes = self.chance.choice(["", "", "1", "2"])
            case "away":
                self.server.connected = self.chance.choice([["1"], ["1", "2"]])
                self.elsewhere = self.chance.random() < 0.3
                self.map_root("2", "/elsewhere" if self.elsewhere else "/data/2")
            case "stray":
                self.stray(show)
            case "taken for":
                other = self.chance.choice([other for other in shows if other is not show])
                show.taken_for = other if not show.taken_for and not other.taken_for else None
                for one in shows:
                    if one.taken_for is show:
                        one.taken_for = None
                show.bare = False
                show.corrected = other.corrected = show.mistaken = other.mistaken = True

    def stray(self, show: Show) -> None:
        """The server has sorted a file into another show of the same library."""
        shows = sorted(self.server.shows, key=lambda show: show.name)
        other = self.chance.choice([other for other in shows if other is not show])
        file = self.chance.choice(sorted(show.files))
        if len(show.files) > 1 and show.files[file] in other.files.values():
            other.files[file] = show.files.pop(file)
            show.listed.discard(file)
            other.listed.add(file)
            show.listed = show.listed or set(show.files)

    def read(self) -> None:
        self.shuffler.shuffle(self.server.shows)
        if self.folder_changes:
            self.server.before_the_end = lambda: self.map_root(self.folder_changes, "/changed")
        before, pinned, ids = all_titles(self.sessions), pins(self.sessions), title_ids(self.sessions)
        connect_to(self.sessions, self.server.id)
        read_catalog(self.sessions, self.server, stop=never)
        self.server.before_the_end = lambda: None
        self.check_files()
        now = pins(self.sessions)
        after, ids_now = all_titles(self.sessions), title_ids(self.sessions)
        referenced = found_by_reference(self.sessions, self.server)
        assert now == expected_pins(before, pinned, after, now, ids, ids_now, referenced)
        if self.folder_changes:
            elsewhere = self.folder_changes == "2" and self.elsewhere
            self.map_root(self.folder_changes, "/elsewhere" if elsewhere else f"/data/{self.folder_changes}")
            self.folder_changes = ""

    def map_root(self, library: str, folder: str) -> None:
        with self.sessions.begin() as db:
            db.execute(update(Root).where(Root.library_id == library).values(server_folder=folder))

    def check_files(self) -> None:
        names = named(self.sessions)
        listed = {file: show for show in self.server.shows for file in show.listed if self.is_compared(file)}
        self.last_in |= {file: (show, show.given.name) for file, show in listed.items()}
        self.unproven -= listed.keys()
        for file, (show, name) in self.last_in.items():
            if not self.server.ids(show) or not self.is_compared(file):
                self.unproven.add(file)
            if file in listed or not show.corrected:
                assert names[file] == name
            elif not (show.mistaken and file in self.unproven):
                assert names.get(file, name) in {name, show.name}

    def maybe_pin(self) -> None:
        found = sorted(set().union(*all_titles(self.sessions).values()))
        if found and self.chance.random() < 0.5:
            name = self.chance.choice([None, str(self.chance.random())])
            pin(self.sessions, self.chance.choice(found), name)

    def restore(self) -> None:
        self.server.connected, self.elsewhere = ["1", "2"], False
        self.map_root("2", "/data/2")
        for show in self.server.shows:
            show.listed, show.bare, show.taken_for = set(show.files), False, None


def contradict(some: dict[str, str], others: dict[str, str]) -> bool:
    return not some.items() & others.items() and bool(some.keys() & others.keys())


def changing_shows(sessions: Sessions, seed: int, order: int) -> object:
    """Every file must have the name that the server last gave it."""
    world = Shows(sessions, seed, order)
    world.read()
    for _ in range(world.chance.randint(3, 10)):
        world.maybe_pin()
        world.change()
        world.read()
    world.restore()
    world.read()
    before = stored(sessions)
    world.read()
    assert stored(sessions) == before
    assert len(set(titles(sessions).values())) == len(world.server.shows)
    return named(sessions), pins(sessions)


def show_library(sessions: Sessions, tmp_path: Path) -> tuple[Shows, Show, Show]:
    """A pinned show of 20 files, the last five in the second root, and another show."""
    add_show_roots(sessions, tmp_path)
    world = Shows(sessions, 0, 0)
    files = {f"s0e{n}": "1" if n < 15 else "2" for n in range(20)}
    show = Show("Show", {"tvdb": "1", "tmdb": "1", "imdb": "tt1"}, {"1": "50", "2": "51"}, files, set(files))
    others = {"s1e0": "1", "s1e1": "2"}
    other = Show(
        "Other", {"tvdb": "2", "tmdb": "2", "imdb": "tt2"}, {"1": "60", "2": "61"}, others, set(others)
    )
    world.server.shows = [show, other]
    with sessions.begin() as db:
        db.execute(delete(MediaFile))
        add_show_files(db, files | others)
    read_catalog(sessions, world.server, stop=never)
    pin(sessions, titles(sessions)["s0e0"], "pinned")
    return world, show, other


@pytest.mark.parametrize("listed", [0, 4, 19])
def test_one_file_does_not_take_the_title_of_a_show(sessions: Sessions, tmp_path: Path, listed: int) -> None:
    """The server was set up again and has sorted one episode into another show."""
    world, show, other = show_library(sessions, tmp_path)
    before = titles(sessions)
    del show.files["s0e0"]
    show.listed = set(sorted(show.files)[:listed])
    other.files["s0e0"] = "1"
    other.listed.add("s0e0")
    show.refs, other.refs = {"1": "80", "2": "81"}, {"1": "7", "2": "8"}
    read_catalog(sessions, world.server, stop=never)
    after = titles(sessions)
    assert {file: after[file] for file in show.files} == {file: before[file] for file in show.files}
    assert after["s0e0"] == before["s1e0"]
    assert named(sessions)["s0e1"] == "Show"


@pytest.mark.parametrize("ids", ["of another kind", "missing for the other show"])
def test_title_of_a_show_goes_to_its_id_and_then_to_most_files(
    sessions: Sessions, tmp_path: Path, ids: str
) -> None:
    """The other show also has files of it, a lower reference, and no id that contradicts."""
    world, show, other = show_library(sessions, tmp_path)
    before = titles(sessions)["s0e0"]
    if ids == "of another kind":
        world.server.kinds = ["tmdb", "imdb"]
        strays = ["s0e0"]
    else:
        other.bare = True
        strays = ["s0e0", "s0e1", "s0e2"]
        show.listed = {"s0e5"}
    for file in strays:
        other.files[file] = show.files.pop(file)
        show.listed.discard(file)
        other.listed.add(file)
    show.refs, other.refs = {"1": "80", "2": "81"}, {"1": "7", "2": "8"}
    read_catalog(sessions, world.server, stop=never)
    assert titles(sessions)["s0e5"] == before
    assert titles(sessions)["s0e0"] != before


def rebuild(world: Shows, show: Show, *listed: str) -> None:
    show.ids = {"tvdb": "9", "tmdb": "9", "imdb": "tt9"}
    show.listed = set(listed)
    world.new_refs()


@pytest.mark.parametrize("ids", ["corrected", "same"])
def test_server_set_up_again_lists_a_show_little_by_little(
    sessions: Sessions, tmp_path: Path, ids: str
) -> None:
    world, show, _ = show_library(sessions, tmp_path)
    with sessions.begin() as db:
        add_show_files(db, {"s0e20": "1"})
    show.files["s0e20"] = "1"
    order = sorted(show.files, key=lambda file: int(file[3:]))
    wanted = pins(sessions) | {"s0e20": "pinned"}
    if ids == "corrected":
        rebuild(world, show)
    else:
        world.new_refs()
    for listed in (2, 14, 19, 21, 21):
        show.listed = set(order[:listed])
        read_catalog(sessions, world.server, stop=never)
        known = named(sessions)
        assert {known[file] for file in show.files if file in known} == {"Show"}
        assert {**pins(sessions), "s0e20": "pinned"} == wanted
    assert pins(sessions) == wanted
    assert len({titles(sessions)[file] for file in show.files}) == 1


@pytest.mark.parametrize("change", ["other", None])
def test_fix_match_and_back_with_another_profile_picked_between(
    sessions: Sessions, tmp_path: Path, change: str | None
) -> None:
    server = library(sessions, tmp_path, "a", "b")
    good: tuple[Film, Film] = ("a", {"imdb": "tt1"}), ("b", {"imdb": "tt2"})
    read(sessions, server, *good)
    pin(sessions, titles(sessions)["a"], "a")
    joined = title("b", "b", {"imdb": "tt2"})
    server.found = [(joined, "a.mkv"), (joined, "b.mkv")]
    read(sessions, server)
    assert pins(sessions) == {"a": "a", "b": None}
    pin(sessions, titles(sessions)["a"], change)
    for _ in range(2):
        read(sessions, server, *good)
        assert named(sessions) == {"a": "a", "b": "b"}
        assert pins(sessions) == {"a": change, "b": change}


def test_another_server_with_contradicting_ids_and_back(sessions: Sessions, tmp_path: Path) -> None:
    server = library(sessions, tmp_path, "a", "b")
    first: tuple[Film, Film] = ("a", {"imdb": "tt1"}), ("b", {"imdb": "tt2"})
    read(sessions, server, *first)
    pin(sessions, titles(sessions)["a"], "a")
    server.id = "two"
    connect_to(sessions, "two")
    server.found = [(title("1", "b", {"imdb": "tt8"}), "b.mkv"), (title("2", "a", {"imdb": "tt9"}), "a.mkv")]
    read(sessions, server)
    assert (named(sessions), pins(sessions)) == ({"a": "a", "b": "b"}, {"a": "a", "b": None})
    pin(sessions, titles(sessions)["a"], None)
    pin(sessions, titles(sessions)["b"], "newer")
    server.id = "server-1"
    connect_to(sessions, "server-1")
    for _ in range(2):
        read(sessions, server, *first)
        assert (named(sessions), pins(sessions)) == ({"a": "a", "b": "b"}, {"a": None, "b": "newer"})


def pick(sessions: Sessions, name: str, *files: str) -> None:
    with sessions.begin() as db:
        profile = Profile(name=name)
        db.add(profile)
        db.flush()
        paths = [f"{file}.mkv" for file in files]
        picked = update(MediaFile).where(MediaFile.path.in_(paths))
        db.execute(picked.values(pinned_profile_id=profile.id))


@pytest.mark.parametrize(
    ("first", "second", "wanted"),
    [("1234", "", "first"), ("123", "", "first"), ("12", "", "first"), ("1", "", None), ("1", "23", "second"),
     ("12", "34", "first"), ("1", "2", None), ("", "", None)],
    ids=["all", "most", "tie with none", "few", "mixed", "tie of two", "none has most", "none"],
)  # fmt: skip
def test_new_files_get_the_profile_most_others_have(
    sessions: Sessions, tmp_path: Path, first: str, second: str, wanted: str | None
) -> None:
    """More new ones at once than there were, and one of the others is missing."""
    names = [str(n) for n in range(1, 11)]
    server = library(sessions, tmp_path, *names)
    film = title("film", "Film", {"imdb": "tt1"})
    server.found = [(film, f"{name}.mkv") for name in names[:4]]
    read(sessions, server)
    pick(sessions, "first", *first)
    pick(sessions, "second", *second)
    away(sessions, "1", gone=True)
    before = {name: profile for name, profile in pins(sessions).items() if name in names[:4]}
    server.found = [(film, f"{name}.mkv") for name in names[1:]]
    for _ in range(2):
        read(sessions, server)
        assert pins(sessions) == before | dict.fromkeys(names[4:], wanted)


@pytest.mark.parametrize("new_ref", [False, True])
def test_upgraded_film_with_another_name_gets_the_profile_of_the_missing_file(
    sessions: Sessions, tmp_path: Path, new_ref: bool
) -> None:
    server = library(sessions, tmp_path, "a", "better", "other")
    other: Film = "other", {"imdb": "tt2"}
    read(sessions, server, ("a", {"imdb": "tt1"}), other)
    pin(sessions, titles(sessions)["a"], "a")
    away(sessions, "a", gone=True)
    read(sessions, server, other)
    server.found.append((title("9" if new_ref else "a", "New name", {"imdb": "tt1"}), "better.mkv"))
    read(sessions, server)
    assert pins(sessions) == {"a": "a", "better": "a", "other": None}


@pytest.mark.parametrize("own", ["b", None])
def test_version_first_listed_without_ids_gets_the_picked_profile(
    sessions: Sessions, tmp_path: Path, own: str | None
) -> None:
    server = library(sessions, tmp_path, "a", "b")
    a: Film = "a", {"imdb": "tt1"}
    read(sessions, server, a)
    pick(sessions, "a", "a")
    read(sessions, server, a, ("b", {}))
    assert pins(sessions) == {"a": "a", "b": None}
    if own:
        pick(sessions, own, "b")
    for _ in range(2):
        read(sessions, server, a, ("b", {"imdb": "tt1"}))
        assert named(sessions) == {"a": "a", "b": "a"}
        assert pins(sessions) == {"a": "a", "b": own or "a"}


@pytest.mark.parametrize("older", ["w", "y"])
@pytest.mark.parametrize("picked", ["w", "y"])
@pytest.mark.parametrize("wrong", [{"imdb": "tt8"}, {}], ids=["wrong ids", "no ids"])
def test_fix_match_to_a_film_that_is_there(
    sessions: Sessions, tmp_path: Path, older: str, picked: str, wrong: dict[str, str]
) -> None:
    """y was always right, so it never gets a profile picked for the film that w was taken for."""
    server = library(sessions, tmp_path, "w", "y")
    films = {"w": wrong, "y": {"imdb": "tt1"}}
    read(sessions, server, (older, films[older]))
    read(sessions, server, *films.items())
    before = titles(sessions)
    pick(sessions, "picked", picked)
    wanted = {"w": "picked", "y": "picked" if picked == "y" else None}
    for _ in range(2):
        read(sessions, server, ("w", films["y"]), ("y", films["y"]))
        assert titles(sessions) == dict.fromkeys("wy", before["y"])
        assert pins(sessions) == wanted
    for _ in range(2):
        read(sessions, server, *films.items())
        assert named(sessions) == {"w": "w", "y": "y"}
        assert pins(sessions) == wanted


def test_episode_sorted_into_the_wrong_show_first(sessions: Sessions, tmp_path: Path) -> None:
    world, show, other = show_library(sessions, tmp_path)
    with sessions.begin() as db:
        add_show_files(db, {"s0e20": "1"})
    other.files["s0e20"] = "1"
    other.listed.add("s0e20")
    read_catalog(sessions, world.server, stop=never)
    assert pins(sessions)["s0e20"] is None
    other.listed.discard("s0e20")
    show.files["s0e20"] = "1"
    show.listed.add("s0e20")
    read_catalog(sessions, world.server, stop=never)
    assert pins(sessions)["s0e20"] == "pinned"


@pytest.mark.parametrize(
    ("both", "first", "second", "picked", "wanted"),
    [("x", "", "bc", "x", None), ("", "a", "bc", "a", None), ("", "a", "b", "a", "picked")],
    ids=["a file of both counts once", "files of a title without a pick count", "tie"],
)
def test_file_that_joins_two_titles(
    sessions: Sessions, tmp_path: Path, both: str, first: str, second: str, picked: str, wanted: str | None
) -> None:
    """Each letter is a file."""
    server = library(sessions, tmp_path, *"abcxn")
    one, two = title("1", "One", {"imdb": "tt1"}), title("2", "Two", {"imdb": "tt2"})
    server.found = [(one, f"{file}.mkv") for file in both + first]
    server.found += [(two, f"{file}.mkv") for file in both + second]
    read(sessions, server)
    pick(sessions, "picked", *picked)
    server.found += [(one, "n.mkv"), (two, "n.mkv")]
    read(sessions, server)
    assert pins(sessions)["n"] == wanted


def test_files_that_join_in_the_same_reading_do_not_vote(sessions: Sessions, tmp_path: Path) -> None:
    server = library(sessions, tmp_path, "a", "b", "c", "d")
    same = {"imdb": "tt1"}
    read(sessions, server, ("a", same))
    pick(sessions, "a", "a")
    pick(sessions, "b", "b", "c")
    read(sessions, server, *((name, same) for name in "abcd"))
    assert pins(sessions) == {"a": "a", "b": "b", "c": "b", "d": "a"}


@pytest.mark.parametrize("missed", [0, 1])
def test_upgraded_film_first_listed_without_ids(sessions: Sessions, tmp_path: Path, missed: int) -> None:
    server = library(sessions, tmp_path, "old", "new")
    server.missed = missed
    read(sessions, server, ("old", {"imdb": "tt1"}))
    first = titles(sessions)["old"]
    pick(sessions, "picked", "old")
    note(sessions, first, "about the film")
    away(sessions, "old", gone=True)
    read(sessions, server, ("new", {}))
    assert titles(sessions)["new"] != first
    assert pins(sessions)["new"] is None
    for _ in range(2):
        read(sessions, server, ("new", {"imdb": "tt1"}))
        assert titles(sessions) == {"old": first, "new": first}
        assert pins(sessions) == {"old": "picked", "new": "picked"}
        assert "about the film" in history(sessions, first)
        state = stored(sessions)
    read(sessions, server)
    assert stored(sessions) == state


def test_new_file_with_a_profile_of_its_own_keeps_it(sessions: Sessions, tmp_path: Path) -> None:
    server = library(sessions, tmp_path, "a", "b")
    same = {"imdb": "tt1"}
    read(sessions, server, ("a", same))
    pick(sessions, "a", "a")
    pick(sessions, "b", "b")
    read(sessions, server, ("a", same), ("b", same))
    assert pins(sessions) == {"a": "a", "b": "b"}


@pytest.mark.parametrize("later", ["same read", "after all moved", "before all are listed"])
@pytest.mark.parametrize("listed", [2, 20])
def test_show_that_really_has_the_old_id_does_not_get_the_pin(
    sessions: Sessions, tmp_path: Path, later: str, listed: int
) -> None:
    world, show, _ = show_library(sessions, tmp_path)
    right = Show("Right", dict(show.ids), {}, {"s2e0": "1"}, {"s2e0"})
    with sessions.begin() as db:
        add_show_files(db, right.files)
    some = sorted(show.files)[:listed]
    steps = {
        "same read": [some, None, list(show.files)],
        "after all moved": [some, list(show.files), None],
        "before all are listed": [some, None, some, list(show.files)],
    }[later]
    if later == "same read":
        world.server.shows.append(right)
    rebuild(world, show, *some)
    world.new_refs()
    for step in steps:
        if step is None and right not in world.server.shows:
            right.refs = {"1": "90", "2": "91"}
            world.server.shows.append(right)
        elif step is not None:
            show.listed = set(step)
        read_catalog(sessions, world.server, stop=never)
        if right in world.server.shows:
            assert named(sessions)["s2e0"] == "Right"
            assert pins(sessions)["s2e0"] is None
        assert {named(sessions)[file] for file in show.files} == {"Show"}
    assert {pins(sessions)[file] for file in show.files} == {"pinned"}


@pytest.mark.parametrize("later", ["same read", "b first", "a first"])
def test_corrected_id_under_a_new_reference(sessions: Sessions, tmp_path: Path, later: str) -> None:
    server = library(sessions, tmp_path, "a", "b")
    wrong, right = {"imdb": "tt2", "tmdb": "2"}, {"imdb": "tt1", "tmdb": "1"}
    read(sessions, server, ("a", wrong))
    pick(sessions, "a", "a")
    if later == "b first":
        read(sessions, server, ("a", wrong), ("b", wrong))
    corrected = title("9", "a", right), "a.mkv"
    if later == "a first":
        server.found = [corrected]
        read(sessions, server)
        assert named(sessions) == {"a": "a"}
    server.found = [corrected, (title("b", "b", wrong), "b.mkv")]
    for _ in range(2):
        read(sessions, server)
        assert named(sessions) == {"a": "a", "b": "b"}
        # Together with a it was a new version of the same film.
        assert pins(sessions) == {"a": "a", "b": "a" if later == "b first" else None}


@pytest.mark.parametrize("beside", ["another id each", "nothing"])
@pytest.mark.parametrize("new_refs", [False, True])
def test_twenty_thousand_titles_with_one_id(beside: str, new_refs: bool) -> None:
    offers: list[Offer] = []
    known: list[Known] = []
    for n in range(20_000):
        ids = {"imdb": "tt1"} | ({"tmdb": str(n)} if beside == "another id each" else {})
        ref = f"server:one:{n}"
        offers.append(Offer(ref, MediaKind.MOVIE, title(str(n), f"f{n}", ids), ids, {n}))
        refs = set() if new_refs else {ref}
        known.append(Known(n, MediaKind.MOVIE, f"f{n}", None, ids, refs=refs, files={n}))
    start = time.process_time()
    groups = resolve(offers, known, certain=True, prefix="server:one:")
    # Takes 2 s. When every title is compared with every other it is 45 s.
    assert time.process_time() - start < 20
    assert len(groups) == (1 if beside == "nothing" else len(offers))


def test_id_of_many_different_films_joins_nothing(sessions: Sessions, tmp_path: Path) -> None:
    names = [f"f{n}" for n in range(8)]
    server = library(sessions, tmp_path, *names, "only")
    films: list[Film] = [(name, {"imdb": "tt1", "tmdb": name[1:]}) for name in names]
    read(sessions, server, *films, ("only", {"imdb": "tt1"}))
    assert len(set(titles(sessions).values())) == 9
    read(sessions, server, *films[:2], ("only", {"imdb": "tt1"}))
    found = titles(sessions)
    assert found["only"] == found["f0"]
    assert len(set(found.values())) == 8


def test_film_added_again_with_a_corrected_id(sessions: Sessions, tmp_path: Path) -> None:
    server = library(sessions, tmp_path, "a")
    read(sessions, server, ("a", {"imdb": "tt1"}))
    pin(sessions, titles(sessions)["a"], "a")
    server.found = [(title("9", "a", {"imdb": "tt2"}), "a.mkv")]
    read(sessions, server)
    assert pins(sessions) == {"a": "a"}


def test_item_without_ids_that_has_one_file_of_a_title(sessions: Sessions, tmp_path: Path) -> None:
    server = library(sessions, tmp_path, "x", "y", "z")
    a = title("a", "a", {"imdb": "tt1"})
    server.found = [(a, f"{name}.mkv") for name in "xyz"]
    read(sessions, server)
    server.found = [(title("9", "b", {}), "x.mkv")]
    read(sessions, server)
    assert named(sessions) == {"x": "b", "y": "a", "z": "a"}


def test_item_without_ids_gives_its_name_when_the_list_is_not_complete(
    sessions: Sessions, tmp_path: Path
) -> None:
    server = library(sessions, tmp_path, "x")
    server.found = [(title("a", "a", {"imdb": "tt1"}), "x.mkv")]
    read(sessions, server)
    server.missed = 1
    server.found = [(title("9", "b", {}), "x.mkv")]
    read(sessions, server)
    assert named(sessions) == {"x": "b"}


@pytest.mark.parametrize("change", ["no ids", "other kinds"])
def test_ids_that_are_absent_or_of_other_kinds_release_nothing(
    sessions: Sessions, tmp_path: Path, change: str
) -> None:
    world, show, _ = show_library(sessions, tmp_path)
    before = titles(sessions)
    show.listed = {"s0e0"}
    show.bare = change == "no ids"
    if change == "other kinds":
        world.server.id = "two"
        connect_to(sessions, "two")
        world.server.kinds = ["tmdb", "imdb"]
    read_catalog(sessions, world.server, stop=never)
    assert set(titles(sessions)) == set(before)
    assert {named(sessions)[file] for file in show.files} == {"Show"}
    assert pins(sessions)["s0e19"] == "pinned"


@pytest.mark.parametrize("why", ["not on this server", "folder not listed", "folder changed meanwhile"])
def test_files_of_a_root_that_was_not_compared_are_not_released(
    sessions: Sessions, tmp_path: Path, why: str
) -> None:
    world, show, _ = show_library(sessions, tmp_path)
    show.ids["tvdb"] = "9"
    show.listed = {"s0e0"}
    if why == "folder changed meanwhile":
        world.server.before_the_end = lambda: world.map_root("2", "/changed")
    elif why == "not on this server":
        world.server.connected = ["1"]
    elif why == "folder not listed":
        world.map_root("2", "/elsewhere")
    read_catalog(sessions, world.server, stop=never)
    second = {file for file, library in show.files.items() if library == "2"}
    assert set(titles(sessions)) & set(show.files) == second | {"s0e0"}


def test_stored_ids_wait_for_a_library_that_is_not_on_the_server(sessions: Sessions, tmp_path: Path) -> None:
    world, show, _ = show_library(sessions, tmp_path)
    show.bare = True
    world.server.connected = ["1"]
    read_catalog(sessions, world.server, stop=never)
    with sessions() as db:
        assert db.get_one(MediaTitle, titles(sessions)["s0e0"]).tvdb_id == "1"


@pytest.mark.parametrize("play", [many_mistakes, changing_shows])
@pytest.mark.parametrize("block", range(5))
def test_random_worlds(
    sessions: Sessions, tmp_path: Path, block: int, play: Callable[[Sessions, int, int], object]
) -> None:
    if play is changing_shows:
        add_show_roots(sessions, tmp_path)
    else:
        add_root(sessions, tmp_path / "films")
    for seed in range(block * 40, block * 40 + 40):
        try:
            assert play(sessions, seed, 1) == play(sessions, seed, 2)
        except AssertionError as error:
            raise AssertionError(f"world {seed}: {error}") from error
