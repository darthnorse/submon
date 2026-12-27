import sys
import tempfile
import threading
from pathlib import Path

import numpy as np
import pysubs2

from submon.process import ToolError, ToolTimeout, run_tool
from submon.sync.confidence import Mask
from submon.sync.cues import Span

_FFSUBSYNC = Path(sys.executable).with_name("ffsubsync")


class SyncError(Exception):
    pass


def hear(video: Path, audio_track: int, *, timeout: float, cancel: threading.Event | None = None) -> Mask:
    """Link the video into a private folder, because ffsubsync writes its result beside its reference."""
    with tempfile.TemporaryDirectory() as scratch:
        link = Path(scratch) / f"reference{video.suffix}"
        link.symlink_to(video.absolute())
        options = ["--serialize-speech", "--vad", "webrtc", "--reference-stream", f"0:a:{audio_track}"]
        _run([str(link), *options], timeout=timeout, cancel=cancel)
        try:
            with np.load(link.with_suffix(".npz")) as saved:
                return np.asarray(saved["speech"] >= 1, dtype=np.bool_)
        except OSError, KeyError, ValueError:
            raise SyncError("the sync engine failed") from None


def align(
    cues: list[Span],
    speech: Mask,
    *,
    split: bool,
    timeout: float,
    cancel: threading.Event | None = None,
) -> list[Span]:
    """Give ffsubsync numbered timings only: it rejects some ASS files and shortens cues over 10 seconds."""
    with tempfile.TemporaryDirectory() as scratch:
        reference, source, output = (Path(scratch) / name for name in ("speech.npz", "in.srt", "out.srt"))
        np.savez_compressed(reference, speech=speech.astype(float))
        numbered = pysubs2.SSAFile()
        numbered.events = [
            pysubs2.SSAEvent(round(start * 1000), round(max(start, end) * 1000), str(n))
            for n, (start, end) in enumerate(cues)
        ]
        numbered.save(str(source), encoding="utf-8")
        command = [str(reference), "-i", str(source), "-o", str(output)]
        _run([*command, "--split-penalty"] if split else command, timeout=timeout, cancel=cancel)
        try:
            events = pysubs2.SSAFile.load(str(output), encoding="utf-8")
        except OSError, UnicodeDecodeError, pysubs2.exceptions.Pysubs2Error:
            raise SyncError("the sync engine failed") from None
    return _moved(cues, {int(event.plaintext): (event.start / 1000, event.end / 1000) for event in events})


def _run(arguments: list[str], *, timeout: float, cancel: threading.Event | None) -> None:
    try:
        command = [str(_FFSUBSYNC), *arguments]
        run_tool(command, timeout=timeout, warnings_are_errors=False, cancel=cancel)
    except ToolTimeout:
        raise SyncError("the sync engine timed out") from None
    except ToolError:
        raise SyncError("the sync engine failed") from None


def _moved(cues: list[Span], found: dict[int, Span]) -> list[Span]:
    if len(found) < 0.9 * len(cues):
        raise SyncError("the sync engine lost too many cues")
    kept = sorted(found, key=lambda n: cues[n][0])
    before = np.array([cues[n] for n in kept])
    after = np.array([found[n] for n in kept])
    lengths = before[:, 1] - before[:, 0]
    stretch = float(np.median((after[:, 1] - after[:, 0])[lengths > 0] / lengths[lengths > 0]))
    starts = np.array([start for start, _ in cues])
    moves = np.interp(starts, before[:, 0], after[:, 0] - before[:, 0])
    return [
        (max(0.0, float(start + move)), max(0.0, float(start + move + (end - start) * stretch)))
        for (start, end), move in zip(cues, moves, strict=True)
    ]
