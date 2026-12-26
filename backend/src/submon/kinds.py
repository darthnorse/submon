"""The kinds that modules without a database use too."""

from enum import StrEnum


class MediaKind(StrEnum):
    MOVIE = "movie"
    SERIES = "series"


class ServerKind(StrEnum):
    PLEX = "plex"
    JELLYFIN = "jellyfin"
    EMBY = "emby"


class Form(StrEnum):
    FULL = "full"
    SDH = "sdh"
    FORCED = "forced"


class Match(StrEnum):
    EXACT = "exact"
    POSSIBLE = "possible"
    NONE = "none"


class HearingImpaired(StrEnum):
    ACCEPT = "accept"
    REQUIRE = "require"
    REJECT = "reject"


class CoverageStatus(StrEnum):
    EMBEDDED = "embedded"
    EXTERNAL = "external"
    BOTH = "both"
    MISSING = "missing"
    UNKNOWN = "unknown"
    NOT_NEEDED = "not_needed"
