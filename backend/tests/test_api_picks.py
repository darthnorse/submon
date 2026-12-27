"""One profile for many titles: what it would change, and that exactly this is changed."""

import random
import sqlite3
from collections import Counter, defaultdict
from collections.abc import Collection
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import delete, event, select, update

from api import service_of
from home import Owner
from submon.db.models import Event, Health, MediaFile, MediaTitle, Profile, Root
from submon.kinds import Form, MediaKind
from submon.library.roots import set_health
from submon.profiles.model import Policy
from world import FAMILY, OTHER, STRICT, SWEDISH, Beside, Video, World, fill_at_random

PREVIEW, PICK = "/titles/profile/preview", "/titles/profile"
WORST_FIRST = ["missing", "unknown", "external", "embedded", "both", "not_needed"]
SEGMENTS = ("embedded", "external", "missing", "unknown", "not_needed")

type Wanted = dict[tuple[str, bool], dict[str, int]]


def preview(owner: Owner, titles: object, profile: int | None) -> dict[str, Any]:
    found: dict[str, Any] = owner.ask("POST", PREVIEW, {"titles": titles, "profile_id": profile})
    return found


def pick(owner: Owner, titles: object, profile: int | None) -> dict[str, Any]:
    """As the page does: what is changed is what was shown."""
    shown = preview(owner, titles, profile)
    owner.ask("POST", PICK, {"titles": titles, "profile_id": profile, "seen": shown["seen"]}, status=204)
    return shown


def by_language(rows: list[dict[str, Any]]) -> Wanted:
    return {(row["language"], row["required"]): {name: row[name] for name in SEGMENTS} for row in rows}


def expected(world: World, titles: Collection[int]) -> Wanted:
    """Worked out one by one from what the test put in."""
    files = {video.id: video for video in world.videos}
    worst: dict[tuple[Any, ...], str] = {}
    for (file, language), (_, required, status, _) in world.expected().items():
        for title, episode in files[file].places:
            if title in titles:
                is_series = world.kinds[files[file].root] is MediaKind.SERIES
                video = (language, required, title, episode, file if is_series and episode is None else None)
                worst[video] = min(worst.get(video, "not_needed"), status, key=WORST_FIRST.index)
    counts: defaultdict[tuple[str, bool], Counter[str]] = defaultdict(Counter)
    for (language, required, *_), status in worst.items():
        counts[language, required]["embedded" if status == "both" else status] += 1
    return {key: {name: found[name] for name in SEGMENTS} for key, found in counts.items()}


def in_force(world: World, titles: Collection[int]) -> dict[int, dict[int, int | None]]:
    """The profile of each present file, by title."""
    found: dict[int, dict[int, int | None]] = {title: {} for title in titles}
    for video in world.videos:
        for title, _ in video.places:
            if title in found and not video.gone:
                found[title][video.id] = world.profile_of(video)[0]
    return found


def pins(world: World) -> dict[int, int | None]:
    with world.sessions() as db:
        return dict(db.execute(select(MediaFile.id, MediaFile.pinned_profile_id)).all())


def events(world: World) -> list[tuple[int | None, list[str | None], str | None]]:
    with world.sessions() as db:
        rows = db.scalars(select(Event).order_by(Event.id)).all()
        assert {(row.kind, row.actor, row.reason) for row in rows} <= {
            ("profile_picked", "owner", "owner_picked")
        }
        return [(row.title_id, row.detail["from"], row.detail["to"]) for row in rows]


def film_ids(world: World, number: int, **values: Any) -> list[int]:
    return [world.film(**values).places[0][0] for _ in range(number)]


@pytest.mark.parametrize("to", ["family", "other", "strict", "folder"])
@pytest.mark.parametrize("is_worked_out", [True, False])
def test_the_preview_is_what_comes_of_it(owner: Owner, world: World, to: str, is_worked_out: bool) -> None:
    fill_at_random(world)
    films, _, shows = world.kinds
    rng = random.Random(4)
    with world.sessions() as db:
        all_titles = list(db.scalars(select(MediaTitle.id)))
    for n in range(12):
        one, two = rng.sample(all_titles[:170], 2)
        world.add(Video(f"Both/{n}.mkv", films, [(one, None), (two, None)], beside=[Beside("en")]))
    if is_worked_out:
        world.refresh()
        with world.sessions.begin() as db:
            set_health(db, db.get_one(Root, shows), Health.UNAVAILABLE, None)
        world.healthy.discard(shows)
        world.refresh()
    profiles = dict(zip(("family", "other", "strict"), list(world.policies), strict=True))
    profile = profiles.get(to)
    chosen = rng.sample(all_titles, 60)
    now, before = expected(world, chosen), in_force(world, chosen)

    shown = preview(owner, chosen, profile)
    assert by_language(shown["now"]) == now
    assert shown["titles"] == 60

    changed_picks = {
        title
        for video in world.videos
        for title, _ in video.places
        if title in chosen and video.picked != profile
    }
    owner.ask("POST", PICK, {"titles": chosen, "profile_id": profile, "seen": shown["seen"]}, status=204)
    for video in world.videos:
        if any(title in chosen for title, _ in video.places):
            video.picked = profile
    world.refresh()
    world.check()
    after = in_force(world, chosen)
    assert by_language(shown["after"]) == expected(world, chosen)
    assert shown["titles_changed"] == sum(before[title] != after[title] for title in chosen)
    assert shown["picks"] == len(changed_picks)
    assert {title for title, *_ in events(world)} == changed_picks
    assert len(events(world)) == len(changed_picks)
    assert before != after


