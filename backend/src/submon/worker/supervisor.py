import logging
import threading
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from time import monotonic
from typing import Protocol

from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from submon.config import Config
from submon.db.engine import lock_writes
from submon.db.models import (
    ACTIVE_SCANS,
    Actor,
    Coverage,
    Event,
    Health,
    Identity,
    MediaFile,
    MediaServer,
    Root,
    Scan,
    ScanState,
    SubtitleFile,
)
from submon.downloads.accounts import growing_pause
from submon.language import LanguageResult
from submon.library.artwork import refresh_artwork
from submon.library.catalog import read_catalog
from submon.library.connection import open_stored, the_server
from submon.library.languages import (
    CheckTask,
    count_checks,
    pending_checks,
    save_check,
)
from submon.library.newest import folders_to_scan
from submon.library.roots import check_health, health_of, known_files
from submon.library.scan import RootBusy, run_scan
from submon.library.tracks import ProbeTask, Reading, count_probes, pending_probes, read_tracks, save_probe
from submon.library.walk import NotAsSeen
from submon.media import MediaError, probe
from submon.process import Cancelled
from submon.profiles.coverage import forget_unused_facts, record_day, refresh
from submon.profiles.model import CoverageReason
from submon.servers.base import Library, Newest, ServerError, must_be
from submon.servers.base import MediaServer as MediaServerClient
from submon.worker.checkers import CheckerFailed, Checkers
from submon.worker.schedule import end_scan, next_scan, queue_due, read_settings, request_scan

_log = logging.getLogger(__name__)

_BATCH = 100
_SAVE_EVERY = 1.0
_IDLE_WAIT = 30.0
_AFTER_ERROR = 10.0
"""Seconds before anything is tried again that failed for a reason other than its file."""
_ROOT_LOOK_EVERY = 60.0
_SERVER_EVERY = timedelta(minutes=10)
_NEWEST_EVERY = timedelta(minutes=5)
_LOOK_AGAIN, _LOOK_SELDOM = timedelta(hours=1), timedelta(days=1)
"""For a video that the server lists and that a scan of its folder did not find like that. The pause grows, as
a server can go on for weeks to list a file that was replaced."""
_AWAY_EVERY = timedelta(minutes=1)
_SCAN_AWAY_AGAIN = timedelta(hours=1)
"""For a disk that comes and goes, so that it is not scanned without end."""
_PICTURES_AT_LEAST = 10.0
"""Seconds for pictures after each reading, so that they are finished however often one is due."""
_CHECKERS_STAY = timedelta(seconds=30)
"""Subtitles come in one by one during a scan, and a process takes seconds to start."""
_BETWEEN_BATCHES = 0.05
"""Seconds in which others can write. SQLite tries for them only every 0.1 s, so they would wait for all."""
_RECORD_EVERY = timedelta(minutes=5)
_EVENTS_STAY = timedelta(days=365)
_RECENT = timedelta(hours=24)
"""How long the media server gets to notice a new file. Jellyfin looks by itself every 12 hours."""


class Downloads(Protocol):
    """The thread that fetches and saves subtitles, which ends together with the worker's own."""

    def start(self) -> None: ...

    def stop(self, timeout: float) -> None: ...


type _Problem = tuple[str, str]
"""As it is stored: `problem` and `problem_code`."""


@dataclass(frozen=True)
class Progress:
    """What is left to do. Files that cannot be tried before the next scan are not counted."""

    scans: int
    """Queued or running."""
    waiting: int
    """Videos the media server was not yet asked about, or did not answer for."""
    probes: int
    checks: int
    evaluations: int
    on_server: int
    """Videos for which subtitles of the media server are to be judged."""


