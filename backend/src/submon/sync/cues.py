import re
from collections.abc import Callable
from dataclasses import dataclass

import pysubs2

type Span = tuple[float, float]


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
_ASS_TIME = r"[ \t]*(\d+:\d{1,2}:\d{1,2}[.:]\d{1,3})[ \t]*"
_DIALOGUE = re.compile(rf"^(Dialogue:[^,\n]*,){_ASS_TIME}(,){_ASS_TIME}(?=,)", re.MULTILINE)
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
        remaining = iter(spans)

        def replace(match: re.Match[str]) -> str:
            start, end = next(remaining)
            return f"{match[1]}{layout.write(start)}{match[3]}{layout.write(end)}"

        return layout.timing.sub(replace, self.text)


def _seconds(stamp: str) -> float:
    *larger, seconds, fraction = re.split(r"[:.,]", stamp)
    whole = 0
    for part in (*larger, seconds):
        whole = whole * 60 + int(part)
    return whole + float(f"0.{fraction}")
