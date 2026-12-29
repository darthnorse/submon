import logging
import re
import secrets
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import PurePath
from time import monotonic
from types import MappingProxyType
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from submon.db.models import MediaFile, MediaTitle, Profile, ProfileRule, Root
from submon.downloads.accounts import Asker, Refused
from submon.downloads.fingerprint import fingerprint
from submon.downloads.sites import Answers, Sites
from submon.kinds import HearingImpaired
from submon.kinds import MediaKind as TitleKind
from submon.library.folders import Looks, TooSlow
from submon.library.titles import places_of
from submon.library.walk import NotAsSeen, open_seen
from submon.names.fold import fold
from submon.names.tags import VARIANTS, base_of, normalize, plain_name
from submon.profiles.model import all_choices
from submon.providers.base import Candidate, MediaKind, VideoQuery, Work, base_language

_log = logging.getLogger(__name__)

KEPT_FOR = timedelta(minutes=30)
_MOST_KEPT = 50
_LONGEST_NAME = 300
_FINGERPRINT_LIMIT = 5.0
"""Seconds. A search goes on without it, as on a share that never answers."""
_FINGERPRINT_LIMIT_ALONE = 20.0
"""When nobody waits for the answer. A disk that sleeps can take longer than the other limit to wake up."""
_FINGERPRINTS_AT_ONCE = 2
_ID = re.compile(r"(?:tt)?([0-9]{1,18})")

type Fit = Literal["hash", "file", "release", "source", "other"]
type Apart = Literal["region_not_stated", "other_region", "forced_only"]
type Doubt = Apart | Literal["title_only", "machine_translated", "other_form"]
_FITS: tuple[Fit, ...] = ("hash", "file", "release", "source", "other")
_APART: tuple[Apart | None, ...] = (None, "region_not_stated", "other_region", "forced_only")


@dataclass(frozen=True)
class Video:
    """The file as it was when it was searched for."""

    id: int
    version: int


@dataclass(frozen=True)
class Found:
    video: Video
    candidate: Candidate
    wanted: str
    """The language that was asked for."""
    language: str
    release: str | None
    fit: Fit
    title_only: bool
    apart: Apart | None

    @property
    def id(self) -> str:
        """Two sites can use the same one."""
        return f"{self.candidate.provider}:{self.candidate.id}"

    @property
    def language_name(self) -> str:
        name = plain_name(self.language)
        return f"{name}, region not stated" if self.apart and self.language in VARIANTS else name


@dataclass(frozen=True)
class Search:
    id: str
    expires_at: datetime
    found: tuple[Found, ...]
    """The best first."""
    answers: Answers


@dataclass(frozen=True)
class Wish:
    """What the profile of a video says about one language."""

    language: str
    choices: tuple[str, ...]
    hearing_impaired: HearingImpaired = HearingImpaired.ACCEPT

    @property
    def stored(self) -> dict[str, Any]:
        """For telling later whether the profile still asks for the same. The order of the choices does not
        matter for that."""
        return {"choices": sorted(self.choices), "hearing_impaired": self.hearing_impaired.value}


