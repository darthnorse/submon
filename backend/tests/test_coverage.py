import contextlib
import random
import sqlite3
import threading
from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import delete, event, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from library_db import before_statement, opened
from submon.db.models import (
    CheckState,
    Coverage,
    CoverageDay,
    Event,
    Health,
    Identity,
    MediaFile,
    MediaFileTitle,
    ProbeState,
    Profile,
    ProfileRule,
    ProfileSource,
    Root,
    SubtitleFile,
    Track,
    TrackFacts,
)
from submon.kinds import CoverageStatus, Form, MediaKind
from submon.library.roots import set_health
from submon.names.tags import VARIANTS
from submon.profiles.assign import Pick, effective_profile, make_first_profile, pick_profile, picked_profile
from submon.profiles.coverage import (
    HAS_TRACKS,
    IS_COMMENTARY,
    LANGUAGE_IS_KNOWN,
    LeftOut,
    ProfileChanged,
    forget_unused_facts,
    has_tracks,
    is_commentary,
    language_of,
    left_out,
    load_policy,
    mark_stale,
    per_video,
    preview,
    record_day,
    refresh,
    save_policy,
)
from submon.profiles.model import Policy, Rule, Status, all_choices
from world import (
    ENGLISH,
    FAMILY,
    NOW,
    OTHER,
    SPANISH,
    SWEDISH,
    TODAY,
    Beside,
    Sessions,
    Video,
    World,
    fill_at_random,
    random_beside,
)


@pytest.fixture
def sessions(tmp_path: Path) -> Iterator[Sessions]:
    with opened(tmp_path / "config") as factory:
        yield factory


@pytest.fixture
def world(sessions: Sessions, tmp_path: Path) -> World:
    return World(sessions, tmp_path)


@pytest.fixture
def random_world(world: World) -> World:
    return fill_at_random(world)


def test_counts_equal_evaluator(random_world: World) -> None:
    world, rng = random_world, random.Random(3)
    world.refresh(limit=70)
    world.check()
    statuses = {status for _, _, status, _ in world.stored().values()}
    assert statuses == set(CoverageStatus)

    [family, *_] = world.policies
    world.policies[family] = Policy((SPANISH, replace(ENGLISH, unless_audio=True)), count_text=False)
    with world.sessions.begin() as db:
        save_policy(db, family, world.policies[family], version=2)
    world.refresh()
    world.check()

    for video in rng.sample(world.videos, 60):
        world.add_beside(video, random_beside(rng))
    for video in rng.sample(world.videos, 60):
        world.change(video, version=3, probe_state=ProbeState.PENDING)
        video.read = "older"
    for video in rng.sample(world.videos, 60):
        world.change(video, missing_since=NOW)
        video.gone = True
    world.refresh(limit=100)
    world.check()


def test_videos_are_counted_like_one_by_one(random_world: World) -> None:
    world = random_world
    world.refresh()

    def counted(*where: Any, **how: Any) -> Counter[tuple[str, int, str, str]]:
        rows = per_video(*where, by_profile=True, **how).subquery()
        columns = (rows.c.kind, rows.c.profile_id, rows.c.language, rows.c.status)
        with world.sessions() as db:
            found = db.execute(select(*columns, func.count()).group_by(*columns)).all()
        return Counter({(kind, profile, lang, status): n for kind, profile, lang, status, n in found})

    assert counted() == world.videos_by_status()
    assert counted(Coverage.required) == world.videos_by_status(required=True)
    with world.sessions.begin() as db:
        record_day(db, TODAY)
        stored = Counter(
            {
                (day.kind, day.profile_id, day.language, status): getattr(day, status)
                for day in db.scalars(select(CoverageDay).where(~CoverageDay.all_profiles))
                for status in CoverageStatus
                if getattr(day, status)
            }
        )
    assert stored == world.videos_by_status(required=True)


