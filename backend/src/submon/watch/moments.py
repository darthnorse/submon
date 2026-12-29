"""Which 20 seconds of a video show best whether a subtitle fits. Only its sound decides, as the times of the
subtitle are what is in doubt."""

from dataclasses import dataclass
from itertools import pairwise
from math import inf
from typing import Literal

import numpy as np

from submon.sync.evidence import RATE, Mask

type ClipPlace = Literal["start", "middle", "end"]

CLIP = 20.0
PIECE = 120.0
MOST_PIECES = 3

_AT: dict[ClipPlace, float] = {"start": 0.1, "middle": 0.5, "end": 0.85}
"""Shares of the video, which leave out its opening and its closing credits."""
_SHORT = 180.0
FEWEST_SPOKEN = 3.0
_GOOD = (0.3, 0.8)
"""Share of speech. With more of it, there are too few gaps to see whether the text keeps to them."""
_BEFORE = 1.0
_PAUSE = 0.3
"""Shorter ones are inside a line."""
_SOUND = 0.2
"""Shorter ones are no line."""


@dataclass(frozen=True)
class Moment:
    start: float
    spoken: float
    is_good: bool


def places_of(duration: float | None) -> dict[ClipPlace, tuple[float, float]]:
    """From where to where each is looked for."""
    if duration is None or duration < _SHORT:
        return {"start": (0.0, inf if duration is None else duration)}
    ends = [*(share * duration for share in _AT.values()), duration]
    return dict(zip(_AT, pairwise(ends), strict=True))


def moment_in(speech: Mask, length: float, *, is_beginning: bool = False) -> Moment | None:
    """The first good one, or else that with the most speech. It begins shortly before a line, and never
    within one.

    `is_beginning`: nothing comes before it, so that a line at its very start is a whole one."""
    frames = round(length * RATE)
    best: Moment | None = None
    ended = 0
    for first, last in _lines(speech):
        begin = max(first - round(_BEFORE * RATE), ended)
        ended = last
        if begin + frames > len(speech):
            break
        if first == 0 and not is_beginning:
            # It may have begun before this piece.
            continue
        spoken = float(speech[begin : begin + frames].sum()) / RATE
        found = Moment(begin / RATE, spoken, _GOOD[0] <= spoken / length <= _GOOD[1])
        if found.is_good:
            return found
        if spoken >= FEWEST_SPOKEN and (best is None or spoken > best.spoken):
            best = found
    return best


def most_spoken(speech: Mask, length: float) -> Moment | None:
    """For a sound without a usable pause: where the most speech is, wherever that begins."""
    frames = round(length * RATE)
    if len(speech) < frames:
        return None
    until = np.concatenate([[0], np.cumsum(speech)])
    spoken = until[frames:] - until[:-frames]
    begin = int(np.argmax(spoken))
    found = Moment(begin / RATE, float(spoken[begin]) / RATE, False)
    return found if found.spoken >= FEWEST_SPOKEN else None


def _lines(speech: Mask) -> list[tuple[int, int]]:
    edges = np.flatnonzero(np.diff(np.concatenate([[0], speech.astype(np.int8), [0]])))
    lines: list[tuple[int, int]] = []
    for first, last in edges.reshape(-1, 2).tolist():
        if lines and first - lines[-1][1] < _PAUSE * RATE:
            lines[-1] = lines[-1][0], last
        else:
            lines.append((first, last))
    return [(first, last) for first, last in lines if last - first >= _SOUND * RATE]
