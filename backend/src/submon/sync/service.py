import time
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

import numpy as np

from submon.language import MAX_BYTES, decode
from submon.sync.confidence import agreement, speech_mask
from submon.sync.cues import CueError, Span, TimedText
from submon.sync.engine import SyncError, align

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
    split_gain: float = 0.05


DEFAULTS = {
    ReferenceKind.SUBTITLE: SyncThresholds(min_confidence=0.5, tolerance=0.1),
    ReferenceKind.AUDIO: SyncThresholds(min_confidence=0.5, tolerance=0.3),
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
    subtitle: Path, reference: Reference, *, thresholds: SyncThresholds | None = None, timeout: float = 600
) -> SyncResult:
    limits = thresholds or DEFAULTS[reference.kind]
    deadline = time.monotonic() + timeout

    def refuse(reason: str, confidence: float | None = None) -> SyncResult:
        return SyncResult(Verdict.REFUSED, reference.kind, reason, confidence)

    if reference.kind is ReferenceKind.AUDIO:
        return refuse("audio references are not supported yet")
    try:
        original = _read(subtitle)
        before, spoken = original.spans(), _read(reference.path).spans()
        for name, spans in (("subtitle", before), ("reference", spoken)):
            if len(spans) < limits.min_cues:
                return refuse(f"the {name} has too few cues")
            if max(end for _, end in spans) > MAX_SECONDS or not any(end > start for start, end in spans):
                return refuse(f"the {name} has impossible timestamps")

        def attempt(split: bool) -> tuple[list[Span], float]:
            left = max(0.001, deadline - time.monotonic())
            moved = align(before, spoken, split=split, timeout=left)
            return moved, _agreement(moved, spoken)

        best, confidence = attempt(split=False)
        pieces, pieces_confidence = attempt(split=True)
    except SyncError as error:
        return refuse(str(error))

    split = pieces_confidence >= confidence + limits.split_gain
    if split:
        best, confidence = pieces, pieces_confidence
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


def _read(path: Path) -> TimedText:
    try:
        with path.open("rb") as file:
            content = file.read(MAX_BYTES + 1)
    except OSError:
        raise SyncError(f"{path.name} cannot be read") from None
    text = decode(content) if len(content) <= MAX_BYTES else None
    if text is None:
        raise SyncError(f"{path.name} is not a readable subtitle")
    try:
        return TimedText.parse(text)
    except CueError as error:
        raise SyncError(f"{path.name} {error}") from None


def _agreement(a: list[Span], b: list[Span]) -> float:
    duration = max(end for _, end in a + b)
    return agreement(speech_mask(a, duration), speech_mask(b, duration))
