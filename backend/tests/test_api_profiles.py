"""Profiles, their folders and what a change of one would do, as the web pages get and edit them."""

import json
import random
import sqlite3
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import closing, suppress
from dataclasses import asdict
from functools import partial
from pathlib import Path
from threading import Barrier, Thread
from typing import Any

import pytest
from sqlalchemy import func, select, update

from api import config_in, service_of, sessions_of, signed_in
from home import API, Owner
from library_db import before_statement
from submon.db.models import (
    CheckState,
    Event,
    Health,
    Identity,
    MediaFile,
    Profile,
    ProfileAssignment,
    ProfileRule,
    Root,
)
from submon.kinds import Form, Match, MediaKind
from submon.library.roots import set_health
from submon.names.tags import base_of, known_languages
from submon.profiles.coverage import load_policy
from submon.profiles.evaluate import evaluate
from submon.profiles.model import Policy, Rule
from world import (
    ENGLISH,
    FAMILY,
    OTHER,
    SPANISH,
    STRICT,
    SWEDISH,
    Beside,
    Video,
    World,
    facts_of,
    fill_at_random,
)

ENGLISH_INSIDE = ("en", Form.FULL, True)
WORST_FIRST = ["missing", "unknown", "external", "embedded", "both", "not_needed"]


@pytest.fixture
def owner(tmp_path: Path) -> Iterator[Owner]:
    with signed_in(config_in(tmp_path)) as client:
        yield Owner(client)


@pytest.fixture
def world(owner: Owner, tmp_path: Path) -> World:
    world = World(sessions_of(owner.client), tmp_path)
    with world.sessions.begin() as db:
        db.execute(update(Profile).values(is_default=False))
    return world


@pytest.fixture
def simple(world: World) -> World:
    """A folder of films, one of shows, and the default profile for English and Swedish."""
    world.root()
    world.root(MediaKind.SERIES)
    world.profile(Policy((ENGLISH, SWEDISH)), default=True)
    return world


def as_body(policy: Policy, **values: object) -> dict[str, Any]:
    return {**asdict(policy), "rules": [asdict(rule) for rule in policy.rules], **values}


def item(owner: Owner, id: int | None) -> dict[str, Any]:
    [found] = [each for each in owner.get("/profiles")["items"] if each["id"] == id]
    return found


def save(owner: Owner, id: int | None, **values: Any) -> dict[str, Any]:
    """Changes only what is given, as the page does, which sends back everything."""
    now = item(owner, id)
    kept = ("name", "version", "rules", "count_text", "count_picture", "hearing_impaired")
    answer: dict[str, Any] = owner.ask("PUT", f"/profiles/{id}", {name: now[name] for name in kept} | values)
    return answer


def put_folders(owner: Owner, id: int | None, *folders: tuple[int, str], **how: Any) -> Any:
    version = how.pop("version", None) or item(owner, id)["version"]
    chosen = [{"root_id": root, "folder": folder} for root, folder in folders]
    return owner.ask("PUT", f"/profiles/{id}/folders", {"version": version, "folders": chosen}, **how)


def stale(world: World) -> list[int]:
    with world.sessions() as db:
        return list(db.scalars(select(MediaFile.id).where(MediaFile.coverage_stale).order_by(MediaFile.id)))


def events(world: World) -> list[tuple[str, dict[str, Any]]]:
    with world.sessions() as db:
        rows = db.scalars(select(Event).order_by(Event.id)).all()
        assert {row.actor for row in rows} <= {"owner"}
        return [(row.kind, row.detail) for row in rows]


def everything(world: World) -> list[str]:
    with world.sessions() as db:
        connection = db.connection().connection.driver_connection
        assert isinstance(connection, sqlite3.Connection)
        return list(connection.iterdump())


def wakes(owner: Owner) -> bool:
    """Whether the worker was woken since this was last asked."""
    wake = service_of(owner.client).worker._wake
    woken = wake.is_set()
    wake.clear()
    return woken


