"""The clips that are asked for, and their files. One is made at a time, in a thread that waits for neither
the downloads nor the checks: the owner is there and looking."""

import logging
import re
import shutil
import threading
from collections.abc import Iterator
from dataclasses import dataclass, replace
from math import inf
from pathlib import Path
from time import monotonic
from typing import Any, Literal
from uuid import uuid4

from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from submon.db.models import Health, MediaFile, Root
from submon.downloads.place import log_error, place_to_read, read_same, require_video
from submon.downloads.run import Ended
from submon.language import Line
from submon.media import MediaError, MediaInfo, probe
from submon.process import Cancelled, ToolTimeout
from submon.sync.engine import SyncError, hear_part
from submon.sync.evidence import RATE
from submon.sync.service import sound_of
from submon.watch.clip import make_clip
from submon.watch.lines import lines_near
from submon.watch.moments import (
    CLIP,
    FEWEST_SPOKEN,
    MOST_PIECES,
    PIECE,
    ClipPlace,
    Moment,
    moment_in,
    most_spoken,
    places_of,
)

type ClipState = Literal["waiting", "listening", "making", "ready", "no_speech", "failed"]
type ClipProblem = Literal["folder_away", "video_changed", "unreadable", "too_slow", "no_space", "unexpected"]

_LONGEST = 60.0
"""Seconds for one clip, with the listening."""
_FORGOTTEN = 15.0
"""Seconds after which nobody waits any more for a clip that was not begun."""
_KEPT = 3600.0
_MOST_BYTES = 200_000_000
_LEAST_FREE = 10**9
"""Bytes. The database is on the same disk."""
_LOOKS_EVERY = 60.0
_OURS = re.compile(r"\d+-\d+-\d+-(\d+|silent)\.(mp4|part)")

_log = logging.getLogger(__name__)


class UnknownClip(Exception):
    pass


class _NoSpace(Exception):
    pass


@dataclass(frozen=True)
class Clip:
    id: str
    file_id: int
    version: int
    place: ClipPlace
    number: int
    """Counts how often another moment was asked for."""
    places: tuple[ClipPlace, ...]
    """All that the video has."""
    state: ClipState = "waiting"
    start: float | None = None
    """In the video, counted from its first picture."""
    seconds: float | None = None
    has_speech: bool | None = None
    """None: SubMon could not listen."""
    problem: ClipProblem | None = None
    looked_until: float = 0.0
    """Where the next moment is looked for."""
    name: str | None = None
    texts: dict[int, list[Line]] | None = None
    """What those inside the video show in it, by the index of the track. None: they could not be read."""

    @property
    def is_active(self) -> bool:
        return self.state in ("waiting", "listening", "making")


