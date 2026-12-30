import contextlib
import json
import logging
import re
import socket
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any

import pytest
import requests
import responses

from provider_contract import contract_checks
from submon.downloads.search import Video, Wish, rank
from submon.providers import http, subliminal_adapter
from submon.providers.base import (
    FailureKind,
    MediaKind,
    ProviderAdapter,
    ProviderFailure,
    Quota,
    VideoQuery,
    Work,
)
from submon.providers.subliminal_adapter import opensubtitles_com, subtis, subvault

SRT = b"1\n00:00:01,000 --> 00:00:02,000\nHola\n"
FILM = VideoQuery(MediaKind.MOVIE, "The Matrix", "The.Matrix.1999.1080p.BluRay.x264-GROUP.mkv", year=1999)
EPISODE = VideoQuery(
    MediaKind.EPISODE, "Breaking Bad", "Breaking.Bad.S01E01.720p.HDTV-LOL.mkv", season=1, episode=1
)
KEY, USER, PASSWORD = "key-s3cret", "user-s3cret", "password-s3cret"
SUBVAULT = "https://api.subvault.tv"
SUBTIS = "https://api.subt.is/v1"
OPENSUBTITLES = "https://api.opensubtitles.com/api/v1"
OPENSUBTITLES_VIP = "https://vip-api.opensubtitles.com/api/v1"


def opensubtitles() -> ProviderAdapter:
    return opensubtitles_com(api_key=KEY, username=USER, password=PASSWORD)


def stub_subvault(mock: responses.RequestsMock) -> None:
    mock.get(re.compile(f"{SUBVAULT}/shows/search/.*"), json={"shows": [{"id": 7, "name": "Breaking Bad"}]})
    found = {
        "hearingImpaired": True,
        "downloadUri": "/subtitles/download/3Df15bUM",
        "version": "HDTV LOL",
    }
    body = {"episode": {"title": "Pilot", "number": 1, "season": 1}, "matchingSubtitles": [found]}
    mock.get(re.compile(f"{SUBVAULT}/subtitles/get/7/1/1/.*"), json=body)
    mock.get(f"{SUBVAULT}/subtitles/download/3Df15bUM", body=SRT, content_type="application/x-subrip")


def stub_subtis(mock: responses.RequestsMock) -> None:
    link = "https://files.subt.is/matrix.srt"
    body = {"subtitle": {"subtitle_link": link}, "title": {"title_name": "The Matrix"}}
    mock.get(re.compile(f"{SUBTIS}/subtitle/find/file/name/.*"), json=body)
    mock.get(link, body=SRT)


def os_item(number: int, language: str, **attributes: Any) -> dict[str, Any]:
    details = {
        "title": "The Matrix",
        "movie_name": "1999 - The Matrix",
        "feature_type": "Movie",
        "year": 1999,
    }
    defaults = {
        "language": language,
        "hearing_impaired": False,
        "foreign_parts_only": True,
        "release": "The.Matrix.1999.1080p.BluRay.x264-GROUP",
        "download_count": 5,
        "machine_translated": False,
        "fps": 23.976,
        "feature_details": details,
        "files": [{"file_id": number, "file_name": "matrix.srt"}],
    }
    return {"id": str(number), "attributes": defaults | attributes}


def stub_opensubtitles(
    mock: responses.RequestsMock, *, base: str = OPENSUBTITLES, remaining: int = 99
) -> None:
    mock.get(f"{base}/subtitles", json={"data": [os_item(1, "es")], "total_pages": 1})
    link = "https://files.opensubtitles.example/1.srt"
    mock.post(f"{base}/download", json={"link": link, "remaining": remaining})
    mock.get(link, body=SRT)


@dataclass(frozen=True)
class Case:
    make: Callable[[], ProviderAdapter]
    stub: Callable[[responses.RequestsMock], None]
    video: VideoQuery


CASES = [
    pytest.param(Case(subvault, stub_subvault, EPISODE), id="subvault"),
    pytest.param(Case(subtis, stub_subtis, FILM), id="subtis"),
    pytest.param(Case(opensubtitles, stub_opensubtitles, FILM), id="opensubtitles"),
]
every_provider = pytest.mark.parametrize("case", CASES)
SPANISH = frozenset({"es"})


@pytest.fixture
def mock() -> Any:
    with responses.RequestsMock(assert_all_requests_are_fired=False) as mock:
        for base in (OPENSUBTITLES, OPENSUBTITLES_VIP):
            mock.post(f"{base}/login", json={"token": "token-s3cret"})
        yield mock


PUBLIC, PRIVATE = "93.184.215.14", "192.168.1.1"


@pytest.fixture(autouse=True)
def names(monkeypatch: pytest.MonkeyPatch) -> dict[str, set[str]]:
    """What the names of hosts lead to, without asking anybody. All others are public."""
    known: dict[str, set[str]] = {}
    monkeypatch.setattr(
        http,
        "addresses_of",
        lambda host: known.get(host, {host if host[-1].isdigit() or ":" in host else PUBLIC}),
    )
    return known


def failure(call: Callable[[], object]) -> ProviderFailure:
    with pytest.raises(ProviderFailure) as caught:
        call()
    return caught.value


@every_provider
def test_contract(case: Case, mock: responses.RequestsMock) -> None:
    case.stub(mock)
    contract_checks(case.make(), case.video, SPANISH)


def test_subvault_uses_new_address(mock: responses.RequestsMock) -> None:
    stub_subvault(mock)
    found = subvault().search(EPISODE, SPANISH, timeout=5)
    assert found[0].hearing_impaired is True
    assert found[0].release == "HDTV LOL"
    assert "season" in found[0].matches
    assert all(call.request.url.startswith(SUBVAULT) for call in mock.calls)
    assert mock.calls[0].request.headers["User-Agent"].startswith("SubMon v")


