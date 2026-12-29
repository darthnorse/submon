"""Which results are for a video, and in which order the owner sees them."""

import os
import threading
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import sleep
from typing import Any

import pytest
from sqlalchemy.orm import Session, sessionmaker

from fakes import FakeOpenSubtitles
from library_db import opened
from submon.db.models import MediaFile, Provider, Root
from submon.downloads import search
from submon.downloads.accounts import Refused
from submon.downloads.search import Found, Results, query_for
from submon.downloads.sites import Sites
from submon.kinds import HearingImpaired
from submon.kinds import MediaKind as TitleKind
from submon.profiles.model import Policy, Rule
from submon.providers.base import Candidate, FailureKind, MediaKind, ProviderFailure, Quota, VideoQuery, Work
from world import Video, World

MATRIX = Work(MediaKind.MOVIE, "The Matrix", 1999, imdb_id="tt0133093")
NAME = "The.Matrix.1999.1080p.BluRay.x264-GROUP"
SAME_RELEASE = frozenset({"release_group", "source"})


@pytest.fixture
def sessions(tmp_path: Path) -> Iterator[sessionmaker[Session]]:
    with opened(tmp_path / "config") as found:
        yield found


@pytest.fixture
def world(sessions: sessionmaker[Session], tmp_path: Path) -> World:
    world = World(sessions, tmp_path)
    world.root()
    world.root(TitleKind.SERIES)
    with sessions.begin() as db:
        db.add(Provider(site="opensubtitlescom", user_name="ann", secret="right password"))
    return world


@pytest.fixture
def site() -> FakeOpenSubtitles:
    return FakeOpenSubtitles([])


@pytest.fixture
def results(world: World, site: FakeOpenSubtitles) -> Results:
    return Results(world.sessions, Sites(world.sessions, {"opensubtitlescom": "app-key"}, site.sites))


def result(id: str, language: str = "es-419", **values: Any) -> Candidate:
    about: dict[str, Any] = {"release": None, "hearing_impaired": False, "forced": False} | {
        "matches": frozenset(),
        "work": MATRIX,
        "machine_translated": False,
    }
    return Candidate(provider="opensubtitlescom", id=id, language=language, handle="link", **about | values)


def matrix(world: World, policy: Policy | None = None, **values: Any) -> Video:
    profile = world.profile(policy) if policy else None
    about: dict[str, Any] = {"name": "The Matrix", "year": 1999, "imdb_id": "tt0133093"}
    video = world.film(path=f"Films/{NAME}.mkv", **about | values)
    if profile:
        with world.sessions.begin() as db:
            db.get_one(MediaFile, video.id).profile_id = profile
    return video


def spanish(*choices: str, **values: Any) -> Policy:
    return Policy((Rule("es", choices),), **values)


def ids(found: tuple[Found, ...]) -> list[str]:
    return [each.candidate.id for each in found]


def test_a_film_is_described_by_the_media_server(world: World) -> None:
    film = matrix(world, name="Törst", year=2009)
    with world.sessions() as db:
        assert query_for(db, film.id) == VideoQuery(
            MediaKind.MOVIE, "Törst", f"{NAME}.mkv", year=2009, size=1, imdb_id="tt0133093"
        )


def test_an_episode_sends_the_ids_of_its_show(world: World) -> None:
    show, episodes = world.title(TitleKind.SERIES, 3, "Show", imdb_id="tt5", tmdb_id="6", tvdb_id="7")
    video = world.add(Video("Wrong Name S09E09.mkv", 2, [(show, episodes[2])]))
    with world.sessions() as db:
        query = query_for(db, video.id)
    assert (query.kind, query.title, query.season, query.episode) == (MediaKind.EPISODE, "Show", 1, 3)
    assert (query.imdb_id, query.tmdb_id, query.tvdb_id) == ("tt5", "6", "7")


