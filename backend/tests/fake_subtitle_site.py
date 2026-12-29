"""Stands for a subtitle site on a page: it has something for every video of its kinds.

OpenSubtitles.com has every kind of file that can come, and the others have a few."""

import re
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import PurePath

from gen.dialogue import LINES
from gen.subtitles import BILINGUAL_LAYOUTS, Cue, make_cues, to_srt, translate_cues, with_texts
from gen.timing import shift
from submon.providers.base import (
    QUOTA_TIMEOUT,
    Candidate,
    Capabilities,
    FailureKind,
    ProviderFailure,
    Quota,
    VideoQuery,
    Work,
    base_language,
)
from submon.providers.sites import OPENSUBTITLES, SUBDL, SUBVAULT, Credentials, Site

REFUSED = "wrong"
"""As a password or a key."""
ALLOWANCE = 20
_OF_ANOTHER_CUT = 20
"""Lines."""
_SAME = frozenset({"source", "release_group"})
_SOURCE = frozenset({"source"})


@dataclass(frozen=True)
class _Offer:
    """The end of its release name says what it is."""

    group: str
    matches: frozenset[str] = frozenset()
    region: str = ""
    hearing_impaired: bool = False
    forced: bool = False
    machine_translated: bool = False
    same_file: bool = False
    """As far as SubMon sent a fingerprint."""
    trusted: bool | None = None
    downloads: int | None = None


_OFFERS = (
    _Offer("FITS", _SAME, trusted=True, downloads=2_300),
    _Offer("3-SECONDS-EARLY", _SAME, downloads=1),
    _Offer("MADE-FOR-THIS-FILE", _SOURCE, same_file=True, trusted=True, downloads=14_200),
    _Offer("OTHER-DIALOGUE", _SOURCE, downloads=0),
    _Offer("LIKELY-CORRECTION", _SOURCE),
    _Offer("OTHER-LANGUAGE", _SOURCE),
    _Offer("TWO-LANGUAGES", _SOURCE),
    _Offer("SLOW", _SOURCE, hearing_impaired=True),
    _Offer("DOES-NOT-ANSWER"),
    _Offer("WEB-PAGE"),
    _Offer("EMPTY", machine_translated=True),
    _Offer("USES-UP-THE-ALLOWANCE"),
    _Offer(f"LONG{'.and.a.very.long.name.without.any.space' * 5}"),
    _Offer("<b>MARKUP</b>.שם.בעברית"),
    _Offer("FROM-LATIN-AMERICA", region="419"),
    _Offer("FROM-SPAIN", region="ES"),
    _Offer("FORCED", forced=True),
)
_FEW = tuple(offer for offer in _OFFERS if offer.group in ("FITS", "OTHER-DIALOGUE", "WEB-PAGE"))
_REGIONS = {"es"}
"""Languages for which it states one."""


@dataclass
class FakeSubtitleSite:
    lines_of: Callable[[str], list[Cue]]
    """The English text of a video, by the name of its file."""
    stands_for: Site = OPENSUBTITLES
    slow: float = 15
    """Seconds that one of the files takes."""
    used: int = 0
    is_empty: bool = False
    """It has nothing yet for any video."""
    is_down: bool = False

    @property
    def site(self) -> Site:
        return replace(self.stands_for, connect=self.connect)

    def connect(self, credentials: Credentials, app_key: str | None) -> _Account:
        return _Account(self, credentials.secret or "")


def three_sites(lines_of: Callable[[str], list[Cue]], *, slow: float) -> dict[str, FakeSubtitleSite]:
    """By name."""
    return {
        site.name: FakeSubtitleSite(lines_of, site, slow=slow) for site in (OPENSUBTITLES, SUBVAULT, SUBDL)
    }