@pytest.mark.parametrize(
    ("status", "headers", "kind", "retry_after"),
    [
        (503, {}, FailureKind.TRANSIENT, None),
        (429, {"Retry-After": "30"}, FailureKind.RATE_LIMIT, 30.0),
        (401, {}, FailureKind.AUTH, None),
        (403, {}, FailureKind.AUTH, None),
        (418, {}, FailureKind.PERMANENT, None),
    ],
)
@every_provider
def test_server_error_is_not_no_results(
    case: Case,
    mock: responses.RequestsMock,
    status: int,
    headers: dict[str, str],
    kind: FailureKind,
    retry_after: float | None,
) -> None:
    mock.get(re.compile(".*"), status=status, headers=headers)
    error = failure(lambda: case.make().search(case.video, SPANISH, timeout=5))
    assert (error.kind, error.retry_after) == (kind, retry_after)


@every_provider
def test_not_found_is_no_results(case: Case, mock: responses.RequestsMock) -> None:
    mock.get(re.compile(".*"), status=404)
    assert case.make().search(case.video, SPANISH, timeout=5) == []


@pytest.mark.parametrize("error", [requests.ConnectionError("no route"), requests.ReadTimeout("slow")])
@every_provider
def test_connection_error_and_timeout_are_transient(
    case: Case, mock: responses.RequestsMock, error: Exception
) -> None:
    mock.get(re.compile(".*"), body=error)
    assert failure(lambda: case.make().search(case.video, SPANISH, timeout=5)).kind is FailureKind.TRANSIENT


@pytest.mark.parametrize("body", ["<html>maintenance</html>", "[1]", '{"shows": [{}], "data": [{}]}'])
@pytest.mark.parametrize("case", [CASES[0], CASES[2]])
def test_unexpected_answer_is_permanent(case: Case, mock: responses.RequestsMock, body: str) -> None:
    mock.get(re.compile(".*"), body=body, content_type="application/json")
    assert failure(lambda: case.make().search(case.video, SPANISH, timeout=5)).kind is FailureKind.PERMANENT


def test_malformed_json_from_subtis_is_permanent(mock: responses.RequestsMock) -> None:
    mock.get(re.compile(".*"), body="<html>maintenance</html>")
    assert failure(lambda: subtis().search(FILM, SPANISH, timeout=5)).kind is FailureKind.PERMANENT


@pytest.mark.parametrize("requested", [{"es-419"}, {"es-ES"}, {"es-419", "es-ES"}])
@pytest.mark.parametrize("case", CASES[:2])
def test_regional_request_searches_generic_spanish_once(
    case: Case, mock: responses.RequestsMock, requested: set[str]
) -> None:
    case.stub(mock)
    case.make().search(case.video, SPANISH, timeout=5)
    generic = [call.request.url for call in mock.calls]
    mock.calls.reset()
    found = case.make().search(case.video, frozenset(requested), timeout=5)
    assert [call.request.url for call in mock.calls] == generic
    assert {candidate.language for candidate in found} == {"es"}


@pytest.mark.parametrize(
    ("requested", "codes"),
    [
        ({"es-419"}, "ea,es"),
        ({"es-ES"}, "es,sp"),
        ({"es"}, "ea,es,sp"),
        ({"es-MX"}, "ea,es"),
        ({"es-AR"}, "ea,es"),
        ({"zh-HK"}, "zh-cn,zh-tw"),
        ({"zh-Hant"}, "zh-cn,zh-tw"),
        ({"es-es"}, "es,sp"),
        ({"PT-br"}, "pt-br"),
        ({"es-invalid"}, "ea,es,sp"),
        ({"pt"}, "pt-br,pt-pt"),
        ({"zh"}, "zh-cn,zh-tw"),
        ({"nb"}, "no"),
    ],
)
def test_opensubtitles_language_codes(mock: responses.RequestsMock, requested: set[str], codes: str) -> None:
    mock.get(f"{OPENSUBTITLES}/subtitles", json={"data": [], "total_pages": 0})
    opensubtitles().search(FILM, frozenset(requested), timeout=5)
    assert mock.calls[-1].request.params["languages"] == codes


def test_opensubtitles_reports_the_spanish_region(mock: responses.RequestsMock) -> None:
    items = [os_item(1, "es"), os_item(2, "ea"), os_item(3, "sp")]
    mock.get(f"{OPENSUBTITLES}/subtitles", json={"data": items, "total_pages": 1})
    adapter = opensubtitles()
    found = {candidate.id: candidate.language for candidate in adapter.search(FILM, SPANISH, timeout=5)}
    assert found == {"1": "es", "2": "es-419", "3": "es-ES"}
    assert adapter.capabilities.reports_region
    assert {"es", "es-419", "es-ES"} <= adapter.capabilities.languages
    assert not subtis().capabilities.reports_region
    assert subtis().capabilities.languages == {"es"}


def test_subvault_ids_are_complete(mock: responses.RequestsMock) -> None:
    stub_subvault(mock)
    assert subvault().search(EPISODE, SPANISH, timeout=5)[0].id == "3Df15bUM"


def test_quota_follows_the_last_download(mock: responses.RequestsMock) -> None:
    stub_opensubtitles(mock)
    reset = datetime.now(UTC) + timedelta(hours=2)
    answer = {"link": "https://files.opensubtitles.example/1.srt", "remaining": 99}
    mock.replace("POST", f"{OPENSUBTITLES}/download", json=answer | {"reset_time_utc": reset.isoformat()})
    adapter = opensubtitles()
    adapter.fetch(adapter.search(FILM, SPANISH, timeout=5)[0], timeout=5)
    assert adapter.quota() == Quota(remaining=99, limit=None, resets_at=reset)


def test_unsupported_media_makes_no_request(mock: responses.RequestsMock) -> None:
    assert subtis().search(EPISODE, SPANISH, timeout=5) == []
    assert subvault().search(FILM, SPANISH, timeout=5) == []
    assert len(mock.calls) == 0


def test_unsupported_language_makes_no_request(mock: responses.RequestsMock) -> None:
    assert subtis().search(FILM, frozenset({"sv", "en"}), timeout=5) == []
    assert len(mock.calls) == 0


def test_title_cannot_change_the_address(mock: responses.RequestsMock) -> None:
    mock.get(re.compile(".*"), status=404)
    video = VideoQuery(MediaKind.EPISODE, "../../admin?x=1#y", "a.mkv", season=1, episode=1)
    subvault().search(video, SPANISH, timeout=5)
    assert re.fullmatch(f"{SUBVAULT}/shows/search/[^/?#]+", mock.calls[0].request.url)