class Results:
    """Searches, and what they found for as long as the owner may choose from it."""

    def __init__(
        self, sessions: sessionmaker[Session], sites: Sites, clock: Callable[[], float] = monotonic
    ) -> None:
        self._sessions = sessions
        self.sites = sites
        self._clock = clock
        self._changing = threading.Lock()
        self._looks = Looks(_FINGERPRINTS_AT_ONCE)
        self._kept: dict[str, tuple[float, dict[str, Found]]] = {}

    def search(self, media_file_id: int, language: str) -> Search:
        """Raises Refused or ProviderFailure. An empty result means that the sites that answered have
        nothing."""
        found, _, answers = self._ask(media_file_id, language, asker="owner", patience=_FINGERPRINT_LIMIT)
        id = secrets.token_urlsafe(16)
        now = self._clock()
        with self._changing:
            self._forget(now)
            while len(self._kept) >= _MOST_KEPT:
                del self._kept[next(iter(self._kept))]
            self._kept[id] = now + KEPT_FOR.total_seconds(), {each.id: each for each in found}
        return Search(id, datetime.now(UTC) + KEPT_FOR, tuple(found), answers)

    def find(
        self, media_file_id: int, language: str, asker: Asker = "batch"
    ) -> tuple[list[Found], Wish, Answers]:
        """Like `search`, for who takes one at once: nothing is kept."""
        return self._ask(media_file_id, language, asker=asker, patience=_FINGERPRINT_LIMIT_ALONE)

    def _ask(
        self, media_file_id: int, language: str, *, asker: Asker, patience: float
    ) -> tuple[list[Found], Wish, Answers]:
        with self._sessions() as db:
            query = query_for(db, media_file_id)
            file = db.get_one(MediaFile, media_file_id)
            video = Video(file.id, file.version)
            wish = wish_of(db, file, language)
            root = db.get_one(Root, file.root_id).raw_path
        query = replace(query, fingerprint=self._fingerprint(root, file, patience))
        answers = self.sites.search(query, frozenset(wish.choices), asker=asker)
        candidates = answers.found
        if query.fingerprint is None:
            candidates = [replace(each, same_file=False) for each in candidates]
        return rank(video, query, candidates, wish, self.sites.room()), wish, answers

    def _fingerprint(self, root: bytes, file: MediaFile, patience: float) -> str | None:
        def read(_: Callable[[], bool]) -> str | None:
            with open_seen(root, file.raw_path, file.size, file.mtime_ns) as video:
                return fingerprint(video, file.size)

        try:
            return self._looks.run(read, within=patience)
        except (OSError, NotAsSeen, TooSlow) as error:
            _log.warning(
                "Video %d is searched for without its fingerprint: %s", file.id, type(error).__name__
            )
            return None

    def take(self, search_id: str, result_id: str) -> Found:
        with self._changing:
            self._forget(self._clock())
            _, found = self._kept.get(search_id, (0.0, {}))
        if result_id not in found:
            raise Refused("search_again", "These results are too old. Search again.")
        return found[result_id]

    def _forget(self, now: float) -> None:
        self._kept = {id: kept for id, kept in self._kept.items() if kept[0] > now}


def query_for(db: Session, media_file_id: int) -> VideoQuery:
    """What the media server says about the video. Only its size and name come from the file."""
    file = db.get(MediaFile, media_file_id)
    if file is None or file.missing_since is not None:
        raise Refused("unknown_file", "This file does not exist.")
    places = places_of(db, [file.id]).get(file.id)
    if not places:
        raise Refused("not_identified", "The media server does not say what this video is.")
    place = places[0]
    is_film = place.kind is TitleKind.MOVIE
    if not is_film and (place.season is None or place.episode is None):
        raise Refused("not_identified", "The media server does not say which episode this is.")
    title = db.get_one(MediaTitle, place.title_id)
    return VideoQuery(
        kind=MediaKind.MOVIE if is_film else MediaKind.EPISODE,
        title=title.name,
        file_name=PurePath(file.path).name,
        year=title.year,
        season=place.season,
        episode=place.episode,
        size=file.size,
        imdb_id=title.imdb_id,
        tvdb_id=title.tvdb_id,
        tmdb_id=title.tmdb_id,
    )


def rank(
    video: Video,
    query: VideoQuery,
    candidates: list[Candidate],
    wish: Wish,
    room: Mapping[str, float] = MappingProxyType({}),
) -> list[Found]:
    """Without those that are for another film or episode. The most likely to be good come first, and among
    equals those of the site that can be used most freely."""
    found = []
    for candidate in candidates:
        same = _is_same(query, candidate.work)
        if same is None:
            continue
        language = _language(candidate.language, wish)
        found.append(
            Found(
                video=video,
                candidate=candidate,
                wanted=wish.language,
                language=language,
                release=_shown(candidate.release),
                fit=_fit(query, candidate),
                title_only=same == "title",
                apart=_apart(language, candidate, wish),
            )
        )
    return sorted(found, key=lambda each: _place(each, wish, room.get(each.candidate.provider, 0.0)))


