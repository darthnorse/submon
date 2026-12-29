"""Stored files with their tracks and profiles, and what must be counted for them, worked out one by one."""

import random
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from pathlib import Path, PurePosixPath
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, sessionmaker

from library_db import add_root
from submon.db.models import (
    CheckState,
    Coverage,
    Episode,
    Identity,
    MediaFile,
    MediaFileTitle,
    MediaTitle,
    ProbeState,
    Profile,
    ProfileAssignment,
    SubtitleFile,
    SubtitleVideo,
    Track,
    TrackKind,
)
from submon.kinds import Form, HearingImpaired, Match, MediaKind
from submon.library import sidecars
from submon.names.fold import fold
from submon.profiles.coverage import (
    mark_stale,
    refresh,
    save_policy,
)
from submon.profiles.evaluate import evaluate
from submon.profiles.model import Facts, Policy, Rule, Sub

type Sessions = sessionmaker[Session]

NOW = datetime(2026, 6, 10, 12, tzinfo=UTC)
TODAY = date(2026, 6, 10)
ENGLISH, SWEDISH = Rule("en", ("en",)), Rule("sv", ("sv",))
SPANISH = Rule("es", ("es-419", "es-ES"))
FAMILY = Policy((ENGLISH, SPANISH, replace(SWEDISH, required=False)))
OTHER = Policy((replace(SWEDISH, unless_audio=True), ENGLISH), count_picture=False)
STRICT = Policy((replace(ENGLISH, unless_audio=True), SPANISH), hearing_impaired=HearingImpaired.REJECT)


@dataclass
class Beside:
    language: str | None
    form: Form = Form.FULL
    match: Match = Match.EXACT
    state: CheckState = CheckState.DONE
    reason: str | None = None
    gone: bool = False


@dataclass
class Video:
    """What the tests know of a file, from which they work out what must be stored."""

    path: str
    root: int
    places: list[tuple[int, int | None]]
    """Its titles, with the episode of each."""
    read: str = "ok"
    """Or "partial", "failed", "pending", "older" for tracks of the version before."""
    audio: list[tuple[str | None, str | None]] = field(default_factory=lambda: [("en", None)])
    inside: list[tuple[str | None, Form, bool]] = field(default_factory=list)
    beside: list[Beside] = field(default_factory=list)
    picked: int | None = None
    identity: Identity = Identity.KNOWN
    gone: bool = False
    id: int = 0


