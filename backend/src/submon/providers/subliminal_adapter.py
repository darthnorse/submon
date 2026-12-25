import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import PurePath
from typing import Any
from urllib.parse import quote

import requests
from babelfish import Language, language_converters
from babelfish.exceptions import LanguageError
from subliminal.exceptions import ProviderError
from subliminal.providers.gestdown import GestdownProvider
from subliminal.providers.opensubtitlescom import OpenSubtitlesComProvider, OpenSubtitlesComVipProvider
from subliminal.providers.subtis import SubtisProvider
from subliminal.utils import safely_guessit, sanitize
from subliminal.video import Episode, Movie, Video

from submon.providers.base import (
    Candidate,
    Capabilities,
    FailureKind,
    MediaKind,
    ProviderAdapter,
    ProviderFailure,
    Quota,
    VideoQuery,
)

USER_AGENT = "SubMon v0.1"
MAX_RESPONSE_BYTES = 20_000_000
MAX_RESULT_PAGES = 2
QUOTA_TIMEOUT = 20

_KINDS = {
    401: FailureKind.AUTH,
    403: FailureKind.AUTH,
    406: FailureKind.RATE_LIMIT,
    407: FailureKind.RATE_LIMIT,
    408: FailureKind.TRANSIENT,
    429: FailureKind.RATE_LIMIT,
}
_GUESSED = {
    "source": "source",
    "release_group": "release_group",
    "streaming_service": "streaming_service",
    "resolution": "screen_size",
    "video_codec": "video_codec",
    "audio_codec": "audio_codec",
}


# babelfish cannot build es-419, so Mexico stands for Latin American Spanish inside this module.
_LATIN_AMERICAN = Language("spa", "MX")
_GENERIC_SPANISH = Language("spa")
_OPENSUBTITLES_CODES = {
    "ea": _LATIN_AMERICAN,
    "sp": Language("spa", "ES"),
    "zh-cn": Language("zho", "CN"),
    "pt-pt": Language("por", "PT"),
}


class _Session(requests.Session):
    """Raises failures itself, because some Subliminal providers turn them into empty results."""

    def __init__(self, provider: str) -> None:
        super().__init__()
        self.headers["User-Agent"] = USER_AGENT
        self.provider = provider
        self.deadline = 0.0
        self.status: int | None = None

    def request(self, method: str | bytes, url: str | bytes, *args: Any, **kwargs: Any) -> requests.Response:
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise self.failure(FailureKind.TRANSIENT, "timed out")
        kwargs.update(stream=True, timeout=left)
        try:
            with super().request(method, url, *args, **kwargs) as response:
                response._content = self._read(response)
        except requests.RequestException:
            raise self.failure(FailureKind.TRANSIENT, "could not be reached") from None
        self.status = response.status_code
        if self.status >= 400 and self.status != 404:
            default = FailureKind.TRANSIENT if self.status >= 500 else FailureKind.PERMANENT
            kind = _KINDS.get(self.status, default)
            raise self.failure(kind, f"answered {self.status}", _retry_after(response))
        return response

    def rebuild_auth(self, prepared_request: requests.PreparedRequest, response: requests.Response) -> None:
        super().rebuild_auth(prepared_request, response)  # type: ignore[no-untyped-call]
        old, new = response.request.url, prepared_request.url
        if self.should_strip_auth(old, new):  # type: ignore[no-untyped-call]
            prepared_request.headers.pop("Api-Key", None)

    def failure(self, kind: FailureKind, what: str, retry_after: float | None = None) -> ProviderFailure:
        return ProviderFailure(kind, f"{self.provider} {what}", retry_after=retry_after)

    def _read(self, response: requests.Response) -> bytes:
        content = bytearray()
        for chunk in response.iter_content(65536):
            content += chunk
            if len(content) > MAX_RESPONSE_BYTES:
                raise self.failure(FailureKind.PERMANENT, "sent too much data")
            if time.monotonic() > self.deadline:
                raise self.failure(FailureKind.TRANSIENT, "timed out")
        return bytes(content)


class _SubVaultProvider(GestdownProvider):
    session: requests.Session
    server_url = "https://api.subvault.tv"

    def get_title_and_show_id(self, video: Episode) -> tuple[str, str | None]:
        """Subliminal ignores a known show id and puts the title into the address unescaped."""
        known = video.external_ids.get("series_tvdb_id")
        path = f"external/tvdb/{quote(known, '')}" if known else f"search/{quote(video.series, '')}"
        response = self.session.get(f"{self.server_url}/shows/{path}")
        if response.status_code == 404:
            return video.series, None
        for show in response.json()["shows"]:
            if known or sanitize(show["name"]) == sanitize(video.series):
                return show["name"], str(show["id"])
        return video.series, None


