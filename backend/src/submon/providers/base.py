import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Protocol

QUOTA_TIMEOUT = 20.0


class MediaKind(StrEnum):
    MOVIE = "movie"
    EPISODE = "episode"


@dataclass(frozen=True)
class VideoQuery:
    kind: MediaKind
    title: str
    file_name: str
    year: int | None = None
    season: int | None = None
    episode: int | None = None
    size: int | None = None
    fingerprint: str | None = None
    """The hash of the file as OpenSubtitles.com works it out."""
    # For an episode, the ids are the show's.
    imdb_id: str | None = None
    tvdb_id: str | None = None
    tmdb_id: str | None = None


@dataclass(frozen=True)
class Work:
    """The film or episode a result is for, as far as the provider says. Title and ids are the show's."""

    kind: MediaKind | None = None
    title: str | None = None
    year: int | None = None
    season: int | None = None
    episode: int | None = None
    imdb_id: str | None = None
    tmdb_id: str | None = None
    tvdb_id: str | None = None


@dataclass(frozen=True)
class Candidate:
    provider: str
    id: str
    language: str
    release: str | None
    hearing_impaired: bool | None
    forced: bool | None
    matches: frozenset[str]
    handle: object = field(repr=False, compare=False)
    file_name: str | None = None
    machine_translated: bool | None = None
    work: Work = Work()
    same_file: bool = False
    """The provider knows it for a file with this fingerprint, which does not prove that the work is right."""
    trusted: bool | None = None
    """Whoever uploaded it has a name for good ones."""
    downloads: int | None = None
    """How often it was downloaded there."""


@dataclass(frozen=True)
class Capabilities:
    media: frozenset[MediaKind]
    languages: frozenset[str]
    reports_region: bool
    needs_id: bool = False
    """It finds nothing by the title alone."""


@dataclass(frozen=True)
class Quota:
    remaining: int | None
    limit: int | None
    resets_at: datetime | None


class FailureKind(StrEnum):
    TRANSIENT = "transient"
    RATE_LIMIT = "rate_limit"
    AUTH = "auth"
    PERMANENT = "permanent"


class ProviderFailure(Exception):
    def __init__(self, kind: FailureKind, message: str, *, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.kind = kind
        self.retry_after = retry_after
        self.site: str | None = None
        """The name of the site, for telling the owner."""


class ProviderAdapter(Protocol):
    """An empty search result means nothing was found; a search that did not work raises ProviderFailure."""

    id: str
    capabilities: Capabilities

    def search(self, video: VideoQuery, languages: frozenset[str], *, timeout: float) -> list[Candidate]: ...

    def fetch(self, candidate: Candidate, *, timeout: float) -> bytes: ...

    def quota(self, *, timeout: float = QUOTA_TIMEOUT) -> Quota | None: ...

    def prove(self, *, timeout: float) -> None:
        """Raises ProviderFailure when the site does not accept what it was connected with."""


def base_language(tag: str) -> str:
    base = tag.split("-")[0].lower()
    # Providers list Norwegian as one language, without saying Bokmål or Nynorsk.
    return "no" if base in ("nb", "nn") else base


def answering(tag: str, stated: Iterable[str]) -> set[str]:
    """The languages of results that will do for `tag`: for one with a region also those stated without, and
    for one without a region all."""
    base, last = base_language(tag), tag.rpartition("-")[2].upper()
    related = {each for each in stated if base_language(each) == base}
    is_region = "-" in tag and re.fullmatch(r"[A-Z]{2}|\d{3}", last)
    if base == "es" and is_region and last != "ES" and "es-419" in related:
        last = "419"
    exact = f"{base}-{last}" if is_region else tag
    if "-" not in tag or not (is_region or exact in related):
        return related
    return related & {exact, base} or related