def test_a_video_the_server_does_not_know_is_not_searched(
    world: World, results: Results, site: FakeOpenSubtitles
) -> None:
    show, _ = world.title(TitleKind.SERIES, 1)
    unknown = world.add(Video("The.Matrix.1999.mkv", 1, []))
    no_episode = world.add(Video("Show/S01E01.mkv", 2, [(show, None)]))
    gone = matrix(world, gone=True)
    codes = []
    for id in (unknown.id, no_episode.id, gone.id, 999):
        with pytest.raises(Refused) as caught:
            results.search(id, "es")
        codes.append(caught.value.code)
    assert codes == ["not_identified", "not_identified", "unknown_file", "unknown_file"]
    assert site.accounts == []


def test_other_films_are_left_out(world: World, results: Results, site: FakeOpenSubtitles) -> None:
    other = "tt0234215"
    site.candidates = [
        result("same"),
        result("other title, same id", work=replace(MATRIX, title="Matrix")),
        result("sequel", work=Work(MediaKind.MOVIE, "The Matrix Reloaded", 2003, imdb_id=other)),
        result("same title, other id", work=replace(MATRIX, imdb_id=other)),
        result("no id", work=replace(MATRIX, imdb_id=None)),
        result("no id, other title", work=Work(MediaKind.MOVIE, "The Silence of the Lambs", 1991)),
        result("no id, other year", work=Work(MediaKind.MOVIE, "The Matrix", 2021)),
        result("an episode", work=Work(MediaKind.EPISODE, "The Matrix")),
        result("nothing said", work=Work()),
        result("no title", work=Work(MediaKind.MOVIE, None, 1999)),
        result("a malformed id", work=replace(MATRIX, imdb_id="ttx")),
        result("a malformed id beside a good one", work=replace(MATRIX, tmdb_id="none")),
        result("ids that contradict each other", work=replace(MATRIX, tmdb_id="604")),
    ]
    found = results.search(matrix(world, tmdb_id="603").id, "es").found
    assert {each.candidate.id: each.title_only for each in found} == {
        "same": False,
        "other title, same id": False,
        "no id": True,
        "a malformed id": True,
        "a malformed id beside a good one": False,
        "ids that contradict each other": True,
    }


def test_other_episodes_are_left_out(world: World, results: Results, site: FakeOpenSubtitles) -> None:
    show, episodes = world.title(TitleKind.SERIES, 2, "Show", imdb_id="tt0000005")
    video = world.add(Video("a.mkv", 2, [(show, episodes[1])]))
    right = Work(MediaKind.EPISODE, "Show", None, 1, 2, imdb_id="tt0000005")
    site.candidates = [
        result("right", work=right),
        result("next", work=replace(right, episode=3)),
        result("special", work=replace(right, season=0)),
        result("other show", work=replace(right, imdb_id="tt0000006")),
    ]
    assert ids(results.search(video.id, "es").found) == ["right"]


@pytest.mark.parametrize("id", [None, "tt0000005"])
def test_an_episode_needs_its_numbers(
    world: World, results: Results, site: FakeOpenSubtitles, id: str | None
) -> None:
    show, episodes = world.title(TitleKind.SERIES, 2, "Show", imdb_id="tt0000005")
    video = world.add(Video("a.mkv", 2, [(show, episodes[1])]))
    right = Work(MediaKind.EPISODE, "Show", None, 1, 2, imdb_id=id)
    site.candidates = [
        result("right", work=right),
        result("no season", work=replace(right, season=None)),
        result("no number", work=replace(right, episode=None)),
    ]
    assert ids(results.search(video.id, "es").found) == ["right"]