def test_preview_changes_nothing_and_matches_saving(random_world: World) -> None:
    world = random_world
    world.refresh()
    [family, *_] = world.policies
    policy = Policy((replace(SPANISH, choices=("es", "es-ES")), SWEDISH, Rule("de", ("de",))))
    before = everything(world.sessions)
    with world.sessions() as db:
        impact = preview(db, family, policy)
    assert everything(world.sessions) == before
    assert list(impact.now) == ["en", "es", "sv"]
    assert list(impact.after) == ["es", "sv", "de"]

    def by_language(language: str) -> dict[str, int]:
        found = dict.fromkeys(CoverageStatus, 0)
        for (_, profile, lang, status), count in world.videos_by_status().items():
            if (profile, lang) == (family, language):
                found[CoverageStatus(status)] += count
        return found

    assert impact.now == {language: by_language(language) for language in impact.now}
    with world.sessions.begin() as db:
        save_policy(db, family, policy, version=2)
    world.policies[family] = policy
    world.refresh()
    assert impact.after == {language: by_language(language) for language in impact.after}
    with world.sessions() as db:
        assert preview(db, family, policy).now == impact.after


def everything(sessions: Sessions) -> list[str]:
    with sessions() as db:
        connection = db.connection().connection.driver_connection
        assert isinstance(connection, sqlite3.Connection)
        return list(connection.iterdump())


@pytest.mark.parametrize("change", ["refresh", "new language"])
@pytest.mark.parametrize("busy", [False, True])
def test_preview_sees_one_moment(world: World, change: str, busy: bool) -> None:
    world.root()
    profile = world.profile(Policy((ENGLISH,)), default=True)
    film = world.film(inside=[("en", Form.FULL, True)])
    world.film(beside=[Beside("en")])
    world.refresh()
    policy = Policy((SWEDISH, ENGLISH))

    def act() -> None:
        if change == "refresh":
            world.change(film, missing_since=NOW)
        else:
            with world.sessions.begin() as db:
                version = db.get_one(Profile, profile).version
                save_policy(db, profile, Policy((ENGLISH, Rule("de", ("de",)))), version=version)
        world.refresh()

    for number in range(1, 30):
        with world.sessions() as db:
            expected = preview(db, profile, policy)
        with world.sessions() as db, before_statement(world.sessions, number, act) as seen:
            if busy:
                db.connection().exec_driver_sql("BEGIN")
                db.scalar(select(func.count(Profile.id)))
            found = preview(db, profile, policy)
            assert in_transaction(db) is busy
        # The first statement can be before the moment that is seen.
        if number > 2:
            assert found == expected, seen[number - 1]
        if len(seen) < number:
            break
        with world.sessions.begin() as db:
            version = db.get_one(Profile, profile).version
            save_policy(db, profile, Policy((ENGLISH,)), version=version)
        world.change(film, missing_since=None)
        world.refresh()
    assert 5 < number < 29


def in_transaction(db: Session) -> bool:
    connection = db.connection().connection.driver_connection
    assert isinstance(connection, sqlite3.Connection)
    return connection.in_transaction


def test_preview_does_not_wait_for_a_writer(world: World, tmp_path: Path) -> None:
    world.root()
    profile = world.profile(FAMILY, default=True)
    world.film()
    world.refresh()
    with contextlib.closing(sqlite3.connect(tmp_path / "config/submon.db")) as other:
        other.execute("BEGIN IMMEDIATE")
        with world.sessions() as db:
            db.connection().exec_driver_sql("PRAGMA busy_timeout = 0")
            assert preview(db, profile, FAMILY).now["en"][Status.MISSING] == 1
            db.connection().exec_driver_sql("PRAGMA busy_timeout = 30000")


def test_preview_in_a_session_that_has_written(world: World) -> None:
    world.root()
    profile = world.profile(FAMILY, default=True)
    world.film()
    world.refresh()
    with world.sessions.begin() as db:
        db.get_one(Profile, profile).name = "Renamed"
        assert preview(db, profile, FAMILY).now["en"][Status.MISSING] == 1
    with world.sessions() as db:
        assert db.get_one(Profile, profile).name == "Renamed"


@pytest.mark.parametrize("busy", [False, True])
def test_preview_that_fails_leaves_the_session_as_it_was(world: World, busy: bool) -> None:
    with world.sessions() as db:
        if busy:
            db.connection().exec_driver_sql("BEGIN")
        with pytest.raises(KeyError):
            preview(db, 99, FAMILY)
        assert in_transaction(db) is busy