def test_list(owner: Owner, simple: World) -> None:
    films, shows = simple.kinds
    kids = simple.profile(OTHER)
    simple.assign(films, "Kids", kids)
    simple.assign(films, "Kid", kids)
    simple.assign(shows, "", kids)
    show, [first, second] = simple.title(MediaKind.SERIES, 2)
    simple.add(Video("Show/1.mkv", shows, [(show, first), (show, second)]))
    simple.add(Video("Show/2.mkv", shows, [(show, None)]))
    film = simple.film(path="Kids/Film/Film.mkv")
    simple.add(Video("Kids/Film/Film 4K.mkv", films, film.places))
    simple.film(path="Kids/Gone.mkv", gone=True)
    simple.film(path="Kids 2/Film.mkv")
    simple.film(path="Kids.mkv")
    simple.refresh()

    answer = owner.get("/profiles")
    assert (answer["total"], answer["page"], answer["pages"]) == (3, 1, 1)
    default, first_made, other = answer["items"]
    assert (default["id"], default["is_default"]) == (simple.default, True)
    assert (default["movies"], default["series"], default["folders"]) == (2, 0, [])
    assert (first_made["id"], first_made["is_default"], first_made["name"]) == (1, False, "Default")
    assert other == {
        "id": kids,
        "name": "Profile 1",
        "version": 2,
        "is_default": False,
        "count_text": True,
        "count_picture": False,
        "hearing_impaired": "accept",
        "rules": [
            {"language": "sv", "choices": ["sv"], "required": True, "unless_audio": True},
            {"language": "en", "choices": ["en"], "required": True, "unless_audio": False},
        ],
        "folders": [
            {"root_id": films, "folder": "Kid", "videos": 0},
            {"root_id": films, "folder": "Kids", "videos": 2},
            {"root_id": shows, "folder": "", "videos": 2},
        ],
        "movies": 1,
        "series": 1,
    }


def test_create(owner: Owner, simple: World) -> None:
    simple.film()
    simple.refresh()
    wakes(owner)
    made = owner.ask("POST", "/profiles", as_body(FAMILY, name="  Family \n"), status=201)
    assert (made["name"], made["version"], made["is_default"], made["movies"]) == ("Family", 1, False, 0)
    assert made == item(owner, made["id"])
    with simple.sessions() as db:
        assert load_policy(db, made["id"]) == FAMILY
    assert stale(simple) == []
    assert wakes(owner)
    assert events(simple) == [
        ("profile_created", {"type": "profile", "profile_id": made["id"], "name": "Family"})
    ]

    nothing = owner.ask("POST", "/profiles", as_body(Policy(()), name="Nothing"), status=201)
    assert nothing["rules"] == []
    twice = as_body(Policy((SPANISH,)), name="Twice")
    twice["rules"][0]["choices"] = ["es-ES", "es", "es-ES"]
    made = owner.ask("POST", "/profiles", twice, status=201)
    assert made["rules"][0]["choices"] == ["es-ES", "es"]


@pytest.mark.parametrize("name", ["family", " FAMILY ", "Café", "Cafe\u0301", "CAFÉ"])
def test_a_name_is_taken_once(owner: Owner, simple: World, name: str) -> None:
    for each in ("Family", "Café"):
        owner.ask("POST", "/profiles", as_body(FAMILY, name=each), status=201)
    before = everything(simple)
    owner.refused("POST", "/profiles", as_body(FAMILY, name=name), 409, "name_taken")
    body = as_body(Policy((ENGLISH,)), name=name, version=2)
    owner.refused("PUT", f"/profiles/{simple.default}", body, 409, "name_taken")
    assert everything(simple) == before


def test_own_name_in_another_case(owner: Owner, simple: World) -> None:
    assert save(owner, simple.default, name="PROFILE 0")["name"] == "PROFILE 0"


@pytest.mark.parametrize("name", ["", "  ", "x" * 101, "\ud800", None])
def test_a_bad_name(owner: Owner, simple: World, name: str | None) -> None:
    for method, path in (("POST", "/profiles"), ("PUT", f"/profiles/{simple.default}")):
        body = json.dumps(as_body(FAMILY, name=name, version=2))
        answer = owner.client.request(
            method, f"{API}{path}", content=body, headers={"Content-Type": "application/json"}
        )
        assert (answer.status_code, answer.json()["error"]["code"]) == (422, "invalid_request")
    owner.ask("POST", "/profiles", as_body(FAMILY, name="x" * 100), status=201)


