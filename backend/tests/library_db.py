"""A database with one root, for tests of what is stored about a library."""

import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy.orm import Session, sessionmaker

from submon.config import Config
from submon.db.engine import open_database
from submon.db.migrate import migrate
from submon.db.models import MediaKind, Root


@contextmanager
def opened(config_folder: Path) -> Iterator[sessionmaker[Session]]:
    config = Config(folder=config_folder, port=8383, web=None)
    migrate(config)
    sessions = open_database(config.database)
    try:
        yield sessions
    finally:
        sessions.kw["bind"].dispose()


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
        root = Root(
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
