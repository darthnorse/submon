"""Subtitles that only the media server has: whether one is right for a video that lacks its language."""

import logging
import os
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic

from sqlalchemy import or_, select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from submon.db.engine import lock_writes
from submon.db.models import (
    Coverage,
    Health,
    MediaFile,
    MediaServer,
    Root,
    ServerSubtitle,
    SubtitleFile,
    SubtitleVideo,
)
from submon.downloads import run
from submon.downloads.checks import read_beside
from submon.downloads.place import Place, compare_timing, log_error, place_of, require_video, write_surely
from submon.downloads.run import Ended, Heard
from submon.kinds import Form, OnServer
from submon.language import LanguageResult, decode
from submon.library.connection import open_stored
from submon.library.languages import is_picture, resolve_language
from submon.library.server_subtitles import stated_language
from submon.library.sidecars import mark_stale
from submon.library.walk import Seen
from submon.process import Cancelled
from submon.profiles.model import CoverageReason
from submon.servers.base import ServerError
from submon.sync.service import SyncResult, Verdict
from submon.worker.checkers import CheckerFailed
from submon.worker.schedule import read_settings

_log = logging.getLogger(__name__)

_SERVER_AGAIN = 300.0
_VIDEO_AGAIN = 600.0
"""Seconds. A scan notices meanwhile that the video or its folder is no longer what it was."""


@dataclass(frozen=True)
class _Task:
    id: int
    ref: str
    file_id: int
    version: int
    stated: str | None
    place: Place


