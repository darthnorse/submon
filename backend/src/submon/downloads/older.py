"""Videos that were there before SubMon was to get subtitles by itself, where the owner wants those too.

They are gone through one by one, the newest first, and only while nothing else is to be done.
"""

import threading
from collections.abc import Collection
from datetime import UTC, datetime
from itertools import count
from time import monotonic
from typing import Any

from sqlalchemy import delete, exists, func, or_, select
from sqlalchemy.orm import Session, aliased, sessionmaker

from submon.db.engine import lock_writes
from submon.db.models import (
    Batch,
    BatchItem,
    Coverage,
    ItemState,
    MediaFile,
    MediaFileTitle,
    MediaTitle,
    Root,
)
from submon.downloads.gaps import IS_GAP, with_profile
from submon.downloads.standing import IS_ON_OLDER, add_gap, is_read, standing_batch, undone
from submon.kinds import MediaKind
from submon.worker.schedule import read_settings

MOST_WAITING = 100
"""Gaps that wait for a site at its limit. Else one that has none would lead through the whole library in a
day, with all of these searched for again every hour."""
_LOOK_AGAIN = 60.0
_AT_ONCE = 200

_CAN_BE_SEARCHED = (
    select(MediaFileTitle.id)
    .join(MediaTitle, MediaTitle.id == MediaFileTitle.title_id)
    .where(
        MediaFileTitle.media_file_id == MediaFile.id,
        or_(MediaTitle.kind == MediaKind.MOVIE, MediaFileTitle.episode_id.is_not(None)),
    )
    .exists()
)
IS_OLDER = (
    *(is_read(), _CAN_BE_SEARCHED, MediaFile.automatic_version.is_distinct_from(MediaFile.version)),
    or_(
        *(Root.automatic_since.is_(None), MediaFile.version_changed_at.is_(None)),
        MediaFile.version_changed_at <= Root.automatic_since,
    ),
)
"""Every video while the switch for new ones is off, as it would be one when that is switched on."""


class Older:
    """In the thread of the downloads, when that has nothing else to do."""

    def __init__(self, sessions: sessionmaker[Session], stopping: threading.Event) -> None:
        self._sessions = sessions
        self._stopping = stopping
        self._not_before = 0.0

    def step(self) -> bool:
        """Takes up one video. False when there is none, or another is not done yet."""
        if self._stopping.is_set() or monotonic() < self._not_before:
            return False
        with self._sessions() as db:
            if read_settings(db).paused or _has_enough(db):
                return False
            found = _next(db)
        if found is None:
            self._not_before = monotonic() + _LOOK_AGAIN
            return False
        with self._sessions.begin() as db:
            lock_writes(db)
            # The owner can have switched it off, or a scan seen another file.
            [*missing] = db.scalars(_untried(Coverage.language).where(MediaFile.id == found))
            left_alone = undone(db, [found])
            for language in missing:
                if (found, language) not in left_alone:
                    file = db.get_one(MediaFile, found)
                    add_gap(db, standing_batch(db, file.root_id, older=True), file, language)
        return True


def _has_enough(db: Session) -> bool:
    waits = (
        select(BatchItem.id)
        .join(Batch, Batch.id == BatchItem.batch_id)
        .join(Root, Root.id == Batch.root_id)
        .where(Batch.is_older, BatchItem.state == ItemState.WAITING, *IS_ON_OLDER)
    )
    untried = waits.where(BatchItem.retry_at.is_(None)).limit(1)
    at_limit = waits.where(BatchItem.error_code == "rate_limit").limit(MOST_WAITING)
    return db.scalar(untried) is not None or len(db.scalars(at_limit).all()) >= MOST_WAITING


def _next(db: Session) -> int | None:
    waiting, its = aliased(BatchItem), aliased(Batch)
    is_away = (
        select(waiting.id)
        .join(its, its.id == waiting.batch_id)
        .where(
            *(its.is_older, its.root_id == MediaFile.root_id, waiting.state == ItemState.WAITING),
            *(waiting.error_code == "folder_away", waiting.retry_at > datetime.now(UTC)),
        )
        .correlate(MediaFile)
        .exists()
    )
    newest = (
        _untried(MediaFile.id, Coverage.language)
        .where(~is_away)
        .order_by(MediaFile.mtime_ns.desc(), MediaFile.id.desc())
    )
    for skip in count(0, _AT_ONCE):
        rows = db.execute(newest.offset(skip).limit(_AT_ONCE)).all()
        left_alone = undone(db, {file for file, _ in rows})
        for file, language in rows:
            if (file, language) not in left_alone:
                return int(file)
        if len(rows) < _AT_ONCE:
            break
    return None


def _untried(*columns: Any) -> Any:
    """Gaps that no batch for older videos has for the same video."""
    has_row = (
        select(BatchItem.id)
        .join(Batch, Batch.id == BatchItem.batch_id)
        .where(
            *(Batch.root_id == MediaFile.root_id, Batch.is_older),
            *(BatchItem.media_file_id == MediaFile.id, BatchItem.language == Coverage.language),
            BatchItem.file_version == MediaFile.version,
            # One that was filled can be open again.
            BatchItem.state != ItemState.SKIPPED,
        )
        .correlate(MediaFile, Coverage)
        .exists()
    )
    return _gaps(*columns).where(*IS_ON_OLDER, ~has_row)


def lacking(db: Session, roots: Collection[int]) -> dict[int, int]:
    """For each library folder, how many older videos lack something."""
    counted = (
        _gaps(MediaFile.root_id, func.count(MediaFile.id.distinct()))
        .where(MediaFile.root_id.in_(roots))
        .group_by(MediaFile.root_id)
    )
    return dict.fromkeys(roots, 0) | dict(db.execute(counted).all())


def switch_on(db: Session, root: Root) -> None:
    if root.older_since is None:
        root.older_since = datetime.now(UTC)
        standing_batch(db, root.id, older=True)


def switch_off(db: Session, root: Root) -> None:
    """Keeps what was tried, so that it goes on from there when it is switched on again."""
    root.older_since = None
    its = Batch.root_id == root.id, Batch.is_older
    untried = BatchItem.state == ItemState.WAITING, BatchItem.first_try.is_(None)
    db.execute(delete(BatchItem).where(BatchItem.batch_id.in_(select(Batch.id).where(*its)), *untried))
    db.execute(delete(Batch).where(*its, ~exists().where(BatchItem.batch_id == Batch.id)))


def _gaps(*columns: Any) -> Any:
    return with_profile(select(*columns)).join(Root, Root.id == MediaFile.root_id).where(*IS_GAP, *IS_OLDER)
