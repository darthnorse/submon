import contextlib
import fcntl
import os
import re
import sqlite3
import tempfile
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from itertools import zip_longest
from pathlib import Path
from typing import Any

from alembic import command
from alembic.config import Config as AlembicConfig
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import URL, Connection, Engine, create_engine, event
from sqlalchemy.exc import DBAPIError
from sqlalchemy.pool import NullPool

from submon.config import Config
from submon.db.engine import make_private
from submon.secrets_store import prepare_key

MIGRATIONS = Path(__file__).parent / "migrations"
_LOCK_WAIT = 30.0
_TURN_WAIT = 60.0
_HALF_MADE = r"-(manual|upgrade)-\d{8}T\d{12}Z(-\w+-to-\w+)?\.partial(-journal|-wal|-shm)?"


class MigrationFailed(Exception):
    pass


def head_revision() -> str:
    head = ScriptDirectory.from_config(_alembic()).get_current_head()
    if head is None:
        raise MigrationFailed("this installation has no migrations")
    return head


def migrate(config: Config) -> None:
    """Makes everything in the config folder ready. Raises MigrationFailed or KeyUnusable."""
    _check_writable(config.folder)
    with _alone(config.folder):
        prepare_key(config)
        _remove_half_made(config)
        _migrate(config)


def _migrate(config: Config) -> None:
    database = config.database
    existed = database.is_file() and database.stat().st_size > 0
    head = head_revision()
    try:
        make_private(database)
    except OSError as error:
        raise MigrationFailed(
            f"{database} can be read by others, and that could not be changed: {error.strerror}. "
            f"It holds the media server's token. Check its owner and permissions."
        ) from error
    engine = _engine(database)
    saved: Path | None = None
    try:
        with engine.connect() as connection:
            current = MigrationContext.configure(connection).get_current_revision()
        if current == head:
            return
        alembic = _alembic()
        known = {script.revision for script in ScriptDirectory.from_config(alembic).walk_revisions()}
        if current is not None and current not in known:
            raise MigrationFailed(
                f"{database} was written by a newer version of SubMon (revision {current}). Nothing was "
                f"changed. Run that version again, or restore a backup from {config.backups}."
            )
        with engine.begin() as connection:
            # Taken before the backup, so that the backup holds everything others wrote.
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            if existed:
                saved = _upgrade_backup(database, config.backups, f"{current}-to-{head}")
            alembic.attributes["connection"] = connection
            with _one_transaction(connection):
                command.upgrade(alembic, "head")
            if connection.exec_driver_sql("PRAGMA foreign_key_check").first():
                raise MigrationFailed("the upgrade left rows that point at nothing")
    except Exception as error:
        if saved is None and isinstance(error, MigrationFailed):
            raise
        backup = f" A backup is at {saved}." if saved else ""
        # SQLAlchemy would add the statement.
        reason = error.orig if isinstance(error, DBAPIError) else error
        raise MigrationFailed(
            f"Could not upgrade {database}: {reason}. Nothing was changed.{backup}"
        ) from error
    finally:
        engine.dispose()
    if saved is not None:
        with contextlib.suppress(OSError):
            _prune(config.backups, f"{database.stem}-upgrade-*.db", saved)


@contextlib.contextmanager
def _alone(folder: Path) -> Iterator[None]:
    """Lets one process at a time upgrade. The others wait, and then find the work done."""
    # Never deleted: a process could be waiting for the deleted file while another locks a new one.
    path = folder / "upgrade.lock"
    try:
        file = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    except OSError as error:
        raise MigrationFailed(f"Cannot open {path}: {error.strerror}.") from error
    try:
        _lock(file, path)
        yield
    finally:
        os.close(file)


def _lock(file: int, path: Path) -> None:
    deadline = time.monotonic() + _TURN_WAIT
    while True:
        try:
            return fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if time.monotonic() > deadline:
                raise MigrationFailed(
                    f"Another SubMon has been upgrading the database for more than {_TURN_WAIT:.0f} seconds. "
                    f"Start again when it is done. It holds {path}."
                ) from None
            time.sleep(0.1)
        except OSError as error:
            raise MigrationFailed(f"Cannot lock {path}: {error.strerror}.") from error


