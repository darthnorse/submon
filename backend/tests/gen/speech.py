import subprocess
import tempfile
import wave
from functools import cache
from pathlib import Path

import numpy as np
from numpy.typing import NDArray

from gen.subtitles import Cue

RATE = 22050
VOICES = {"en": "en-us", "es": "es", "sv": "sv"}


@cache
def _spoken(text: str, language: str) -> NDArray[np.int16]:
    with tempfile.TemporaryDirectory() as scratch:
        path = Path(scratch) / "line.wav"
        command = ["espeak-ng", "-v", VOICES[language], "-w", str(path), "--", text]
        subprocess.run(command, check=True, capture_output=True, timeout=30)
        with wave.open(str(path)) as file:
            assert file.getframerate() == RATE
            samples = np.frombuffer(file.readframes(file.getnframes()), dtype=np.int16)
    loud = np.flatnonzero(np.abs(samples) > 200)
    return samples[loud[0] : loud[-1] + 1]


def speak(cues: list[Cue], language: str, path: Path) -> list[Cue]:
    """Lines that would overlap start later, so use the returned cues as the truth."""
    placed: list[tuple[Cue, NDArray[np.int16]]] = []
    clock = 0.0
    for cue in cues:
        samples = _spoken(cue.text, language)
        start = max(cue.start, clock)
        end = start + len(samples) / RATE
        placed.append((Cue(round(start, 3), round(end, 3), cue.text), samples))
        clock = end + 0.15
    # Digital silence would make speech detection easier than any real recording does.
    track = np.random.default_rng(1).normal(0, 60, round((clock + 5) * RATE)).astype(np.int16)
    for cue, samples in placed:
        first = round(cue.start * RATE)
        track[first : first + len(samples)] += samples // 2
    with wave.open(str(path), "wb") as file:
        file.setnchannels(1)
        file.setsampwidth(2)
        file.setframerate(RATE)
        file.writeframes(track.tobytes())
    return [cue for cue, _ in placed]
