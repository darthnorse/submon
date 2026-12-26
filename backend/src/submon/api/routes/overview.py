from collections import Counter, defaultdict
from collections.abc import Iterable
from datetime import date, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Query
from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session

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
    PageNumber,
    Square,
    turn_to,
)
from submon.api.service import Database
from submon.db.models import (
    CoverageDay,
    Episode,
    Event,
    Health,
    MediaFileTitle,
    MediaServer,
    MediaTitle,
    Root,
)
from submon.kinds import CoverageStatus as Status
from submon.kinds import MediaKind
from submon.library.review import count_tabs
from submon.library.titles import Filters, count_titles
from submon.profiles.coverage import (
    Tally,
    count_statuses,
    in_scope,
    left_out,
    per_video,
    rule_languages,
)

_SHOWS_PER_PAGE = 12
_MOVIES_PER_PAGE = 2000
_REPLACED_DAYS = 7

router = APIRouter()


@router.get("/overview")
def get_overview(db: Database, kind: MediaKind | None = None, profile: Id | None = None) -> OverviewItem:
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
    db: Database,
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
    if profile is not None:
        rows = rows.where(CoverageDay.profile_id == profile)
    points: defaultdict[str, list[HistoryPoint]] = defaultdict(list)
    for language, day, *counts in db.execute(
        rows.group_by(CoverageDay.language, CoverageDay.day).order_by(CoverageDay.language, CoverageDay.day)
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
    db: Database,
    kind: MediaKind = MediaKind.SERIES,
    lang: Language | None = None,
    profile: Id | None = None,
    gaps: bool = False,
    page: PageNumber = 1,
) -> AtlasPage:
    """The status of each video in one language. `gaps`: only shows or movies with something missing."""
    language = lang or next(iter(_languages(db, profile)), None)
    if language is None:
        return AtlasPage(items=[], total=0, page=1, pages=1, language=None)
    videos = per_video(*in_scope(kind, language, profile))
    show = _shows if kind is MediaKind.SERIES else _decades
    items, total, page, pages = show(db, videos, gaps, page)
    return AtlasPage(items=items, total=total, page=page, pages=pages, language=language)


def _shows(
    db: Session, videos: Select[Any], gaps: bool, page: int
) -> tuple[list[AtlasShow | AtlasDecade], int, int, int]:
    of = videos.subquery().c
    fits = select(of.title_id)
    if gaps:
        fits = fits.where(of.status == Status.MISSING)
    titles = select(MediaTitle).where(MediaTitle.id.in_(fits))
    total = db.scalar(select(func.count()).select_from(titles.subquery())) or 0
    page, pages, skipped = turn_to(page, total, _SHOWS_PER_PAGE)
    in_order = titles.order_by(MediaTitle.sort_name, MediaTitle.year, MediaTitle.id)
    shown = db.scalars(in_order.offset(skipped).limit(_SHOWS_PER_PAGE)).all()
    of = videos.where(MediaFileTitle.title_id.in_([title.id for title in shown])).subquery().c
    squares: defaultdict[int, defaultdict[int | None, list[Square]]] = defaultdict(lambda: defaultdict(list))
    rows = (
        select(of.title_id, Episode.season, Episode.id, Episode.number, Episode.name, of.status)
        .outerjoin(Episode, Episode.id == of.episode_id)
        .order_by(of.title_id, Episode.season, Episode.number, of.file_id)
    )
    for title, season, id, number, name, status in db.execute(rows):
        squares[title][season].append(Square(id=id, number=number, name=name, status=status))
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
    return items, total, page, pages


def _decades(
    db: Session, videos: Select[Any], gaps: bool, page: int
) -> tuple[list[AtlasShow | AtlasDecade], int, int, int]:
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
    if gaps:
        movies = movies.where(of.status == Status.MISSING)
    total = sum(each[Status.MISSING] if gaps else each.total() for each in counts.values())
    page, pages, skipped = turn_to(page, total, _MOVIES_PER_PAGE)
    in_order = movies.order_by(
        decade.desc().nulls_last(), MediaTitle.sort_name, MediaTitle.year, MediaTitle.id
    )
    shown: defaultdict[int | None, list[MovieSquare]] = defaultdict(list)
    for id, name, year, its_decade, status in db.execute(in_order.offset(skipped).limit(_MOVIES_PER_PAGE)):
        shown[its_decade].append(MovieSquare(id=id, name=name, year=year, status=status))
    items: list[AtlasShow | AtlasDecade] = [
        AtlasDecade.of(Tally.of(counts[each]), type="decade", decade=each, movies=squares)
        for each, squares in shown.items()
    ]
    return items, total, page, pages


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
    unreadable = sum(videos for _, videos in count_titles(db, Filters("unreadable")).values())
    to_review = count_tabs(db)
    since = _today() - timedelta(days=_REPLACED_DAYS - 1)
    replaced = db.scalar(
        select(func.count(Event.id)).where(
            Event.at >= start_of(since), Event.kind == "replaced", Event.detail["type"].as_string() == "video"
        )
    )
    items += [
        AttentionItem(code="unreadable_videos", count=unreadable),
        AttentionItem(code="unknown_videos", count=to_review["unknown_videos"]),
        AttentionItem(code="unknown_languages", count=to_review["language"]),
        AttentionItem(code="replaced_videos", count=replaced or 0, since=since),
    ]
    return [item for item in items if item.count]
