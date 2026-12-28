"""Whether lines belong to speech, judged stretch by stretch.

One number for a whole film cannot tell: a subtitle of another film can agree with it by chance as well as
the right one does. Many stretches that each want the same shift by themselves do not happen by chance.
"""

from collections.abc import Callable
from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray

from submon.sync.cues import Span

RATE = 100
FURTHEST = 120
"""Seconds a subtitle may be off in all."""
REACH = 60
"""Seconds in which each stretch looks for a shift of its own, around that of the whole."""
SCALES = (1.0, 24 / 23.976, 23.976 / 24, 25 / 23.976, 23.976 / 25, 25 / 24, 24 / 25)
_COARSE = 5
_PEAK = 150
"""Frames on each side of a peak that still belong to it."""
_ENDS = 25
"""Lines of the first and the last stretch, which a longer one would outvote."""
_FEWEST_AGREEING = 3
_LIKELY = 0.8
"""Share of the lines that must agree. Half a subtitle of another film reaches 0.71."""
FEWEST_LINES = 100
"""With fewer there are too few stretches: 76 lines of another film came close to being confirmed."""
_LONGEST_LINE = 30
"""Seconds. What stands for longer is a sign or a mark over the film, and nothing that is said."""
_LONGEST_STRETCH = 3 * 3600
"""Seconds from its first line to its last. The memory that a stretch takes grows with them."""

type Mask = NDArray[np.bool_]
type _Signal = NDArray[np.float64]


@dataclass(frozen=True)
class Limits:
    window: int
    """Lines in one stretch. Each begins in the middle of the one before."""
    tolerance: float
    """Seconds by which stretches may differ and still want the same shift."""
    clear: float
    """By how much the best match of a stretch must beat all others, in standard deviations, to count against
    the common shift. Below it the stretch says nothing."""
    agreeing: float
    """Least share of the lines in stretches that want the common shift."""
    silent: float
    """Largest share of the lines in a row that may say nothing."""


@dataclass(frozen=True)
class Window:
    first: int
    last: int
    shift: float
    margin: float


@dataclass(frozen=True)
class Finding:
    confirmed: bool
    likely: bool
    """Not confirmed, but better than any other answer."""
    scale: float
    offset: float
    share: float
    """Of the lines, those in stretches that want this shift."""
    windows: tuple[Window, ...] = ()


def spoken(cues: list[Span]) -> list[Span]:
    """What can say where speech is, in order. Styled subtitles draw a line several times at once, which
    does not make it several lines, also when they differ by less than a frame."""
    distinct = {(round(start * RATE), round(end * RATE)): (start, end) for start, end in cues}
    return sorted(cue for (first, last), cue in distinct.items() if 0 < last - first <= _LONGEST_LINE * RATE)


def has_enough_lines(cues: list[Span]) -> bool:
    return len(spoken(cues)) >= FEWEST_LINES


def speech_mask(cues: list[Span]) -> Mask:
    frames = np.rint(np.array(cues) * RATE).astype(np.int64)
    length = frames[:, 1].max()
    starts, ends = frames[frames[:, 1] > frames[:, 0]].T
    # Counting how many cues are open keeps the cost independent of how much they overlap.
    changes = np.bincount(starts, minlength=length + 1) - np.bincount(ends, minlength=length + 1)
    mask: Mask = np.cumsum(changes)[:length] > 0
    return mask


def delayed(mask: Mask, seconds: float) -> Mask:
    frames = round(seconds * RATE)
    return np.pad(mask, (frames, 0)) if frames >= 0 else mask[-frames:]


def examine(cues: list[Span], speech: Mask, limits: Limits, go_on: Callable[[], None]) -> Finding:
    """`go_on` is called before each longer step, and stops everything by raising."""
    lines = np.array(spoken(cues))
    sound = speech.astype(np.float64)
    if len(lines) < 2 or not sound.any() or sound.all():
        return Finding(False, False, 1.0, 0.0, 0.0)
    scale, offset = _whole(lines, sound, go_on)
    placed = lines * scale + offset
    windows = []
    for first, last in _stretches(len(lines), limits.window):
        go_on()
        windows.append(_look(placed, sound, first, last))
    return judge(windows, len(lines), scale, offset, limits)


