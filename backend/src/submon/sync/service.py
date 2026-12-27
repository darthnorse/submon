import threading
import time
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

import numpy as np

from submon.language import MAX_BYTES, decode
from submon.media import MediaError, probe
from submon.sync.confidence import RATE, Mask, agreement, delayed, shared_window, speech_mask
from submon.sync.cues import CueError, Span, TimedText
from submon.sync.engine import SyncError, align, hear

MAX_SECONDS = 24 * 3600


class ReferenceKind(StrEnum):
    SUBTITLE = "subtitle"
    AUDIO = "audio"


class Verdict(StrEnum):
    ALREADY_SYNCED = "already_synced"
    CORRECTED = "corrected"
    REFUSED = "refused"


@dataclass(frozen=True)
class Reference:
    path: Path
    kind: ReferenceKind


@dataclass(frozen=True)
class SyncThresholds:
    min_confidence: float
    tolerance: float
    min_cues: int = 20
    min_coverage: float = 0.5
    split_gain: float = 0.05
    split_section_gain: float = 0.3


DEFAULTS = {
    ReferenceKind.SUBTITLE: SyncThresholds(min_confidence=0.61, tolerance=0.1),
    ReferenceKind.AUDIO: SyncThresholds(min_confidence=0.62, tolerance=0.3),
}


@dataclass(frozen=True)
class SyncResult:
    verdict: Verdict
    reference: ReferenceKind
    reason: str
    confidence: float | None = None
    offset: float | None = None
    scale: float | None = None
    split: bool = False
    content: bytes | None = None


def check_sync(
    subtitle: Path,
    reference: Reference,
    *,
    thresholds: SyncThresholds | None = None,
    timeout: float = 600,
    cancel: threading.Event | None = None,
) -> SyncResult:
    """Raises Cancelled once `cancel` is set."""
    limits = thresholds or DEFAULTS[reference.kind]
    deadline = time.monotonic() + timeout

    def refuse(reason: str, confidence: float | None = None) -> SyncResult:
        return SyncResult(Verdict.REFUSED, reference.kind, reason, confidence)

    try:
        original = _read(subtitle, exact=True)
        before = _usable_spans(original, "subtitle", limits)
        if reference.kind is ReferenceKind.SUBTITLE:
            spoken = _usable_spans(_read(reference.path), "reference", limits)
            speech = speech_mask(spoken)
        else:
            speech = _listen(reference.path, deadline, cancel)

        best = align(before, speech, split=False, timeout=_left(deadline), cancel=cancel)
        pieces = align(before, speech, split=True, timeout=_left(deadline), cancel=cancel)
    except SyncError as error:
        return refuse(str(error))

    split = _split_is_better(best, pieces, speech, limits)
    if split:
        best = pieces
    window = shared_window(speech_mask(best), speech)
    usable = _with_length(best)
    # The window is rounded to whole frames, so allow one frame at each edge.
    first, last = window[0] - 1 / RATE, window[1] + 1 / RATE
    covered = sum(first <= start and end <= last for start, end in usable)
    if covered < max(limits.min_cues, limits.min_coverage * len(usable)):
        return refuse("the reference covers too little of the subtitle")
    confidence = agreement(speech_mask(best), speech, window)
    if confidence < limits.min_confidence:
        return refuse("the match is too weak", confidence)
    if np.abs(np.array(best) - np.array(before)).max() <= limits.tolerance:
        return SyncResult(Verdict.ALREADY_SYNCED, reference.kind, "already in sync", confidence)
    scale, offset = np.polyfit([start for start, _ in before], [start for start, _ in best], 1)
    return SyncResult(
        Verdict.CORRECTED,
        reference.kind,
        "corrected",
        confidence,
        offset=None if split else float(offset),
        scale=None if split else float(scale),
        split=split,
        content=original.with_spans(best).encode(),
    )


def _read(path: Path, *, exact: bool = False) -> TimedText:
    try:
        with path.open("rb") as file:
            content = file.read(MAX_BYTES + 1)
    except OSError:
        raise SyncError(f"{path.name} cannot be read") from None
    text = decode(content)
    if text is None:
        raise SyncError(f"{path.name} is not a readable subtitle")
    if exact and text.count("\ufffd") > content.count("\ufffd".encode()):
        raise SyncError(f"{path.name} has damaged text, which a new copy would lose")
    try:
        return TimedText.parse(text)
    except CueError as error:
        raise SyncError(f"{path.name} {error}") from None


def _usable_spans(timed: TimedText, name: str, limits: SyncThresholds) -> list[Span]:
    impossible = SyncError(f"the {name} has impossible timestamps")
    try:
        spans = timed.spans()
    except ValueError, OverflowError:
        raise impossible from None
    if spans and max(map(max, spans)) > MAX_SECONDS:
        raise impossible
    if len(_with_length(spans)) < limits.min_cues:
        raise SyncError(f"the {name} has too few cues")
    return spans


def _with_length(spans: list[Span]) -> list[Span]:
    return [(start, end) for start, end in spans if end > start]


def _listen(video: Path, deadline: float, cancel: threading.Event | None) -> Mask:
    try:
        info = probe(video, timeout=_left(deadline), cancel=cancel)
    except MediaError:
        raise SyncError(f"{video.name} cannot be read as a video") from None
    if info.problems:
        raise SyncError(f"{video.name} could not be read fully")
    tracks = info.audio
    if not tracks:
        raise SyncError(f"{video.name} has no audio")
    chosen = next((n for n, track in enumerate(tracks) if track.default), 0)
    delay = tracks[chosen].delay
    if not abs(delay) <= MAX_SECONDS:
        raise SyncError(f"{video.name} has impossible timestamps")
    speech = delayed(hear(video, chosen, timeout=_left(deadline), cancel=cancel), delay)
    return speech[: MAX_SECONDS * RATE]


def _left(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise SyncError("the sync check timed out")
    return remaining


def _split_is_better(whole: list[Span], pieces: list[Span], speech: Mask, limits: SyncThresholds) -> bool:
    """Also judge the moved part alone, because a cut near the end barely changes the whole-file agreement."""
    pairs = zip(whole, pieces, strict=True)
    moved = [pair for pair in pairs if abs(pair[0][0] - pair[1][0]) > limits.tolerance]
    if not moved:
        return False
    before, after = speech_mask(whole), speech_mask(pieces)
    section = min(start for pair in moved for start, _ in pair), max(end for pair in moved for _, end in pair)
    gain = agreement(after, speech, section) - agreement(before, speech, section)
    total = agreement(after, speech, shared_window(after, speech))
    total -= agreement(before, speech, shared_window(before, speech))
    return total >= limits.split_gain or (total > 0 and gain >= limits.split_section_gain)
