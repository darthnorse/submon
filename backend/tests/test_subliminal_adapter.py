import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import requests
import responses

from provider_contract import contract_checks
from submon.providers import subliminal_adapter
from submon.providers.base import FailureKind, MediaKind, ProviderAdapter, ProviderFailure, Quota, VideoQuery
from submon.providers.subliminal_adapter import opensubtitles_com, subtis, subvault

SRT = b"1\n00:00:01,000 --> 00:00:02,000\nHola\n"
FILM = VideoQuery(MediaKind.MOVIE, "The Matrix", "The.Matrix.1999.1080p.BluRay.x264-GROUP.mkv", year=1999)
EPISODE = VideoQuery(
    MediaKind.EPISODE, "Breaking Bad", "Breaking.Bad.S01E01.720p.HDTV-LOL.mkv", season=1, episode=1
)
KEY, USER, PASSWORD = "key-7f3a", "user-7f3a", "password-7f3a"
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
            mock.post(f"{base}/login", json={"token": "token-7f3a"})
        yield mock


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
        ({"es-AR"}, "es"),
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


def test_only_the_file_name_is_sent(mock: responses.RequestsMock) -> None:
    mock.get(re.compile(".*"), status=404)
    video = VideoQuery(MediaKind.MOVIE, "The Matrix", "/media/private/The.Matrix.mkv")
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
    quota = opensubtitles().quota()
    assert quota is not None
    assert (quota.limit, quota.remaining) == (1000, 998)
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
    assert mock.calls[-1].request.headers["Authorization"] == "Bearer token-7f3a"


def test_expired_token_logs_in_again(mock: responses.RequestsMock) -> None:
    stub_opensubtitles(mock)
    adapter = opensubtitles()
    found = adapter.search(FILM, SPANISH, timeout=5)
    adapter.fetch(found[0], timeout=5)
    mock.replace("POST", f"{OPENSUBTITLES}/download", status=401)
    assert failure(lambda: adapter.fetch(found[0], timeout=5)).kind is FailureKind.AUTH
    link = "https://files.opensubtitles.example/1.srt"
    mock.replace("POST", f"{OPENSUBTITLES}/download", json={"link": link, "remaining": 5})
    assert adapter.fetch(found[0], timeout=5) == SRT
    assert sum(call.request.url.endswith("/login") for call in mock.calls) == 2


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
    assert "7f3a" not in seen
    assert "7f3a" not in str(file_request.headers)


@every_provider
def test_oversized_answer_is_refused(
    case: Case, mock: responses.RequestsMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(subliminal_adapter, "MAX_RESPONSE_BYTES", 10)
    case.stub(mock)
    assert failure(lambda: case.make().search(case.video, SPANISH, timeout=5)).kind is FailureKind.PERMANENT


@every_provider
def test_empty_download_is_a_failure(case: Case, mock: responses.RequestsMock) -> None:
    case.stub(mock)
    adapter = case.make()
    found = adapter.search(case.video, SPANISH, timeout=5)
    adapter.fetch(found[0], timeout=5)
    mock.replace("GET", mock.calls[-1].request.url, body=b"")
    assert failure(lambda: adapter.fetch(found[0], timeout=5)).kind is FailureKind.PERMANENT


@every_provider
def test_missing_download_is_a_failure(case: Case, mock: responses.RequestsMock) -> None:
    case.stub(mock)
    adapter = case.make()
    found = adapter.search(case.video, SPANISH, timeout=5)
    adapter.fetch(found[0], timeout=5)
    mock.replace("GET", mock.calls[-1].request.url, status=404)
    assert failure(lambda: adapter.fetch(found[0], timeout=5)).kind is FailureKind.PERMANENT


def test_flags_a_provider_does_not_report_stay_unknown(mock: responses.RequestsMock) -> None:
    for stub in (stub_subvault, stub_subtis, stub_opensubtitles):
        stub(mock)
    flags = [
        (found.hearing_impaired, found.forced)
        for adapter, video in ((subvault(), EPISODE), (subtis(), FILM), (opensubtitles(), FILM))
        for found in adapter.search(video, SPANISH, timeout=5)
    ]
    assert flags == [(True, None), (None, None), (False, True)]


@every_provider
def test_web_page_is_not_a_subtitle(case: Case, mock: responses.RequestsMock) -> None:
    case.stub(mock)
    adapter = case.make()
    found = adapter.search(case.video, SPANISH, timeout=5)
    adapter.fetch(found[0], timeout=5)
    mock.replace("GET", mock.calls[-1].request.url, body="<html>busy</html>", content_type="text/html")
    assert failure(lambda: adapter.fetch(found[0], timeout=5)).kind is FailureKind.TRANSIENT


def test_download_needs_https(mock: responses.RequestsMock) -> None:
    body = {"subtitle": {"subtitle_link": "http://192.168.1.1/admin"}, "title": {"title_name": "The Matrix"}}
    mock.get(re.compile(f"{SUBTIS}/subtitle/find/file/name/.*"), json=body)
    adapter = subtis()
    found = adapter.search(FILM, SPANISH, timeout=5)
    assert failure(lambda: adapter.fetch(found[0], timeout=5)).kind is FailureKind.PERMANENT
    assert len(mock.calls) == 1


def test_app_key_is_not_sent_to_another_host(mock: responses.RequestsMock) -> None:
    elsewhere = "https://elsewhere.example/subtitles"
    mock.get(f"{OPENSUBTITLES}/subtitles", status=302, headers={"Location": elsewhere})
    mock.get(elsewhere, json={"data": [], "total_pages": 0})
    assert opensubtitles().search(FILM, SPANISH, timeout=5) == []
    first, redirected = (call.request.headers for call in mock.calls if call.request.method == "GET")
    assert first["Api-Key"] == KEY
    assert "7f3a" not in str(redirected)


def test_downloaded_bytes_are_unchanged(mock: responses.RequestsMock) -> None:
    stub_subtis(mock)
    content = SRT.replace(b"\n", b"\r\n")
    mock.replace("GET", "https://files.subt.is/matrix.srt", body=content)
    adapter = subtis()
    assert adapter.fetch(adapter.search(FILM, SPANISH, timeout=5)[0], timeout=5) == content


def test_known_show_id_finds_a_show_with_another_title(mock: responses.RequestsMock) -> None:
    stub_subvault(mock)
    mock.get(f"{SUBVAULT}/shows/external/tvdb/81189", json={"shows": [{"id": 7, "name": "Breaking Bad"}]})
    video = VideoQuery(MediaKind.EPISODE, "Purasuta", "a.mkv", season=1, episode=1, tvdb_id="81189")
    assert subvault().search(video, SPANISH, timeout=5)


def test_episode_needs_its_numbers(mock: responses.RequestsMock) -> None:
    with pytest.raises(ValueError, match="season and episode"):
        subvault().search(VideoQuery(MediaKind.EPISODE, "Show", "a.mkv"), SPANISH, timeout=5)