def test_the_counts_of_titles_and_videos(owner: Owner, simple: World) -> None:
    films, shows = simple.kinds
    kids = simple.profile(OTHER)
    show, [first, second, third] = simple.title(MediaKind.SERIES, 3)
    simple.add(
        Video("Show/1.mkv", shows, [(show, first), (show, second)]),
        Video("Show/2.mkv", shows, [(show, second)]),
        Video("Show/3.mkv", shows, [(show, third)], picked=kids),
        Video("Show/extra.mkv", shows, [(show, None)]),
        Video("Show/gone.mkv", shows, [(show, third)], gone=True),
    )
    film = simple.film(picked=kids).places[0][0]
    simple.film()
    shown = preview(owner, [show, film], kids)
    counts = ("titles", "videos", "titles_changed", "videos_changed", "picks")
    assert [shown[name] for name in counts] == [2, 5, 1, 3, 1]
    assert films != shows


def test_files_without_any_profile_are_counted_after(owner: Owner, world: World) -> None:
    world.root()
    family = world.profile(FAMILY)
    film = world.film(inside=[("en", Form.FULL, True)]).places[0][0]
    world.refresh()
    shown = preview(owner, [film], family)
    assert shown["now"] == []
    assert [
        (row["language"], row["required"], row["embedded"], row["missing"]) for row in shown["after"]
    ] == [
        ("en", True, 1, 0),
        ("es", True, 0, 1),
        ("sv", False, 0, 1),
    ]


def test_the_languages_are_in_the_order_of_the_new_profile(owner: Owner, simple: World) -> None:
    swedish_first = simple.profile(Policy((SWEDISH, *FAMILY.rules[:2])))
    films = film_ids(simple, 2)
    shown = preview(owner, films, swedish_first)
    assert [row["language"] for row in shown["now"]] == ["sv", "en"]
    assert [row["language"] for row in shown["after"]] == ["sv", "en", "es"]


@pytest.mark.parametrize(
    "filters",
    [
        {},
        {"kind": "movie"},
        {"kind": "series", "show": "missing"},
        {"show": "embedded", "lang": "en"},
        {"show": "unreadable"},
        {"lang": "es"},
        {"kind": "movie", "profile": 3},
        {"q": "kids/"},
        {"q": "kids/", "show": "missing", "lang": "sv", "kind": "movie"},
        {"q": "nothing has this name"},
    ],
)
def test_all_that_match_are_those_of_the_list(owner: Owner, world: World, filters: dict[str, Any]) -> None:
    fill_at_random(world)
    world.refresh()
    first = owner.get("/titles", **filters)
    listed = [
        item["id"]
        for skip in range(0, first["total"], 25)
        for item in owner.get("/titles", **filters, skip=skip)["items"]
    ]
    assert len(listed) == first["total"]
    strict = max(world.policies)
    shown = preview(owner, filters, strict)
    assert shown["titles"] == first["total"]
    if not listed:
        assert (shown["videos"], shown["picks"], shown["now"], shown["after"]) == (0, 0, [], [])
        return
    assert shown["seen"] == preview(owner, listed[::-1], strict)["seen"]
    but_two = preview(owner, filters | {"without": [*listed[:2], 10**6]}, strict)
    assert but_two == preview(owner, listed[2:], strict)


def test_a_filter_that_is_not_known_does_not_select_everything(owner: Owner, simple: World) -> None:
    film_ids(simple, 2)
    for titles in ({"language": "sv"}, {"show": "nothing"}, {"lang": "xx"}, None, "all", []):
        owner.refused("POST", PREVIEW, {"titles": titles, "profile_id": None}, 422, "invalid_request")
    # Left out, it must not clear the picks.
    owner.refused("POST", PREVIEW, {"titles": {}}, 422, "invalid_request")
    owner.refused("POST", PICK, {"titles": {}, "profile_id": None}, 422, "invalid_request")
    too_many = list(range(1, 5002))
    owner.refused("POST", PREVIEW, {"titles": too_many, "profile_id": None}, 422, "invalid_request")
    without = {"titles": {"without": too_many}, "profile_id": None}
    owner.refused("POST", PREVIEW, without, 422, "invalid_request")


def test_preview_writes_nothing(owner: Owner, simple: World, tmp_path: Path) -> None:
    films = film_ids(simple, 3)
    other = simple.profile(OTHER)
    with closing(sqlite3.connect(tmp_path / "config/submon.db")) as somebody:
        somebody.execute("BEGIN IMMEDIATE")
        # It would wait 30 s for the other one if it wanted to write.
        assert preview(owner, films, other)["picks"] == 3
    assert set(pins(simple).values()) == {None}
    assert events(simple) == []