def rule(language: str, *choices: str) -> dict[str, object]:
    return {"language": language, "choices": choices, "required": True, "unless_audio": False}


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"rules": [rule("en", "en"), rule("sv", "sv"), rule("en", "en")]}, "duplicate_language"),
        ({"rules": [rule("es", "es", "pt-BR")]}, "other_language"),
        ({"rules": [rule("es")]}, "no_choices"),
        ({"rules": [rule("xx", "xx")]}, "unknown_language"),
        ({"rules": [rule("es-419", "es-419")]}, "unknown_language"),
        ({"rules": [rule("es", "es-XX")]}, "unknown_language"),
        ({"count_text": False, "count_picture": False}, "nothing_counted"),
        ({"hearing_impaired": "maybe"}, "invalid_request"),
        ({"rules": None}, "invalid_request"),
    ],
)
def test_a_policy_that_makes_no_sense(
    owner: Owner, simple: World, change: dict[str, object], code: str
) -> None:
    before = everything(simple)
    body = as_body(FAMILY, name="New", version=2) | change
    requests = {
        ("POST", "/profiles"),
        ("PUT", f"/profiles/{simple.default}"),
        ("POST", f"/profiles/{simple.default}/preview"),
    }
    for method, path in requests:
        assert owner.refused(method, path, body, 422, code)
    assert everything(simple) == before


@pytest.mark.parametrize("left_out", ["name", "rules", "count_text", "hearing_impaired", "version"])
def test_nothing_is_left_out_of_a_change(owner: Owner, simple: World, left_out: str) -> None:
    body = as_body(FAMILY, name="New", version=2)
    del body[left_out]
    message = owner.refused("PUT", f"/profiles/{simple.default}", body, 422, "invalid_request")
    assert left_out in message


def by_status(rows: list[dict[str, Any]]) -> dict[str, dict[str, int]]:
    names = ("embedded", "external", "missing", "unknown", "not_needed")
    return {row["language"]: {name: row[name] for name in names} for row in rows}


def expected_counts(world: World, profile: int | None) -> dict[str, dict[str, int]]:
    """Worked out one by one from what the test put in."""
    assert profile is not None
    found = {}
    for each in world.policies[profile].rules:
        counts: Counter[str] = Counter()
        for (_, of, language, status), count in world.videos_by_status().items():
            if (of, language) == (profile, each.language):
                counts["embedded" if status == "both" else status] += count
        found[each.language] = {
            name: counts[name] for name in ("embedded", "external", "missing", "unknown", "not_needed")
        }
    return found


@pytest.mark.parametrize(
    "policy",
    [
        Policy((SPANISH, Rule("de", ("de",)), Rule("sv", ("sv",), unless_audio=True))),
        Policy((SWEDISH, ENGLISH, SPANISH), count_picture=False),
        STRICT,
        Policy(()),
    ],
)
def test_preview_equals_the_result_after_saving(owner: Owner, world: World, policy: Policy) -> None:
    fill_at_random(world)
    world.refresh()
    family = world.default
    assert family is not None
    before = expected_counts(world, family)
    impact = owner.ask("POST", f"/profiles/{family}/preview", as_body(policy))
    assert impact["title"] is None
    assert list(by_status(impact["now"])) == ["en", "es", "sv"]
    assert by_status(impact["now"]) == before

    save(owner, family, **as_body(policy))
    world.policies[family] = policy
    world.refresh()
    world.check()
    after = expected_counts(world, family)
    assert by_status(impact["after"]) == after
    assert list(by_status(impact["after"])) == [each.language for each in policy.rules]
    assert policy.rules == () or any(sum(counts.values()) for counts in after.values())
    assert owner.ask("POST", f"/profiles/{family}/preview", as_body(policy))["now"] == impact["after"]


def test_preview_writes_nothing(owner: Owner, simple: World, tmp_path: Path) -> None:
    title = simple.film().places[0][0]
    simple.refresh()
    before = everything(simple)
    body = as_body(FAMILY, title_id=title)
    with closing(sqlite3.connect(tmp_path / "config/submon.db")) as other:
        other.execute("BEGIN IMMEDIATE")
        # It would wait 30 s for the other one if it wanted to write.
        answer = owner.ask("POST", f"/profiles/{simple.default}/preview", body)
    assert answer["title"][0]["missing"] == 1
    assert everything(simple) == before


