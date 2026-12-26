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
