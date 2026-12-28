import errno
import os
from collections import defaultdict
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy import (
    ColumnElement,
    Select,
    Subquery,
    case,
    func,
    intersect,
    literal,
    or_,
    select,
    type_coerce,
)
from sqlalchemy.orm import Session

from submon.db.models import (
    Coverage,
    Episode,
    MediaFile,
    MediaFileTitle,
    MediaTitle,
    ProbeState,
    Root,
)
from submon.kinds import CoverageStatus, MediaKind
from submon.language import MAX_BYTES, cue_times
from submon.library.walk import NotAsSeen, open_seen
from submon.names.fold import fold
from submon.profiles.coverage import SEGMENTS, Segment, in_scope, per_video

type Show = Literal["all", "missing", "unknown", "embedded", "external", "unreadable"]
type Sort = Literal["name", "year", "added", "closest"]
"""`closest`: the names that are the query, then those that begin with it, then the others."""
type LaneProblem = Literal["gone", "changed", "link", "too_large", "unreadable", "no_times", "too_slow"]

MOST_STRETCHES = 5000
UNREADABLE = MediaFile.probe_state.in_((ProbeState.FAILED, ProbeState.PARTIAL))


@dataclass(frozen=True)
class Filters:
    show: Show = "all"
    """`unreadable`: a file that could not be read, or only in part. The others are about the subtitles."""
    language: str | None = None
    """Only videos that need it."""
    profile_id: int | None = None
    query: str = ""


@dataclass(frozen=True)
class Place:
    """What a video is. `season` and `episode` are empty for a movie and when the server gives none."""

    title_id: int
    kind: MediaKind
    name: str
    year: int | None
    season: int | None
    episode: int | None
    episode_name: str | None
    episode_id: int | None


@dataclass(frozen=True)
class Lane:
    problem: LaneProblem | None = None
    lines: int = 0
    stretches: tuple[tuple[float, float], ...] = ()
    """From when to when there is any text, in seconds."""
    complete: bool = True
    """Whether `stretches` has all of them."""


def count_titles(db: Session, filters: Filters) -> dict[MediaKind, tuple[int, int]]:
    """For each kind, how many titles fit and how many of their videos do."""
    fit = _fitting(filters, None)
    counts = (
        select(MediaTitle.kind, func.count(), func.sum(fit.c.videos))
        .join(fit, fit.c.title_id == MediaTitle.id)
        .where(*_searched(filters.query))
        .group_by(MediaTitle.kind)
    )
    found = {kind: (titles, videos) for kind, titles, videos in db.execute(counts)}
    return {kind: found.get(kind, (0, 0)) for kind in MediaKind}


def find_titles(
    db: Session,
    filters: Filters,
    *,
    kind: MediaKind | None,
    sort: Sort = "name",
    skip: int = 0,
    limit: int | None = None,
) -> dict[int, int]:
    """Titles in order, with how many of their videos fit. Without a `limit` all of them."""
    fit = _fitting(filters, kind)
    found = (
        select(MediaTitle.id, fit.c.videos)
        .join(fit, fit.c.title_id == MediaTitle.id)
        .where(*_searched(filters.query))
    )
    if sort == "year":
        found = found.order_by(MediaTitle.year.desc().nulls_last())
    elif sort == "added":
        newest = (
            select(MediaFileTitle.title_id, func.max(MediaFile.id).label("file"))
            .join(MediaFile, MediaFile.id == MediaFileTitle.media_file_id)
            .where(MediaFile.missing_since.is_(None))
            .group_by(MediaFileTitle.title_id)
            .subquery()
        )
        found = found.join(newest, newest.c.title_id == MediaTitle.id).order_by(newest.c.file.desc())
    elif sort == "closest":
        name = fold(filters.query)
        begins = MediaTitle.search_name.startswith(name, autoescape=True)
        found = found.order_by(case((MediaTitle.search_name == name, 0), (begins, 1), else_=2))
    in_order = found.order_by(MediaTitle.sort_name, MediaTitle.year, MediaTitle.id)
    return dict(db.execute(in_order.offset(skip).limit(limit)).all())