@pytest.mark.parametrize("path", ["/media/private/The.Matrix.mkv", r"D:\private\The.Matrix.mkv"])
def test_only_the_file_name_is_sent(mock: responses.RequestsMock, path: str) -> None:
    mock.get(re.compile(".*"), status=404)
    video = VideoQuery(MediaKind.MOVIE, "The Matrix", path)
    subtis().search(video, SPANISH, timeout=5)
    assert all("private" not in call.request.url for call in mock.calls)


@pytest.mark.parametrize("status", [406, 407])
def test_download_limit_is_rate_limit(mock: responses.RequestsMock, status: int) -> None:
    mock.get(f"{OPENSUBTITLES}/subtitles", json={"data": [os_item(1, "es")], "total_pages": 1})
    reset = (datetime.now(UTC) + timedelta(hours=2)).isoformat()
    mock.post(f"{OPENSUBTITLES}/download", status=status, json={"remaining": -1, "reset_time_utc": reset})
    adapter = opensubtitles()
    found = adapter.search(FILM, SPANISH, timeout=5)
    error = failure(lambda: adapter.fetch(found[0], timeout=5))
    assert error.kind is FailureKind.RATE_LIMIT
    assert error.retry_after == pytest.approx(7200, abs=30)


def test_last_allowed_download_is_kept(mock: responses.RequestsMock) -> None:
    stub_opensubtitles(mock, remaining=0)
    adapter = opensubtitles()
    assert adapter.fetch(adapter.search(FILM, SPANISH, timeout=5)[0], timeout=5) == SRT


def test_a_count_of_none_left_does_not_stop_the_next_download(mock: responses.RequestsMock) -> None:
    stub_opensubtitles(mock)
    reset = (datetime.now(UTC) + timedelta(hours=2)).isoformat()
    answer = {"link": "https://files.opensubtitles.example/1.srt", "remaining": 0, "reset_time_utc": reset}
    mock.replace("POST", f"{OPENSUBTITLES}/download", json=answer)
    adapter = opensubtitles()
    found = adapter.search(FILM, SPANISH, timeout=5)[0]
    assert [adapter.fetch(found, timeout=5) for _ in range(2)] == [SRT, SRT]


def test_vip_uses_vip_address(mock: responses.RequestsMock) -> None:
    vip = OPENSUBTITLES_VIP
    stub_opensubtitles(mock, base=vip)
    adapter = opensubtitles_com(api_key=KEY, username=USER, password=PASSWORD, vip=True)
    found = adapter.search(FILM, SPANISH, timeout=5)
    assert found[0].provider == "opensubtitlescom"
    adapter.fetch(found[0], timeout=5)
    assert {call.request.url.split("/api/")[0] for call in mock.calls[:-1]} == {vip.split("/api/")[0]}


def test_quota(mock: responses.RequestsMock) -> None:
    mock.get(
        f"{OPENSUBTITLES}/infos/user", json={"data": {"allowed_downloads": 1000, "remaining_downloads": 998}}
    )
    assert opensubtitles().quota() == Quota(remaining=998, limit=1000, resets_at=None)
    told = {"allowed_downloads": 1000, "remaining_downloads": 0, "reset_time_utc": "2026-12-28T23:59:59.000Z"}
    mock.replace("GET", f"{OPENSUBTITLES}/infos/user", json={"data": told})
    reset = datetime(2026, 12, 28, 23, 59, 59, tzinfo=UTC)
    assert opensubtitles().quota() == Quota(remaining=0, limit=1000, resets_at=reset)
    assert subtis().quota() is None


def test_each_account_logs_in_for_itself(mock: responses.RequestsMock) -> None:
    stub_opensubtitles(mock)
    for user in ("first", "second"):
        adapter = opensubtitles_com(api_key=KEY, username=user, password=PASSWORD)
        for _ in range(2):
            adapter.fetch(adapter.search(FILM, SPANISH, timeout=5)[0], timeout=5)
    logins = [json.loads(call.request.body) for call in mock.calls if call.request.url.endswith("/login")]
    assert [login["username"] for login in logins] == ["first", "second"]


def test_rejected_login_is_auth(mock: responses.RequestsMock) -> None:
    stub_opensubtitles(mock)
    mock.replace("POST", f"{OPENSUBTITLES}/login", status=401)
    assert failure(lambda: opensubtitles().search(FILM, SPANISH, timeout=5)).kind is FailureKind.AUTH


def test_search_is_logged_in(mock: responses.RequestsMock) -> None:
    stub_opensubtitles(mock)
    opensubtitles().search(FILM, SPANISH, timeout=5)
    assert mock.calls[-1].request.headers["Authorization"] == "Bearer token-s3cret"


def test_expired_token_logs_in_again(mock: responses.RequestsMock) -> None:
    stub_opensubtitles(mock)
    adapter = opensubtitles()
    found = adapter.search(FILM, SPANISH, timeout=5)
    adapter.fetch(found[0], timeout=5)
    mock.remove("POST", f"{OPENSUBTITLES}/download")
    mock.post(f"{OPENSUBTITLES}/download", status=401)
    link = "https://files.opensubtitles.example/1.srt"
    mock.post(f"{OPENSUBTITLES}/download", json={"link": link, "remaining": 5})
    assert adapter.fetch(found[0], timeout=5) == SRT
    assert logins(mock) == 2


def test_a_refused_new_token_is_not_tried_again(mock: responses.RequestsMock) -> None:
    stub_opensubtitles(mock)
    adapter = opensubtitles()
    adapter.search(FILM, SPANISH, timeout=5)
    mock.replace("GET", f"{OPENSUBTITLES}/subtitles", status=401)
    assert failure(lambda: adapter.search(FILM, SPANISH, timeout=5)).kind is FailureKind.AUTH
    assert logins(mock) == 2


def logins(mock: responses.RequestsMock) -> int:
    return sum(call.request.url.endswith("/login") for call in mock.calls)


def searched(mock: responses.RequestsMock) -> list[dict[str, str]]:
    asked = [call.request.params for call in mock.calls if "/subtitles?" in call.request.url]
    return [
        {name: value for name, value in each.items() if name not in ("languages", "page")} for each in asked
    ]


