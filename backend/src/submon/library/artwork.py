import contextlib
import hashlib
import logging
import os
import re
import shutil
import time
from collections.abc import Callable
from pathlib import Path
from uuid import uuid4

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session, sessionmaker

from submon.db.models import MediaFile, MediaFileTitle, MediaTitle
from submon.library.catalog import server_prefix
from submon.servers.base import IMAGES, MediaServer, ServerError, another_server, image_ending

_log = logging.getLogger(__name__)

POSTER_WIDTH = 600
BACKGROUND_WIDTH = 1920
_FAILURES_IN_A_ROW = 5
_KEPT_AT_ONCE = 20
_LEAST_FREE = 10**9
_IN_USE = 3600.0
"""For how many seconds a file nothing refers to may still belong to another refresh."""
_OURS = re.compile(
    rf"\d+-(poster|background)-[0-9a-f]{{16}}({'|'.join(map(re.escape, IMAGES))})(\.[0-9a-f]{{32}}\.tmp)?"
)
_WIDTHS = {"poster": POSTER_WIDTH, "background": BACKGROUND_WIDTH}


def refresh_artwork(
    sessions: sessionmaker[Session], server: MediaServer, folder: Path, *, stop: Callable[[], bool]
) -> int:
    """Fetches the pictures that are new or changed since `read_catalog`, and gives how many it stored.

    Raises ServerError when the server cannot be used. A single picture it cannot give is tried next time.
    Pictures are kept some at a time, once the server has said again that it is the same.
    """
    id = server.check().id
    folder.mkdir(parents=True, exist_ok=True)
    try:
        return _Refresh(sessions, server, folder, id).run(stop)
    finally:
        _remove_unused(sessions, folder)


class _Refresh:
    def __init__(
        self, sessions: sessionmaker[Session], server: MediaServer, folder: Path, server_id: str
    ) -> None:
        self._sessions = sessions
        self._server = server
        self._folder = folder
        self._server_id = server_id
        self._failures = 0
        self._stored = 0
        self._new: list[tuple[Path, Path]] = []
        """Pictures that are not kept yet, with their later place."""
        self._changes: list[tuple[MediaTitle, dict[str, str | None]]] = []
        """What is stored about titles once these are."""

    def run(self, stop: Callable[[], bool]) -> int:
        try:
            self._fetch_all(stop)
            self._keep()
        finally:
            for temporary, _ in self._new:
                temporary.unlink(missing_ok=True)
        return self._stored

    def _fetch_all(self, stop: Callable[[], bool]) -> None:
        there = {path.name for path in self._folder.iterdir()}
        for title in self._waiting(there):
            version = _version(title)
            complete = True
            for kind, ref, current in (
                ("poster", title.poster_ref, title.poster_file),
                ("background", title.background_ref, title.background_file),
            ):
                stem = f"{title.id}-{kind}-{version}"
                if ref and current and current in there and current.startswith(stem):
                    continue
                if ref and (stop() or self._disk_is_nearly_full()):
                    return
                name = self._fetch(ref, stem, _WIDTHS[kind]) if ref else None
                if ref and not name:
                    complete = False
                elif name != current:
                    self._changes.append((title, {f"{kind}_file": name}))
            if complete:
                self._changes.append((title, {"artwork_version": version}))
            if len(self._new) >= _KEPT_AT_ONCE:
                self._keep()

    def _keep(self) -> None:
        if self._new:
            self._confirm_server()
        while self._new:
            temporary, picture = self._new[0]
            temporary.replace(picture)
            del self._new[0]
            self._stored += 1
        for title, values in self._changes:
            self._save(title, values)
        self._changes.clear()

    def _confirm_server(self) -> None:
        if self._server.check().id != self._server_id:
            raise another_server()

    def _disk_is_nearly_full(self) -> bool:
        """The database is on the same disk."""
        if shutil.disk_usage(self._folder).free >= _LEAST_FREE:
            return False
        _log.warning("No more pictures are fetched: less than 1 GB is free in the config folder")
        return True

    def _waiting(self, there: set[str]) -> list[MediaTitle]:
        """Titles with a video whose pictures are not those of their version, or are not in the folder."""
        with self._sessions() as db:
            has_video = (
                select(MediaFileTitle.id)
                .join(MediaFile, MediaFile.id == MediaFileTitle.media_file_id)
                .where(MediaFileTitle.title_id == MediaTitle.id, MediaFile.missing_since.is_(None))
                .exists()
            )
            of_this_server = MediaTitle.source.startswith(server_prefix(self._server_id), autoescape=True)
            titles = db.scalars(select(MediaTitle).where(of_this_server, has_video).order_by(MediaTitle.id))
            return [
                title
                for title in titles
                if title.artwork_version != _version(title)
                or not there.issuperset(filter(None, (title.poster_file, title.background_file)))
            ]

    def _fetch(self, ref: str, stem: str, width: int) -> str | None:
        try:
            content = self._server.image(ref, width=width)
        except ServerError as error:
            if error.code not in ("bad_answer", "busy", "unreachable"):
                raise
            # A server that cannot give one picture may answer as a busy one, or drop the connection.
            self._failures += error.code == "busy"
            if error.code == "unreachable" or self._failures == _FAILURES_IN_A_ROW:
                self._confirm_server()
                self._failures = 0
            _log.warning("A picture could not be fetched: %s", error)
            return None
        self._failures = 0
        name = stem + image_ending(content)
        temporary = self._folder / f"{name}.{uuid4().hex}.tmp"
        self._new.append((temporary, self._folder / name))
        with temporary.open("wb") as file:
            file.write(content)
            file.flush()
            os.fsync(file.fileno())
        return name

    def _save(self, title: MediaTitle, values: dict[str, str | None]) -> None:
        with self._sessions.begin() as db:
            db.execute(
                update(MediaTitle)
                .where(
                    MediaTitle.id == title.id,
                    MediaTitle.source == title.source,
                    MediaTitle.source_version == title.source_version,
                )
                .values(values)
            )


def _version(title: MediaTitle) -> str:
    return hashlib.sha256(f"{title.source} {title.source_version}".encode()).hexdigest()[:16]


def _remove_unused(sessions: sessionmaker[Session], folder: Path) -> None:
    # Listed first: a picture that is stored meanwhile is then not taken for an unused one.
    ours = [path for path in folder.iterdir() if _OURS.fullmatch(path.name)]
    with sessions() as db:
        used = {
            name
            for names in db.execute(
                select(MediaTitle.poster_file, MediaTitle.background_file).where(
                    or_(MediaTitle.poster_file.is_not(None), MediaTitle.background_file.is_not(None))
                )
            )
            for name in names
        }
    for path in ours:
        if path.name not in used:
            with contextlib.suppress(FileNotFoundError):
                # A time in the future is no reason to keep a file for good.
                if abs(time.time() - path.stat().st_mtime) > _IN_USE:
                    path.unlink()
