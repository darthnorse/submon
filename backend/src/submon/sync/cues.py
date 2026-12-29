import re
from collections.abc import Callable
from dataclasses import dataclass

import pysubs2

from submon.language import decode, shown_lines

type Span = tuple[float, float]

_ROUNDED = 0.02
"""Seconds. Some formats count in hundredths."""


@dataclass(frozen=True)
class _Format:
    timing: re.Pattern[str]
    write: Callable[[float], str]


def _clock(seconds: float, mark: str) -> str:
    ms = round(seconds * 1000)
    return f"{ms // 3_600_000:02}:{ms // 60_000 % 60:02}:{ms // 1000 % 60:02}{mark}{ms % 1000:03}"


def _ass_clock(seconds: float) -> str:
    cs = round(seconds * 100)
    return f"{cs // 360_000}:{cs // 6000 % 60:02}:{cs // 100 % 60:02}.{cs % 100:02}"


_TIME = r"((?:\d+:)?\d{1,2}:\d{1,2}[.,]\d{1,3})"
_ARROW = re.compile(rf"^([ \t]*){_TIME}([ \t]*-->[ \t]*){_TIME}", re.MULTILINE)
_ASS_TIME = r"(\d+:\d{1,2}:\d{1,2}[.:]\d{1,3})"
_DIALOGUE = re.compile(
    rf"^(Dialogue:[^,\n]*,[ \t]*){_ASS_TIME}([ \t]*,[ \t]*){_ASS_TIME}(?=[ \t]*,)", re.MULTILINE
)
_WORD_TIME = re.compile(r"<((?:\d{1,4}:)?\d{2}:\d{2}\.\d{3})>")
_BLANK_LINE = re.compile(r"\r?\n[ \t]*\r?\n")
_FORMATS = {
    "srt": _Format(_ARROW, lambda seconds: _clock(seconds, ",")),
    "vtt": _Format(_ARROW, lambda seconds: _clock(seconds, ".")),
    "ass": _Format(_DIALOGUE, _ass_clock),
    "ssa": _Format(_DIALOGUE, _ass_clock),
}


class CueError(Exception):
    pass


@dataclass(frozen=True)
class TimedText:
    """Subtitle text whose timestamps can be replaced while every other character stays as it was."""

    text: str
    kind: str

    @classmethod
    def parse(cls, text: str) -> TimedText:
        try:
            kind = pysubs2.formats.autodetect_format(text)
        except pysubs2.exceptions.Pysubs2Error:
            raise CueError("is not a recognised subtitle") from None
        if kind not in _FORMATS:
            raise CueError(f"is a {kind} subtitle, which cannot be synced")
        return cls(text, kind)

    def spans(self) -> list[Span]:
        return [(_seconds(m[2]), _seconds(m[4])) for m in _FORMATS[self.kind].timing.finditer(self.text)]

    def with_spans(self, spans: list[Span]) -> str:
        layout = _FORMATS[self.kind]
        cues = list(layout.timing.finditer(self.text))
        pieces = [self.text[: cues[0].start()]]
        for n, (cue, new) in enumerate(zip(cues, spans, strict=True)):
            pieces.append(f"{cue[1]}{layout.write(new[0])}{cue[3]}{layout.write(new[1])}")
            body = self.text[cue.end() : cues[n + 1].start() if n + 1 < len(cues) else None]
            if self.kind == "vtt":
                blank = _BLANK_LINE.search(body)
                own = blank.start() if blank else len(body)
                words = _move_words(body[:own], _seconds(cue[2]), _seconds(cue[4]), new, layout.write)
                body = words + body[own:]
            pieces.append(body)
        return "".join(pieces)


def move(span: Span, scale: float, offset: float) -> Span:
    return max(0.0, span[0] * scale + offset), max(0.0, span[1] * scale + offset)


def moved_by(content: bytes, seconds: float) -> bytes:
    """All its times moved, and each other byte as it was, except in UTF-16. Raises CueError, also when a line
    that is shown would stay where it is."""
    if not seconds:
        return content
    text = decode(content)
    if text is None:
        raise CueError("is not a readable subtitle")
    timed = TimedText.parse(text)
    try:
        spans = timed.spans()
    except ValueError, OverflowError:
        raise CueError("has impossible times") from None
    if not spans:
        raise CueError("has no lines")
    moved = with_times_of(timed.with_spans([move(span, 1.0, seconds) for span in spans]).encode(), content)
    wanted = [move((line.start, line.end), 1.0, seconds) for line in shown_lines(content)]
    now = [(line.start, line.end) for line in shown_lines(moved)]
    if len(now) != len(wanted) or any(
        abs(have - want) > _ROUNDED
        for each, other in zip(now, wanted, strict=True)
        for have, want in zip(each, other, strict=True)
    ):
        raise CueError("has lines whose times SubMon cannot change")
    return moved


def can_be_moved(content: bytes) -> bool:
    try:
        moved_by(content, 1.0)
    except CueError:
        return False
    else:
        return True


def with_times_of(corrected: bytes, original: bytes) -> bytes:
    """`original` with the times of `corrected`, its new version in UTF-8, and each other byte as it was.

    Gives `corrected` itself where the times are not in ASCII, as in UTF-16."""
    new = TimedText.parse(corrected.decode())
    # Each byte becomes one character and the same byte again, whatever it means.
    old = TimedText(original.decode("latin-1"), new.kind)
    spans = new.spans()
    return old.with_spans(spans).encode("latin-1") if len(old.spans()) == len(spans) else corrected


def _move_words(body: str, start: float, end: float, new: Span, write: Callable[[float], str]) -> str:
    stretch = (new[1] - new[0]) / (end - start) if end > start else 1.0
    return _WORD_TIME.sub(lambda m: f"<{write(max(0.0, new[0] + (_seconds(m[1]) - start) * stretch))}>", body)


def _seconds(stamp: str) -> float:
    *larger, seconds, fraction = re.split(r"[:.,]", stamp)
    whole = 0
    for part in (*larger, seconds):
        whole = whole * 60 + int(part)
    return whole + float(f"0.{fraction}")
