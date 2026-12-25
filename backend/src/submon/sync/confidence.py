import numpy as np
from numpy.typing import NDArray

from submon.sync.cues import Span

RATE = 100

type Mask = NDArray[np.bool_]


def speech_mask(cues: list[Span]) -> Mask:
    frames = np.rint(np.array(cues) * RATE).astype(np.int64)
    length = frames[:, 1].max()
    starts, ends = frames[frames[:, 1] > frames[:, 0]].T
    # Counting how many cues are open keeps the cost independent of how much they overlap.
    changes = np.bincount(starts, minlength=length + 1) - np.bincount(ends, minlength=length + 1)
    mask: Mask = np.cumsum(changes)[:length] > 0
    return mask


def shared_window(a: Mask, b: Mask) -> Span:
    """Where both have speech to compare, so a long intro or credits cannot change the agreement."""
    if not (a.any() and b.any()):
        return 0.0, 0.0
    first = max(int(a.argmax()), int(b.argmax()))
    last = min(len(a) - int(a[::-1].argmax()), len(b) - int(b[::-1].argmax()))
    return first / RATE, max(first, last) / RATE


def agreement(a: Mask, b: Mask, window: Span) -> float:
    first, last = (round(edge * RATE) for edge in window)
    a, b = (np.pad(mask[first:last], (0, last - first - len(mask[first:last]))) for mask in (a, b))
    if a.all() or b.all() or not (a.any() and b.any()):
        return 0.0
    return float(np.corrcoef(a, b)[0, 1])


def delayed(mask: Mask, seconds: float) -> Mask:
    frames = round(seconds * RATE)
    return np.pad(mask, (frames, 0)) if frames >= 0 else mask[-frames:]
