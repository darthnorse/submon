"""Subtitles that only the media server has: whether one is right for a video that lacks its language."""

import hashlib
import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from time import monotonic

from sqlalchemy import select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from submon.db.engine import lock_writes
from submon.db.models import (
    Coverage,
    Health,
    MediaFile,
    Root,
    ServerSubtitle,
    SubtitleFile,
    SubtitleVideo,
)
from submon.downloads import run
from submon.downloads.checks import read_beside
from submon.downloads.place import (
    Place,
    compare_timing,
    log_error,
    place_to_read,
    require_video,
    write_surely,
)
from submon.downloads.run import Ended, Heard
from submon.kinds import OnServer
from submon.language import LanguageResult, decode
from submon.library.connection import open_stored, the_server
from submon.library.languages import is_picture, resolve_language
from submon.library.server_subtitles import described
from submon.library.sidecars import mark_stale
from submon.names.tags import stated_language
from submon.process import Cancelled
from submon.profiles.coverage import awaited
from submon.profiles.model import CoverageReason
from submon.servers.base import ServerError
from submon.servers.http import Garbled
from submon.sync.service import SyncResult, Verdict
from submon.worker.checkers import CheckerFailed
from submon.worker.schedule import read_settings

_log = logging.getLogger(__name__)

_SERVER_AGAIN = 300.0
_ITEM_AGAIN = 3600.0
_VIDEO_AGAIN = 600.0
"""Seconds. A scan notices meanwhile that the video or its folder is no longer what it was."""
_LOOK_AGAIN = timedelta(days=7)