def test_preview_of_a_profile_that_is_not_used(world: World) -> None:
    world.root()
    world.profile(FAMILY, default=True)
    unused = world.profile(OTHER)
    world.film()
    world.refresh()
    with world.sessions() as db:
        impact = preview(db, unused, Policy((ENGLISH,)))
    nothing = dict.fromkeys(CoverageStatus, 0)
    assert impact.now == {"sv": nothing, "en": nothing}
    assert impact.after == {"en": nothing}


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("Film.mkv", "root"),
        ("Kids/Film.mkv", "kids"),
        ("Kids Movies/Film.mkv", "root"),
        ("Kids.mkv", "root"),
        ("kids/Film.mkv", "root"),
        ("Other/Kids/Film.mkv", "root"),
        ("Kids/Teens/A/Film.mkv", "teens"),
        ("Kids/Teens 2/Film.mkv", "kids"),
    ],
)
def test_longest_folder_wins(world: World, path: str, expected: str) -> None:
    root = world.root()
    world.profile(FAMILY, default=True)
    profiles = {name: world.profile(FAMILY) for name in ("root", "kids", "teens")}
    for name, folder in (("teens", "Kids/Teens"), ("root", ""), ("kids", "Kids")):
        world.assign(root, folder, profiles[name])
    title, _ = world.title()
    video = world.add(Video(path, root, [(title, None)]))
    with world.sessions() as db:
        assert effective_profile(db, db.get_one(MediaFile, video.id)) == (profiles[expected], "folder")


def test_precedence(world: World) -> None:
    root, other = world.root(), world.root()
    default, folder, picked = (world.profile(FAMILY, default=n == 0) for n in range(3))
    world.assign(root, "", folder)
    plain, inside, chosen = world.film(root=other), world.film(root=root), world.film(root=root)
    with world.sessions.begin() as db:
        pick_profile(db, [chosen.places[0][0]], picked)
    chosen.picked = picked
    world.refresh()
    world.check()
    with world.sessions() as db:
        found = [effective_profile(db, db.get_one(MediaFile, v.id)) for v in (plain, inside, chosen)]
    assert found == [
        (default, ProfileSource.DEFAULT),
        (folder, ProfileSource.FOLDER),
        (picked, ProfileSource.TITLE),
    ]


def test_folder_name_that_is_not_text(world: World) -> None:
    root = world.root()
    profile = world.profile(FAMILY)
    world.assign(root, "B\udce9b\udce9", profile)
    title, _ = world.title()
    with world.sessions.begin() as db:
        for raw_path in (b"B\xe9b\xe9/Film.mkv", "Bébé/Film.mkv".encode()):
            file = MediaFile(root_id=root, raw_path=raw_path, size=1, mtime_ns=1, identity=Identity.KNOWN)
            db.add(file)
            db.flush()
            db.add(MediaFileTitle(media_file_id=file.id, title_id=title))
        refresh(db)
        assert db.scalars(select(MediaFile.profile_id).order_by(MediaFile.id)).all() == [profile, None]


def test_without_a_profile(world: World) -> None:
    root = world.root()
    world.film()
    world.film(identity=Identity.PENDING)
    world.film(gone=True)
    with world.sessions() as db:
        assert left_out(db) == LeftOut(unavailable=0, unidentified=1, unassigned=0)
    world.refresh()
    assert world.stored() == {}
    with world.sessions.begin() as db:
        assert left_out(db) == LeftOut(unavailable=0, unidentified=1, unassigned=1)
        assert left_out(db, MediaKind.SERIES) == LeftOut(0, 0, 0)
        set_health(db, db.get_one(Root, root), Health.EMPTY, None)
        assert left_out(db, MediaKind.MOVIE) == LeftOut(unavailable=2, unidentified=0, unassigned=0)


