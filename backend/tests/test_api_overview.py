"""Counts, squares, history and activity, as the web pages get them."""

from collections import Counter
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import insert, select, update

from api import config_in, sessions_of, signed_in
from home import Owner
from submon.db.models import (
    Actor,
    CoverageDay,
    Episode,
    Event,
    Health,
    Identity,
    MediaFile,
    MediaServer,
    Profile,
    Root,
    Scan,
    ScanState,
    SubtitleFile,
)
from submon.kinds import Form, MediaKind
from submon.library.roots import set_health
from submon.profiles.assign import pick_profile
from submon.profiles.coverage import Tally, record_day
from submon.profiles.model import Policy, Status
from world import ENGLISH, FAMILY, NOW, SWEDISH, Beside, Video, World, fill_at_random

ENGLISH_INSIDE = ("en", Form.FULL, True)
SEGMENTS = ("embedded", "external", "missing", "unknown")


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
    """One profile for English and Swedish, a folder of films and one of shows."""
    world.root()
    world.root(MediaKind.SERIES)
    world.profile(Policy((ENGLISH, SWEDISH)), default=True)
    return world


def test_drill_down_matches_overview(owner: Owner, world: World) -> None:
    fill_at_random(world)
    world.refresh()
    expected = Counter[tuple[str, int, str, str]]()
    for (kind, profile, language, status), count in world.videos_by_status(required=True).items():
        expected[kind, profile, language, "embedded" if status == "both" else status] += count
    seen = 0
    for profile in (None, *world.policies):
        scope = {} if profile is None else {"profile": profile}
        whole = owner.get("/overview", **scope)["languages"]
        assert whole
        for kind in MediaKind:
            languages = owner.get("/overview", kind=kind, **scope)["languages"]
            assert [each["language"] for each in languages] == [each["language"] for each in whole]
            for counts, both in zip(languages, whole, strict=True):
                assert counts[kind] == both[kind]
                for segment in SEGMENTS:
                    linked = {**scope, "kind": kind, "lang": counts["language"], "show": segment}
                    answer = owner.get("/titles", **linked)
                    assert counts[segment] == answer["videos"] == answer["kinds"][kind]["videos"]
                    items = answer["items"]
                    for page in range(2, answer["pages"] + 1):
                        items += owner.get("/titles", page=page, **linked)["items"]
                    assert len(items) == answer["total"]
                    assert sum(item["matching"] for item in items) == answer["videos"]
                    if kind == "movie":
                        assert answer["total"] == counts[segment]
                    # What the cells of these rows say.
                    cells = [
                        each[segment]
                        for item in items
                        for each in item["languages"]
                        if each["language"] == counts["language"] and each["required"]
                    ]
                    assert sum(cells) == counts[segment]
                    if profile is not None:
                        assert counts[segment] == expected[kind, profile, counts["language"], segment]
                    seen += counts[segment]
                atlas = owner.get("/atlas", kind=kind, lang=counts["language"], **scope)
                assert atlas["pages"] == 1
                for segment in SEGMENTS:
                    assert sum(item[segment] for item in atlas["items"]) == counts[segment]
    assert seen > 1000


def test_percent_never_rounds_up_to_100() -> None:
    assert (
        Tally.of({Status.EMBEDDED: 500, Status.BOTH: 400, Status.EXTERNAL: 99, Status.MISSING: 1}).percent
        == 99
    )
    assert Tally.of({Status.EXTERNAL: 999, Status.UNKNOWN: 1}).percent == 99
    assert Tally.of({Status.BOTH: 1000, Status.NOT_NEEDED: 5}).percent == 100
    assert Tally.of({Status.MISSING: 3}).percent == 0
    assert Tally.of({}).percent is None
    assert Tally.of({Status.NOT_NEEDED: 3}).percent is None


def test_overview_without_videos(owner: Owner) -> None:
    empty = {"embedded": 0, "external": 0, "missing": 0, "unknown": 0, "not_needed": 0, "percent": None}
    answer = owner.get("/overview")
    assert answer["languages"] == [{"language": "en", **empty, "movie": empty, "series": empty}]
    assert answer["left_out"] == {"unavailable": 0, "unidentified": 0, "unassigned": 0}
    assert answer["attention"] == []


