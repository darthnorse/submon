"""Titles, their pictures, files and lanes, and what is to review, as the web pages get them."""

import hashlib
import os
import shutil
import sqlite3
import sys
import time
import unicodedata
from collections.abc import Callable, Iterator
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, get_args

import pysubs2
import pytest
from sqlalchemy import delete, func, insert, select, update

from api import config_in, service_of, sessions_of
from fake_media_server import FakeLibrary, FakeTitle
from gen.files import later
from gen.library import die_hard, make_library
from gen.subtitles import make_cues, to_srt
from home import Home, Owner, at_home, read_server
from library_db import before_statement
from submon.api.routes import titles as titles_routes
from submon.api.schemas import UnknownReason
from submon.db.models import (
    Actor,
    CheckState,
    Episode,
    Event,
    Health,
    Identity,
    LanguageFrom,
    LanguageResult,
    MediaFile,
    MediaTitle,
    ProbeState,
    Profile,
    ProfileRule,
    Root,
    Scan,
    ScanState,
    SubtitleFile,
    SubtitleVideo,
    Track,
)
from submon.kinds import Form, Match, MediaKind
from submon.language import MAX_BYTES, DetectionReason, Ranking, detect_language
from submon.language import LanguageResult as LanguageOfText
from submon.library.folders import Looks, TooSlow
from submon.library.languages import resolve_language
from submon.library.roots import set_health
from submon.library.titles import folders_to_scan
from submon.names.fold import fold
from submon.profiles.coverage import language_of, save_policy
from submon.profiles.model import Policy, Rule
from submon.worker.schedule import request_scan
from world import ENGLISH, FAMILY, NOW, OTHER, SPANISH, SWEDISH, Beside, Video, World

ENGLISH_INSIDE = ("en", Form.FULL, True)


@pytest.fixture
def world(world: World) -> World:
    """A folder of films, and the default profile for English and Swedish."""
    world.root()
    world.profile(Policy((ENGLISH, SWEDISH)), default=True)
    return world


