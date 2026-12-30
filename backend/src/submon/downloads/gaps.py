"""Which subtitles are missing, as far as SubMon may and can get them.

It can get texts only, so nothing is a gap for a profile that counts none.
"""

from collections.abc import Collection
from dataclasses import dataclass
from typing import Any

from sqlalchemy import ColumnElement, and_, exists, func, or_, select
from sqlalchemy.orm import Session

from submon.db.engine import among
from submon.db.models import (
    ACTIVE_DOWNLOADS,
    Batch,
    BatchItem,
    Coverage,
    Download,
    DownloadState,
    Episode,
    Health,
    ItemState,
    MediaFile,
    MediaFileTitle,
    MediaTitle,
    Profile,
    ProfileRule,
    Root,
)
from submon.kinds import CoverageStatus
from submon.kinds import MediaKind as TitleKind
from submon.names.tags import base_of
from submon.profiles.model import CoverageReason
from submon.providers.base import MediaKind

IS_GAP = Coverage.status == CoverageStatus.MISSING, Profile.count_text, MediaFile.missing_since.is_(None)


CAN_BE_SEARCHED = or_(MediaTitle.kind == TitleKind.MOVIE, MediaFileTitle.episode_id.is_not(None))
"""The server says what the video is."""


@dataclass(frozen=True)
class Gap:
    media_file_id: int
    language: str
    """Without a region."""
    required: bool


@dataclass(frozen=True)
class Gaps:
    open: tuple[Gap, ...]
    """In the order of the titles, their episodes and the languages of the profile."""
    not_allowed: int = 0
    """Those in folders where SubMon may not save."""
    under_way: int = 0
    """Those that another batch or a download is about."""
    media: frozenset[MediaKind] = frozenset()
    """Of the open ones."""


def find_gaps(
    db: Session, titles: Collection[int], season: int | None = None, episode: int | None = None
) -> Gaps:
    """`season` and `episode`, which is an `Episode.id`, are only for shows. A video cannot be searched for
    unless the server says what it is."""
    if episode is not None:
        is_known: ColumnElement[bool] = Episode.id == episode
    elif season is not None:
        is_known = Episode.season == season
    else:
        is_known = CAN_BE_SEARCHED
    found = (
        select(
            Coverage.media_file_id, Coverage.language, Coverage.required, Root.allowed_place, MediaTitle.kind
        )
        .join(MediaFile, MediaFile.id == Coverage.media_file_id)
        .join(Root, Root.id == MediaFile.root_id)
        .join(MediaFileTitle, MediaFileTitle.media_file_id == MediaFile.id)
        .join(MediaTitle, MediaTitle.id == MediaFileTitle.title_id)
        .join(ProfileRule, ProfileRule.id == Coverage.rule_id)
        .join(Profile, Profile.id == MediaFile.profile_id)
        .outerjoin(Episode, Episode.id == MediaFileTitle.episode_id)
        .where(
            among(MediaTitle.id, titles),
            *IS_GAP,
            Root.health == Health.OK,
            is_known,
        )
        .order_by(
            *(MediaTitle.sort_name, MediaTitle.id, Episode.season, Episode.number),
            *(MediaFile.id, ProfileRule.position),
        )
    )
    busy = _under_way(db)
    gaps: dict[tuple[int, str], Gap] = {}
    not_allowed, under_way = set[tuple[int, str]](), set[tuple[int, str]]()
    media = set[MediaKind]()
    for file, language, required, allowed_place, kind in db.execute(found):
        key = file, language
        if allowed_place is None:
            not_allowed.add(key)
        elif key in busy:
            under_way.add(key)
        else:
            gaps.setdefault(key, Gap(file, language, required))
            media.add(MediaKind.MOVIE if kind == TitleKind.MOVIE else MediaKind.EPISODE)
    return Gaps(tuple(gaps.values()), len(not_allowed), len(under_way), frozenset(media))


def _under_way(db: Session) -> set[tuple[int, str]]:
    # Not what a standing batch tries now and then, which must not keep the owner from getting it.
    waiting = (
        select(BatchItem.media_file_id, BatchItem.language)
        .join(Batch, Batch.id == BatchItem.batch_id)
        .where(BatchItem.state == ItemState.WAITING, Batch.root_id.is_(None))
    )
    return {(file, language) for file, language in db.execute(waiting)} | _downloading(db)


def _downloading(db: Session, *where: ColumnElement[bool]) -> set[tuple[int, str]]:
    active = Download.state.in_(ACTIVE_DOWNLOADS)
    rows = db.execute(select(Download.media_file_id, Download.language).where(active, *where))
    return {(file, base_of(language)) for file, language in rows}


def is_under_way(db: Session, media_file_id: int, language: str, *, besides: int) -> bool:
    """Whether a download for it goes on or asks something. A question about the gap `besides` does not
    count."""
    own = and_(Download.batch_item_id == besides, Download.state == DownloadState.ASKING)
    others = Download.media_file_id == media_file_id, func.coalesce(~own, True)
    return (media_file_id, language) in _downloading(db, *others)


def with_profile(rows: Any) -> Any:
    """For `IS_GAP`, from coverage on."""
    return (
        rows.select_from(Coverage)
        .join(MediaFile, MediaFile.id == Coverage.media_file_id)
        .join(Profile, Profile.id == MediaFile.profile_id)
    )


def is_gap(db: Session, media_file_id: int, language: str) -> bool | None:
    """Whether the profile wants it now and the video lacks it. None while that is being worked out."""
    is_open, is_missing = db.execute(select(*gap_of_video(media_file_id, language))).one()
    return None if is_open else bool(is_missing)


def gap_of_video(media_file_id: Any, language: Any) -> tuple[ColumnElement[bool], ColumnElement[bool]]:
    """For values or for columns of `BatchItem`: whether it is still being worked out, and whether it is
    missing."""
    its = Coverage.media_file_id == media_file_id, Coverage.language == language
    stale = select(MediaFile.id).where(
        MediaFile.id == media_file_id, MediaFile.missing_since.is_(None), MediaFile.coverage_stale
    )
    on_server = exists().where(*its, Coverage.reason == CoverageReason.SERVER_WAITING)
    missing = with_profile(select(Coverage.id)).where(*its, *IS_GAP)
    return or_(stale.correlate(BatchItem).exists(), on_server), missing.correlate(BatchItem).exists()
