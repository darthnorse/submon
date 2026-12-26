import contextlib
import json
import os
from collections.abc import Collection
from pathlib import Path
from typing import Any

from sqlalchemy import URL, ColumnElement, create_engine, event, func, select, text
from sqlalchemy.orm import Session, sessionmaker

_PRAGMAS = ("journal_mode=WAL", "foreign_keys=ON", "busy_timeout=30000", "synchronous=NORMAL")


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


def open_database(path: Path) -> sessionmaker[Session]:
    make_private(path)
    # Without hide_parameters an error would show the values of its statement, such as the server's token.
    engine = create_engine(URL.create("sqlite", database=str(path)), hide_parameters=True)

    @event.listens_for(engine, "connect")
    def configure(connection: Any, record: object) -> None:
        for pragma in _PRAGMAS:
            connection.execute(f"PRAGMA {pragma}")

    return sessionmaker(engine)


def lock_writes(db: Session) -> None:
    """Until the transaction ends nobody else can write, so what is read from here on stays true."""
    # Changes no row. BEGIN IMMEDIATE would fail in a transaction that has begun already.
    db.execute(text("UPDATE root SET id = id WHERE 0"))


def among(column: Any, values: Collection[int] | Collection[str]) -> ColumnElement[bool]:
    """As one value, because SQLite limits how many a statement may have."""
    listed = func.json_each(json.dumps(list(values))).table_valued("value")
    condition: ColumnElement[bool] = column.in_(select(listed.c.value))
    return condition


def not_among(column: Any, ids: Collection[int]) -> ColumnElement[bool]:
    return ~among(column, ids)
