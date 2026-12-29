"""SubDL. Its key is a part of every address, also of those it gives for the files, so an address is neither
kept nor told: the name of a file is, and the key is put in when that is fetched."""

import re
import time
from collections import OrderedDict
from collections.abc import Iterable
from dataclasses import dataclass
from time import monotonic
from typing import Any, cast
from urllib.parse import quote, urlsplit

from subliminal.video import Video

from submon.names.fold import is_name_of
from submon.providers.archive import Unfit, subtitle_in
from submon.providers.base import (
    QUOTA_TIMEOUT,
    Candidate,
    Capabilities,
    FailureKind,
    MediaKind,
    ProviderAdapter,
    Quota,
    VideoQuery,
    Work,
    answering,
)
from submon.providers.http import WebAdapter
from submon.providers.releases import matches_of, video_of

API = "https://api.subdl.com/api/v1/subtitles"
FILES = "https://dl.subdl.com/subtitle"
MOST_KEPT = 20_000_000
"""Bytes of season packs, so that a season costs one download and not one for each episode."""
_KEPT_FOR = 3600.0
_MOST_NAMES = 10
"""Releases that are read for one result. Some are made for very many."""
_MOST_LISTED, _LONGEST = 200, 300
"""Names of one result, and letters of a name. What is beyond is left out."""
_PROOF = VideoQuery(MediaKind.MOVIE, "The Matrix", "", imdb_id="tt0133093")
_ZIP = b"PK\x03\x04"
_FILE = re.compile(r"/subtitle/([\w-]+\.(?:zip|srt|ass|ssa|vtt|sub|txt))", re.ASCII | re.IGNORECASE)
_KINDS = {MediaKind.MOVIE: "movie", MediaKind.EPISODE: "tv"}
_SAME_CODES = (
    "ar az be bg bn bs ca cs da de el en eo es et fa fi fr he hi hr hu id is it ja ka kl ko ku lt lv mk ml "
    "mni ms my nl no pl pt ro ru si sk sl sq sr sv ta te th tl tr uk ur vi"
)
_LANGUAGES = {"BR_PT": "pt-BR", "ZH_BG": "zh-Hant", "ZH": "zh-Hans"} | {
    code.upper(): code for code in _SAME_CODES.split()
}
"""By the site's own code, without those for files in two languages."""


@dataclass(frozen=True)
class _File:
    name: str
    season: int | None
    episode: int | None
    whole_season: bool


