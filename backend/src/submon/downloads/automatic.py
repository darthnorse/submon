"""New videos of the library folders where the owner switched it on: what they lack goes into the standing
batch of their folder."""

import logging
import threading
from datetime import UTC, datetime, timedelta
from pathlib import PurePosixPath
from time import monotonic

from sqlalchemy import ColumnElement, and_, exists, func, or_, select
from sqlalchemy.orm import Session, sessionmaker

from submon.db.engine import lock_writes
from submon.db.models import (
    Actor,
    Batch,
    BatchItem,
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
)
from submon.downloads.beside import to_compare, to_correct, to_replace
from submon.downloads.checks import CheckRefused, Checks
from submon.downloads.gaps import IS_GAP, with_profile
from submon.downloads.place import Place, open_place, place_of, require_video
from submon.downloads.run import Ended
from submon.names.tags import base_of
from submon.profiles.model import CoverageReason
from submon.worker.schedule import read_settings, request_scan

_log = logging.getLogger(__name__)

SETTLES = timedelta(minutes=15)
"""A file that did not change for so long is complete."""
MOST_AT_ONCE = 100
"""New videos in a folder, until the owner is asked."""
_LOOK_AGAIN = 60.0
_AWAY_AGAIN = 600.0

_IS_NEW = (
    MediaFile.missing_since.is_(None),
    MediaFile.version_changed_at > Root.automatic_since,
    MediaFile.automatic_version.is_distinct_from(MediaFile.version),
    # These may never become ready, and must not lead to the question whether there are too many.
    MediaFile.identity != Identity.UNKNOWN,
    MediaFile.probe_state != ProbeState.FAILED,
)


class Automatic:
    """In the thread of the downloads, after all that the owner asked for."""

    def __init__(self, sessions: sessionmaker[Session], checks: Checks, stopping: threading.Event) -> None:
        self._sessions = sessions
        self._checks = checks
        self._stopping = stopping
        self._not_before: dict[int, float] = {}
        """Videos that were not as a scan saw them."""
        self._subtitles_not_before: dict[int, float] = {}
        self._corrections_not_before: dict[int, float] = {}

    def step(self) -> bool:
        """Takes up one new video, or all gaps of those that were. False when there is nothing to do."""
        if self._stopping.is_set():
            return False
        for held in (self._not_before, self._subtitles_not_before, self._corrections_not_before):
            for id in [id for id, until in held.items() if until <= monotonic()]:
                del held[id]
        with self._sessions() as db:
            if read_settings(db).paused:
                return False
            is_open = Root.automatic_since.is_not(None), Root.allowed_place.is_not(None)
            roots = db.scalars(select(Root).where(*is_open, Root.health == Health.OK)).all()
            found = [each for root in roots if (each := self._next(db, root))]
        for place, file_id, version in found:
            self._take_up(place, file_id, version)
        return bool(found) or self._judge_beside() or self._add_gaps()

    def _judge_beside(self) -> bool:
        """Compares one subtitle that is there with its video, or corrects one."""
        with self._sessions() as db:
            check = to_correct(db, skip=self._corrections_not_before)
        if check is not None:
            # Also after it worked, as a scan may not have seen that yet.
            self._corrections_not_before[check] = monotonic() + _AWAY_AGAIN
            try:
                self._checks.correct(check)
            except CheckRefused as refused:
                _log.info("Check %d leads to no correction now: %s", check, refused.code)
            return True
        with self._sessions() as db:
            beside = to_compare(db, skip=self._subtitles_not_before)
        if beside is not None:
            self._subtitles_not_before[beside.subtitle_id] = monotonic() + _AWAY_AGAIN
            try:
                self._checks.request(beside.media_file_id, beside.subtitle_id, automatic=True)
            except CheckRefused:
                return True
        return self._checks.step(automatic=True) or beside is not None

    def _next(self, db: Session, root: Root) -> tuple[Place, int, int] | None:
        if too_many(db, root):
            return None
        ready = (
            select(MediaFile)
            .join(Root, Root.id == MediaFile.root_id)
            .where(
                *(MediaFile.root_id == root.id, *_IS_NEW, _is_read()),
                MediaFile.version_changed_at <= datetime.now(UTC) - SETTLES,
                MediaFile.id.not_in(self._not_before),
            )
            .order_by(MediaFile.version_changed_at, MediaFile.id)
            .limit(1)
        )
        file = db.scalars(ready).first()
        return (place_of(root, file, open_place(root)), file.id, file.version) if file else None

    def _take_up(self, place: Place, file_id: int, version: int) -> None:
        try:
            require_video(self._sessions, place)
        except Ended as ended:
            is_changed = ended.code == "video_changed"
            self._not_before[file_id] = monotonic() + (_LOOK_AGAIN if is_changed else _AWAY_AGAIN)
            if is_changed:
                with self._sessions.begin() as db:
                    scan_beside(db, place.root_id, place.video)
            return
        with self._sessions.begin() as db:
            lock_writes(db)
            file = db.get(MediaFile, file_id)
            if file and file.version == version:
                file.automatic_version = version

    def _add_gaps(self) -> bool:
        """Also later ones, as when the profile wants more or a subtitle went away."""
        with self._sessions.begin() as db:
            if not _uncovered(db):
                return False
            lock_writes(db)
            missing = _uncovered(db)
            for file, language, replaces in missing:
                batch = _standing_batch(db, file.root_id)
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
            return bool(missing)


