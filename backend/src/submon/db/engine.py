import contextlib
import json
import os
from collections.abc import Callable, Collection, Iterator
from pathlib import Path
from typing import Any

from sqlalchemy import URL, ColumnElement, create_engine, event, func, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from submon.secrets_store import Vault, give_vault

_WAIT = "busy_timeout=30000"
_PRAGMAS = ("journal_mode=WAL", "foreign_keys=ON", _WAIT, "synchronous=NORMAL")


def make_private(database: Path) -> None:
    """Closes a database to everyone but its owner. The files SQLite adds beside it copy its permissions."""
    # An existing one is not opened: closing it would drop the locks SQLite holds on it in this process.
    with contextlib.suppress(FileExistsError):
        os.close(os.open(database, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    for suffix in ("", "-wal", "-shm", "-journal"):
        path = Path(f"{database}{suffix}")
        with contextlib.suppress(FileNotFoundError):
            if path.stat().st_mode & 0o077:
                path.chmod(0o600)


def open_database(path: Path, vault: Vault | None = None) -> sessionmaker[Session]:
    """Without a vault, credentials can be neither read nor stored."""
    make_private(path)
    # Without hide_parameters an error would show the values of its statement, such as the server's token.
    engine = create_engine(URL.create("sqlite", database=str(path)), hide_parameters=True)
    if vault:
        give_vault(engine, vault)

    @event.listens_for(engine, "connect")
    def configure(connection: Any, record: object) -> None:
        for pragma in _PRAGMAS:
            connection.execute(f"PRAGMA {pragma}")

    return sessionmaker(engine)


def lock_writes(db: Session) -> None:
    """Until the transaction ends nobody else can write, so what is read from here on stays true."""
    # Changes no row. BEGIN IMMEDIATE would fail in a transaction that has begun already.
    db.execute(text("UPDATE root SET id = id WHERE 0"))


@contextlib.contextmanager
def one_moment(db: Session) -> Iterator[None]:
    """All that is read inside is from the same moment, whatever others commit meanwhile."""
    # SQLite's driver opens no transaction for reading, so each statement would see what was committed
    # until then. A savepoint opens one, or stays inside the caller's, and takes no write lock.
    reading = db.begin_nested()
    try:
        yield
    finally:
        # Also after an error: rolling back to a savepoint would leave its transaction open.
        reading.commit()


def write_if_free(sessions: sessionmaker[Session], write: Callable[[Session], object]) -> None:
    """For what is not worth waiting for: does nothing when somebody else writes for more than a moment.

    What `write` reads stays true until it is stored."""
    with contextlib.suppress(SQLAlchemyError), sessions.kw["bind"].connect() as connection:
        connection.exec_driver_sql("PRAGMA busy_timeout=200")
        try:
            with sessions(bind=connection) as db:
                lock_writes(db)
                write(db)
                db.flush()
                connection.commit()
        finally:
            connection.rollback()
            connection.exec_driver_sql(f"PRAGMA {_WAIT}")


def among(column: Any, values: Collection[int] | Collection[str]) -> ColumnElement[bool]:
    """As one value, because SQLite limits how many a statement may have."""
    listed = func.json_each(json.dumps(list(values))).table_valued("value")
    condition: ColumnElement[bool] = column.in_(select(listed.c.value))
    return condition


def not_among(column: Any, ids: Collection[int]) -> ColumnElement[bool]:
    return ~among(column, ids)