def test_overview(owner: Owner, simple: World) -> None:
    films, shows = simple.kinds
    simple.film(inside=[ENGLISH_INSIDE], beside=[Beside("en")])
    simple.film(beside=[Beside("sv")])
    title, [first, _] = simple.title(MediaKind.SERIES, 2)
    simple.add(Video("A/1.mkv", shows, [(title, first)], inside=[ENGLISH_INSIDE]))
    simple.add(Video("new.mkv", films, [], identity=Identity.PENDING))
    family = simple.profile(FAMILY)
    simple.refresh()
    answer = owner.get("/overview")
    english, swedish, spanish = answer["languages"]
    # The languages of the default profile come first. An optional one is not a part of the coverage.
    assert (english["language"], swedish["language"], spanish["language"]) == ("en", "sv", "es")
    assert (english["embedded"], english["external"], english["missing"], english["percent"]) == (2, 0, 1, 66)
    assert (english["movie"]["percent"], english["series"]["percent"]) == (50, 100)
    assert (swedish["external"], swedish["missing"], swedish["percent"]) == (1, 2, 33)
    assert spanish["percent"] is None
    assert answer["left_out"]["unidentified"] == 1
    assert [each["language"] for each in owner.get("/overview", profile=family)["languages"]] == ["en", "es"]


def test_attention(owner: Owner, simple: World) -> None:
    films, shows = simple.kinds
    film = simple.film(read="failed", beside=[Beside(None, reason="mixed"), Beside(None, reason="too_short")])
    simple.film(read="partial")
    simple.add(Video("who.mkv", films, [], identity=Identity.UNKNOWN, read="failed"))
    with simple.sessions.begin() as db:
        mixed = update(SubtitleFile).where(SubtitleFile.review_reason == "mixed")
        db.execute(mixed.values(needs_review=True))
        for days, kind, type in ((1, "replaced", "video"), (1, "replaced", "subtitle"), (2, "gone", "video"),
                                 (30, "replaced", "video")):  # fmt: skip
            at = datetime.now(UTC) - timedelta(days=days)
            detail = {"type": type, "path": "x"}
            db.add(Event(at=at, kind=kind, actor=Actor.SCHEDULE, media_file_id=film.id, detail=detail))
        set_health(db, db.get_one(Root, shows), Health.UNAVAILABLE, "It is empty.")
        db.add(Scan(root_id=films, state=ScanState.NEEDS_CONFIRMATION, started_by=Actor.OWNER))
        db.execute(update(MediaServer).values(problem="No answer.", problem_code="unreachable"))
    simple.refresh()
    found = {item["code"]: item for item in owner.get("/overview")["attention"]}
    assert [(code, item["count"], item["root_id"]) for code, item in found.items()] == [
        ("server_problem", 1, None),
        ("scan_to_confirm", 1, films),
        ("folder_unavailable", 1, shows),
        ("unreadable_videos", 3, None),
        ("unknown_videos", 1, None),
        ("unknown_languages", 1, None),
        ("replaced_videos", 1, None),
    ]
    assert found["server_problem"]["problem"] == "unreachable"
    assert found["folder_unavailable"]["name"] == "Films"
    # Each number is that of the list behind it.
    assert owner.get("/review", tab="unreadable_videos")["total"] == 3
    assert owner.get("/review", tab="unknown_videos")["total"] == 1
    assert owner.get("/review", tab="language")["total"] == 1
    since = found["replaced_videos"]["since"]
    assert owner.get("/activity", kind="replaced", type="video", **{"from": since})["total"] == 1


