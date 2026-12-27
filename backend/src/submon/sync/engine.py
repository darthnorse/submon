import sys
import tempfile
import threading
from pathlib import Path

import numpy as np

from submon.media import _CONTAINERS, _url
from submon.process import ToolError, ToolTimeout, run_tool
from submon.sync import hearing
from submon.sync.evidence import RATE, Mask

_SPEECH = 0.5


class SyncError(Exception):
    pass


def hear(video: Path, audio_track: int, *, timeout: float, cancel: threading.Event | None = None) -> Mask:
    with tempfile.TemporaryDirectory() as scratch:
        target = Path(scratch) / "heard.npy"
        # One thread is as fast here, as FFmpeg is the slower of the two.
        command = ["env", "OPENBLAS_NUM_THREADS=1", sys.executable, "-m", hearing.__name__]
        command += [_url(video), str(audio_track), _CONTAINERS, str(target)]
        try:
            run_tool(command, timeout=timeout, warnings_are_errors=False, cancel=cancel)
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