def test_preview_for_a_movie(owner: Owner, simple: World) -> None:
    other = simple.profile(OTHER)
    films = next(iter(simple.kinds))
    film = simple.film(
        inside=[ENGLISH_INSIDE, ("es", Form.FORCED, True)], beside=[Beside("es-ES")], picked=other
    )
    [(title, _)] = film.places
    simple.refresh()
    path = f"/profiles/{simple.default}/preview"

    def shown(policy: Policy) -> list[tuple[Any, ...]]:
        rows = owner.ask("POST", path, as_body(policy, title_id=title))["title"]
        names = ("language", "required", "status", "reason", "choice")
        assert all(sum(by_status([row])[row["language"]].values()) == 1 for row in rows)
        return [tuple(row[name] for name in names) for row in rows]

    assert shown(FAMILY) == [
        ("en", True, "embedded", "present", "en"),
        ("es", True, "external", "present", "es-ES"),
        ("sv", False, "missing", "none", None),
    ]
    spoken = Policy((Rule("en", ("en",), unless_audio=True), Rule("es", ("es-419",))))
    assert shown(spoken) == [
        ("en", True, "not_needed", "audio", None),
        ("es", True, "missing", "other_variant", None),
    ]
    # A second file, whose worse status counts.
    simple.add(Video("Film/Film 2.mkv", films, film.places, read="pending"))
    assert shown(FAMILY) == [
        ("en", True, "unknown", "not_read", None),
        ("es", True, "unknown", "not_read", None),
        ("sv", False, "missing", "none", None),
    ]


def test_preview_for_any_title(owner: Owner, world: World) -> None:
    fill_at_random(world)
    world.refresh()
    policy = Policy((SPANISH, Rule("en", ("en",), unless_audio=True)), count_picture=False)
    files: dict[tuple[int, tuple[int | None, int | None]], list[Video]] = {}
    for video in world.videos:
        for title, episode in video.places:
            own = video.id if world.kinds[video.root] is MediaKind.SERIES and episode is None else None
            files.setdefault((title, (episode, own)), []).append(video)
    titles = {title for title, _ in files}
    shows = {title for title, (episode, _) in files if episode}
    chosen = shows | set(random.Random(1).sample(sorted(titles - shows), 40))
    for title in chosen:
        rows = owner.ask("POST", "/profiles/1/preview", as_body(policy, title_id=title))["title"]
        assert [row["language"] for row in rows] == ["es", "en"]
        for place, row in enumerate(rows):
            # Of each video the files with its worst status, any of which can give the reason.
            worst = []
            for (of, _), videos in files.items():
                counted = [video for video in videos if not video.gone]
                if of == title and counted:
                    outcomes = [evaluate(facts_of(video), policy)[place] for video in counted]
                    status = min((each.status for each in outcomes), key=WORST_FIRST.index)
                    worst.append([each for each in outcomes if each.status == status])
            counts = Counter("embedded" if of[0].status == "both" else str(of[0].status) for of in worst)
            assert by_status([row])[row["language"]] == {
                name: counts[name] for name in ("embedded", "external", "missing", "unknown", "not_needed")
            }
            if len(worst) == 1:
                shown = (row["status"], row["reason"], row["choice"])
                assert shown in {(each.status, each.reason, each.choice) for each in worst[0]}
            else:
                assert (row["status"], row["reason"], row["choice"]) == (None, None, None)


def test_preview_counts_only_what_the_coverage_counts(owner: Owner, simple: World) -> None:
    films = next(iter(simple.kinds))
    film = simple.film(beside=[Beside("en")])
    simple.add(Video("Film/gone.mkv", films, film.places, gone=True))
    simple.add(Video("Film/new.mkv", films, film.places, identity=Identity.PENDING))
    simple.refresh()
    body = as_body(Policy((ENGLISH,)), title_id=film.places[0][0])

    def row() -> dict[str, Any]:
        found: dict[str, Any] = owner.ask("POST", f"/profiles/{simple.default}/preview", body)["title"][0]
        return found

    assert (row()["status"], row()["external"]) == ("external", 1)
    with simple.sessions.begin() as db:
        root = db.get_one(Root, films)
        set_health(db, root, Health.UNAVAILABLE, "gone")
    assert (row()["status"], row()["reason"], sum(by_status([row()])["en"].values())) == (None, None, 0)


