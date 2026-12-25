"""Which film a file and a pinned profile belong to, over several readings."""

import random
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import delete, insert, select, update
from sqlalchemy.orm import Session, sessionmaker

from library_db import add_root, opened
from submon.db.engine import open_database
from submon.db.models import (
    Actor,
    Event,
    Identity,
    MediaFile,
    MediaFileTitle,
    MediaTitle,
    Profile,
    Root,
    TitleKey,
)
from submon.library.catalog import is_about, read_catalog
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
def test_pin_set_between_comparing_and_writing(sessions: Sessions, tmp_path: Path, both: bool) -> None:
    server = library(sessions, tmp_path, "a", "b")
    read(sessions, server, ("a", {"imdb": "tt1"}), ("b", OTHER))
    before = titles(sessions)
    pin(sessions, before["a"], "early") if both else None
    server.give(("a", WRONG), ("b", OTHER))
    calls = iter(range(100))

    def stop() -> bool:
        # Asked for the library, before comparing, and before the first write.
        if next(calls) == 2:
            pin(sessions, before["b"], "late")
        return False

    read_catalog(sessions, server, stop=stop)
    assert set(pins(sessions).values()) == {"early" if both else "late"}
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


@pytest.mark.parametrize("moment", [2, 3, 4])
def test_reading_that_another_one_overtakes(sessions: Sessions, tmp_path: Path, moment: int) -> None:
    """The other one, which also pins, runs wholly between two steps of this one."""
    server = library(sessions, tmp_path, "a", "b")
    server.give(("a", {"tmdb": "1"}), ("b", OTHER))
    calls = iter(range(1000))

    def stop() -> bool:
        if next(calls) == moment:
            read_catalog(sessions, server, stop=never)
            pin(sessions, titles(sessions)["a"], "a")
        return False

    read_catalog(sessions, server, stop=stop)
    assert pins(sessions) == {"a": "a", "b": None}
    with sessions() as db:
        assert len(db.scalars(select(MediaTitle.id)).all()) == 2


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
        """Whether a film ever had ids of its own and of another one together. When only the other's go,
        unlisted files stay, and one of them may be of the other film."""
        for n in range(self.chance.randint(2, 4)):
            ids = {"imdb": f"tt{n}", "tmdb": str(n), "tvdb": str(n)}
            true = {kind: ids[kind] for kind in self.chance.sample(sorted(ids), self.chance.randint(1, 3))}
            for version in range(self.chance.choice([1, 1, 2])):
                name = f"f{n}v{version}"
                self.items.append(Item(name, f"f{n}", true, name, dict(true), f"f{n}"))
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
            others = {id for other in self.items_of_others(item) for id in other.true.items()}
            self.mixed |= bool(item.given.items() & others and item.given.items() & item.true.items())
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


@pytest.mark.parametrize("play", [one_mistake_at_a_time, many_mistakes])
@pytest.mark.parametrize("block", range(5))
def test_random_worlds(
    sessions: Sessions, tmp_path: Path, block: int, play: Callable[[Sessions, int, int], object]
) -> None:
    add_root(sessions, tmp_path / "films")
    for seed in range(block * 40, block * 40 + 40):
        try:
            assert play(sessions, seed, 1) == play(sessions, seed, 2)
        except AssertionError as error:
            raise AssertionError(f"world {seed}: {error}") from error
