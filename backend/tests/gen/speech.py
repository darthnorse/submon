import subprocess
import tempfile
import wave
from functools import cache
from pathlib import Path

import numpy as np
from numpy.typing import NDArray

from gen.subtitles import Cue, to_srt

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


def make_spoken_film(path: Path, cues: list[Cue], language: str) -> None:
    """With these lines spoken and written inside it, and a clock on its picture."""
    with tempfile.TemporaryDirectory(dir=path.parent) as scratch:
        sound, text, made = (Path(scratch) / name for name in ("s.wav", "s.srt", "made.mkv"))
        spoken = speak(cues, language, sound)
        text.write_text(to_srt(spoken))
        picture = f"testsrc=size=640x360:rate=10:duration={spoken[-1].end + 5}"
        command = [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            picture,
            "-i",
            str(sound),
            "-i",
            str(text),
        ]
        command += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac"]
        command += [
            "-c:s",
            "copy",
            "-metadata:s:1",
            "language=eng",
            "-metadata:s:2",
            "language=eng",
            str(made),
        ]
        subprocess.run(command, check=True, capture_output=True, timeout=300)
        made.rename(path)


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
