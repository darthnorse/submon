from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from itertools import islice
from typing import Annotated, Any

from fastapi import APIRouter, Query
from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session

from submon.api.parts import Asked, Range, place_in
from submon.api.routes.activity import start_of
from submon.api.routes.roots import latest_scans, needs_accept
from submon.api.schemas import (
    AtlasDecade,
    AtlasPage,
    AtlasSeason,
    AtlasShow,
    AttentionItem,
    Counts,
    HistoryItem,
    HistoryLanguage,
    HistoryPoint,
    Id,
    Language,
    LeftOutItem,
    MovieSquare,
    OverviewItem,
    OverviewLanguage,
    Square,
)
from submon.api.service import Snapshot
from submon.db.models import (
    CoverageDay,
    Episode,
    Event,
    EventKind,
    Health,
    MediaFileTitle,
    MediaServer,
    MediaTitle,
    Root,
)
from submon.kinds import CoverageStatus as Status
from submon.kinds import MediaKind
from submon.library.review import count_tabs
from submon.profiles.coverage import (
    Tally,
    count_statuses,
    in_scope,
    left_out,
    per_video,
    rule_languages,
)

_MOST_MOVIES = 500
"""In one row. A decade with more has several."""
_REPLACED_DAYS = 7

router = APIRouter()


@router.get("/overview")
def get_overview(db: Snapshot, kind: MediaKind | None = None, profile: Id | None = None) -> OverviewItem:
    found = count_statuses(db, per_video(*in_scope(kind, None, profile)), "kind", "language")
    languages = []
    for language in _languages(db, profile):
        counts = {each: Counter(found[each, language]) for each in MediaKind}
        parts = {each.value: Counts.of(Tally.of(counts[each])) for each in MediaKind}
        whole = Tally.of(counts[MediaKind.MOVIE] + counts[MediaKind.SERIES])
        languages.append(OverviewLanguage.of(whole, language=language, **parts))
    return OverviewItem(
        languages=languages, left_out=LeftOutItem(**vars(left_out(db, kind))), attention=_attention(db)
    )


@router.get("/coverage/history")
def get_history(
    db: Snapshot,
    kind: MediaKind | None = None,
    profile: Id | None = None,
    days: Annotated[int, Query(ge=1, le=3660)] = 30,
) -> HistoryItem:
    """The counts of required languages at the end of each day, today as last recorded."""
    today = _today()
    first = today - timedelta(days=days - 1)
    sums = [func.sum(getattr(CoverageDay, status.value)) for status in Status]
    rows = select(CoverageDay.language, CoverageDay.day, *sums).where(CoverageDay.day.between(first, today))
    if kind is not None:
        rows = rows.where(CoverageDay.kind == kind)
    of = CoverageDay.all_profiles if profile is None else CoverageDay.profile_id == profile
    points: defaultdict[str, list[HistoryPoint]] = defaultdict(list)
    for language, day, *counts in db.execute(
        rows.where(of)
        .group_by(CoverageDay.language, CoverageDay.day)
        .order_by(CoverageDay.language, CoverageDay.day)
    ):
        points[language].append(HistoryPoint.of(Tally.of(dict(zip(Status, counts, strict=True))), day=day))
    # Those that no profile asks for any more come last.
    languages = dict.fromkeys([*_languages(db, profile), *points])
    return HistoryItem(
        from_=first,
        to=today,
        languages=[HistoryLanguage(language=each, points=points[each]) for each in languages],
    )


@router.get("/atlas")
def get_atlas(
    db: Snapshot,
    asked: Asked,
    kind: MediaKind = MediaKind.SERIES,
    lang: Language | None = None,
    profile: Id | None = None,
    gaps: bool = False,
) -> AtlasPage:
    """The status of each video in one language. `gaps`: only shows or movies with something missing."""
    language = lang or next(iter(_languages(db, profile)), None)
    if language is None:
        return AtlasPage(items=[], total=0, skip=0, titles=0, language=None)
    videos = per_video(*in_scope(kind, language, profile))
    show = _shows if kind is MediaKind.SERIES else _decades
    return show(db, videos, gaps, asked, language)


def _shows(db: Session, videos: Select[Any], gaps: bool, asked: Range, language: str) -> AtlasPage:
    of = videos.subquery().c
    fits = select(of.title_id)
    if gaps:
        fits = fits.where(of.status == Status.MISSING)
    listed = MediaTitle.id.in_(fits)
    total = db.scalar(select(func.count(MediaTitle.id)).where(listed)) or 0
    order = MediaTitle.sort_name, MediaTitle.year, MediaTitle.id
    skip = asked.start(total, place_in(db, MediaTitle.id, order, listed))
    in_order = select(MediaTitle).where(listed).order_by(*order)
    shown = db.scalars(in_order.offset(skip).limit(asked.limit)).all()
    of = videos.where(MediaFileTitle.title_id.in_([title.id for title in shown])).subquery().c
    squares: defaultdict[int, defaultdict[int | None, list[Square]]] = defaultdict(lambda: defaultdict(list))
    rows = (
        select(of.title_id, Episode.season, Episode.id, Episode.number, Episode.name, of.file_id, of.status)
        .outerjoin(Episode, Episode.id == of.episode_id)
        .order_by(of.title_id, Episode.season, Episode.number, of.file_id)
    )
    for title, season, id, number, name, file, status in db.execute(rows):
        squares[title][season].append(Square(id=id, number=number, name=name, file_id=file, status=status))
    items: list[AtlasShow | AtlasDecade] = []
    for title in shown:
        by_season = squares[title.id]
        counts = Counter(square.status for some in by_season.values() for square in some)
        items.append(
            AtlasShow.of(
                Tally.of(counts),
                type="show",
                id=title.id,
                name=title.name,
                year=title.year,
                seasons=[
                    AtlasSeason(season=season, episodes=episodes)
                    for season, episodes in by_season.items()
                    if season is not None
                ],
                unnumbered=by_season.get(None, []),
            )
        )
    return AtlasPage(items=items, total=total, skip=skip, titles=total, language=language)