def test_atlas_of_shows(owner: Owner, simple: World) -> None:
    _, shows = simple.kinds
    for n in range(14):
        title, episodes = simple.title(MediaKind.SERIES, 3, name=f"Show {n:02}", year=2000 + n)
        with simple.sessions.begin() as db:
            db.execute(
                update(Episode).where(Episode.id == episodes[2]).values(season=2, number=1, name="Two")
            )
        inside = [ENGLISH_INSIDE, ("sv", Form.FULL, True)]
        simple.add(
            Video(f"{n}/1.mkv", shows, [(title, episodes[0])], inside=inside, beside=[Beside("en")]),
            Video(f"{n}/2.mkv", shows, [(title, episodes[1])], inside=inside[: 1 if n % 2 else 2]),
            Video(f"{n}/3.mkv", shows, [(title, episodes[2])], read="pending"),
            Video(f"{n}/x.mkv", shows, [(title, None)], inside=inside),
        )
    simple.refresh()
    answer = owner.get("/atlas", kind="series", lang="sv")
    assert (answer["total"], answer["pages"], len(answer["items"]), answer["language"]) == (14, 2, 12, "sv")
    show = answer["items"][1]
    assert (show["name"], show["year"], show["percent"], show["missing"]) == ("Show 01", 2001, 50, 1)
    assert [
        (season["season"], [(each["number"], each["name"], each["status"]) for each in season["episodes"]])
        for season in show["seasons"]
    ] == [(1, [(1, None, "embedded"), (2, None, "missing")]), (2, [(1, "Two", "unknown")])]
    [loose] = show["unnumbered"]
    assert (loose["status"], loose["id"], loose["number"]) == ("embedded", None, None)
    with simple.sessions() as db:
        path = select(MediaFile.path).where(MediaFile.id == loose["file_id"])
        assert db.scalars(path).one() == "1/x.mkv"
    assert show["seasons"][0]["episodes"][0]["file_id"] is None
    english = owner.get("/atlas", kind="series")
    assert english["language"] == "en"
    assert english["items"][0]["seasons"][0]["episodes"][0]["status"] == "both"

    gaps = owner.get("/atlas", kind="series", lang="sv", gaps=True)
    assert (gaps["total"], [item["name"] for item in gaps["items"]][:2]) == (7, ["Show 01", "Show 03"])
    assert owner.get("/atlas", kind="series", lang="sv", page=9)["page"] == 2


def test_atlas_of_movies(owner: Owner, simple: World, monkeypatch: pytest.MonkeyPatch) -> None:
    for name, year, have in (("B", 1999, True), ("A", 1990, False), ("C", 2003, True), ("D", None, False)):
        simple.film(name=name, year=year, inside=[ENGLISH_INSIDE] if have else [])
    simple.refresh()

    def shown(**query: object) -> list[tuple[Any, ...]]:
        answer = owner.get("/atlas", kind="movie", lang="en", **query)
        return [
            (item["decade"], item["percent"], [(movie["name"], movie["status"]) for movie in item["movies"]])
            for item in answer["items"]
        ]

    nineties = [("A", "missing"), ("B", "embedded")]
    assert shown() == [
        (2000, 100, [("C", "embedded")]), (1990, 50, nineties), (None, 0, [("D", "missing")]),
    ]  # fmt: skip
    # The percentage is that of the decade, whatever part of it is shown.
    assert shown(gaps=True) == [(1990, 50, nineties[:1]), (None, 0, [("D", "missing")])]
    monkeypatch.setattr("submon.api.routes.overview._MOVIES_PER_PAGE", 2)
    assert shown(page=1) == [(2000, 100, [("C", "embedded")]), (1990, 50, nineties[:1])]
    assert shown(page=2) == [(1990, 50, nineties[1:]), (None, 0, [("D", "missing")])]


def test_atlas_without_a_language(owner: Owner, world: World) -> None:
    with world.sessions.begin() as db:
        for profile in db.scalars(select(Profile)):
            db.delete(profile)
    answer = owner.get("/atlas")
    assert (answer["items"], answer["language"], answer["total"]) == ([], None, 0)


def test_history_equals_the_overview(owner: Owner, world: World) -> None:
    fill_at_random(world)
    world.refresh()
    with world.sessions.begin() as db:
        assert record_day(db, datetime.now().astimezone().date())
    names = (*SEGMENTS, "not_needed", "percent")
    videos = dict.fromkeys((None, *world.policies), 0)
    for profile in videos:
        for kind in (None, *MediaKind):
            scope = {name: value for name, value in (("profile", profile), ("kind", kind)) if value}
            part = kind or "whole"
            shown = {
                each["language"]: {"whole": each, **each}[part]
                for each in owner.get("/overview", **scope)["languages"]
            }
            recorded = {
                each["language"]: each["points"]
                for each in owner.get("/coverage/history", **scope)["languages"]
            }
            assert recorded.keys() == shown.keys()
            for language, points in recorded.items():
                [point] = points or [dict.fromkeys(names, 0) | {"percent": None}]
                assert [point[name] for name in names] == [shown[language][name] for name in names]
                videos[profile] += sum(point[name] for name in names[:-1])
    # Some have files with different profiles, which each count them.
    assert 0 < 2 * videos[None] < 2 * sum(count for profile, count in videos.items() if profile)