class ServerSubtitles:
    """Judges those that decide whether a language is missing, and no others: each needs a pass over the
    video. In the thread of the downloads, as no two videos are to be read at once."""

    def __init__(
        self,
        sessions: sessionmaker[Session],
        detect: Callable[[bytes], LanguageResult],
        stopping: threading.Event,
        *,
        interrupt: threading.Event,
        on_change: Callable[[], None],
    ) -> None:
        """`interrupt` is set when the owner asks for something, which comes first."""
        self._sessions = sessions
        self._detect = detect
        self._stopping = stopping
        self._interrupt = interrupt
        self._on_change = on_change
        self._no_server_before = 0.0
        self._held: dict[int, float] = {}
        self._heard: tuple[Seen, Heard] | None = None
        """Of the last video, as it may have several."""

    def step(self) -> bool:
        """Judges one. False when there is none."""
        now = monotonic()
        self._held = {id: until for id, until in self._held.items() if until > now}
        if self._stopping.is_set() or now < self._no_server_before:
            return False
        with self._sessions() as db:
            task = None if read_settings(db).paused else self._next(db)
        if task is None:
            return False
        try:
            self._judge(task)
        except Cancelled:
            return not self._stopping.is_set()
        except ServerError as error:
            _log.warning("A subtitle of the media server is judged later: %s", error)
            self._no_server_before = monotonic() + _SERVER_AGAIN
        except Ended:
            self._held[task.id] = monotonic() + _VIDEO_AGAIN
        except OperationalError, CheckerFailed:
            raise
        except Exception as error:
            log_error(f"Judging subtitle {task.id} of the media server failed", error)
            self._store(task, OnServer.UNREADABLE, task.stated)
        return True

    def forget_heard(self) -> None:
        self._heard = None

    def _next(self, db: Session) -> _Task | None:
        waits = or_(
            ServerSubtitle.state == OnServer.WAITING,
            ServerSubtitle.file_version.is_distinct_from(MediaFile.version),
        )
        fits = or_(
            ServerSubtitle.language.is_(None),
            ServerSubtitle.language == Coverage.language,
            ServerSubtitle.language.startswith(Coverage.language.concat("-")),
        )
        found = db.execute(
            select(ServerSubtitle, MediaFile, Root)
            .join(MediaFile, MediaFile.id == ServerSubtitle.media_file_id)
            .join(Root, Root.id == MediaFile.root_id)
            .join(Coverage, Coverage.media_file_id == MediaFile.id)
            .where(
                *(waits, fits, Coverage.reason == CoverageReason.SERVER_WAITING),
                *(ServerSubtitle.form != Form.FORCED, ServerSubtitle.id.not_in(self._held)),
                *(MediaFile.missing_since.is_(None), ~MediaFile.coverage_stale, Root.health == Health.OK),
            )
            .order_by(MediaFile.mtime_ns.desc(), MediaFile.id, ServerSubtitle.id)
            .limit(1)
        ).first()
        if found is None:
            return None
        held, file, root = found
        # Nothing is written, so it need not be allowed.
        place = place_of(root, file, os.fsencode(Path(os.fsdecode(root.raw_path)).resolve()))
        return _Task(held.id, held.ref, file.id, file.version, stated_language(held), place)

    def _judge(self, task: _Task) -> None:
        require_video(self._sessions, task.place)
        content = self._fetch(task.ref)
        try:
            ending = run.read_subtitle(content).kind
        except Ended:
            self._store(task, OnServer.UNREADABLE, task.stated)
            return
        if self._is_beside(task.file_id, content):
            self._store(task, OnServer.BESIDE, task.stated)
            return
        language = resolve_language(task.stated, self._detect(content)).language
        if language is None:
            self._store(task, OnServer.WRONG_LANGUAGE, task.stated)
            return
        if self._heard is None or self._heard[0] != task.place.seen:
            self._heard = task.place.seen, {}
        result = compare_timing(
            *(self._sessions, task.place, content, ending),
            cancel=self._interrupt,
            heard=self._heard[1],
        )
        self._store(task, _of_timing(result), language)

    def _fetch(self, ref: str) -> bytes:
        """Empty when this one cannot be read. Raises ServerError when the server cannot be asked."""
        with self._sessions() as db:
            row = db.scalars(select(MediaServer).order_by(MediaServer.id).limit(1)).one()
        server = open_stored(self._sessions, row)
        try:
            return server.subtitle(ref)
        except ServerError as error:
            if error.code != "bad_answer":
                raise
            return b""

    def _is_beside(self, file_id: int, content: bytes) -> bool:
        with self._sessions() as db:
            beside = db.execute(
                select(SubtitleFile, Root)
                .join(SubtitleVideo, SubtitleVideo.subtitle_file_id == SubtitleFile.id)
                .join(Root, Root.id == SubtitleFile.root_id)
                .where(SubtitleVideo.media_file_id == file_id, SubtitleFile.missing_since.is_(None))
            ).all()
        lines = _lines(content)
        for subtitle, root in beside:
            if is_picture(Path(subtitle.path)):
                continue
            try:
                if _lines(read_beside(root, subtitle)) == lines:
                    return True
            except Ended:
                continue
        return False

    def _store(self, task: _Task, state: OnServer, language: str | None) -> None:
        def write(db: Session) -> None:
            lock_writes(db)
            same = ServerSubtitle.id == task.id, ServerSubtitle.ref == task.ref
            values = {
                "state": state,
                "language": language,
                "file_version": task.version,
                "judged_at": datetime.now(UTC),
            }
            if db.scalar(update(ServerSubtitle).where(*same).values(values).returning(ServerSubtitle.id)):
                mark_stale(db, [task.file_id])

        write_surely(self._sessions, self._stopping, write)
        self._on_change()


def _of_timing(result: SyncResult) -> OnServer:
    if result.verdict is Verdict.ALREADY_SYNCED:
        return OnServer.RIGHT
    is_off = result.verdict is Verdict.CORRECTED or result.suggestion is not None
    return OnServer.WRONG_TIMING if is_off else OnServer.UNCONFIRMED


def _lines(content: bytes) -> list[str]:
    """Plex gives a text in another encoding than the file has, and with other line ends."""
    return [line for each in (decode(content) or "").splitlines() if (line := each.strip())]
