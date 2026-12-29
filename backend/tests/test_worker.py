import contextlib
import logging
import os
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from fake_media_server import JPEG, TOKEN, Asked, FakeLibrary, FakeMediaServer, FakeTitle, Reply, serving
from gen.files import later
from gen.library import die_hard, make_library
from gen.subtitles import make_cues, to_srt
from library_db import add_root, before_statement, opened
from submon.config import Config
from submon.db import models
from submon.db.models import (
    Actor,
    CheckState,
    Coverage,
    CoverageDay,
    Event,
    Health,
    Identity,
    MediaFile,
    MediaServer,
    MediaTitle,
    ProbeState,
    Profile,
    Root,
    Scan,
    ScanState,
    Setting,
    SubtitleFile,
    TrackFacts,
)
from submon.kinds import MediaKind
from submon.language import DetectionReason
from submon.library import scan as scanning
from submon.library import tracks
from submon.library.walk import Folder
from submon.media import MediaError, MediaInfo
from submon.profiles.assign import make_first_profile
from submon.profiles.coverage import save_policy
from submon.profiles.model import Policy, Rule, all_choices
from submon.servers.plex import Plex
from submon.worker import checkers, supervisor
from submon.worker.checkers import CheckerFailed, Checkers
from submon.worker.schedule import (
    Settings,
    end_scan,
    last_due,
    next_scan,
    queue_due,
    read_settings,
    request_scan,
    stop_scan,
)
from submon.worker.supervisor import Progress, Worker

type Sessions = sessionmaker[Session]
type Stepping = tuple[Worker, Clock, Callable[[], None]]

NOTHING = MediaInfo(duration=1.0, audio=(), subtitles=())
NOON = datetime(2026, 6, 10, 12, tzinfo=UTC)


@pytest.fixture
def sessions(tmp_path: Path) -> Iterator[Sessions]:
    with opened(tmp_path / "config") as factory:
        yield factory


@pytest.fixture
def films(tmp_path: Path) -> Path:
    folder = tmp_path / "films"
    folder.mkdir()
    return folder


class Clock:
    def __init__(self) -> None:
        self.now = NOON

    def __call__(self) -> datetime:
        return self.now


class Probes:
    """Stands in for FFprobe and remembers what it was asked."""

    def __init__(self) -> None:
        self.asked: list[str] = []
        self.act: Callable[[Path], None] = lambda path: None

    def __call__(self, path: Path, *, cancel: threading.Event) -> MediaInfo:
        self.asked.append(path.name)
        self.act(path)
        return NOTHING


@pytest.fixture
def probes(monkeypatch: pytest.MonkeyPatch) -> Probes:
    fake = Probes()
    monkeypatch.setattr(supervisor, "probe", fake)
    return fake


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(supervisor, "_SAVE_EVERY", 0.02)
    monkeypatch.setattr(supervisor, "_AFTER_ERROR", 0.05)
    before = children()
    yield
    assert children() <= before


def make_worker(sessions: Sessions, tmp_path: Path, clock: Callable[[], datetime] | None = None) -> Worker:
    """Without its thread, until it is started."""
    config = Config(folder=tmp_path / "config", port=8383, web=None)
    return Worker(sessions, config, clock=clock or Clock())


@contextmanager
def working(
    sessions: Sessions,
    tmp_path: Path,
    clock: Callable[[], datetime] | None = None,
    *,
    schedule: str = "manual",
) -> Iterator[Worker]:
    set_to(sessions, schedule=schedule)
    worker = make_worker(sessions, tmp_path, clock)
    worker.start()
    try:
        yield worker
    finally:
        worker.stop()
        assert not worker._thread.is_alive()


@contextmanager
def releasing(*held: threading.Event) -> Iterator[None]:
    """A worker that waits for one of these could not stop when the test fails."""
    try:
        yield
    finally:
        for event in held:
            event.set()


def progress_of(worker: Worker) -> Progress:
    with worker._sessions() as db:
        return worker.progress(db)


def until(happened: Callable[[], object]) -> None:
    deadline = time.monotonic() + 60
    while not happened():
        assert time.monotonic() < deadline, "it never happened"
        time.sleep(0.01)


def children() -> set[int]:
    found: set[int] = set()
    for thread in Path("/proc/self/task").iterdir():
        # A thread can end while they are listed.
        with suppress(FileNotFoundError, ProcessLookupError):
            found.update(map(int, (thread / "children").read_text().split()))
    return found


def idle(worker: Worker) -> Callable[[], bool]:
    def nothing_left() -> bool:
        left = progress_of(worker)
        return (left.scans, left.probes, left.checks, left.evaluations) == (0, 0, 0, 0)

    return nothing_left


def ask(
    sessions: Sessions, worker: Worker | None, root_id: int, actor: Actor = Actor.OWNER, **how: bool
) -> int:
    with sessions.begin() as db:
        scan_id = request_scan(db, root_id, actor, **how).id
    if worker:
        worker.wake()
    return scan_id


def scan_once(sessions: Sessions, worker: Worker, root_id: int, **how: bool) -> Scan:
    scan_id = ask(sessions, worker, root_id, **how)
    until(lambda: state_of(sessions, scan_id) not in (ScanState.QUEUED, ScanState.RUNNING))
    until(idle(worker))
    with sessions() as db:
        return db.get_one(Scan, scan_id)


def scan_before(sessions: Sessions, root_id: int) -> None:
    """Without a worker, because the end of its scan lets files be tried again at any moment."""
    scanning.run_scan(sessions, ask(sessions, None, root_id), stop=lambda: False)


def state_of(sessions: Sessions, scan_id: int) -> ScanState:
    with sessions() as db:
        return db.get_one(Scan, scan_id).state


def set_to(sessions: Sessions, **values: object) -> None:
    with sessions.begin() as db:
        db.execute(delete(Setting).where(Setting.name.in_(values)))
        db.add_all(Setting(name=name, value=value) for name, value in values.items())


def probe_states(sessions: Sessions) -> dict[str, ProbeState]:
    with sessions() as db:
        return {file.raw_path.decode(): file.probe_state for file in db.scalars(select(MediaFile))}


def many(count: int) -> dict[str, bytes]:
    return {f"Film {n:03}/Film {n:03}.mkv": b"video" for n in range(count)}


def test_die_hard(films: Path, sessions: Sessions, tmp_path: Path) -> None:
    die_hard(films)
    root_id = add_root(sessions, films)
    with working(sessions, tmp_path) as worker:
        assert scan_once(sessions, worker, root_id).state is ScanState.DONE
        assert list(probe_states(sessions).values()) == [ProbeState.OK]
        with sessions() as db:
            row = db.scalars(select(SubtitleFile)).one()
            assert (row.check_state, row.language, row.language_from) == (CheckState.DONE, "sv", "both")
            assert db.scalar(select(func.count(models.Track.id))) == 3
        progress = progress_of(worker)
        assert (progress.waiting, progress.evaluations) == (1, 0)


def test_restart_continues(films: Path, sessions: Sessions, probes: Probes, tmp_path: Path) -> None:
    make_library(films, many(8))
    root_id = add_root(sessions, films)
    scan_id = ask(sessions, None, root_id)
    log = tmp_path / "log"
    log.touch()
    command = [sys.executable, str(Path(__file__).with_name("worker_child.py")), str(tmp_path / "config")]
    child = subprocess.Popen([*command, str(log), "3"])

    def half_done() -> bool:
        assert child.poll() is None
        with sessions() as db:
            scan = db.get_one(Scan, scan_id)
            return scan.last_folder == "Film 002" and list(probe_states(sessions).values()).count("ok") == 3

    try:
        until(half_done)
    finally:
        child.send_signal(signal.SIGKILL)
        child.wait()
    finished = log.read_text().splitlines()
    with sessions() as db:
        assert db.get_one(Scan, scan_id).state is ScanState.RUNNING

    walked: list[str] = []
    with watching_folders(walked), working(sessions, tmp_path) as worker:
        until(idle(worker))
    assert walked == [f"Film {n:03}" for n in range(3, 8)]
    assert sorted([*finished, *probes.asked]) == [f"Film {n:03}.mkv" for n in range(8)]
    with sessions() as db:
        [scan] = db.scalars(select(Scan)).all()
        assert (scan.state, scan.files_seen, scan.added) == (ScanState.DONE, 8, 8)
    assert set(probe_states(sessions).values()) == {ProbeState.OK}