class Worker:
    """Keeps the library up to date in the background: scans, titles, tracks and languages.

    All it needs to continue after a stop or a crash is in the database.
    """

    def __init__(
        self,
        sessions: sessionmaker[Session],
        config: Config,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        on_healthy: Callable[[int], None] = lambda root_id: None,
        downloads: Downloads | None = None,
    ) -> None:
        self._sessions = sessions
        self._downloads = downloads
        self._on_healthy = on_healthy
        self._artwork = config.artwork
        self._clock = clock
        self._stopping = threading.Event()
        self._wake = threading.Event()
        # Threads of the standard library's pools would keep the process alive until they end.
        self._thread = threading.Thread(target=self._run, name="worker", daemon=True)
        self._checkers = Checkers(self._stopping)
        self._probes = _Lane(pending_probes, self._reading(self._probe), save_probe, MediaFile, self._wake)
        self._checks = _Lane(pending_checks, self._reading(self._check), save_check, SubtitleFile, self._wake)
        self._scan: _Job[None] | None = None
        self._scan_root = 0
        self._no_scan_before = 0.0
        self._paused = False
        self._server: _Job[None] | None = None
        self._server_due = False
        self._server_read = False
        """The lists are read now, or are about to be."""
        self._question_due = False
        """Whether to find out if a problem of the server is over."""
        self._asked_in_vain: _Problem | None = None
        """The problem of lists that failed although the question was answered: it then shows nothing."""
        self._server_asked: datetime | None = None
        self._in_pictures = False
        """The media server was read, and what is left of `_server` can be interrupted."""
        self._newest: _Job[None] | None = None
        self._newest_asked: datetime | None = None
        self._looked_for: dict[tuple[int, Newest], tuple[int, datetime]] = {}
        """How many times, and when last."""
        self._away: _Job[None] | None = None
        self._away_asked: datetime | None = None
        self._came_back: dict[int, datetime] = {}
        self._root_looks: dict[int, float] = {}
        self._saved = monotonic()
        self._checked = clock()
        self._refreshed = -_SAVE_EVERY
        self._unrecorded = True
        self._recorded: datetime | None = None

    def start(self) -> None:
        self._thread.start()
        if self._downloads:
            self._downloads.start()

    def stop(self, timeout: float = 20) -> None:
        """Ends FFprobe and the language processes, and waits for everything but the media server.

        A list that is being read from the server cannot be interrupted. It is not stored any more.
        """
        deadline = monotonic() + timeout
        self._stopping.set()
        self._wake.set()
        if self._downloads:
            self._downloads.stop(timeout)
        self._thread.join(max(0.0, deadline - monotonic()))
        if self._scan:
            self._scan.join(max(0.0, deadline - monotonic()))
        # The thread that does this too may still be waiting for the database.
        self._checkers.close_idle()

    def wake(self) -> None:
        """Tells it that there may be something new to do. Without this it looks every 30 seconds."""
        self._wake.set()

    def read_server(self) -> None:
        """Asks the media server again, as after its address or token changed."""
        self._server_due = True
        self._wake.set()

    def is_reading_server(self) -> bool:
        """Whether a reading was asked for that has not ended. Its result is stored before it ends."""
        # In this order, because the first becomes the second.
        return self._server_due or self._server_read

    def record_again(self) -> None:
        """Counts today again. A removed root leaves no marked file that would say so."""
        self._unrecorded = True
        self._wake.set()

    def progress(self, db: Session) -> Progress:
        scans = select(func.count(Scan.id)).where(Scan.state.in_(ACTIVE_SCANS))
        videos = select(func.count(MediaFile.id))
        waiting = videos.where(MediaFile.identity == Identity.PENDING, MediaFile.missing_since.is_(None))
        on_server = select(func.count(Coverage.media_file_id.distinct())).where(
            Coverage.reason == CoverageReason.SERVER_WAITING
        )
        return Progress(
            scans=db.scalar(scans) or 0,
            waiting=db.scalar(waiting) or 0,
            probes=count_probes(db, skip=self._probes.held),
            checks=count_checks(db, skip=self._checks.held),
            evaluations=db.scalar(videos.where(MediaFile.coverage_stale)) or 0,
            on_server=db.scalar(on_server) or 0,
        )

    def is_held(self, model: type[MediaFile | SubtitleFile], id: int) -> bool:
        """Whether a file gave no result when it was tried, so that it waits for the next scan of its root."""
        return id in (self._probes if model is MediaFile else self._checks).held

    def is_reading(self, media_file_id: int) -> bool:
        """Also when its result is about to be stored."""
        # Copied, because the thread of the worker can change it at any time.
        # `running` first: a file is in `finished` before it leaves that.
        return media_file_id in self._probes.running or media_file_id in [
            task.id for task, _ in list(self._probes.finished)
        ]

    def _run(self) -> None:
        while not self._stopping.is_set():
            self._wake.clear()
            # `stop` may have set both just before that.
            if self._stopping.is_set():
                break
            try:
                wait = self._step()
            except Exception as error:
                _report("The background work", error)
                self._stopping.wait(_AFTER_ERROR)
            else:
                self._wake.wait(wait)
        self._finish()

    def _step(self) -> float:
        """Gives for how long nothing needs to be done, unless something wakes it."""
        with self._sessions() as db:
            settings = read_settings(db)
        self._paused = settings.paused
        with self._sessions.begin() as db:
            queue_due(db, settings, self._clock())
        self._follow_scan()
        self._follow_server()
        self._follow_newest()
        self._follow_away()
        checking = bool(self._checks.running)
        for lane, workers in (
            (self._probes, settings.probe_workers),
            (self._checks, settings.language_workers),
        ):
            lane.collect(self._sessions)
            if not settings.paused:
                lane.fill(self._sessions, workers)
        now = self._clock()
        if checking or self._checks.running:
            self._checked = now
        elif not _is_within(_CHECKERS_STAY, self._checked, now):
            self._checkers.close_idle()
        wait = min(self._save_when_due(), self._refresh_when_due())
        self._record_when_idle()
        return wait

    def _finish(self) -> None:
        for lane in (self._probes, self._checks):
            lane.join()
        self._checkers.close_idle()
        try:
            for lane in (self._probes, self._checks):
                lane.collect(self._sessions)
                lane.save(self._sessions)
        except Exception as error:
            _report("Saving the last results", error)

    def _save_when_due(self) -> float:
        lanes = (self._probes, self._checks)
        found = sum(len(lane.finished) for lane in lanes)
        if not found:
            self._saved = monotonic()
            return _SAVE_EVERY if self._scan else self._idle_wait()
        busy = any(lane.running for lane in lanes)
        left = self._saved + _SAVE_EVERY - monotonic()
        if busy and found < _BATCH and left > 0:
            return left
        for lane in lanes:
            lane.save(self._sessions)
        self._saved = monotonic()
        # What needed no reading left room for more.
        return _SAVE_EVERY if busy and found < _BATCH else 0

    def _refresh_when_due(self) -> float:
        # A scan marks files many times a second.
        wait = self._refreshed + _SAVE_EVERY - monotonic()
        if wait > 0:
            return wait
        if self._has_stale():
            self._unrecorded = True
            with self._sessions.begin() as db:
                left = refresh(db)
            if left:
                return _BETWEEN_BATCHES
        self._refreshed = monotonic()
        return _IDLE_WAIT

    def _has_stale(self) -> bool:
        with self._sessions() as db:
            return db.scalar(select(MediaFile.id).where(MediaFile.coverage_stale).limit(1)) is not None

    def _record_when_idle(self) -> None:
        """Keeps the counts of the day some minutes after a change and on every new day."""
        if self._scan or any(lane.running or lane.finished for lane in (self._probes, self._checks)):
            return
        now, last = self._clock(), self._recorded
        # In the zone of this machine (`TZ`).
        today = now.astimezone().date()
        new_day = last is None or last.astimezone().date() != today
        if not new_day and (_is_within(_RECORD_EVERY, last, now) or not self._unrecorded):
            return
        if self._has_stale():
            return
        # Lowered first, as `record_again` can raise it at any time.
        self._unrecorded = False
        recorded = False
        try:
            with self._sessions.begin() as db:
                recorded = record_day(db, today)
                if new_day:
                    db.execute(delete(Event).where(Event.at < now - _EVENTS_STAY))
                    forget_unused_facts(db)
        finally:
            if not recorded:
                self._unrecorded = True
        self._recorded = now

    def _idle_wait(self) -> float:
        now = monotonic()
        retries = (self._no_scan_before, self._probes.not_before, self._checks.not_before)
        return min([_IDLE_WAIT, *(again - now for again in retries if again > now)])

    def _follow_scan(self) -> None:
        if self._scan and self._scan.done:
            error, self._scan = self._scan.error, None
            for lane in (self._probes, self._checks):
                lane.release(self._scan_root)
            self._root_looks.pop(self._scan_root, None)
            if error is None:
                self._server_due = True
            elif not isinstance(error, _Interrupted):
                _report("A scan", error)
                self._no_scan_before = monotonic() + _AFTER_ERROR
        if self._scan or monotonic() < self._no_scan_before:
            return
        with self._sessions() as db:
            scan = next_scan(db, paused=self._paused)
        if scan:
            self._scan_root = scan.root_id
            self._scan = _Job(lambda: self._run_scan(scan), self._wake)

    def _run_scan(self, scan: Scan) -> None:
        def stop() -> bool:
            # Raising leaves the scan `running`, so it continues later. `stopped` is what the owner did.
            if self._stopping.is_set() or (self._paused and scan.started_by is not Actor.OWNER):
                raise _Interrupted
            return False

        try:
            run_scan(self._sessions, scan.id, stop=stop)
        except _Interrupted, OperationalError, RootBusy:
            raise
        except Exception:
            with self._sessions.begin() as db:
                end_scan(db, scan.id, ScanState.FAILED, "The scan ended because of an unexpected error.")
            raise
        with self._sessions() as db:
            health = db.scalar(select(Root.health).where(Root.id == scan.root_id))
        if health is Health.OK:
            self._on_healthy(scan.root_id)

    def _follow_server(self) -> None:
        if self._server and self._server.done:
            error, self._server = self._server.error, None
            if error:
                _report("Reading the media server", error)
        now = self._clock()
        long_ago = not _is_within(_SERVER_EVERY, self._server_asked, now)
        if long_ago and not self._server_due and (not self._server or self._in_pictures):
            self._server_asked = now
            with self._sessions() as db:
                # Never lowered here: `read_server` can raise it at the same time.
                if _server_may_know_more(db, now):
                    self._server_due = True
                elif (problem := _short_problem(db)) is None:
                    self._asked_in_vain = None
                elif problem != self._asked_in_vain:
                    self._question_due = True
        if self._server or not (self._server_due or self._question_due):
            return
        ask_first = not self._server_due
        if not ask_first:
            self._server_read = True
            self._server_due = False
        self._question_due = self._in_pictures = False
        self._server_asked = now
        self._server = _Job(partial(self._ask_server, ask_first=ask_first), self._wake)

    def _follow_newest(self) -> None:
        if self._newest and self._newest.done:
            error, self._newest = self._newest.error, None
            if error:
                _report("Looking for new videos", error)
        now = self._clock()
        if self._newest or self._paused or _is_within(_NEWEST_EVERY, self._newest_asked, now):
            return
        with self._sessions() as db:
            row = the_server(db)
            is_wanted = Root.automatic_since.is_not(None), Root.last_complete_scan.is_not(None)
            roots = db.scalars(select(Root).where(*is_wanted, Root.health == Health.OK)).all()
        if row and roots:
            self._newest_asked = now
            self._newest = _Job(partial(self._look_for_new, row, roots, now), self._wake)

    def _look_for_new(self, row: MediaServer, roots: Sequence[Root], now: datetime) -> None:
        listed: dict[str, list[Newest]] = {}
        try:
            server = open_stored(self._sessions, row)
            for root in roots:
                if root.library_id and root.library_id not in listed:
                    library = Library(root.library_id, root.name, root.media_type, (root.server_folder,))
                    listed[root.library_id] = server.newest(library)
        except ServerError as error:
            # Whether the server is away is told by the reading of its lists.
            _log.info("The media server did not say what is new: %s", error)
        self._looked_for = {
            key: (times, at)
            for key, (times, at) in self._looked_for.items()
            if _is_within(2 * _LOOK_SELDOM, at, now)
        }
        waits = {
            key
            for key, (times, at) in self._looked_for.items()
            if _is_within(growing_pause(times - 1, _LOOK_AGAIN, _LOOK_SELDOM), at, now)
        }
        with self._sessions() as db:
            found = {
                root.id: folders_to_scan(db, root, listed[root.library_id])
                for root in roots
                if root.library_id in listed
            }
        for root_id, folders in found.items():
            new = {
                folder: [(root_id, each) for each in videos if (root_id, each) not in waits]
                for folder, videos in folders.items()
            }
            if wanted := [folder for folder, videos in new.items() if videos]:
                with self._sessions.begin() as db:
                    lock_writes(db)
                    if self._stopping.is_set() or db.get(Root, root_id) is None:
                        continue
                    request_scan(db, root_id, Actor.SCHEDULE, folders=wanted)
                for key in (key for keys in new.values() for key in keys):
                    times, _ = self._looked_for.get(key, (0, now))
                    self._looked_for[key] = times + 1, now

    def _follow_away(self) -> None:
        """Without this, new videos would wait for the next full scan, and there may never be one."""
        if self._away and self._away.done:
            error, self._away = self._away.error, None
            if error:
                _report("Looking whether a disk is back", error)
        now = self._clock()
        if self._away or self._paused or _is_within(_AWAY_EVERY, self._away_asked, now):
            return
        with self._sessions() as db:
            is_away = Root.automatic_since.is_not(None), Root.health != Health.OK
            roots = [
                root
                for root in db.scalars(select(Root).where(*is_away))
                if not _is_within(_SCAN_AWAY_AGAIN, self._came_back.get(root.id), now)
            ]
        if roots:
            self._away_asked = now
            self._away = _Job(partial(self._look_for_disks, roots, now), self._wake)

    def _look_for_disks(self, roots: Sequence[Root], now: datetime) -> None:
        for root in roots:
            with self._sessions() as db:
                known = known_files(db, root)
            # Outside the session, as a disk that is away can take minutes to say so.
            health, _ = health_of(root.raw_path, partial(list, known))
            if health is not Health.OK:
                continue
            with self._sessions.begin() as db:
                lock_writes(db)
                same = Root.id == root.id, Root.raw_path == root.raw_path, Root.health != Health.OK
                if self._stopping.is_set() or db.scalar(select(Root.id).where(*same)) is None:
                    continue
                request_scan(db, root.id, Actor.SCHEDULE)
            self._came_back[root.id] = now

    def _ask_server(self, *, ask_first: bool = False) -> None:
        """`ask_first`: reads the lists only when a short question shows that the server is back."""
        try:
            read = self._read_lists(ask_first=ask_first)
        finally:
            self._server_read = False
        if read:
            self._fetch_pictures(*read)

    def _read_lists(self, *, ask_first: bool) -> tuple[MediaServer, MediaServerClient] | None:
        """Gives the server when it can be asked for pictures too."""
        with self._sessions() as db:
            row = the_server(db)
        if row is None:
            return None
        problem: ServerError | None = None
        self._asked_in_vain = None
        answered = False
        server: MediaServerClient | None = None
        try:
            server = open_stored(self._sessions, row)
            if ask_first:
                must_be(server, row.server_id)
                server.libraries()
                answered = self._server_read = True
            read_catalog(self._sessions, server, stop=self._stopping.is_set)
        except ServerError as error:
            problem = error
            if answered:
                self._asked_in_vain = str(error), error.code
        if self._stopping.is_set():
            return None
        self._store_outcome(row, problem)
        if problem:
            _log.warning("The media server could not be read: %s", problem)
        if server is None or (problem and problem.code != "bad_answer"):
            return None
        return row, server

    def _fetch_pictures(self, row: MediaServer, server: MediaServerClient) -> None:
        begin = monotonic()
        self._in_pictures = True

        def stop() -> bool:
            # New videos come first. The reading that is due continues with the pictures that are left.
            enough = monotonic() - begin >= _PICTURES_AT_LEAST
            return self._stopping.is_set() or (self._server_due and enough)

        try:
            refresh_artwork(self._sessions, server, self._artwork, stop=stop)
        except ServerError as error:
            _log.warning("Pictures could not be fetched: %s", error)
            if error.code == "another_server":
                self._store_outcome(row, error)
        except OSError as error:
            # The error itself names the path.
            _log.warning("Pictures could not be stored: %s", error.strerror)

    def _store_outcome(self, row: MediaServer, problem: ServerError | None) -> None:
        with self._sessions.begin() as db:
            lock_writes(db)
            if now := row.still(db):
                now.note(problem)
                if not problem:
                    now.last_read = self._clock()

    def _probe(self, task: ProbeTask) -> Reading | MediaError:
        def read(path: Path) -> Reading | MediaError:
            try:
                return read_tracks(probe(path, cancel=self._stopping))
            except MediaError as error:
                return error

        return task.file.read(read)

    def _check(self, task: CheckTask) -> LanguageResult | None:
        return task.file.read(self._checkers.check) if task.needs_reading else task.known

    def _reading[Task: _Task, Outcome](self, read: Callable[[Task], Outcome]) -> Callable[[Task], Outcome]:
        def reading(task: Task) -> Outcome:
            try:
                return read(task)
            except NotAsSeen as error:
                if error.gone:
                    self._look_at_root(task.root_id)
                raise

        return reading

    def _look_at_root(self, root_id: int) -> None:
        """Stores it when the disk is gone, so that none of the other files there are tried."""
        now = monotonic()
        if now - self._root_looks.get(root_id, -_ROOT_LOOK_EVERY) < _ROOT_LOOK_EVERY:
            return
        self._root_looks[root_id] = now
        with self._sessions.begin() as db:
            root = db.get(Root, root_id)
            if not root:
                return
            health = check_health(db, root)
        if health is Health.OK:
            self._on_healthy(root_id)
        else:
            _log.warning("Reading the files of root %d waits for its next scan", root_id)