def test_a_scan_names_what_it_found(owner: Owner, world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    film = world.film(name="Film")
    show, episodes = world.title(MediaKind.SERIES, 3, name="Show")
    shows = world.root(MediaKind.SERIES)
    parts = [
        world.add(Video(f"Show/{number}.mkv", shows, [(show, episode)]))
        for number, episode in enumerate(episodes)
    ]
    gone = world.add(Video("Show/gone.mkv", shows, [(show, episodes[0])]))
    hour = timedelta(hours=1)

    def scanned(at: datetime, *files: int, added: int = 1) -> None:
        with world.sessions.begin() as db:
            for file in files:
                db.add(Event(at=at, kind="added", actor=Actor.SCHEDULE, media_file_id=file, detail={}))
            its = {"state": ScanState.DONE, "started_by": Actor.SCHEDULE, "added": added}
            db.add(Scan(root_id=shows, started=at - hour / 4, finished=at + hour / 4, **its))

    with world.sessions.begin() as db:
        db.execute(update(MediaFile).where(MediaFile.id == gone.id).values(missing_since=NOW))
        saved = {"at": NOW, "kind": "subtitle_saved", "actor": Actor.OWNER, "media_file_id": parts[2].id}
        db.add(Event(**saved, detail={}))
    # The film is of another folder, although it was found at the same time.
    scanned(NOW, parts[0].id, parts[0].id, gone.id, film.id)
    scanned(NOW + hour, parts[0].id, parts[1].id)
    scanned(NOW + 2 * hour, parts[0].id, added=101)
    very_many, several, one = owner.get("/scans")["items"]
    assert [each["episode_id"] for each in one["about"]] == [episodes[0]]
    [season] = several["about"]
    assert (season["title_id"], season["season"], season["episode_id"]) == (
        show,
        one["about"][0]["season"],
        None,
    )
    assert (very_many["about"], very_many["about_total"], several["about_total"]) == ([], 0, 1)


@pytest.mark.parametrize(
    "path",
    [
        "/titles", "/titles?show=missing&lang=sv", "/titles?show=missing&profile=2", "/titles/1", "/titles/2",
        "/titles/1/lanes", "/titles/2/lanes",
        "/overview", "/atlas?kind=movie&lang=sv", "/atlas?kind=series&lang=sv", "/activity?kind=replaced",
        "/activity?q=film", "/review?tab=language", "/review?tab=names", "/scans", "/roots",
        "/profiles", "/languages",
    ],
)  # fmt: skip
def test_an_answer_is_of_one_moment(owner: Owner, world: World, path: str) -> None:
    world.film(name="Film", inside=[ENGLISH_INSIDE], beside=[Beside("sv"), Beside(None, reason="mixed")])
    show, [first, second] = world.title(MediaKind.SERIES, 2, name="Show")
    shows = world.root(MediaKind.SERIES)
    world.add(Video("Show/1.mkv", shows, [(show, first)], beside=[Beside("sv")]))
    only_before = [
        world.add(Video("Show/2.mkv", shows, [(show, second)], beside=[Beside("en")])),
        world.film(name="Other film"),
    ]
    with world.sessions.begin() as db:
        db.execute(update(SubtitleFile).values(needs_review=SubtitleFile.language.is_(None)))
        db.add(Event(at=NOW, kind="added", actor=Actor.OWNER, title_id=1, detail={"type": "video"}))
        db.add(Scan(root_id=shows, state=ScanState.DONE, started_by=Actor.OWNER))

    def change(changed: bool = True) -> None:
        with world.sessions.begin() as db:
            db.execute(update(SubtitleFile).values(missing_since=None if changed else NOW))
            gone = update(MediaFile).where(MediaFile.id.in_([video.id for video in only_before]))
            db.execute(gone.values(missing_since=NOW if changed else None))
            db.execute(update(MediaFile).values(coverage_stale=True))
            db.execute(update(Event).values(kind="replaced" if changed else "added"))
            db.execute(update(MediaTitle).values(year=2001 if changed else 2000))
            db.execute(update(Scan).values(state=ScanState.NEEDS_CONFIRMATION if changed else ScanState.DONE))
            db.execute(update(Root).values(name="New" if changed else "Old"))
        world.refresh()

    change(False)
    before = owner.get(path)
    change()
    after = owner.get(path)
    assert before != after
    for number in range(1, 60):
        change(False)
        with before_statement(world.sessions, number, change) as seen:
            found = owner.get(path)
        assert found in (before, after), seen[min(number, len(seen)) - 1]
        if len(seen) < number:
            break
    assert 3 < number < 59


def names(answer: dict[str, Any]) -> list[str]:
    return [item["name"] for item in answer["items"]]


def by_language(item: dict[str, Any]) -> dict[str, str]:
    return {each["language"]: each["status"] for each in item["languages"]}


def test_die_hard_end_to_end(tmp_path: Path) -> None:
    name = "Die Hard (1988)/Die Hard (1988).mkv"
    title = FakeTitle(
        "7", "Die Hard", 1988, {"imdb": "tt0095016"}, "A tower.", files=(f"/data/films/{name}",)
    )
    libraries = [FakeLibrary("1", "Films", "movie", ("/data/films",), [title])]
    die_hard(tmp_path / "media" / "films")
    with at_home(tmp_path, libraries=libraries) as home:
        home.connect()
        home.add(confirm=True)
        wanted = Policy((Rule("en", ("en",)), Rule("es", ("es-419",)), Rule("da", ("da",))))
        with sessions_of(home.client).begin() as db:
            save_policy(db, db.scalars(select(Profile.id)).one(), wanted, version=1)
        worker = service_of(home.client).worker
        worker.start()
        try:
            deadline = time.monotonic() + 90
            while (
                any(home.get("/progress")[work] for work in ("scans", "waiting", "probes", "checks"))
                or (home.get("/progress")["evaluations"])
            ):
                assert time.monotonic() < deadline
                time.sleep(0.05)
        finally:
            worker.stop()

        [found] = home.get("/titles", q="die hard")["items"]
        assert by_language(found) == {"en": "embedded", "es": "embedded", "da": "missing"}
        shown = home.get(f"/titles/{found['id']}")
    assert (shown["name"], shown["year"], shown["summary"]) == ("Die Hard", 1988, "A tower.")
    assert shown["imdb_id"] == "tt0095016"
    [file] = shown["files"]
    assert file["state"] == "ok"
    assert [track["language"] for track in file["tracks"] if track["kind"] == "audio"] == ["en"]
    inside = [track for track in file["tracks"] if track["kind"] == "subtitle"]
    assert [(track["language"], track["is_text"]) for track in inside] == [("en", True), ("es-419", False)]
    assert [track["is_readable"] for track in inside] == [True, False]
    [beside] = file["subtitles"]
    assert (beside["language"], beside["format"], beside["language_from"]) == ("sv", "srt", "both")
    assert beside["detected"]["reason"] == "detected"
    assert [(each["language"], each["status"], each["reason"]) for each in file["languages"]] == [
        ("en", "embedded", "present"),
        ("es", "embedded", "present"),
        ("da", "missing", "none"),
    ]
    assert shown["other_languages"] == ["sv"]


def test_search(owner: Owner, world: World) -> None:
    world.film(name="Amélie", year=2001)
    world.film(name="Die Hard", imdb_id="tt0095016", path="Die Hard (1988)/Die.Hard.1988.BluRay.mkv")
    world.film(name="100% Wolf")
    world.film(name="Snake_Eyes")
    world.film(name="千と千尋の神隠し")

    def found(query: str) -> list[str]:
        return names(owner.get("/titles", q=query))

    assert found("amelie") == found("AMÉLIE") == found(" ame\u0301lie ") == ["Amélie"]
    assert found("%") == ["100% Wolf"]
    assert found("_") == ["Snake_Eyes"]
    assert found("千尋") == ["千と千尋の神隠し"]
    assert found("die.hard.1988.bluray") == found("tt0095016") == found("TT0095016") == ["Die Hard"]
    root = world.folder / "root0"
    assert found(f"{root}/Die Hard (1988)/") == found("(1988)/Die") == ["Die Hard"]
    assert found("root0") == found("tt009501") == found("\\") == []
    assert len(found("")) == len(found("  ")) == 5


def test_only_titles_with_a_present_file(owner: Owner, world: World) -> None:
    film = world.film(name="Here")
    world.film(name="Gone", gone=True)
    world.title(name="Never had one")
    assert names(owner.get("/titles")) == ["Here"]
    world.change(film, missing_since=NOW)
    assert owner.get("/titles") == {
        "items": [], "total": 0, "skip": 0, "videos": 0,
        "kinds": {"movie": {"titles": 0, "videos": 0}, "series": {"titles": 0, "videos": 0}},
    }  # fmt: skip


def ids(answer: dict[str, Any]) -> list[int]:
    return [item["id"] for item in answer["items"]]


def test_parts_make_up_the_list(owner: Owner, world: World) -> None:
    for _ in range(60):
        world.film()
    for sort in ("name", "year", "added", "closest"):
        parts = [owner.get("/titles", skip=skip, sort=sort) for skip in (0, 25, 50)]
        assert [(part["total"], part["skip"], len(part["items"])) for part in parts] == [
            (60, 0, 25), (60, 25, 25), (60, 50, 10),
        ]  # fmt: skip
        whole = ids(owner.get("/titles", limit=100, sort=sort))
        assert [id for part in parts for id in ids(part)] == whole
        assert len(set(whole)) == 60
        for skip in (60, 99, 10**30):
            last = owner.get("/titles", skip=skip, limit=7, sort=sort)
            assert (last["skip"], ids(last)) == (53, whole[53:])


def test_a_part_is_found_again_by_one_of_its_titles(owner: Owner, world: World) -> None:
    films = {name: world.film(name=name) for name in "DEFGHIJ"}
    [title] = [item["id"] for item in owner.get("/titles")["items"] if item["name"] == "H"]

    def part() -> tuple[int, str]:
        found = owner.get("/titles", at=title, before=1, skip=3, limit=3)
        return found["skip"], "".join(names(found))

    assert part() == (3, "GHI")
    for name in "ABC":
        world.film(name=name)
    assert part() == (6, "GHI")
    world.change(films["D"], missing_since=NOW)
    assert part() == (5, "GHI")
    world.change(films["H"], missing_since=NOW)
    # It is gone, so that only its place is left.
    assert part() == (3, "EFG")
    assert owner.get("/titles", at=owner.get("/titles")["items"][0]["id"], before=9)["skip"] == 0


def test_the_titles_between_two(owner: Owner, world: World) -> None:
    for name in ("One", "Two", "Three", "Four", "Five", "Six"):
        world.film(name=name, inside=[] if name == "Four" else [ENGLISH_INSIDE])
    world.refresh()
    for filters in ({}, {"sort": "added"}, {"show": "embedded", "lang": "en"}, {"q": "e"}):
        listed = ids(owner.get("/titles", **filters))
        for first, last in ((listed[0], listed[2]), (listed[2], listed[0])):
            assert owner.get("/titles/between", first=first, last=last, **filters)["items"] == listed[:3]
    assert owner.get("/titles/between", first=1, last=99)["items"] == []


def test_order(owner: Owner, world: World) -> None:
    for name, year in (("beta", 1990), ("Älpha", None), ("Gamma", 2020)):
        world.film(name=name, year=year)
    assert names(owner.get("/titles")) == ["Älpha", "beta", "Gamma"]
    assert names(owner.get("/titles", sort="year")) == ["Gamma", "beta", "Älpha"]
    assert names(owner.get("/titles", sort="added")) == ["Gamma", "Älpha", "beta"]


def test_the_closest_names_come_first(owner: Owner, world: World) -> None:
    for name in ("A Bit of It", "It Follows", "Bitter", "It", "Ítaca", "Other"):
        world.film(name=name)
    found = owner.get("/titles", q=" IT ", sort="closest", limit=3)
    assert (names(found), found["total"]) == (["It", "It Follows", "Ítaca"], 5)
    assert names(owner.get("/titles", q="it", sort="closest"))[3:] == ["A Bit of It", "Bitter"]


def test_filters(owner: Owner, world: World) -> None:
    other = world.profile(OTHER)
    world.film(name="Both missing")
    world.film(name="English inside", inside=[ENGLISH_INSIDE])
    world.film(name="English twice", inside=[ENGLISH_INSIDE], beside=[Beside("en")])
    world.film(name="Swedish beside", beside=[Beside("sv")])
    world.film(name="Not read", read="failed")
    world.film(name="Read in part", read="partial", inside=[ENGLISH_INSIDE])
    world.film(name="Other profile", picked=other)
    world.refresh()

    def found(**filters: object) -> set[str]:
        return set(names(owner.get("/titles", **filters)))

    everything = found()
    assert len(everything) == 7
    # Embedded includes those that have it in both places.
    assert found(show="embedded", lang="en") == {"English inside", "English twice", "Read in part"}
    assert found(show="external") == {"Swedish beside"}
    assert found(show="missing", lang="en") == {"Both missing", "Swedish beside", "Other profile"}
    # A video that lacks two languages is one video.
    assert owner.get("/titles", show="missing")["videos"] == len(found(show="missing")) == 5
    assert found(show="unknown", lang="sv") == {"Not read", "Read in part"}
    assert found(show="unreadable") == {"Not read", "Read in part"}
    assert found(profile=other) == found(profile=other, show="missing") == {"Other profile"}
    assert found(lang="es") == found(show="missing", lang="es") == set()
    assert found(lang="en") == everything
    assert found(kind="series") == set()
    assert owner.get("/titles", kind="series")["kinds"]["movie"] == {"titles": 7, "videos": 7}


def test_a_language_chooses_the_videos_that_need_it(owner: Owner, world: World) -> None:
    other = world.profile(OTHER)
    world.film(name="Spoken", picked=other, audio=[("sv", None)], read="partial")
    title, episodes = world.title(MediaKind.SERIES, 4, name="Show")
    shows = world.root(MediaKind.SERIES)
    world.add(
        Video("1.mkv", shows, [(title, episodes[0])], read="failed"),
        Video("2.mkv", shows, [(title, episodes[1])]),
        Video("3.mkv", shows, [(title, episodes[2])], picked=other, audio=[("sv", None)], read="partial"),
        Video("4.mkv", shows, [(title, None)], read="failed"),
    )
    world.refresh()

    def found(**filters: object) -> tuple[int, dict[str, int]]:
        answer = owner.get("/titles", **filters)
        matching = {item["name"]: item["matching"] for item in answer["items"]}
        assert sum(matching.values()) == answer["videos"]
        return answer["videos"], matching

    assert found(lang="sv") == (3, {"Show": 3})
    assert found(lang="en") == (5, {"Show": 4, "Spoken": 1})
    assert found(show="unreadable") == (4, {"Show": 3, "Spoken": 1})
    assert found(show="unreadable", lang="sv") == (2, {"Show": 2})
    assert found(show="unreadable", lang="en", profile=other) == (2, {"Show": 1, "Spoken": 1})


def test_the_cells_follow_the_profile(owner: Owner, world: World) -> None:
    other = world.profile(Policy((SPANISH, ENGLISH, replace(SWEDISH, required=False))))
    [place] = world.film(inside=[ENGLISH_INSIDE]).places
    world.add(Video("Film/second.mkv", 1, [place], picked=other, beside=[Beside("es-419"), Beside("en")]))
    world.refresh()

    def cells(**filters: object) -> list[tuple[str, str]]:
        [item] = owner.get("/titles", **filters)["items"]
        assert (item["videos"], item["file_count"], len(item["profiles"])) == (1, 2, 2)
        return list(by_language(item).items())

    assert cells(profile=other, show="external") == [
        ("es", "external"), ("en", "external"), ("sv", "missing"),
    ]  # fmt: skip
    assert cells(profile=world.default, show="embedded") == [("en", "embedded"), ("sv", "missing")]


@pytest.mark.parametrize("path", ["/titles", "/activity"])
def test_a_long_query(owner: Owner, world: World, path: str) -> None:
    for query in ("\ufdfa" * 200, "%" * 200, "/\U0001f600" * 100, "_x" * 100):
        assert owner.get(path, q=query)["total"] == 0
    owner.refused("GET", path, None, 422, "invalid_request", q="x" * 201)


def test_no_query_grows_beyond_what_sqlite_can_compare() -> None:
    grows = (chr(n) for n in range(sys.maxunicode + 1) if unicodedata.decomposition(chr(n)))
    longest = max(len(fold(character * 200).encode()) for character in grows)
    # A backslash before each sign at most. The limit is SQLITE_MAX_LIKE_PATTERN_LENGTH.
    assert 2 * longest + 2 < 50_000


def test_titles_of_an_unavailable_folder_are_still_listed(owner: Owner, world: World) -> None:
    film = world.film(name="Away")
    world.refresh()
    with world.sessions.begin() as db:
        set_health(db, db.get_one(Root, film.root), Health.UNAVAILABLE, "It is empty.")
    world.refresh()
    [item] = owner.get("/titles", profile=world.default)["items"]
    assert (item["name"], item["languages"]) == ("Away", [])
    assert owner.get(f"/titles/{item['id']}")["files"][0]["root_health"] == "unavailable"


def test_what_the_list_knows_nothing_about(owner: Owner, world: World) -> None:
    title, [first, second, third] = world.title(MediaKind.SERIES, 3, name="Show")
    shows, away = world.root(MediaKind.SERIES), world.root(MediaKind.SERIES)
    world.add(
        # Two episodes in a file, one of them in another that was read.
        Video("Show/1-2.mkv", shows, [(title, first), (title, second)], read="pending"),
        Video("Show/2.mkv", shows, [(title, second)]),
        Video("Show/x.mkv", shows, [(title, None)], read="pending"),
        Video("Show/y.mkv", shows, [(title, None)], read="pending"),
        Video("Show/old.mkv", shows, [(title, third)], read="pending", gone=True),
        Video("Show/bad.mkv", shows, [(title, third)], read="failed"),
        Video("Show/3.mkv", away, [(title, third)], read="pending"),
    )
    world.film(name="Two versions")
    with world.sessions.begin() as db:
        set_health(db, db.get_one(Root, away), Health.UNAVAILABLE, "It is empty.")
    world.refresh()
    [movie, show] = owner.get("/titles")["items"][::-1]
    assert (movie["unread"], movie["away"]) == (0, 0)
    assert (show["videos"], show["unread"], show["away"]) == (5, 4, 1)


def test_every_stored_reason_is_in_the_schema() -> None:
    """The web app has a sentence for each, and an answer with another one would not be sent."""
    detected = [
        LanguageOfText(language, reason, 0.9, runner_up, 500)
        for reason in DetectionReason
        for language in ((None, "en", "sv") if reason is DetectionReason.DETECTED else (None,))
        for runner_up in (None, "da", "en")
        if language or reason is not DetectionReason.DETECTED
    ]
    unknown = {
        resolve_language(name, found).reason
        for name in (None, "en", "sv", "zu")
        for found in (None, *detected)
    }
    waiting = SimpleNamespace(check_state=CheckState.PENDING, language="en", review_reason=None)
    assert {*unknown, language_of(waiting)[1]} - {None} == set(get_args(UnknownReason.__value__))


def test_a_title_in_the_list(owner: Owner, world: World) -> None:
    title, [first, second] = world.title(MediaKind.SERIES, 2, name="A Show", year=2020)
    shows = world.root(MediaKind.SERIES)
    world.add(
        Video("A Show/Season 1/1.mkv", shows, [(title, first)], inside=[ENGLISH_INSIDE]),
        Video("A Show/Season 1/1 again.mkv", shows, [(title, first)]),
        Video("A Show/Specials/2.mkv", shows, [(title, second)], audio=[("ja", None), ("en", "Commentary")]),
        Video("A Show/Season 1/x.mkv", shows, [(title, None)], beside=[Beside("en")]),
    )
    world.refresh()
    [item] = owner.get("/titles", kind="series")["items"]
    assert (item["videos"], item["file_count"], item["matching"]) == (3, 4, 3)
    assert item["folders"] == [f"{world.folder}/root1/A Show"]
    assert item["audio"] == ["en", "ja"]
    assert [profile["name"] for profile in item["profiles"]] == ["Profile 0"]
    assert item["languages"] == [
        {
            "language": "en", "required": True, "status": None, "percent": 33,
            "embedded": 0, "external": 1, "missing": 2, "unknown": 0, "not_needed": 0,
        },
        {
            "language": "sv", "required": True, "status": None, "percent": 0,
            "embedded": 0, "external": 0, "missing": 3, "unknown": 0, "not_needed": 0,
        },
    ]  # fmt: skip
    [item] = owner.get("/titles", kind="series", show="external")["items"]
    assert item["matching"] == 1


def test_a_file_with_several_episodes_counts_its_audio_once(owner: Owner, world: World) -> None:
    title, episodes = world.title(MediaKind.SERIES, 3)
    shows = world.root(MediaKind.SERIES)
    world.add(
        Video("A/1-3.mkv", shows, [(title, each) for each in episodes], audio=[("ja", None)]),
        Video("A/x.mkv", shows, [(title, None)]),
        Video("A/y.mkv", shows, [(title, None)]),
    )
    assert owner.get("/titles", kind="series")["items"][0]["audio"] == ["en", "ja"]


def test_optional_languages_are_told_apart(owner: Owner, world: World) -> None:
    family = world.profile(FAMILY)
    film = world.film(picked=family)
    world.refresh()
    [item] = owner.get("/titles")["items"]
    assert [(each["language"], each["required"], each["status"]) for each in item["languages"]] == [
        ("en", True, "missing"), ("es", True, "missing"), ("sv", False, "missing"),
    ]  # fmt: skip
    assert owner.get("/titles", show="missing", lang="sv")["total"] == 0
    [(title, _)] = film.places
    assert owner.get(f"/titles/{title}")["languages"] == item["languages"]


def test_a_show_with_its_seasons(owner: Owner, world: World) -> None:
    shows = world.root(MediaKind.SERIES)
    title, episodes = world.title(MediaKind.SERIES, 3, name="A Show")
    with world.sessions.begin() as db:
        db.execute(update(Episode).where(Episode.id == episodes[0]).values(season=0, name="Special"))
    double = world.add(
        Video("A/2-3.mkv", shows, [(title, episodes[1]), (title, episodes[2])], inside=[ENGLISH_INSIDE])
    )
    special = world.add(
        Video(
            "A/special.mkv",
            shows,
            [(title, episodes[0])],
            audio=[("sv", None), (None, None)],
            inside=[("de", Form.FULL, True), ("fr", Form.FORCED, True)],
            beside=[Beside("en"), Beside("pt-BR")],
        )
    )
    loose = world.add(Video("A/x.mkv", shows, [(title, None)], read="pending"))
    world.refresh()

    shown = owner.get(f"/titles/{title}")
    assert [season["season"] for season in shown["seasons"]] == [0, 1]
    specials, first = shown["seasons"]
    [episode] = specials["episodes"]
    assert (episode["number"], episode["name"], episode["file_ids"]) == (1, "Special", [special.id])
    assert by_language(episode) == {"en": "external", "sv": "missing"}
    assert (episode["audio"], episode["other_languages"]) == (["sv", None], ["de", "pt-BR"])
    assert [(each["number"], each["name"], each["file_ids"]) for each in first["episodes"]] == [
        (2, None, [double.id]),
        (3, None, [double.id]),
    ]
    assert [(each["language"], each["embedded"], each["missing"]) for each in first["languages"]] == [
        ("en", 2, 0),
        ("sv", 0, 2),
    ]
    [other] = shown["unnumbered"]
    assert (other["number"], other["file_ids"], by_language(other)) == (
        None, [loose.id], {"en": "unknown", "sv": "unknown"},
    )  # fmt: skip
    assert [
        (each["language"], each["status"], each["unknown"]) for each in shown["unnumbered_languages"]
    ] == [
        ("en", "unknown", 1),
        ("sv", "unknown", 1),
    ]
    assert len(shown["files"]) == 3
    [item] = owner.get("/titles", kind="series")["items"]
    assert shown["languages"] == item["languages"]
    assert (shown["videos"], shown["folders"]) == (item["videos"], item["folders"]) == (4, item["folders"])


@pytest.mark.parametrize(
    ("read", "state", "read_before", "tracks"),
    [
        ("ok", "ok", True, 2),
        ("partial", "partial", True, 2),
        ("failed", "failed", False, 0),
        ("pending", "pending", False, 0),
        ("older", "ok", True, 0),
    ],
)
def test_tracks_count_only_for_the_current_version(
    owner: Owner, world: World, read: str, state: str, read_before: bool, tracks: int
) -> None:
    [(title, _)] = world.film(read=read, inside=[ENGLISH_INSIDE]).places
    world.refresh()
    [file] = owner.get(f"/titles/{title}")["files"]
    assert (file["state"], file["read_before"], len(file["tracks"])) == (state, read_before, tracks)
    assert file["languages"][0]["reason"] == ("present" if tracks else "not_read")


def test_a_text_of_a_rare_kind_is_not_one_that_can_be_read(owner: Owner, world: World) -> None:
    [(title, _)] = world.film(inside=[ENGLISH_INSIDE]).places
    with sessions_of(owner.client).begin() as db:
        db.execute(update(Track).values(codec="ttml"))
    world.refresh()
    [file] = owner.get(f"/titles/{title}")["files"]
    [track] = [track for track in file["tracks"] if track["kind"] == "subtitle"]
    assert (track["is_text"], track["is_readable"]) == (True, False)


def test_a_file_that_is_read_again_or_gone(owner: Owner, world: World) -> None:
    film = world.film(beside=[Beside("sv", state=CheckState.PENDING), Beside("en", gone=True)])
    [(title, _)] = film.places
    world.change(film, version=3, probe_state=ProbeState.PENDING)
    world.refresh()
    [file] = owner.get(f"/titles/{title}")["files"]
    assert (file["state"], file["read_before"], file["tracks"]) == ("pending", True, [])
    # It may still have the language of what it held before.
    [beside] = file["subtitles"]
    assert (beside["state"], beside["language"], beside["reason"]) == ("pending", None, "pending")

    world.change(film, missing_since=NOW)
    world.refresh()
    [file] = owner.get(f"/titles/{title}")["files"]
    assert datetime.fromisoformat(file["missing_since"]) == NOW
    assert file["languages"] == []


def test_versions_and_evidence(owner: Owner, world: World) -> None:
    film = world.film(beside=[Beside(None, reason="name_disagrees")])
    [(title, _)] = film.places
    world.add(Video("Film/other version.mkv", film.root, film.places, inside=[ENGLISH_INSIDE]))
    world.film(name="Gone version", gone=True)
    with world.sessions.begin() as db:
        subtitle = db.scalars(select(SubtitleFile)).one()
        subtitle.name_language, subtitle.needs_review = "sv", True
        db.add(
            LanguageResult(
                subtitle_file_id=subtitle.id, version=1, detector_version=1, language="en",
                reason="detected", confidence=0.97, runner_up="de",
            )
        )  # fmt: skip
    world.refresh()
    shown = owner.get(f"/titles/{title}")
    # In each language the worst version counts: only the second was found to have no Swedish.
    assert by_language(shown) == {"en": "unknown", "sv": "missing"}
    first = next(file for file in shown["files"] if file["subtitles"])
    assert len(shown["files"]) == 2
    [beside] = first["subtitles"]
    assert beside["detected"] == {
        "language": "en", "reason": "detected", "confidence": 0.97, "runner_up": "de",
    }  # fmt: skip
    assert (beside["name_language"], beside["reason"], beside["match"]) == ("sv", "name_disagrees", "exact")


def test_what_satisfies_each_rule(owner: Owner, world: World) -> None:
    danish = Rule("da", ("da",), unless_audio=True)
    picked = world.profile(Policy((Rule("es", ("es-419", "es")), ENGLISH, danish, SWEDISH)))
    film = world.film(
        picked=picked,
        audio=[("da", "Commentary"), ("da", None)],
        inside=[ENGLISH_INSIDE, ("en", Form.FORCED, True), ("es", Form.FULL, True), ENGLISH_INSIDE],
        beside=[Beside("en"), Beside("es-419"), Beside("en", gone=True), Beside("en", match=Match.POSSIBLE)],
    )
    world.refresh()
    [(title, _)] = film.places

    def evidence() -> dict[str, tuple[Any, ...]]:
        [file] = owner.get(f"/titles/{title}")["files"]
        return {
            each["language"]: (each["status"], each["choice"], each["tracks"], each["subtitles"])
            for each in file["languages"]
        }

    expected = {
        "es": ("external", "es-419", [], [2]),
        "en": ("both", "en", [2, 5], [1]),
        "da": ("not_needed", None, [1], []),
        "sv": ("missing", None, [], []),
    }
    assert evidence() == expected
    # Until the worker has calculated it, the status is the one from before.
    world.add_beside(film, Beside("sv"))
    assert evidence() == expected
    world.refresh()
    assert evidence()["sv"] == ("external", "sv", [], [5])


def test_a_long_show_takes_no_more_statements(owner: Owner, world: World) -> None:
    shows = world.root(MediaKind.SERIES)
    counts = []
    for episodes in (2, 40):
        title, ids = world.title(MediaKind.SERIES, episodes)
        world.add(
            *(
                Video(
                    f"{title}/{id}.mkv", shows, [(title, id)], inside=[ENGLISH_INSIDE], beside=[Beside("sv")]
                )
                for id in ids
            )
        )
        world.refresh()
        with before_statement(world.sessions, 0, lambda: None) as seen:
            owner.get(f"/titles/{title}")
        counts.append(len(seen))
    assert counts[0] == counts[1]


def test_a_title_that_was_opened_is_read_first(owner: Owner, world: World) -> None:
    [(title, _)] = world.film(read="pending").places
    worker = service_of(owner.client).worker
    worker._wake.clear()
    before = datetime.now(UTC)
    owner.get(f"/titles/{title}")
    assert worker._wake.is_set()
    with world.sessions() as db:
        opened = db.get_one(MediaTitle, title).opened_at
    assert opened is not None
    assert before <= opened <= datetime.now(UTC)


def test_a_title_opens_while_somebody_else_writes(owner: Owner, world: World, tmp_path: Path) -> None:
    [(title, _)] = world.film().places
    with closing(sqlite3.connect(config_in(tmp_path).database, isolation_level=None)) as other:
        other.execute("BEGIN IMMEDIATE")
        assert owner.get(f"/titles/{title}")["name"] == "Title"
        other.execute("ROLLBACK")
    with world.sessions() as db:
        assert db.get_one(MediaTitle, title).opened_at is None


def test_pick_a_profile(owner: Owner, world: World) -> None:
    other = world.profile(OTHER)
    film = world.film()
    [(title, _)] = film.places
    world.refresh()
    assert owner.get(f"/titles/{title}")["pick"] == {"profile_id": None, "differs": False}
    worker = service_of(owner.client).worker
    worker._wake.clear()
    picked = {"profile_id": other, "differs": False}
    assert owner.ask("PATCH", f"/titles/{title}", {"profile_id": other}) == picked
    assert worker._wake.is_set()
    world.refresh()
    shown = owner.get(f"/titles/{title}")
    assert shown["pick"] == picked
    assert (shown["files"][0]["profile"]["id"], shown["files"][0]["profile_source"]) == (other, "title")

    world.add(Video("Film/new.mkv", film.root, film.places))
    assert owner.get(f"/titles/{title}")["pick"] == {"profile_id": None, "differs": True}
    owner.ask("PATCH", f"/titles/{title}", {"profile_id": None})
    assert owner.get(f"/titles/{title}")["pick"] == {"profile_id": None, "differs": False}

    owner.refused("PATCH", f"/titles/{title}", {"profile_id": 99}, 404, "not_found")
    owner.refused("PATCH", "/titles/99", {"profile_id": other}, 404, "not_found")
    # Leaving it out must not clear the pick.
    owner.refused("PATCH", f"/titles/{title}", {}, 422, "invalid_request")


def test_pictures(owner: Owner, world: World, tmp_path: Path) -> None:
    [(title, _)] = world.film().places
    owner.refused("GET", f"/titles/{title}/poster", None, 404, "no_picture")
    owner.refused("GET", "/titles/99/poster", None, 404, "not_found")
    folder = config_in(tmp_path).folder / "artwork"
    folder.mkdir()
    (folder / "1-poster-a.jpg").write_bytes(b"poster")
    (folder / "1-background-a.png").write_bytes(b"background")

    def store(**files: str | None) -> dict[str, Any]:
        with world.sessions.begin() as db:
            db.execute(update(MediaTitle).values(**files))
        [item] = owner.get("/titles")["items"]
        return {**item, **owner.get(f"/titles/{title}")}

    item = store(poster_file="1-poster-a.jpg", background_file="1-background-a.png")
    for address, content, kind in (
        (item["poster"], b"poster", "image/jpeg"),
        (item["background"], b"background", "image/png"),
    ):
        answer = owner.client.get(address)
        assert (answer.content, answer.headers["content-type"]) == (content, kind)
        assert answer.headers["cache-control"] == "private, max-age=31536000, immutable"
    # Without the name of the picture, the next one would have the same address.
    for query in ({}, {"v": "1-poster-old.jpg"}):
        answer = owner.client.get(f"/api/v1/titles/{title}/poster", params=query)
        assert (answer.content, answer.headers["cache-control"]) == (b"poster", "no-cache")

    (folder / "link.jpg").symlink_to(folder / "1-poster-a.jpg")
    (tmp_path / "config" / "secret.jpg").write_bytes(b"secret")
    for name in (
        "gone.jpg",
        "../secret.jpg",
        str(tmp_path / "config" / "secret.jpg"),
        "link.jpg",
        "a.txt",
        "",
    ):
        store(poster_file=name)
        owner.refused("GET", f"/titles/{title}/poster", None, 404, "no_picture")


LONG = to_srt(make_cues("sv", count=40, seed=1))
FILM = "Film/Film.mkv"


@pytest.fixture
def house(tmp_path: Path) -> Iterator[Home]:
    """One film with subtitles beside it, scanned and known to the server, but not read."""
    titles = [FakeTitle("7", "Film", files=(f"/data/films/{FILM}",))]
    libraries = [FakeLibrary("1", "Films", "movie", ("/data/films",), titles)]
    make_library(
        tmp_path / "media" / "films",
        {
            FILM: b"film",
            "Film/Film.sv.srt": LONG.encode(),
            "Film/Film.en.srt": b"1\n00:00:05,000 --> 00:00:07,000\nHi\n\n"
            b"2\n00:00:06,000 --> 00:00:08,500\nThere\n\n3\n00:01:00,000 --> 00:01:01,000\nHi\n",
            "Film/Film.es.sup": b"PG",
        },
    )
    with at_home(tmp_path, libraries=libraries) as home:
        home.connect()
        home.add(confirm=True)
        home.scan()
        read_server(home)
        yield home


def lanes(home: Home, **query: object) -> dict[str, dict[str, Any]]:
    [title] = home.get("/titles")["items"]
    [file] = home.get(f"/titles/{title['id']}")["files"]
    paths = {subtitle["id"]: subtitle["path"].rpartition("/")[2] for subtitle in file["subtitles"]}
    found = home.get(f"/titles/{title['id']}/lanes", **query)
    return {paths[lane["subtitle_id"]]: lane for lane in found["items"]}


def test_lanes(house: Home) -> None:
    found = lanes(house)
    assert found.keys() == {"Film.en.srt", "Film.sv.srt"}
    english = found["Film.en.srt"]
    # Lines that overlap are one stretch.
    assert (english["lines"], english["cues"]) == (3, [[5.0, 8.5], [60.0, 61.0]])
    assert (english["problem"], english["complete"], english["file_ids"]) == (None, True, [1])
    assert found["Film.sv.srt"]["lines"] == 40
    house.refused("GET", "/titles/99/lanes", None, 404, "not_found")
    house.refused("GET", "/titles/1/lanes", None, 404, "not_found", file=99)
    assert lanes(house, file=1) == found


def test_lanes_file_gone_or_replaced_by_link(house: Home, tmp_path: Path) -> None:
    folder = house.media / "films" / "Film"
    secret = tmp_path / "elsewhere" / "Film.sv.srt"
    secret.parent.mkdir()
    secret.write_text(LONG)
    swedish = folder / "Film.sv.srt"
    times = swedish.stat()
    os.utime(secret, ns=(times.st_atime_ns, times.st_mtime_ns))

    def problem() -> str:
        found = lanes(house)
        assert found["Film.en.srt"]["problem"] is None
        assert (found["Film.sv.srt"]["cues"], found["Film.sv.srt"]["lines"]) == ([], 0)
        code: str = found["Film.sv.srt"]["problem"]
        return code

    swedish.rename(folder / "kept")
    assert problem() == "gone"
    swedish.symlink_to(secret)
    assert problem() == "link"
    swedish.unlink()
    os.mkfifo(swedish)
    assert problem() == "changed"
    swedish.unlink()
    swedish.write_text(LONG + "\n")
    assert problem() == "changed"

    # The whole folder is a link to one with a file that looks the same.
    folder.rename(folder.with_name("moved"))
    folder.symlink_to(secret.parent)
    assert {lane["problem"] for lane in lanes(house).values()} == {"link"}


def test_lanes_that_cannot_be_drawn(house: Home) -> None:
    folder = house.media / "films" / "Film"
    frames = b"{0}{50}Hello\n{60}{90}You\n"
    (folder / "Film.de.srt").write_bytes(b"\x00\x01 no subtitle")
    (folder / "Film.fr.srt").write_bytes(b"x" * (MAX_BYTES + 1))
    (folder / "Film.it.sub").write_bytes(frames)
    (folder / "Film.pt.sub").write_bytes(b"{1}{1}25\n" + frames)
    house.ask("POST", "/scans", {"root_id": 1})
    house.scan()
    found = lanes(house)
    problems = {name: lane["problem"] for name, lane in found.items() if lane["problem"]}
    # Frames say nothing about time without the number of them in a second.
    assert problems == {
        "Film.de.srt": "unreadable", "Film.fr.srt": "too_large", "Film.it.sub": "no_times",
    }  # fmt: skip
    assert found["Film.pt.sub"]["cues"] == [[0.0, 2.0], [2.4, 3.6]]


def test_lanes_leave_out_what_nobody_sees(house: Home) -> None:
    folder = house.media / "films" / "Film"
    silent = pysubs2.SSAFile()
    silent.append(pysubs2.SSAEvent(1000, 2000, "Note", type="Comment"))
    silent.append(pysubs2.SSAEvent(3000, 4000, "{\\p1}m 0 0 l 1 1{\\p0}"))
    silent.save(str(folder / "Film.de.ass"))
    (folder / "Film.fr.srt").write_text(
        "1\n00:00:09,000 --> 00:00:05,000\nBack\n\n2\n00:00:12,000 --> 00:00:12,000\nNever\n\n"
        "3\n00:00:20,000 --> 00:00:21,000\nSeen\n"
    )
    house.ask("POST", "/scans", {"root_id": 1})
    house.scan()
    found = lanes(house)
    assert [found["Film.de.ass"][name] for name in ("problem", "lines", "cues")] == [None, 0, []]
    assert [found["Film.fr.srt"][name] for name in ("problem", "lines", "cues")] == [None, 1, [[20.0, 21.0]]]


def test_lanes_are_bounded(house: Home, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("submon.library.titles.MOST_STRETCHES", 5)
    swedish = lanes(house)["Film.sv.srt"]
    assert (len(swedish["cues"]), swedish["complete"], swedish["lines"]) == (5, False, 40)
    monkeypatch.setattr("submon.api.routes.titles._MOST_LANES", 1)
    assert len(lanes(house)) == 1
    assert house.get("/titles/1/lanes")["total"] == 2


def test_a_slow_file_leaves_the_lanes_of_other_roots(
    house: Home, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    elsewhere = tmp_path / "elsewhere"
    shutil.copytree(house.media / "films", elsewhere)
    with sessions_of(house.client).begin() as db:
        first = db.scalars(select(Root)).one()
        about = {"server_id": first.server_id, "media_type": first.media_type, "server_folder": "/x"}
        db.add(Root(raw_path=os.fsencode(elsewhere), name="More", library_id="9", **about))
        db.flush()
        db.execute(update(SubtitleFile).where(SubtitleFile.path.contains(".sv.")).values(root_id=2))
    limits: list[float] = []

    class SlowFirst(Looks):
        def run(self, look: Any, *, within: float) -> Any:
            limits.append(within)
            if len(limits) == 1:
                raise TooSlow
            return super().run(look, within=within)

    house.client.app.state.looks = SlowFirst()  # type: ignore[attr-defined]
    found = lanes(house)
    assert {name: lane["problem"] for name, lane in found.items()} == {
        "Film.en.srt": "too_slow", "Film.sv.srt": None,
    }  # fmt: skip
    assert found["Film.sv.srt"]["lines"] == 40
    # One file cannot use up the time of all.
    assert len(limits) == 2
    assert max(limits) <= titles_routes._LANE_LIMIT < titles_routes._LANES_LIMIT
    with monkeypatch.context() as patched:
        patched.setattr(titles_routes, "_LANES_LIMIT", 0.0)
        assert {lane["problem"] for lane in lanes(house).values()} == {"too_slow"}

    # The disk that did not answer is not tried again for the next file.
    with sessions_of(house.client).begin() as db:
        db.execute(update(SubtitleFile).values(root_id=1))
    limits.clear()
    assert {lane["problem"] for lane in lanes(house).values()} == {"too_slow"}
    assert len([within for within in limits if within > 0]) == 1


def test_no_connection_waits_for_a_file(house: Home, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pool = sessions_of(house.client).kw["bind"].pool
    seen: list[int] = []

    def noting(real: Callable[..., Any]) -> Callable[..., Any]:
        def work(*args: Any) -> Any:
            seen.append(pool.checkedout())
            return real(*args)

        return work

    monkeypatch.setattr(titles_routes, "read_lane", noting(titles_routes.read_lane))
    monkeypatch.setattr(titles_routes, "_picture", noting(titles_routes._picture))
    house.get("/titles/1/lanes")
    for picture in ("poster", "background"):
        house.refused("GET", f"/titles/1/{picture}", None, 404, "no_picture")
    assert seen == [0, 0, 0, 0]


def test_lanes_of_a_disk_that_does_not_answer(house: Home) -> None:
    house.client.app.state.looks = Looks(0)  # type: ignore[attr-defined]
    assert {lane["problem"] for lane in lanes(house).values()} == {"too_slow"}
    house.refused("POST", "/files/1/retry", None, 424, "too_slow")


def test_a_video_that_is_just_read_is_never_taken_for_a_waiting_one(house: Home) -> None:
    worker = service_of(house.client).worker
    lane: Any = worker._probes
    task: Any = SimpleNamespace(id=1, root_id=1, version=1)

    class Finished(list[Any]):
        def __iter__(self) -> Iterator[Any]:
            now = self[:]
            if lane.running:
                self.append((lane.running.pop(1), None))
            return iter(now)

    lane.running, lane.finished = {1: task}, Finished()
    assert worker.is_reading(1)

    class Running(dict[int, Any]):
        def __delitem__(self, id: int) -> None:
            super().__delitem__(id)
            assert worker.is_reading(id)

    job = SimpleNamespace(done=True, error=None, result=None)
    lane.running, lane.finished = Running({1: (task, job)}), []
    lane.collect(sessions_of(house.client))
    assert (lane.running, lane.finished) == ({}, [(task, None)])


def read_all(home: Home) -> None:
    """As if every file had been read with a result."""
    with sessions_of(home.client).begin() as db:
        values = {"probe_state": ProbeState.FAILED, "probe_message": "ffprobe failed", "tracks_version": None}
        db.execute(update(MediaFile).values(**values))
        db.execute(update(SubtitleFile).values(check_state=CheckState.DONE, language="sv"))


def waiting(home: Home) -> tuple[str, list[str], int]:
    """The state of the video, the subtitles that wait and how many scans do."""
    with sessions_of(home.client)() as db:
        pending = select(SubtitleFile.path).where(SubtitleFile.check_state == CheckState.PENDING)
        return (
            db.scalars(select(MediaFile.probe_state)).one(),
            list(db.scalars(pending)),
            db.scalar(select(func.count(Scan.id)).where(Scan.state == ScanState.QUEUED)) or 0,
        )


def test_retry(house: Home) -> None:
    read_all(house)
    with sessions_of(house.client).begin() as db:
        unknown = update(SubtitleFile).where(SubtitleFile.path == "Film/Film.en.srt")
        db.execute(unknown.values(language=None, review_reason="unreadable"))
    worker = service_of(house.client).worker
    worker._wake.clear()
    assert house.ask("POST", "/files/1/retry") == {"state": "queued", "reason": None}
    assert worker._wake.is_set()
    # The others beside it were understood.
    assert waiting(house) == ("pending", ["Film/Film.en.srt"], 0)
    house.refused("POST", "/files/99/retry", None, 404, "not_found")


@pytest.mark.parametrize("state", ["queued", "reading"])
def test_retry_of_a_file_that_waits(house: Home, state: str) -> None:
    """Asking twice starts no scan."""
    read_all(house)
    house.ask("POST", "/files/1/retry")
    if state == "reading":
        probes: Any = service_of(house.client).worker._probes
        probes.running[1] = None
    assert house.ask("POST", "/files/1/retry") == {"state": state, "reason": None}
    assert waiting(house)[::2] == ("pending", 0)


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ("gone", "gone"),
        ("changed", "changed"),
        ("subtitle", "changed"),
        ("missing", "gone"),
        ("unavailable", "folder_unavailable"),
        ("held", "held"),
        ("held subtitle", "held"),
    ],
)
def test_retry_that_needs_a_scan_first(house: Home, change: str, reason: str) -> None:
    """The worker passes over such a file until a scan has seen it again."""
    read_all(house)
    film = house.media / "films" / FILM
    worker = service_of(house.client).worker
    with sessions_of(house.client).begin() as db:
        if change == "subtitle":
            db.execute(update(SubtitleFile).values(language=None))
        if change == "missing":
            db.execute(update(MediaFile).values(missing_since=NOW))
        if change == "unavailable":
            db.execute(update(Root).values(health=Health.UNAVAILABLE))
        if change == "held":
            db.execute(update(MediaFile).values(probe_state=ProbeState.PENDING))
            worker._probes.held[1] = 1
        if change == "held subtitle":
            db.execute(update(SubtitleFile).values(check_state=CheckState.PENDING))
            worker._checks.held[1] = 1
    if change == "gone":
        film.unlink()
    if change == "changed":
        later(film)
    if change == "subtitle":
        later(film.with_name("Film.en.srt"))
    assert house.ask("POST", "/files/1/retry") == {"state": "after_scan", "reason": reason}
    assert waiting(house)[::2] == ("pending", 1)


def test_retry_while_a_scan_sees_the_change(house: Home, monkeypatch: pytest.MonkeyPatch) -> None:
    read_all(house)
    later(house.media / "films" / FILM)
    real = titles_routes.look

    def look(*args: Any) -> Any:
        found = real(*args)
        with sessions_of(house.client).begin() as db:
            request_scan(db, 1, Actor.OWNER)
        house.scan()
        return found

    monkeypatch.setattr(titles_routes, "look", look)
    assert house.ask("POST", "/files/1/retry") == {"state": "queued", "reason": None}
    assert waiting(house)[::2] == ("pending", 0)


def review(owner: Owner, tab: str, **query: object) -> Any:
    return owner.get("/review", tab=tab, **query)


def subtitle(world: World, root: int, path: str, video: Video | None = None, **values: Any) -> int:
    with world.sessions.begin() as db:
        state = {"check_state": CheckState.DONE, "match": Match.EXACT if video else Match.NONE} | values
        row = SubtitleFile(root_id=root, raw_path=os.fsencode(path), size=1, mtime_ns=1, **state)
        db.add(row)
        db.flush()
        if video:
            db.add(SubtitleVideo(subtitle_file_id=row.id, media_file_id=video.id))
        return row.id


def test_review_tabs(owner: Owner, world: World) -> None:
    film = world.film(name="Film", path="Film/Film.mkv")
    unknown = {"language": None, "needs_review": True}
    mixed = subtitle(world, film.root, "Film/Film.srt", film, review_reason="mixed", **unknown)
    wrong = subtitle(
        world,
        film.root,
        "Film/Film.sv.srt",
        film,
        review_reason="name_disagrees",
        name_language="sv",
        **unknown,
    )
    # Too short to tell is nothing the owner can settle.
    subtitle(world, film.root, "Film/Film.1.srt", film, language=None, review_reason="too_short")
    possible = subtitle(
        world, film.root, "Film/Movie.sv.srt", film, match=Match.POSSIBLE, language="sv", name_language="sv"
    )
    lonely = subtitle(world, film.root, "Lonely.srt", language="sv")
    subtitle(world, film.root, "Gone.srt", missing_since=NOW, **unknown)
    with world.sessions.begin() as db:
        found = {"reason": "detected", "confidence": 0.9, "detector_version": 1, "version": 1}
        db.execute(insert(LanguageResult).values(subtitle_file_id=wrong, language="en", **found))
    video = world.add(Video("Unknown.mkv", film.root, [], identity=Identity.UNKNOWN, read="failed"))
    new = world.add(Video("New.mkv", film.root, [], identity=Identity.PENDING, read="partial"))
    broken = world.film(name="Broken", path="Broken.mkv", read="failed")
    world.change(broken, probe_message="No video.")
    world.add(Video("Broken and gone.mkv", film.root, broken.places, read="failed", gone=True))
    world.add(Video("Waiting.mkv", film.root, [], identity=Identity.PENDING))
    world.add(Video("Lost.mkv", film.root, [], identity=Identity.UNKNOWN, gone=True))

    counts = {"language": 1, "disagree": 1, "unmatched": 2, "names": 0, "unknown_videos": 1,
              "unreadable_videos": 3}  # fmt: skip
    for tab, expected in (
        ("language", [mixed]),
        ("disagree", [wrong]),
        ("unmatched", [possible, lonely]),
        ("names", []),
        ("unknown_videos", [video.id]),
        # One that is not identified has no title that could show it.
        ("unreadable_videos", [broken.id, new.id, video.id]),
    ):
        answer = review(owner, tab)
        assert [item["id"] for item in answer["items"]] == expected
        assert (answer["total"], answer["counts"]) == (len(expected), counts)
    [item] = review(owner, "disagree")["items"]
    assert (item["type"], item["path"], item["root_path"]) == (
        "subtitle", "Film/Film.sv.srt", str(world.folder / "root0"),
    )  # fmt: skip
    assert (item["name_language"], item["detected"]["language"], item["reason"]) == (
        "sv", "en", "name_disagrees",
    )  # fmt: skip
    assert [place["name"] for place in item["places"]] == ["Film"]
    assert review(owner, "unmatched")["items"][1]["places"] == []
    [item] = review(owner, "unknown_videos")["items"]
    assert (item["type"], item["path"]) == ("video", "Unknown.mkv")
    first, second, _ = review(owner, "unreadable_videos")["items"]
    assert (first["state"], first["message"], first["places"][0]["name"]) == ("failed", "No video.", "Broken")
    assert (second["state"], second["places"]) == ("partial", [])


@pytest.fixture
def detected(monkeypatch: pytest.MonkeyPatch) -> dict[str, LanguageOfText]:
    """What the detector makes of texts that it ranks like this, one window after the other."""
    rankings: dict[str, list[Ranking]] = {
        "sure": [[("sr", 0.97), ("sl", 0.03)]],
        "close": [[("hr", 0.5), ("sr", 0.4), ("sl", 0.1)]],
        "unsure": [[("nb", 0.6), ("da", 0.4)]],
        "mixed": [[("nb", 0.95), ("da", 0.05)], [("fr", 0.95), ("da", 0.05)]],
    }
    text = to_srt(make_cues("en", count=50, seed=1)).encode()
    found = {}
    for name, windows in rankings.items():
        seen: dict[str, Ranking] = {}

        def rank(text: str, windows: list[Ranking] = windows, seen: dict[str, Ranking] = seen) -> Ranking:
            return seen.setdefault(text, windows[len(seen) % len(windows)])

        monkeypatch.setattr("submon.language._rank", rank)
        found[name] = detect_language(text)
    return found


def test_an_example_of_a_name_with_its_language(
    owner: Owner, world: World, detected: dict[str, LanguageOfText]
) -> None:
    latin = world.profile(Policy((Rule("es", ("es-419", "es")),)))
    first = world.film(name="Film", path="Film/Film.mkv")
    other = world.film(name="Other", path="Other/Other.mkv", picked=latin)
    cam = world.film(name="Cam", path="Cam.TS.mkv")
    tape = world.film(name="Tape", path="Tape.ts")
    world.refresh()
    unknown = {"language": None, "needs_review": True, "review_reason": "low_confidence"}
    found = {
        subtitle(world, first.root, "Film/Film.forcés.srt", first, form=Form.FORCED, **unknown): None,
        subtitle(world, first.root, "Film/Film.srt", first, **unknown): detected["sure"],
        subtitle(world, first.root, "Film/Film.1.srt", first, **unknown): detected["close"],
        subtitle(world, first.root, "Film/Film.2.srt", first, **unknown): detected["unsure"],
        subtitle(world, first.root, "Film/Film.3.srt", first, **unknown): detected["mixed"],
        subtitle(world, other.root, "Other/Other.sordos.srt", other, form=Form.SDH, **unknown): None,
        subtitle(world, cam.root, "Cam.TS.srt", cam, **unknown): detected["sure"],
        subtitle(world, tape.root, "Tape.ts.srt", tape, **unknown): detected["sure"],
        subtitle(world, first.root, "Stray.srt", **unknown): None,
    }
    with world.sessions.begin() as db:
        for id, result in found.items():
            if result:
                values = {
                    **{"subtitle_file_id": id, "detector_version": 1, "version": 1},
                    **{"language": result.language, "reason": result.reason, "runner_up": result.runner_up},
                }
                db.execute(insert(LanguageResult).values(values))
        wanted = db.scalar(select(ProfileRule.language).join(Profile).where(Profile.is_default).limit(1))
    examples = {item["path"]: item["example"] for item in review(owner, "language")["items"]}
    assert examples == {
        "Film/Film.forcés.srt": f"Film.{wanted}.forced.srt",
        "Film/Film.srt": "Film.sr.srt",
        "Film/Film.1.srt": "Film.1.hr.srt",
        "Film/Film.2.srt": f"Film.2.{wanted}.srt",
        "Film/Film.3.srt": f"Film.3.{wanted}.srt",
        "Other/Other.sordos.srt": "Other.es-419.sdh.srt",
        "Cam.TS.srt": "Cam.TS.sr.srt",
        "Tape.ts.srt": "Tape.sr.srt",
        "Stray.srt": f"Stray.{wanted}.srt",
    }
    assert review(owner, "unmatched")["items"][0]["example"] is None


def test_there_is_no_example_when_nothing_is_wanted(owner: Owner, world: World) -> None:
    with world.sessions.begin() as db:
        db.execute(delete(ProfileRule))
    film = world.film(name="Film", path="Film.mkv")
    subtitle(world, film.root, "Film.srt", film, language=None, needs_review=True, review_reason="not_text")
    assert review(owner, "language")["items"][0]["example"] is None


def test_a_place_names_its_episode(owner: Owner, world: World) -> None:
    title, [_, second] = world.title(MediaKind.SERIES, 2, name="Bron")
    root = world.root(MediaKind.SERIES)
    video = world.add(Video("Bron/2.mkv", root, [(title, second)]))
    extra = world.add(Video("Bron/extra.mkv", root, [(title, None)]))
    film = world.film(name="Film")
    for of in (video, extra, film):
        subtitle(
            world, of.root, f"{of.path}.srt", of, language=None, needs_review=True, review_reason="mixed"
        )
    places = [place for item in review(owner, "language")["items"] for place in item["places"]]
    assert {(place["name"], place["episode"], place["episode_id"]) for place in places} == {
        ("Bron", 2, second), ("Bron", None, None), ("Film", None, None),
    }  # fmt: skip


def everything_in(folder: Path) -> dict[str, tuple[bytes, int]]:
    return {
        str(path): (hashlib.sha256(path.read_bytes()).digest(), path.stat().st_mtime_ns)
        for path in folder.rglob("*")
        if path.is_file()
    }


def test_suggested_names_change_nothing(owner: Owner, world: World) -> None:
    film = world.film(name="Film", path="Film/Film.mkv")
    known = {"language": "sv", "language_from": LanguageFrom.TEXT}
    names = {
        "Film/Film.srt": {"language": "es", "language_from": LanguageFrom.TEXT},
        "Film/Film.1.srt": known,
        "Film/Film.2.srt": known,
        "Film/Film.2.ass": known,
        "Film/Film.sdh.srt": {**known, "language": "en", "form": Form.SDH},
        "Film/Film.forced.srt": {**known, "language": "de", "form": Form.FORCED},
        "Film/FILM.DE.Forced.srt": {"language": "de", "name_language": "de", "form": Form.FORCED},
        "Film/Film.old.srt": {**known, "language": "fr"},
        "Film/Film.FR.srt": {"language": "fr", "name_language": "fr", "missing_since": NOW},
        "Film/Film.en.srt": {"language": "en", "name_language": "en"},
        # Renamed, so what was found with the old name is about to be looked at again.
        "Film/Film.new.srt": {**known, "check_state": CheckState.PENDING},
    }
    folder = world.folder / "root0"
    make_library(folder, {name: name.encode() for name in (*names, "Film/Film.mkv")})
    for name, values in names.items():
        subtitle(world, film.root, name, film, **values)
    before = everything_in(folder)
    with world.sessions() as db:
        rows = db.execute(select(SubtitleFile.id, SubtitleFile.path)).all()

    answer = review(owner, "names")
    found = {
        item["path"].rpartition("/")[2]: (item["suggestion"]["name"], item["suggestion"]["conflict"])
        for item in answer["items"]
    }
    assert found == {
        "Film.srt": ("Film.es.srt", None),
        "Film.1.srt": ("Film.sv.srt", "twice"),
        "Film.2.srt": ("Film.sv.srt", "twice"),
        "Film.2.ass": ("Film.sv.ass", None),
        "Film.sdh.srt": ("Film.en.sdh.srt", None),
        "Film.forced.srt": ("Film.de.forced.srt", "taken"),
        "Film.old.srt": ("Film.fr.srt", None),
    }
    assert answer["total"] == answer["counts"]["names"] == 7
    assert everything_in(folder) == before
    with world.sessions() as db:
        assert db.execute(select(SubtitleFile.id, SubtitleFile.path)).all() == rows


def test_two_subtitles_in_different_parts_want_the_same_name(owner: Owner, world: World) -> None:
    film = world.film(name="Film", path="Film/Film.mkv")
    for n in range(26):
        subtitle(world, film.root, f"Film/Film.{n:02}.srt", film, language="sv")
    [last] = review(owner, "names", skip=25)["items"]
    assert last["suggestion"] == {"name": "Film.sv.srt", "conflict": "twice"}


@pytest.mark.parametrize(
    ("path", "query"),
    [
        ("/titles", {"kind": "film"}),
        ("/titles", {"show": "both"}),
        ("/titles", {"lang": "sv-SE"}),
        ("/titles", {"lang": "xx"}),
        ("/titles", {"profile": 0}),
        ("/titles", {"profile": 2**63}),
        ("/titles", {"sort": "size"}),
        ("/titles", {"skip": -1}),
        ("/titles", {"at": 0}),
        ("/titles", {"limit": 0}),
        ("/titles", {"limit": 201}),
        ("/titles", {"q": "x" * 5000}),
        ("/atlas", {"lang": "xx"}),
        ("/atlas", {"gaps": "maybe"}),
        ("/overview", {"kind": "film"}),
        ("/coverage/history", {"days": 0}),
        ("/coverage/history", {"days": 5000}),
        ("/activity", {"kind": "danced"}),
        ("/activity", {"from": "yesterday"}),
        ("/activity", {"to": "9999-12-31"}),
        ("/activity", {"type": "x"}),
        ("/review", {"tab": "x"}),
        ("/review", {}),
    ],
)
def test_a_bad_filter(owner: Owner, path: str, query: dict[str, object]) -> None:
    owner.refused("GET", path, None, 422, "invalid_request", **query)


def test_unknown_ids(owner: Owner) -> None:
    for path in ("/titles/9", "/titles/9/poster", "/titles/9/background", "/titles/9/lanes"):
        owner.refused("GET", path, None, 404, "not_found")
    owner.refused("GET", f"/titles/{2**63}", None, 422, "invalid_request")


def test_names_that_are_not_text(owner: Owner, world: World) -> None:
    film = world.film()
    with world.sessions.begin() as db:
        file = db.get_one(MediaFile, film.id)
        file.raw_path = b"Film/F\xffilm.mkv"
    subtitle(world, film.root, "Film/F\udcffilm.srt", film, language="sv")
    subtitle(world, film.root, "Film/F\udcffilm.1.srt", film, language="de")
    world.refresh()
    [(title, _)] = film.places
    assert owner.get(f"/titles/{title}")["files"][0]["path"] == "Film/F\ufffdilm.mkv"
    suggestions = [item["suggestion"]["name"] for item in review(owner, "names")["items"]]
    assert suggestions == ["F\ufffdilm.de.srt", "F\ufffdilm.sv.srt"]


def test_no_answer_has_the_token(house: Home) -> None:
    """`at_home` looks for it in all answers."""
    read_all(house)
    for path in (
        "/titles", "/titles/1", "/titles/1/lanes", "/overview", "/atlas", "/coverage/history", "/activity",
        "/scans", "/roots", "/servers",
    ):  # fmt: skip
        house.get(path)
    house.get("/review", tab="names")
    house.ask("POST", "/files/1/retry")
    assert len(house.answers) > 11


def test_folders_that_vanished_during_a_scan_are_named(house: Home) -> None:
    with sessions_of(house.client).begin() as db:
        db.execute(update(Scan).values(vanished=["Film", "F\udcff"]))
    [scan] = house.get("/scans")["items"]
    assert (scan["vanished"], scan["vanished_total"]) == (["Film", "F\ufffd"], 2)


def test_the_folders_of_a_title(owner: Owner, world: World) -> None:
    shows = world.root(MediaKind.SERIES)
    show, episodes = world.title(MediaKind.SERIES, episodes=2, name="Show")
    other, [its] = world.title(MediaKind.SERIES, episodes=1, name="Other")
    world.add(
        Video("Drama/Show/Season 1/1.mkv", shows, [(show, episodes[0])]),
        Video("Drama/Show/Season 2/2.mkv", shows, [(show, episodes[1])]),
        Video("Drama/Show 2/1.mkv", shows, [(other, its)]),
    )
    mixed, [one] = world.title(MediaKind.SERIES, episodes=1, name="Mixed")
    world.add(Video("Mixed/A/1.mkv", shows, [(mixed, one)]), Video("Mixed/Unknown.mkv", shows, []))
    film = world.film(path="Film.mkv")
    gone = world.film(path="Gone/Gone.mkv", gone=True)
    world.film(path="Gone.mkv")
    with world.sessions() as db:
        assert folders_to_scan(db, show) == {shows: ["Drama/Show"]}
        assert folders_to_scan(db, other) == {shows: ["Drama/Show 2"]}
        assert folders_to_scan(db, mixed) == {shows: ["Mixed/A"]}
        assert folders_to_scan(db, film.places[0][0]) == {film.root: None}
        assert folders_to_scan(db, gone.places[0][0]) == {gone.root: ["Gone"]}


def test_a_subtitle_at_the_same_path_in_another_root_says_nothing(owner: Owner, world: World) -> None:
    title, _ = world.title(name="Film")
    roots = [world.root(MediaKind.MOVIE), world.root(MediaKind.MOVIE)]
    videos = [Video("Film/Film.mkv", root, [(title, None)]) for root in roots]
    world.add(*videos)
    for video in videos:
        world.add_beside(video, Beside("en"))
    with world.sessions.begin() as db:
        db.execute(update(SubtitleFile).values(raw_path=b"Film/Film.en.srt", path="Film/Film.en.srt"))
        for minute, video, type in ((1, videos[0], "video"), (2, videos[1], "subtitle")):
            path = "Film/Film.mkv" if type == "video" else "Film/Film.en.srt"
            db.add(
                Event(
                    at=NOW + timedelta(minutes=minute),
                    kind="replaced",
                    actor=Actor.SCHEDULE,
                    media_file_id=video.id,
                    detail={"type": type, "path": path},
                )
            )
    files = owner.get(f"/titles/{title}")["files"]
    older = {file["id"]: [each["older_than_video"] for each in file["subtitles"]] for file in files}
    assert older == {videos[0].id: [True], videos[1].id: [False]}
