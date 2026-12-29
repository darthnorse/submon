"""What the names of releases say, read by guessit through Subliminal."""

from pathlib import PureWindowsPath
from typing import Any

from subliminal.matches import guess_matches
from subliminal.utils import safely_guessit
from subliminal.video import Episode, Movie, Video

from submon.providers.base import MediaKind, VideoQuery

MATCHING_LIMIT = 5.0
"""Seconds for reading the names of all results of a search. Real ones take a few milliseconds each."""
LONGEST_NAME = 150
"""For guessit, which takes far longer with each character of an odd name."""
HASH_NAME = "opensubtitlescom"

_GUESSED = {
    "source": "source",
    "release_group": "release_group",
    "streaming_service": "streaming_service",
    "resolution": "screen_size",
    "video_codec": "video_codec",
    "audio_codec": "audio_codec",
}


def video_of(query: VideoQuery) -> Video:
    # Reads both kinds of separator, so no folder name is ever sent.
    name = PureWindowsPath(query.file_name).name
    guess = safely_guessit(name, {"type": query.kind.value})
    details: dict[str, Any] = {ours: guess.get(theirs) for ours, theirs in _GUESSED.items()}
    details |= {"size": query.size, "year": query.year}
    if query.fingerprint:
        details["hashes"] = {HASH_NAME: query.fingerprint}
    if query.kind is MediaKind.MOVIE:
        ids: Any = {"imdb_id": query.imdb_id, "tmdb_id": query.tmdb_id}
        return Movie(name, query.title, external_ids=_known(ids), **details)
    if query.season is None or query.episode is None:
        raise ValueError("an episode search needs season and episode numbers")
    ids = {
        "series_imdb_id": query.imdb_id,
        "series_tvdb_id": query.tvdb_id,
        "series_tmdb_id": query.tmdb_id,
    }
    return Episode(name, query.title, query.season, query.episode, external_ids=_known(ids), **details)


def _known(ids: Any) -> Any:
    return {name: value for name, value in ids.items() if value}


def matches_of(release: str, video: Video) -> frozenset[str]:
    """What the name says, where that is so of the video too."""
    kind = MediaKind.EPISODE if isinstance(video, Episode) else MediaKind.MOVIE
    guess = safely_guessit(release[:LONGEST_NAME], {"type": kind.value})
    return frozenset(guess_matches(video, guess, partial=True))


def is_name_of(release: str, file_name: str) -> bool:
    return release.casefold() == PureWindowsPath(file_name).stem.casefold()
