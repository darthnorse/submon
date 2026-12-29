"""SubDL, with answers in the form that the site gave on 2026-12-28. The key in them is made up."""

import http.server
import logging
import threading
import time
import traceback
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
import responses
from sqlalchemy import text

from api import config_in, sessions_of, signed_in
from provider_contract import contract_checks
from submon.downloads.search import Video, Wish, rank
from submon.providers import http as web
from submon.providers import subdl as subdl_module
from submon.providers.base import FailureKind, MediaKind, ProviderAdapter, ProviderFailure, VideoQuery, Work
from submon.providers.sites import SUBDL
from submon.providers.subdl import subdl
from test_archive import packed

KEY = "k3y-s3cret"
API = "https://api.subdl.com/api/v1/subtitles"
FILES = "https://dl.subdl.com/subtitle"
SRT = b"1\n00:00:01,000 --> 00:00:02,000\nHej\n"
SWEDISH = frozenset({"sv"})
FILM = VideoQuery(
    MediaKind.MOVIE, "The Matrix", "The.Matrix.1999.1080p.BluRay.x264-GROUP.mkv", 1999, imdb_id="tt0133093"
)
EPISODE = VideoQuery(
    *(MediaKind.EPISODE, "Breaking Bad", "Breaking.Bad.S01E01.720p.BluRay.x264-NTb.mkv"),
    **{"season": 1, "episode": 1, "imdb_id": "tt0903747"},
)
MATRIX = {
    **{"sd_id": 1, "type": "movie", "name": "The Matrix", "imdb_id": "tt0133093", "tmdb_id": 603},
    **{"first_air_date": None, "year": 1999},
}
SHOW = {
    **{"sd_id": 2, "type": "tv", "name": "Breaking Bad", "imdb_id": "tt0903747", "tmdb_id": 1396},
    **{"first_air_date": "2008-01-20", "year": 2008},
}


def one(id: str, **values: Any) -> dict[str, Any]:
    return {
        **{"release_name": "The.Matrix.1999.1080p.BluRay.x264-GROUP", "name": "SUBDL.com::matrix.zip"},
        **{"lang": "swedish", "author": "ann", "url": f"/subtitle/{id}?api_key={KEY}"},
        **{"subtitlePage": "/s/info/1", "season": 0, "episode": None, "language": "SV", "hi": False},
        **{"releases": [], "episode_from": None, "episode_end": 0, "full_season": False},
    } | values


def part(id: str, episode: int = 1, **values: Any) -> dict[str, Any]:
    numbers = {"season": 1, "episode": episode, "episode_from": episode, "episode_end": episode}
    return one(id, release_name="Breaking.Bad.S01E01.720p.BluRay.x264-NTb", **numbers | values)


def pack(id: str, **values: Any) -> dict[str, Any]:
    about = {"season": 1, "full_season": True, "release_name": "Breaking.Bad.S01.720p.BluRay.x264-NTb"}
    return one(id, **about | values)


@pytest.fixture
def mock() -> Iterator[responses.RequestsMock]:
    with responses.RequestsMock(assert_all_requests_are_fired=False) as mock:
        yield mock


