import threading
import time
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from submon.language import MAX_BYTES, decode
from submon.media import MediaError, MediaInfo, probe
from submon.process import Cancelled
from submon.sync.cues import CueError, Span, TimedText, move
from submon.sync.engine import SyncError, hear
from submon.sync.evidence import (
    RATE,
    Limits,
    Mask,
    delayed,
    examine,
    has_enough_lines,
    speech_mask,
    spoken,
)

MAX_SECONDS = 24 * 3600
_SLOWEST_READ = 25_000_000
"""Bytes a second."""


class ReferenceKind(StrEnum):
    SUBTITLE = "subtitle"
    AUDIO = "audio"


class Verdict(StrEnum):
    ALREADY_SYNCED = "already_synced"
    CORRECTED = "corrected"
    REFUSED = "refused"


@dataclass
class Reference:
    path: Path
    kind: ReferenceKind
    speech: Mask | None = None
    """Set by the first comparison. With it, later ones do not read the file again."""


LIMITS = {
    ReferenceKind.SUBTITLE: Limits(window=50, tolerance=0.6, clear=1.0, agreeing=0.7, silent=0.25),
    ReferenceKind.AUDIO: Limits(window=80, tolerance=0.6, clear=0.75, agreeing=0.7, silent=0.25),
}
"""Chosen on the six films of `spike/bench_sync_real.py`. How they did on others is in decision 0001."""

TOO_FEW_LINES = "the subtitle has too few cues"

LEFT_ALONE = {ReferenceKind.SUBTITLE: 0.3, ReferenceKind.AUDIO: 0.5}
"""Seconds. Subtitles that fit come up to 0.5 s before the speech, so moving by less makes none better."""


@dataclass(frozen=True)
class Suggestion:
    """The most likely correction of a subtitle that could not be confirmed. Some lines may stay wrong."""

    offset: float
    scale: float
    content: bytes


@dataclass(frozen=True)
class SyncResult:
    verdict: Verdict
    reference: ReferenceKind | None
    """None when it was compared with nothing."""
    reason: str
    confidence: float | None = None
    """Share of the lines in stretches that want the same shift."""
    offset: float | None = None
    scale: float | None = None
    content: bytes | None = None
    """Only of a confirmed correction, so that nobody saves a guess by mistake."""
    suggestion: Suggestion | None = None
    bad_subtitle: bool = False
    """It cannot be compared with anything, whatever the video has."""


def time_limit(size: int) -> float:
    """Seconds for one pass over a video of `size` bytes, as FFmpeg reads all of it."""
    return 300 + size / _SLOWEST_READ


def check_sync(
    subtitle: Path,
    reference: Reference,
    *,
    timeout: float,
    cancel: threading.Event | None = None,
) -> SyncResult:
    """Raises Cancelled once `cancel` is set."""
    kind = reference.kind
    deadline = time.monotonic() + timeout

    def go_on() -> None:
        if cancel and cancel.is_set():
            raise Cancelled
        _left(deadline)

    try:
        original = _read(subtitle, exact=True)
        before = _usable_spans(original, "subtitle")
    except SyncError as error:
        return SyncResult(Verdict.REFUSED, kind, str(error), bad_subtitle=True)
    try:
        if reference.speech is None:
            reference.speech = (
                speech_mask(spoken(_usable_spans(_read(reference.path), "reference")))
                if kind is ReferenceKind.SUBTITLE
                else _listen(reference.path, deadline, cancel)
            )
        found = examine(before, reference.speech, LIMITS[kind], go_on)
    except SyncError as error:
        return SyncResult(Verdict.REFUSED, kind, str(error))

    after = [move(span, found.scale, found.offset) for span in before]
    moves = max(abs(new[0] - old[0]) for new, old in zip(after, before, strict=True)) > LEFT_ALONE[kind]
    content = original.with_spans(after).encode() if moves and (found.confirmed or found.likely) else None
    if not found.confirmed:
        suggestion = content and Suggestion(found.offset, found.scale, content)
        reason = "only a part of the lines agree" if found.likely else "the lines do not agree on a shift"
        return SyncResult(Verdict.REFUSED, kind, reason, found.share, suggestion=suggestion or None)
    if content is None:
        return SyncResult(Verdict.ALREADY_SYNCED, kind, "already in sync", found.share)
    return SyncResult(
        Verdict.CORRECTED, kind, "corrected", found.share, found.offset, found.scale, content=content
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


def _usable_spans(timed: TimedText, name: str) -> list[Span]:
    impossible = SyncError(f"the {name} has impossible timestamps")
    try:
        spans = timed.spans()
    except ValueError, OverflowError:
        raise impossible from None
    if spans and max(map(max, spans)) > MAX_SECONDS:
        raise impossible
    if not has_enough_lines(spans):
        raise SyncError(TOO_FEW_LINES if name == "subtitle" else f"the {name} has too few cues")
    return spans


def sound_of(info: MediaInfo) -> int | None:
    """The track to listen to, by its number among those with sound."""
    if not info.audio:
        return None
    return next((n for n, track in enumerate(info.audio) if track.default), 0)


def _listen(video: Path, deadline: float, cancel: threading.Event | None) -> Mask:
    try:
        info = probe(video, timeout=_left(deadline), cancel=cancel)
    except MediaError:
        raise SyncError(f"{video.name} cannot be read as a video") from None
    if info.problems:
        raise SyncError(f"{video.name} could not be read fully")
    chosen = sound_of(info)
    if chosen is None:
        raise SyncError(f"{video.name} has no audio")
    delay = info.audio[chosen].delay
    if not abs(delay) <= MAX_SECONDS:
        raise SyncError(f"{video.name} has impossible timestamps")
    speech = delayed(hear(video, chosen, timeout=_left(deadline), cancel=cancel), delay)
    return speech[: MAX_SECONDS * RATE]


def _left(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise SyncError("the sync check timed out")
    return remaining