def test_the_fingerprint_goes_along_with_each_question(mock: responses.RequestsMock) -> None:
    mock.get(f"{OPENSUBTITLES}/subtitles", json={"data": [], "total_pages": 0})
    film = replace(FILM, imdb_id="tt0133093", fingerprint="00000000000200ff")
    opensubtitles().search(film, SPANISH, timeout=5)
    hash = {"moviehash": "00000000000200ff"}
    assert searched(mock) == [
        {"imdb_id": "133093"} | hash,
        {"query": "the matrix", "year": "1999"} | hash,
    ]


@pytest.mark.parametrize(
    ("said", "expected"),
    [
        ({}, (False, None, 5)),
        ({"moviehash_match": True, "from_trusted": True, "new_download_count": 38}, (True, True, 38)),
        ({"moviehash_match": False, "from_trusted": False, "download_count": 0}, (False, False, 0)),
        ({"moviehash_match": "no", "from_trusted": "no", "download_count": "many"}, (False, None, None)),
        ({"download_count": None, "new_download_count": -1, "from_trusted": None}, (False, None, None)),
        ({"download_count": True, "new_download_count": [1]}, (False, None, None)),
    ],
)
def test_what_is_missing_or_malformed_is_not_known(
    mock: responses.RequestsMock, said: dict[str, Any], expected: tuple[bool, bool | None, int | None]
) -> None:
    mock.get(f"{OPENSUBTITLES}/subtitles", json={"data": [os_item(1, "es", **said)], "total_pages": 1})
    [found] = opensubtitles().search(FILM, SPANISH, timeout=5)
    assert (found.same_file, found.trusted, found.downloads) == expected


def test_the_order_is_that_of_the_provider(mock: responses.RequestsMock) -> None:
    items = [os_item(1, "es", download_count=5), os_item(2, "es", download_count=900)]
    mock.get(f"{OPENSUBTITLES}/subtitles", json={"data": items, "total_pages": 1})
    assert [found.id for found in opensubtitles().search(FILM, SPANISH, timeout=5)] == ["1", "2"]


@pytest.mark.parametrize(
    ("video", "expected"),
    [
        (
            replace(FILM, imdb_id="tt0133093", tmdb_id="603"),
            [{"imdb_id": "133093"}, {"query": "the matrix", "year": "1999"}],
        ),
        (replace(FILM, tmdb_id="603"), [{"tmdb_id": "603"}, {"query": "the matrix", "year": "1999"}]),
        (
            replace(EPISODE, imdb_id="tt0903747", year=2008, season=0),
            [
                {"parent_imdb_id": "903747", "season_number": "0", "episode_number": "1"},
                {"query": "breaking bad", "season_number": "0", "episode_number": "1"},
            ],
        ),
    ],
)
def test_opensubtitles_is_asked_by_id_and_by_title(
    mock: responses.RequestsMock, video: VideoQuery, expected: list[dict[str, str]]
) -> None:
    mock.get(f"{OPENSUBTITLES}/subtitles", json={"data": [], "total_pages": 0})
    opensubtitles().search(video, SPANISH, timeout=5)
    assert searched(mock) == expected


def test_opensubtitles_says_what_a_result_is_for(mock: responses.RequestsMock) -> None:
    details = {
        "feature_type": "Episode",
        "title": "Pilot",
        "movie_name": "Breaking Bad - S00E01 Pilot",
        "parent_title": "Breaking Bad",
        "imdb_id": 959621,
        "parent_imdb_id": 903747,
        "parent_tmdb_id": 1396,
        "season_number": 0,
        "episode_number": 1,
    }
    parts = [{"file_id": n, "file_name": f"cd{n}.srt"} for n in (1, 2)]
    items = [
        os_item(1, "es", feature_details=details, ai_translated=True),
        os_item(2, "es", machine_translated=True),
        os_item(3, "es", files=parts),
    ]
    mock.get(f"{OPENSUBTITLES}/subtitles", json={"data": items, "total_pages": 1})
    first, second = opensubtitles().search(EPISODE, SPANISH, timeout=5)
    assert first.work == Work(
        MediaKind.EPISODE, "Breaking Bad", None, 0, 1, imdb_id="tt0903747", tmdb_id="1396"
    )
    assert second.work == Work(MediaKind.MOVIE, "The Matrix", 1999)
    assert (first.machine_translated, second.machine_translated) == (True, True)
    assert first.file_name == "matrix.srt"


