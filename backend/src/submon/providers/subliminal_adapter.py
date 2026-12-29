import re
import time
from collections.abc import Callable, Set
from copy import copy
from datetime import UTC, datetime, timedelta
from typing import Any, Self, cast
from urllib.parse import quote

import requests
from babelfish import Language, language_converters
from subliminal.exceptions import ProviderError
from subliminal.providers.gestdown import GestdownProvider, GestdownSubtitle
from subliminal.providers.opensubtitlescom import (
    OpenSubtitlesComProvider,
    OpenSubtitlesComSubtitle,
    OpenSubtitlesComVipProvider,
    sanitize_id,
)
from subliminal.providers.subtis import SubtisProvider
from subliminal.utils import safely_guessit, sanitize
from subliminal.video import Episode, Movie, Video

from submon.providers.base import (
    QUOTA_TIMEOUT,
    Candidate,
    Capabilities,
    FailureKind,
    MediaKind,
    ProviderAdapter,
    ProviderFailure,
    Quota,
    VideoQuery,
    Work,
    base_language,
)
from submon.providers.http import (
    ALLOWANCE_USED,
    EXPIRED,
    USER_AGENT,
    Session,
    WebAdapter,
    moment,
    now,
    seconds_until,
)
from submon.providers.releases import HASH_NAME, LONGEST_NAME, MATCHING_LIMIT, video_of

MAX_RESULT_PAGES = 2
_NAMES = ("release", "file_name", "release_group", "title")
_LINKS_KEPT = 100
_LINK_LASTS = 3 * 3600.0
"""Seconds, as Subliminal has it. This also ends one that gives nothing but a web page."""

# babelfish cannot build es-419, so Mexico stands for Latin American Spanish inside this module.
_LATIN_AMERICAN = Language("spa", "MX")
_GENERIC_SPANISH = Language("spa")
_OPENSUBTITLES_CODES = {
    "ea": _LATIN_AMERICAN,
    "sp": Language("spa", "ES"),
    "zh-cn": Language("zho", "CN"),
    "pt-pt": Language("por", "PT"),
}


class _SubVaultSubtitle(GestdownSubtitle):
    def __init__(
        self, series: str, show: dict[str, Any], episode: dict[str, Any], said: dict[str, Any], language: Any
    ) -> None:
        super().__init__(
            language,
            str(said["downloadUri"]).rsplit("/", 1)[-1],
            hearing_impaired=said["hearingImpaired"],
            page_link=f"{_SubVaultProvider.server_url}{said['downloadUri']}",
            series=series,
            season=episode["season"],
            episode=episode["number"],
            title=episode["title"],
            release_group=said["version"] or "",
        )
        tvdb, tmdb = show.get("tvDbId"), show.get("tmdbId")
        self.stated_work = Work(
            MediaKind.EPISODE,
            show["name"],
            season=episode["season"],
            episode=episode["number"],
            tvdb_id=str(tvdb) if tvdb else None,
            tmdb_id=str(tmdb) if tmdb else None,
        )
        self.stated_downloads = _count(said.get("downloadCount"))

    def get_matches(self, video: Video) -> set[str]:
        """A version is often no more than the name of the group, which then stands for its release."""
        matches: set[str] = super().get_matches(video)
        stated = safely_guessit(self.release_group or "", {"type": "episode"}).get("source")
        return matches | {"source"} if "release_group" in matches and not stated else matches


class _SubVaultProvider(GestdownProvider):
    session: requests.Session
    server_url = "https://api.subvault.tv"

    def list_subtitles(self, video: Video, languages: Set[Any]) -> list[Any]:
        """Subliminal ignores a known show id, puts the title into the address unescaped, and drops most of
        what the site says."""
        if not isinstance(video, Episode) or video.episode is None:
            return []
        known = video.external_ids.get("series_tvdb_id")
        show = self._first_show(f"external/tvdb/{quote(known, '')}") if known else None
        show = show or self._first_show(f"search/{quote(video.series, '')}", video.series)
        if show is None:
            return []
        id = quote(str(show["id"]), "")
        return [
            _SubVaultSubtitle(video.series, show, episode, said, language)
            for language in languages
            for episode in self._query_single_episode(id, video.season, video.episode, language)
            for said in episode["subtitles"]
            if said.get("completed") is not False
        ]

    def _first_show(self, path: str, title: str | None = None) -> dict[str, Any] | None:
        response = self.session.get(f"{self.server_url}/shows/{path}")
        shows = [] if response.status_code == 404 else response.json()["shows"]
        return next((show for show in shows if not title or sanitize(show["name"]) == sanitize(title)), None)


_IDS = ("imdb_id", "tmdb_id", "parent_imdb_id", "parent_tmdb_id")


