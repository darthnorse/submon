import sys
import tempfile
import threading
from pathlib import Path

import numpy as np

from submon.media import CONTAINERS, file_url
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


def hear(video: Path, audio_track: int, *, timeout: float, cancel: threading.Event | None = None) -> Mask:
    with tempfile.TemporaryDirectory() as scratch:
        target = Path(scratch) / "heard.npy"
        # One thread is as fast here, as FFmpeg is the slower of the two.
        command = ["env", "OPENBLAS_NUM_THREADS=1", sys.executable, "-m", hearing.__name__]
        command += [file_url(video), str(audio_track), CONTAINERS, str(target)]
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
    if not len(chances):
        raise SyncError("the sound cannot be read")
    frames = np.arange(int(len(chances) * hearing.STEP * RATE / hearing.SAMPLES))
    heard: Mask = chances[frames * hearing.SAMPLES // (hearing.STEP * RATE)] > _SPEECH
    return heard