def test_order_and_its_reason(
    world: World, results: Results, site: FakeOpenSubtitles, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Results, "_fingerprint", lambda *_: "0" * 16)
    site.candidates = [
        result("rest"),
        result("source, machine", matches=frozenset({"source"}), machine_translated=True),
        result("source, impaired", matches=frozenset({"source"}), hearing_impaired=True),
        result("source", matches=frozenset({"source"})),
        result("group alone", matches=frozenset({"release_group"})),
        result("release", matches=SAME_RELEASE, release="The.Matrix.1999.720p.BluRay.x264-GROUP"),
        result("hash, machine", same_file=True, machine_translated=True),
        result("hash", same_file=True),
        result("file, machine", matches=SAME_RELEASE, release=NAME, machine_translated=True),
        result("file", matches=SAME_RELEASE, file_name=f"{NAME.lower()}.srt"),
    ]
    policy = spanish("es-419", hearing_impaired=HearingImpaired.REJECT)
    found = results.search(matrix(world, policy).id, "es").found
    assert [(each.candidate.id, each.fit) for each in found] == [
        ("hash", "hash"),
        ("file", "file"),
        ("release", "release"),
        ("source", "source"),
        ("source, impaired", "source"),
        ("rest", "other"),
        ("group alone", "other"),
        ("hash, machine", "hash"),
        ("file, machine", "file"),
        ("source, machine", "source"),
    ]


@pytest.mark.parametrize(
    ("better", "worse"),
    [
        ({"matches": SAME_RELEASE}, {"trusted": True, "downloads": 90_000}),
        ({}, {"work": replace(MATRIX, imdb_id=None), "trusted": True}),
        ({"hearing_impaired": False}, {"hearing_impaired": True, "trusted": True}),
        ({"language": "es-419"}, {"language": "es-ES", "trusted": True}),
        ({"trusted": True}, {"downloads": 90_000}),
        ({"trusted": True}, {"trusted": None, "downloads": 90_000}),
        ({"downloads": 17_000}, {"downloads": 1_600}),
        ({"downloads": 1_000}, {}),
    ],
)
def test_each_step_of_the_order_counts_more_than_the_next(
    world: World, results: Results, site: FakeOpenSubtitles, better: dict[str, Any], worse: dict[str, Any]
) -> None:
    site.candidates = [result("worse", **worse), result("better", **better)]
    film = matrix(world, spanish("es-419", "es-ES", hearing_impaired=HearingImpaired.REJECT))
    assert ids(results.search(film.id, "es").found) == ["better", "worse"]


def test_about_as_many_downloads_leave_the_order_of_the_site(
    world: World, results: Results, site: FakeOpenSubtitles
) -> None:
    site.candidates = [
        result("1", downloads=1_600),
        result("2", downloads=1_700),
        result("3", downloads=9_000),
    ]
    assert ids(results.search(matrix(world).id, "es").found) == ["1", "2", "3"]


def on_disk(world: World, film: Video, content: bytes) -> None:
    with world.sessions.begin() as db:
        file = db.get_one(MediaFile, film.id)
        root = db.get_one(Root, file.root_id)
        path = Path(os.fsdecode(root.raw_path), os.fsdecode(file.raw_path))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        file.size, file.mtime_ns = path.stat().st_size, path.stat().st_mtime_ns


def test_the_fingerprint_of_the_file_is_sent(world: World, results: Results, site: FakeOpenSubtitles) -> None:
    film = matrix(world)
    results.search(film.id, "es")
    on_disk(world, film, bytes(131_072))
    results.search(film.id, "es")
    with world.sessions.begin() as db:
        db.get_one(MediaFile, film.id).mtime_ns = 5
    results.search(film.id, "es")
    # Not when it is away, nor when it is no longer the file that SubMon knows.
    assert [query.fingerprint for query, _ in site.asked] == [None, "0000000000020000", None]


def test_a_share_that_hangs_does_not_hold_a_search(
    world: World, results: Results, site: FakeOpenSubtitles, monkeypatch: pytest.MonkeyPatch
) -> None:
    film = matrix(world)
    on_disk(world, film, bytes(131_072))
    site.candidates = [result("1")]
    answers = threading.Event()
    monkeypatch.setattr(search, "_FINGERPRINT_LIMIT", 0.05)
    monkeypatch.setattr(search, "fingerprint", lambda *_: str(answers.wait(20)))
    try:
        assert ids(results.search(film.id, "es").found) == ["1"]
    finally:
        answers.set()
    assert site.asked[0][0].fingerprint is None