def test_missing_files_do_not_count(world: World) -> None:
    world.root()
    profile = world.profile(FAMILY, default=True)
    title, _ = world.title()
    [root] = world.kinds
    world.add(Video("A.mkv", root, [(title, None)], inside=[("en", Form.FULL, True)]))
    lost = world.add(Video("B.mkv", root, [(title, None)]))
    world.refresh()
    assert statuses(world, profile)["en"] == {"missing": 1}
    world.change(lost, missing_since=NOW)
    world.refresh()
    assert statuses(world, profile)["en"] == {"embedded": 1}
    world.change(lost, missing_since=None)
    world.refresh()
    assert statuses(world, profile)["en"] == {"missing": 1}


def statuses(world: World, profile: int) -> dict[str, dict[str, int]]:
    """By language, without those of no video."""
    with world.sessions() as db:
        now = preview(db, profile, load_policy(db, profile)).now
    return {language: {k.value: n for k, n in counts.items() if n} for language, counts in now.items()}


def test_both_counts_once(world: World) -> None:
    world.root()
    profile = world.profile(Policy((ENGLISH,)), default=True)
    world.film(inside=[("en", Form.FULL, True)], beside=[Beside("en"), Beside("en", Form.SDH)])
    world.refresh()
    assert statuses(world, profile) == {"en": {"both": 1}}
    with world.sessions.begin() as db:
        record_day(db, TODAY)
        days = db.scalars(select(CoverageDay).order_by(CoverageDay.all_profiles)).all()
        assert [day.profile_id for day in days] == [profile, None]
        for day in days:
            assert [getattr(day, status) for status in CoverageStatus] == [0, 0, 1, 0, 0, 0]


INSIDE: dict[str, Any] = {"inside": [("sv", Form.FULL, True)]}
BESIDE: dict[str, Any] = {"beside": [Beside("sv")]}
BOTH = INSIDE | BESIDE
NOTHING: dict[str, Any] = {}
UNREAD: dict[str, Any] = {"read": "pending"}
SPOKEN: dict[str, Any] = {"audio": [("sv", None)]}


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        ([INSIDE, NOTHING, UNREAD], "missing"),
        ([INSIDE, UNREAD, SPOKEN], "unknown"),
        ([BOTH, BOTH], "both"),
        ([BOTH, INSIDE], "embedded"),
        ([BOTH, BESIDE], "external"),
        ([INSIDE, BESIDE], "external"),
        ([BOTH, SPOKEN], "both"),
        ([INSIDE, SPOKEN], "embedded"),
        ([SPOKEN, SPOKEN], "not_needed"),
    ],
)
def test_worst_file_of_a_video_counts(world: World, files: Sequence[dict[str, Any]], expected: str) -> None:
    root = world.root()
    profile = world.profile(Policy((replace(SWEDISH, unless_audio=True),)), default=True)
    title, _ = world.title()
    for n, values in enumerate(files):
        world.add(Video(f"{n}.mkv", root, [(title, None)], **values))
    world.refresh()
    assert statuses(world, profile) == {"sv": {expected: 1}}


def test_episodes(world: World) -> None:
    root = world.root(MediaKind.SERIES)
    profile = world.profile(Policy((ENGLISH,)), default=True)
    title, [one, two] = world.title(MediaKind.SERIES, 2)
    world.add(
        Video("Both parts.mkv", root, [(title, one), (title, two)], inside=[("en", Form.FULL, True)]),
        Video("Unnumbered.mkv", root, [(title, None)]),
        Video("Also unnumbered.mkv", root, [(title, None)]),
    )
    world.refresh()
    assert statuses(world, profile) == {"en": {"embedded": 2, "missing": 2}}


def test_files_of_one_video_with_different_profiles(world: World) -> None:
    root = world.root()
    title, _ = world.title()
    one, two = world.profile(Policy((ENGLISH,))), world.profile(Policy((ENGLISH,)))
    world.add(
        Video("A.mkv", root, [(title, None)], picked=one, inside=[("en", Form.FULL, True)]),
        Video("B.mkv", root, [(title, None)], picked=two),
    )
    world.refresh()
    assert (statuses(world, one), statuses(world, two)) == ({"en": {"embedded": 1}}, {"en": {"missing": 1}})
    with world.sessions() as db:
        [video] = db.execute(per_video()).all()
    assert (video.title_id, video.language, video.status) == (title, "en", Status.MISSING)