def test_another_set_of_titles_by_now(owner: Owner, simple: World) -> None:
    films = film_ids(simple, 3)
    other = simple.profile(OTHER)
    everything = {"kind": "movie"}
    seen = preview(owner, everything, other)["seen"]
    [new] = film_ids(simple, 1)

    def refused(titles: object, profile: int | None, seen: str) -> None:
        body = {"titles": titles, "profile_id": profile, "seen": seen}
        owner.refused("POST", PICK, body, 409, "titles_changed")
        assert set(pins(simple).values()) == {None}
        assert events(simple) == []

    refused(everything, other, seen)
    # What was shown was about another profile.
    refused(films, None, seen)

    seen = preview(owner, [*films, new], other)["seen"]
    with simple.sessions.begin() as db:
        db.execute(delete(MediaTitle).where(MediaTitle.id == new))
    refused([*films, new], other, seen)
    shown = pick(owner, [*films, new], other)
    assert (shown["titles"], len(events(simple))) == (3, 3)


def test_unknown_profile(owner: Owner, simple: World) -> None:
    films = film_ids(simple, 1)
    other = simple.profile(OTHER)
    seen = preview(owner, films, other)["seen"]
    with simple.sessions.begin() as db:
        db.execute(delete(Profile).where(Profile.id == other))
    body = {"titles": films, "profile_id": other}
    owner.refused("POST", PREVIEW, body, 404, "not_found")
    owner.refused("POST", PICK, body | {"seen": seen}, 404, "not_found")


def test_only_what_changes_is_touched_and_told(owner: Owner, simple: World) -> None:
    one, two = simple.profile(OTHER), simple.profile(STRICT)
    films = next(iter(simple.kinds))
    [has_it] = film_ids(simple, 1, picked=two)
    mixed, _ = simple.title()
    simple.add(Video("Mixed/a.mkv", films, [(mixed, None)], picked=one))
    simple.add(Video("Mixed/b.mkv", films, [(mixed, None)], picked=two))
    lost = simple.add(Video("Mixed/c.mkv", films, [(mixed, None)], gone=True))
    left, right = simple.title()[0], simple.title()[0]
    both = simple.add(Video("Both.mkv", films, [(left, None), (right, None)], picked=one))
    simple.add(Video("Right.mkv", films, [(right, None)]))
    beside = simple.film()
    simple.refresh()
    worker = service_of(owner.client).worker
    worker._wake.clear()

    pick(owner, [has_it, mixed, left, right], two)
    assert worker._wake.is_set()
    names = {one: "Profile 1", two: "Profile 2"}
    assert sorted(events(simple), key=str) == sorted(
        [
            (mixed, [None, names[one]], names[two]),
            (left, [names[one]], names[two]),
            (right, [None, names[one]], names[two]),
        ],
        key=str,
    )
    stored = pins(simple)
    assert stored.pop(beside.id) is None
    assert set(stored.values()) == {two}
    assert stored[lost.id] == two
    with simple.sessions() as db:
        stale = set(db.scalars(select(MediaFile.id).where(MediaFile.coverage_stale)))
        assert len(set(db.scalars(select(Event.at)))) == 1
    kept = {video.id for video in simple.videos if video.picked == two}
    assert stale == {video.id for video in simple.videos} - kept - {beside.id}
    assert both.id in stale

    shown = pick(owner, [has_it, mixed, left, right], two)
    assert (shown["titles_changed"], shown["picks"]) == (0, 0)
    assert len(events(simple)) == 3


def test_all_or_nothing(owner: Owner, simple: World) -> None:
    films = film_ids(simple, 3)
    other = simple.profile(OTHER)
    seen = preview(owner, films, other)["seen"]
    engine = simple.sessions.kw["bind"]

    def fail(connection: Any, cursor: Any, statement: str, *_: object) -> None:
        if statement.startswith("INSERT INTO event"):
            raise RuntimeError("no room")

    event.listen(engine, "before_cursor_execute", fail)
    try:
        body = {"titles": films, "profile_id": other, "seen": seen}
        owner.refused("POST", PICK, body, 500, "internal_error")
    finally:
        event.remove(engine, "before_cursor_execute", fail)
    assert set(pins(simple).values()) == {None}


def test_more_titles_than_a_statement_may_have_variables(owner: Owner, simple: World) -> None:
    root = next(iter(simple.kinds))
    with simple.sessions.begin() as db:
        connection = db.connection().connection.driver_connection
        assert isinstance(connection, sqlite3.Connection)
        connection.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 100)
    ids = []
    for n in range(150):
        title, _ = simple.title()
        ids.append(title)
        simple.add(Video(f"{n}.mkv", root, [(title, None)]))
    other = simple.profile(OTHER)
    assert pick(owner, ids, other)["picks"] == 150
    assert set(pins(simple).values()) == {other}
    with simple.sessions.begin() as db:
        db.execute(update(MediaFile).values(coverage_stale=False))
    assert pick(owner, {"kind": "movie"}, None)["titles"] == 150