class _SubliminalAdapter:
    reports_region = False
    reports_hearing_impaired = False
    reports_forced = False
    needs_credentials = False

    def __init__(self, name: str, provider: Any) -> None:
        self.id = name
        self.capabilities = Capabilities(
            media=frozenset(
                kind
                for kind, video in ((MediaKind.MOVIE, Movie), (MediaKind.EPISODE, Episode))
                if video in provider.video_types
            ),
            languages=frozenset(_tag(language) for language in provider.languages),
            reports_region=self.reports_region,
            needs_credentials=self.needs_credentials,
        )
        self._provider = provider
        self._api = _Session(name)
        self._files = _Session(name)
        provider.initialize()
        self._api.headers.update({**provider.session.headers, "User-Agent": USER_AGENT})
        provider.session = self._api

    def search(self, video: VideoQuery, languages: frozenset[str], *, timeout: float) -> list[Candidate]:
        wanted = {language for tag in languages for language in self._languages(tag)}
        if video.kind not in self.capabilities.media or not wanted:
            return []
        target = _video(video)
        with self._call(timeout):
            try:
                found = self._find(target, wanted)
            except ProviderError:
                if self._api.status == 404:
                    return []
                raise
            return [
                Candidate(
                    provider=self.id,
                    id=self._id(subtitle),
                    language=_tag(subtitle.language),
                    release=getattr(subtitle, "release", None) or getattr(subtitle, "release_group", None),
                    hearing_impaired=subtitle.hearing_impaired if self.reports_hearing_impaired else None,
                    forced=subtitle.foreign_only if self.reports_forced else None,
                    matches=frozenset(subtitle.get_matches(target)),
                    handle=subtitle,
                )
                for subtitle in found
            ]

    def fetch(self, candidate: Candidate, *, timeout: float) -> bytes:
        with self._call(timeout):
            link = self._link(candidate.handle)
            if not link.startswith("https://"):
                raise self._api.failure(FailureKind.PERMANENT, "gave an unsafe download address")
            # The file may be on another host, which must not receive the app key or the login.
            response = self._files.get(link)
        if response.status_code == 404 or not response.content:
            raise self._api.failure(FailureKind.PERMANENT, "sent no subtitle")
        if response.headers.get("Content-Type", "").startswith("text/html"):
            raise self._api.failure(FailureKind.TRANSIENT, "sent a web page instead of a subtitle")
        return response.content

    def quota(self) -> Quota | None:
        return None

    def _link(self, subtitle: Any) -> str:
        raise NotImplementedError

    def _find(self, video: Video, languages: set[Any]) -> list[Any]:
        return list(self._provider.list_subtitles(video, languages))

    def _id(self, subtitle: Any) -> str:
        return str(subtitle.id)

    def _languages(self, tag: str) -> set[Any]:
        """A tag without a region accepts every region; one with a region also accepts unlabelled results."""
        try:
            exact = _LATIN_AMERICAN if tag == "es-419" else Language.fromietf(tag)
        except ValueError, LanguageError:
            return set()
        # Providers list Norwegian as one language, without saying Bokmål or Nynorsk.
        base = {"nob": "nor", "nno": "nor"}.get(exact.alpha3, exact.alpha3)
        if exact.country:
            return {exact, Language(base)}.intersection(self._provider.languages)
        return {language for language in self._provider.languages if language.alpha3 == base}

    @contextmanager
    def _call(self, timeout: float) -> Iterator[None]:
        self._api.deadline = self._files.deadline = time.monotonic() + timeout
        self._api.status = None
        try:
            yield
        except ProviderFailure:
            raise
        except Exception as error:
            what = f"gave an answer SubMon does not understand ({type(error).__name__})"
            raise self._api.failure(FailureKind.PERMANENT, what) from None


class _SubVault(_SubliminalAdapter):
    reports_hearing_impaired = True

    def _id(self, subtitle: Any) -> str:
        """Subliminal cuts the id at its first capital letter, so two subtitles can share one."""
        return str(subtitle.page_link).rsplit("/", 1)[-1]

    def _link(self, subtitle: Any) -> str:
        return str(subtitle.page_link)


class _Subtis(_SubliminalAdapter):
    def _link(self, subtitle: Any) -> str:
        return str(subtitle.download_link)