def test_unavailable_root(world: World) -> None:
    root, other = world.root(), world.root()
    profile = world.profile(FAMILY, default=True)
    world.film(root=root)
    world.film(root=other)
    world.refresh()
    assert statuses(world, profile)["en"] == {"missing": 2}
    for health in (Health.UNAVAILABLE, Health.UNRECOGNIZED, Health.OK):
        with world.sessions.begin() as db:
            set_health(db, db.get_one(Root, root), health, None)
        world.healthy = {root, other} if health is Health.OK else {other}
        world.refresh()
        world.check()
        with world.sessions() as db:
            assert db.scalar(select(func.count(MediaFile.id))) == 2
            assert db.scalar(select(func.count(MediaFileTitle.id))) == 2


def test_health_that_stays_the_same_recalculates_nothing(world: World) -> None:
    root, other = world.root(), world.root()
    world.film(root=root)
    world.film(root=other)
    world.refresh()

    def stale_after(health: Health) -> int:
        with world.sessions.begin() as db:
            set_health(db, db.get_one(Root, root), health, None)
        with world.sessions() as db:
            count = db.scalar(select(func.count(MediaFile.id)).where(MediaFile.coverage_stale)) or 0
        world.refresh()
        return count

    changes = (Health.OK, Health.EMPTY, Health.UNAVAILABLE, Health.OK)
    assert [stale_after(health) for health in changes] == [0, 1, 0, 1]


def test_record_day_twice(world: World) -> None:
    world.root()
    profile = world.profile(FAMILY, default=True)
    film = world.film()
    world.refresh()
    yesterday = date(2026, 6, 9)
    with world.sessions.begin() as db:
        record_day(db, yesterday)
        for day in (yesterday, TODAY):
            db.add(CoverageDay(day=day, kind=MediaKind.MOVIE, profile_id=None, language="en", missing=7))
        assert record_day(db, TODAY)
    world.add_beside(film, Beside("en"))
    world.refresh()
    with world.sessions.begin() as db:
        record_day(db, TODAY)
    with world.sessions() as db:
        order = (CoverageDay.day, CoverageDay.profile_id, CoverageDay.language)
        rows = db.scalars(select(CoverageDay).where(~CoverageDay.all_profiles).order_by(*order)).all()
        whole = select(CoverageDay.day, CoverageDay.language, CoverageDay.external)
        together = db.execute(whole.where(CoverageDay.all_profiles).order_by(*order)).all()
    assert together == [(yesterday, "en", 0), (yesterday, "es", 0), (TODAY, "en", 1), (TODAY, "es", 0)]
    assert [(row.day, row.profile_id, row.language, row.missing, row.external) for row in rows] == [
        (yesterday, None, "en", 7, 0),
        (yesterday, profile, "en", 1, 0),
        (yesterday, profile, "es", 1, 0),
        (TODAY, profile, "en", 0, 1),
        (TODAY, profile, "es", 1, 0),
    ]


def test_videos_of_a_deleted_profile_are_recorded_once(world: World) -> None:
    world.root()
    deleted, other = world.profile(Policy((ENGLISH,)), default=True), world.profile(Policy((ENGLISH,)))
    world.film()
    world.refresh()
    with world.sessions.begin() as db:
        record_day(db, TODAY)
        mark_stale(db, profile_id=deleted)
        db.execute(delete(Profile).where(Profile.id == deleted))
        db.get_one(Profile, other).is_default = True
        refresh(db)
        record_day(db, TODAY)
        rows = db.execute(
            select(CoverageDay.all_profiles, CoverageDay.profile_id, CoverageDay.missing).order_by(
                CoverageDay.id
            )
        ).all()
    assert rows == [(False, other, 1), (True, None, 1)]


