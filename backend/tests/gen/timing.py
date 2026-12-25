from bisect import bisect_left
from dataclasses import replace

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


def residuals(actual: list[Cue], truth: list[Cue]) -> list[float]:
    """Distance to the nearest true cue with the same text, so one dropped cue cannot offset the rest."""
    starts: dict[str, list[float]] = {}
    for cue in sorted(truth, key=lambda cue: cue.start):
        starts.setdefault(cue.text, []).append(cue.start)
    found = []
    for cue in actual:
        options = starts[cue.text]
        near = bisect_left(options, cue.start)
        found.append(min(abs(cue.start - start) for start in options[max(0, near - 1) : near + 1]))
    return found