class _OpenSubtitles(_SubliminalAdapter):
    """Logs in itself: Subliminal shares one token between accounts and drops the last allowed download."""

    reports_hearing_impaired = True
    reports_forced = True
    reports_region = True
    needs_credentials = True
    _login_expires = 0.0
    _last_download: Quota | None = None

    def quota(self) -> Quota | None:
        """The account page counts other apps too, so prefer what the last download said is left."""
        last = self._last_download
        if last and last.resets_at and last.resets_at > datetime.now(UTC):
            return last
        with self._call(QUOTA_TIMEOUT), self._logged_in():
            data = self._provider.api_get("infos/user")["data"]
            return Quota(data["remaining_downloads"], data["allowed_downloads"], resets_at=None)

    def _find(self, video: Video, languages: set[Any]) -> list[Any]:
        """The VIP address refuses searches without a login."""
        with self._logged_in():
            return super()._find(video, languages)

    def _link(self, subtitle: Any) -> str:
        with self._logged_in():
            body = {"file_id": subtitle.file_id, "sub_format": "srt"}
            answer = self._provider.api_post("download", body)
        if reset := answer.get("reset_time_utc"):
            self._last_download = Quota(answer["remaining"], None, _moment(reset))
        return str(answer["link"])

    @contextmanager
    def _logged_in(self) -> Iterator[None]:
        if time.monotonic() >= self._login_expires:
            self._api.headers.pop("Authorization", None)
            body = {"username": self._provider.username, "password": self._provider.password}
            self._api.headers["Authorization"] = f"Bearer {self._provider.api_post('login', body)['token']}"
            self._login_expires = time.monotonic() + timedelta(hours=23).total_seconds()
        try:
            yield
        except ProviderFailure as failure:
            if failure.kind is FailureKind.AUTH:
                self._login_expires = 0.0
            raise


def subvault() -> ProviderAdapter:
    return _SubVault("subvault", _SubVaultProvider())


def subtis() -> ProviderAdapter:
    provider: Any = SubtisProvider()
    # Subliminal labels every result with whichever Spanish region was asked for.
    provider.languages = frozenset({_GENERIC_SPANISH})
    return _Subtis("subtis", provider)


def opensubtitles_com(*, api_key: str, username: str, password: str, vip: bool = False) -> ProviderAdapter:
    kind = OpenSubtitlesComVipProvider if vip else OpenSubtitlesComProvider
    provider: Any = kind(username, password, apikey=api_key, max_result_pages=MAX_RESULT_PAGES)
    # "zh-US" is Subliminal's name for files that mix Chinese and English.
    provider.languages = (kind.languages - {Language("zho", "US")}) | set(_OPENSUBTITLES_CODES.values())
    codes = language_converters["opensubtitlescom"]
    for code, language in _OPENSUBTITLES_CODES.items():
        key = (language.alpha3, language.country.alpha2)
        codes.from_opensubtitlescom[code] = key
        codes.to_opensubtitlescom[key] = code
    return _OpenSubtitles("opensubtitlescom", provider)


def _tag(language: Any) -> str:
    return "es-419" if language == _LATIN_AMERICAN else str(language)


def _video(query: VideoQuery) -> Video:
    name = PurePath(query.file_name).name
    guess = safely_guessit(name, {"type": query.kind.value})
    details: dict[str, Any] = {ours: guess.get(theirs) for ours, theirs in _GUESSED.items()}
    details |= {"size": query.size, "year": query.year}
    if query.kind is MediaKind.MOVIE:
        ids: Any = {"imdb_id": query.imdb_id}
        return Movie(name, query.title, external_ids=_known(ids), **details)
    if query.season is None or query.episode is None:
        raise ValueError("an episode search needs season and episode numbers")
    ids = {"series_imdb_id": query.imdb_id, "series_tvdb_id": query.tvdb_id}
    return Episode(name, query.title, query.season, query.episode, external_ids=_known(ids), **details)


def _known(ids: Any) -> Any:
    return {name: value for name, value in ids.items() if value}


def _retry_after(response: requests.Response) -> float | None:
    header = response.headers.get("Retry-After", "")
    try:
        if header:
            return float(header) if header.isdecimal() else _seconds_until(parsedate_to_datetime(header))
        return _seconds_until(_moment(response.json()["reset_time_utc"]))
    except ValueError, KeyError, TypeError:
        return None


def _moment(text: str) -> datetime:
    moment = datetime.fromisoformat(text)
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _seconds_until(moment: datetime) -> float:
    return max(0.0, (moment - datetime.now(UTC)).total_seconds())