def test_nothing_is_recorded_while_a_root_is_away(world: World) -> None:
    root, other = world.root(), world.root()
    world.profile(Policy((ENGLISH,)), default=True)
    world.film(root=root)
    world.film(root=other)
    world.refresh()

    def record(health: Health, day: date) -> bool:
        with world.sessions.begin() as db:
            set_health(db, db.get_one(Root, root), health, None)
        world.refresh()
        with world.sessions.begin() as db:
            return record_day(db, day)

    tomorrow = date(2026, 6, 11)
    assert record(Health.OK, TODAY)
    for day in (TODAY, tomorrow):
        assert not record(Health.UNAVAILABLE, day)
    with world.sessions() as db:
        whole = select(CoverageDay.day, CoverageDay.missing).where(CoverageDay.all_profiles)
        assert db.execute(whole).all() == [(TODAY, 2)]
    assert record(Health.OK, tomorrow)


@pytest.mark.parametrize("change", ["away", "back"])
def test_root_that_changes_while_a_day_is_recorded(world: World, tmp_path: Path, change: str) -> None:
    """Either the day is as it was before the change, or it is not recorded."""
    root, other = world.root(), world.root()
    world.profile(Policy((ENGLISH,)), default=True)
    world.film(root=root)
    world.film(root=other)
    health = "unavailable" if change == "away" else "ok"

    def act() -> None:
        with (
            contextlib.closing(sqlite3.connect(tmp_path / "config/submon.db", timeout=0)) as writer,
            contextlib.suppress(sqlite3.OperationalError),
            writer,
        ):
            writer.execute("UPDATE media_file SET coverage_stale = 1 WHERE root_id = ?", (root,))
            writer.execute("UPDATE root SET health = ? WHERE id = ?", (health, root))

    for number in range(1, 20):
        with world.sessions.begin() as db:
            db.execute(delete(CoverageDay))
            before = Health.OK if change == "away" else Health.UNAVAILABLE
            set_health(db, db.get_one(Root, root), before, None)
            mark_stale(db)
        world.refresh()
        with before_statement(world.sessions, number, act) as seen, world.sessions.begin() as db:
            recorded = record_day(db, TODAY)
        with world.sessions() as db:
            days = db.scalars(select(CoverageDay.missing).where(CoverageDay.all_profiles)).all()
        # A change before the first statement comes before the lock, and then nothing may be recorded.
        assert recorded is (change == "away" and number > 1), seen
        assert days == ([2] if recorded else [])
        if len(seen) < number:
            break
    assert 1 < number < 19


def test_change_during_a_refresh_is_not_lost(world: World) -> None:
    """Another connection marks the file again while its batch is calculated."""
    world.root()
    world.profile(Policy((ENGLISH,)), default=True)
    film = world.film()
    begun = threading.Event()

    def add() -> None:
        begun.set()
        world.add_beside(film, Beside("en"))

    writer = threading.Thread(target=add)
    with world.sessions.begin() as db:
        assert refresh(db) == 0
        writer.start()
        assert begun.wait(60)
        assert db.scalars(select(Coverage.status)).one() is Status.MISSING
    writer.join(60)
    world.refresh()
    world.check()
    assert [status for _, _, status, _ in world.stored().values()] == ["external"]


def test_nobody_else_can_write_from_the_first_read_on(world: World, tmp_path: Path) -> None:
    world.root()
    world.profile(FAMILY, default=True)
    world.film(beside=[Beside("en")])
    refused: list[bool] = []

    def write(connection: Any, cursor: Any, statement: str, *_: object) -> None:
        with contextlib.closing(sqlite3.connect(tmp_path / "config/submon.db", timeout=0)) as other:
            try:
                other.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError:
                refused.append(True)
            else:
                refused.append(not statement.startswith("SELECT"))

    with world.sessions.begin() as db:
        engine = db.get_bind()
        event.listen(engine, "before_cursor_execute", write)
        try:
            refresh(db)
        finally:
            event.remove(engine, "before_cursor_execute", write)
    assert len(refused) > 5
    assert all(refused)


