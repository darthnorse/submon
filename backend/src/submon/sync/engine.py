import sys
import tempfile
from pathlib import Path

import numpy as np
import pysubs2

from submon.process import ToolError, ToolTimeout, run_tool
from submon.sync.cues import Span

_FFSUBSYNC = Path(sys.executable).with_name("ffsubsync")


class SyncError(Exception):
    pass


def align(cues: list[Span], reference: list[Span], *, split: bool, timeout: float) -> list[Span]:
    """Give ffsubsync numbered timings only: it rejects some ASS files and shortens cues over 10 seconds."""
    with tempfile.TemporaryDirectory() as scratch:
        source, other, output = (
            Path(scratch) / f"{name}.srt" for name in ("subtitle", "reference", "output")
        )
        _write(source, cues)
        _write(other, reference)
        command = [str(_FFSUBSYNC), str(other), "-i", str(source), "-o", str(output)]
        if split:
            command.append("--split-penalty")
        try:
            run_tool(command, timeout=timeout, warnings_are_errors=False)
            events = pysubs2.SSAFile.load(str(output), encoding="utf-8")
        except ToolTimeout:
            raise SyncError("the sync engine timed out") from None
        except ToolError, OSError, UnicodeDecodeError, pysubs2.exceptions.Pysubs2Error:
            raise SyncError("the sync engine failed") from None
    return _moved(cues, {int(event.plaintext): (event.start / 1000, event.end / 1000) for event in events})


def _write(path: Path, cues: list[Span]) -> None:
    events = [
        pysubs2.SSAEvent(round(start * 1000), round(end * 1000), str(n))
        for n, (start, end) in enumerate(cues)
    ]
    file = pysubs2.SSAFile()
    file.events = events
    file.save(str(path), encoding="utf-8")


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
