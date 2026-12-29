"""Subtitles beside new videos that SubMon did not save: whether their timing was compared, and what follows.

Only where they are all that gives a video its language. What SubMon changed before, for the same video, is
left alone from then on, also when its change was undone or another program changed the file again.
"""

import os
from collections.abc import Collection
from dataclasses import dataclass

from sqlalchemy import ColumnElement, exists, func, or_, select
from sqlalchemy.orm import Session, aliased

from submon.db.models import (
    CheckOfTiming,
    CheckState,
    Coverage,
    Download,
    DownloadState,
    Health,
    MediaFile,
    Root,
    SubtitleFile,
    SubtitleVideo,
    TimingCheck,
)
from submon.kinds import CoverageStatus, Form, Match
from submon.names.tags import base_of

_MAY_GO_BETTER = ("interrupted", "folder_away")


@dataclass(frozen=True)
class Beside:
    media_file_id: int
    language: str
    """Without a region."""
    subtitle_id: int


def to_compare(db: Session, *, skip: Collection[int]) -> Beside | None:
    """The next one whose timing nobody compared with this video yet."""
    its = _of_the_pair()
    is_known = exists().where(
        *its,
        TimingCheck.subtitle_version == SubtitleFile.version,
        or_(
            TimingCheck.state != CheckOfTiming.FAILED,
            func.coalesce(TimingCheck.error_code, "").not_in(_MAY_GO_BETTER),
        ),
    )
    return next(iter(_beside(db, ~is_known, SubtitleFile.id.not_in(skip))), None)


def to_correct(db: Session, *, skip: Collection[int]) -> int | None:
    """The next check that confirmed a correction."""
    for each in _beside(db):
        check = _answer(db, each)
        if check and check.id not in skip and (check.sync or {}).get("verdict") == "corrected":
            return check.id
    return None


def to_replace(db: Session, media_file_id: int | None = None) -> list[Beside]:
    """Those whose timing could not be confirmed although the video has something to compare with."""
    where = () if media_file_id is None else (MediaFile.id == media_file_id,)
    return [each for each in _beside(db, *where) if _is_unconfirmed(_answer(db, each))]


def compared(db: Session, media_file_id: int, subtitle_id: int) -> TimingCheck | None:
    """What was learned of a subtitle that may be replaced, if it still may."""
    for each in to_replace(db, media_file_id):
        if each.subtitle_id == subtitle_id:
            return _answer(db, each)
    return None


def _is_unconfirmed(check: TimingCheck | None) -> bool:
    timing = (check and check.sync) or {}
    can_be_compared = timing.get("confidence") is not None or timing.get("too_few_lines")
    return timing.get("verdict") == "unconfirmed" and bool(can_be_compared)


def _answer(db: Session, beside: Beside) -> TimingCheck | None:
    """Not one that the owner asked for, who decides about that himself."""
    return db.scalars(
        select(TimingCheck)
        .join(SubtitleFile, SubtitleFile.id == TimingCheck.subtitle_file_id)
        .join(MediaFile, MediaFile.id == TimingCheck.media_file_id)
        .where(
            TimingCheck.subtitle_file_id == beside.subtitle_id,
            TimingCheck.media_file_id == beside.media_file_id,
            TimingCheck.subtitle_version == SubtitleFile.version,
            TimingCheck.file_version == MediaFile.version,
            TimingCheck.state == CheckOfTiming.DONE,
            TimingCheck.is_automatic,
        )
        .order_by(TimingCheck.id.desc())
        .limit(1)
    ).first()


def _of_the_pair() -> tuple[ColumnElement[bool], ...]:
    return (
        TimingCheck.subtitle_file_id == SubtitleFile.id,
        TimingCheck.media_file_id == MediaFile.id,
        TimingCheck.file_version == MediaFile.version,
    )


def _beside(db: Session, *where: ColumnElement[bool]) -> list[Beside]:
    """Each that alone gives a new video a language of its profile."""
    was_changed = exists().where(*_of_the_pair(), TimingCheck.operation_id.is_not(None))
    link = aliased(SubtitleVideo)
    videos = (
        select(func.count(link.id))
        .where(link.subtitle_file_id == SubtitleFile.id)
        .correlate(SubtitleFile)
        .scalar_subquery()
    )
    rows = db.execute(
        select(MediaFile.id, Coverage.language, SubtitleFile.id, SubtitleFile.raw_path, SubtitleFile.language)
        .join(Root, Root.id == MediaFile.root_id)
        .join(Coverage, Coverage.media_file_id == MediaFile.id)
        .join(SubtitleVideo, SubtitleVideo.media_file_id == MediaFile.id)
        .join(SubtitleFile, SubtitleFile.id == SubtitleVideo.subtitle_file_id)
        .where(
            *(Root.automatic_since.is_not(None), Root.allowed_place.is_not(None), Root.health == Health.OK),
            *(MediaFile.automatic_version == MediaFile.version, MediaFile.missing_since.is_(None)),
            *(~MediaFile.coverage_stale, Coverage.status == CoverageStatus.EXTERNAL),
            *(SubtitleFile.missing_since.is_(None), SubtitleFile.match == Match.EXACT),
            *(SubtitleFile.form != Form.FORCED, SubtitleFile.check_state == CheckState.DONE),
            # Changing one that several videos share could spoil it for the others.
            *(videos == 1, ~was_changed, *where),
        )
        .order_by(MediaFile.id, SubtitleFile.id)
    ).all()
    if not rows:
        return []
    own = _saved_by_submon(db, {row[0] for row in rows})
    alone = _alone(db, {row[0] for row in rows})
    return [
        Beside(file, language, subtitle)
        for file, language, subtitle, raw_path, its_language in rows
        if its_language is not None
        and base_of(its_language) == language
        and alone.get((file, language)) == {subtitle}
        and (file, os.fsdecode(raw_path)) not in own
    ]


def _alone(db: Session, files: Collection[int]) -> dict[tuple[int, str], set[int]]:
    found: dict[tuple[int, str], set[int]] = {}
    rows = db.execute(
        select(SubtitleVideo.media_file_id, SubtitleFile.language, SubtitleFile.id)
        .join(SubtitleFile, SubtitleFile.id == SubtitleVideo.subtitle_file_id)
        .where(
            SubtitleVideo.media_file_id.in_(files),
            *(SubtitleFile.missing_since.is_(None), SubtitleFile.match == Match.EXACT),
            *(SubtitleFile.form != Form.FORCED, SubtitleFile.language.is_not(None)),
        )
    )
    for file, language, subtitle in rows:
        found.setdefault((file, base_of(language or "")), set()).add(subtitle)
    return found


def _saved_by_submon(db: Session, files: Collection[int]) -> set[tuple[int, str | None]]:
    rows = db.execute(
        select(Download.media_file_id, Download.saved_path)
        .join(MediaFile, MediaFile.id == Download.media_file_id)
        .where(
            Download.media_file_id.in_(files),
            Download.file_version == MediaFile.version,
            Download.state.in_((DownloadState.SAVED, DownloadState.UNDONE)),
        )
    )
    return {(file, path) for file, path in rows}
