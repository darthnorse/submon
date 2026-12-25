from collections.abc import Iterable

import numpy as np
from numpy.typing import NDArray

from submon.sync.cues import Span

RATE = 100

type Mask = NDArray[np.bool_]


def speech_mask(cues: Iterable[Span], duration: float) -> Mask:
    mask = np.zeros(max(0, round(duration * RATE)), dtype=np.bool_)
    for start, end in cues:
        mask[max(0, round(start * RATE)) : max(0, round(end * RATE))] = True
    return mask


def agreement(a: Mask, b: Mask) -> float:
    """Pearson correlation where both have speech to compare, so a long intro or credits cannot inflate it."""
    if not (a.any() and b.any()):
        return 0.0
    length = max(len(a), len(b))
    a, b = np.pad(a, (0, length - len(a))), np.pad(b, (0, length - len(b)))
    first = max(int(a.argmax()), int(b.argmax()))
    last = min(len(a) - int(a[::-1].argmax()), len(b) - int(b[::-1].argmax()))
    a, b = a[first:last], b[first:last]
    if not len(a) or a.all() or b.all() or not (a.any() and b.any()):
        return 0.0
    return float(np.corrcoef(a, b)[0, 1])


def delayed(mask: Mask, seconds: float) -> Mask:
    frames = round(seconds * RATE)
    return np.pad(mask, (frames, 0)) if frames >= 0 else mask[-frames:]
