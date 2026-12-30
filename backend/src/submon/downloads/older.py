"""Videos that were there before SubMon was to get subtitles by itself, where the owner wants those too.

They are gone through one by one, the newest first, and only while nothing else is to be done.
"""

import threading
from collections.abc import Collection
from datetime import UTC, datetime, timedelta
from itertools import count
from math import ceil
from pathlib import PurePath
from time import monotonic
from typing import Any

from sqlalchemy import and_, delete, exists, func, or_, select
from sqlalchemy.orm import Session, sessionmaker

from submon.db.engine import among, lock_writes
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
from submon.downloads.gaps import CAN_BE_SEARCHED, IS_GAP, with_profile
from submon.downloads.place import OF_THE_FOLDER, Place, open_place, place_of, require_video
from submon.downloads.run import Ended, Files
from submon.downloads.standing import (
    CAME_SINCE,
    IS_NOT_TAKEN_UP,
    IS_ON_OLDER,
    add_gap,
    has_row,
    is_read,
    standing_batch,
    undone,
)
from submon.worker.schedule import read_settings

MOST_WAITING = 100
"""Gaps that are searched for again soon, as they wait for a site or a folder. Without a limit, one free site
would lead through the whole library in a day, with all of these searched for again every hour."""
_SOON = timedelta(hours=2)
_LOOK_AGAIN = 60.0
_CLOSED_AGAIN = 600.0
_AT_ONCE = 200
_PACE_OF = 7
"""Days."""

IS_OLDER = (
    is_read(),
    select(MediaFileTitle.id)
    .join(MediaTitle, MediaTitle.id == MediaFileTitle.title_id)
    .where(MediaFileTitle.media_file_id == MediaFile.id, CAN_BE_SEARCHED)
    .exists(),
    or_(
        Root.automatic_since.is_(None),
        and_(IS_NOT_TAKEN_UP, ~CAME_SINCE),
    ),
)
"""Every video while the switch for new ones is off, as it would be one when that is switched on."""


class Older:
    """In the thread of the downloads, when that has nothing else to do."""

    def __init__(self, sessions: sessionmaker[Session], files: Files, stopping: threading.Event) -> None:
        self._sessions = sessions
        self._files = files
        self._stopping = stopping
        self._not_before = 0.0
        self._folders_not_before: dict[int, float] = {}
        """Library folders in which nothing can be saved."""

    def step(self) -> bool:
        """Takes up one video. False when there is none, or another is not done yet."""
        if self._stopping.is_set() or monotonic() < self._not_before:
            return False
        held = {root for root, until in self._folders_not_before.items() if until > monotonic()}
        with self._sessions() as db:
            if read_settings(db).paused or _has_enough(db):
                return False
            found = _next(db, besides=held)
            blocked = None if found is None else _blocked(db, found)
        if found is None:
            self._not_before = monotonic() + _LOOK_AGAIN
            return False
        if blocked and self._is_closed(blocked):
            self._folders_not_before[blocked.root_id] = monotonic() + _CLOSED_AGAIN
            return True
        with self._sessions.begin() as db:
            lock_writes(db)
            # The owner can have switched it off, or a scan seen another file.
            missing = db.scalars(_untried(Coverage.language).where(MediaFile.id == found)).all()
            left_alone = undone(db, [found])
            for language in missing:
                if (found, language) not in left_alone:
                    file = db.get_one(MediaFile, found)
                    add_gap(db, standing_batch(db, file.root_id, older=True), file, language)
        return True

    def _is_closed(self, place: Place) -> bool:
        """The whole library folder, and not only the one that this video is in."""
        try:
            require_video(self._sessions, place)
        except Ended as ended:
            if ended.code != "video_changed":
                return True
        anywhere = place.root_id, place.folder, place.allowed, PurePath("any.srt")
        return self._files.why_not_savable(*anywhere) is not None


def _has_enough(db: Session) -> bool:
    waits = (
        select(BatchItem.id)
        .join(Batch, Batch.id == BatchItem.batch_id)
        .join(Root, Root.id == Batch.root_id)
        .where(Batch.is_older, BatchItem.state == ItemState.WAITING, *IS_ON_OLDER)
    )
    if db.scalar(waits.where(BatchItem.retry_at.is_(None)).limit(1)) is not None:
        return True
    is_soon = or_(BatchItem.error_code == "rate_limit", BatchItem.retry_at < datetime.now(UTC) + _SOON)
    soon = db.scalars(waits.where(BatchItem.tries == 0, is_soon).limit(MOST_WAITING)).all()
    return len(soon) >= MOST_WAITING


def _blocked(db: Session, file_id: int) -> Place | None:
    """A video in the same library folder that waits because of that folder."""
    root = db.get_one(Root, db.get_one(MediaFile, file_id).root_id)
    waits = (
        select(MediaFile)
        .join(BatchItem, BatchItem.media_file_id == MediaFile.id)
        .join(Batch, Batch.id == BatchItem.batch_id)
        .where(
            *(Batch.is_older, Batch.root_id == root.id, BatchItem.state == ItemState.WAITING),
            BatchItem.error_code.in_(OF_THE_FOLDER),
        )
        .limit(1)
    )
    file = db.scalars(waits).first()
    return place_of(root, file, open_place(root)) if file else None


def _next(db: Session, *, besides: Collection[int]) -> int | None:
    newest = (
        _untried(MediaFile.id, Coverage.language)
        .where(MediaFile.root_id.not_in(besides))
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
    return _gaps(*columns).where(*IS_ON_OLDER, ~has_row(older=True))


def left(db: Session, roots: Collection[int]) -> dict[int, int]:
    """For each of these library folders in which SubMon goes on, how many gaps were not taken up yet."""
    going_on = db.scalars(select(Root.id).where(Root.id.in_(roots), *IS_ON_OLDER)).all()
    if not going_on:
        return {}
    gaps = _untried().where(MediaFile.root_id.in_(going_on))
    counted = gaps.add_columns(MediaFile.root_id, func.count()).group_by(MediaFile.root_id)
    numbers = dict.fromkeys(going_on, 0) | dict(db.execute(counted).all())
    if left_alone := undone(db, None):
        files = among(MediaFile.id, {file for file, _ in left_alone})
        its = gaps.add_columns(MediaFile.root_id, MediaFile.id, Coverage.language).where(files)
        for root, file, language in db.execute(its).all():
            numbers[root] -= (file, language) in left_alone
    return numbers


def days_left(db: Session, batch: Batch, root: Root, left: int, now: datetime) -> int | None:
    """At the pace of the last week. None while that is not known."""
    if root.older_since is None or left == 0:
        return None
    days = min((now - root.older_since) / timedelta(days=1), _PACE_OF)
    if days < 1:
        return None
    settled = db.scalar(
        select(func.count(BatchItem.id)).where(
            BatchItem.batch_id == batch.id,
            BatchItem.first_try >= now - timedelta(days=days),
            or_(BatchItem.state != ItemState.WAITING, BatchItem.tries > 0),
        )
    )
    return ceil(left * days / settled) if settled else None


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