def test_history(owner: Owner, simple: World) -> None:
    family = simple.profile(FAMILY)
    [default, _] = simple.policies
    today = datetime.now().astimezone().date()
    with simple.sessions.begin() as db:
        for days, kind, profile, values in (
            (0, "movie", default, {"embedded": 1, "both": 1, "missing": 1}),
            (0, "series", default, {"external": 6}),
            (0, "movie", family, {"missing": 1}),
            (0, "movie", None, {"embedded": 1, "both": 1, "missing": 1}),
            (0, "series", None, {"external": 6}),
            (3, "movie", None, {"unknown": 1, "external": 1}),
            (40, "movie", None, {"external": 1}),
        ):
            day = {"day": today - timedelta(days=days), "language": "en", "all_profiles": profile is None}
            db.add(CoverageDay(kind=MediaKind(kind), profile_id=profile, **day, **values))
        whole = {"day": today, "kind": MediaKind.MOVIE, "all_profiles": True}
        db.add(CoverageDay(**whole, language="xx", not_needed=1))
        # Of a profile that was deleted. It is a part of what all had together.
        db.add(CoverageDay(day=today, kind=MediaKind.MOVIE, language="en", missing=50))

    def points(**query: object) -> list[tuple[int, int | None, int]]:
        answer = owner.get("/coverage/history", **query)
        [english] = [each for each in answer["languages"] if each["language"] == "en"]
        return [
            ((today - date.fromisoformat(point["day"])).days, point["percent"], point["external"])
            for point in english["points"]
        ]

    # Days without a record are left out, not shown as empty.
    assert points() == [(3, 50, 1), (0, 88, 6)]
    assert points(days=90) == [(40, 100, 1), (3, 50, 1), (0, 88, 6)]
    assert points(days=3) == [(0, 88, 6)]
    assert points(kind="series") == [(0, 100, 6)]
    assert points(profile=default) == [(0, 88, 6)]
    assert points(profile=family) == [(0, 0, 0)]
    answer = owner.get("/coverage/history")
    assert (answer["from"], answer["to"]) == (str(today - timedelta(days=29)), str(today))
    assert [each["language"] for each in answer["languages"]] == ["en", "sv", "es", "xx"]
    assert answer["languages"][1]["points"] == []


def happened(world: World, **values: Any) -> int:
    with world.sessions.begin() as db:
        standard = {"at": NOW, "kind": "added", "actor": Actor.SCHEDULE, "detail": {"type": "video"}}
        event = Event(**standard | values)
        db.add(event)
        db.flush()
        return event.id