class _SubDL(WebAdapter):
    files_need_login = True
    capabilities = Capabilities(
        media=frozenset(_KINDS),
        languages=frozenset(_LANGUAGES.values()),
        reports_region=False,
        needs_id=True,
    )

    def __init__(self, key: str) -> None:
        super().__init__("subdl")
        self._key = key
        self._packs: OrderedDict[str, tuple[float, bytes]] = OrderedDict()

    def search(self, video: VideoQuery, languages: frozenset[str], *, timeout: float) -> list[Candidate]:
        codes = _codes_for(languages)
        ids = {"imdb_id": video.imdb_id} if video.imdb_id else {"tmdb_id": video.tmdb_id}
        if not codes:
            return []
        numbers = {"season_number": video.season, "episode_number": video.episode}
        asked = {
            **{"api_key": self._key, "type": _KINDS[video.kind], "languages": ",".join(codes)},
            **(ids | (numbers if video.kind is MediaKind.EPISODE else {})),
            # `hi` would leave out all others.
            **{"subs_per_page": 30, "releases": 1},
        }
        with self._call(timeout):
            response = self._api.get(API, params=asked)
            if response.status_code == 404:
                return []
            said = response.json()
            if not said.get("status"):
                return self._refused(str(said.get("error") or said.get("message") or ""))
            work = _work_of(said.get("results") or [], video)
            target = video_of(video)
            end = self._until_matched()
            found = (self._candidate(each, video, target, work, end) for each in said.get("subtitles") or [])
            return [each for each in found if each and each.language in {_LANGUAGES[code] for code in codes}]

    def fetch(self, candidate: Candidate, *, timeout: float) -> bytes:
        file = cast(_File, candidate.handle)
        with self._call(timeout):
            content = self._content_of(file)
            if not content.startswith(_ZIP):
                if file.whole_season:
                    raise self._api.failure(FailureKind.PERMANENT, "gave one file for a whole season")
                return content
            try:
                return subtitle_in(
                    content, season=file.season, episode=file.episode, whole_season=file.whole_season
                )
            except Unfit:
                # Whoever checks the text finds an archive, and goes on to the next result.
                return content

    def quota(self, *, timeout: float = QUOTA_TIMEOUT) -> Quota | None:
        """It only says when nothing is left."""
        return None

    def prove(self, *, timeout: float) -> None:
        self.search(_PROOF, frozenset({"en"}), timeout=timeout)

    def _refused(self, why: str) -> list[Candidate]:
        # Some of its errors are codes, such as api_download_limit_exceeded.
        why = why.replace("_", " ")
        if re.search(r"\blimit\b|\btoo many\b", why, re.IGNORECASE):
            raise self._api.failure(FailureKind.RATE_LIMIT, "allows no more searches")
        if re.search(r"\bkey\b", why, re.IGNORECASE):
            raise self._api.failure(FailureKind.AUTH, "refused the key")
        if re.search(r"\bfind\b|\bfound\b", why, re.IGNORECASE):
            return []
        raise self._api.failure(FailureKind.PERMANENT, "refused the search")

    def _candidate(
        self, said: dict[str, Any], video: VideoQuery, target: Video, work: Work, end: float
    ) -> Candidate | None:
        """None for a file that cannot be opened or is for another episode. After `end` its names are no
        longer read, so nothing is known of what it matches."""
        name = _FILE.fullmatch(urlsplit(str(said.get("url"))).path)
        language = _LANGUAGES.get(str(said.get("language")).upper())
        is_pack = bool(said.get("full_season"))
        if name is None or language is None or (video.kind is MediaKind.EPISODE and not _is_for(said, video)):
            return None
        release, matches = _best(_names(said), video, target, end)
        return Candidate(
            provider=self.id,
            id=name[1],
            language=language,
            release=release,
            # Files that it marked so were seen to have nothing of the kind.
            hearing_impaired=False if said.get("hi") is False else None,
            forced=None,
            matches=matches,
            handle=_File(name[1], video.season, video.episode, whole_season=is_pack),
            work=work,
        )

    def _content_of(self, file: _File) -> bytes:
        until, content = self._packs.get(file.name, (0.0, b""))
        if monotonic() < until:
            self._packs.move_to_end(file.name)
            return content
        content = self._read(f"{FILES}/{file.name}?api_key={quote(self._key, '')}")
        if file.whole_season and content.startswith(_ZIP):
            self._packs[file.name] = monotonic() + _KEPT_FOR, content
            self._packs.move_to_end(file.name)
            while sum(len(kept) for _, kept in self._packs.values()) > MOST_KEPT:
                self._packs.popitem(last=False)
        return content


def subdl(key: str) -> ProviderAdapter:
    return _SubDL(key)


def _codes_for(languages: Iterable[str]) -> list[str]:
    stated = {tag for each in languages for tag in answering(each, _LANGUAGES.values())}
    return sorted(code for code, tag in _LANGUAGES.items() if tag in stated)


def _is_for(said: dict[str, Any], video: VideoQuery) -> bool:
    if said.get("season") != video.season:
        return False
    if said.get("full_season"):
        return True
    first, last = said.get("episode_from"), said.get("episode_end")
    return (
        said.get("episode") == video.episode
        and first in (None, video.episode)
        and last in (None, 0, video.episode)
    )


def _work_of(results: list[dict[str, Any]], video: VideoQuery) -> Work:
    """Nothing when it names several, as it does not say which of them a subtitle is for."""
    if len(results) != 1:
        return Work()
    [said] = results
    kinds = {name: kind for kind, name in _KINDS.items()}
    imdb, tmdb = said.get("imdb_id"), said.get("tmdb_id")
    return Work(
        kind=kinds.get(str(said.get("type"))),
        title=said.get("name") or None,
        year=said.get("year") or None,
        season=video.season,
        episode=video.episode,
        imdb_id=str(imdb) if imdb else None,
        tmdb_id=str(tmdb) if tmdb else None,
    )


def _names(said: dict[str, Any]) -> list[str]:
    names = [said.get("release_name"), *(said.get("releases") or [])]
    real = (name for name in names[:_MOST_LISTED] if isinstance(name, str) and 0 < len(name) <= _LONGEST)
    return list(dict.fromkeys(real))


def _best(
    names: list[str], video: VideoQuery, target: Video, end: float
) -> tuple[str | None, frozenset[str]]:
    """The release that fits the file best, and what it has in common with it."""
    names.sort(key=lambda name: not is_name_of(name, video.file_name))
    read = {name: matches_of(name, target) for name in names[:_MOST_NAMES] if time.monotonic() < end}
    if not read:
        return (names[0] if names else None), frozenset()
    best = max(
        read,
        key=lambda name: ({"source", "release_group"} <= read[name], "source" in read[name], len(read[name])),
    )
    return best, read[best]
