import sys
import tempfile
import threading
from pathlib import Path

import numpy as np

from submon.media import CONTAINERS, MediaInfo, Part, file_url
from submon.process import MOST_SAID, ToolError, ToolTimeout, run_tool
from submon.sync import hearing
from submon.sync.evidence import RATE, Mask

_SPEECH = 0.5
_MEMORY = 1_000_000_000
"""Bytes for each of the two processes. Films of up to five hours and with up to eight channels took 280 MB.
FFmpeg holds a gap in the sound as a whole, which took 1.7 GB for one hour."""
_GAP_LEFT_OUT = "Failed to compensate for timestamp delta"


class SyncError(Exception):
    pass


# async fills gaps in the timestamps, without which everything after them would seem early.
_WHOLE = "aresample=async=1"


def hear(video: Path, audio_track: int, *, timeout: float, cancel: threading.Event | None = None) -> Mask:
    heard = _hear(video, audio_track, [_WHOLE, ""], timeout, cancel)
    if not len(heard):
        raise SyncError("the sound cannot be read")
    return heard


def hear_part(
    video: Path,
    info: MediaInfo,
    audio_track: int,
    start: float,
    seconds: float,
    *,
    timeout: float,
    cancel: threading.Event | None = None,
) -> Mask:
    """`start` counts from the first picture, and so does what is heard. Empty behind the end of the sound."""
    part = Part.of(info, start)
    return _hear(video, audio_track, [part.sound, str(seconds), *part.options], timeout, cancel)


def _hear(
    video: Path, audio_track: int, how: list[str], timeout: float, cancel: threading.Event | None
) -> Mask:
    with tempfile.TemporaryDirectory() as scratch:
        target = Path(scratch) / "heard.npy"
        # One thread is as fast here, as FFmpeg is the slower of the two.
        command = ["env", "OPENBLAS_NUM_THREADS=1", sys.executable, "-m", hearing.__name__]
        command += [file_url(video), str(audio_track), CONTAINERS, str(target), *how]
        try:
            said = run_tool(
                command,
                timeout=timeout,
                warnings_are_errors=False,
                cancel=cancel,
                memory=_MEMORY,
                longest=MOST_SAID,
            )
            # FFmpeg goes on without the memory for a gap, and says so with each piece of sound after it.
            if _GAP_LEFT_OUT in said:
                raise SyncError("listening failed")
            chances = np.load(target)
        except ToolTimeout:
            raise SyncError("listening timed out") from None
        except ToolError, OSError, ValueError:
            raise SyncError("listening failed") from None
    frames = np.arange(int(len(chances) * hearing.STEP * RATE / hearing.SAMPLES))
    heard: Mask = chances[frames * hearing.SAMPLES // (hearing.STEP * RATE)] > _SPEECH
    return heard