@contextlib.contextmanager
def _one_transaction(connection: Connection) -> Iterator[None]:
    """Refuses a migration that commits by itself: what it did until then could not be rolled back."""
    database: Any = connection.connection.driver_connection

    def judge(action: int, *details: object) -> int:
        return sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_TRANSACTION else sqlite3.SQLITE_OK

    database.set_authorizer(judge)
    try:
        yield
    finally:
        database.set_authorizer(None)


def backup(database: Path, folder: Path, *, keep: int = 5) -> Path:
    """A backup the owner asked for. Upgrades never remove it."""
    if not database.is_file():
        raise FileNotFoundError(f"no database at {database}")
    target = _snapshot(database, folder, "manual")
    _prune(folder, f"{database.stem}-manual-*.db", target, keep=keep)
    return target


def _upgrade_backup(database: Path, folder: Path, step: str) -> Path:
    """An upgrade that keeps failing gets one backup, not one for every start."""
    for saved in sorted(folder.glob(f"{database.stem}-upgrade-*-{step}.db"), reverse=True):
        if _same_content(saved, database):
            return saved
    return _snapshot(database, folder, "upgrade", f"-{step}")


def _snapshot(database: Path, folder: Path, kind: str, suffix: str = "") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{database.stem}-{kind}-{datetime.now(UTC):%Y%m%dT%H%M%S%fZ}{suffix}.db"
    partial = target.with_suffix(".partial")
    try:
        _copy(database, partial)
        partial.replace(target)
    finally:
        partial.unlink(missing_ok=True)
    return target


def _remove_half_made(config: Config) -> None:
    """Removes what is left of backups that were interrupted."""
    form = re.compile(re.escape(config.database.stem) + _HALF_MADE)
    with contextlib.suppress(OSError):
        for path in config.backups.iterdir():
            # Only upgrades wait for their turn, so a recent backup of the owner's may still be in the making.
            if (found := form.fullmatch(path.name)) and (
                found[1] == "upgrade" or time.time() - path.stat().st_mtime > 3600
            ):
                path.unlink()


def _prune(folder: Path, pattern: str, newest: Path, *, keep: int = 5) -> None:
    # The one just used is kept whatever its name sorts as: the clock may have moved, or it may be reused.
    older = sorted(path for path in folder.glob(pattern) if path != newest)
    for path in older[: max(0, len(older) - keep + 1)]:
        path.unlink()


def _check_writable(folder: Path) -> None:
    try:
        folder.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile(dir=folder):
            pass
    except OSError as error:
        raise MigrationFailed(
            f"Cannot write to the config folder {folder}: {error.strerror}. Check its owner and permissions."
        ) from error


def _same_content(first: Path, second: Path) -> bool:
    try:
        with (
            contextlib.closing(sqlite3.connect(first)) as one,
            contextlib.closing(sqlite3.connect(second)) as other,
        ):
            return all(a == b for a, b in zip_longest(one.iterdump(), other.iterdump()))
    except sqlite3.Error:
        return False


def _copy(source: Path, destination: Path) -> None:
    """A file copy would miss what is still in the write-ahead log."""
    make_private(destination)
    with (
        contextlib.closing(sqlite3.connect(source)) as reading,
        contextlib.closing(sqlite3.connect(destination)) as writing,
    ):
        reading.backup(writing)


def _alembic() -> AlembicConfig:
    config = AlembicConfig()
    config.set_main_option("script_location", str(MIGRATIONS).replace("%", "%%"))
    return config


def _engine(database: Path) -> Engine:
    engine = create_engine(
        URL.create("sqlite", database=str(database)),
        poolclass=NullPool,
        connect_args={"timeout": _LOCK_WAIT},
        # As in open_database: errors must not show stored values.
        hide_parameters=True,
    )

    # Foreign keys stay off: rebuilding a table drops it, which would cascade into the tables that use it.
    # sqlite3 would not open a transaction before a schema change, so _migrate opens it.
    @event.listens_for(engine, "connect")
    def configure(connection: Any, record: object) -> None:
        connection.isolation_level = None

    return engine
