"""What is done with one download. The order of the steps, and what is stored of them, is in `queue`."""

import re
import tempfile
import threading
from collections.abc import Callable
from datetime import datetime
from pathlib import Path, PurePath
from time import monotonic
from typing import Any, Literal, Protocol

from submon.db.models import Download, DownloadState
from submon.downloads.accounts import RefusalCode
from submon.kinds import Form
from submon.language import MAX_BYTES, decode
from submon.library.roots import WriteProblem
from submon.media import MediaError, MediaInfo, SubtitleTrack, extract_text, probe
from submon.names.tags import form_of
from submon.process import Cancelled
from submon.sync.cues import CueError, TimedText
from submon.sync.evidence import has_enough_lines
from submon.sync.service import TOO_FEW_LINES, Reference, ReferenceKind, SyncResult, Verdict, check_sync

__all__ = ["Cancelled", "Ended", "Files", "check_timing", "read_subtitle", "told_of"]

type Unusable = Literal["too_large", "web_page", "archive", "empty", "not_subtitle", "too_few_lines"]
"""Why what was fetched is no subtitle."""
type SaveProblem = WriteProblem | Literal["name_taken"]
type ChangeProblem = WriteProblem | Literal["changed_since"]
type Outcome = Literal["saved", "undone", "failed", "open", "given_up"]
"""`open`: it could not be finished yet. `given_up`: the owner does not want it finished."""
type Problem = (
    Unusable
    | SaveProblem
    | RefusalCode
    | Literal["video_changed", "folder_away", "not_allowed", "name_too_long", "discarded", "not_wanted"]
    | Literal["another_tried", "same_text", "changed_since"]
    | Literal["interrupted", "unexpected", "transient", "rate_limit", "permanent"]
)
"""Why a download ended without a file. `auth` is one of `RefusalCode`. `not_wanted`: by the time a batch
could save it, the profile did not ask for it any more or the video had one. `another_tried`: it was not
surely right, and a batch went on to the next. The owner can still be asked about it.
`same_text`: a batch had tried the same one from another site."""
type CheckProblem = (
    Unusable
    | Literal["picture", "subtitle_changed", "subtitle_unreadable", "video_changed", "folder_away"]
    | Literal["interrupted", "unexpected", "unfinished_changes"]
)
"""Why a check of the timing of a file that was there ended without an answer."""

_LONGEST_LINE = 5_000
_MOST_CUES = 20_000
_FEWEST_CUES = 5
_MOST_TRACKS = 2
"""Of the texts in the video. For each, the whole video is read."""
_ARCHIVES = (
    b"PK\x03\x04",
    b"PK\x05\x06",
    b"Rar!",
    b"7z\xbc\xaf",
    b"\x1f\x8b",
    b"BZh",
    b"\xfd7zXZ",
    b"\x28\xb5\x2f\xfd",
)
_WEB_PAGE = re.compile(r"<(?:!doctype\s+html|html|head|body)\b", re.IGNORECASE)


class Files(Protocol):
    """Saves in the library folders. It comes from outside, as only `submon.downloads.permission` may change
    files. `folder` is the path of a library folder, and `allowed` where it led when that was allowed."""

    def why_not_savable(
        self, root_id: int, folder: Path, allowed: Path, target: PurePath
    ) -> SaveProblem | None: ...

    def save(
        self,
        root_id: int,
        folder: Path,
        allowed: Path,
        target: PurePath,
        content: bytes,
        tell: Callable[[str], None],
    ) -> SaveProblem | None: ...

    def replace(
        self,
        root_id: int,
        folder: Path,
        allowed: Path,
        target: PurePath,
        content: bytes,
        before: tuple[int, str],
        tell: Callable[[str], None],
    ) -> ChangeProblem | None: ...

    def outcome(self, root_id: int, op_id: str) -> Outcome: ...

    def undo(self, root_id: int, folder: Path, allowed: Path, op_id: str) -> ChangeProblem | None: ...


class Ended(Exception):
    """A download ends without a file, or a check without an answer. `failed`: not because of the file, the
    video or the folder."""

    def __init__(
        self, code: Problem | CheckProblem, *, failed: bool = False, retry_at: datetime | None = None
    ) -> None:
        super().__init__(code)
        self.code = code
        self.failed = failed
        self.retry_at = retry_at


def read_subtitle(content: bytes) -> TimedText:
    """Raises Ended. Its limits come first, as what follows takes longer with each line and cue."""
    if len(content) > MAX_BYTES:
        raise Ended("too_large")
    if content.startswith(_ARCHIVES):
        raise Ended("archive")
    text = decode(content)
    if text is None:
        raise Ended("not_subtitle")
    if not text.strip():
        raise Ended("empty")
    if _WEB_PAGE.search(text[:1000]):
        raise Ended("web_page")
    if max(map(len, text.splitlines())) > _LONGEST_LINE:
        raise Ended("too_large")
    try:
        timed = TimedText.parse(text)
        spans = timed.spans()
    except CueError, ValueError, OverflowError:
        raise Ended("not_subtitle") from None
    if len(spans) > _MOST_CUES:
        raise Ended("too_large")
    if sum(end > start for start, end in spans) < _FEWEST_CUES:
        raise Ended("too_few_lines")
    return timed