@contextmanager
def watching_folders(
    walked: list[str], act: Callable[[Folder], None] = lambda folder: None
) -> Iterator[None]:
    real = scanning.walk

    def walk(*args: Any, **kwargs: Any) -> Iterator[Folder]:
        for folder in real(*args, **kwargs):
            walked.append(folder.path.name)
            act(folder)
            yield folder

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(scanning, "walk", walk)
        yield


def test_stop_during_a_scan_leaves_it_to_be_continued(
    films: Path, sessions: Sessions, probes: Probes, tmp_path: Path
) -> None:
    make_library(films, many(6))
    root_id = add_root(sessions, films)
    scan_id = ask(sessions, None, root_id)
    walked: list[str] = []
    reached, go_on = threading.Event(), threading.Event()

    def act(folder: Folder) -> None:
        if folder.path.name == "Film 002":
            reached.set()
            assert go_on.wait(60)

    with watching_folders(walked, act):
        with working(sessions, tmp_path) as worker:
            assert reached.wait(60)
            worker._stopping.set()
            go_on.set()
        assert state_of(sessions, scan_id) is ScanState.RUNNING
        with working(sessions, tmp_path) as worker:
            until(idle(worker))
    assert state_of(sessions, scan_id) is ScanState.DONE
    assert walked == ["", *(f"Film {n:03}" for n in range(6))]
    assert sorted(probes.asked) == [f"Film {n:03}.mkv" for n in range(6)]


ENGLISH = 'LanguageResult("en", DetectionReason.DETECTED, 1.0, None, 9)'
HANGS = "LanguageResult(None, DetectionReason.MIXED, None, None, 0) if time.sleep(600) else None"


def answering(answer: str) -> str:
    return (
        "import os, sys, time; from submon.worker import checkers; from submon.language import *; "
        f"checkers.detect_language = lambda content: {answer}; checkers.serve(int(sys.argv[1]))"
    )


def test_stop_is_prompt(
    films: Path, sessions: Sessions, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = tmp_path / "started"
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "ffprobe").write_text(f"#!/bin/sh\nsleep 600 &\necho $! >> '{started}'\nwait\n")
    (tools / "ffprobe").chmod(0o755)
    monkeypatch.setenv("PATH", f"{tools}:{os.environ['PATH']}")
    monkeypatch.setattr(checkers, "_PROGRAM", answering(HANGS))
    make_library(films, {**many(3), "Film 000/Film 000.srt": b"x"})
    root_id = add_root(sessions, films)
    with working(sessions, tmp_path) as worker:
        ask(sessions, worker, root_id)
        until(lambda: started.exists() and len(started.read_text().splitlines()) == 3)
        until(lambda: worker._checks.running)
        begin = time.monotonic()
        worker.stop(timeout=20)
        assert time.monotonic() - begin < 10
    for process in started.read_text().split():
        until(lambda process=process: is_gone(int(process)))
    assert set(probe_states(sessions).values()) == {ProbeState.PENDING}
    with sessions() as db:
        assert db.scalars(select(SubtitleFile.check_state)).one() is CheckState.PENDING


def is_gone(process: int) -> bool:
    try:
        # What was killed can stay as a zombie until init collects it.
        return Path(f"/proc/{process}/stat").read_text().rpartition(")")[2].split()[0] == "Z"
    except FileNotFoundError, ProcessLookupError:
        return True


