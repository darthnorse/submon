"""Which film a file and a pinned profile belong to, over several readings."""

import random
import threading
import time
from collections import defaultdict
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import delete, insert, select, text, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from library_db import add_root, opened
from submon.db.engine import open_database
from submon.db.models import (
    Actor,
    Event,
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
from submon.servers.base import Entry, Library, ServerInfo, Title, make_title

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
        self.id = "one"
        self.before_the_end: Callable[[], None] = lambda: None

    def give(self, *films: Film) -> None:
        self.found = [(title(ref, ref, ids), f"{ref}.mkv") for ref, ids in films]

    def check(self) -> ServerInfo:
        return ServerInfo("Test", self.id)

    def libraries(self) -> list[Library]:
        return [Library("1", "Films", "movie", ("/data/films",))]

    def mixed_libraries(self) -> list[str]:
        return []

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
    return make_title(
        ref=ref, kind="movie", name=name, year=None, ids=ids, summary=None, poster=None, background=None
    )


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


def titles(sessions: Sessions) -> dict[str, int]:
    """The title of each file, without its ending."""
    with sessions() as db:
        rows = db.execute(
            select(MediaFile.path, MediaFileTitle.title_id).join(
                MediaFileTitle, MediaFileTitle.media_file_id == MediaFile.id
            )
        ).all()
        found = {path.removesuffix(".mkv"): id for path, id in rows}
        assert len(found) == len(rows)
        return found


def pin(sessions: Sessions, title_id: int, name: str) -> None:
    with sessions.begin() as db:
        profile = Profile(name=name)
        db.add(profile)
        db.flush()
        db.get_one(MediaTitle, title_id).profile_id = profile.id


def pins(sessions: Sessions) -> dict[str, str | None]:
    """The pinned profile of each file's title."""
    with sessions() as db:
        names = dict(
            db.execute(
                select(MediaTitle.id, Profile.name).outerjoin(Profile, Profile.id == MediaTitle.profile_id)
            ).all()
        )
    return {file: names[id] for file, id in titles(sessions).items()}


def history(sessions: Sessions, title_id: int) -> list[str]:
    with sessions() as db:
        return list(db.scalars(select(Event.kind).where(is_about(title_id)).order_by(Event.id)))


def note(sessions: Sessions, title_id: int, kind: str) -> None:
    with sessions.begin() as db:
        db.add(Event(at=datetime.now(UTC), kind=kind, actor=Actor.OWNER, title_id=title_id))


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


@pytest.mark.parametrize("pinned", ["ab", "a", "b", ""])
def test_titles_joined_by_mistake_part_again(sessions: Sessions, tmp_path: Path, pinned: str) -> None:
    server = library(sessions, tmp_path, "a", "b")
    good: tuple[Film, Film] = ("a", {"imdb": "tt1"}), ("b", OTHER)
    read(sessions, server, *good)
    before = titles(sessions)
    for name in pinned:
        pin(sessions, before[name], name)
    wanted = {name: name if name in pinned else None for name in "ab"}
    for _ in range(2):
        read(sessions, server, ("a", WRONG), ("b", OTHER))
        read(sessions, server)
        assert len(set(titles(sessions).values())) == 1
        kept = "a" if "a" in pinned else "b" if pinned else None
        assert set(pins(sessions).values()) == {kept}
        read(sessions, server, *good)
        assert titles(sessions) == before
        assert pins(sessions) == wanted
        read(sessions, server)
        assert (titles(sessions), pins(sessions)) == (before, wanted)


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


def test_history_and_pins_of_joined_titles(sessions: Sessions, tmp_path: Path) -> None:
    server = library(sessions, tmp_path, "a", "b")
    read(sessions, server, ("a", {"imdb": "tt1"}), ("b", OTHER))
    before = titles(sessions)
    for name, id in before.items():
        pin(sessions, id, f"Pin {name}")
        note(sessions, id, f"about {name}")
    read(sessions, server, ("a", WRONG), ("b", OTHER))
    kept = titles(sessions)["a"]
    [lost] = set(before.values()) - {kept}
    kinds = history(sessions, kept)
    assert {"about a", "about b", "merged"} <= set(kinds)
    with sessions() as db:
        row = db.scalars(select(Event).where(Event.kind == "merged")).one()
        assert (row.title_id, row.reason) == (kept, "pins_differed")
        assert (row.detail["kept"]["profile"], row.detail["merged"]["profile"]) == ("Pin a", "Pin b")
        assert db.get_one(MediaTitle, lost).profile_id is None
    with sessions.begin() as db:
        db.execute(delete(Profile).where(Profile.name == "Pin b"))
    read(sessions, server, ("a", {"imdb": "tt1"}), ("b", OTHER))
    assert pins(sessions) == {"a": "Pin a", "b": None}
    assert "about b" not in history(sessions, before["a"])
    assert {"about b", "separated"} <= set(history(sessions, before["b"]))


@pytest.mark.parametrize("both", [False, True])
def test_pin_set_while_the_server_is_read(sessions: Sessions, tmp_path: Path, both: bool) -> None:
    server = library(sessions, tmp_path, "a", "b")
    read(sessions, server, ("a", {"imdb": "tt1"}), ("b", OTHER))
    before = titles(sessions)
    pin(sessions, before["a"], "early") if both else None
    server.before_the_end = lambda: pin(sessions, before["b"], "late")
    read(sessions, server, ("a", WRONG), ("b", OTHER))
    assert set(pins(sessions).values()) == {"early" if both else "late"}
    server.before_the_end = lambda: None
    read(sessions, server, ("a", {"imdb": "tt1"}), ("b", OTHER))
    assert titles(sessions) == before
    assert pins(sessions) == {"a": "early" if both else None, "b": "late"}


def test_versions_stay_joined_when_the_first_is_deleted(sessions: Sessions, tmp_path: Path) -> None:
    server = library(sessions, tmp_path, "a", "b")
    read(sessions, server, ("a", {"imdb": "tt1"}), ("b", OTHER))
    pin(sessions, titles(sessions)["a"], "a")
    same = {"imdb": "tt1", "tmdb": "2"}
    read(sessions, server, ("a", same), ("b", same))
    away(sessions, "a", gone=True)
    read(sessions, server, ("b", same))
    assert pins(sessions) == {"a": "a", "b": "a"}


@pytest.mark.parametrize("oldest_pinned", [False, True])
def test_merged_title_moves_straight_to_another(
    sessions: Sessions, tmp_path: Path, oldest_pinned: bool
) -> None:
    server = library(sessions, tmp_path, "a", "b", "d")
    d: Film = "d", {"tvdb": "4"}
    good: list[Film] = [("a", {"imdb": "tt1"}), ("b", OTHER), d]
    read(sessions, server, d)
    read(sessions, server, *good)
    before = titles(sessions)
    wanted = {"a": "a", "b": "b", "d": "d" if oldest_pinned else None}
    for name, profile in wanted.items():
        if profile:
            pin(sessions, before[name], profile)
    read(sessions, server, ("a", {"imdb": "tt1"}), ("b", {"imdb": "tt1", "tmdb": "2"}), d)
    assert pins(sessions) == {"a": "a", "b": "a", "d": wanted["d"]}
    read(sessions, server, ("a", {"imdb": "tt1"}), ("b", {"tvdb": "4"}), d)
    kept = "d" if oldest_pinned else "b"
    assert pins(sessions) == {"a": "a", "b": kept, "d": kept}
    with sessions() as db:
        last = db.scalars(select(Event).where(Event.kind == "merged").order_by(Event.id.desc())).first()
        assert last
        assert last.reason == ("pins_differed" if oldest_pinned else "shared_id")
        profiles = {last.detail["kept"]["profile"], last.detail["merged"]["profile"]}
        assert profiles == {"b", wanted["d"]}
    read(sessions, server, *good)
    assert (titles(sessions), pins(sessions)) == (before, wanted)


def test_pin_the_owner_removes_does_not_return(sessions: Sessions, tmp_path: Path) -> None:
    server = library(sessions, tmp_path, "a", "b")
    read(sessions, server, ("a", {"imdb": "tt1"}), ("b", OTHER))
    before = titles(sessions)
    pin(sessions, before["a"], "a")
    pin(sessions, before["b"], "b")
    joined: list[Film] = [("a", {"imdb": "tt1"}), ("b", {"imdb": "tt1", "tmdb": "2"})]
    read(sessions, server, *joined)
    with sessions.begin() as db:
        db.get_one(MediaTitle, before["a"]).profile_id = None
    read(sessions, server, *joined)
    assert pins(sessions) == {"a": None, "b": None}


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
def test_pin_stays_when_a_film_comes_back(sessions: Sessions, tmp_path: Path, gone: bool) -> None:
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
    pin(sessions, titles(sessions)["b"], "b")
    away(sessions, "a", gone=False)
    for _ in range(2):
        read(sessions, server, a, ("b", OTHER), c)
        assert pins(sessions) == {"a": None, "b": "b", "c": None}


@pytest.mark.parametrize("wrong", ["a", "b"])
@pytest.mark.parametrize("gone", [False, True])
def test_pin_stays_when_a_merged_film_comes_back(
    sessions: Sessions, tmp_path: Path, gone: bool, wrong: str
) -> None:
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
    pin(sessions, titles(sessions)["b"], "b")
    away(sessions, "a", gone=False)
    read(sessions, server, a, b)
    assert pins(sessions) == {"a": None, "b": "b"}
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


def test_unlisted_file_of_a_merged_title_does_not_follow_a_correction(
    sessions: Sessions, tmp_path: Path
) -> None:
    """The server was never wrong about b, and its pin waits for it."""
    server = library(sessions, tmp_path, "a", "b")
    a: Film = "a", {"imdb": "tt1"}
    b: Film = "b", {"imdb": "tt2"}
    read(sessions, server, a, b)
    before = titles(sessions)
    pin(sessions, before["a"], "a")
    pin(sessions, before["b"], "b")
    read(sessions, server, ("a", {"imdb": "tt2"}), b)
    read(sessions, server, a)
    assert titles(sessions) == {"a": before["a"]}
    read(sessions, server, a, b)
    assert (titles(sessions), pins(sessions)) == (before, {"a": "a", "b": "b"})


@pytest.mark.parametrize(
    ("ids", "later", "missed"),
    [
        ({}, {"imdb": "tt1"}, 0),
        ({"imdb": "tt1"}, {"imdb": "tt1", "tmdb": "1"}, 0),
        (WRONG, RIGHT, 0),
        ({"imdb": "tt2"}, {"imdb": "tt1"}, 1),
    ],
    ids=["no ids before", "one more id", "one id stays", "not certain"],
)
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
    pin(sessions, first, "a")
    if later == "b first":
        read(sessions, server, ("a", wrong), ("b", other))
    elif later == "a first":
        read(sessions, server, ("a", right))
    films: list[Film] = [("a", right), ("b", other)]
    for order in (films, films[::-1]):
        read(sessions, server, *order)
        assert titles(sessions)["a"] == first
        assert pins(sessions) == {"a": "a", "b": None}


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

    @property
    def right(self) -> bool:
        return (self.given, self.given_name) == (self.true, self.film)

    def correct(self) -> None:
        self.given, self.given_name = dict(self.true), self.film


def stored(sessions: Sessions) -> list[tuple[object, ...]]:
    with sessions() as db:
        found: list[tuple[object, ...]] = []
        for model in (MediaTitle, TitleKey, MediaFileTitle, MediaFile, Event):
            found += [tuple(row) for row in db.execute(select(model.__table__).order_by(model.id))]
        return found


def named(sessions: Sessions) -> dict[str, str]:
    """The name of each file's title."""
    with sessions() as db:
        names = dict(db.execute(select(MediaTitle.id, MediaTitle.name)).all())
    return {file: names[id] for file, id in titles(sessions).items()}


class World:
    """Films that come and go, on a server that makes mistakes, for an owner who pins what is shown right."""

    def __init__(self, sessions: Sessions, seed: int, order: int) -> None:
        self.sessions = sessions
        self.chance = random.Random(seed)
        self.shuffler = random.Random(order)
        self.server = Server()
        self.pinned: dict[str, str] = {}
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

    def mistake(self) -> None:
        item, other = self.chance.sample(self.items, 2)
        kind = self.chance.choice(["imdb", "tmdb", "tvdb"])
        match self.chance.choice(["add", "remove", "swap", "swap", "take for"]):
            case "add":
                if kind in other.true:
                    item.given[kind] = other.true[kind]
            case "remove":
                item.given.pop(kind, None)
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
        listed = [item for item in self.items if item.listed]
        for item in listed:
            self.mixed |= item.given != item.last_given and not contradict(item.last_given, item.given)
            item.last_given = dict(item.given)
            if item.on_disk:
                item.last_right = item.right
        self.shuffler.shuffle(listed)
        self.server.found = [
            (title(item.ref, item.given_name, item.given), f"{item.name}.mkv") for item in listed
        ]
        if listed:
            read(self.sessions, self.server)
            self.check_files()

    def check_files(self) -> None:
        found, names = titles(self.sessions), named(self.sessions)
        right = [item for item in self.items if self.is_right(item)]
        for item in right:
            assert names[item.name] == item.film
            for other in right:
                assert (found[item.name] == found[other.name]) == (item.film == other.film)
            for other in self.items_of_others(item):
                if not self.mixed and not other.listed and other.last_right:
                    assert found.get(other.name) != found[item.name]

    def maybe_pin(self) -> None:
        """Not while a film is in two titles, where the owner could pin both, and only one pin can win."""
        item = self.chance.choice(self.items)
        found = titles(self.sessions)
        rows = {found.get(other.name) for other in self.items if other.film == item.film and other.on_disk}
        if self.is_right(item) and len(rows) == 1 and self.chance.random() < 0.5:
            name = f"{item.film} {self.chance.random()}"
            pin(self.sessions, found[item.name], name)
            self.pinned[item.film] = name

    def check_pins(self) -> None:
        assert pins(self.sessions) == {item.name: self.pinned.get(item.film) for item in self.items}

    def end(self) -> object:
        self.correct()
        self.restore()
        self.read()
        before = stored(self.sessions)
        self.read()
        assert stored(self.sessions) == before
        return named(self.sessions), pins(self.sessions)


def one_mistake_at_a_time(sessions: Sessions, seed: int, order: int) -> object:
    """Every film is there when a mistake is made, and nothing else changes before it is corrected."""
    world = World(sessions, seed, order)
    world.read()
    world.maybe_pin()
    for _ in range(world.chance.randint(1, 3)):
        for step in (world.restore, world.mistake, world.correct, world.come_and_go):
            step()
            world.read()
            world.maybe_pin()
    result = world.end()
    world.check_pins()
    return result


def many_mistakes(sessions: Sessions, seed: int, order: int) -> object:
    """Pins may get lost here, files never."""
    world = World(sessions, seed, order)
    world.read()
    for _ in range(world.chance.randint(2, 6)):
        for _ in range(world.chance.randint(1, 3)):
            world.chance.choice([world.mistake, world.come_and_go])()
        if world.chance.random() < 0.5:
            world.chance.choice(world.items).correct()
        world.read()
        world.maybe_pin()
    return world.end()


@dataclass(eq=False)
class Row:
    """A title SubMon should have."""

    name: str
    ids: dict[str, str]
    pin: str | None = None


@dataclass
class Show:
    """What the server says of it at the moment. All of it is true."""

    name: str
    ids: dict[str, str]
    refs: dict[str, str]
    """One in each library that has files of it."""
    files: dict[str, str]
    """The library of each."""
    listed: set[str]
    bare: bool = False
    """The server has found no ids for it yet."""
    row: Row | None = None
    """The title its references lead to."""
    row_refs: dict[str, str] = field(default_factory=dict)


class ShowServer(Server):
    def __init__(self) -> None:
        super().__init__()
        self.shows: list[Show] = []
        self.kinds = ["tvdb"]
        self.connected = ["1", "2"]

    def libraries(self) -> list[Library]:
        return [Library(id, "Shows", "series", (f"/data/{id}",)) for id in self.connected]

    def ids(self, show: Show) -> dict[str, str]:
        return {} if show.bare else {kind: show.ids[kind] for kind in self.kinds}

    def in_library(self, show: Show, library: str) -> list[str]:
        return sorted(file for file in show.listed if show.files[file] == library)

    def titles(self, library: Library) -> Iterator[Title]:
        for show in self.shows:
            if self.in_library(show, library.id):
                ids = self.ids(show)
                yield make_title(
                    ref=show.refs[library.id],
                    kind="series",
                    name=show.name,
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
        self.known_as: dict[str, Row | None] = {}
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
                add_show_files(db, files)
                self.known_as |= dict.fromkeys(files)
        for library in "12":
            self.map_root(library, f"/data/{library}")
        self.new_refs()

    def new_ids(self, show: Show) -> None:
        self.next_id += 1
        show.ids = {"tvdb": str(self.next_id), "tmdb": str(self.next_id), "imdb": f"tt{self.next_id}"}

    def new_refs(self) -> None:
        """All different from any before."""
        self.last_ref += 10
        refs = iter(self.chance.sample(range(self.last_ref - 9, self.last_ref + 1), 6))
        for show in sorted(self.server.shows, key=lambda show: show.name):
            show.refs = {library: str(next(refs)) for library in "12"}

    def recognizable(self, show: Show) -> bool:
        """Without a known id, only a file tells which show it is."""
        return any(self.known_as[file] is show.row for file in self.compared(show) if show.row)

    def compared(self, show: Show) -> list[str]:
        return [file for file in show.listed if self.is_compared(file)]

    def is_compared(self, file: str) -> bool:
        library = next(show.files[file] for show in self.server.shows if file in show.files)
        skipped = {self.folder_changes, "2" if self.elsewhere else ""}
        return library in self.server.connected and library not in skipped

    def change(self) -> None:
        shows = sorted(self.server.shows, key=lambda show: show.name)
        show = self.chance.choice(shows)
        self.folder_changes = ""
        match self.chance.choice(
            ["part", "part", "all", "refs", "server", "rebuilt", "bare", "ids", "away", "stray"]
        ):
            case "part":
                part = set(self.chance.sample(sorted(show.files), self.chance.randint(1, len(show.files))))
                # With none of the files that are in the new title, its item in another library gets a third.
                show.listed = part if self.settled() else part | show.listed
            case "all":
                show.listed, show.bare = set(show.files), False
            case "refs" if self.settled() and all(self.recognizable(show) for show in shows if show.bare):
                if not any(show.bare for show in shows) and self.chance.random() < 0.5:
                    self.stray(show)
                self.new_refs()
            case "server" if self.settled() and all(self.recognizable(show) for show in shows):
                self.server.kinds = ["tmdb", "imdb"] if self.server.kinds == ["tvdb"] else ["tvdb"]
                self.server.id += "+"
                self.new_refs()
            case "rebuilt" if self.settled() and not any(show.bare for show in shows):
                self.new_ids(show)
                show.listed = set(
                    self.chance.sample(sorted(show.files), self.chance.randint(1, len(show.files)))
                )
                self.new_refs()
            case "bare" if self.recognizable(show) and len(set(show.files.values())) == 1:
                show.bare = not show.bare
            case "ids" if self.settled() and self.recognizable(show):
                self.new_ids(show)
                self.folder_changes = self.chance.choice(["", "", "1", "2"])
            case "away":
                settled = self.settled()
                self.server.connected = ["1"] if settled and self.chance.random() < 0.5 else ["1", "2"]
                self.elsewhere = settled and self.chance.random() < 0.3
                self.map_root("2", "/elsewhere" if self.elsewhere else "/data/2")
            case "stray":
                self.stray(show)

    def settled(self) -> bool:
        """Whether no show is in two titles, of which any could be taken for it when more changes at once."""
        rows = {
            (show.name, id(row)) for file, row in self.known_as.items() if row for show in self.shows_of(file)
        }
        return len(rows) == len({name for name, _ in rows})

    def shows_of(self, file: str) -> list[Show]:
        return [show for show in self.server.shows if file in show.files]

    def stray(self, show: Show) -> None:
        """The server has sorted a file into another show of the same library."""
        shows = sorted(self.server.shows, key=lambda show: show.name)
        other = self.chance.choice([other for other in shows if other is not show])
        file = self.chance.choice(sorted(show.files))
        if len(show.files) > 1 and show.files[file] in other.files.values() and self.recognizable(other):
            other.files[file] = show.files.pop(file)
            show.listed.discard(file)
            other.listed.add(file)
            show.listed = show.listed or set(show.files)

    def read(self) -> None:
        self.shuffler.shuffle(self.server.shows)
        if self.folder_changes:
            self.server.before_the_end = lambda: self.map_root(self.folder_changes, "/changed")
        read_catalog(self.sessions, self.server, stop=never)
        self.server.before_the_end = lambda: None
        self.expect()
        self.check()
        if self.folder_changes:
            elsewhere = self.folder_changes == "2" and self.elsewhere
            self.map_root(self.folder_changes, "/elsewhere" if elsewhere else f"/data/{self.folder_changes}")
            self.folder_changes = ""

    def map_root(self, library: str, folder: str) -> None:
        with self.sessions.begin() as db:
            db.execute(update(Root).where(Root.library_id == library).values(server_folder=folder))

    def expect(self) -> None:
        shows = self.server.shows
        lists = {library for show in shows for library in self.libraries_of(show)}
        if not lists:
            return
        certain = lists == {"1", "2"}
        for show in shows:
            if not self.libraries_of(show):
                continue
            given = self.server.ids(show)
            if not self.compared(show) and not (
                show.row and show.refs == show.row_refs and not contradict(show.row.ids, given)
            ):
                continue
            if show.row is None or (show.refs != show.row_refs and not self.is_found_again(show, given)):
                show.row = Row(show.name, given)
            elif certain and contradict(show.row.ids, given):
                for file, row in self.known_as.items():
                    if row is show.row and self.is_compared(file):
                        self.known_as[file] = None
            show.row_refs = dict(show.refs)
            show.row.ids = given if certain else show.row.ids | given
        went: defaultdict[Row, set[Row]] = defaultdict(set)
        for show in shows:
            for file in self.compared(show):
                old, self.known_as[file] = self.known_as[file], show.row
                if old and show.row and old is not show.row:
                    went[old].add(show.row)
        listed = [show.row for show in shows if self.libraries_of(show) and show.refs == show.row_refs]
        for old, now in went.items():
            if old.pin and len(now) == 1 and old not in [*self.known_as.values(), *listed]:
                [row] = now
                row.pin = row.pin or old.pin

    def is_found_again(self, show: Show, given: dict[str, str]) -> bool:
        assert show.row
        return self.recognizable(show) and not contradict(show.row.ids, given)

    def libraries_of(self, show: Show) -> set[str]:
        return {show.files[file] for file in show.listed} & set(self.server.connected)

    def check(self) -> None:
        known = {file: row for file, row in self.known_as.items() if row}
        assert named(self.sessions) == {file: row.name for file, row in known.items()}
        found = titles(self.sessions)
        assert len({(found[file], id(row)) for file, row in known.items()}) == len(set(found.values()))
        assert len(set(found.values())) == len(set(known.values()))
        assert pins(self.sessions) == {file: row.pin for file, row in known.items()}

    def maybe_pin(self) -> None:
        file, row = self.chance.choice(sorted(self.known_as.items(), key=lambda known: known[0]))
        if row and self.chance.random() < 0.5:
            row.pin = f"{row.name} {self.chance.random()}"
            pin(self.sessions, titles(self.sessions)[file], row.pin)


def contradict(some: dict[str, str], others: dict[str, str]) -> bool:
    return not some.items() & others.items() and bool(some.keys() & others.keys())


def changing_shows(sessions: Sessions, seed: int, order: int) -> object:
    """The server is never wrong about an id, so every file must stay with the show it was last in.

    A pin stays with its title. When the server was set up again with other ids, it follows the files."""
    world = Shows(sessions, seed, order)
    world.read()
    for _ in range(world.chance.randint(3, 8)):
        world.maybe_pin()
        world.change()
        world.read()
    # A root that was changed during the last reading is as before again.
    world.read()
    before = stored(sessions)
    world.read()
    assert stored(sessions) == before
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
    assert {file for file, profile in pins(sessions).items() if profile} == set(show.files)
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
    assert (pins(sessions)["s0e5"], pins(sessions)["s0e0"]) == ("pinned", None)


def rows_of(sessions: Sessions, show: Show) -> set[int]:
    found = titles(sessions)
    return {found[file] for file in show.files}


def rebuild(world: Shows, show: Show, *listed: str) -> None:
    show.ids = {"tvdb": "9", "tmdb": "9", "imdb": "tt9"}
    show.listed = set(listed)
    world.new_refs()


@pytest.mark.parametrize("listed", [2, 14, 19, 20])
@pytest.mark.parametrize("ids", ["corrected", "same"])
def test_pin_follows_the_files_when_the_server_was_set_up_again(
    sessions: Sessions, tmp_path: Path, listed: int, ids: str
) -> None:
    """At first it lists only some of them, 15 in the first library and 5 in the second."""
    world, show, _ = show_library(sessions, tmp_path)
    [old] = rows_of(sessions, show)
    note(sessions, old, "about the show")
    if ids == "corrected":
        rebuild(world, show, *sorted(show.files, key=lambda file: int(file[3:]))[:listed])
    else:
        world.new_refs()
        show.listed = set(list(show.files)[:listed])
    read_catalog(sessions, world.server, stop=never)
    with sessions.begin() as db:
        db.execute(update(MediaFile).values(coverage_stale=False))
    show.listed = set(show.files)
    for _ in range(2):
        read_catalog(sessions, world.server, stop=never)
        [now] = rows_of(sessions, show)
        assert {pins(sessions)[file] for file in show.files} == {"pinned"}
        assert "about the show" in history(sessions, now)
    if ids == "corrected":
        assert history(sessions, now).count("merged") == 1
        if listed < 20:
            assert all(file_state(sessions, file)[1] for file in show.files)


def test_pins_of_two_titles_when_the_files_come_together(sessions: Sessions, tmp_path: Path) -> None:
    """The owner pinned the new title before everything was listed."""
    world, show, _ = show_library(sessions, tmp_path)
    rebuild(world, show, "s0e0", "s0e1")
    read_catalog(sessions, world.server, stop=never)
    pin(sessions, titles(sessions)["s0e0"], "newer")
    show.listed = set(show.files)
    read_catalog(sessions, world.server, stop=never)
    assert {pins(sessions)[file] for file in show.files} == {"newer"}
    with sessions() as db:
        event = db.scalars(select(Event).where(Event.kind == "merged")).one()
        assert event.reason == "pins_differed"
        assert (event.detail["kept"]["profile"], event.detail["merged"]["profile"]) == ("newer", "pinned")


@pytest.mark.parametrize("target_pinned", [False, True])
@pytest.mark.parametrize("new_ref", [False, True])
def test_pinned_film_the_server_merges_into_another_and_splits_again(
    sessions: Sessions, tmp_path: Path, target_pinned: bool, new_ref: bool
) -> None:
    server = library(sessions, tmp_path, "a", "b")
    good: tuple[Film, Film] = ("a", {"imdb": "tt1"}), ("b", {"imdb": "tt2"})
    read(sessions, server, *good)
    before = titles(sessions)
    pin(sessions, before["a"], "a")
    if target_pinned:
        pin(sessions, before["b"], "b")
    merged = title("b", "b", {"imdb": "tt2"})
    server.found = [(merged, "a.mkv"), (merged, "b.mkv")]
    read(sessions, server)
    assert titles(sessions) == {"a": before["b"], "b": before["b"]}
    kept = "b" if target_pinned else "a"
    assert pins(sessions) == {"a": kept, "b": kept}
    assert "merged" in history(sessions, before["b"])
    server.give(*good)
    if new_ref:
        server.found[0] = (title("a2", "a", {"imdb": "tt1"}), "a.mkv")
    for _ in range(2):
        read(sessions, server)
        assert titles(sessions) == before
        assert pins(sessions) == {"a": "a", "b": kept}


def test_pin_stays_when_the_files_went_to_several_titles(sessions: Sessions, tmp_path: Path) -> None:
    world, show, other = show_library(sessions, tmp_path)
    [old] = rows_of(sessions, show)
    rebuild(world, show)
    for file in ("s0e0", "s0e1"):
        other.files[file] = show.files.pop(file)
        other.listed.add(file)
    show.listed = set(show.files)
    read_catalog(sessions, world.server, stop=never)
    assert set(pins(sessions).values()) == {None}
    with sessions() as db:
        assert db.get_one(MediaTitle, old).profile_id
        assert db.get_one(MediaTitle, old).merged_into is None


def test_pin_stays_with_a_film_the_server_still_lists(sessions: Sessions, tmp_path: Path) -> None:
    """Its only file turned out to be of another film."""
    server = library(sessions, tmp_path, "a", "b")
    read(sessions, server, ("a", {"imdb": "tt1"}), ("b", {"imdb": "tt2"}))
    pin(sessions, titles(sessions)["a"], "a")
    server.found = [
        (title("a", "a", {"imdb": "tt1"}), "not here.mkv"),
        (title("b", "b", {"imdb": "tt2"}), "a.mkv"),
        (title("b", "b", {"imdb": "tt2"}), "b.mkv"),
    ]
    read(sessions, server)
    before = stored(sessions)
    assert pins(sessions) == {"a": None, "b": None}
    read(sessions, server)
    assert stored(sessions) == before


def test_missing_file_keeps_the_pin_where_it_is(sessions: Sessions, tmp_path: Path) -> None:
    world, show, _ = show_library(sessions, tmp_path)
    [old] = rows_of(sessions, show)
    away(sessions, "s0e19", gone=True)
    rebuild(world, show, *(set(show.files) - {"s0e19"}))
    read_catalog(sessions, world.server, stop=never)
    assert pins(sessions)["s0e0"] is None
    assert titles(sessions)["s0e19"] == old
    away(sessions, "s0e19", gone=False)
    show.listed = set(show.files)
    read_catalog(sessions, world.server, stop=never)
    assert {pins(sessions)[file] for file in show.files} == {"pinned"}


@pytest.mark.parametrize("later", ["same read", "after the pin followed", "before all are listed"])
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
        "after the pin followed": [some, list(show.files), None],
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
    pin(sessions, titles(sessions)["a"], "a")
    if later == "b first":
        read(sessions, server, ("a", wrong), ("b", wrong))
    corrected = title("9", "a", right), "a.mkv"
    if later == "a first":
        server.found = [corrected]
        read(sessions, server)
        assert pins(sessions) == {"a": "a"}
    server.found = [corrected, (title("b", "b", wrong), "b.mkv")]
    for _ in range(2):
        read(sessions, server)
        assert named(sessions) == {"a": "a", "b": "b"}
        if later != "b first":
            assert pins(sessions) == {"a": "a", "b": None}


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
        known.append(Known(n, MediaKind.MOVIE, f"f{n}", None, None, None, ids, refs=refs, files={n}))
    start = time.process_time()
    groups = resolve(offers, known, certain=True, prefix="server:one:")
    # Takes 2 s. When every title is compared with every other it is 45 s.
    assert time.process_time() - start < 20
    assert len(groups) == (1 if beside == "nothing" else len(offers))


def test_new_title_in_two_parts_that_are_listed_in_turn(sessions: Sessions, tmp_path: Path) -> None:
    """The part of the first library is not listed while the other one appears."""
    world, show, _ = show_library(sessions, tmp_path)
    first = {file for file, library in show.files.items() if library == "1"}
    rebuild(world, show, "s0e0")
    for listed in ({"s0e0"}, set(show.files) - first, set(show.files), set(show.files)):
        show.listed = listed
        read_catalog(sessions, world.server, stop=never)
    assert {pins(sessions)[file] for file in show.files} == {"pinned"}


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
        world.server.kinds = ["tmdb", "imdb"]
    read_catalog(sessions, world.server, stop=never)
    assert titles(sessions) == before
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
    # Without the second library it is not certain what the server has.
    kept = set(show.files) if why == "not on this server" else second | {"s0e0"}
    assert set(titles(sessions)) & set(show.files) == kept


def test_stored_ids_wait_for_a_library_that_is_not_on_the_server(sessions: Sessions, tmp_path: Path) -> None:
    world, show, _ = show_library(sessions, tmp_path)
    show.bare = True
    world.server.connected = ["1"]
    read_catalog(sessions, world.server, stop=never)
    with sessions() as db:
        assert db.get_one(MediaTitle, titles(sessions)["s0e0"]).tvdb_id == "1"


@pytest.mark.parametrize("play", [one_mistake_at_a_time, many_mistakes, changing_shows])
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
