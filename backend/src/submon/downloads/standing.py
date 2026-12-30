"""The standing batches of a library folder: when a gap without a good result is tried again.

Its gaps stay `waiting` with a later `retry_at`. The owner is asked beside that, so that a sure result can
still take the question back.
"""

import os
from collections.abc import Collection
from datetime import UTC, datetime, timedelta
from pathlib import PurePosixPath
from typing import Any

from sqlalchemy import ColumnElement, and_, func, or_, select, true, update
from sqlalchemy.orm import Session

from submon.db.engine import among
from submon.db.models import (
    Actor,
    Batch,
    BatchItem,
    CheckOfTiming,
    CheckState,
    Coverage,
    Download,
    DownloadState,
    Health,
    Identity,
    ItemState,
    MediaFile,
    ProbeState,
    Root,
    SubtitleFile,
    SubtitleVideo,
    TimingCheck,
)
from submon.names.tags import base_of
from submon.profiles.model import CoverageReason
from submon.worker.schedule import request_scan

IS_ON = Root.automatic_since.is_not(None), Root.allowed_place.is_not(None), Root.health == Health.OK
IS_ON_OLDER = (*IS_ON, Root.older_since.is_not(None))
IS_TAKEN_UP = MediaFile.automatic_version == MediaFile.version
IS_NOT_TAKEN_UP = MediaFile.automatic_version.is_distinct_from(MediaFile.version)
CAME_SINCE = func.coalesce(MediaFile.version_changed_at > Root.automatic_since, False)
"""Since the owner switched on that SubMon gets subtitles for new videos."""

ASKS_AFTER = timedelta(days=1)
"""Until then up to MOST_SUBTITLES are fetched for a gap, and after that one for each try."""
_AT_FIRST = tuple(timedelta(hours=hours) for hours in (1, 3, 8))
_DAILY_UNTIL = timedelta(days=14)
_WEEKLY_UNTIL = timedelta(days=90)
_OLDER_AT_FIRST, _OLDER_LATER = timedelta(days=30), timedelta(days=90)


def next_try(first: datetime, tries: int, now: datetime, *, older: bool = False) -> datetime | None:
    """After so many tries without a good result. None: no more. What nobody made for an older video in years
    will not be there tomorrow."""
    if older:
        return now + (_OLDER_AT_FIRST if tries <= 1 else _OLDER_LATER)
    age = now - first
    if tries <= len(_AT_FIRST):
        return now + _AT_FIRST[tries - 1]
    if age < _DAILY_UNTIL:
        return now + timedelta(days=1)
    return now + timedelta(days=7) if age < _WEEKLY_UNTIL else None


def is_standing(db: Session, item: BatchItem) -> bool:
    return db.get_one(Batch, item.batch_id).root_id is not None


def is_read() -> ColumnElement[bool]:
    """The server, the tracks and the texts beside it have said what they can."""
    unread = select(SubtitleVideo.id).where(
        SubtitleVideo.media_file_id == MediaFile.id,
        SubtitleVideo.subtitle_file_id == SubtitleFile.id,
        SubtitleFile.missing_since.is_(None),
        SubtitleFile.check_state == CheckState.PENDING,
    )
    waits_for_server = select(Coverage.id).where(
        Coverage.media_file_id == MediaFile.id, Coverage.reason == CoverageReason.SERVER_WAITING
    )
    return and_(
        MediaFile.identity == Identity.KNOWN,
        MediaFile.probe_state != ProbeState.PENDING,
        ~MediaFile.coverage_stale,
        ~unread.correlate(MediaFile).exists(),
        ~waits_for_server.correlate(MediaFile).exists(),
    )


def standing_batch(db: Session, root_id: int, *, older: bool = False) -> Batch:
    its = select(Batch).where(Batch.root_id == root_id, Batch.is_older.is_(older))
    batch = db.scalars(its).first()
    if batch is None:
        batch = Batch(root_id=root_id, is_older=older, titles=0, asked_at=datetime.now(UTC))
        db.add(batch)
        db.flush()
    return batch


def add_gap(db: Session, batch: Batch, file: MediaFile, language: str, replaces: int | None = None) -> None:
    """Begins it anew when it was there already."""
    same = select(BatchItem).where(
        BatchItem.batch_id == batch.id,
        BatchItem.media_file_id == file.id,
        BatchItem.language == language,
    )
    item = db.scalars(same).first()
    if item is None:
        item = BatchItem(batch_id=batch.id, media_file_id=file.id, language=language)
        db.add(item)
    item.state, item.tries, item.file_version = ItemState.WAITING, 0, file.version
    item.error_code = item.retry_at = item.first_try = item.download_id = None
    item.replaces_id = replaces
    db.flush()


