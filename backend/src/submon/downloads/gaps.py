"""Which subtitles are missing, as far as SubMon may and can get them.

It can get texts only, so nothing is a gap for a profile that counts none.
"""

from collections.abc import Collection
from dataclasses import dataclass

from sqlalchemy import ColumnElement, or_, select
from sqlalchemy.orm import Session

from submon.db.engine import among
from submon.db.models import (
    ACTIVE_DOWNLOADS,
    BatchItem,
    Coverage,
    Download,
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
from submon.kinds import CoverageStatus, MediaKind
from submon.names.tags import base_of
from submon.profiles.model import CoverageReason

_IS_GAP = Coverage.status == CoverageStatus.MISSING, Profile.count_text, MediaFile.missing_since.is_(None)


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


def find_gaps(db: Session, titles: Collection[int], season: int | None = None) -> Gaps:
    """`season` is only for shows. A video cannot be searched for unless the server says what it is."""
    is_known = (
        or_(MediaTitle.kind == MediaKind.MOVIE, Episode.id.is_not(None))
        if season is None
        else Episode.season == season
    )
    found = (
        select(Coverage.media_file_id, Coverage.language, Coverage.required, Root.allowed_place)
        .join(MediaFile, MediaFile.id == Coverage.media_file_id)
        .join(Root, Root.id == MediaFile.root_id)
        .join(MediaFileTitle, MediaFileTitle.media_file_id == MediaFile.id)
        .join(MediaTitle, MediaTitle.id == MediaFileTitle.title_id)
        .join(ProfileRule, ProfileRule.id == Coverage.rule_id)
        .join(Profile, Profile.id == MediaFile.profile_id)
        .outerjoin(Episode, Episode.id == MediaFileTitle.episode_id)
        .where(
            among(MediaTitle.id, titles),
            *_IS_GAP,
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
    for file, language, required, allowed_place in db.execute(found):
        key = file, language
        if allowed_place is None:
            not_allowed.add(key)
        elif key in busy:
            under_way.add(key)
        else:
            gaps.setdefault(key, Gap(file, language, required))
    return Gaps(tuple(gaps.values()), len(not_allowed), len(under_way))


def _under_way(db: Session) -> set[tuple[int, str]]:
    waiting = select(BatchItem.media_file_id, BatchItem.language).where(BatchItem.state == ItemState.WAITING)
    return {(file, language) for file, language in db.execute(waiting)} | _downloading(db)


def _downloading(db: Session, *where: ColumnElement[bool]) -> set[tuple[int, str]]:
    active = Download.state.in_(ACTIVE_DOWNLOADS)
    rows = db.execute(select(Download.media_file_id, Download.language).where(active, *where))
    return {(file, base_of(language)) for file, language in rows}


def is_under_way(db: Session, media_file_id: int, language: str) -> bool:
    """Whether a download for it goes on or asks something."""
    return (media_file_id, language) in _downloading(db, Download.media_file_id == media_file_id)


def is_gap(db: Session, media_file_id: int, language: str) -> bool | None:
    """Whether the profile wants it now and the video lacks it. None while that is being worked out."""
    file = db.get(MediaFile, media_file_id, populate_existing=True)
    if file is not None and file.missing_since is None and file.coverage_stale:
        return None
    gap = (
        select(Coverage.id)
        .join(MediaFile, MediaFile.id == Coverage.media_file_id)
        .join(Profile, Profile.id == MediaFile.profile_id)
        .where(Coverage.media_file_id == media_file_id, Coverage.language == language)
    )
    if db.scalar(gap.where(Coverage.reason == CoverageReason.SERVER_WAITING)) is not None:
        return None
    return db.scalar(gap.where(*_IS_GAP)) is not None