@pytest.fixture(autouse=True)
def public(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(web, "addresses_of", lambda _: {"93.184.215.14"})


def answer(mock: responses.RequestsMock, work: dict[str, Any], *found: dict[str, Any]) -> None:
    body = {"status": True, "results": [work], "subtitles": list(found), "totalPages": 1, "currentPage": 1}
    mock.get(API, json=body)


def search(video: VideoQuery = FILM, adapter: ProviderAdapter | None = None) -> list[Any]:
    return (adapter or subdl(KEY)).search(video, SWEDISH, timeout=5)


def failure(call: Callable[[], object]) -> ProviderFailure:
    with pytest.raises(ProviderFailure) as caught:
        call()
    return caught.value


def asked(mock: responses.RequestsMock) -> dict[str, str]:
    return {
        name: values[0] for name, values in parse_qs(urlsplit(mock.calls[-1].request.url or "").query).items()
    }


def test_contract(mock: responses.RequestsMock) -> None:
    answer(mock, MATRIX, one("1-2.zip"))
    mock.get(f"{FILES}/1-2.zip", body=packed({"matrix.srt": SRT}))
    contract_checks(subdl(KEY), FILM, SWEDISH)


def test_a_film(mock: responses.RequestsMock) -> None:
    answer(mock, MATRIX, one("561231-514801.zip"))
    [found] = search()
    assert asked(mock) == {
        **{"api_key": KEY, "type": "movie", "imdb_id": "tt0133093", "languages": "SV"},
        **{"subs_per_page": "30", "releases": "1"},
    }
    assert (found.id, found.language, found.forced) == ("561231-514801.zip", "sv", None)
    assert found.work == Work(MediaKind.MOVIE, "The Matrix", 1999, imdb_id="tt0133093", tmdb_id="603")
    [ranked] = rank(Video(1, 1), FILM, [found], Wish("sv", ("sv",)))
    assert (ranked.fit, ranked.title_only) == ("file", False)


def test_an_episode(mock: responses.RequestsMock) -> None:
    answer(
        *(mock, SHOW, part("1-1.zip"), pack("1-2.zip"), part("1-3.zip", episode=2)),
        *(pack("1-4.zip", season=2), part("1-5.zip", episode=None, episode_from=1, episode_end=3)),
    )
    found = search(EPISODE)
    numbers = {name: asked(mock)[name] for name in ("type", "imdb_id", "season_number", "episode_number")}
    assert numbers == {"type": "tv", "imdb_id": "tt0903747", "season_number": "1", "episode_number": "1"}
    assert [each.id for each in found] == ["1-1.zip", "1-2.zip"]
    right = Work(MediaKind.EPISODE, "Breaking Bad", 2008, 1, 1, imdb_id="tt0903747", tmdb_id="1396")
    assert [each.work for each in found] == [right, right]
    fits = [each.fit for each in rank(Video(1, 1), EPISODE, found, Wish("sv", ("sv",)))]
    assert fits == ["file", "release"]


def test_the_tmdb_id_without_an_imdb_id_and_never_the_title_alone(mock: responses.RequestsMock) -> None:
    answer(mock, MATRIX, one("1-1.zip"))
    assert search(replace(FILM, imdb_id=None, tmdb_id="603"))
    assert (asked(mock)["tmdb_id"], "imdb_id" in asked(mock)) == ("603", False)


def test_the_work_is_known_only_when_there_is_one(mock: responses.RequestsMock) -> None:
    body = {
        "status": True,
        "results": [MATRIX, MATRIX | {"imdb_id": "tt0234215"}],
        "subtitles": [one("1-1.zip")],
    }
    mock.get(API, json=body)
    assert rank(Video(1, 1), FILM, search(), Wish("sv", ("sv",))) == []


def test_the_release_that_fits_best_is_named(mock: responses.RequestsMock) -> None:
    names = ["The.Matrix.1999.DVDRip-OTHER", "The.Matrix.1999.720p.BluRay.x264-GROUP"]
    answer(mock, MATRIX, one("1-1.zip", release_name="Matrix", releases=names))
    [found] = search()
    assert found.release == names[1]
    assert {"source", "release_group"} <= found.matches


def test_hearing_impaired_yes_is_not_known(mock: responses.RequestsMock) -> None:
    answer(mock, MATRIX, one("1-1.zip", hi=True), one("1-2.zip", hi=False), one("1-3.zip", hi=None))
    assert [each.hearing_impaired for each in search()] == [None, False, None]


def test_what_cannot_be_opened_or_asked_for_is_left_out(mock: responses.RequestsMock) -> None:
    urls = [f"/subtitle/1-1.rar?api_key={KEY}", "/subtitle/../x.zip", "https://other.example/1.zip", None]
    odd = [one("x", url=url) for url in urls]
    answer(mock, MATRIX, *odd, one("1-1.zip", language="XX"), one("1-2.srt"))
    assert [each.id for each in search()] == ["1-2.srt"]


@pytest.mark.parametrize(
    ("tag", "codes"),
    [
        ("es-419", "ES"),
        ("es", "ES"),
        ("pt-BR", "BR_PT,PT"),
        ("pt-PT", "PT"),
        ("nb", "NO"),
        ("zh-Hans", "ZH"),
        ("zh", "ZH,ZH_BG"),
    ],
)
def test_languages(mock: responses.RequestsMock, tag: str, codes: str) -> None:
    answer(mock, MATRIX)
    subdl(KEY).search(FILM, frozenset({tag}), timeout=5)
    assert asked(mock)["languages"] == codes


def test_a_plain_file_and_an_archive_without_the_right_one(mock: responses.RequestsMock) -> None:
    answer(mock, SHOW, part("1-1.srt"), pack("1-2.zip"))
    mock.get(f"{FILES}/1-1.srt", body=SRT)
    other = packed({"Breaking.Bad.S01E02.srt": SRT})
    mock.get(f"{FILES}/1-2.zip", body=other)
    adapter = subdl(KEY)
    plain, season = search(EPISODE, adapter)
    assert adapter.fetch(plain, timeout=5) == SRT
    # The check of the text then says what is wrong with it.
    assert adapter.fetch(season, timeout=5) == other


def test_a_season_from_one_pack_costs_one_download(
    mock: responses.RequestsMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = [1000.0]
    monkeypatch.setattr(subdl_module, "monotonic", lambda: now[0])
    files = {f"Breaking.Bad.S01E{n:02}.srt": SRT + str(n).encode() for n in range(1, 8)}
    mock.get(f"{FILES}/1-2.zip", body=packed(files))
    mock.get(f"{FILES}/1-3.zip", body=packed(files))
    answer(mock, SHOW, pack("1-2.zip"), pack("1-3.zip"))
    adapter = subdl(KEY)

    def fetch(place: int, episode: int = 1) -> bytes:
        found = search(replace(EPISODE, episode=episode), adapter)[place]
        return adapter.fetch(found, timeout=5)

    def fetched() -> int:
        return sum("dl.subdl.com" in (call.request.url or "") for call in mock.calls)

    assert [fetch(0, n) for n in range(1, 8)] == list(files.values())
    assert fetched() == 1
    now[0] += 3601
    fetch(0)
    assert fetched() == 2
    monkeypatch.setattr(subdl_module, "MOST_KEPT", len(packed(files)) + 10)
    fetch(1)
    fetch(1)
    assert fetched() == 3
    fetch(0)
    assert fetched() == 4


def test_used_up_says_until_when(mock: responses.RequestsMock) -> None:
    answer(mock, MATRIX, one("1-1.zip"))
    body = {"error": "api_download_limit_exceeded", "limit": 50, "retryAfterSeconds": 65450}
    mock.get(f"{FILES}/1-1.zip", status=429, json=body)
    adapter = subdl(KEY)
    [found] = search(adapter=adapter)
    said = failure(lambda: adapter.fetch(found, timeout=5))
    assert (said.kind, said.retry_after) == (FailureKind.RATE_LIMIT, 65450)
    assert adapter.quota() is None


@pytest.mark.parametrize(
    ("said", "kind"),
    [
        ({"json": {"status": False, "error": "Invalid API key"}}, FailureKind.AUTH),
        ({"status": 403, "json": {"status": False}}, FailureKind.AUTH),
        ({"status": 401}, FailureKind.AUTH),
        ({"json": {"status": False, "error": "invalid_api_key"}}, FailureKind.AUTH),
        ({"json": {"status": False, "error": "api_key not found"}}, FailureKind.AUTH),
        ({"json": {"status": False, "error": "api_search_limit_exceeded"}}, FailureKind.RATE_LIMIT),
        ({"json": {"status": False, "error": "something else"}}, FailureKind.PERMANENT),
        ({"json": ["odd"]}, FailureKind.PERMANENT),
        ({"status": 502}, FailureKind.TRANSIENT),
    ],
)
def test_a_key_is_proved_by_a_search(mock: responses.RequestsMock, said: Any, kind: FailureKind) -> None:
    mock.get(API, **said)
    assert failure(lambda: subdl("wrong").prove(timeout=5)).kind is kind
    assert len(mock.calls) == 1


@pytest.mark.parametrize(
    ("status", "kind"),
    [(401, FailureKind.AUTH), (403, FailureKind.AUTH), (502, FailureKind.TRANSIENT)],
)
def test_a_file_is_asked_for_once_and_with_the_key(
    mock: responses.RequestsMock, status: int, kind: FailureKind
) -> None:
    mock.get(API, json={"status": True, "results": [MATRIX], "subtitles": [one("1-1.zip")]})
    asked = mock.get(f"{FILES}/1-1.zip", status=status)
    adapter = subdl(KEY)
    [found] = adapter.search(FILM, SWEDISH, timeout=5)
    assert failure(lambda: adapter.fetch(found, timeout=5)).kind is kind
    assert asked.call_count == 1


def test_a_refusal_by_the_host_it_leads_to_says_nothing_of_the_key(mock: responses.RequestsMock) -> None:
    answer(mock, MATRIX, one("1-1.zip"))
    mock.get(f"{FILES}/1-1.zip", status=302, headers={"Location": "https://files.example.com/1"})
    mock.get("https://files.example.com/1", status=403)
    adapter = subdl(KEY)
    [found] = adapter.search(FILM, SWEDISH, timeout=5)
    assert failure(lambda: adapter.fetch(found, timeout=5)).kind is FailureKind.TRANSIENT


def test_only_so_many_names_are_read(mock: responses.RequestsMock) -> None:
    names = ["x" * 1_000_000, *(f"Other.{n}" for n in range(50_000))]
    answer(mock, MATRIX, one("1-1.zip", releases=names))
    begun = time.monotonic()
    [found] = search()
    assert found.release == "The.Matrix.1999.1080p.BluRay.x264-GROUP"
    assert time.monotonic() - begun < 2


def test_one_file_for_a_whole_season_is_for_no_episode(mock: responses.RequestsMock) -> None:
    mock.get(API, json={"status": True, "results": [SHOW], "subtitles": [pack("1-1.srt")]})
    mock.get(f"{FILES}/1-1.srt", body=SRT)
    adapter = subdl(KEY)
    [found] = adapter.search(EPISODE, SWEDISH, timeout=5)
    assert failure(lambda: adapter.fetch(found, timeout=5)).kind is FailureKind.PERMANENT


def test_a_film_it_does_not_know(mock: responses.RequestsMock) -> None:
    mock.get(API, json={"status": False, "error": "can't find movie or tv"})
    assert search() == []
    subdl(KEY).prove(timeout=5)


class _Site(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        place = urlsplit(self.path).path
        status = {"/busy": 503, "/moved.zip": 302}.get(place, 200)
        self.send_response(status)
        if status == 302:
            self.send_header("Location", f"/subtitle/1-1.zip?api_key={KEY}")
        self.end_headers()
        self.wfile.write(packed({"a.srt": SRT}) if place.endswith("1-1.zip") else b"{}")

    def log_message(self, *_: Any) -> None:
        pass


def test_the_key_is_in_no_record_and_no_failure(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """With a real server, as the library that sends the requests logs their addresses."""
    monkeypatch.setattr(web.Session, "_require_public", lambda *_: None)
    caplog.set_level(logging.DEBUG)
    failures = []
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    at = f"http://127.0.0.1:{server.server_port}"
    adapter: Any = subdl(KEY)
    handle = subdl_module._File("1-1.zip", None, None, whole_season=False)
    found = subdl_module.Candidate("subdl", "1-1.zip", "sv", None, None, None, frozenset(), handle)
    monkeypatch.setattr(subdl_module, "FILES", f"{at}/subtitle")
    assert adapter.fetch(found, timeout=5) == SRT
    for api, files in (("/busy", "/busy"), ("/", "/gone"), ("/", "/subtitle")):
        monkeypatch.setattr(subdl_module, "API", at + api)
        monkeypatch.setattr(subdl_module, "FILES", at + files)
        failures.append(failure(lambda: adapter.search(FILM, SWEDISH, timeout=5)))
    moved = replace(found, handle=replace(handle, name="../moved.zip"))
    monkeypatch.setattr(subdl_module, "FILES", f"{at}/subtitle")
    adapter.fetch(moved, timeout=5)
    server.shutdown()
    server.server_close()
    failures.append(failure(lambda: adapter.search(FILM, SWEDISH, timeout=5)))
    failures.append(failure(lambda: adapter.fetch(found, timeout=5)))
    told = [
        *(repr(each) for each in failures),
        *("".join(traceback.format_exception(each)) for each in failures),
    ]
    assert len(caplog.records) > 0
    assert KEY not in "".join([caplog.text, *told, repr(adapter), repr(found), repr(handle)])


def test_the_key_is_only_sealed_in_the_database(tmp_path: Path, mock: responses.RequestsMock) -> None:
    answer(mock, MATRIX, one("1-1.zip"))
    with signed_in(config_in(tmp_path), sites=(SUBDL,)) as client:
        answers = [
            client.put("/api/v1/providers/subdl", json={"secret": KEY}),
            client.get("/api/v1/providers"),
            client.get("/api/v1/providers/subdl/allowance"),
        ]
        assert answers[0].json()["is_on"]
        with sessions_of(client)() as db:
            assert db.scalar(text("SELECT count(*) FROM provider")) == 1
        for file in (tmp_path / "config").rglob("*"):
            assert not file.is_file() or KEY.encode() not in file.read_bytes()
    assert KEY not in "".join(each.text for each in answers)