def present_files(*where: ColumnElement[bool]) -> Subquery:
    """For `per_video`, to count videos whether or not they are in the coverage."""
    return (
        select(
            MediaFile.id.label("media_file_id"),
            Root.media_type.label("kind"),
            literal("").label("language"),
            type_coerce(literal(str(CoverageStatus.UNKNOWN)), Coverage.status.type).label("status"),
        )
        .join(Root, Root.id == MediaFile.root_id)
        .where(MediaFile.missing_since.is_(None), *where)
        .subquery()
    )


def search(query: str) -> ColumnElement[bool]:
    """Titles by their name, their IMDb id or a part of a path below or, with a slash, from the root on."""
    folded = fold(query)
    has_words = any(character.isalnum() for character in folded)
    name = MediaTitle.search_name if has_words else MediaTitle.name
    path = MediaFile.path if "/" not in query else Root.path.concat("/").concat(MediaFile.path)
    files = (
        select(MediaFileTitle.title_id)
        .join(MediaFile, MediaFile.id == MediaFileTitle.media_file_id)
        .join(Root, Root.id == MediaFile.root_id)
        .where(MediaFile.missing_since.is_(None), path.contains(query, autoescape=True))
    )
    return or_(
        name.contains(folded if has_words else query, autoescape=True),
        MediaTitle.imdb_id == query.lower(),
        MediaTitle.id.in_(files),
    )


def places_of(db: Session, files: Collection[int]) -> dict[int, list[Place]]:
    found: defaultdict[int, list[Place]] = defaultdict(list)
    links = (
        select(
            *(MediaFileTitle.media_file_id, MediaTitle.id, MediaTitle.kind, MediaTitle.name, MediaTitle.year),
            *(Episode.season, Episode.number, Episode.name, Episode.id),
        )
        .join(MediaTitle, MediaTitle.id == MediaFileTitle.title_id)
        .outerjoin(Episode, Episode.id == MediaFileTitle.episode_id)
        .where(MediaFileTitle.media_file_id.in_(files))
        .order_by(MediaTitle.id, Episode.season, Episode.number)
    )
    for file, title, kind, name, year, season, number, episode_name, episode in db.execute(links):
        found[file].append(Place(title, kind, name, year, season, number, episode_name, episode))
    return found


def read_lane(root: bytes, raw_path: bytes, size: int, mtime_ns: int) -> Lane:
    """When a text subtitle has lines, if it is still the file that a scan saw."""
    try:
        content = _read_below(root, raw_path, size, mtime_ns)
    except _NotRead as error:
        return Lane(error.problem)
    times = cue_times(content)
    if isinstance(times, str):
        return Lane(times)
    stretches = _joined(times)
    kept = tuple(stretches[:MOST_STRETCHES])
    return Lane(None, len(times), kept, complete=len(kept) == len(stretches))


class _NotRead(Exception):
    def __init__(self, problem: LaneProblem) -> None:
        super().__init__(problem)
        self.problem = problem


def _read_below(root: bytes, raw_path: bytes, size: int, mtime_ns: int) -> bytes:
    if size > MAX_BYTES:
        raise _NotRead("too_large")
    try:
        with open_seen(root, raw_path, size, mtime_ns) as file:
            return file.read(size + 1)
    except NotAsSeen:
        raise _NotRead("changed") from None
    except OSError as error:
        problems: dict[int | None, LaneProblem] = {
            errno.ENOENT: "gone",
            errno.ENOTDIR: "gone",
            errno.ELOOP: "link",
        }
        raise _NotRead(problems.get(error.errno, "unreadable")) from None


def _joined(times: Iterable[tuple[float, float]]) -> list[tuple[float, float]]:
    joined: list[tuple[float, float]] = []
    for start, end in sorted(times):
        if joined and start <= joined[-1][1]:
            joined[-1] = joined[-1][0], max(end, joined[-1][1])
        else:
            joined.append((start, end))
    return joined