class _Interrupted(Exception):
    pass


class _Job[T]:
    """Work in a thread that cannot keep the process alive."""

    result: T

    def __init__(self, work: Callable[[], T], wake: threading.Event) -> None:
        self._work = work
        self._wake = wake
        self.done = False
        self.error: Exception | None = None
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        try:
            self.result = self._work()
        except Exception as error:
            self.error = error
        self.done = True
        self._wake.set()

    def join(self, timeout: float | None = None) -> None:
        self._thread.join(timeout)


class _Task(Protocol):
    @property
    def id(self) -> int: ...
    @property
    def version(self) -> int: ...
    @property
    def root_id(self) -> int: ...
    @property
    def needs_reading(self) -> bool: ...


class _Pending[Task](Protocol):
    def __call__(self, db: Session, limit: int, *, skip: Collection[int]) -> list[Task]: ...


class _Lane[Task: _Task, Outcome]:
    """Files that are read several at a time, and what came of it until that is saved."""

    def __init__(
        self,
        pending: _Pending[Task],
        read: Callable[[Task], Outcome],
        save: Callable[[Session, Task, Outcome], None],
        model: type[MediaFile | SubtitleFile],
        wake: threading.Event,
    ) -> None:
        self._pending = pending
        self._read = read
        self._save = save
        self._model = model
        self._wake = wake
        self.not_before = 0.0
        self.running: dict[int, tuple[Task, _Job[Outcome]]] = {}
        self.finished: list[tuple[Task, Outcome]] = []
        self.held: dict[int, int] = {}
        """Files that gave no result, with their root. They are not tried before its next scan is over."""

    def fill(self, sessions: sessionmaker[Session], workers: int) -> None:
        free = workers - len(self.running)
        if free <= 0 or monotonic() < self.not_before:
            return
        skip = {*self.running, *self.held, *(task.id for task, _ in self.finished)}
        with sessions() as db:
            tasks = self._pending(db, free + _BATCH, skip=skip)
        for task in tasks:
            if not task.needs_reading:
                self.finished.append((task, self._read(task)))
            elif len(self.running) < workers:
                self.running[task.id] = task, _Job(partial(self._read, task), self._wake)

    def collect(self, sessions: sessionmaker[Session]) -> None:
        for task, job in [entry for entry in self.running.values() if entry[1].done]:
            if job.error is None:
                self.finished.append((task, job.result))
            del self.running[task.id]
            if isinstance(job.error, CheckerFailed):
                _report("Starting a process", job.error)
                self.not_before = monotonic() + _AFTER_ERROR
            elif job.error and not isinstance(job.error, Cancelled):
                if not isinstance(job.error, NotAsSeen):
                    _report("Reading a file", job.error)
                self._hold(sessions, task)

    def save(self, sessions: sessionmaker[Session]) -> None:
        """Raises OperationalError when the database is busy, and keeps the results."""
        try:
            self._store(sessions, self.finished)
        except OperationalError:
            raise
        except Exception:
            for entry in list(self.finished):
                try:
                    self._store(sessions, [entry])
                except OperationalError:
                    raise
                except Exception as error:
                    _report("Saving a result", error)
                    self._hold(sessions, entry[0])
                self.finished.remove(entry)
        self.finished.clear()

    def release(self, root_id: int) -> None:
        for file in [file for file, root in self.held.items() if root == root_id]:
            del self.held[file]

    def join(self) -> None:
        for _, job in self.running.values():
            job.join()

    def _store(self, sessions: sessionmaker[Session], results: list[tuple[Task, Outcome]]) -> None:
        if results:
            with sessions.begin() as db:
                for task, outcome in results:
                    self._save(db, task, outcome)

    def _hold(self, sessions: sessionmaker[Session], task: Task) -> None:
        with sessions() as db:
            version = db.scalar(select(self._model.version).where(self._model.id == task.id))
        # When a scan has seen the change already, the new version can be read at once.
        if version == task.version:
            self.held[task.id] = task.root_id


def _is_within(span: timedelta, then: datetime | None, now: datetime) -> bool:
    """Whether it is less than `span` ago. A time in the future, from before a clock was put right, is not."""
    return then is not None and timedelta() <= now - then < span


def _server_may_know_more(db: Session, now: datetime) -> bool:
    recent = and_(MediaFile.identity == Identity.UNKNOWN, MediaFile.version_changed_at > now - _RECENT)
    waiting = or_(MediaFile.identity == Identity.PENDING, recent)
    file = select(MediaFile.id).where(MediaFile.missing_since.is_(None), waiting).limit(1)
    return db.scalar(file) is not None


def _short_problem(db: Session) -> _Problem | None:
    """The problem, if a short question can show that it is over. Otherwise it would be shown until the next
    scan. `bad_answer` is not one: it takes reading all lists again."""
    for text, code in db.execute(select(MediaServer.problem, MediaServer.problem_code)):
        if text and code and code != "bad_answer":
            return text, code
    return None


def _report(what: str, error: Exception) -> None:
    if isinstance(error, OperationalError | RootBusy | CheckerFailed):
        _log.warning("%s failed and is tried again later: %s", what, error)
    else:
        _log.error("%s failed", what, exc_info=error)
