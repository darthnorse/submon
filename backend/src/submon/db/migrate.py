import contextlib
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from alembic import command
from alembic.config import Config as AlembicConfig
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import URL, Engine, create_engine, event
from sqlalchemy.pool import NullPool

from submon.config import Config

MIGRATIONS = Path(__file__).parent / "migrations"


class MigrationFailed(Exception):
    pass


def head_revision() -> str:
    head = ScriptDirectory.from_config(_alembic()).get_current_head()
    if head is None:
        raise MigrationFailed("this installation has no migrations")
    return head


def migrate(config: Config) -> None:
    database = config.database
    config.folder.mkdir(parents=True, exist_ok=True)
    existed = database.is_file() and database.stat().st_size > 0
    head = head_revision()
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
        if existed:
            saved = backup(database, config.backups)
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
        try:
            _copy(saved, database)
        except sqlite3.Error as restore_error:
            raise MigrationFailed(
                f"Could not upgrade {database}: {error}. Restoring it failed too: {restore_error}. "
                f"The backup is {saved}."
            ) from error
        raise MigrationFailed(
            f"Could not upgrade {database}: {error}. It was restored from the backup {saved}."
        ) from error
    finally:
        engine.dispose()


def backup(database: Path, folder: Path, *, keep: int = 5) -> Path:
    if not database.is_file():
        raise FileNotFoundError(f"no database at {database}")
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{database.stem}-{datetime.now(UTC):%Y%m%dT%H%M%S%fZ}.db"
    partial = target.with_suffix(".partial")
    try:
        _copy(database, partial)
        partial.replace(target)
    finally:
        partial.unlink(missing_ok=True)
    # The new one is kept whatever its name sorts as, in case the clock has moved backwards.
    older = sorted(path for path in folder.glob(f"{database.stem}-*.db") if path != target)
    for path in older[: max(0, len(older) - keep + 1)]:
        path.unlink()
    return target


def _copy(source: Path, destination: Path) -> None:
    """A file copy would miss what is still in the write-ahead log."""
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