@every_provider
def test_secrets_do_not_leak(
    case: Case, mock: responses.RequestsMock, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    case.stub(mock)
    adapter = case.make()
    found = adapter.search(case.video, SPANISH, timeout=5)
    adapter.fetch(found[0], timeout=5)
    file_request = mock.calls[-1].request
    mock.reset()
    mock.get(re.compile(".*"), status=500, body=f"{KEY} {PASSWORD}")
    error = failure(lambda: adapter.search(case.video, SPANISH, timeout=5))
    seen = f"{caplog.text} {error!r} {error} {adapter!r} {found!r} {vars(adapter)!r}"
    assert "s3cret" not in seen
    assert "s3cret" not in str(file_request.headers)


@every_provider
def test_oversized_answer_is_refused(
    case: Case, mock: responses.RequestsMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(http, "MAX_RESPONSE_BYTES", 10)
    case.stub(mock)
    assert failure(lambda: case.make().search(case.video, SPANISH, timeout=5)).kind is FailureKind.PERMANENT


@pytest.mark.parametrize(
    ("answer", "kind"),
    [
        ({"body": b""}, FailureKind.PERMANENT),
        ({"status": 404}, FailureKind.PERMANENT),
        ({"status": 403}, FailureKind.TRANSIENT),
        ({"body": "<html>busy</html>", "content_type": "text/html"}, FailureKind.TRANSIENT),
    ],
)
@every_provider
def test_bad_download_is_a_failure(
    case: Case, mock: responses.RequestsMock, answer: dict[str, Any], kind: FailureKind
) -> None:
    case.stub(mock)
    adapter = case.make()
    found = adapter.search(case.video, SPANISH, timeout=5)
    adapter.fetch(found[0], timeout=5)
    mock.replace("GET", mock.calls[-1].request.url, **answer)
    assert failure(lambda: adapter.fetch(found[0], timeout=5)).kind is kind


def test_flags_a_provider_does_not_report_stay_unknown(mock: responses.RequestsMock) -> None:
    for stub in (stub_subvault, stub_subtis, stub_opensubtitles):
        stub(mock)
    flags = [
        (found.hearing_impaired, found.forced)
        for adapter, video in ((subvault(), EPISODE), (subtis(), FILM), (opensubtitles(), FILM))
        for found in adapter.search(video, SPANISH, timeout=5)
    ]
    assert flags == [(True, None), (None, None), (False, True)]


def test_download_needs_https(mock: responses.RequestsMock) -> None:
    body = {"subtitle": {"subtitle_link": "http://192.168.1.1/admin"}, "title": {"title_name": "The Matrix"}}
    mock.get(re.compile(f"{SUBTIS}/subtitle/find/file/name/.*"), json=body)
    adapter = subtis()
    found = adapter.search(FILM, SPANISH, timeout=5)
    assert failure(lambda: adapter.fetch(found[0], timeout=5)).kind is FailureKind.PERMANENT
    assert len(mock.calls) == 1


@pytest.mark.parametrize("path", ["login", "subtitles"])
@pytest.mark.parametrize("target", ["https://elsewhere.example/a", "http://api.opensubtitles.com/a"])
def test_api_redirect_elsewhere_is_refused(mock: responses.RequestsMock, path: str, target: str) -> None:
    stub_opensubtitles(mock)
    method = "POST" if path == "login" else "GET"
    mock.replace(method, f"{OPENSUBTITLES}/{path}", status=307, headers={"Location": target})
    mock.add(responses.Response(method, target, json={"token": "x", "data": []}))
    assert failure(lambda: opensubtitles().search(FILM, SPANISH, timeout=5)).kind is FailureKind.PERMANENT
    assert target not in [call.request.url for call in mock.calls]


def test_download_may_move_to_another_https_host(mock: responses.RequestsMock) -> None:
    stub_subtis(mock)
    moved = "https://storage.example/a.srt"
    mock.replace("GET", "https://files.subt.is/matrix.srt", status=302, headers={"Location": moved})
    mock.get(moved, body=SRT)
    adapter = subtis()
    assert adapter.fetch(adapter.search(FILM, SPANISH, timeout=5)[0], timeout=5) == SRT


@pytest.mark.parametrize(
    "answer",
    [
        {"headers": {"Location": "http://192.168.1.1/admin"}},
        {"headers": {"Location": "https://files.subt.is/matrix.srt"}},
        {"headers": {"Location": "https://storage.example/a.srt"}, "body": b"x" * 2000},
    ],
    ids=["plain-http", "loop", "huge-body"],
)
def test_unsafe_download_redirect_is_refused(
    mock: responses.RequestsMock, monkeypatch: pytest.MonkeyPatch, answer: dict[str, Any]
) -> None:
    monkeypatch.setattr(http, "MAX_RESPONSE_BYTES", 1000)
    stub_subtis(mock)
    mock.get("http://192.168.1.1/admin", body=SRT)
    mock.get("https://storage.example/a.srt", body=SRT)
    mock.replace("GET", "https://files.subt.is/matrix.srt", status=302, **answer)
    adapter = subtis()
    found = adapter.search(FILM, SPANISH, timeout=5)
    assert failure(lambda: adapter.fetch(found[0], timeout=5)).kind is FailureKind.PERMANENT


def test_downloaded_bytes_are_unchanged(mock: responses.RequestsMock) -> None:
    stub_subtis(mock)
    content = SRT.replace(b"\n", b"\r\n")
    mock.replace("GET", "https://files.subt.is/matrix.srt", body=content)
    adapter = subtis()
    assert adapter.fetch(adapter.search(FILM, SPANISH, timeout=5)[0], timeout=5) == content


def subvault_answers(mock: responses.RequestsMock, *versions: str, **values: Any) -> None:
    """As the site answered on 2026-12-28."""
    show = {"id": "a1", "name": "Breaking Bad", "tvDbId": 81189, "tmdbId": 1396, "slug": "breaking-bad"}
    mock.get(f"{SUBVAULT}/shows/external/tvdb/81189", json={"shows": [show]})
    mock.get(f"{SUBVAULT}/shows/search/Breaking%20Bad", json={"shows": [show]})
    found = [
        {
            **{"subtitleId": f"0FrHxk{n}", "version": version, "completed": True, "hearingImpaired": False},
            **{"corrected": True, "hd": False, "downloadUri": f"/subtitles/download/0FrHxk{n}"},
            **{"language": "Swedish", "downloadCount": 186, "source": "Addic7ed", "qualities": []},
            "release": None,
        }
        | values
        for n, version in enumerate(versions)
    ]
    episode = {"season": 1, "number": 1, "title": "Pilot", "show": "Breaking Bad", "discovered": None}
    mock.get(f"{SUBVAULT}/subtitles/get/a1/1/1/swe", json={"matchingSubtitles": found, "episode": episode})


KNOWN_EPISODE = replace(EPISODE, tvdb_id="81189")
SWEDISH = frozenset({"sv"})


def test_subvault_states_the_work(mock: responses.RequestsMock) -> None:
    subvault_answers(mock, "DVDRip ORPHEUS")
    [found] = subvault().search(KNOWN_EPISODE, SWEDISH, timeout=5)
    assert found.work == Work(
        MediaKind.EPISODE, "Breaking Bad", season=1, episode=1, tvdb_id="81189", tmdb_id="1396"
    )
    assert (found.id, found.downloads, found.release) == ("0FrHxk0", 186, "DVDRip ORPHEUS")


def test_unfinished_ones_are_left_out(mock: responses.RequestsMock) -> None:
    subvault_answers(mock, "LOL", completed=False)
    assert subvault().search(KNOWN_EPISODE, SWEDISH, timeout=5) == []


@pytest.mark.parametrize(
    ("query", "title_only"),
    [
        (KNOWN_EPISODE, [False]),
        (EPISODE, [True]),
        (replace(EPISODE, tmdb_id="1396"), [False]),
        (replace(EPISODE, tmdb_id="99"), []),
    ],
)
def test_found_by_an_id_is_sure(
    mock: responses.RequestsMock, query: VideoQuery, title_only: list[bool]
) -> None:
    subvault_answers(mock, "LOL")
    found = subvault().search(query, SWEDISH, timeout=5)
    ranked = rank(Video(1, 1), query, found, Wish("sv", ("sv",)))
    assert [each.title_only for each in ranked] == title_only


@pytest.mark.parametrize(
    ("version", "fit"),
    [
        ("NTb", "release"),
        ("WEB-DL NTb", "release"),
        ("FQM", "other"),
        ("HDTV NTb", "other"),
        ("720p.ORENJI", "other"),
        ("", "other"),
    ],
)
def test_the_release_group_alone_is_the_same_release(
    mock: responses.RequestsMock, version: str, fit: str
) -> None:
    subvault_answers(mock, version)
    query = replace(KNOWN_EPISODE, file_name="Show.S01E01.1080p.AMZN.WEB-DL.DDP5.1.H.264-NTb.mkv")
    found = subvault().search(query, SWEDISH, timeout=5)
    [ranked] = rank(Video(1, 1), query, found, Wish("sv", ("sv",)))
    assert ranked.fit == fit


def test_known_show_id_finds_a_show_with_another_title(mock: responses.RequestsMock) -> None:
    stub_subvault(mock)
    mock.get(f"{SUBVAULT}/shows/external/tvdb/81189", json={"shows": [{"id": 7, "name": "Breaking Bad"}]})
    video = VideoQuery(MediaKind.EPISODE, "Purasuta", "a.mkv", season=1, episode=1, tvdb_id="81189")
    assert "series" in subvault().search(video, SPANISH, timeout=5)[0].matches


@pytest.mark.parametrize("answer", [{"status": 404}, {"json": {"shows": []}}])
def test_unknown_show_id_falls_back_to_the_title(mock: responses.RequestsMock, answer: Any) -> None:
    stub_subvault(mock)
    mock.get(f"{SUBVAULT}/shows/external/tvdb/81189", **answer)
    assert subvault().search(replace(EPISODE, tvdb_id="81189"), SPANISH, timeout=5)


def test_episode_needs_its_numbers(mock: responses.RequestsMock) -> None:
    with pytest.raises(ValueError, match="season and episode"):
        subvault().search(VideoQuery(MediaKind.EPISODE, "Show", "a.mkv"), SPANISH, timeout=5)


def test_forced_and_hearing_impaired_together(mock: responses.RequestsMock) -> None:
    item = os_item(1, "es", hearing_impaired=True, foreign_parts_only=True, release=None)
    mock.get(f"{OPENSUBTITLES}/subtitles", json={"data": [item], "total_pages": 1})
    found = opensubtitles().search(FILM, SPANISH, timeout=5)[0]
    assert (found.hearing_impaired, found.forced, found.release) == (True, True, "matrix.srt")


def test_later_not_found_keeps_earlier_results(mock: responses.RequestsMock) -> None:
    mock.get(f"{OPENSUBTITLES}/subtitles", json={"data": [os_item(1, "es")], "total_pages": 1})
    mock.get(f"{OPENSUBTITLES}/subtitles", status=404)
    assert opensubtitles().search(replace(FILM, imdb_id="tt0133093"), SPANISH, timeout=5)


def test_missing_login_page_is_a_failure(mock: responses.RequestsMock) -> None:
    stub_opensubtitles(mock)
    mock.replace("POST", f"{OPENSUBTITLES}/login", status=404)
    assert failure(lambda: opensubtitles().search(FILM, SPANISH, timeout=5)).kind is FailureKind.PERMANENT


def test_subtis_tries_the_name_after_a_rejected_size(mock: responses.RequestsMock) -> None:
    stub_subtis(mock)
    mock.get(f"{SUBTIS}/subtitle/find/file/bytes/5", status=400)
    assert subtis().search(replace(FILM, size=5), SPANISH, timeout=5)


def test_refused_download_empties_the_quota(mock: responses.RequestsMock) -> None:
    stub_opensubtitles(mock)
    reset = (datetime.now(UTC) + timedelta(hours=2)).isoformat()
    adapter = opensubtitles()
    found = adapter.search(FILM, SPANISH, timeout=5)
    mock.replace("POST", f"{OPENSUBTITLES}/download", status=406, json={"reset_time_utc": reset})
    failure(lambda: adapter.fetch(found[0], timeout=5))
    quota = adapter.quota()
    assert quota is not None
    assert quota.remaining == 0
    assert quota.resets_at is not None


def test_norwegian_meets_the_contract(mock: responses.RequestsMock) -> None:
    stub_opensubtitles(mock)
    mock.replace("GET", f"{OPENSUBTITLES}/subtitles", json={"data": [os_item(1, "no")], "total_pages": 1})
    contract_checks(opensubtitles(), FILM, frozenset({"nb"}))


@pytest.mark.parametrize("proxied", [False, True])
@pytest.mark.parametrize(
    "start", [b"X-Slow: ", b"Content-Length: 1000\r\n\r\n", b"Transfer-Encoding: chunked\r\n\r\n"]
)
def test_slow_answer_stops_at_the_deadline(
    monkeypatch: pytest.MonkeyPatch, start: bytes, proxied: bool
) -> None:
    def drip(server: socket.socket) -> None:
        connection, _ = server.accept()
        with connection, contextlib.suppress(OSError):
            connection.recv(65536)
            connection.sendall(b"HTTP/1.1 200 OK\r\n" + start)
            for _ in range(20):
                connection.sendall(b"0")
                time.sleep(0.25)

    with socket.create_server(("127.0.0.1", 0)) as server:
        address = f"http://127.0.0.1:{server.getsockname()[1]}"
        if proxied:
            monkeypatch.setenv("http_proxy", address)
            address = "http://subtis.test"
        monkeypatch.setattr(subliminal_adapter.SubtisProvider, "server_url", address)
        threading.Thread(target=drip, args=(server,), daemon=True).start()
        started = time.monotonic()
        assert failure(lambda: subtis().search(FILM, SPANISH, timeout=1)).kind is FailureKind.TRANSIENT
        assert time.monotonic() - started < 2.5


def test_calls_do_not_overlap(mock: responses.RequestsMock) -> None:
    running, overlaps = threading.Lock(), []

    def answer(request: requests.PreparedRequest) -> tuple[int, dict[str, str], str]:
        if not running.acquire(blocking=False):
            overlaps.append(request.url)
            return 404, {}, ""
        time.sleep(0.05)
        running.release()
        return 404, {}, ""

    mock.add_callback("GET", re.compile(".*"), callback=answer)
    adapter = subtis()
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda _: adapter.search(FILM, SPANISH, timeout=5), range(4)))
    assert overlaps == []


