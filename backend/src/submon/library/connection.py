"""The stored connection to a media server."""

import math
from time import monotonic

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from submon.db.engine import lock_writes
from submon.db.models import MediaServer as MediaServerRow
from submon.servers.base import MediaServer, another_server, connect, lost_token
from submon.servers.locate import locate, only_encrypts


def the_server(db: Session) -> MediaServerRow | None:
    """SubMon has one at a time."""
    return db.scalars(select(MediaServerRow).order_by(MediaServerRow.id).limit(1)).first()


def locate_stored(row: MediaServerRow, *, within: float | None = None) -> str:
    """The address for the stored token: the one it was entered for, or https on the same host when the same
    server now sends visitors there. Raises ServerError, `another_server` when another one is there, which
    must not get the token."""
    if row.token is None:
        raise lost_token()
    address, info = locate(
        row.kind, row.address, within=within, may_follow=lambda here, to: only_encrypts(row.address, to)
    )
    if info.id != row.server_id:
        raise another_server()
    return address


def open_stored(
    sessions: sessionmaker[Session], row: MediaServerRow, *, within: float | None = None
) -> MediaServer:
    """Stores a new address, and sets it in `row`, which can then still be compared. Raises ServerError."""
    end = math.inf if within is None else monotonic() + within
    address = locate_stored(row, within=within)
    if address != row.address:
        with sessions.begin() as db:
            lock_writes(db)
            if now := row.still(db):
                now.address = address
        row.address = address
    return connect(row.kind, address, row.token, within=end - monotonic())