class _OpenSubtitlesSubtitle(OpenSubtitlesComSubtitle):
    """Keeps what the provider said: Subliminal drops "forced" from a file that is also hearing impaired."""

    stated_flags: tuple[bool, bool]
    stated_release: str | None
    stated_work: Work
    stated_trust: bool | None
    stated_downloads: int | None
    is_same_file: bool
    is_translated_by_machine: bool
    is_whole: bool
    """Otherwise each of its files is for a part of the video."""

    @classmethod
    def from_response(cls, response: dict[str, Any], **kwargs: Any) -> Self:
        # Subliminal fails on an id that is no number, and with it the whole search.
        about = response["attributes"].get("feature_details") or {}
        ids = {name: _id_number(about[name]) for name in _IDS if name in about}
        # It also fails without a number of downloads.
        count = {"download_count": 0}
        said = response["attributes"]
        response = response | {"attributes": said | {"feature_details": about | ids} | count}
        subtitle = cast(Self, super().from_response(response, **kwargs))
        subtitle.stated_flags = bool(said["hearing_impaired"]), bool(said["foreign_parts_only"])
        subtitle.stated_release = said.get("release") or subtitle.file_name or None
        subtitle.stated_work = _work(about | ids)
        subtitle.stated_trust = trust if isinstance(trust := said.get("from_trusted"), bool) else None
        # Its documentation does not say whether the one is a part of the other.
        counts = [_count(said.get(name)) for name in ("download_count", "new_download_count")]
        subtitle.stated_downloads = max((count for count in counts if count is not None), default=None)
        subtitle.is_same_file = said.get("moviehash_match") is True
        subtitle.is_translated_by_machine = bool(said["machine_translated"] or said.get("ai_translated"))
        subtitle.is_whole = len(said["files"]) == 1
        return subtitle


class _OpenSubtitlesProvider(OpenSubtitlesComProvider):
    session: Session
    subtitle_class = _OpenSubtitlesSubtitle

    def list_subtitles(self, video: Video, languages: Set[Any]) -> list[Any]:
        """Subliminal leaves out machine translations without a word."""
        asked: dict[str, Any]
        if isinstance(video, Episode):
            asked = {"query": video.series, "season": video.season, "episode": video.episode}
            ids = {"show_imdb_id": "series_imdb_id", "show_tmdb_id": "series_tmdb_id"}
        else:
            asked = {"query": video.title, "year": video.year}
            ids = {"imdb_id": "imdb_id", "tmdb_id": "tmdb_id"}
        asked["moviehash"] = video.hashes.get(HASH_NAME)
        asked |= {name: video.external_ids.get(ours) for name, ours in ids.items()}
        found = self.query(languages, allow_machine_translated=True, sort_by_download_count=False, **asked)
        return [subtitle for subtitle in found if cast(_OpenSubtitlesSubtitle, subtitle).is_whole]

    def _make_query(self, **asked: Any) -> list[dict[str, Any]]:
        """By one id and by the title. Subliminal asks up to four times for the same.

        A hash leaves nothing out: the provider says of each result whether it was made for that file.
        """
        hash = {"moviehash": hash} if (hash := asked.get("moviehash")) else {}
        numbers = {"season_number": asked.get("season"), "episode_number": asked.get("episode")}
        numbers = {name: number for name, number in numbers.items() if number is not None}
        ids = {
            "imdb_id": asked.get("imdb_id"),
            "tmdb_id": asked.get("tmdb_id"),
            "parent_imdb_id": asked.get("show_imdb_id"),
            "parent_tmdb_id": asked.get("show_tmdb_id"),
        }
        numbered = {name: _id_number(id) for name, id in ids.items()}
        by_id = next(({name: number} for name, number in numbered.items() if number), None)
        by_title = {"query": asked["query"].replace("'", "")}
        if year := asked.get("year"):
            by_title["year"] = year
        return [criterion | numbers | hash for criterion in (by_id, by_title) if criterion]

    def api_get(self, path: str, params: Any = None, *, raises: bool = True) -> dict[str, Any]:
        """One search asks several questions, so "not found" for one must not discard the others."""
        try:
            return super().api_get(path, params, raises=raises)
        except ProviderError:
            if path == "subtitles" and self.session.status == 404:
                return {"data": []}
            raise


class _OpenSubtitlesVipProvider(_OpenSubtitlesProvider):
    server_url = OpenSubtitlesComVipProvider.server_url