def why_unsure(found: Found, wish: Wish) -> Doubt | None:
    """Why it may not be taken without asking the owner. Its text and timing are still to be checked, which
    tells more than the release it was made for."""
    if found.title_only:
        return "title_only"
    if found.apart:
        return found.apart
    if found.candidate.machine_translated:
        return "machine_translated"
    if _against_wish(found.candidate.hearing_impaired, wish.hearing_impaired):
        return "other_form"
    return None


def _place(found: Found, wish: Wish, room: float) -> tuple[float, ...]:
    """The provider's own order decides between equals."""
    choices, candidate = wish.choices, found.candidate
    return (
        _APART.index(found.apart),
        # SubMon can correct the timing, but not a bad translation.
        bool(candidate.machine_translated),
        _FITS.index(found.fit),
        found.title_only,
        _against_wish(candidate.hearing_impaired, wish.hearing_impaired),
        choices.index(found.language) if found.language in choices else len(choices),
        not candidate.trusted,
        -room,
        # Only ten times as many say something.
        -len(str(candidate.downloads or 0)),
    )


def _against_wish(hearing_impaired: bool | None, wish: HearingImpaired) -> int:
    if wish is HearingImpaired.ACCEPT:
        return 0
    if hearing_impaired is None:
        return 1
    return 0 if hearing_impaired == (wish is HearingImpaired.REQUIRE) else 2


def _is_same(query: VideoQuery, work: Work) -> Literal["id", "title"] | None:
    """How it is known to be for this video, or None when it is for another."""
    if work.kind not in (None, query.kind):
        return None
    # The ids are the show's, so they do not say which episode it is.
    if query.kind is MediaKind.EPISODE and (work.season, work.episode) != (query.season, query.episode):
        return None
    asked, said = (
        [_number(id) for id in (each.imdb_id, each.tmdb_id, each.tvdb_id)] for each in (query, work)
    )
    ids = [one == other for one, other in zip(asked, said, strict=True) if one and other]
    if ids:
        return "id" if any(ids) else None
    if not work.title or fold(work.title) != fold(query.title):
        return None
    if query.kind is MediaKind.MOVIE and query.year and work.year not in (None, query.year):
        return None
    return "title"


def _number(id: str | None) -> int | None:
    """None for one that is malformed, which says nothing."""
    digits = _ID.fullmatch(id or "")
    return int(digits[1]) if digits else None


def _fit(query: VideoQuery, candidate: Candidate) -> Fit:
    if candidate.same_file:
        return "hash"
    same_group = "release_group" in candidate.matches
    # A name without a release group, such as "The Matrix (1999)", is that of many different files.
    if same_group and fold(PurePath(query.file_name).stem) in _names(candidate):
        return "file"
    if "source" not in candidate.matches:
        return "other"
    return "release" if same_group else "source"


def _names(candidate: Candidate) -> set[str]:
    """With and without what stands behind the last dot, which need not be the ending of a file."""
    names = [name for name in (candidate.release, candidate.file_name) if name]
    return {fold(form) for name in names for form in (name, PurePath(name).stem)}


def _language(stated: str, wish: Wish) -> str:
    language = normalize(stated) or stated
    # Providers do not say which Norwegian it is.
    same = base_language(language) == base_language(wish.language)
    return wish.language if same and base_of(wish.language) not in VARIANTS else language


def _apart(language: str, candidate: Candidate, wish: Wish) -> Apart | None:
    if candidate.forced:
        return "forced_only"
    if language in wish.choices:
        return None
    return "region_not_stated" if language in VARIANTS else "other_region"


def wish_of(db: Session, file: MediaFile, language: str) -> Wish:
    """Without a rule for the language, every variant of it is as good."""
    profile = db.get(Profile, file.profile_id) if file.profile_id else None
    if profile is None:
        return Wish(language, all_choices(language))
    rule = select(ProfileRule.choices).where(
        ProfileRule.profile_id == profile.id, ProfileRule.language == language
    )
    return Wish(language, tuple(db.scalar(rule) or all_choices(language)), profile.hearing_impaired)


def _shown(release: str | None) -> str | None:
    """Anybody can upload any text there, also one that cannot be sent on."""
    text = (release or "").encode(errors="replace").decode()
    return "".join(c if c.isprintable() else " " for c in text)[:_LONGEST_NAME].strip() or None
