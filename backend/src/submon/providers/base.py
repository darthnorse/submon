from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Protocol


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
    # For an episode, both ids are the show's.
    imdb_id: str | None = None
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


@dataclass(frozen=True)
class Capabilities:
    media: frozenset[MediaKind]
    languages: frozenset[str]
    reports_region: bool
    needs_credentials: bool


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


class ProviderAdapter(Protocol):
    """An empty search result means nothing was found; a search that did not work raises ProviderFailure."""

    id: str
    capabilities: Capabilities

    def search(self, video: VideoQuery, languages: frozenset[str], *, timeout: float) -> list[Candidate]: ...

    def fetch(self, candidate: Candidate, *, timeout: float) -> bytes: ...

    def quota(self) -> Quota | None: ...


def base_language(tag: str) -> str:
    base = tag.split("-")[0].lower()
    # Providers list Norwegian as one language, without saying Bokmål or Nynorsk.
    return "no" if base in ("nb", "nn") else base
