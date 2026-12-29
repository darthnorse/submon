"""Subtitles beside new videos that SubMon did not save: whether their timing was compared, and what follows.

Only where they are all that gives a video its language. What SubMon changed before, for the same video, is
left alone from then on, also when its change was undone or another program changed the file again.
"""

import os
from collections.abc import Collection
from dataclasses import dataclass

from sqlalchemy import ColumnElement, exists, func, or_, select
from sqlalchemy.orm import Session, aliased

from submon.db.engine import among
from submon.db.models import (
    CheckOfTiming,
    CheckState,
    Coverage,
    Download,
    DownloadState,
    MediaFile,
    Root,
    SubtitleFile,
    SubtitleVideo,
    TimingCheck,
)
from submon.downloads.run import could_be_compared
from submon.downloads.standing import IS_ON, IS_TAKEN_UP, undone
from submon.kinds import CoverageStatus, Form
from submon.names.tags import base_of
from submon.profiles.coverage import COUNTS

_MAY_GO_BETTER = ("interrupted", "folder_away")
_ANSWER = aliased(TimingCheck)
_VERDICT = _ANSWER.sync["verdict"].as_string()


@dataclass(frozen=True)
class Beside:
    media_file_id: int
    language: str
    """Without a region."""
    subtitle_id: int
    check: TimingCheck | None
    """What was learned of both files as they are now. Not one that the owner asked for, who decides about
    that alone."""


def to_compare(db: Session, *, skip: Collection[int]) -> Beside | None:
    """The next one whose timing nobody compared with this video yet."""
    is_known = exists().where(
        *_of_the_pair(),
        TimingCheck.subtitle_version == SubtitleFile.version,
        or_(
            TimingCheck.state != CheckOfTiming.FAILED,
            func.coalesce(TimingCheck.error_code, "").not_in(_MAY_GO_BETTER),
        ),
    )
    return next(iter(_beside(db, ~is_known, SubtitleFile.id.not_in(skip))), None)


def to_correct(db: Session, *where: ColumnElement[bool], skip: Collection[int] = ()) -> int | None:
    """The next check that confirmed a correction."""
    found = _beside(db, _VERDICT == "corrected", _ANSWER.id.not_in(skip), *where)
    return next((each.check.id for each in found if each.check), None)


def may_correct(db: Session, check_id: int) -> bool:
    return to_correct(db, _ANSWER.id == check_id) is not None


def to_replace(db: Session, *where: ColumnElement[bool]) -> list[Beside]:
    """Those whose timing could not be confirmed although the video has something to compare with."""
    found = _beside(db, _VERDICT == "unconfirmed", *where)
    return [each for each in found if each.check and could_be_compared(each.check.sync or {})]


def compared(db: Session, media_file_id: int, subtitle_id: int) -> TimingCheck | None:
    """What was learned of a subtitle that may be replaced, if it still may."""
    found = to_replace(db, MediaFile.id == media_file_id, SubtitleFile.id == subtitle_id)
    return found[0].check if found else None


def is_of_one_video() -> ColumnElement[bool]:
    """Of a SubtitleFile. Changing one that several videos share could spoil it for the others."""
    link = aliased(SubtitleVideo)
    videos = select(func.count(link.id)).where(link.subtitle_file_id == SubtitleFile.id)
    return videos.correlate(SubtitleFile).scalar_subquery() == 1


def _of_the_pair() -> tuple[ColumnElement[bool], ...]:
    return (
        TimingCheck.subtitle_file_id == SubtitleFile.id,
        TimingCheck.media_file_id == MediaFile.id,
        TimingCheck.file_version == MediaFile.version,
    )


def _beside(db: Session, *where: ColumnElement[bool]) -> list[Beside]:
    """Each that alone gives a new video a language of its profile."""
    was_changed = exists().where(*_of_the_pair(), TimingCheck.operation_id.is_not(None))
    newest = (
        select(func.max(TimingCheck.id))
        .where(
            *(*_of_the_pair(), TimingCheck.subtitle_version == SubtitleFile.version),
            *(TimingCheck.state == CheckOfTiming.DONE, TimingCheck.is_automatic),
        )
        .correlate(SubtitleFile, MediaFile)
        .scalar_subquery()
    )
    about = SubtitleFile.id, SubtitleFile.raw_path, SubtitleFile.language
    rows = db.execute(
        select(MediaFile.id, Coverage.language, *about, _ANSWER)
        .join(Root, Root.id == MediaFile.root_id)
        .join(Coverage, Coverage.media_file_id == MediaFile.id)
        .join(SubtitleVideo, SubtitleVideo.media_file_id == MediaFile.id)
        .join(SubtitleFile, SubtitleFile.id == SubtitleVideo.subtitle_file_id)
        .outerjoin(_ANSWER, _ANSWER.id == newest)
        .where(
            *(*IS_ON, IS_TAKEN_UP, MediaFile.missing_since.is_(None)),
            *(~MediaFile.coverage_stale, Coverage.status == CoverageStatus.EXTERNAL),
            *(COUNTS, SubtitleFile.form != Form.FORCED, SubtitleFile.check_state == CheckState.DONE),
            *(is_of_one_video(), ~was_changed, *where),
        )
        .order_by(MediaFile.id, SubtitleFile.id)
    ).all()
    if not rows:
        return []
    files = {row[0] for row in rows}
    own, alone, left_alone = _saved_by_submon(db, files), _alone(db, files), undone(db, files)
    return [
        Beside(file, language, subtitle, check)
        for file, language, subtitle, raw_path, its_language, check in rows
        if its_language is not None
        and base_of(its_language) == language
        and alone.get((file, language)) == {subtitle}
        and (file, os.fsdecode(raw_path)) not in own
        and (file, language) not in left_alone
    ]


def _alone(db: Session, files: Collection[int]) -> dict[tuple[int, str], set[int]]:
    found: dict[tuple[int, str], set[int]] = {}
    rows = db.execute(
        select(SubtitleVideo.media_file_id, SubtitleFile.language, SubtitleFile.id)
        .join(SubtitleFile, SubtitleFile.id == SubtitleVideo.subtitle_file_id)
        .where(
            *(among(SubtitleVideo.media_file_id, files), COUNTS),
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
            among(Download.media_file_id, files),
            Download.file_version == MediaFile.version,
            Download.state.in_((DownloadState.SAVED, DownloadState.UNDONE)),
        )
    )
    return {(file, path) for file, path in rows}