def test_unknown_ids(owner: Owner, simple: World) -> None:
    body = as_body(FAMILY, name="New", version=1)
    for method, path, sent in (
        ("PUT", "/profiles/99", body),
        ("DELETE", "/profiles/99", None),
        ("POST", "/profiles/99/preview", body),
        ("PUT", "/profiles/99/folders", {"version": 1, "folders": []}),
        ("POST", f"/profiles/{simple.default}/preview", body | {"title_id": 99}),
    ):
        owner.refused(method, path, sent, 404, "not_found")


def test_a_stale_version_is_refused(owner: Owner, simple: World) -> None:
    films = next(iter(simple.kinds))
    version = item(owner, simple.default)["version"]
    assert save(owner, simple.default, name="Mine")["version"] == version + 1
    assert put_folders(owner, simple.default, (films, "A"))["version"] == version + 2
    # Also when nothing is different.
    assert put_folders(owner, simple.default, (films, "A"))["version"] == version + 3
    assert save(owner, simple.default)["version"] == version + 4
    before = everything(simple)
    for old in (version, version + 3, version + 5):
        body = as_body(FAMILY, name="Theirs", version=old, make_default=True)
        owner.refused("PUT", f"/profiles/{simple.default}", body, 409, "profile_changed")
        folders = {"version": old, "folders": []}
        owner.refused("PUT", f"/profiles/{simple.default}/folders", folders, 409, "profile_changed")
    assert everything(simple) == before


@pytest.mark.parametrize("what", ["profile", "folders"])
def test_somebody_else_saves_in_between(owner: Owner, simple: World, tmp_path: Path, what: str) -> None:
    films = next(iter(simple.kinds))
    wrote: list[int] = []

    def meanwhile() -> None:
        # Refused where nobody else can write any more.
        with (
            closing(sqlite3.connect(tmp_path / "config/submon.db", timeout=0)) as other,
            suppress(sqlite3.OperationalError),
            other,
        ):
            other.execute("UPDATE profile SET version = version + 1, name = 'Theirs' WHERE is_default")
            wrote.append(number)

    for number in range(1, 60):
        with simple.sessions.begin() as db:
            db.execute(update(Profile).where(Profile.is_default).values(name="Before"))
        version = item(owner, simple.default)["version"]
        if what == "profile":
            path, body = "", as_body(FAMILY, name="Mine", version=version)
        else:
            chosen = [{"root_id": films, "folder": f"{number}"}]
            path, body = "/folders", {"version": version, "folders": chosen}
        with before_statement(simple.sessions, number, meanwhile) as seen:
            answer = owner.client.put(f"{API}/profiles/{simple.default}{path}", json=body)
        assert answer.status_code == (409 if number in wrote else 200), number
        assert item(owner, simple.default)["version"] == version + 1
        if len(seen) < number:
            break
    assert 0 < len(wrote) < number < 59


def test_only_a_changed_policy_marks_files(owner: Owner, simple: World) -> None:
    films = next(iter(simple.kinds))
    kids = simple.profile(OTHER)
    simple.assign(films, "Kids", kids)
    inside, outside = simple.film(path="Kids/1.mkv"), simple.film(path="Other/1.mkv")
    simple.refresh()
    wakes(owner)
    save(owner, kids, name="Kids")
    assert stale(simple) == []
    save(owner, kids, **as_body(FAMILY))
    assert stale(simple) == [inside.id]
    assert wakes(owner)
    simple.refresh()
    save(owner, simple.default, **as_body(STRICT))
    assert stale(simple) == [outside.id]


