import contextlib
import sqlite3
import tempfile
from datetime import UTC, datetime
from itertools import zip_longest
from pathlib import Path
from typing import Any

from alembic import command
from alembic.config import Config as AlembicConfig
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import URL, Engine, create_engine, event
from sqlalchemy.pool import NullPool

from submon.config import Config
from submon.db.engine import make_private

MIGRATIONS = Path(__file__).parent / "migrations"
_MARKER = "restore-needed"


class MigrationFailed(Exception):
    pass


def head_revision() -> str:
    head = ScriptDirectory.from_config(_alembic()).get_current_head()
    if head is None:
        raise MigrationFailed("this installation has no migrations")
    return head


def migrate(config: Config) -> None:
    database = config.database
    _check_writable(config.folder)
    _check_restored(config)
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
    # Renamed rather than written when an upgrade fails, because a full disk may be why it failed.
    pending = config.folder / f"{_MARKER}.pending"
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
        if existed:
            saved = _upgrade_backup(database, config.backups, f"{current}-to-{head}")
            pending.write_text(saved.name)
        with engine.begin() as connection:
            alembic.attributes["connection"] = connection
            command.upgrade(alembic, "head")
            if connection.exec_driver_sql("PRAGMA foreign_key_check").first():
                raise MigrationFailed("the upgrade left rows that point at nothing")
    except Exception as error:
        if saved is None:
            if isinstance(error, MigrationFailed):
                raise
            raise MigrationFailed(f"Could not upgrade {database}: {error}") from error
        engine.dispose()
        marker = config.folder / _MARKER
        with contextlib.suppress(OSError):
            pending.replace(marker)
        try:
            _copy(saved, database)
        except (OSError, sqlite3.Error) as restore_error:
            raise MigrationFailed(
                f"Could not upgrade {database}: {error}. Restoring it failed too: {restore_error}. "
                f"{_how_to_restore(saved, database)}"
            ) from error
        with contextlib.suppress(OSError):
            marker.unlink()
        raise MigrationFailed(
            f"Could not upgrade {database}: {error}. It was restored from the backup {saved}."
        ) from error
    else:
        if saved is not None:
            with contextlib.suppress(OSError):
                pending.unlink()
            with contextlib.suppress(OSError):
                _prune(config.backups, f"{database.stem}-upgrade-*.db", saved)
    finally:
        engine.dispose()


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


def _check_restored(config: Config) -> None:
    """A database left damaged by a failed restore must not be upgraded, or backed up, as if it were good."""
    marker = config.folder / _MARKER
    if not marker.exists():
        return
    database = config.database
    saved = config.backups / marker.read_text().strip()
    if not saved.is_file():
        raise MigrationFailed(
            f"An upgrade of {database} failed and could not be undone, and its backup {saved} is gone. "
            f"To use the database as it is, delete {marker}."
        )
    if not (database.is_file() and _same_content(saved, database)):
        raise MigrationFailed(
            f"An upgrade of {database} failed and could not be undone. {_how_to_restore(saved, database)}"
        )
    marker.unlink()


def _how_to_restore(saved: Path, database: Path) -> str:
    return (
        f"Stop SubMon, delete any {database.name}-wal, -shm and -journal files, "
        f"copy {saved} over {database}, and start again."
    )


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
    engine = create_engine(URL.create("sqlite", database=str(database)), poolclass=NullPool)

    # Foreign keys stay off: rebuilding a table drops it, which would cascade into the tables that use it.
    # sqlite3 would not open a transaction before a schema change, so it is opened here.
    @event.listens_for(engine, "connect")
    def configure(connection: Any, record: object) -> None:
        connection.isolation_level = None

    @event.listens_for(engine, "begin")
    def begin(connection: Any) -> None:
        connection.exec_driver_sql("BEGIN")

    return engine