def test_refresh_that_fails_keeps_the_marks(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    world.root()
    world.profile(FAMILY, default=True)
    world.film()

    def fail(*args: object) -> None:
        raise ValueError("not foreseen")

    with monkeypatch.context() as patch:
        patch.setattr("submon.profiles.coverage.evaluate", fail)
        with pytest.raises(ValueError, match="not foreseen"), world.sessions.begin() as db:
            refresh(db)
    world.refresh()
    world.check()


def test_refresh_says_how_many_are_left(world: World) -> None:
    world.root()
    for _ in range(5):
        world.film()
    with world.sessions.begin() as db:
        assert [refresh(db, limit=2) for _ in range(4)] == [3, 1, 0, 0]


def test_equal_files_share_their_facts(world: World) -> None:
    world.root()
    world.profile(FAMILY, default=True)
    films = [world.film(inside=[("en", Form.FULL, True)]) for _ in range(3)]
    world.film()
    world.refresh()
    with world.sessions.begin() as db:
        assert len(set(db.scalars(select(MediaFile.facts_id)))) == 2
        assert db.scalar(select(func.count(TrackFacts.id))) == 2
    for film in films:
        world.change(film, missing_since=NOW)
    world.refresh()
    with world.sessions.begin() as db:
        forget_unused_facts(db)
        assert db.scalar(select(func.count(TrackFacts.id))) == 1


def test_waiting_subtitle_is_not_counted_as_its_old_language(world: World) -> None:
    world.root()
    world.profile(Policy((ENGLISH,)), default=True)
    film = world.film(beside=[Beside("en", state=CheckState.PENDING)])
    world.refresh()
    assert world.stored()[film.id, "en"][2:] == ("unknown", "language_unknown")


def test_pick_profile(world: World) -> None:
    root = world.root()
    one, two = world.profile(FAMILY), world.profile(OTHER)
    title, _ = world.title()
    videos = [Video(f"{n}.mkv", root, [(title, None)], gone=n == 2) for n in range(3)]
    world.add(*videos)
    beside = world.film()
    world.refresh()

    def pick(profile: int | None) -> Pick:
        with world.sessions.begin() as db:
            pick_profile(db, [title], profile)
        with world.sessions() as db:
            pins = db.scalars(select(MediaFile.pinned_profile_id).order_by(MediaFile.id)).all()
            assert pins == [profile] * 3 + [None]
            stale = set(db.scalars(select(MediaFile.id).where(MediaFile.coverage_stale)))
            assert beside.id not in stale
            return picked_profile(db, title)

    assert pick(one) == Pick(one, differs=False)
    assert pick(one) == Pick(one, differs=False)
    assert pick(two) == Pick(two, differs=False)
    assert pick(None) == Pick(None, differs=False)
    with world.sessions() as db:
        events = db.scalars(select(Event).order_by(Event.id)).all()
        assert [(row.kind, row.actor, row.reason, row.title_id) for row in events] == [
            ("profile_picked", "owner", "owner_picked", title)
        ] * 3
        assert [(row.detail["from"], row.detail["to"]) for row in events] == [
            ([None], "Profile 0"),
            (["Profile 0"], "Profile 1"),
            (["Profile 1"], None),
        ]


def test_picks_that_differ(world: World) -> None:
    root = world.root()
    one, two = world.profile(FAMILY), world.profile(OTHER)
    title, _ = world.title()
    present = Video("0.mkv", root, [(title, None)], picked=one)
    world.add(present, Video("1.mkv", root, [(title, None)], picked=two, gone=True))
    with world.sessions() as db:
        assert picked_profile(db, title) == Pick(one, differs=False)
    world.add(Video("2.mkv", root, [(title, None)]))
    with world.sessions() as db:
        assert picked_profile(db, title) == Pick(None, differs=True)


def test_picked_profile_cannot_be_deleted(world: World) -> None:
    world.root()
    picked = world.profile(FAMILY)
    world.film(picked=picked)
    with pytest.raises(IntegrityError), world.sessions.begin() as db:
        db.execute(delete(Profile).where(Profile.id == picked))


def test_save_policy(world: World) -> None:
    world.root()
    profile, other = world.profile(FAMILY, default=True), world.profile(OTHER)
    world.film()
    world.film(picked=other)
    world.refresh()
    with world.sessions() as db:
        ids = dict(
            db.execute(
                select(ProfileRule.language, ProfileRule.id).where(ProfileRule.profile_id == profile)
            ).all()
        )
        assert load_policy(db, profile) == FAMILY
    policy = replace(OTHER, rules=(SWEDISH, ENGLISH, Rule("de", ("de",))))
    with world.sessions.begin() as db:
        save_policy(db, profile, policy, version=2)
        assert load_policy(db, profile) == policy
        assert db.get_one(Profile, profile).version == 3
        # What was calculated for a language that stays is shown until it is calculated again.
        kept = db.execute(select(ProfileRule.language, ProfileRule.id)).all()
        assert {ids["en"], ids["sv"]} <= {id for _, id in kept}
        languages = select(Coverage.language).where(Coverage.profile_id == profile)
        assert set(db.scalars(languages)) == {"en", "sv"}
        stale = db.scalars(select(MediaFile.profile_id).where(MediaFile.coverage_stale)).all()
        assert stale == [profile]
    with pytest.raises(ProfileChanged), world.sessions.begin() as db:
        save_policy(db, profile, FAMILY, version=2)
    with world.sessions() as db:
        assert load_policy(db, profile) == policy


def test_queries_follow_the_same_rules_as_python(world: World) -> None:
    fill_at_random(world)
    titles = (
        None,
        "",
        "COMMENTARY",
        "The Commentary by X",
        "Comment",
        "comm%entary",
        "Kommentar",
        "commentarý",
    )
    video = world.film(audio=[("en", title) for title in titles])

    def chosen(model: Any, rule: Any) -> set[int]:
        with world.sessions() as db:
            return set(db.scalars(select(model.id).where(rule)))

    with world.sessions() as db:
        files = db.scalars(select(MediaFile)).all()
        tracks = db.scalars(select(Track)).all()
        subtitles = db.scalars(select(SubtitleFile)).all()
        expected = [
            {file.id for file in files if has_tracks(file)},
            {track.id for track in tracks if is_commentary(track.title)},
            {subtitle.id for subtitle in subtitles if language_of(subtitle)[0]},
        ]
        assert sum(is_commentary(track.title) for track in tracks if track.media_file_id == video.id) == 2
        sizes = len(files), len(tracks), len(subtitles)
    assert [
        chosen(MediaFile, HAS_TRACKS), chosen(Track, IS_COMMENTARY), chosen(SubtitleFile, LANGUAGE_IS_KNOWN),
    ] == expected  # fmt: skip
    assert all(0 < len(each) < size for each, size in zip(expected, sizes, strict=True))


def test_mark_stale(world: World) -> None:
    root, other = world.root(), world.root()
    profile, picked = world.profile(FAMILY, default=True), world.profile(OTHER)
    videos = [world.film(root=root), world.film(root=other), world.film(root=other, picked=picked)]
    world.refresh()

    def marked(**which: Any) -> list[int]:
        with world.sessions.begin() as db:
            mark_stale(db, **which)
            found = db.scalars(select(MediaFile.id).where(MediaFile.coverage_stale)).all()
            db.execute(update(MediaFile).values(coverage_stale=False))
        return [index for index, video in enumerate(videos) if video.id in found]

    assert marked(profile_id=profile) == [0, 1]
    assert marked(profile_id=picked) == [2]
    assert marked(root_id=other) == [1, 2]
    assert marked(root_id=other, profile_id=profile) == [1]
    assert marked(by_default=True) == [0, 1]
    assert marked() == [0, 1, 2]


def test_first_profile_is_made_once(sessions: Sessions) -> None:
    def start() -> list[str]:
        with sessions.begin() as db:
            make_first_profile(db)
            return list(db.scalars(select(Profile.name)))

    assert start() == ["Default"]
    with sessions.begin() as db:
        profile = db.scalars(select(Profile)).one()
        assert profile.is_default
        assert load_policy(db, profile.id) == Policy((ENGLISH,))
        profile.name = "Family"
    assert start() == ["Family"]
    with sessions.begin() as db:
        db.execute(delete(Profile))
    assert start() == []


def test_new_language_accepts_all_its_variants() -> None:
    assert all_choices("en") == ("en",)
    for language, variants in VARIANTS.items():
        assert all_choices(language) == (language, *variants)
        assert Rule(language, all_choices(language))