type Heard = dict[int | None, Reference]
"""What was read of one video: its texts by the number of their track, and its sound under None."""


def check_timing(
    video: Path,
    subtitle: bytes,
    ending: str,
    *,
    cancel: threading.Event,
    limit: float,
    heard: Heard | None = None,
) -> SyncResult:
    """Compares it with the text in the video first, and then with its sound. Raises Cancelled.

    `refused` says only that the timing could not be confirmed. The result is then that of the first
    comparison with a suggestion, or else of the last. `heard` is filled, and spares the next check of the
    same video most of the time.
    """
    heard = {} if heard is None else heard
    end = monotonic() + limit
    if not has_enough_lines(read_subtitle(subtitle).spans()):
        # It would be refused anyway, but only after the whole video was read.
        return SyncResult(Verdict.REFUSED, None, TOO_FEW_LINES, bad_subtitle=True)
    result = SyncResult(Verdict.REFUSED, None, "nothing to compare with")
    try:
        info = probe(video, cancel=cancel)
    except MediaError:
        return result
    with tempfile.TemporaryDirectory() as scratch:
        file = Path(scratch) / f"subtitle.{ending}"
        file.write_bytes(subtitle)
        for track in _texts(info):
            if (left := end - monotonic()) <= 0:
                return result
            reference = heard.get(track.index)
            if reference is None:
                try:
                    text = extract_text(video, track, Path(scratch), timeout=left, cancel=cancel)
                except MediaError:
                    continue
                reference = Reference(text, ReferenceKind.SUBTITLE)
            result = _likelier(result, check_sync(file, reference, timeout=end - monotonic(), cancel=cancel))
            if reference.speech is not None:
                heard[track.index] = reference
            if result.verdict is not Verdict.REFUSED:
                return result
        if info.audio and (left := end - monotonic()) > 0:
            sound = heard.setdefault(None, Reference(video, ReferenceKind.AUDIO))
            result = _likelier(result, check_sync(file, sound, timeout=left, cancel=cancel))
    return result


def _likelier(before: SyncResult, now: SyncResult) -> SyncResult:
    return before if before.suggestion and now.verdict is Verdict.REFUSED else now


def _texts(info: MediaInfo) -> list[SubtitleTrack]:
    """Not the forced ones, which leave out most of what is said."""
    return [
        track
        for track in info.subtitles
        if track.is_text
        and form_of(track.title, forced=track.forced, hearing_impaired=track.hearing_impaired) != Form.FORCED
    ][:_MOST_TRACKS]


_TIMING = ("reference", "reason", "confidence", "offset", "scale")


def told_of(timing: SyncResult | None) -> dict[str, Any]:
    """What is kept of a comparison, without the texts. None: there was none."""
    if timing is None:
        nothing = dict.fromkeys((*_TIMING, "suggestion"))
        return nothing | {"verdict": "not_checked", "too_few_lines": False}
    likely = timing.suggestion
    return {name: getattr(timing, name) for name in _TIMING} | {
        "verdict": "unconfirmed" if timing.verdict is Verdict.REFUSED else timing.verdict,
        "suggestion": likely and {"offset": likely.offset, "scale": likely.scale, "is_used": False},
        "too_few_lines": timing.reason == TOO_FEW_LINES,
    }


def could_be_compared(timing: dict[str, Any]) -> bool:
    """Whether the video had something to compare with, so that another subtitle may be confirmed."""
    return timing.get("confidence") is not None or bool(timing.get("too_few_lines"))


def used(timing: dict[str, Any], *, like_another: bool = False) -> dict[str, Any]:
    """What is kept once the owner took the suggestion, or another episode confirmed it."""
    return timing | {"suggestion": timing["suggestion"] | {"is_used": True, "like_another": like_another}}


def take_correction(row: Download, *, like_another: bool = False) -> None:
    """Has the suggested one saved. `like_another`: nobody chose it, but another episode of the same release
    confirms it."""
    if like_another:
        row.question = None
    row.state, row.error_code, row.ended_at = DownloadState.SAVING, None, None
    row.content, row.corrected = row.corrected, None
    row.sync = used(row.sync or {}, like_another=like_another)


def event_detail(timing: dict[str, Any] | None) -> dict[str, Any]:
    """What an event says of it."""
    timing = timing or {}
    return {
        "timing": timing.get("verdict"),
        "compared_with": timing.get("reference"),
        **{name: timing.get(name) for name in ("offset", "scale", "suggestion", "too_few_lines", "moved")},
    }