def test_crashing_check_process(
    films: Path, sessions: Sessions, probes: Probes, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    program = answering(
        f"os._exit(1) if content == b'crash' else time.sleep(600) if content == b'hang' else {ENGLISH}"
    )
    monkeypatch.setattr(checkers, "_PROGRAM", program)
    monkeypatch.setattr(checkers, "_CHECK_LIMIT", 1.0)
    make_library(films, {**many(8), **{f"Film {n:03}/Film {n:03}.srt": b"text" for n in range(8)}})
    (films / "Film 003/Film 003.srt").write_bytes(b"crash")
    (films / "Film 005/Film 005.srt").write_bytes(b"hang")
    root_id = add_root(sessions, films)
    with working(sessions, tmp_path) as worker:
        scan_once(sessions, worker, root_id)
    with sessions() as db:
        rows = db.scalars(select(SubtitleFile).order_by(SubtitleFile.path)).all()
        assert [row.language for row in rows] == ["en", "en", "en", None, "en", None, "en", "en"]
        assert [row.review_reason for row in rows if not row.language] == ["unreadable", "unreadable"]
        assert {row.check_state for row in rows} == {CheckState.DONE}


def test_check_process_that_cannot_start_is_tried_again(
    films: Path, sessions: Sessions, probes: Probes, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(checkers, "_PROGRAM", "raise SystemExit(1)")
    make_library(films, {**many(1), "Film 000/Film 000.srt": b"text"})
    root_id = add_root(sessions, films)
    with working(sessions, tmp_path) as worker:
        ask(sessions, worker, root_id)
        until(lambda: worker._checks.not_before)
        assert progress_of(worker).checks == 1
        monkeypatch.setattr(checkers, "_PROGRAM", answering(ENGLISH))

        def checked() -> bool:
            worker.wake()
            return progress_of(worker).checks == 0

        until(checked)
    with sessions() as db:
        assert db.scalars(select(SubtitleFile.language)).one() == "en"


def test_language_processes_stay_for_a_while(
    films: Path, sessions: Sessions, probes: Probes, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(checkers, "_PROGRAM", answering(ENGLISH))
    make_library(films, {**many(1), "Film 000/Film 000.srt": b"text"})
    scan_before(sessions, add_root(sessions, films))
    set_to(sessions, schedule="manual")
    clock = Clock()
    worker = make_worker(sessions, tmp_path, clock)

    def step() -> list[Any]:
        worker._step()
        return list(worker._checkers._idle)

    try:
        until(lambda: step() and idle(worker)())
        [process] = step()
        clock.now += timedelta(seconds=29)
        assert step() == [process]
        clock.now += timedelta(seconds=2)
        assert step() == []
    finally:
        worker._stopping.set()
        worker._finish()


@pytest.fixture
def pool() -> Iterator[Checkers]:
    processes = Checkers(threading.Event())
    yield processes
    processes.close_idle()


@pytest.fixture
def text(tmp_path: Path) -> Path:
    path = tmp_path / "text.srt"
    path.write_bytes(to_srt(make_cues("sv", count=40, seed=1)).encode())
    return path


def test_language_is_detected_in_another_process(pool: Checkers, text: Path) -> None:
    result = pool.check(text)
    assert (result.language, result.reason) == ("sv", DetectionReason.DETECTED)


def test_process_that_died_while_idle_is_replaced(
    pool: Checkers, text: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(checkers, "_PROGRAM", answering(ENGLISH))
    assert pool.check(text).language == "en"
    [process] = pool._idle
    process._process.kill()
    process._process.wait()
    assert pool.check(text).language == "en"


def test_process_that_cannot_start_blames_no_file(
    pool: Checkers, text: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(checkers, "_PROGRAM", "raise SystemExit(1)")
    with pytest.raises(CheckerFailed):
        pool.check(text)


def test_file_without_permission_is_unreadable(
    pool: Checkers, text: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*args: object) -> None:
        raise PermissionError

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", refuse)
        assert pool.check(text).reason is DetectionReason.UNREADABLE


def test_language_process_loads_no_database() -> None:
    code = f"import sys; sys.argv[1:] = ['-1']\n{checkers._PROGRAM.partition('serve(')[0]}pass\n"
    code += "print('submon.language' in sys.modules, 'sqlalchemy' in sys.modules)"
    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=60, check=True
    )
    assert done.stdout.split() == ["True", "False"]


def test_language_processes_end_when_submon_is_killed(text: Path) -> None:
    code = (
        "import sys, threading; from pathlib import Path; from submon.worker.checkers import Checkers\n"
        "pool = Checkers(threading.Event()); pool.check(Path(sys.argv[1]))\n"
        "print(pool._idle[0]._process.pid, flush=True); threading.Event().wait()"
    )
    submon = subprocess.Popen([sys.executable, "-c", code, str(text)], stdout=subprocess.PIPE, text=True)
    assert submon.stdout
    with submon.stdout:
        process = int(submon.stdout.readline())
        assert not is_gone(process)
        submon.kill()
        submon.wait()
    until(lambda: is_gone(process))


def test_stop_while_the_database_is_locked(
    films: Path, sessions: Sessions, probes: Probes, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(checkers, "_PROGRAM", answering(ENGLISH))
    make_library(films, {**many(1), "Film 000/Film 000.srt": b"text"})
    scan_before(sessions, add_root(sessions, films))
    before = children()
    database = sqlite3.connect(tmp_path / "config/submon.db", timeout=30, check_same_thread=False)
    probes.act = lambda path: database.execute("BEGIN IMMEDIATE") and None
    try:
        with working(sessions, tmp_path) as worker:
            until(lambda: worker._probes.finished and worker._checkers._idle)
            begin = time.monotonic()
            worker.stop(timeout=0.5)
            assert time.monotonic() - begin < 5
            assert worker._thread.is_alive()
            assert children() <= before
            database.rollback()
    finally:
        database.close()
    assert set(probe_states(sessions).values()) == {ProbeState.OK}


def test_stop_between_two_rounds_is_noticed(sessions: Sessions, tmp_path: Path) -> None:
    worker = make_worker(sessions, tmp_path)
    steps: list[None] = []

    class Wake(threading.Event):
        def clear(self) -> None:
            worker._stopping.set()
            self.set()
            super().clear()

    worker._wake = Wake()
    worker._step = lambda: steps.append(None) or 0.0  # type: ignore[method-assign, func-returns-value]
    worker._run()
    assert steps == []


@contextmanager
def media_server(sessions: Sessions, *files: str) -> Iterator[FakeMediaServer]:
    titles = [FakeTitle(str(n), f"Title {n}", files=(f"/data/films/{f}",)) for n, f in enumerate(files)]
    server = FakeMediaServer("plex", [FakeLibrary("1", "Films", "movie", ("/data/films",), titles)])
    with serving(server):
        with sessions.begin() as db:
            db.execute(update(MediaServer).values(address=server.address, token=TOKEN))
        yield server


def connection(sessions: Sessions) -> MediaServer:
    with sessions() as db:
        return db.scalars(select(MediaServer)).one()


def test_server_away(films: Path, sessions: Sessions, probes: Probes, tmp_path: Path) -> None:
    make_library(films, many(3))
    root_id = add_root(sessions, films)
    clock = Clock()
    with media_server(sessions, *many(3)) as server, working(sessions, tmp_path, clock) as worker:
        server.replies["/identity"] = Reply(503)
        assert scan_once(sessions, worker, root_id).state is ScanState.DONE
        until(lambda: connection(sessions).problem)
        assert "503" in (connection(sessions).problem or "")
        assert connection(sessions).problem_code == "busy"
        assert connection(sessions).last_read is None
        assert set(probe_states(sessions).values()) == {ProbeState.OK}
        assert progress_of(worker).waiting == 3

        server.replies.clear()
        clock.now += timedelta(minutes=11)
        worker.wake()
        until(lambda: progress_of(worker).waiting == 0)
        until(lambda: connection(sessions).last_read)
        assert connection(sessions).last_read == clock.now
        assert connection(sessions).problem is None
        with sessions() as db:
            assert set(db.scalars(select(MediaFile.identity))) == {Identity.KNOWN}


LISTS, LIBRARIES = "/library/sections/1/all", "/library/sections"


@pytest.mark.parametrize(
    ("path", "reply", "code", "lists"),
    [
        ("/", Reply(401), "refused", [0, 0, 0]),
        ("/identity", Reply(503), "busy", [0, 0, 0]),
        ("/identity", Reply(404), "wrong_server", [0, 0, 0]),
        (LIBRARIES, Reply(403), "refused", [0, 0, 0]),
        # A short question cannot tell, so the lists are tried once more and then left to the next scan.
        (LISTS, Reply(503), "busy", [1, 0, 0]),
        (LISTS, Reply(body=b"no"), "bad_answer", [0, 0, 0]),
    ],
)
def test_a_problem_is_looked_at_again_with_a_short_question(
    films: Path, sessions: Sessions, stepping: Stepping, path: str, reply: Reply, code: str, lists: list[int]
) -> None:
    worker, clock, work = stepping
    add_root(sessions, films)
    with media_server(sessions, *many(1)) as server:

        def asked() -> int:
            count = sum(asked.path == LISTS for asked in server.asked)
            server.asked.clear()
            return count

        server.replies = {path: reply}
        worker.read_server()
        work()
        assert connection(sessions).problem_code == code
        server.asked.clear()
        found = []
        for _ in range(3):
            clock.now += timedelta(minutes=11)
            work()
            found.append(asked())
        assert found == lists
        assert connection(sessions).problem_code == code

        server.replies = {}
        clock.now += timedelta(minutes=11)
        work()
        is_over = path != LISTS
        assert connection(sessions).problem_code == (None if is_over else code)
        # Both lists of the library, and the page after the end of each.
        assert asked() == (4 if is_over else 0)
        worker.read_server()
        work()
        assert connection(sessions).problem_code is None


def test_the_same_problem_is_asked_about_again_when_it_was_over_meanwhile(
    films: Path, sessions: Sessions, stepping: Stepping
) -> None:
    worker, clock, work = stepping
    add_root(sessions, films)

    def later(**values: object) -> None:
        with sessions.begin() as db:
            db.execute(update(MediaServer).values(values))
        clock.now += timedelta(minutes=11)
        work()

    with media_server(sessions, *many(1)) as server:
        server.replies = {LISTS: Reply(503)}
        worker.read_server()
        work()
        clock.now += timedelta(minutes=11)
        work()
        row = connection(sessions)
        problem = {"problem": row.problem, "problem_code": row.problem_code}
        assert problem["problem_code"] == "busy"
        server.replies = {}
        # As a page does that asks the server.
        later(problem=None, problem_code=None)
        later(**problem)
    assert connection(sessions).problem_code is None


def test_a_busy_database_does_not_end_the_questions(
    films: Path, sessions: Sessions, stepping: Stepping, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker, clock, work = stepping
    add_root(sessions, films)

    def locked(*args: object, **how: object) -> None:
        raise OperationalError("", {}, Exception("database is locked"))

    with media_server(sessions, *many(1)) as server:
        server.replies = {"/identity": Reply(503)}
        worker.read_server()
        work()
        server.replies = {}
        with monkeypatch.context() as patched:
            patched.setattr(supervisor, "read_catalog", locked)
            clock.now += timedelta(minutes=11)
            work()
        assert connection(sessions).problem_code == "busy"
        clock.now += timedelta(minutes=11)
        work()
        assert connection(sessions).problem_code is None

        # The same after a problem that a question had shown nothing about.
        server.replies = {LISTS: Reply(503)}
        worker.read_server()
        work()
        clock.now += timedelta(minutes=11)
        work()
        with monkeypatch.context() as patched:
            patched.setattr(supervisor, "read_catalog", locked)
            worker.read_server()
            work()
        assert connection(sessions).problem_code == "busy"
        server.replies = {}
        clock.now += timedelta(minutes=11)
        work()
    assert connection(sessions).problem_code is None


def test_another_problem_is_asked_about_again(films: Path, sessions: Sessions, stepping: Stepping) -> None:
    """A question that showed nothing about one problem can show that the next one is over."""
    worker, clock, work = stepping
    add_root(sessions, films)
    with media_server(sessions, *many(1)) as server:
        server.replies = {LISTS: Reply(503)}
        worker.read_server()
        for _ in range(2):
            work()
            clock.now += timedelta(minutes=11)
        server.replies = {}
        server.asked.clear()
        work()
        assert not server.asked
        with sessions.begin() as db:
            db.execute(update(MediaServer).values(problem="No.", problem_code="refused"))
        clock.now += timedelta(minutes=11)
        work()
    assert connection(sessions).problem_code is None


def test_pictures_of_another_server_are_a_problem(
    films: Path, sessions: Sessions, stepping: Stepping
) -> None:
    worker, _, work = stepping
    scan_before(sessions, add_root(sessions, make_library(films, many(2))))
    with media_server(sessions, *many(2)) as server:
        for title in server.libraries[0].titles:
            title.poster = "p"
        real = server.answer

        def answer(asked: Asked) -> Reply:
            if "photo" in asked.path:
                server.id = "server-2"
                return Reply(body=JPEG, type="image/jpeg")
            return real(asked)

        server.answer = answer  # type: ignore[method-assign]
        worker.read_server()
        work()
    assert connection(sessions).problem_code == "another_server"
    assert pictures(sessions) == 0


@pytest.mark.parametrize("reply", [None, Reply(503), Reply(body=b"no")])
def test_a_reading_lasts_from_the_question_to_its_end(
    films: Path, sessions: Sessions, stepping: Stepping, reply: Reply | None
) -> None:
    worker, _, work = stepping
    scan_before(sessions, add_root(sessions, make_library(films, many(1))))
    with media_server(sessions, *many(1)) as server:
        title = server.libraries[0].titles[0]
        title.poster = "p"
        server.images[f"/library/metadata/{title.id}/thumb/p"] = JPEG
        seen: dict[str, bool] = {}
        real = server.answer

        def answer(asked: Asked) -> Reply:
            seen["pictures" if "photo" in asked.path else asked.path] = worker.is_reading_server()
            return real(asked)

        server.answer = answer  # type: ignore[method-assign]
        server.replies = {LISTS: reply} if reply else {}
        assert not worker.is_reading_server()
        worker.read_server()
        assert worker.is_reading_server()
        work()
        assert seen[LISTS]
        # The lists are stored then, and fetching pictures can take long.
        assert seen.get("pictures") is (None if reply else False)
        assert not worker.is_reading_server()


def test_a_reading_that_breaks_off_has_ended(
    films: Path, sessions: Sessions, stepping: Stepping, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker, clock, work = stepping
    add_root(sessions, films)

    def locked(*args: object, **how: object) -> None:
        assert worker.is_reading_server()
        raise OperationalError("", {}, Exception("database is locked"))

    monkeypatch.setattr(supervisor, "read_catalog", locked)
    with media_server(sessions, *many(1)) as server:
        worker.read_server()
        work()
        assert not worker.is_reading_server()
        # A short question is none, but the reading that it leads to is one.
        with sessions.begin() as db:
            db.execute(update(MediaServer).values(problem="Busy.", problem_code="busy"))
        real = server.answer

        def answer(asked: Asked) -> Reply:
            assert not worker.is_reading_server()
            return real(asked)

        server.answer = answer  # type: ignore[method-assign]
        clock.now += timedelta(minutes=11)
        work()
        assert not worker.is_reading_server()


def test_owner_can_have_the_server_asked_again(
    films: Path, sessions: Sessions, probes: Probes, tmp_path: Path
) -> None:
    make_library(films, many(1))
    root_id = add_root(sessions, films)
    with media_server(sessions, *many(1)) as server, working(sessions, tmp_path) as worker:
        server.replies["/identity"] = Reply(503)
        scan_once(sessions, worker, root_id)
        until(lambda: connection(sessions).problem)
        server.replies.clear()
        worker.read_server()
        until(lambda: progress_of(worker).waiting == 0)


def test_new_videos_do_not_wait_for_pictures(
    films: Path, sessions: Sessions, probes: Probes, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(supervisor, "_PICTURES_AT_LEAST", 0.0, raising=False)
    root_id = add_root(sessions, make_library(films, many(3)))
    more = make_library(tmp_path / "more", {"New/New.mkv": b"video"})
    other = add_root(sessions, more, library_id="2", server_folder="/data/more")
    first_asked, second_due, all_known = threading.Event(), threading.Event(), threading.Event()
    with media_server(sessions, *many(3)) as server:
        for title in server.libraries[0].titles:
            title.poster = "p"
            server.images[f"/library/metadata/{title.id}/thumb/p"] = JPEG
        new = FakeTitle("9", "New", files=("/data/more/New/New.mkv",))
        server.libraries.append(FakeLibrary("2", "More", "movie", ("/data/more",), [new]))
        real = Plex.image

        def image(self: Plex, ref: str, *, width: int) -> bytes:
            # Not in the fake server, whose answer the client awaits only for some time.
            first = not first_asked.is_set()
            first_asked.set()
            (second_due if first else all_known).wait()
            return real(self, ref, width=width)

        monkeypatch.setattr(Plex, "image", image)
        with working(sessions, tmp_path) as worker, releasing(second_due, all_known):
            scan_once(sessions, worker, root_id)
            assert first_asked.wait(60)
            scan_once(sessions, worker, other)
            until(lambda: worker._server_due)
            second_due.set()
            until(lambda: progress_of(worker).waiting == 0)
            all_known.set()
            until(lambda: pictures(sessions) == 3)


def pictures(sessions: Sessions) -> int:
    with sessions() as db:
        return db.scalar(select(func.count(MediaTitle.poster_file))) or 0


def test_pictures_are_finished_though_readings_are_always_due(
    films: Path, sessions: Sessions, tmp_path: Path
) -> None:
    scan_before(sessions, add_root(sessions, make_library(films, many(3))))
    with media_server(sessions, *many(3)) as server:
        for title in server.libraries[0].titles:
            title.poster = "p"
            server.images[f"/library/metadata/{title.id}/thumb/p"] = JPEG
        worker = make_worker(sessions, tmp_path)
        worker._server_due = True
        worker._ask_server()
    assert pictures(sessions) == 3


def test_stop_does_not_wait_for_the_server(
    films: Path, sessions: Sessions, probes: Probes, tmp_path: Path
) -> None:
    make_library(films, many(1))
    root_id = add_root(sessions, films)
    path = "/library/sections/1/all"
    with media_server(sessions, *many(1)) as server, working(sessions, tmp_path) as worker:
        server.replies[path] = Reply(body=b"{}" * 1000, pause=0.05)
        ask(sessions, worker, root_id)
        until(lambda: any(asked.path == path for asked in server.asked))
        reading = worker._server
        assert reading
        begin = time.monotonic()
        worker.stop()
        assert time.monotonic() - begin < 10
        assert not reading.done
        assert reading._thread.daemon
    reading.join(30)
    assert reading.done
    assert (connection(sessions).last_read, connection(sessions).problem) == (None, None)


@pytest.mark.parametrize(
    ("identity", "age", "asks"),
    [
        (Identity.PENDING, 48, True),
        (Identity.UNKNOWN, 23, True),
        (Identity.UNKNOWN, 25, False),
        (Identity.KNOWN, 1, False),
    ],
)
def test_when_the_server_is_asked_again(
    films: Path,
    sessions: Sessions,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    identity: Identity,
    age: int,
    asks: bool,
) -> None:
    make_library(films, many(1))
    scan_before(sessions, add_root(sessions, films))
    clock = Clock()
    with sessions.begin() as db:
        changed = clock.now - timedelta(hours=age)
        db.execute(update(MediaFile).values(identity=identity, version_changed_at=changed))
    asked: list[datetime] = []
    monkeypatch.setattr(Worker, "_ask_server", lambda self, **how: asked.append(clock.now))
    worker = make_worker(sessions, tmp_path, clock)

    def follow() -> int:
        worker._follow_server()
        if worker._server:
            worker._server.join()
        return len(asked)

    assert follow() == asks
    clock.now += timedelta(minutes=9)
    assert follow() == asks
    clock.now += timedelta(minutes=2)
    assert follow() == 2 * asks


def test_files_that_become_due_while_pictures_are_fetched(
    films: Path, sessions: Sessions, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The server learns of a video only later. Pictures of the others must not keep it waiting."""
    monkeypatch.setattr(supervisor, "_PICTURES_AT_LEAST", 0.0)
    make_library(films, many(2))
    scan_before(sessions, add_root(sessions, films))
    clock = Clock()
    with sessions.begin() as db:
        db.execute(update(MediaFile).values(version_changed_at=clock.now))
    worker = make_worker(sessions, tmp_path, clock)
    readings: list[datetime] = []
    in_pictures, stopped = threading.Event(), threading.Event()

    def pictures(*args: object, stop: Callable[[], bool]) -> int:
        in_pictures.set()
        if len(readings) == 1:
            until(stop)
            stopped.set()
        return 0

    monkeypatch.setattr(supervisor, "open_stored", lambda *args: object())
    monkeypatch.setattr(supervisor, "read_catalog", lambda *args, **how: readings.append(clock.now))
    monkeypatch.setattr(supervisor, "refresh_artwork", pictures)
    worker._follow_server()
    assert in_pictures.wait(60)
    worker._follow_server()
    assert not worker._server_due
    clock.now += timedelta(minutes=11)
    worker._follow_server()
    assert stopped.wait(60)
    assert worker._server
    worker._server.join()
    worker._follow_server()
    worker._server.join()
    assert len(readings) == 2


def test_new_address_is_not_forgotten(
    sessions: Sessions, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It is entered while the worker looks whether the server may know more."""
    worker = make_worker(sessions, tmp_path)
    asked: list[bool] = []

    def look(*args: object) -> bool:
        worker.read_server()
        return False

    monkeypatch.setattr(supervisor, "_server_may_know_more", look)
    monkeypatch.setattr(Worker, "_ask_server", lambda self, **how: asked.append(True))
    worker._follow_server()
    if worker._server:
        worker._server.join()
    assert asked == [True]


def test_reading_asked_for_while_a_question_begins_is_not_forgotten(
    sessions: Sessions, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker = make_worker(sessions, tmp_path)
    asked: list[bool] = []

    def ask(self: Worker, *, ask_first: bool) -> None:
        asked.append(ask_first)

    monkeypatch.setattr(supervisor, "_short_problem", lambda db: ("No.", "refused"))
    monkeypatch.setattr(Worker, "_ask_server", ask)
    entered: list[str] = []
    real = Worker.__setattr__

    def enter(self: Worker, name: str, value: Any) -> None:
        if name in ("_server_due", "_question_due") and not value and not entered:
            entered.append(name)
            worker.read_server()
        real(self, name, value)

    monkeypatch.setattr(Worker, "__setattr__", enter)
    for _ in range(2):
        worker._follow_server()
        if worker._server:
            worker._server.join()
    assert asked == [True, False]


def test_log_names_no_path_when_pictures_cannot_be_stored(
    films: Path, sessions: Sessions, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: Any
) -> None:
    def fail(*args: object, **how: object) -> None:
        raise PermissionError(13, "Permission denied", "/config/artwork/1.jpg")

    add_root(sessions, films)
    monkeypatch.setattr(supervisor, "open_stored", lambda *args: object())
    monkeypatch.setattr(supervisor, "read_catalog", lambda *args, **how: None)
    monkeypatch.setattr(supervisor, "refresh_artwork", fail)
    worker = make_worker(sessions, tmp_path)
    worker._ask_server()
    [message] = [record.getMessage() for record in caplog.records if "ictures" in record.getMessage()]
    assert "Permission denied" in message
    assert "/config" not in message


def test_slow_reading_of_the_server_is_not_followed_by_another(
    films: Path, sessions: Sessions, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_library(films, many(1))
    scan_before(sessions, add_root(sessions, films))
    clock = Clock()
    worker = make_worker(sessions, tmp_path, clock)
    reading, go_on = threading.Event(), threading.Event()

    def read(*args: object, **how: object) -> None:
        reading.set()
        assert go_on.wait(60)

    monkeypatch.setattr(supervisor, "open_stored", lambda *args: object())
    monkeypatch.setattr(supervisor, "read_catalog", read)
    monkeypatch.setattr(supervisor, "refresh_artwork", lambda *args, **how: 0)
    worker._follow_server()
    assert reading.wait(60)
    clock.now += timedelta(minutes=11)
    worker._follow_server()
    assert not worker._server_due
    go_on.set()
    assert worker._server
    worker._server.join()


@pytest.fixture
def stepping(sessions: Sessions, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Stepping]:
    """A worker without its thread. Each call works until nothing is left."""
    monkeypatch.setattr(supervisor, "_SAVE_EVERY", 0.0)
    set_to(sessions, schedule="manual")
    clock = Clock()
    worker = make_worker(sessions, tmp_path, clock)

    def work() -> None:
        until(lambda: worker._step() and not progress_of(worker).evaluations and not worker._server)

    yield worker, clock, work
    worker._stopping.set()
    worker._finish()


def test_coverage_of_a_scanned_library(films: Path, sessions: Sessions, tmp_path: Path) -> None:
    die_hard(films)
    root_id = add_root(sessions, films)
    with sessions.begin() as db:
        make_first_profile(db)
    with media_server(sessions, "Die Hard (1988)/Die Hard (1988).mkv"), working(sessions, tmp_path) as worker:
        scan_once(sessions, worker, root_id)
        until(lambda: covered(sessions) == {"en": ("embedded", "present")})
        with sessions.begin() as db:
            profile = db.scalars(select(Profile)).one()
            rules = tuple(Rule(language, all_choices(language)) for language in ("es", "sv", "da"))
            save_policy(db, profile.id, Policy(rules, count_picture=False), version=profile.version)
        set_to(sessions, paused=True)
        worker.wake()
        until(idle(worker))
        assert covered(sessions) == {
            "es": ("missing", "picture_only"),
            "sv": ("external", "present"),
            "da": ("missing", "none"),
        }


def covered(sessions: Sessions) -> dict[str, tuple[str, str]]:
    with sessions() as db:
        return {row.language: (row.status, row.reason) for row in db.scalars(select(Coverage))}


def test_many_files_are_calculated_in_batches_that_let_others_write(
    films: Path, sessions: Sessions, stepping: Stepping, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker, _, _ = stepping
    make_library(films, many(5))
    scan_before(sessions, add_root(sessions, films))
    set_to(sessions, paused=True)
    real = supervisor.refresh
    monkeypatch.setattr(supervisor, "refresh", lambda db: real(db, limit=2))
    left_when_recorded: list[int] = []
    monkeypatch.setattr(
        supervisor, "record_day", lambda *args: left_when_recorded.append(progress_of(worker).evaluations)
    )
    assert [0 < worker._step() < 0.1 for _ in range(3)] == [True, True, False]
    assert left_when_recorded == [0]


def test_history_of_the_days(
    films: Path, sessions: Sessions, stepping: Stepping, zone: Callable[[str], None]
) -> None:
    zone("Europe/Stockholm")
    _, clock, work = stepping
    make_library(films, many(2))
    root_id = add_root(sessions, films)
    scan_before(sessions, root_id)
    set_to(sessions, paused=True)
    with sessions.begin() as db:
        make_first_profile(db)
        title = MediaTitle(kind="movie", name="Film", search_name="film", sort_name="film")
        db.add(title)
        db.flush()
        for file in db.scalars(select(MediaFile)).all():
            db.add(models.MediaFileTitle(media_file_id=file.id, title_id=title.id))
            file.identity = Identity.KNOWN

    def days() -> dict[str, int]:
        with sessions() as db:
            return {str(row.day): row.unknown + row.missing for row in db.scalars(select(CoverageDay))}

    def change(**values: object) -> None:
        with sessions.begin() as db:
            db.execute(update(MediaFile).values(**values, coverage_stale=True))

    work()
    assert days() == {"2026-06-10": 1}
    change(missing_since=clock.now)
    clock.now += timedelta(minutes=1)
    work()
    assert days() == {"2026-06-10": 1}
    clock.now += timedelta(minutes=5)
    work()
    assert days() == {}
    change(missing_since=None)
    clock.now += timedelta(minutes=6)
    work()
    assert days() == {"2026-06-10": 1}
    # Midnight in Stockholm is at 22:00 UTC.
    clock.now = datetime(2026, 6, 10, 21, 59, tzinfo=UTC)
    work()
    assert days() == {"2026-06-10": 1}
    clock.now = datetime(2026, 6, 10, 22, 1, tzinfo=UTC)
    work()
    assert days() == {"2026-06-10": 1, "2026-06-11": 1}


def test_nothing_is_recorded_while_there_is_work(
    films: Path, sessions: Sessions, probes: Probes, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorded: list[int] = []
    make_library(films, many(3))
    scan_before(sessions, add_root(sessions, films))
    with working(sessions, tmp_path) as worker:
        monkeypatch.setattr(supervisor, "record_day", lambda *args: recorded.append(len(probes.asked)))
        until(lambda: recorded)
        until(idle(worker))
    assert recorded == [3]


def test_day_without_a_root_is_recorded_once_all_are_there(
    films: Path, sessions: Sessions, stepping: Stepping
) -> None:
    """A root without files marks nothing when it returns or is removed."""
    _, clock, work = stepping
    root_id = add_root(sessions, films)
    with sessions.begin() as db:
        db.get_one(Root, root_id).health = Health.EMPTY
        today = datetime(2026, 6, 10, tzinfo=UTC).date()
        db.add(CoverageDay(day=today, kind=MediaKind.MOVIE, language="en", missing=1))

    def rows() -> int:
        with sessions() as db:
            return db.scalar(select(func.count(CoverageDay.id))) or 0

    work()
    assert rows() == 1
    with sessions.begin() as db:
        db.execute(delete(Root))
    clock.now += timedelta(minutes=6)
    work()
    assert rows() == 0


def test_a_removed_root_leaves_the_history_of_today(
    films: Path, sessions: Sessions, stepping: Stepping, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker, clock, work = stepping
    recorded: list[datetime] = []

    def record(*args: object) -> bool:
        recorded.append(clock.now)
        if len(recorded) == 2:
            # The owner removes another one while this one is left out.
            worker.record_again()
        return True

    monkeypatch.setattr(supervisor, "record_day", record)
    add_root(sessions, films)
    for asked in (False, True, False, False):
        if asked:
            worker.record_again()
        work()
        clock.now += timedelta(minutes=6)
    assert [str(at.time()) for at in recorded] == ["12:00:00", "12:06:00", "12:12:00"]


def test_old_events_and_unused_facts_are_deleted_once_a_day(sessions: Sessions, stepping: Stepping) -> None:
    _, clock, work = stepping

    def add(days: int) -> None:
        with sessions.begin() as db:
            at = clock.now - timedelta(days=days)
            db.add(Event(at=at, kind="added", actor=Actor.SCHEDULE, reason=str(days)))

    def left() -> list[str | None]:
        with sessions() as db:
            return list(db.scalars(select(Event.reason).order_by(Event.id)))

    with sessions.begin() as db:
        db.add(TrackFacts(key="unused", facts={}))
    for days in (366, 360, 0):
        add(days)
    work()
    assert left() == ["360", "0"]
    with sessions() as db:
        assert db.scalars(select(TrackFacts)).all() == []
    add(400)
    clock.now += timedelta(hours=1)
    work()
    assert left() == ["360", "0", "400"]
    clock.now += timedelta(days=1)
    work()
    assert left() == ["360", "0"]


def test_lost_mount_fails_no_file(films: Path, sessions: Sessions, probes: Probes, tmp_path: Path) -> None:
    make_library(films, {**many(60), "Film 000/Film 000.srt": b"x"})
    root_id = add_root(sessions, films)
    set_to(sessions, paused=True)
    away = films.with_name("away")

    def unmount(path: Path) -> None:
        if films.exists():
            films.rename(away)
        raise MediaError("Input/output error")

    with working(sessions, tmp_path) as worker:
        scan_id = ask(sessions, worker, root_id)
        until(lambda: state_of(sessions, scan_id) is ScanState.DONE)
        probes.act = unmount
        set_to(sessions, paused=False)
        worker.wake()
        until(idle(worker))
        assert len(probes.asked) < 10
        assert set(probe_states(sessions).values()) == {ProbeState.PENDING}
        with sessions() as db:
            assert db.get_one(Root, root_id).health is Health.UNAVAILABLE
            assert db.scalars(select(SubtitleFile.check_state)).one() is CheckState.PENDING

        away.rename(films)
        (films / "Film 000/Film 000.srt").unlink()
        probes.act = lambda path: None
        assert scan_once(sessions, worker, root_id).state is ScanState.DONE
    assert set(probe_states(sessions).values()) == {ProbeState.OK}


def test_a_healthy_folder_is_told_of_after_each_look(
    films: Path, sessions: Sessions, probes: Probes, tmp_path: Path
) -> None:
    make_library(films, many(3))
    root_id = add_root(sessions, films)
    away = films.with_name("away")
    told: list[int] = []
    config = Config(folder=tmp_path / "config", port=8383, web=None)
    set_to(sessions, schedule="manual")
    worker = Worker(sessions, config, clock=Clock(), on_healthy=told.append)
    worker.start()
    try:
        scan_once(sessions, worker, root_id)
        until(idle(worker))
        assert set(told) == {root_id}

        told.clear()
        films.rename(away)
        scan_once(sessions, worker, root_id)
        until(idle(worker))
        assert told == []

        away.rename(films)
        scan_once(sessions, worker, root_id)
        until(idle(worker))
        assert set(told) == {root_id}
    finally:
        worker.stop()


def test_changed_file_is_not_tried_in_a_loop(
    films: Path, sessions: Sessions, probes: Probes, tmp_path: Path
) -> None:
    make_library(films, many(3))
    root_id = add_root(sessions, films)
    probes.act = lambda path: later(path) if path.name == "Film 001.mkv" else None
    scan_before(sessions, root_id)
    with working(sessions, tmp_path) as worker:
        until(idle(worker))
        assert probe_states(sessions)["Film 001/Film 001.mkv"] is ProbeState.PENDING
        [held] = worker._probes.held
        assert worker.is_held(MediaFile, held)
        probes.act = lambda path: None
        later(films / "Film 002/Film 002.mkv")
        scan_once(sessions, worker, root_id)
        assert probes.asked.count("Film 001.mkv") == 2
        assert set(probe_states(sessions).values()) == {ProbeState.OK}
        assert not worker._probes.held


def test_file_that_a_scan_saw_change_during_its_probe_is_read_at_once(
    films: Path, sessions: Sessions, probes: Probes, tmp_path: Path
) -> None:
    make_library(films, many(1))
    root_id = add_root(sessions, films)

    def change(path: Path) -> None:
        if len(probes.asked) == 1:
            later(path)
            scan_before(sessions, root_id)

    probes.act = change
    scan_before(sessions, root_id)
    with working(sessions, tmp_path) as worker:
        until(idle(worker))
    assert len(probes.asked) == 2
    with sessions() as db:
        file = db.scalars(select(MediaFile)).one()
        assert (file.version, file.tracks_version, file.probe_state) == (2, 2, ProbeState.OK)


def test_unexpected_error_in_one_file(
    films: Path,
    sessions: Sessions,
    probes: Probes,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    make_library(films, many(5))
    root_id = add_root(sessions, films)

    def fail(path: Path) -> None:
        if path.name == "Film 002.mkv":
            raise KeyError("codec_type")

    probes.act = fail
    scan_before(sessions, root_id)
    with working(sessions, tmp_path) as worker:
        until(idle(worker))
        assert probes.asked.count("Film 002.mkv") == 1
    states = probe_states(sessions)
    assert states.pop("Film 002/Film 002.mkv") is ProbeState.PENDING
    assert set(states.values()) == {ProbeState.OK}
    assert [record.message for record in caplog.records if record.levelno >= logging.ERROR] == [
        "Reading a file failed"
    ]


def test_result_that_cannot_be_saved_spares_the_others(
    films: Path, sessions: Sessions, probes: Probes, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_library(films, many(5))
    root_id = add_root(sessions, films)
    real = supervisor.save_probe

    def save(db: Session, task: Any, outcome: Any) -> None:
        real(db, task, outcome)
        if task.file.path.name == "Film 002.mkv":
            raise ValueError("cannot be stored")

    monkeypatch.setattr(supervisor, "save_probe", save)
    scan_before(sessions, root_id)
    with working(sessions, tmp_path) as worker:
        until(idle(worker))
    states = probe_states(sessions)
    assert states.pop("Film 002/Film 002.mkv") is ProbeState.PENDING
    assert set(states.values()) == {ProbeState.OK}
    assert len(probes.asked) == 5


def test_busy_database_loses_no_result(
    films: Path, sessions: Sessions, probes: Probes, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_library(films, many(5))
    root_id = add_root(sessions, films)
    real = supervisor.save_probe
    refusals = iter(range(3))

    def save(db: Session, task: Any, outcome: Any) -> None:
        if next(refusals, None) is not None:
            raise OperationalError("UPDATE", {}, Exception("database is locked"))
        real(db, task, outcome)

    monkeypatch.setattr(supervisor, "save_probe", save)
    with working(sessions, tmp_path) as worker:
        scan_once(sessions, worker, root_id)
    assert set(probe_states(sessions).values()) == {ProbeState.OK}
    assert len(probes.asked) == 5


def test_unexpected_error_in_a_scan(
    films: Path, sessions: Sessions, probes: Probes, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_library(films, many(2))
    root_id = add_root(sessions, films)
    walked: list[str] = []

    def act(folder: Folder) -> None:
        if len(walked) == 2:
            raise ValueError("not foreseen")

    with watching_folders(walked, act), working(sessions, tmp_path) as worker:
        failed = scan_once(sessions, worker, root_id)
        assert (failed.state, failed.error) == (
            ScanState.FAILED,
            "The scan ended because of an unexpected error.",
        )
        assert scan_once(sessions, worker, root_id).state is ScanState.DONE


def test_scan_of_a_busy_database_is_continued(
    films: Path, sessions: Sessions, probes: Probes, tmp_path: Path
) -> None:
    make_library(films, many(3))
    root_id = add_root(sessions, films)
    walked: list[str] = []

    def act(folder: Folder) -> None:
        if len(walked) == 3:
            raise OperationalError("UPDATE", {}, Exception("database is locked"))

    with watching_folders(walked, act), working(sessions, tmp_path) as worker:
        assert scan_once(sessions, worker, root_id).state is ScanState.DONE
    assert walked == ["", "Film 000", "Film 001", "Film 001", "Film 002"]


def test_paused(films: Path, sessions: Sessions, probes: Probes, tmp_path: Path) -> None:
    make_library(films, many(2))
    root_id = add_root(sessions, films)
    other = add_root(sessions, make_library(tmp_path / "other", many(1)))
    set_to(sessions, paused=True)
    scheduled = ask(sessions, None, other, Actor.SCHEDULE)
    with working(sessions, tmp_path) as worker:
        scan_id = ask(sessions, worker, root_id)
        until(lambda: state_of(sessions, scan_id) is ScanState.DONE)
        until(lambda: worker._scan is None)
        assert state_of(sessions, scheduled) is ScanState.QUEUED
        assert probes.asked == []
        assert ask(sessions, worker, other) == scheduled
        until(lambda: state_of(sessions, scheduled) is ScanState.DONE)
        assert probes.asked == []
        set_to(sessions, paused=False)
        worker.wake()
        until(idle(worker))
    assert len(probes.asked) == 3


def test_pausing_interrupts_a_scheduled_scan(
    films: Path, sessions: Sessions, probes: Probes, tmp_path: Path
) -> None:
    make_library(films, many(4))
    scan_id = ask(sessions, None, add_root(sessions, films), Actor.SCHEDULE)
    walked: list[str] = []
    reached, go_on = threading.Event(), threading.Event()

    def act(folder: Folder) -> None:
        if folder.path.name == "Film 001":
            reached.set()
            assert go_on.wait(60)

    with watching_folders(walked, act), working(sessions, tmp_path) as worker:
        assert reached.wait(60)
        set_to(sessions, paused=True)
        worker.wake()
        until(lambda: worker._paused)
        go_on.set()
        until(lambda: worker._scan is None)
        assert state_of(sessions, scan_id) is ScanState.RUNNING
        set_to(sessions, paused=False)
        worker.wake()
        until(idle(worker))
    assert state_of(sessions, scan_id) is ScanState.DONE
    assert walked == ["", *(f"Film {n:03}" for n in range(4))]


def test_owner_stops_a_scan(films: Path, sessions: Sessions, probes: Probes, tmp_path: Path) -> None:
    make_library(films, many(4))
    root_id = add_root(sessions, films)
    walked: list[str] = []

    def act(folder: Folder) -> None:
        if folder.path.name == "Film 001" and len(walked) == 3:
            with sessions.begin() as db:
                stop_scan(db, db.scalars(select(Scan.id)).one())

    with watching_folders(walked, act), working(sessions, tmp_path) as worker:
        stopped = scan_once(sessions, worker, root_id)
        assert (stopped.state, stopped.files_seen) == (ScanState.STOPPED, 1)
        assert stopped.finished
        assert len(probe_states(sessions)) == 1
        until(lambda: worker._scan is None)
        done = scan_once(sessions, worker, root_id)
        assert (done.state, done.files_seen) == (ScanState.DONE, 4)
        assert done.id != stopped.id


def test_owner_confirms_a_sharp_drop(films: Path, sessions: Sessions, probes: Probes, tmp_path: Path) -> None:
    make_library(films, many(40))
    root_id = add_root(sessions, films)
    with working(sessions, tmp_path) as worker:
        scan_once(sessions, worker, root_id)
        for n in range(15):
            (films / f"Film {n:03}/Film {n:03}.mkv").unlink()
        assert scan_once(sessions, worker, root_id).state is ScanState.NEEDS_CONFIRMATION
        done = scan_once(sessions, worker, root_id, accept_changes=True)
        assert (done.state, done.missing) == (ScanState.DONE, 15)


def test_requests_for_a_busy_root(films: Path, sessions: Sessions) -> None:
    root_id = add_root(sessions, films)
    first = ask(sessions, None, root_id, Actor.SCHEDULE)
    assert ask(sessions, None, root_id, Actor.SCHEDULE) == first
    with sessions.begin() as db:
        assert next_scan(db, paused=True) is None
        db.get_one(Scan, first).state = ScanState.RUNNING
    assert ask(sessions, None, root_id) == first
    with sessions() as db:
        waiting = next_scan(db, paused=True)
        assert waiting
        assert (waiting.id, waiting.started_by) == (first, Actor.OWNER)
    second = ask(sessions, None, root_id, accept_changes=True)
    assert second != first
    assert ask(sessions, None, root_id, accept_changes=True) == second
    with sessions() as db:
        assert not db.get_one(Scan, first).accept_changes
        assert db.get_one(Scan, second).accept_changes
        waiting = next_scan(db, paused=False)
        assert waiting
        assert waiting.id == first


def test_requests_for_single_folders(films: Path, sessions: Sessions) -> None:
    root_id = add_root(sessions, films)
    with sessions.begin() as db:
        first = request_scan(db, root_id, Actor.OWNER, folders=["B"])
        assert request_scan(db, root_id, Actor.OWNER, folders=["A"]) is first
        assert first.folders == ["A", "B"]
        first.state = ScanState.RUNNING
        db.flush()
        second = request_scan(db, root_id, Actor.OWNER, folders=["A"])
        assert (second is first, second.folders) == (False, ["A"])
        # The whole folder has them too.
        assert request_scan(db, root_id, Actor.OWNER) is second
        assert second.folders is None
        assert request_scan(db, root_id, Actor.OWNER, folders=["C"]) is second
        assert second.folders is None


def test_a_folder_that_the_schedule_adds_leaves_a_scan_the_owners(films: Path, sessions: Sessions) -> None:
    root_id = add_root(sessions, films)
    with sessions.begin() as db:
        first = request_scan(db, root_id, Actor.OWNER, folders=["B"])
        assert request_scan(db, root_id, Actor.SCHEDULE, folders=["A"]) is first
        assert (first.started_by, first.folders) == (Actor.OWNER, ["A", "B"])


def test_a_scan_of_one_folder_does_not_stand_for_the_nightly_one(films: Path, sessions: Sessions) -> None:
    root_id = add_root(sessions, films)
    with sessions.begin() as db:
        scan = request_scan(db, root_id, Actor.OWNER, folders=["A"])
        scan.state, scan.started = ScanState.DONE, NOON
        db.flush()
        queue_due(db, Settings(), NOON)
        [queued] = db.scalars(select(Scan).where(Scan.state == ScanState.QUEUED))
        assert queued.folders is None


@pytest.mark.parametrize("meanwhile", ["claimed", "requested"])
def test_request_while_another_thread_writes(
    films: Path, sessions: Sessions, tmp_path: Path, meanwhile: str
) -> None:
    """Whatever comes in between, the owner's answer waits in a scan, and no second one is queued."""
    root_id = add_root(sessions, films)
    database = tmp_path / "config/submon.db"

    def act() -> None:
        statement = (
            "UPDATE scan SET state = 'running'"
            if meanwhile == "claimed"
            else "INSERT INTO scan SELECT * FROM template"
        )
        # Refused where nobody else can write any more.
        with (
            contextlib.closing(sqlite3.connect(database, timeout=0)) as other,
            suppress(sqlite3.OperationalError),
            other,
        ):
            other.execute(statement)

    if meanwhile == "requested":
        ask(sessions, None, root_id, Actor.SCHEDULE)
        with sessions.begin() as db:
            db.execute(sa.text("CREATE TABLE template AS SELECT * FROM scan"))
    for number in range(1, 20):
        with sessions.begin() as db:
            db.execute(delete(Scan))
        if meanwhile == "claimed":
            ask(sessions, None, root_id, Actor.SCHEDULE)
        with before_statement(sessions, number, act) as seen:
            ask(sessions, None, root_id, accept_changes=True)
        with sessions() as db:
            queued = db.scalars(select(Scan).where(Scan.state == ScanState.QUEUED)).all()
            assert [scan.accept_changes for scan in queued] == [True], seen
        if len(seen) < number:
            break
    assert 2 < number < 19


def test_request_does_not_trust_a_scan_that_was_loaded_before(films: Path, sessions: Sessions) -> None:
    root_id = add_root(sessions, films)
    scan_id = ask(sessions, None, root_id)
    with sessions() as db:
        loaded = db.get_one(Scan, scan_id)
        assert loaded.state is ScanState.QUEUED
        with sessions.begin() as other:
            other.get_one(Scan, scan_id).state = ScanState.RUNNING
        assert request_scan(db, root_id, Actor.OWNER, accept_changes=True).id != scan_id


def test_settings_that_make_no_sense(sessions: Sessions) -> None:
    with sessions() as db:
        assert read_settings(db) == Settings(4, 4, "nightly", False)
    set_to(
        sessions, probe_workers=16, language_workers=8, schedule="manual", paused=True, timing_check="never"
    )
    with sessions() as db:
        assert read_settings(db) == Settings(16, 8, "manual", True, "never")
    for values in (
        {"probe_workers": 17, "language_workers": 9, "schedule": "hourly", "paused": 2, "timing_check": True},
        {"probe_workers": 0, "language_workers": True, "schedule": None, "paused": "no"},
        {"probe_workers": "4", "language_workers": 2.5, "schedule": ["manual"], "paused": None},
    ):
        set_to(sessions, **values)
        with sessions() as db:
            assert read_settings(db) == Settings(4, 4, "nightly", False)


@pytest.fixture
def zone(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[str], None]]:
    def use(name: str) -> None:
        monkeypatch.setenv("TZ", name)
        time.tzset()

    yield use
    monkeypatch.undo()
    time.tzset()


@pytest.mark.parametrize(
    ("name", "first", "days", "expected"),
    [
        # The clocks go forward in the night to 29 March, and back in the night to 25 October.
        ("Europe/Stockholm", "2026-03-28", 3, ["28T03:00", "29T02:00", "30T02:00"]),
        ("Europe/Stockholm", "2026-10-24", 3, ["24T02:00", "25T03:00", "26T03:00"]),
        # Here 04:00 itself is skipped, and in the other case it comes twice.
        ("XXX-1YYY,M3.5.0/4,M10.5.0/4", "2026-03-28", 3, ["28T03:00", "29T03:00", "30T02:00"]),
        ("XXX-1YYY,M3.5.0/4,M10.5.0/5", "2026-10-24", 3, ["24T02:00", "25T02:00", "26T03:00"]),
    ],
)
def test_nightly_across_a_daylight_saving_change(
    films: Path,
    sessions: Sessions,
    zone: Callable[[str], None],
    name: str,
    first: str,
    days: int,
    expected: list[str],
) -> None:
    zone(name)
    root_id = add_root(sessions, films)
    begin = datetime.fromisoformat(f"{first}T00:00:00Z")
    with sessions.begin() as db:
        db.add(
            Scan(
                root_id=root_id, started_by="owner", state=ScanState.DONE, started=begin - timedelta(hours=1)
            )
        )
    started = []
    for minutes in range(0, days * 24 * 60, 10):
        now = begin + timedelta(minutes=minutes)
        with sessions.begin() as db:
            queue_due(db, Settings(), now)
            for scan in db.scalars(select(Scan).where(Scan.state == ScanState.QUEUED)):
                scan.state, scan.started = ScanState.DONE, now
                started.append(f"{now:%dT%H:%M}")
    assert started == expected


def test_schedule(films: Path, sessions: Sessions, zone: Callable[[str], None]) -> None:
    zone("Europe/Stockholm")
    root_id = add_root(sessions, films)
    clock = datetime(2026, 6, 10, 9, tzinfo=UTC)

    def due(schedule: str, now: datetime, *, paused: bool = False) -> int:
        """How many scans it queues. They are done at once."""
        with sessions.begin() as db:
            queue_due(db, Settings(schedule=schedule, paused=paused), now)
            queued = db.scalars(select(Scan).where(Scan.state == ScanState.QUEUED)).all()
            for scan in queued:
                scan.state, scan.started = ScanState.FAILED, now
            return len(queued)

    assert due("manual", clock) == due("nightly", clock, paused=True) == 0
    # A start in the morning makes up for the night, once.
    assert due("nightly", clock) == 1
    assert due("nightly", clock + timedelta(minutes=1)) == 0
    assert due("nightly", datetime(2026, 6, 11, 1, 59, tzinfo=UTC)) == 0
    assert due("nightly", datetime(2026, 6, 14, 2, tzinfo=UTC)) == 1
    clock = datetime(2026, 6, 14, 2, tzinfo=UTC)
    assert due("six_hours", clock + timedelta(hours=5, minutes=59)) == 0
    assert due("six_hours", clock + timedelta(hours=6, minutes=1)) == 1

    clock = datetime(2026, 6, 20, 2, tzinfo=UTC)
    with sessions.begin() as db:
        active = request_scan(db, root_id, Actor.OWNER)
        for state in (ScanState.QUEUED, ScanState.RUNNING):
            active.state = state
            db.flush()
            queue_due(db, Settings(), clock)
            assert len(db.scalars(select(Scan).where(Scan.state.in_(("queued", "running")))).all()) == 1


def test_scan_from_the_future_does_not_silence_the_schedule(films: Path, sessions: Sessions) -> None:
    root_id = add_root(sessions, films)
    with sessions.begin() as db:
        future = NOON + timedelta(days=300)
        db.add(Scan(root_id=root_id, started_by=Actor.OWNER, state=ScanState.DONE, started=future))
        db.flush()
        queue_due(db, Settings(), NOON)
        assert db.scalars(select(Scan.state).order_by(Scan.id)).all() == [ScanState.DONE, ScanState.QUEUED]


def test_scan_stopped_before_it_began_does_not_come_back(films: Path, sessions: Sessions) -> None:
    add_root(sessions, films)
    with sessions.begin() as db:
        queue_due(db, Settings(), datetime.now(UTC))
        end_scan(db, db.scalars(select(Scan.id)).one(), ScanState.STOPPED)
        queue_due(db, Settings(), datetime.now(UTC))
        assert db.scalars(select(Scan.state)).all() == [ScanState.STOPPED]


def test_last_due_of_a_manual_schedule() -> None:
    assert last_due("manual", NOON) is None


def test_scheduled_scan_runs(films: Path, sessions: Sessions, probes: Probes, tmp_path: Path) -> None:
    make_library(films, many(2))
    add_root(sessions, films)
    with working(sessions, tmp_path, lambda: datetime.now(UTC), schedule="nightly") as worker:
        until(lambda: probe_states(sessions))
        until(idle(worker))
    with sessions() as db:
        [scan] = db.scalars(select(Scan)).all()
        assert (scan.state, scan.started_by) == (ScanState.DONE, Actor.SCHEDULE)


def test_names_of_tracks_are_read_outside_the_transaction(
    films: Path, sessions: Sessions, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The thread that saves holds back all others that write."""
    die_hard(films)
    scan_before(sessions, add_root(sessions, films))
    readers: list[threading.Thread] = []
    real = tracks.stated_language

    def read(tag: str | None, title: str | None) -> str | None:
        readers.append(threading.current_thread())
        return real(tag, title)

    monkeypatch.setattr(tracks, "stated_language", read)
    with working(sessions, tmp_path) as worker:
        until(idle(worker))
        assert readers
        assert worker._thread not in readers