class World:
    def __init__(self, sessions: Sessions, folder: Path) -> None:
        self.sessions = sessions
        self.folder = folder
        self.kinds: dict[int, MediaKind] = {}
        self.healthy: set[int] = set()
        self.policies: dict[int, Policy] = {}
        self.default: int | None = None
        self.folders: dict[tuple[int, str], int] = {}
        self.videos: list[Video] = []

    def root(self, kind: MediaKind = MediaKind.MOVIE) -> int:
        id = add_root(self.sessions, self.folder / f"root{len(self.kinds)}", kind=kind)
        self.kinds[id] = kind
        self.healthy.add(id)
        return id

    def profile(self, policy: Policy, *, default: bool = False) -> int:
        with self.sessions.begin() as db:
            row = Profile(name=f"Profile {len(self.policies)}", is_default=default)
            db.add(row)
            db.flush()
            save_policy(db, row.id, policy, version=1)
            self.policies[row.id] = policy
            if default:
                self.default = row.id
            return row.id

    def assign(self, root: int, folder: str, profile: int) -> None:
        with self.sessions.begin() as db:
            db.add(ProfileAssignment(root_id=root, folder=folder, profile_id=profile))
            mark_stale(db, root_id=root)
        self.folders[root, folder] = profile

    def title(
        self, kind: MediaKind = MediaKind.MOVIE, episodes: int = 0, name: str = "Title", **values: Any
    ) -> tuple[int, list[int]]:
        with self.sessions.begin() as db:
            title = MediaTitle(kind=kind, name=name, search_name=fold(name), sort_name=fold(name), **values)
            db.add(title)
            db.flush()
            rows = [Episode(title_id=title.id, season=1, number=n + 1) for n in range(episodes)]
            db.add_all(rows)
            db.flush()
            return title.id, [row.id for row in rows]

    def film(self, **values: Any) -> Video:
        about = {name: values.pop(name) for name in ("name", "year", "imdb_id", "tmdb_id") if name in values}
        title, _ = self.title(**about)
        root = values.pop("root", None) or next(iter(self.kinds))
        path = values.pop("path", f"Film {title}/Film.mkv")
        return self.add(Video(path, root, [(title, None)], **values))

    def add(self, *videos: Video) -> Video:
        with self.sessions.begin() as db:
            for video in videos:
                row = MediaFile(
                    root_id=video.root,
                    raw_path=video.path.encode(),
                    size=1,
                    mtime_ns=1,
                    version=2,
                    identity=video.identity,
                    pinned_profile_id=video.picked,
                    missing_since=NOW if video.gone else None,
                    probe_state=ProbeState.OK if video.read == "older" else ProbeState(video.read),
                    tracks_version={"older": 1, "failed": None, "pending": None}.get(video.read, 2),
                )
                db.add(row)
                db.flush()
                video.id = row.id
                db.add_all(
                    MediaFileTitle(media_file_id=row.id, title_id=title, episode_id=episode)
                    for title, episode in video.places
                )
                self._add_tracks(db, video)
                for beside in video.beside:
                    self._add_beside(db, video, beside)
                self.videos.append(video)
        return videos[-1]

    def _add_tracks(self, db: Session, video: Video) -> None:
        tracks: list[dict[str, Any]] = [
            {"kind": TrackKind.AUDIO, "language": language, "title": title, "codec": "aac"}
            for language, title in video.audio
        ] + [
            {"kind": TrackKind.SUBTITLE, "language": language, "form": form, "is_text": text, "codec": "x"}
            for language, form, text in video.inside
        ]
        db.add_all(Track(media_file_id=video.id, stream_index=n, **track) for n, track in enumerate(tracks))

    def _add_beside(self, db: Session, video: Video, beside: Beside) -> None:
        number = db.scalar(select(func.count(SubtitleFile.id)))
        ending = "sup" if beside.state is CheckState.NOT_TEXT else "srt"
        row = SubtitleFile(
            root_id=video.root,
            raw_path=f"{video.path}.{number}.{ending}".encode(),
            size=1,
            mtime_ns=1,
            form=beside.form,
            match=beside.match,
            check_state=beside.state,
            language=beside.language,
            review_reason=beside.reason,
            missing_since=NOW if beside.gone else None,
        )
        db.add(row)
        db.flush()
        db.add(SubtitleVideo(subtitle_file_id=row.id, media_file_id=video.id))
        sidecars.mark_stale(db, [video.id])

    def add_beside(self, video: Video, beside: Beside) -> None:
        with self.sessions.begin() as db:
            self._add_beside(db, video, beside)
        video.beside.append(beside)

    def change(self, video: Video, **values: Any) -> None:
        with self.sessions.begin() as db:
            db.execute(
                update(MediaFile).where(MediaFile.id == video.id).values(**values, coverage_stale=True)
            )

    def refresh(self, limit: int = 2000) -> None:
        while True:
            with self.sessions.begin() as db:
                if not refresh(db, limit=limit):
                    return

    def profile_of(self, video: Video) -> tuple[int | None, str | None]:
        if video.picked:
            return video.picked, "title"
        parents = [str(parent) for parent in PurePosixPath(video.path).parents]
        for parent in parents:
            if profile := self.folders.get((video.root, "" if parent == "." else parent)):
                return profile, "folder"
        return self.default, "default" if self.default else None

    def expected(self) -> dict[tuple[int, str], tuple[int, bool, str, str]]:
        """By file and language: profile, required, status and reason."""
        found = {}
        for video in self.videos:
            profile, _ = self.profile_of(video)
            known = video.identity is Identity.KNOWN and video.root in self.healthy and not video.gone
            if known and profile:
                policy = self.policies[profile]
                for rule, outcome in zip(policy.rules, evaluate(facts_of(video), policy), strict=True):
                    status = (profile, rule.required, str(outcome.status), str(outcome.reason))
                    found[video.id, rule.language] = status
        return found

    def stored(self) -> dict[tuple[int, str], tuple[int, bool, str, str]]:
        with self.sessions() as db:
            return {
                (row.media_file_id, row.language): (row.profile_id, row.required, row.status, row.reason)
                for row in db.scalars(select(Coverage))
            }

    def check(self) -> None:
        assert self.stored() == self.expected()
        with self.sessions() as db:
            for video in self.videos:
                row = db.get_one(MediaFile, video.id)
                assert (row.profile_id, row.profile_source) == self.profile_of(video)
                assert not row.coverage_stale

    def videos_by_status(self, *, required: bool | None = None) -> Counter[tuple[str, int, str, str]]:
        """How many videos have each kind, profile, language and status, counted one by one."""
        order = ["missing", "unknown", "external", "embedded", "both", "not_needed"]
        places = {video.id: video.places for video in self.videos}
        roots = {video.id: video.root for video in self.videos}
        worst: dict[tuple[Any, ...], str] = {}
        for (file, language), (profile, is_required, status, _) in self.expected().items():
            if required is not None and is_required is not required:
                continue
            kind = self.kinds[roots[file]]
            for title, episode in places[file]:
                own = file if kind is MediaKind.SERIES and episode is None else None
                video = (str(kind), profile, language, title, episode, own)
                worst[video] = min(worst.get(video, "not_needed"), status, key=order.index)
        return Counter((kind, profile, lang, status) for (kind, profile, lang, *_), status in worst.items())