def test_another_default(owner: Owner, simple: World) -> None:
    films = next(iter(simple.kinds))
    kids, new = simple.profile(OTHER), simple.profile(FAMILY)
    simple.assign(films, "Kids", kids)
    simple.film(path="Kids/1.mkv")
    simple.film(path="Other/1.mkv", picked=kids)
    by_default = [simple.film(path="Other/2.mkv"), simple.film(path="Other/3.mkv", gone=True)]
    simple.refresh()
    before = item(owner, simple.default)

    answer = save(owner, new, make_default=True)
    assert (answer["is_default"], answer["rules"]) == (True, item(owner, new)["rules"])
    assert stale(simple) == [video.id for video in by_default]
    assert item(owner, simple.default) == before | {"is_default": False}
    simple.default = new
    simple.refresh()
    simple.check()
    [event] = events(simple)
    assert event == (
        "profile_changed",
        {"type": "profile", "profile_id": new, "name": "Profile 2", "default_before": before["name"]},
    )
    save(owner, new, make_default=True)
    # There is no way to have none.
    save(owner, new, make_default=False)
    assert item(owner, new)["is_default"]
    assert stale(simple) == []
    assert len(events(simple)) == 1


def test_files_without_a_profile_get_the_new_default(owner: Owner, world: World) -> None:
    world.root()
    film = world.film()
    world.refresh()
    assert stale(world) == []
    save(owner, 1, make_default=True)
    assert stale(world) == [film.id]


def test_one_default_when_two_requests_arrive_together(owner: Owner, simple: World) -> None:
    profiles = [simple.profile(FAMILY) for _ in range(2)]
    for _ in range(10):
        bodies = {
            id: as_body(FAMILY, name=f"{id}", version=item(owner, id)["version"], make_default=True)
            for id in profiles
        }
        together(*(partial(owner.ask, "PUT", f"/profiles/{id}", body) for id, body in bodies.items()))
        with simple.sessions() as db:
            assert db.scalars(select(Profile.id).where(Profile.is_default)).one() in profiles


def test_one_of_two_with_the_same_name(owner: Owner, simple: World) -> None:
    codes: list[int] = []

    def create(name: str) -> None:
        codes.append(owner.client.post(f"{API}/profiles", json=as_body(FAMILY, name=name)).status_code)

    for n in range(5):
        together(partial(create, f"kids {n}"), partial(create, f"KIDS {n}"))
    assert Counter(codes) == {201: 5, 409: 5}


def together(*requests: Callable[[], object]) -> None:
    ready = Barrier(len(requests))
    failed: list[BaseException] = []

    def run(request: Callable[[], object]) -> None:
        ready.wait()
        try:
            request()
        except BaseException as error:
            failed.append(error)

    threads = [Thread(target=run, args=(request,)) for request in requests]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not failed


def test_delete(owner: Owner, simple: World) -> None:
    films = next(iter(simple.kinds))
    kids = simple.profile(OTHER)
    film = simple.film(picked=kids)
    lost = simple.film(picked=kids, gone=True)
    simple.assign(films, "Kids", kids)
    simple.refresh()
    before = everything(simple)
    owner.refused("DELETE", f"/profiles/{simple.default}", None, 409, "default_profile")
    owner.refused("DELETE", f"/profiles/{kids}", None, 409, "profile_assigned")
    assert everything(simple) == before
    put_folders(owner, kids)
    owner.refused("DELETE", f"/profiles/{kids}", None, 409, "profile_assigned")
    owner.ask("PATCH", f"/titles/{film.places[0][0]}", {"profile_id": None})
    simple.refresh()
    wakes(owner)

    owner.ask("DELETE", f"/profiles/{kids}", status=204)
    assert wakes(owner)
    assert stale(simple) == [lost.id]
    film.picked = lost.picked = None
    simple.folders.clear()
    simple.refresh()
    simple.check()
    assert kids not in [each["id"] for each in owner.get("/profiles")["items"]]
    with simple.sessions() as db:
        assert db.scalar(select(func.count()).where(ProfileRule.profile_id == kids)) == 0
    assert events(simple)[-1] == (
        "profile_deleted",
        {"type": "profile", "profile_id": kids, "name": "Profile 1"},
    )


