"""A database with one root, for tests of what is stored about a library."""

import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from sqlalchemy import event, select, update
from sqlalchemy.orm import Session, sessionmaker

from submon.config import Config
from submon.db.engine import open_database
from submon.db.migrate import migrate
from submon.db.models import Base, MediaKind, MediaServer, Root, ServerKind
from submon.secrets_store import Vault, read_key


@contextmanager
def opened(config_folder: Path) -> Iterator[sessionmaker[Session]]:
    config = Config(folder=config_folder, port=8383, web=None)
    migrate(config)
    sessions = open_database(config.database, Vault(read_key(config)))
    try:
        yield sessions
    finally:
        sessions.kw["bind"].dispose()


@contextmanager
def before_statement(
    sessions: sessionmaker[Session], number: int, act: Callable[[], None]
) -> Iterator[list[str]]:
    """Runs `act` once in the middle, and gives all statements of others."""
    seen: list[str] = []
    acting = False

    def listen(connection: Any, cursor: Any, statement: str, *_: object) -> None:
        nonlocal acting
        if not acting:
            seen.append(statement)
            if len(seen) == number:
                acting = True
                act()
                acting = False

    engine = sessions.kw["bind"]
    event.listen(engine, "before_cursor_execute", listen)
    try:
        yield seen
    finally:
        event.remove(engine, "before_cursor_execute", listen)


def add_root(
    sessions: sessionmaker[Session],
    folder: Path,
    *,
    exclusions: tuple[str, ...] = (),
    kind: MediaKind = MediaKind.MOVIE,
    library_id: str = "1",
    server_folder: str = "/data/films",
) -> int:
    with sessions.begin() as db:
        server = db.scalars(select(MediaServer)).first()
        if server is None:
            server = MediaServer(
                kind=ServerKind.PLEX,
                address="http://127.0.0.1:9",
                token="token",
                name="Home",
                server_id="server-1",
            )
            db.add(server)
            db.flush()
        root = Root(
            server_id=server.id,
            raw_path=os.fsencode(folder),
            name="Films",
            media_type=kind,
            library_id=library_id,
            server_folder=server_folder,
            exclusions=list(exclusions),
        )
        db.add(root)
        db.flush()
        return root.id


def connect_to(sessions: sessionmaker[Session], server_id: str) -> None:
    """As when the owner connects another server, but the root keeps its library."""
    with sessions.begin() as db:
        db.execute(update(MediaServer).values(server_id=server_id))


def values_of(row: Base, **changed: Any) -> dict[str, Any]:
    return {each.key: getattr(row, each.key) for each in row.__mapper__.column_attrs} | changed


def copy_of(db: Session, row: Base, **changed: Any) -> int:
    """Under an id of its own."""
    new = type(row)(**values_of(row, id=None, **changed))
    db.add(new)
    db.flush()
    return int(new.id)