def facts_of(video: Video) -> Facts:
    subs = [
        Sub(
            None if beside.state is CheckState.PENDING else beside.language,
            beside.form,
            beside.state is not CheckState.NOT_TEXT,
            external=True,
            reason="pending" if beside.state is CheckState.PENDING else beside.reason,
        )
        for beside in video.beside
        if beside.match is Match.EXACT and not beside.gone
    ]
    if video.read not in ("ok", "partial"):
        return Facts(False, (), tuple(subs))
    subs += [
        Sub(language, form, text, external=False, reason=None if language else "no_tag")
        for language, form, text in video.inside
    ]
    audio = [language for language, title in video.audio if "ommentary" not in (title or "")]
    return Facts(video.read == "ok", tuple(audio), tuple(subs))


def random_beside(rng: random.Random) -> Beside:
    language = rng.choice(["en", "sv", "es", "es-419", "es-ES", None])
    state = rng.choices([CheckState.DONE, CheckState.PENDING, CheckState.NOT_TEXT], [8, 1, 1])[0]
    return Beside(
        language,
        form=rng.choices(list(Form), [6, 2, 1])[0],
        match=rng.choices([Match.EXACT, Match.POSSIBLE, Match.NONE], [8, 1, 1])[0],
        state=state,
        reason=None if language else rng.choice(["mixed", "too_short"]),
        gone=rng.random() < 0.1,
    )


def random_video(rng: random.Random, path: str, root: int, places: list[tuple[int, int | None]]) -> Video:
    languages = ["en", "sv", "es", "es-419", None]
    titles = [None, None, "Commentary", "Director's commentary"]
    return Video(
        path,
        root,
        places,
        read=rng.choices(["ok", "partial", "failed", "pending", "older"], [12, 1, 1, 1, 1])[0],
        audio=[(rng.choice(languages), rng.choice(titles)) for _ in range(rng.randrange(3))],
        inside=[
            (rng.choice(languages), rng.choice(list(Form)), rng.random() < 0.7)
            for _ in range(rng.randrange(4))
        ],
        beside=[random_beside(rng) for _ in range(rng.randrange(3))],
        identity=rng.choices(list(Identity), [1, 20, 1])[0],
        gone=rng.random() < 0.05,
    )


def fill_at_random(world: World) -> World:
    rng = random.Random(9)
    films, more, shows = world.root(), world.root(), world.root(MediaKind.SERIES)
    family, other = world.profile(FAMILY, default=True), world.profile(OTHER)
    strict = world.profile(STRICT)
    world.assign(films, "Kids", other)
    world.assign(films, "Kids/Teens", family)
    world.assign(shows, "", strict)
    movies = [world.title()[0] for _ in range(170)]
    series = [world.title(MediaKind.SERIES, 12) for _ in range(12)]
    videos = []
    for n in range(500):
        if n % 5 < 2:
            title, episodes = rng.choice(series)
            chosen = rng.sample(episodes, rng.choices([0, 1, 2], [1, 8, 2])[0])
            places = [(title, episode) for episode in chosen] or [(title, None)]
            videos.append(random_video(rng, f"Show/{n}.mkv", shows, list(places)))
        else:
            folder = rng.choice(["Kids", "Kids Movies", "Kids/Teens", "Other/Kids"])
            place = [(rng.choice(movies), None)]
            videos.append(random_video(rng, f"{folder}/{n}.mkv", rng.choice([films, more]), list(place)))
        if videos[-1].identity is not Identity.KNOWN:
            videos[-1].places = []
        videos[-1].picked = rng.choices([None, family, other, strict], [12, 1, 1, 1])[0]
    world.add(*videos)
    return world