def test_folders(owner: Owner, simple: World) -> None:
    films, shows = simple.kinds
    other_films = simple.root()
    kids = simple.profile(OTHER)
    inside = simple.film(path="Kids/Teens/1.mkv")
    simple.film(path="Other/1.mkv")
    elsewhere = simple.film(root=other_films, path="Kids/Teens/1.mkv")
    title, [first] = simple.title(MediaKind.SERIES, 1)
    episode = simple.add(Video("Show/1.mkv", shows, [(title, first)]))
    simple.refresh()
    wakes(owner)

    answer = put_folders(owner, kids, (films, "Kids//Teens/"), (films, "./Kids/Teens"), (shows, ""))
    assert answer["folders"] == [
        {"root_id": films, "folder": "Kids/Teens", "videos": 1},
        {"root_id": shows, "folder": "", "videos": 1},
    ]
    assert answer == item(owner, kids)
    assert wakes(owner)
    assert elsewhere.id not in stale(simple)
    assert {inside.id, episode.id} <= set(stale(simple))
    simple.folders = {(films, "Kids/Teens"): kids, (shows, ""): kids}
    simple.refresh()
    simple.check()

    answer = put_folders(owner, kids, (shows, ""), (other_films, " Ünïcode "))
    assert [(each["folder"], each["videos"]) for each in answer["folders"]] == [("", 1), (" Ünïcode ", 0)]
    assert episode.id not in stale(simple)
    assert {inside.id, elsewhere.id} <= set(stale(simple))
    simple.folders = {(shows, ""): kids}
    simple.refresh()
    simple.check()
    put_folders(owner, kids, (other_films, " Ünïcode "), (shows, "."))
    assert stale(simple) == []

    about = {"type": "profile", "profile_id": kids, "name": "Profile 1"}
    teens = {"root_id": films, "root": "Films", "folder": "Kids/Teens"}
    everything_of = {"root_id": shows, "root": "Films", "folder": ""}
    added = {"root_id": other_films, "root": "Films", "folder": " Ünïcode "}
    assert events(simple) == [
        ("profile_folders_changed", about | {"added": [teens, everything_of], "removed": []}),
        ("profile_folders_changed", about | {"added": [added], "removed": [teens]}),
    ]


@pytest.mark.parametrize("folder", ["/Kids", "//Kids", "/", "..", "../films2", "Kids/../..", "a/..", "a\0b"])
def test_a_folder_outside_its_root(owner: Owner, simple: World, folder: str) -> None:
    films = next(iter(simple.kinds))
    before = everything(simple)
    answer = put_folders(owner, simple.default, (films, "Fine"), (films, folder), status=422)
    assert answer["error"]["code"] == "folder_outside"
    assert everything(simple) == before


def test_a_folder_of_an_unknown_root(owner: Owner, simple: World) -> None:
    answer = put_folders(owner, simple.default, (99, "Kids"), status=422)
    assert answer["error"]["code"] == "root_not_found"


def test_folders_are_counted_together(owner: Owner, simple: World) -> None:
    films, shows = simple.kinds
    paths = ("A/1.mkv", "A/B/2.mkv", "A.mkv", "A0/3.mkv", "A b/4.mkv", "Ünï_%/5.mkv", "x.mkv")
    for path in paths:
        simple.film(path=path)
    simple.film(path="A/gone.mkv", gone=True)
    with simple.sessions.begin() as db:
        db.execute(update(MediaFile).where(MediaFile.path == "x.mkv").values(raw_path=b"\xff/6.mkv"))

    def statements() -> int:
        with before_statement(simple.sessions, 0, lambda: None) as seen:
            owner.get("/profiles")
        return len(seen)

    put_folders(owner, simple.default, (films, "A"))
    before = statements()
    wanted = {"": 7, "A": 2, "A/B": 1, "A b": 1, "Ünï_%": 1, "A/B/2.mkv": 0, "B": 0}
    put_folders(owner, simple.default, *((films, folder) for folder in wanted), (shows, ""), (shows, "A"))
    folders = item(owner, simple.default)["folders"]
    found = {(each["root_id"], each["folder"]): each["videos"] for each in folders}
    assert found == {(films, name): count for name, count in wanted.items()} | {
        (shows, ""): 0, (shows, "A"): 0,
    }  # fmt: skip
    assert statements() == before


def test_a_folder_that_another_profile_has(owner: Owner, simple: World) -> None:
    films, shows = simple.kinds
    kids = simple.profile(OTHER)
    put_folders(owner, kids, (films, "Kids"))
    before = everything(simple)
    answer = put_folders(owner, simple.default, (shows, "Kids"), (films, "Kids/"), status=409)
    assert answer["error"]["code"] == "folder_taken"
    assert "Profile 1" in answer["error"]["message"]
    assert everything(simple) == before
    put_folders(owner, simple.default, (shows, "Kids"), (films, "Kids/Teens"), (films, "kids"))
    with simple.sessions() as db:
        assert db.scalar(select(func.count(ProfileAssignment.id))) == 4