class _SubliminalAdapter(WebAdapter):
    reports_region = False
    also_not_found: tuple[int, ...] = ()

    def __init__(self, name: str, provider: Any) -> None:
        super().__init__(name, also_not_found=self.also_not_found)
        self.capabilities = Capabilities(
            media=frozenset(
                kind
                for kind, video in ((MediaKind.MOVIE, Movie), (MediaKind.EPISODE, Episode))
                if video in provider.video_types
            ),
            languages=frozenset(_tag(language) for language in provider.languages),
            reports_region=self.reports_region,
        )
        self._provider = provider
        provider.initialize()
        self._api.headers.update({**provider.session.headers, "User-Agent": USER_AGENT})
        provider.session = self._api

    def search(self, video: VideoQuery, languages: frozenset[str], *, timeout: float) -> list[Candidate]:
        wanted = {language for tag in languages for language in self._languages(tag)}
        if video.kind not in self.capabilities.media or not wanted:
            return []
        target = video_of(video)
        with self._call(timeout):
            found = self._find(target, wanted)
            # Each name can take most of a second, and the search has to end in time.
            end = min(time.monotonic() + MATCHING_LIMIT, self._api.deadline - 1)
            return [self._candidate(subtitle, target, end) for subtitle in found]

    def fetch(self, candidate: Candidate, *, timeout: float) -> bytes:
        with self._call(timeout):
            return self._fetch(candidate.handle)

    def _fetch(self, subtitle: Any) -> bytes:
        return self._read(self._link(subtitle))

    def quota(self, *, timeout: float = QUOTA_TIMEOUT) -> Quota | None:
        return None

    def prove(self, *, timeout: float) -> None:
        pass

    def _candidate(self, subtitle: Any, video: Video, end: float) -> Candidate:
        """After `end` its name is no longer read, so nothing is known of what it matches."""
        hearing_impaired, forced = self._flags(subtitle)
        return Candidate(
            provider=self.id,
            id=self._id(subtitle),
            language=_tag(subtitle.language),
            release=self._release(subtitle),
            hearing_impaired=hearing_impaired,
            forced=forced,
            matches=_matches(subtitle, video) if time.monotonic() < end else frozenset(),
            handle=subtitle,
            **self._details(subtitle),
        )

    def _details(self, subtitle: Any) -> dict[str, Any]:
        """What only some providers say."""
        return {}

    def _link(self, subtitle: Any) -> str:
        raise NotImplementedError

    def _flags(self, subtitle: Any) -> tuple[bool | None, bool | None]:
        """Hearing impaired and forced; Subliminal answers "no" even where the provider said nothing."""
        return None, None

    def _release(self, subtitle: Any) -> str | None:
        return None

    def _find(self, video: Video, languages: set[Any]) -> list[Any]:
        return list(self._provider.list_subtitles(video, languages))

    def _id(self, subtitle: Any) -> str:
        return str(subtitle.id)

    def _languages(self, tag: str) -> set[Any]:
        """A tag without a region accepts every region; one with a region also accepts unlabelled results."""
        base, last = base_language(tag), tag.rpartition("-")[2].upper()
        region = last if "-" in tag and re.fullmatch(r"[A-Z]{2}|\d{3}", last) else ""
        if base == "es" and region not in ("", "ES"):
            region = "419"
        related = {language for language in self._provider.languages if base_language(_tag(language)) == base}
        named = {language for language in related if _tag(language) in (f"{base}-{region}", base)}
        return named if region and named else related


class _SubVault(_SubliminalAdapter):
    def _flags(self, subtitle: Any) -> tuple[bool | None, bool | None]:
        return subtitle.hearing_impaired, None

    def _release(self, subtitle: Any) -> str | None:
        return subtitle.release_group or None

    def _details(self, subtitle: Any) -> dict[str, Any]:
        return {"work": subtitle.stated_work, "downloads": subtitle.stated_downloads}

    def _link(self, subtitle: Any) -> str:
        return str(subtitle.page_link)


class _Subtis(_SubliminalAdapter):
    also_not_found = (400,)

    def _link(self, subtitle: Any) -> str:
        return str(subtitle.download_link)


