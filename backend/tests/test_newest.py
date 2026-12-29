"""New videos are noticed by what the media server added last, without reading all folders."""

import os
import unicodedata
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from gen.library import make_library
from library_db import add_root, opened
from submon.config import Config
from submon.db.models import Actor, MediaFile, Root, Scan, ScanState
from submon.library import scan as scanning
from submon.library.newest import folders_to_scan
from submon.servers.base import Library, Newest, ServerError
from submon.worker import supervisor
from submon.worker.schedule import request_scan
from submon.worker.supervisor import Worker

type Sessions = sessionmaker[Session]

KNOWN = Newest("/data/films/Old/Old.mkv", 5)
NEW = Newest("/data/films/New (2026)/New (2026).mkv", 7)


@pytest.fixture
def sessions(tmp_path: Path) -> Iterator[Sessions]:
    with opened(tmp_path / "config") as factory:
        yield factory


@pytest.fixture
def root_id(sessions: Sessions, tmp_path: Path) -> int:
    """Switched on, with one video that was scanned."""
    films = tmp_path / "films"
    films.mkdir()
    make_library(films, {"Old/Old.mkv": b"video"})
    id = add_root(sessions, films, exclusions=("Extras",))
    with sessions.begin() as db:
        scan = request_scan(db, id, Actor.OWNER).id
    scanning.run_scan(sessions, scan, stop=lambda: False)
    with sessions.begin() as db:
        db.execute(update(Root).values(automatic_since=datetime.now(UTC)))
    return id


def folders(sessions: Sessions, *listed: Newest) -> list[str]:
    with sessions() as db:
        return sorted(folders_to_scan(db, db.scalars(select(Root)).one(), listed))


@pytest.mark.usefixtures("root_id")
def test_which_folders_have_something_new(sessions: Sessions) -> None:
    assert folders(sessions, KNOWN, Newest(KNOWN.file, None)) == []
    assert folders(sessions, KNOWN, NEW) == ["New (2026)"]
    assert folders(sessions, Newest(KNOWN.file, 6)) == ["Old"]
    assert folders(sessions, Newest("/data/films/a.mkv", 1)) == ["."]
    left_out = "/data/films/Extras/a.mkv", "/data/films/New/a.txt", "/elsewhere/a.mkv"
    assert folders(sessions, *(Newest(file, 1) for file in left_out)) == []


@pytest.mark.usefixtures("root_id")
def test_one_that_is_gone_or_written_in_another_form(sessions: Sessions) -> None:
    name = "Amélie/Amélie.mkv"
    with sessions.begin() as db:
        db.execute(update(MediaFile).values(raw_path=os.fsencode(unicodedata.normalize("NFD", name))))
    listed = Newest(f"/data/films/{unicodedata.normalize('NFC', name)}", 5)
    assert folders(sessions, listed) == []
    with sessions.begin() as db:
        db.execute(update(MediaFile).values(missing_since=datetime.now(UTC)))
    assert folders(sessions, listed) == ["Amélie"]


class Server:
    def __init__(self) -> None:
        self.listed = [NEW, KNOWN]
        self.asked: list[str] = []
        self.problem: ServerError | None = None

    def newest(self, library: Library, most: int = 100) -> list[Newest]:
        self.asked.append(library.id)
        if self.problem:
            raise self.problem
        return self.listed


class Follower:
    def __init__(self, sessions: Sessions, folder: Path) -> None:
        self.now = datetime.now(UTC)
        config = Config(folder=folder, port=8383, web=None)
        self.worker = Worker(sessions, config, clock=lambda: self.now)
        self._sessions = sessions

    def later(self, minutes: float) -> list[tuple[ScanState, list[str] | None, Actor]]:
        """The scans of single folders after so many minutes."""
        self.now += timedelta(minutes=minutes)
        self.worker._follow_newest()
        if self.worker._newest:
            self.worker._newest.join()
            assert self.worker._newest.error is None
        with self._sessions() as db:
            scans = db.scalars(select(Scan).where(Scan.folders.is_not(None)).order_by(Scan.id))
            return [(scan.state, scan.folders, scan.started_by) for scan in scans]


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Server:
    fake = Server()
    monkeypatch.setattr(supervisor, "open_stored", lambda *args: fake)
    return fake


@pytest.fixture
def follower(sessions: Sessions, tmp_path: Path, root_id: int) -> Follower:
    return Follower(sessions, tmp_path / "config")


def test_only_the_folder_of_a_new_video_is_scanned(follower: Follower, server: Server) -> None:
    assert follower.later(0) == [(ScanState.QUEUED, ["New (2026)"], Actor.SCHEDULE)]
    assert server.asked == ["1"]


def test_the_server_is_asked_every_five_minutes(follower: Follower, server: Server) -> None:
    follower.later(0)
    follower.later(4)
    assert len(server.asked) == 1
    follower.later(1)
    assert len(server.asked) == 2


def test_what_no_scan_finds_is_not_looked_for_every_time(
    follower: Follower, server: Server, sessions: Sessions
) -> None:
    def finish() -> None:
        with sessions.begin() as db:
            db.execute(update(Scan).values(state=ScanState.DONE))

    assert len(follower.later(0)) == 1
    finish()
    assert len(follower.later(30)) == 1
    server.listed = [Newest(NEW.file, 8), KNOWN]
    assert len(follower.later(5)) == 2
    finish()
    server.listed = [NEW, KNOWN]
    assert len(follower.later(24)) == 2
    assert len(follower.later(5)) == 3


def test_nobody_is_asked_without_the_switch(follower: Follower, server: Server, sessions: Sessions) -> None:
    with sessions.begin() as db:
        db.execute(update(Root).values(automatic_since=None))
    assert follower.later(0) == []
    assert server.asked == []


def test_nobody_is_asked_while_paused(follower: Follower, server: Server) -> None:
    follower.worker._paused = True
    assert follower.later(0) == []
    assert server.asked == []


def test_a_server_that_is_away_changes_nothing(follower: Follower, server: Server) -> None:
    server.problem = ServerError("unreachable", "away")
    assert follower.later(0) == []
    server.problem = None
    assert len(follower.later(5)) == 1
