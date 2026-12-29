import logging
import re
import threading
from collections.abc import Collection, Iterator, Sequence
from pathlib import Path
from time import monotonic
from typing import Annotated, Protocol

from fastapi import Depends, Request
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from submon.api.errors import ApiError
from submon.config import Config
from submon.db.engine import one_moment, open_database
from submon.db.migrate import MigrationFailed, migrate
from submon.db.models import MediaServer, Root
from submon.downloads import run
from submon.downloads.queue import Downloads
from submon.downloads.search import Results
from submon.downloads.sites import Sites
from submon.library.roots import WriteProblem
from submon.profiles.assign import make_first_profile
from submon.providers.sites import OPENSUBTITLES, SITES, Site
from submon.secrets_store import KeyUnusable, Vault, read_key
from submon.servers.base import lost_token
from submon.watch.clips import Clips
from submon.worker.supervisor import Worker

_log = logging.getLogger(__name__)

API = "/api/v1"

_STOP_LIMIT = 20.0

MOST_SESSIONS = 10
"""Requests that hold a `Database` at the same time. The others wait without a thread or a connection.

FastAPI validates what a handler returns in one of AnyIO's 40 threads, while the session is still open. This
must stay below those 40, or all of them wait for a connection that only a free thread can give back. It must
also stay below the 15 connections of SQLAlchemy's pool, because the check for a session and the worker
use that pool too.
"""


class Files(run.Files, Protocol):
    """What the API may have done to the files of a library. It comes from outside, see `create_app`."""

    def why_not_writable(self, root_id: int, place: Path) -> WriteProblem | None: ...

    def start(self, root_ids: Collection[int]) -> None: ...

    def open_work(self, root_id: int) -> int: ...

    def recover(self, root_id: int) -> int: ...

    def recover_soon(self, root_id: int) -> None: ...

    def give_up(self, root_id: int) -> Collection[str] | None: ...

    def take_back(self, root_id: int, given_up: Collection[str]) -> None: ...


class Service:
    """The database and the worker behind the API. They start while the API answers already."""

    sessions: sessionmaker[Session]
    worker: Worker
    sites: Sites
    results: Results
    clips: Clips

    def __init__(
        self, config: Config, *, worker: bool, files: Files | None = None, sites: Sequence[Site] = SITES
    ) -> None:
        self._config = config
        self._sites = sites
        self._files = files
        self._downloads: Downloads | None = None
        self._with_worker = worker
        self._working = False
        self._stopping = threading.Event()
        # An upgrade can take long, and it is safe to end the process during one.
        self._thread = threading.Thread(target=self._run, name="start", daemon=True)
        self._problem: tuple[str, str, bool] | None = ("starting", "SubMon is starting.", True)

    def start(self) -> None:
        self._thread.start()

    def wait(self, timeout: float) -> None:
        """Until it has started or failed."""
        self._thread.join(timeout)

    def stop(self) -> None:
        deadline = monotonic() + _STOP_LIMIT
        self._stopping.set()
        self._thread.join(_STOP_LIMIT)
        if self._working:
            self.clips.stop(max(0.1, deadline - monotonic()))
            self.worker.stop(max(0.1, deadline - monotonic()))
        if not self._thread.is_alive() and hasattr(self, "sessions"):
            self.sessions.kw["bind"].dispose()

    @property
    def files(self) -> Files:
        if self._files is None:
            raise RuntimeError("this SubMon was started without a way to change files")
        return self._files

    @property
    def has_downloads(self) -> bool:
        return self._downloads is not None

    @property
    def downloads(self) -> Downloads:
        if self._downloads is None:
            raise RuntimeError("this SubMon was started without a way to change files")
        return self._downloads

    def check_ready(self) -> None:
        # Read once: the thread that starts SubMon can clear it at any time.
        if problem := self._problem:
            code, message, retryable = problem
            raise ApiError(503, code, message, retryable)

    def _run(self) -> None:
        try:
            migrate(self._config)
            self.sessions = open_database(self._config.database, Vault(read_key(self._config)))
            with self.sessions.begin() as db:
                make_first_profile(db)
                _note_lost_tokens(db)
                roots = db.scalars(select(Root.id)).all()
            app_keys = {OPENSUBTITLES.id: self._config.opensubtitles_key}
            self.sites = Sites(self.sessions, app_keys, self._sites)
            self.results = Results(self.sessions, self.sites)
            self.clips = Clips(self.sessions, self._config.clips)
            if self._files:
                self._files.start(roots)
                self._downloads = Downloads(
                    *(self.sessions, self.sites, self.results, self._files),
                    on_change=lambda: self.worker.wake(),
                )
                self.worker = Worker(
                    self.sessions,
                    self._config,
                    on_healthy=self._files.recover_soon,
                    downloads=self._downloads,
                )
            else:
                self.worker = Worker(self.sessions, self._config)
            if self._with_worker and not self._stopping.is_set():
                self.worker.start()
                self.clips.start()
                self._working = True
        except MigrationFailed as error:
            _log.error("SubMon could not start: %s", error, exc_info=error)
            self._problem = "migration_failed", _without_folder(str(error), self._config), False
        except KeyUnusable as error:
            _log.error("SubMon could not start: %s", error, exc_info=error)
            self._problem = "key_unusable", _without_folder(str(error), self._config), False
        except Exception as error:
            _log.error("SubMon could not start", exc_info=error)
            message = "SubMon could not start. Its log has the details."
            self._problem = "start_failed", message, False
        else:
            self._problem = None


def _note_lost_tokens(db: Session) -> None:
    """Otherwise the owner would only learn of them when the server is read the next time."""
    for server in db.scalars(select(MediaServer)):
        if server.token is None:
            error = lost_token()
            server.note(error)
            _log.warning("%s", error)


def _without_folder(message: str, config: Config) -> str:
    folder = re.escape(str(config.folder))
    return re.sub(rf" {folder}(?=[:.\s])", "", re.sub(rf"{folder}/+", "", message))


def _database(request: Request) -> Iterator[Session]:
    service: Service = request.app.state.service
    with service.sessions() as db:
        yield db
        db.commit()


def _worker(request: Request) -> Worker:
    service: Service = request.app.state.service
    return service.worker


def _downloads(request: Request) -> Downloads:
    service: Service = request.app.state.service
    return service.downloads


# The default scope would commit after the answer is sent, which could then report what was not stored.
# Every route shares the limit because it shares this `Depends` object.
Database = Annotated[Session, Depends(_database, scope="function", max_concurrency=MOST_SESSIONS)]
"""One for each request. It is committed when the handler returns and rolled back when it raises."""


def _snapshot(db: Database) -> Iterator[Session]:
    with one_moment(db):
        yield db


Snapshot = Annotated[Session, Depends(_snapshot, scope="function")]
"""For routes that only read: the parts of their answer are all from the same moment."""

Background = Annotated[Worker, Depends(_worker)]
"""Call `db.commit()` before `wake()`, or the worker may look too early."""

Queue = Annotated[Downloads, Depends(_downloads)]