def test_folders_of_a_root_that_is_away(owner: Owner, simple: World) -> None:
    films = next(iter(simple.kinds))
    simple.film(path="Kids/1.mkv")
    with simple.sessions.begin() as db:
        db.execute(update(Root).values(health=Health.UNAVAILABLE))
    assert put_folders(owner, simple.default, (films, "Kids"))["folders"][0]["videos"] == 1


def test_what_changed_is_an_event(owner: Owner, simple: World) -> None:
    kids = simple.profile(FAMILY)
    about = {"type": "profile", "profile_id": kids, "name": "Kids"}
    spanish = Rule("es", ("es",))
    save(owner, kids, name="Kids")
    save(owner, kids)
    save(owner, kids, **as_body(Policy((spanish, Rule("de", ("de",)), ENGLISH), count_picture=False)))
    save(owner, kids, **as_body(Policy((ENGLISH, spanish, Rule("de", ("de",))), count_picture=False)))
    assert events(simple) == [
        ("profile_changed", about | {"name_before": "Profile 1"}),
        (
            "profile_changed",
            about
            | {
                "languages_added": ["de"],
                "languages_removed": ["sv"],
                "languages_changed": ["es"],
                "order": ["es", "de", "en"],
                "options": {"count_picture": False},
            },
        ),
        ("profile_changed", about | {"order": ["en", "es", "de"]}),
    ]
    page = owner.get("/activity", type="profile")
    assert [each["kind"] for each in page["items"]] == ["profile_changed"] * 3
    assert page["items"][0]["detail"] == about | {"order": ["en", "es", "de"]}
    assert owner.get("/activity", kind="profile_changed")["total"] == 3


def test_languages(owner: Owner, world: World) -> None:
    fill_at_random(world)
    answer = owner.get("/languages")
    assert answer["total"] == len(answer["items"]) == len(known_languages())
    found = {each["code"]: each for each in answer["items"]}
    assert list(found) == known_languages()
    counts: Counter[str] = Counter()
    for video in world.videos:
        if not video.gone:
            facts = facts_of(video)
            counts.update({base_of(tag) for tag in (*facts.audio, *(s.language for s in facts.subs)) if tag})
    assert {code: each["files"] for code, each in found.items() if each["files"]} == counts
    assert set(counts) == {"en", "es", "sv"}
    assert found["sv"] == {
        "code": "sv",
        "name": "Swedish",
        "variants": [{"code": "sv", "name": "Swedish"}],
        "files": counts["sv"],
    }
    assert found["es"]["name"] == "Spanish"
    assert found["es"]["variants"] == [
        {"code": "es", "name": "Spanish, region unknown"},
        {"code": "es-ES", "name": "European Spanish"},
        {"code": "es-419", "name": "Latin American Spanish"},
    ]
    for each in answer["items"]:
        assert Rule(each["code"], tuple(variant["code"] for variant in each["variants"]))


@pytest.mark.parametrize(
    ("video", "counts"),
    [
        ({"audio": [("de", "Commentary by the director")]}, False),
        ({"audio": [("de", None), ("de", "Commentary")]}, True),
        ({"inside": [("de", Form.FORCED, True)]}, True),
        ({"inside": [("de", Form.FULL, True)], "read": "partial"}, True),
        ({"inside": [("de", Form.FULL, True)], "read": "older"}, False),
        ({"inside": [("de", Form.FULL, True)], "identity": Identity.UNKNOWN}, True),
        ({"inside": [("de", Form.FULL, True)], "gone": True}, False),
        ({"beside": [Beside("de")], "read": "pending"}, True),
        ({"beside": [Beside("de", match=Match.POSSIBLE)]}, False),
        ({"beside": [Beside("de", state=CheckState.PENDING)]}, False),
        ({"beside": [Beside("de", gone=True)]}, False),
    ],
)
def test_which_files_have_a_language(owner: Owner, world: World, video: dict[str, Any], counts: bool) -> None:
    world.root()
    world.film(**video)
    [german] = [each for each in owner.get("/languages")["items"] if each["code"] == "de"]
    assert german["files"] == counts
