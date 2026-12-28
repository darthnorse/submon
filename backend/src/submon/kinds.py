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


class OnServer(StrEnum):
    """What SubMon knows of a subtitle that only the media server has."""

    WAITING = "waiting"
    RIGHT = "right"
    WRONG_TIMING = "wrong_timing"
    UNCONFIRMED = "unconfirmed"
    WRONG_LANGUAGE = "wrong_language"
    UNREADABLE = "unreadable"
    BESIDE = "beside"
    """The same text is in a file beside the video, so it is that file."""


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