def test_used_up_allowance_is_not_asked_for_again(mock: responses.RequestsMock) -> None:
    stub_opensubtitles(mock)
    reset = (datetime.now(UTC) + timedelta(hours=2)).isoformat()
    adapter = opensubtitles()
    found = adapter.search(FILM, SPANISH, timeout=5)
    mock.replace("POST", f"{OPENSUBTITLES}/download", status=406, json={"reset_time_utc": reset})
    failure(lambda: adapter.fetch(found[0], timeout=5))
    known, requests_made = adapter.quota(), len(mock.calls)
    again = failure(lambda: adapter.fetch(found[0], timeout=5))
    assert again.kind is FailureKind.RATE_LIMIT
    assert again.retry_after == pytest.approx(7200, abs=30)
    assert len(mock.calls) == requests_made
    assert adapter.quota() == known


def test_lost_connection_is_not_a_used_up_allowance(mock: responses.RequestsMock) -> None:
    stub_opensubtitles(mock)
    adapter = opensubtitles()
    found = adapter.search(FILM, SPANISH, timeout=5)
    mock.replace("POST", f"{OPENSUBTITLES}/download", status=406, json={})
    failure(lambda: adapter.fetch(found[0], timeout=5))
    mock.replace("POST", f"{OPENSUBTITLES}/download", body=requests.ConnectionError("lost"))
    assert failure(lambda: adapter.fetch(found[0], timeout=5)).kind is FailureKind.TRANSIENT