@dataclass(frozen=True)
class _DecadePart:
    decade: int | None
    skip: int
    size: int

    @property
    def id(self) -> int:
        return (self.decade or 0) * 1000 + self.skip // _MOST_MOVIES + 1


def _decades(db: Session, videos: Select[Any], gaps: bool, asked: Range, language: str) -> AtlasPage:
    found = videos.subquery()
    of = found.c
    decade = (MediaTitle.year // 10 * 10).label("decade")
    movies = select(MediaTitle.id, MediaTitle.name, MediaTitle.year, decade, of.status).join(
        found, of.title_id == MediaTitle.id
    )
    listed = movies.subquery().c
    counts: defaultdict[int | None, Counter[Status]] = defaultdict(Counter)
    by_status = select(listed.decade, listed.status, func.count()).group_by(listed.decade, listed.status)
    for each, status, count in db.execute(by_status):
        counts[each][status] = count
    sizes = {each: count[Status.MISSING] if gaps else count.total() for each, count in counts.items()}
    rows = [
        _DecadePart(each, first, min(_MOST_MOVIES, sizes[each] - first))
        for each in sorted(sizes, key=lambda decade: -1 if decade is None else decade, reverse=True)
        for first in range(0, sizes[each], _MOST_MOVIES)
    ]
    skip = asked.start(len(rows), {row.id: place for place, row in enumerate(rows)}.get)
    shown = rows[skip : skip + asked.limit]
    if gaps:
        movies = movies.where(of.status == Status.MISSING)
    in_order = movies.order_by(
        decade.desc().nulls_last(), MediaTitle.sort_name, MediaTitle.year, MediaTitle.id
    )
    before, size = (sum(row.size for row in some) for some in (rows[:skip], shown))
    squares = iter(
        [
            MovieSquare(id=id, name=name, year=year, status=status)
            for id, name, year, _, status in db.execute(in_order.offset(before).limit(size))
        ]
    )
    items: list[AtlasShow | AtlasDecade] = [
        AtlasDecade.of(
            Tally.of(counts[row.decade]),
            type="decade",
            id=row.id,
            decade=row.decade,
            skip=row.skip,
            listed=sizes[row.decade],
            movies=list(islice(squares, row.size)),
        )
        for row in shown
    ]
    return AtlasPage(items=items, total=len(rows), skip=skip, titles=sum(sizes.values()), language=language)


def _languages(db: Session, profile: int | None) -> Iterable[str]:
    """The required ones."""
    return dict.fromkeys(
        rule.language for rule in rule_languages(db) if rule.required and profile in (None, rule.profile_id)
    )


def _today() -> date:
    return datetime.now().astimezone().date()


def _attention(db: Session) -> list[AttentionItem]:
    """The counts are those of the lists that show what is behind them."""
    items = [
        AttentionItem(code="server_problem", count=1, name=server.name, problem=server.problem_code)
        for server in db.scalars(select(MediaServer).where(MediaServer.problem_code.is_not(None)))
    ]
    roots = db.scalars(select(Root).order_by(Root.id)).all()
    scans = latest_scans(db, [root.id for root in roots])
    for root in roots:
        if needs_accept(root, scans.get(root.id)):
            items.append(AttentionItem(code="scan_to_confirm", count=1, name=root.name, root_id=root.id))
        elif root.health is not Health.OK:
            items.append(AttentionItem(code="folder_unavailable", count=1, name=root.name, root_id=root.id))
    to_review = count_tabs(db)
    since = _today() - timedelta(days=_REPLACED_DAYS - 1)
    replaced = db.scalar(
        select(func.count(Event.id)).where(
            Event.at >= start_of(since),
            Event.kind == EventKind.REPLACED,
            Event.detail["type"].as_string() == "video",
        )
    )
    items += [
        AttentionItem(code="unreadable_videos", count=to_review["unreadable_videos"]),
        AttentionItem(code="unknown_videos", count=to_review["unknown_videos"]),
        AttentionItem(code="unknown_languages", count=to_review["language"]),
        AttentionItem(code="replaced_videos", count=replaced or 0, since=since),
    ]
    return [item for item in items if item.count]