@dataclass(frozen=True)
class _Video:
    id: int
    version: int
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
        self._failed: set[int] = set()
        """Those that the server failed to give when it was last asked for them."""

    def step(self) -> bool:
        """Judges those of one video, or sees whether one that was judged long ago is still the same. False
        when there is nothing to do."""
        now = monotonic()
        self._held = {id: until for id, until in self._held.items() if until > now}
        if self._stopping.is_set() or now < self._no_server_before:
            return False
        with self._sessions() as db:
            if read_settings(db).paused:
                return False
            video = self._next_video(db)
            old = None if video else self._judged_long_ago(db)
        if old:
            self._attempt(old, old.file_version, partial(self._look_again, old))
        elif video:
            heard: Heard = {}
            while held := self._next_of(video):
                if not self._attempt(held, video.version, partial(self._judge, video, held, heard)):
                    break
        else:
            return False
        return not self._stopping.is_set()

    def _attempt(self, held: ServerSubtitle, version: int | None, act: Callable[[], None]) -> bool:
        """Whether the next one can follow."""
        try:
            act()
        except Cancelled:
            return False
        except ServerError as error:
            _log.warning("A subtitle of the media server is judged later: %s", error)
            self._no_server_before = monotonic() + _SERVER_AGAIN
            return False
        except Ended:
            self._held[held.id] = monotonic() + _VIDEO_AGAIN
        except OperationalError, CheckerFailed:
            raise
        except Exception as error:
            log_error(f"Judging subtitle {held.id} of the media server failed", error)
            self._store(held, version, OnServer.UNREADABLE, _stated(held))
        return True

    def _next_video(self, db: Session) -> _Video | None:
        waits = select(Coverage.id).where(
            Coverage.media_file_id == MediaFile.id, Coverage.reason == CoverageReason.SERVER_WAITING
        )
        found = db.execute(
            select(MediaFile, Root)
            .join(Root, Root.id == MediaFile.root_id)
            .where(waits.exists(), MediaFile.missing_since.is_(None), ~MediaFile.coverage_stale)
            .where(Root.health == Health.OK)
            .order_by(MediaFile.mtime_ns.desc(), MediaFile.id)
            .execution_options(yield_per=100)
        )
        for file, root in found:
            if self._ready(db, file):
                return _Video(file.id, file.version, place_to_read(root, file))
        return None

    def _next_of(self, video: _Video) -> ServerSubtitle | None:
        with self._sessions() as db:
            file = db.get(MediaFile, video.id)
            ready = self._ready(db, file) if file and not read_settings(db).paused else None
            return db.get(ServerSubtitle, min(ready)) if ready else None

    def _ready(self, db: Session, file: MediaFile) -> set[int]:
        return awaited(db, file) - self._held.keys()

    def _judged_long_ago(self, db: Session) -> ServerSubtitle | None:
        return db.scalars(
            select(ServerSubtitle)
            .join(MediaFile, MediaFile.id == ServerSubtitle.media_file_id)
            .where(
                # Also those whose text is in a language that nothing needs: another can be in one that is.
                *(ServerSubtitle.sha256.is_not(None), MediaFile.missing_since.is_(None)),
                ServerSubtitle.judged_at < datetime.now(UTC) - _LOOK_AGAIN,
                ServerSubtitle.id.not_in(self._held),
            )
            .order_by(ServerSubtitle.judged_at)
            .limit(1)
        ).first()

    def _judge(self, video: _Video, held: ServerSubtitle, heard: Heard) -> None:
        require_video(self._sessions, video.place)
        content = self._fetch(held)
        store = partial(self._store, held, video.version, sha256=_digest(content))
        stated = _stated(held)
        try:
            ending = run.read_subtitle(content).kind
        except Ended:
            store(OnServer.UNREADABLE, stated)
            return
        if not held.apart and self._is_beside(video.id, content):
            store(OnServer.BESIDE, stated)
            return
        language = resolve_language(stated, self._detect(content)).language
        if language is None:
            store(OnServer.WRONG_LANGUAGE, stated)
        elif language != held.language:
            # Perhaps none that the video lacks, which spares a pass over it.
            store(OnServer.WAITING, language)
        else:
            result = compare_timing(
                *(self._sessions, video.place, content, ending), cancel=self._interrupt, heard=heard
            )
            store(_of_timing(result), language)

    def _look_again(self, held: ServerSubtitle) -> None:
        if _digest(self._fetch(held)) != held.sha256:
            self._store(held, None, OnServer.WAITING, _stated(held))
            return

        def write(db: Session) -> None:
            lock_writes(db)
            # Nothing else, as a scan can have opened the question again meanwhile.
            seen = update(ServerSubtitle).where(ServerSubtitle.id == held.id)
            db.execute(seen.values(judged_at=datetime.now(UTC)))

        write_surely(self._sessions, self._stopping, write)

    def _fetch(self, held: ServerSubtitle) -> bytes:
        """Empty when this one cannot be read. Raises ServerError when it is to be asked for later."""
        with self._sessions() as db:
            row = the_server(db)
        if row is None:
            raise ServerError("unreachable", "There is no media server.")
        server = open_stored(self._sessions, row)
        try:
            content = server.subtitle(held.ref)
        except ServerError as error:
            is_certain = error.code == "bad_answer" and not isinstance(error, Garbled)
            if not is_certain and held.id not in self._failed:
                # It did answer just before, so this can be about the one subtitle.
                self._failed.add(held.id)
                self._held[held.id] = monotonic() + _ITEM_AGAIN
                raise
            content = b""
        self._failed.discard(held.id)
        return content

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

    def _store(
        self,
        held: ServerSubtitle,
        version: int | None,
        state: OnServer,
        language: str | None,
        *,
        sha256: str | None = None,
    ) -> None:
        """Not when the server says something else of it since."""

        def write(db: Session) -> None:
            lock_writes(db)
            same = [
                getattr(ServerSubtitle, name).is_not_distinct_from(value)
                for name, value in described(held).items()
            ]
            values = {
                "state": state,
                "language": language,
                "file_version": version,
                "sha256": sha256,
                "judged_at": datetime.now(UTC),
            }
            stored = update(ServerSubtitle).where(ServerSubtitle.id == held.id, *same).values(values)
            if db.scalar(stored.returning(ServerSubtitle.id)):
                mark_stale(db, [held.media_file_id])

        write_surely(self._sessions, self._stopping, write)
        self._on_change()


def _stated(held: ServerSubtitle) -> str | None:
    return stated_language(held.tag, held.title)


def _digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _of_timing(result: SyncResult) -> OnServer:
    if result.verdict is Verdict.ALREADY_SYNCED:
        return OnServer.RIGHT
    is_off = result.verdict is Verdict.CORRECTED or result.suggestion is not None
    return OnServer.WRONG_TIMING if is_off else OnServer.UNCONFIRMED


def _lines(content: bytes) -> list[str]:
    """Plex gives a text in another encoding than the file has, and with other line ends."""
    return [line for each in (decode(content) or "").splitlines() if (line := each.strip())]