@pytest.mark.parametrize(("redirects", "works"), [(5, True), (6, False)])
def test_redirect_limit(mock: responses.RequestsMock, redirects: int, works: bool) -> None:
    stub_subtis(mock)
    first = "https://files.subt.is/matrix.srt"
    mock.replace("GET", first, status=302, headers={"Location": "https://files.subt.is/1"})
    for number in range(1, redirects):
        address = f"https://files.subt.is/{number}"
        mock.get(address, status=302, headers={"Location": f"https://files.subt.is/{number + 1}"})
    mock.get(f"https://files.subt.is/{redirects}", body=SRT)
    adapter = subtis()
    found = adapter.search(FILM, SPANISH, timeout=5)
    if works:
        assert adapter.fetch(found[0], timeout=5) == SRT
    else:
        assert failure(lambda: adapter.fetch(found[0], timeout=5)).kind is FailureKind.PERMANENT


def found_at(mock: responses.RequestsMock, link: str) -> Callable[[], bytes]:
    mock.get(f"{OPENSUBTITLES}/subtitles", json={"data": [os_item(1, "es")], "total_pages": 1})
    mock.post(f"{OPENSUBTITLES}/download", json={"link": link, "remaining": 9})
    mock.get(re.compile("https?://(?!api).*"), body=SRT)
    adapter = opensubtitles()
    [found] = adapter.search(FILM, SPANISH, timeout=5)
    return lambda: adapter.fetch(found, timeout=5)


def files_asked(mock: responses.RequestsMock) -> list[str]:
    return [call.request.url for call in mock.calls if not call.request.url.startswith(OPENSUBTITLES)]


UNSAFE = [
    "http://files.example/1.srt",
    "https://user@files.example/1.srt",
    "https://user:pass@files.example/1.srt",
    "https://files.example:8443/1.srt",
    "https://127.0.0.1/1.srt",
    "https://192.168.1.1/1.srt",
    "https://169.254.169.254/1.srt",
    "https://100.64.0.1/1.srt",
    "https://224.0.0.1/1.srt",
    "https://[::1]/1.srt",
    "https://[fd00::1]/1.srt",
    "https://[::ffff:10.0.0.1]/1.srt",
    "https://[64:ff9b::a00:1]/1.srt",
    "https://[2002:a00:1::]/1.srt",
    "https://inside.example/1.srt",
    "https://partly.example/1.srt",
]


@pytest.mark.parametrize("redirected", [False, True])
@pytest.mark.parametrize("link", UNSAFE)
def test_a_link_into_the_own_network_is_refused(
    mock: responses.RequestsMock, names: dict[str, set[str]], link: str, redirected: bool
) -> None:
    names |= {"inside.example": {PRIVATE}, "partly.example": {PUBLIC, PRIVATE}}
    start = "https://start.example/1.srt"
    if redirected:
        mock.get(start, status=302, headers={"Location": link})
    fetch = found_at(mock, start if redirected else link)
    assert failure(fetch).kind is FailureKind.PERMANENT
    assert files_asked(mock) == ([start] if redirected else [])


@pytest.mark.parametrize("link", ["https://files.example:443/1.srt", "https://93.184.215.14/1.srt"])
def test_a_public_link_is_followed(mock: responses.RequestsMock, link: str) -> None:
    assert found_at(mock, link)() == SRT


