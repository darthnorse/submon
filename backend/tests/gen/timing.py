from dataclasses import replace

import pysubs2

from gen.subtitles import Cue


def shift(cues: list[Cue], seconds: float) -> list[Cue]:
    return cut(cues, 0, seconds)


def scale(cues: list[Cue], factor: float) -> list[Cue]:
    return [replace(cue, start=cue.start * factor, end=cue.end * factor) for cue in cues]


def cut(cues: list[Cue], at: float, seconds: float) -> list[Cue]:
    return [
        replace(cue, start=cue.start + seconds, end=cue.end + seconds) if cue.start >= at else cue
        for cue in cues
    ]


def start_errors(content: bytes, truth: list[Cue]) -> list[float]:
    starts = [event.start / 1000 for event in pysubs2.SSAFile.from_string(content.decode())]
    return [abs(start - cue.start) for start, cue in zip(starts, truth, strict=True)]