class _Account:
    def __init__(self, site: FakeSubtitleSite, secret: str) -> None:
        self.site = site
        self.secret = secret
        self.id = site.stands_for.id
        self.has_all = site.stands_for is OPENSUBTITLES
        self.capabilities = Capabilities(
            media=site.stands_for.media,
            languages=frozenset({"en", "es", "es-419", "es-ES", "sv", "da"}),
            reports_region=self.has_all,
        )

    def search(self, video: VideoQuery, languages: frozenset[str], *, timeout: float) -> list[Candidate]:
        self._answer()
        [language] = {base_language(tag) for tag in languages}
        # Danish, for which there is nothing, is the way to see that.
        if language not in LINES or self.site.is_empty:
            return []
        return [
            self._candidate(video, language, offer)
            for offer in (_OFFERS if self.has_all else _FEW)
            if not offer.region or language in _REGIONS
        ]

    def _candidate(self, video: VideoQuery, language: str, offer: _Offer) -> Candidate:
        # The first is named like the file, and so made for it.
        stem = PurePath(video.file_name).stem
        named = re.sub(r"\W+", ".", stem).strip(".")
        return Candidate(
            provider=self.id,
            id=f"{stem} {language} {offer.group}",
            language=f"{language}-{offer.region}" if offer.region else language,
            release=stem if offer.group == "FITS" else f"{named}.1080p.BluRay.x264-{offer.group}",
            hearing_impaired=offer.hearing_impaired,
            forced=offer.forced,
            machine_translated=offer.machine_translated,
            matches=offer.matches,
            same_file=offer.same_file and video.fingerprint is not None,
            trusted=offer.trusted,
            downloads=offer.downloads,
            handle=(video.file_name, language, offer.group),
            work=Work(
                *(video.kind, video.title, video.year, video.season, video.episode),
                imdb_id=video.imdb_id,
                tmdb_id=video.tmdb_id,
            ),
        )

    def fetch(self, candidate: Candidate, *, timeout: float) -> bytes:
        self._answer()
        handle = candidate.handle
        assert isinstance(handle, tuple)
        file_name, language, group = handle
        if self.site.used >= ALLOWANCE:
            raise ProviderFailure(FailureKind.RATE_LIMIT, "answered 406", retry_after=3600)
        spoken = self.site.lines_of(file_name)
        fitting = spoken if language == "en" else translate_cues(spoken, language, seed=2)
        if group == "DOES-NOT-ANSWER":
            raise ProviderFailure(FailureKind.TRANSIENT, "answered 502")
        if group == "USES-UP-THE-ALLOWANCE":
            raise ProviderFailure(FailureKind.RATE_LIMIT, "answered 406", retry_after=90)
        self.site.used += 1
        if group == "3-SECONDS-EARLY":
            fitting = [cue for cue in shift(fitting, -3) if cue.start > 0]
        if group == "OTHER-DIALOGUE":
            fitting = make_cues(language, count=len(spoken), seed=77, start=40)
        if group == "LIKELY-CORRECTION":
            # The end comes from another cut.
            early = [cue for cue in shift(fitting, -3) if cue.start > 0]
            fitting = [*early[:-_OF_ANOTHER_CUT], *shift(early[-_OF_ANOTHER_CUT:], 5)]
        if group == "OTHER-LANGUAGE":
            other = "sv" if language == "en" else "en"
            fitting = translate_cues(spoken, other, seed=2) if other == "sv" else spoken
        if group == "TWO-LANGUAGES":
            texts = ([cue.text for cue in make_cues(code, count=60, seed=2)] for code in ("en", "sv"))
            fitting = with_texts(BILINGUAL_LAYOUTS["alternating"](*texts))
        if group == "SLOW":
            time.sleep(min(self.site.slow, timeout))
        content = {"WEB-PAGE": "<!DOCTYPE html><html><body>Sign in</body></html>", "EMPTY": ""}
        return content.get(group, to_srt(fitting)).encode()

    def quota(self, *, timeout: float = QUOTA_TIMEOUT) -> Quota | None:
        self._answer()
        if self.site.stands_for.limit != "told":
            return None
        return Quota(max(0, ALLOWANCE - self.site.used), ALLOWANCE, None)

    def prove(self, *, timeout: float) -> None:
        self._answer()

    def _answer(self) -> None:
        if self.site.is_down:
            raise ProviderFailure(FailureKind.TRANSIENT, "answered 502")
        if self.secret == REFUSED:
            raise ProviderFailure(FailureKind.AUTH, "answered 401")