def waiting(db: Session, root_id: int) -> int:
    """New videos that SubMon did not take up yet, without those that the owner said yes to."""
    accepted = Root.automatic_accepted
    is_open = or_(accepted.is_(None), MediaFile.version_changed_at > accepted)
    new = (
        select(func.count(MediaFile.id))
        .join(Root, Root.id == MediaFile.root_id)
        .where(MediaFile.root_id == root_id, *_IS_NEW, is_open)
    )
    return db.scalar(new) or 0


def too_many(db: Session, root: Root) -> bool:
    return waiting(db, root.id) > MOST_AT_ONCE


def answer(db: Session, root: Root, *, get: bool) -> None:
    """What the owner says to very many new videos."""
    if get:
        root.automatic_accepted = datetime.now(UTC)
    else:
        root.automatic_since, root.automatic_accepted = datetime.now(UTC), None


def scan_beside(db: Session, root_id: int, video: PurePosixPath) -> None:
    """The video is not as the last scan saw it."""
    request_scan(db, root_id, Actor.SCHEDULE, folders=[str(video.parent)])


def _is_read() -> ColumnElement[bool]:
    """The server, the tracks and the texts beside it have said what they can."""
    unread = exists().where(
        SubtitleVideo.media_file_id == MediaFile.id,
        SubtitleVideo.subtitle_file_id == SubtitleFile.id,
        SubtitleFile.missing_since.is_(None),
        SubtitleFile.check_state == CheckState.PENDING,
    )
    on_server = exists().where(
        Coverage.media_file_id == MediaFile.id, Coverage.reason == CoverageReason.SERVER_WAITING
    )
    return and_(
        MediaFile.identity == Identity.KNOWN,
        MediaFile.probe_state != ProbeState.PENDING,
        ~MediaFile.coverage_stale,
        ~unread,
        ~on_server,
    )


def _uncovered(db: Session) -> list[tuple[MediaFile, str, int | None]]:
    """Gaps of videos that were taken up and that no standing batch has for the same video. Also a language
    whose only subtitle is to be replaced, with that."""
    beside = [
        (file, each.language, each.subtitle_id)
        for each in to_replace(db)
        if (file := db.get(MediaFile, each.media_file_id)) and not _has_item(db, file, each.language)
    ]
    its = (
        select(BatchItem.id)
        .join(Batch, Batch.id == BatchItem.batch_id)
        .where(
            Batch.root_id == MediaFile.root_id,
            BatchItem.media_file_id == MediaFile.id,
            BatchItem.language == Coverage.language,
            BatchItem.file_version == MediaFile.version,
            # One that was filled can be open again.
            BatchItem.state != ItemState.SKIPPED,
        )
    )
    rows = db.execute(
        with_profile(select(MediaFile, Coverage.language))
        .join(Root, Root.id == MediaFile.root_id)
        .where(
            *IS_GAP,
            *(Root.automatic_since.is_not(None), Root.allowed_place.is_not(None), Root.health == Health.OK),
            *(MediaFile.automatic_version == MediaFile.version, ~MediaFile.coverage_stale),
            ~its.exists(),
        )
        .order_by(MediaFile.id)
    ).all()
    undone = {
        (id, base_of(language))
        for id, language in db.execute(
            select(Download.media_file_id, Download.language)
            .join(MediaFile, MediaFile.id == Download.media_file_id)
            .where(Download.state == DownloadState.UNDONE, Download.file_version == MediaFile.version)
        )
    }
    missing = [(file, language, None) for file, language in rows if (file.id, language) not in undone]
    return [*missing, *beside]


def _has_item(db: Session, file: MediaFile, language: str) -> bool:
    its = (
        select(BatchItem.id)
        .join(Batch, Batch.id == BatchItem.batch_id)
        .where(
            Batch.root_id == file.root_id,
            *(BatchItem.media_file_id == file.id, BatchItem.language == language),
            *(BatchItem.file_version == file.version, BatchItem.state != ItemState.SKIPPED),
        )
    )
    return db.scalar(its) is not None


def _standing_batch(db: Session, root_id: int) -> Batch:
    batch = db.scalars(select(Batch).where(Batch.root_id == root_id)).first()
    if batch is None:
        batch = Batch(root_id=root_id, titles=0, asked_at=datetime.now(UTC))
        db.add(batch)
        db.flush()
    return batch