class _OpenSubtitles(_SubliminalAdapter):
    """Logs in itself: Subliminal shares one token between accounts and drops the last allowed download."""

    reports_region = True
    _login_expires = 0.0
    _last_download: Quota | None = None
    _refused_until = datetime.min.replace(tzinfo=UTC)

    def __init__(self, name: str, provider: Any) -> None:
        super().__init__(name, provider)
        self._links: dict[int, tuple[float, str]] = {}
        """Of files that were paid for from the allowance and not fetched yet, and until when they last."""

    def quota(self, *, timeout: float = QUOTA_TIMEOUT) -> Quota | None:
        """The account page counts other apps too, so prefer what the last download said is left. Neither is a
        limit: the site was seen to allow a download when its page said that none was left."""
        if last := self._known_allowance():
            return last
        with self._call(timeout):
            data = self._logged_in(lambda: self._provider.api_get("infos/user"))["data"]
            reset = data.get("reset_time_utc")
            return Quota(
                data["remaining_downloads"], data["allowed_downloads"], moment(reset) if reset else None
            )

    def prove(self, *, timeout: float) -> None:
        self.quota(timeout=timeout)

    def _find(self, video: Video, languages: set[Any]) -> list[Any]:
        """The VIP address refuses searches without a login."""
        return self._logged_in(lambda: super(_OpenSubtitles, self)._find(video, languages))

    def _fetch(self, subtitle: Any) -> bytes:
        until, link = self._links.pop(subtitle.file_id, (0.0, ""))
        if time.monotonic() >= until:
            until, link = time.monotonic() + _LINK_LASTS, self._link(subtitle)
        try:
            return self._read(link)
        except ProviderFailure:
            if self._files.status not in EXPIRED:
                self._links[subtitle.file_id] = until, link
                while len(self._links) > _LINKS_KEPT:
                    del self._links[next(iter(self._links))]
            raise

    def _link(self, subtitle: Any) -> str:
        if self._refused_until > now():
            wait = seconds_until(self._refused_until)
            raise self._api.failure(FailureKind.RATE_LIMIT, "has no downloads left", wait)
        body = {"file_id": subtitle.file_id, "sub_format": "srt"}
        try:
            answer = self._logged_in(lambda: self._provider.api_post("download", body))
        except ProviderFailure as failure:
            if self._api.status in ALLOWANCE_USED:
                self._refused_until = now() + timedelta(seconds=failure.retry_after or 0)
                self._remember(0, self._refused_until)
            raise
        reset = answer.get("reset_time_utc")
        self._remember(answer.get("remaining"), moment(reset) if reset else None)
        return str(answer["link"])

    def _known_allowance(self) -> Quota | None:
        last = self._last_download
        return last if last and last.resets_at and last.resets_at > now() else None

    def _remember(self, remaining: int | None, resets_at: datetime | None) -> None:
        self._last_download = Quota(remaining, None, resets_at)

    def _flags(self, subtitle: Any) -> tuple[bool | None, bool | None]:
        flags: tuple[bool, bool] = subtitle.stated_flags
        return flags

    def _release(self, subtitle: Any) -> str | None:
        release: str | None = subtitle.stated_release
        return release

    def _details(self, subtitle: Any) -> dict[str, Any]:
        return {
            "file_name": subtitle.file_name or None,
            "machine_translated": subtitle.is_translated_by_machine,
            "work": subtitle.stated_work,
            "same_file": subtitle.is_same_file,
            "trusted": subtitle.stated_trust,
            "downloads": subtitle.stated_downloads,
        }

    def _logged_in[Answer](self, ask: Callable[[], Answer]) -> Answer:
        """A token can end before its time. That says nothing about the account, so it logs in once more."""
        had_token = time.monotonic() < self._login_expires
        try:
            return self._ask(ask)
        except ProviderFailure as failure:
            if not had_token or failure.kind is not FailureKind.AUTH:
                raise
        return self._ask(ask)

    def _ask[Answer](self, ask: Callable[[], Answer]) -> Answer:
        if time.monotonic() >= self._login_expires:
            self._api.headers.pop("Authorization", None)
            body = {"username": self._provider.username, "password": self._provider.password}
            self._api.headers["Authorization"] = f"Bearer {self._provider.api_post('login', body)['token']}"
            self._login_expires = time.monotonic() + timedelta(hours=23).total_seconds()
        try:
            return ask()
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
    kind = _OpenSubtitlesVipProvider if vip else _OpenSubtitlesProvider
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


def _work(said: dict[str, Any]) -> Work:
    """Its ids are numbers already."""
    kinds = {"movie": MediaKind.MOVIE, "episode": MediaKind.EPISODE}
    kind = kinds.get(str(said.get("feature_type")).lower())
    show = "parent_" if kind is MediaKind.EPISODE else ""
    imdb, tmdb = said.get(f"{show}imdb_id"), said.get(f"{show}tmdb_id")
    return Work(
        kind=kind,
        title=said.get(f"{show}title") or None,
        year=said.get("year") or None,
        season=said.get("season_number"),
        episode=said.get("episode_number"),
        imdb_id=f"tt{imdb:07}" if imdb else None,
        tmdb_id=str(tmdb) if tmdb else None,
    )


def _id_number(id: Any) -> int | None:
    """None also for one that is malformed."""
    try:
        return sanitize_id(id)
    except ValueError:
        return None


def _count(said: Any) -> int | None:
    return said if isinstance(said, int) and not isinstance(said, bool) and said >= 0 else None


def _matches(subtitle: Any, video: Video) -> frozenset[str]:
    short = copy(subtitle)
    for name in _NAMES:
        if isinstance(text := getattr(short, name, None), str):
            setattr(short, name, text[:LONGEST_NAME])
    return frozenset(short.get_matches(video))
