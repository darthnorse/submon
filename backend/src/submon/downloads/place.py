"""What downloads and checks of the timing need of the place of a video."""

import logging
import os
import threading
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Literal, get_args

from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from submon.db.engine import lock_writes
from submon.db.models import Download, Health, MediaFile, Root, TimingCheck
from submon.downloads import run
from submon.downloads.run import Ended
from submon.kinds import Form
from submon.library.roots import WriteProblem, health_of, known_files
from submon.library.tracks import path_in
from submon.library.walk import NotAsSeen, Seen
from submon.names.subtitle import suggest_name
from submon.sync.service import SyncResult, time_limit

_log = logging.getLogger(__name__)

_WRITE_AGAIN = 1.0


@dataclass(frozen=True)
class Place:
    """Where a subtitle goes. Every look and change is where the folder led when that was allowed."""

    root_id: int
    folder: Path
    allowed: Path
    video: PurePosixPath
    seen: Seen

    def named(self, language: str, form: Form, ending: str) -> PurePosixPath:
        return self.video.with_name(suggest_name(self.video.name, language, form, f".{ending}"))


def place_of(root: Root, file: MediaFile, allowed: bytes) -> Place:
    return Place(
        root_id=root.id,
        folder=Path(os.fsdecode(root.raw_path)),
        allowed=Path(os.fsdecode(allowed)),
        video=PurePosixPath(os.fsdecode(file.raw_path)),
        seen=Seen(path_in(allowed, file.raw_path), file.size, file.mtime_ns),
    )


def place_to_read(root: Root, file: MediaFile) -> Place:
    """When nothing is to be written, so that it need not be allowed."""
    return place_of(root, file, os.fsencode(Path(os.fsdecode(root.raw_path)).resolve()))


def require_video(sessions: sessionmaker[Session], place: Place) -> None:
    """Raises Ended unless the video is still the one that a scan saw."""
    if not place.folder.exists():
        raise Ended("folder_away")
    if place.folder.resolve() != place.allowed:
        raise Ended("not_allowed")
    try:
        place.seen.read(lambda path: None)
    except NotAsSeen as error:
        if not error.gone:
            raise Ended("video_changed") from None
    else:
        return
    with sessions() as db:
        root = db.get_one(Root, place.root_id)
        health, _ = health_of(os.fsencode(place.allowed), lambda: known_files(db, root))
    raise Ended("video_changed" if health is Health.OK else "folder_away")


def read_same[T](sessions: sessionmaker[Session], place: Place, read: Callable[[Path], T]) -> T:
    """Raises Ended when the video is not the same all the while."""
    try:
        return place.seen.read(read)
    except NotAsSeen:
        require_video(sessions, place)
        raise Ended("video_changed") from None


def compare_timing(
    sessions: sessionmaker[Session],
    place: Place,
    content: bytes,
    ending: str,
    *,
    cancel: threading.Event,
    heard: run.Heard | None = None,
) -> SyncResult:
    """Raises Ended when the video is not the same all the while, and Cancelled."""
    # Two texts in the video and its sound are a pass over the file each.
    limit = 3 * time_limit(place.seen.size)
    return read_same(
        sessions,
        place,
        lambda video: run.check_timing(video, content, ending, cancel=cancel, limit=limit, heard=heard),
    )


def write_surely[Answer](
    sessions: sessionmaker[Session], stopping: threading.Event, write: Callable[[Session], Answer]
) -> Answer:
    """Waits as long as the database cannot store it: what was fetched must not be lost for that."""
    while True:
        try:
            with sessions.begin() as db:
                return write(db)
        except OperationalError as error:
            _log.warning("What a download has reached cannot be stored yet: %s", type(error).__name__)
            if stopping.wait(_WRITE_AGAIN):
                raise


def folder_problem(root: Root) -> Literal["folder_away", "not_allowed"] | None:
    if root.health is not Health.OK:
        return "folder_away"
    return "not_allowed" if root.allowed_place is None else None


def open_place(root: Root) -> bytes:
    """Only after `folder_problem` found nothing."""
    if root.allowed_place is None:
        raise ValueError("the library folder is not open for writing")
    return root.allowed_place


def is_still_allowed(root: Root, folder: Path, allowed: Path) -> bool:
    """Whether writing is allowed for the same folder, and where it led."""
    return (root.raw_path, root.allowed_place) == (os.fsencode(folder), os.fsencode(allowed))


def begin_undo(
    sessions: sessionmaker[Session],
    stopping: threading.Event,
    look: Callable[[Session], tuple[Download | TimingCheck, Root]],
    refuse: Callable[[Literal["folder_away", "not_allowed"]], Exception],
) -> tuple[int, Path, Path, str]:
    """Notes that an undo begins, and gives what `Files.undo` needs. `look` raises when there is nothing to
    undo or the folder is not open. It is asked again at the end, as the disk may have taken long."""
    with sessions() as db:
        row, root = look(db)
        known, operation, place = known_files(db, root), row.operation_id or "", open_place(root)
    if health_of(place, lambda: known)[0] is not Health.OK:
        raise refuse("folder_away")
    folder, allowed = Path(os.fsdecode(root.raw_path)), Path(os.fsdecode(place))

    def begin(db: Session) -> None:
        lock_writes(db)
        row, root = look(db)
        if not is_still_allowed(root, folder, allowed):
            raise refuse("not_allowed")
        row.undoing = True

    write_surely(sessions, stopping, begin)
    return root.id, folder, allowed, operation


OF_THE_FOLDER = ("folder_away", "not_allowed", *get_args(WriteProblem.__value__))
"""Problems of a library folder or of one in it, which say nothing about a video or its subtitles."""


def told[Code: str](problem: Code) -> Code | Literal["not_allowed"]:
    return "not_allowed" if problem == "folder_elsewhere" else problem


def log_error(what: str, error: BaseException) -> None:
    """Without the text of the error, which can have a path in it."""
    frames = [
        f"{Path(frame.f_code.co_filename).name}:{line} {frame.f_code.co_name}"
        for frame, line in traceback.walk_tb(error.__traceback__)
    ]
    _log.error("%s: %s in %s", what, type(error).__name__, ", ".join(frames))