def test_activity(owner: Owner, simple: World) -> None:
    _, shows = simple.kinds
    title, [first, _] = simple.title(MediaKind.SERIES, 2, name="Bron", year=2011)
    episode = simple.add(Video("Bron/1.mkv", shows, [(title, first)]))
    film = simple.film(name="Amélie")
    detail = {"type": "video", "path": "Bron/1.mkv"}
    replaced = happened(simple, kind="replaced", reason="size_or_time_changed", media_file_id=episode.id,
                        detail=detail)  # fmt: skip
    lost = {
        "type": "video", "path": "Bron/x.mkv", "to": [],
        "from": [{"title": "Bron", "season": 1, "episode": 9}],
    }  # fmt: skip
    unidentified = happened(simple, kind="unidentified", reason="title_corrected", actor=Actor.SERVER,
                            title_id=title, at=NOW + timedelta(hours=1), detail=lost)  # fmt: skip
    nobody = happened(
        simple, kind="gone", reason="not_found", detail={"type": "subtitle", "path": "a_b/50%.srt"}
    )
    with simple.sessions.begin() as db:
        family = simple.default
        pick_profile(db, film.places[0][0], family)
        [picked] = db.scalars(select(Event.id).where(Event.kind == "profile_picked"))

    def ids(**query: object) -> list[int]:
        answer = owner.get("/activity", **query)
        assert answer["total"] == len(answer["items"])
        return [item["id"] for item in answer["items"]]

    assert ids() == [picked, unidentified, nobody, replaced]
    items = {item["id"]: item for item in owner.get("/activity")["items"]}
    assert items[replaced] == {
        "id": replaced,
        "at": NOW.isoformat().replace("+00:00", "Z"),
        "kind": "replaced",
        "reason": "size_or_time_changed",
        "actor": "schedule",
        "file_id": episode.id,
        "place": {
            "title_id": title, "kind": "series", "name": "Bron", "year": 2011,
            "season": 1, "episode": 1, "episode_name": None,
        },
        "detail": detail,
    }  # fmt: skip
    assert (items[unidentified]["reason"], items[unidentified]["detail"]) == ("title_corrected", lost)
    assert (items[unidentified]["place"]["name"], items[unidentified]["place"]["season"]) == ("Bron", None)
    assert items[nobody]["place"] is None
    assert items[picked]["actor"] == "owner"

    assert ids(title=title) == ids(q="bron") == [unidentified, replaced]
    assert ids(q="amelie") == [picked]
    assert ids(q="50%") == ids(q="a_b") == ids(kind="gone") == ids(type="subtitle") == [nobody]
    assert ids(q="a%b") == ids(q="nothing") == ids(title=99) == []
    assert ids(kind="unidentified") == [unidentified]


def test_activity_by_local_day(owner: Owner, simple: World, monkeypatch: pytest.MonkeyPatch) -> None:
    import time

    monkeypatch.setenv("TZ", "Pacific/Auckland")
    time.tzset()
    try:
        # 12:00 UTC is midnight there, so these are two days.
        before = happened(simple, at=datetime(2026, 6, 10, 11, 59, 59, tzinfo=UTC))
        after = happened(simple, at=datetime(2026, 6, 10, 12, tzinfo=UTC))

        def ids(**query: object) -> list[int]:
            return [item["id"] for item in owner.get("/activity", **query)["items"]]

        assert ids(**{"from": "2026-06-11"}) == ids(**{"from": "2026-06-11", "to": "2026-06-11"}) == [after]
        assert ids(to="2026-06-10") == ids(**{"from": "2026-06-10", "to": "2026-06-10"}) == [before]
        assert ids(**{"from": "2026-06-10", "to": "2026-06-11"}) == [after, before]
        assert ids(**{"from": "2026-06-12", "to": "2026-06-10"}) == []
    finally:
        monkeypatch.undo()
        time.tzset()


def test_activity_in_pages(owner: Owner, simple: World) -> None:
    with simple.sessions.begin() as db:
        row = {"at": NOW, "kind": "added", "actor": Actor.SCHEDULE, "detail": {"type": "video"}}
        db.execute(insert(Event), [row] * 60)
    pages = [owner.get("/activity", page=page) for page in (1, 2, 3, 9)]
    ids = [item["id"] for page in pages[:3] for item in page["items"]]
    assert ids == sorted(ids, reverse=True)
    assert len(ids) == 60
    assert pages[3] == pages[2]


def test_every_kind_of_event_has_a_name(owner: Owner) -> None:
    """A kind that the API does not know would make the whole page fail."""
    import re

    from submon.api.schemas import EVENT_KINDS

    source = Path(__file__).parents[1] / "src" / "submon"
    code = "".join(
        (source / name).read_text()
        for name in (
            *("library/scan.py", "library/catalog.py", "profiles/assign.py"),
            *("api/routes/profiles.py", "worker/schedule.py"),
        )
    )
    given = set(re.findall(r'_News\(\s*"(\w+)"', code))
    given |= set(re.findall(r'return \("(\w+)", "\w+", detail\)', code)) | {"renamed"}
    given |= {"moved", "unidentified", "identified"} | set(re.findall(r'kind="(\w+)"', code))
    assert given == set(EVENT_KINDS)