def test_a_batch_waits_longer_for_a_disk_that_wakes_up(
    world: World, results: Results, site: FakeOpenSubtitles, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(search, "_FINGERPRINT_LIMIT", 0.05)
    monkeypatch.setattr(search, "fingerprint", lambda *_: (sleep(0.4), "0" * 16)[1])
    film = matrix(world)
    on_disk(world, film, bytes(131_072))
    results.search(film.id, "es")
    results.find(film.id, "es")
    assert [query.fingerprint for query, _ in site.asked] == [None, "0" * 16]


def test_without_a_fingerprint_none_is_for_the_same_file(
    world: World, results: Results, site: FakeOpenSubtitles, monkeypatch: pytest.MonkeyPatch
) -> None:
    film = matrix(world)
    site.candidates = [result("1", same_file=True)]
    for answer, expected in ((None, False), ("0" * 16, True)):
        monkeypatch.setattr(Results, "_fingerprint", lambda *_, answer=answer: answer)
        [found] = results.search(film.id, "es").found
        assert (found.candidate.same_file, found.fit == "hash") == (expected, expected)


def test_a_fingerprint_does_not_make_it_the_right_film(
    world: World, results: Results, site: FakeOpenSubtitles
) -> None:
    other = replace(MATRIX, title="The Matrix Reloaded", imdb_id="tt0234215")
    site.candidates = [result("other", work=other, same_file=True), result("right")]
    assert ids(results.search(matrix(world).id, "es").found) == ["right"]


@pytest.mark.parametrize(
    ("wish", "expected"),
    [
        (HearingImpaired.ACCEPT, ["yes", "no", "unknown"]),
        (HearingImpaired.REQUIRE, ["yes", "unknown", "no"]),
        (HearingImpaired.REJECT, ["no", "unknown", "yes"]),
    ],
)
def test_hearing_impaired_as_the_profile_wants_it(
    world: World, results: Results, site: FakeOpenSubtitles, wish: HearingImpaired, expected: list[str]
) -> None:
    flags = {"yes": True, "no": False, "unknown": None}
    site.candidates = [result(id, hearing_impaired=flag) for id, flag in flags.items()]
    film = matrix(world, spanish("es-419", hearing_impaired=wish))
    assert ids(results.search(film.id, "es").found) == expected


def test_a_name_without_a_release_group_is_not_that_of_one_file(
    world: World, results: Results, site: FakeOpenSubtitles
) -> None:
    film = world.film(name="The Matrix", year=1999, imdb_id="tt0133093", path="The Matrix (1999).mkv")
    site.candidates = [result("1", release="The Matrix (1999)")]
    assert results.search(film.id, "es").found[0].fit == "other"


def test_a_region_is_only_what_the_provider_states(
    world: World, results: Results, site: FakeOpenSubtitles
) -> None:
    site.candidates = [
        result("generic", "es", matches=SAME_RELEASE, release="The.Matrix.LATINO"),
        result("european", "es-ES"),
        result("latin", "es-419"),
        result("forced", "es-419", forced=True),
    ]
    found = results.search(matrix(world, spanish("es-419")).id, "es").found
    assert site.asked[0][1] == {"es-419"}
    assert [(each.candidate.id, each.language_name, each.apart) for each in found] == [
        ("latin", "Latin American Spanish", None),
        ("generic", "Spanish, region not stated", "region_not_stated"),
        ("european", "European Spanish", "other_region"),
        ("forced", "Latin American Spanish", "forced_only"),
    ]


def test_the_preferred_region_comes_first_among_equals(
    world: World, results: Results, site: FakeOpenSubtitles
) -> None:
    site.candidates = [result("generic", "es"), result("european", "es-ES"), result("latin")]
    found = results.search(matrix(world, spanish("es-419", "es-ES", "es")).id, "es").found
    assert ids(found) == ["latin", "european", "generic"]
    assert {each.apart for each in found} == {None}


def test_without_a_rule_every_region_is_as_good(
    world: World, results: Results, site: FakeOpenSubtitles
) -> None:
    site.candidates = [result("european", "es-ES"), result("norwegian", "no")]
    film = matrix(world)
    assert [each.apart for each in results.search(film.id, "es").found] == [None]
    norwegian = results.search(film.id, "nb").found
    assert [(each.language, each.apart) for each in norwegian] == [("nb", None)]


def test_a_language_the_provider_does_not_have_is_not_an_empty_result(
    world: World, results: Results, site: FakeOpenSubtitles
) -> None:
    with pytest.raises(Refused) as caught:
        results.search(matrix(world).id, "cy")
    assert caught.value.code == "language_not_offered"
    assert site.calls == 0


def test_an_uploaded_name_cannot_break_the_answer(
    world: World, results: Results, site: FakeOpenSubtitles
) -> None:
    site.candidates = [result("1", release="a\ud800\n\x1b[0mb" + "x" * 5000), result("2", release="\n")]
    first, second = results.search(matrix(world).id, "es").found
    assert first.release
    first.release.encode()
    assert first.release.isprintable()
    assert len(first.release) <= 300
    assert second.release is None


def test_results_can_be_taken_for_half_an_hour(world: World, site: FakeOpenSubtitles) -> None:
    now = 1000.0
    results = Results(
        world.sessions, Sites(world.sessions, {"opensubtitlescom": "app-key"}, site.sites), clock=lambda: now
    )
    site.candidates = [result("1")]
    film = matrix(world)
    kept = results.search(film.id, "es")
    assert kept.expires_at - datetime.now(UTC) == pytest.approx(
        timedelta(minutes=30), abs=timedelta(seconds=5)
    )
    now += 1799
    taken = results.take(kept.id, "opensubtitlescom:1")
    assert taken.candidate.handle == "link"
    assert (taken.video.id, taken.video.version, taken.wanted) == (film.id, 2, "es")
    for search_id, result_id in ((kept.id, "2"), ("unknown", "1")):
        with pytest.raises(Refused, match="Search again"):
            results.take(search_id, result_id)
    now += 1
    with pytest.raises(Refused) as caught:
        results.take(kept.id, "opensubtitlescom:1")
    assert caught.value.code == "search_again"


def test_only_some_searches_are_kept(world: World, results: Results, site: FakeOpenSubtitles) -> None:
    site.candidates = [result("1")]
    film = matrix(world)
    searches = [results.search(film.id, "es").id for _ in range(51)]
    assert results.take(searches[1], "opensubtitlescom:1")
    with pytest.raises(Refused):
        results.take(searches[0], "opensubtitlescom:1")


def test_what_is_left_is_worth_no_failed_search(
    world: World, results: Results, site: FakeOpenSubtitles, monkeypatch: pytest.MonkeyPatch
) -> None:
    film = matrix(world)
    site.allowance = Quota(7, 100, None)
    assert results.search(film.id, "es").answers.said["opensubtitlescom"].quota == site.allowance

    def fail() -> Quota:
        raise ProviderFailure(FailureKind.TRANSIENT, "answered 500")

    monkeypatch.setattr(site, "quota", fail)
    assert results.search(film.id, "es").answers.said["opensubtitlescom"].quota is None


def test_one_account_is_signed_in_once(world: World, results: Results, site: FakeOpenSubtitles) -> None:
    film = matrix(world)
    for _ in range(3):
        results.search(film.id, "es")
    assert site.accounts == [("app-key", "ann", "right password", False)]