def has_row(*, older: bool) -> ColumnElement[bool]:
    """Whether a standing batch has the gap of a `Coverage` for the same video."""
    its = (
        select(BatchItem.id)
        .join(Batch, Batch.id == BatchItem.batch_id)
        .where(
            *(Batch.root_id == MediaFile.root_id, Batch.is_older.is_(older)),
            *(BatchItem.media_file_id == MediaFile.id, BatchItem.language == Coverage.language),
            BatchItem.file_version == MediaFile.version,
            # One that was filled can be open again.
            BatchItem.state != ItemState.SKIPPED,
        )
    )
    return its.correlate(MediaFile, Coverage).exists()


def may_go_on(*, older: bool) -> tuple[ColumnElement[bool], ...]:
    """For a `BatchItem` of a standing batch, with its video and that one's folder."""
    is_wanted = IS_ON_OLDER if older else (*IS_ON, IS_TAKEN_UP)
    return *is_wanted, BatchItem.file_version == MediaFile.version


def is_older(db: Session, item: BatchItem) -> bool:
    return db.get_one(Batch, item.batch_id).is_older


def goes_on(db: Session, item: BatchItem) -> bool:
    """Whether SubMon may still act on its video by itself."""
    its = (
        select(BatchItem.id)
        .join(MediaFile, MediaFile.id == BatchItem.media_file_id)
        .join(Root, Root.id == MediaFile.root_id)
    )
    may = may_go_on(older=is_older(db, item))
    return db.scalar(its.where(BatchItem.id == item.id, *may)) is not None


def undone(db: Session, files: Collection[int] | None) -> set[tuple[int, str]]:
    """Of these videos, or all, as they are now, the languages in which the owner took something back. SubMon
    leaves them alone from then on."""

    def among_them(column: Any) -> ColumnElement[bool]:
        return true() if files is None else among(column, files)

    downloads = (
        select(Download.media_file_id, Download.language)
        .join(MediaFile, MediaFile.id == Download.media_file_id)
        .where(
            among_them(Download.media_file_id),
            *(Download.state == DownloadState.UNDONE, Download.file_version == MediaFile.version),
        )
    )
    corrections = (
        select(TimingCheck.media_file_id, SubtitleFile.language)
        .join(SubtitleFile, SubtitleFile.id == TimingCheck.subtitle_file_id)
        .join(MediaFile, MediaFile.id == TimingCheck.media_file_id)
        .where(
            among_them(TimingCheck.media_file_id),
            *(TimingCheck.state == CheckOfTiming.UNDONE, TimingCheck.file_version == MediaFile.version),
        )
    )
    rows = [*db.execute(downloads).all(), *db.execute(corrections).all()]
    return {(file, base_of(language)) for file, language in rows if language is not None}


def scan_beside(db: Session, file: MediaFile) -> None:
    """Its folder is not as the last scan saw it."""
    folder = PurePosixPath(os.fsdecode(file.raw_path)).parent
    request_scan(db, file.root_id, Actor.SCHEDULE, folders=[str(folder)])


def is_first_round(db: Session, item: BatchItem, now: datetime) -> bool:
    """Whether several subtitles may be tried for it, and the owner is not asked yet."""
    if is_older(db, item):
        return item.tries == 0
    return item.first_try is None or now - item.first_try < ASKS_AFTER


def rest(db: Session, item: BatchItem, code: str | None) -> None:
    """This try found nothing sure."""
    now = datetime.now(UTC)
    item.first_try = item.first_try or now
    item.tries += 1
    item.download_id, item.error_code = None, code
    item.retry_at = next_try(item.first_try, item.tries, now, older=is_older(db, item))
    item.state = ItemState.WAITING if item.retry_at else ItemState.NOTHING_FOUND
    db.flush()


def take_back_questions(db: Session) -> None:
    """Those about another video than there is now, or whose gap was filled in the meantime."""
    asking = (
        select(Download.id)
        .join(BatchItem, BatchItem.id == Download.batch_item_id)
        .join(Batch, Batch.id == BatchItem.batch_id)
        .join(MediaFile, MediaFile.id == Download.media_file_id)
        .outerjoin_from(BatchItem, _TAKEN, _TAKEN.c.id == BatchItem.download_id)
        .where(
            Batch.root_id.is_not(None),
            Download.state == DownloadState.ASKING,
            or_(
                MediaFile.version != Download.file_version,
                BatchItem.state == ItemState.SKIPPED,
                and_(BatchItem.state == ItemState.TAKEN, _TAKEN.c.state == DownloadState.SAVED),
            ),
        )
    )
    db.execute(
        update(Download)
        .where(Download.id.in_(asking))
        .values(
            state=DownloadState.REFUSED,
            error_code="another_tried",
            content=None,
            corrected=None,
            ended_at=datetime.now(UTC),
        )
        .execution_options(synchronize_session=False)
    )


_TAKEN = select(Download.id, Download.state).subquery("taken")