def test_a_name_that_cannot_be_looked_up_can_be_tried_again(
    mock: responses.RequestsMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(_: str) -> set[str]:
        raise socket.gaierror("unknown")

    monkeypatch.setattr(http, "addresses_of", fail)
    assert failure(found_at(mock, "https://files.example/1.srt")).kind is FailureKind.TRANSIENT
    assert files_asked(mock) == []


def paid(mock: responses.RequestsMock) -> int:
    return sum(call.request.url.endswith("/download") for call in mock.calls)


def test_a_failed_file_is_asked_for_once_more(mock: responses.RequestsMock) -> None:
    stub_opensubtitles(mock)
    link = "https://files.opensubtitles.example/1.srt"
    mock.replace("GET", link, status=502)
    mock.get(link, body=SRT)
    adapter = opensubtitles()
    assert adapter.fetch(adapter.search(FILM, SPANISH, timeout=5)[0], timeout=5) == SRT
    assert paid(mock) == 1


@pytest.mark.parametrize(
    ("answer", "paid_again"),
    [
        ({"body": requests.ConnectionError("lost")}, False),
        ({"status": 503}, False),
        ({"status": 429}, False),
        ({"body": "<html>busy</html>", "content_type": "text/html"}, False),
        ({"status": 403}, True),
        ({"status": 404}, True),
        ({"status": 410}, True),
    ],
)
def test_what_was_paid_for_is_not_paid_again(
    mock: responses.RequestsMock, answer: dict[str, Any], paid_again: bool
) -> None:
    stub_opensubtitles(mock)
    link = "https://files.opensubtitles.example/1.srt"
    adapter = opensubtitles()
    mock.replace("GET", link, **answer)
    failure(lambda: adapter.fetch(adapter.search(FILM, SPANISH, timeout=5)[0], timeout=5))
    assert len(files_asked(mock)) <= 2
    mock.replace("GET", link, body=SRT)
    # Another search gives another handle for the same file.
    assert adapter.fetch(adapter.search(FILM, SPANISH, timeout=5)[0], timeout=5) == SRT
    assert paid(mock) == 1 + paid_again
    adapter.fetch(adapter.search(FILM, SPANISH, timeout=5)[0], timeout=5)
    assert paid(mock) == 2 + paid_again


def test_a_site_that_names_a_wait_is_not_asked_again_at_once(mock: responses.RequestsMock) -> None:
    stub_opensubtitles(mock)
    link = "https://files.opensubtitles.example/1.srt"
    mock.replace("GET", link, status=503, headers={"Retry-After": "30"})
    adapter = opensubtitles()
    [found] = adapter.search(FILM, SPANISH, timeout=5)
    assert failure(lambda: adapter.fetch(found, timeout=5)).kind is FailureKind.TRANSIENT
    assert files_asked(mock) == [link]
    mock.replace("GET", link, body=SRT)
    assert adapter.fetch(found, timeout=5) == SRT
    assert paid(mock) == 1


def test_only_some_links_are_kept(mock: responses.RequestsMock, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(subliminal_adapter, "_LINKS_KEPT", 2)
    stub_opensubtitles(mock)
    items = [os_item(number, "es") for number in (1, 2, 3)]
    mock.replace("GET", f"{OPENSUBTITLES}/subtitles", json={"data": items, "total_pages": 1})
    mock.replace("GET", "https://files.opensubtitles.example/1.srt", status=503)
    adapter = opensubtitles()
    found = adapter.search(FILM, SPANISH, timeout=5)
    for each in found:
        failure(partial(adapter.fetch, each, timeout=5))
    failure(lambda: adapter.fetch(found[2], timeout=5))
    assert paid(mock) == 3
    failure(lambda: adapter.fetch(found[0], timeout=5))
    assert paid(mock) == 4


@pytest.mark.parametrize("bad", ["tt12x", "none", [1], "1" * 5000])
def test_a_malformed_id_costs_neither_the_result_nor_the_search(
    mock: responses.RequestsMock, bad: Any
) -> None:
    about = os_item(1, "es")["attributes"]["feature_details"]
    items = [
        os_item(1, "es", feature_details=about | {"imdb_id": bad, "tmdb_id": 603}),
        os_item(2, "es", feature_details=about | {"imdb_id": 133093, "tmdb_id": bad, "parent_imdb_id": bad}),
    ]
    mock.get(f"{OPENSUBTITLES}/subtitles", json={"data": items, "total_pages": 1})
    first, second = opensubtitles().search(FILM, SPANISH, timeout=5)
    assert (first.work.imdb_id, first.work.tmdb_id) == (None, "603")
    assert (second.work.imdb_id, second.work.tmdb_id) == ("tt0133093", None)


def test_a_malformed_id_of_the_video_is_not_sent(mock: responses.RequestsMock) -> None:
    mock.get(f"{OPENSUBTITLES}/subtitles", json={"data": [], "total_pages": 0})
    opensubtitles().search(replace(FILM, imdb_id="tt12x", tmdb_id="603"), SPANISH, timeout=5)
    assert searched(mock) == [{"tmdb_id": "603"}, {"query": "the matrix", "year": "1999"}]


def test_odd_names_do_not_hold_up_a_search(
    mock: responses.RequestsMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    odd = ("2001." * 50)[:246]
    about = {"feature_type": "Episode", "parent_title": "Breaking Bad", "title": "Pilot"}
    about |= {"season_number": 1, "episode_number": 1}
    items = [
        os_item(
            n,
            "es",
            feature_details=about,
            release=f"{odd}{n:04}",
            files=[{"file_id": n, "file_name": f"{odd}{n:04}"}],
        )
        for n in range(1, 101)
    ]
    mock.get(f"{OPENSUBTITLES}/subtitles", json={"data": items, "total_pages": 1})
    names: list[float] = []
    real = subliminal_adapter.OpenSubtitlesComSubtitle.get_matches

    # The time of this process alone, as other tests run beside it.
    def measure(*args: Any) -> set[str]:
        started = time.process_time()
        try:
            return real(*args)
        finally:
            names.append(time.process_time() - started)

    monkeypatch.setattr(subliminal_adapter.OpenSubtitlesComSubtitle, "get_matches", measure)
    started = time.process_time()
    found = opensubtitles().search(EPISODE, SPANISH, timeout=3)
    assert time.process_time() - started < 3
    assert len(found) == 100
    assert found[0].release == f"{odd}0001"
    assert max(names) < 1


def test_names_are_read_only_as_long_as_there_is_time(
    mock: responses.RequestsMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    def slow(*_: Any) -> set[str]:
        time.sleep(0.3)
        return {"source"}

    monkeypatch.setattr(subliminal_adapter.OpenSubtitlesComSubtitle, "get_matches", slow)
    items = [os_item(n, "es") for n in range(1, 21)]
    mock.get(f"{OPENSUBTITLES}/subtitles", json={"data": items, "total_pages": 1})
    started = time.monotonic()
    found = opensubtitles().search(FILM, SPANISH, timeout=2)
    assert time.monotonic() - started < 2
    assert len(found) == 20
    assert (found[0].matches, found[-1].matches) == ({"source"}, frozenset())