def judge(windows: list[Window], count: int, scale: float, offset: float, limits: Limits) -> Finding:
    """A stretch finds the common shift by chance about once in a hundred times, so agreeing needs no
    threshold of its own. The first and the last lines have to agree too: a cut there leaves the rest right.
    """

    def wants(window: Window, shift: float) -> bool:
        return abs(window.shift - shift) <= limits.tolerance

    told = [w for w in windows if w.margin > 0]
    if not told:
        return Finding(False, False, scale, offset, 0.0, tuple(windows))
    most = max(told, key=lambda one: sum(w.last - w.first for w in told if wants(w, one.shift)))
    common = float(np.median([w.shift for w in told if wants(w, most.shift)]))
    agreeing = [w for w in told if wants(w, common)]
    covered = np.zeros(count, bool)
    for w in agreeing:
        covered[w.first : w.last] = True
    share = float(covered.mean())
    edges = np.flatnonzero(np.diff(np.concatenate([[1], covered, [1]])))
    confirmed = (
        count >= FEWEST_LINES
        and all(_end(count, last) in {(w.first, w.last) for w in agreeing} for last in (False, True))
        and share >= limits.agreeing
        and max(np.diff(edges)[::2], default=0) <= limits.silent * count
        and not any(w.margin >= limits.clear and not wants(w, common) for w in told)
    )
    likely = not confirmed and len(agreeing) >= _FEWEST_AGREEING and share >= _LIKELY
    return Finding(confirmed, likely, scale, offset + common, share, tuple(windows))


def _end(count: int, last: bool) -> tuple[int, int]:
    return (max(0, count - _ENDS), count) if last else (0, min(_ENDS, count))


def _stretches(count: int, size: int) -> list[tuple[int, int]]:
    starts = range(0, max(1, count - size // 2), max(1, size // 2))
    found = {(first, min(first + size, count)) for first in starts}
    return sorted(found | {_end(count, False), _end(count, True)})


def _whole(lines: _Signal, sound: _Signal, go_on: Callable[[], None]) -> tuple[float, float]:
    """The one scale and shift that fit best. Coarse, as every stretch is looked at closely afterwards."""
    usable = len(sound) // _COARSE * _COARSE
    coarse = sound[:usable].reshape(-1, _COARSE).mean(axis=1)
    rate = RATE // _COARSE
    best = (-np.inf, 1.0, 0.0)
    for scale in SCALES:
        go_on()
        mask = speech_mask([(a, b) for a, b in lines * scale]).astype(np.float64)
        mask = mask[: len(mask) // _COARSE * _COARSE].reshape(-1, _COARSE).mean(axis=1)
        curve = _match(mask, coarse, FURTHEST * rate, 0)
        at = int(curve.argmax())
        best = max(best, (float(curve[at]), scale, (at - FURTHEST * rate) / rate))
    return best[1], best[2]


def _look(placed: _Signal, sound: _Signal, first: int, last: int) -> Window:
    start = placed[first, 0]
    if placed[last - 1, 0] - start > _LONGEST_STRETCH:
        return Window(first, last, 0.0, 0.0)
    mask = speech_mask([(a - start, b - start) for a, b in placed[first:last]]).astype(np.float64)
    curve = _match(mask, sound, REACH * RATE, round(start * RATE))
    at = int(curve.argmax())
    away = np.abs(np.arange(len(curve)) - at) > _PEAK
    spread = float(curve[away].std())
    if not spread:
        return Window(first, last, 0.0, 0.0)
    return Window(
        first,
        last,
        shift=at / RATE - REACH,
        margin=float(curve[at] - curve[away].max()) / spread,
    )


def _match(mask: _Signal, sound: _Signal, reach: int, start: int) -> _Signal:
    """How well the mask fits the sound for each shift of up to `reach` frames around `start`."""
    around = np.zeros(len(mask) + 2 * reach)
    first = start - reach
    source = sound[max(0, first) : max(0, first + len(around))]
    at = max(0, -first)
    around[at : at + len(source)] = source[: len(around) - at]
    # Nothing is known before the start and after the end, which is not the same as silence.
    around[at : at + len(source)] -= source.mean() if len(source) else 0
    level = mask - mask.mean()
    size = len(around) + len(mask)
    spectrum = np.fft.rfft(around, size) * np.conj(np.fft.rfft(level, size))
    curve: _Signal = np.fft.irfft(spectrum, size)[: 2 * reach + 1]
    return curve / (np.linalg.norm(level) or 1)