def _fitting(filters: Filters, kind: MediaKind | None) -> Subquery:
    """The titles with a video that fits, and how many do."""
    show = filters.show
    segment: Segment | None = None if show in ("all", "unreadable") else show
    fits = []
    if segment or filters.language:
        of = per_video(*in_scope(kind, filters.language, filters.profile_id)).subquery().c
        needed = of.status.not_in(SEGMENTS["not_needed"])
        fits.append(_videos(of).where(of.status.in_(SEGMENTS[segment]) if segment else needed))
    if not segment and (show == "unreadable" or not filters.language):
        where: list[ColumnElement[bool]] = []
        if show == "unreadable":
            where.append(UNREADABLE)
        if filters.profile_id is not None:
            where.append(MediaFile.profile_id == filters.profile_id)
        if kind is not None:
            where.append(Root.media_type == kind)
        fits.append(_videos(per_video(files=present_files(*where)).subquery().c))
    # Without a language, a video has a row for each.
    videos = (intersect(*fits) if len(fits) > 1 else fits[0].distinct()).subquery()
    return select(videos.c.title_id, func.count().label("videos")).group_by(videos.c.title_id).subquery()


def _videos(of: Any) -> Select[Any]:
    return select(of.title_id, of.episode_id, of.file_id)


def _searched(query: str) -> list[ColumnElement[bool]]:
    query = query.strip()
    return [search(query)] if query else []


def folders_to_scan(db: Session, title_id: int) -> dict[int, list[str] | None]:
    """By root, the folders below it where the files of a title are, or were if none is left. None: the root
    itself, as some are directly in it.

    A folder above is taken when it has nothing of other titles, so that a new season is found too.
    """
    its = select(MediaFile.root_id, MediaFile.raw_path).join(
        MediaFileTitle, MediaFileTitle.media_file_id == MediaFile.id
    )
    of_title = its.where(MediaFileTitle.title_id == title_id)
    rows = db.execute(of_title.where(MediaFile.missing_since.is_(None))).all() or db.execute(of_title).all()
    own = select(MediaFileTitle.media_file_id).where(MediaFileTitle.title_id == title_id)

    def has_others(root_id: int, folder: bytes) -> bool:
        others = its.where(
            MediaFile.root_id == root_id,
            *(MediaFile.raw_path > folder + b"/", MediaFile.raw_path < folder + b"0"),
            *(MediaFile.missing_since.is_(None), MediaFile.id.not_in(own)),
        )
        return db.execute(others.limit(1)).first() is not None

    found: defaultdict[int, set[bytes]] = defaultdict(set)
    for root_id, folder in {(row.root_id, row.raw_path.rpartition(b"/")[0]) for row in rows}:
        while (above := folder.rpartition(b"/")[0]) and not has_others(root_id, above):
            folder = above
        found[root_id].add(folder)
    return {
        root_id: None if b"" in folders else sorted(map(os.fsdecode, folders))
        for root_id, folders in found.items()
    }


def common_folders(files: Iterable[tuple[str, str]]) -> list[str]:
    """For each root, given with a path below it, the lowest folder that has all of its files."""
    folders: defaultdict[str, set[str]] = defaultdict(set)
    for root, path in files:
        folders[root].add(path.rpartition("/")[0])
    return [
        f"{root}/{common}" if (common := os.path.commonpath(below)) else root
        for root, below in sorted(folders.items())
    ]


def places_of_events(db: Session, events: Collection[Any]) -> dict[int, Place]:
    """By event: the title it names, else that of its file."""
    ids = {event.title_id for event in events if event.title_id}
    titles = {title.id: title for title in db.scalars(select(MediaTitle).where(MediaTitle.id.in_(ids)))}
    wanted = {event.episode_id for event in events if event.episode_id}
    episodes = {row.id: row for row in db.scalars(select(Episode).where(Episode.id.in_(wanted)))}
    files = places_of(db, {event.media_file_id for event in events if event.media_file_id})
    found = {}
    for event in events:
        if title := titles.get(event.title_id):
            episode = episodes.get(event.episode_id)
            found[event.id] = Place(
                *(title.id, title.kind, title.name, title.year),
                *(
                    (episode.season, episode.number, episode.name, episode.id)
                    if episode
                    else (None, None, None, None)
                ),
            )
        elif places := files.get(event.media_file_id):
            found[event.id] = places[0]
    return found