class Clips:
    def __init__(self, sessions: sessionmaker[Session], folder: Path) -> None:
        self._sessions = sessions
        self._folder = folder
        self._lock = threading.Lock()
        self._clips: dict[str, Clip] = {}
        self._asked: dict[str, float] = {}
        """When somebody last asked for each."""
        self._stopping = threading.Event()
        self._wake = threading.Event()
        self._thread = threading.Thread(target=self._run, name="clips", daemon=True)
        for path in self._files():
            path.unlink(missing_ok=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self, timeout: float) -> None:
        self._stopping.set()
        self._wake.set()
        if self._thread.is_alive():
            self._thread.join(timeout)

    def ask(self, file_id: int, place: ClipPlace, number: int) -> Clip:
        """Gives the one there is, unless it failed. Raises UnknownClip."""
        with self._sessions() as db:
            file = db.get(MediaFile, file_id)
            if file is None:
                raise UnknownClip
            version, places = file.version, tuple(places_of(file.duration))
        if place not in places:
            raise UnknownClip
        with self._lock:
            for clip in list(self._clips.values()):
                if clip.file_id == file_id and clip.version != version:
                    self._drop(clip)
            of_place = {
                clip.number: clip
                for clip in self._clips.values()
                if (clip.file_id, clip.place) == (file_id, place)
            }
            if number and (before := of_place.get(number - 1)) is None:
                number = 0
            elif number and before and (before.is_active or before.state == "failed"):
                number -= 1
            known = of_place.get(number)
            if known and known.state != "failed":
                self._asked[known.id] = monotonic()
                return known
            if known:
                self._drop(known)
            clip = Clip(uuid4().hex, file_id, version, place, number, places)
            self._clips[clip.id] = clip
            self._asked[clip.id] = monotonic()
        self._wake.set()
        return clip

    def get(self, id: str) -> Clip:
        """Raises UnknownClip, also when the video is another one by now."""
        with self._lock:
            clip = self._clips.get(id)
        if clip is None:
            raise UnknownClip
        with self._sessions() as db:
            file = db.get(MediaFile, clip.file_id)
            is_same = file is not None and file.version == clip.version
        with self._lock:
            now = self._clips.get(id)
            if now is None:
                raise UnknownClip
            if not is_same:
                self._drop(now)
                raise UnknownClip
            self._asked[id] = monotonic()
            return now

    def file(self, id: str) -> Path:
        clip = self.get(id)
        if clip.state != "ready" or clip.name is None or not (path := self._folder / clip.name).exists():
            raise UnknownClip
        return path

    def work_off(self) -> None:
        """Does all that waits. For tests, which have no thread."""
        while self._work():
            pass

    def _work(self) -> bool:
        """Also makes room while more is waiting."""
        has_more = self._step()
        self._tidy()
        return has_more

    def _run(self) -> None:
        while not self._stopping.is_set():
            self._wake.clear()
            if self._stopping.is_set():
                break
            try:
                if self._work():
                    continue
            except Exception as error:
                log_error("The clips failed", error)
            self._wake.wait(_LOOKS_EVERY if self._clips else None)

    def _step(self) -> bool:
        """Makes one that somebody still waits for. False when there is none."""
        with self._lock:
            now = monotonic()
            waiting = [clip for clip in self._clips.values() if clip.state == "waiting"]
            for clip in waiting:
                if now - self._asked[clip.id] > _FORGOTTEN:
                    self._drop(clip)
            following = next((clip for clip in waiting if clip.id in self._clips), None)
            if following is None or self._stopping.is_set():
                return False
            clip, begins = following, self._looked_until(following)
        problem: ClipProblem = "unexpected"
        try:
            self._make(clip, begins)
        except Cancelled:
            return False
        except _NoSpace:
            problem = "no_space"
        except Ended as ended:
            problem = "video_changed" if ended.code == "video_changed" else "folder_away"
        except ToolTimeout:
            problem = "too_slow"
        except MediaError as error:
            _log.info("A clip could not be made: %s", error)
            problem = "unreadable"
        except Exception as error:
            if not isinstance(error, OperationalError):
                log_error("A clip failed", error)
        else:
            return True
        self._note(clip.id, state="failed", problem=problem)
        return True

    def _looked_until(self, clip: Clip) -> float | None:
        its = clip.file_id, clip.place, clip.number - 1
        for other in self._clips.values():
            if (other.file_id, other.place, other.number) == its:
                return other.looked_until
        return None

    def _make(self, clip: Clip, begins: float | None) -> None:
        deadline = monotonic() + _LONGEST
        with self._sessions() as db:
            file = db.get(MediaFile, clip.file_id)
            if file is None or file.version != clip.version:
                raise Ended("video_changed")
            root = db.get_one(Root, file.root_id)
        if root.health is not Health.OK:
            raise Ended("folder_away")
        place = place_to_read(root, file)
        require_video(self._sessions, place)

        def make(video: Path) -> dict[str, Any]:
            return self._make_of(clip, video, begins, deadline)

        try:
            made = read_same(self._sessions, place, make)
        except MediaError:
            # A look at the video that ran out of time says so by this error too.
            _left(deadline)
            raise
        # Only now it is known that all of it is of the same video.
        self._note(clip.id, **made)

    def _make_of(self, clip: Clip, video: Path, begins: float | None, deadline: float) -> dict[str, Any]:
        self._note(clip.id, state="listening")
        info = probe(video, timeout=_left(deadline), cancel=self._stopping)
        length = info.duration or inf
        first, end = places_of(info.duration).get(clip.place, (0.0, length))
        if clip.places == ("start",):
            first, end = 0.0, length
        seconds = min(CLIP, length)
        at = first if begins is None or begins + seconds > end else begins
        track = sound_of(info)
        found: Moment | None = None
        until = at
        if track is not None:
            try:
                found, until = self._listen(video, info, track, (at, end), seconds, deadline)
            except SyncError:
                _left(deadline)
                track = None
        if track is not None and found is None:
            return {"state": "no_speech", "looked_until": until}
        start = round(found.start if found else at, 3)
        sound = "silent" if track is None else track
        name = f"{clip.file_id}-{clip.version}-{round(start * 1000)}-{sound}.mp4"
        self._note(clip.id, state="making")
        if not (self._folder / name).exists():
            self._write(video, info, track, start, seconds, name, deadline)
        return {
            "state": "ready",
            "start": start,
            "seconds": seconds,
            "has_speech": found and found.spoken >= FEWEST_SPOKEN,
            "looked_until": start + seconds,
            "name": name,
            "texts": self._texts(video, info, start, seconds, deadline),
        }

    def _texts(
        self, video: Path, info: MediaInfo, start: float, seconds: float, deadline: float
    ) -> dict[int, list[Line]] | None:
        """The clip is also of use without them."""
        try:
            return lines_near(video, info, start, seconds, timeout=_left(deadline), cancel=self._stopping)
        except (MediaError, ToolTimeout) as error:
            _log.info("The texts inside a video could not be read: %s", error)
        except OSError as error:
            log_error("The texts inside a video could not be read", error)
        return None

    def _listen(
        self,
        video: Path,
        info: MediaInfo,
        track: int,
        within: tuple[float, float],
        seconds: float,
        deadline: float,
    ) -> tuple[Moment | None, float]:
        """The best moment, by its time in the video, and where the listening ended."""
        at, end = within
        best: Moment | None = None
        anywhere: Moment | None = None
        for _ in range(MOST_PIECES):
            piece = min(PIECE, end - at)
            if piece < seconds:
                break
            speech = hear_part(video, info, track, at, piece, timeout=_left(deadline), cancel=self._stopping)
            if end <= CLIP:
                # Shorter than any clip, so that there is nothing to choose.
                return Moment(0.0, float(speech.sum()) / RATE, True), end
            if found := moment_in(speech, seconds, is_beginning=at == 0):
                found = replace(found, start=at + found.start)
                if found.is_good:
                    return found, at + piece
                if best is None or found.spoken > best.spoken:
                    best = found
            elif (found := most_spoken(speech, seconds)) and (not anywhere or found.spoken > anywhere.spoken):
                anywhere = replace(found, start=at + found.start)
            at += piece
        return best or anywhere, at

    def _write(
        self,
        video: Path,
        info: MediaInfo,
        track: int | None,
        start: float,
        seconds: float,
        name: str,
        deadline: float,
    ) -> None:
        self._folder.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(self._folder).free < _LEAST_FREE:
            raise _NoSpace
        target = self._folder / name
        partial = target.with_suffix(".part")
        try:
            make_clip(
                video, info, track, start, seconds, partial, timeout=_left(deadline), cancel=self._stopping
            )
            partial.rename(target)
        finally:
            partial.unlink(missing_ok=True)

    def _note(self, id: str, **values: Any) -> None:
        with self._lock:
            # It can be gone, when its video was replaced.
            if clip := self._clips.get(id):
                self._clips[id] = replace(clip, **values)

    def _drop(self, clip: Clip) -> None:
        self._clips.pop(clip.id, None)
        self._asked.pop(clip.id, None)

    def _tidy(self) -> None:
        """Removes what nobody asked for lately, and all files that belong to no clip."""
        with self._lock:
            now = monotonic()
            left = _MOST_BYTES
            ended = [clip for clip in self._clips.values() if not clip.is_active]
            counted: set[str] = set()
            for clip in sorted(ended, key=lambda clip: -self._asked[clip.id]):
                if clip.name and clip.name not in counted:
                    counted.add(clip.name)
                    path = self._folder / clip.name
                    left -= path.stat().st_size if path.exists() else 0
                if left < 0 or now - self._asked[clip.id] > _KEPT:
                    self._drop(clip)
            used = {clip.name for clip in self._clips.values()}
            for path in self._files():
                if path.name not in used:
                    path.unlink(missing_ok=True)

    def _files(self) -> Iterator[Path]:
        if self._folder.is_dir():
            yield from [path for path in self._folder.iterdir() if _OURS.fullmatch(path.name)]


def _left(deadline: float) -> float:
    if (left := deadline - monotonic()) <= 0:
        raise ToolTimeout("no time is left for the clip")
    return left
