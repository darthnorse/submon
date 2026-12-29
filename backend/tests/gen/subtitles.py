import random
import struct
from collections.abc import Callable
from dataclasses import dataclass

from gen.dialogue import LINES


@dataclass(frozen=True)
class Cue:
    start: float
    end: float
    text: str


def make_cues(language: str, *, count: int, seed: int, start: float = 5.0) -> list[Cue]:
    rng = random.Random(seed)
    cues = []
    clock = start
    for _ in range(count):
        text = rng.choice(LINES[language])
        length = round(max(0.9, len(text) / 17 + rng.uniform(-0.2, 0.6)), 3)
        cues.append(Cue(round(clock, 3), round(clock + length, 3), text))
        pause = rng.uniform(4, 12) if rng.random() < 0.15 else rng.uniform(0.11, 2.5)
        clock += length + pause
    return cues


def with_texts(texts: list[str]) -> list[Cue]:
    return [Cue(n * 3 + 1, n * 3 + 3, text) for n, text in enumerate(texts)]


def _in_pairs(texts: list[str]) -> list[str]:
    return [f"{first}\n{second}" for first, second in zip(texts[::2], texts[1::2], strict=True)]


def _alternate(a: list[str], b: list[str]) -> list[str]:
    return [text for pair in zip(a, b, strict=True) for text in pair]


def _stack(a: list[str], b: list[str]) -> list[str]:
    return [f"{first}\n{second}" for first, second in zip(a, b, strict=True)]


BILINGUAL_LAYOUTS: dict[str, Callable[[list[str], list[str]], list[str]]] = {
    "one_after_the_other": lambda a, b: a + b,
    "alternating": _alternate,
    "alternating_pairs": lambda a, b: _alternate(_in_pairs(a), _in_pairs(b)),
    "two_and_one": lambda a, b: _stack(_in_pairs(a), b[::2]),
    "one_and_two": lambda a, b: _stack(a[::2], _in_pairs(b)),
    "two_and_two": lambda a, b: _stack(_in_pairs(a), _in_pairs(b)),
}


def translate_cues(cues: list[Cue], language: str, *, seed: int) -> list[Cue]:
    rng = random.Random(seed)
    source = next(lines for lines in LINES.values() if cues[0].text in lines)
    dropped = set(rng.sample(range(len(cues)), round(len(cues) * 0.07)))
    translated: list[Cue] = []
    for index, cue in enumerate(cues):
        if index in dropped:
            continue
        begin = cue.start + rng.uniform(-0.14, 0.14)
        if translated:
            begin = max(begin, translated[-1].end)
        limit = cues[index + 1].start - 0.14 if index + 1 < len(cues) else cue.end + 1
        end = max(begin + 0.3, min(cue.end + rng.uniform(-0.2, 0.2), limit))
        text = LINES[language][source.index(cue.text)]
        translated.append(Cue(round(begin, 3), round(end, 3), text))
    return translated


def _srt_time(seconds: float) -> str:
    ms = round(seconds * 1000)
    return f"{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02},{ms % 1000:03}"


def _ass_time(seconds: float) -> str:
    cs = round(seconds * 100)
    return f"{cs // 360000}:{cs // 6000 % 60:02}:{cs // 100 % 60:02}.{cs % 100:02}"


def to_srt(cues: list[Cue]) -> str:
    return "\n".join(
        f"{n}\n{_srt_time(c.start)} --> {_srt_time(c.end)}\n{c.text}\n" for n, c in enumerate(cues, 1)
    )


def to_vtt(cues: list[Cue]) -> str:
    def time(seconds: float) -> str:
        return _srt_time(seconds).replace(",", ".")

    return "WEBVTT\n\n" + "\n".join(f"{time(c.start)} --> {time(c.end)}\n{c.text}\n" for c in cues)


_ASS_HEADER = """[Script Info]
ScriptType: v4.00+
PlayResX: 640
PlayResY: 360

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, \
Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, \
MarginR, MarginV, Encoding
Style: Dialogue Main,Arial,20,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,1,0,2,10,10,10,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def to_ass(cues: list[Cue]) -> str:
    return _ASS_HEADER + "".join(
        f"Dialogue: 0,{_ass_time(c.start)},{_ass_time(c.end)},Dialogue Main,,0,0,0,,{{\\i1}}{c.text}{{\\i0}}\n"
        for c in cues
    )


def _pgs_segment(seconds: float, kind: int, body: bytes) -> bytes:
    return b"PG" + struct.pack(">IIBH", round(seconds * 90000), 0, kind, len(body)) + body


def make_pgs() -> bytes:
    size = 8
    show = struct.pack(">HHBHBBBB", 64, 36, 0x10, 0, 0x80, 0, 0, 1) + struct.pack(">HBBHH", 0, 0, 0, 8, 8)
    window = struct.pack(">BBHHHH", 1, 0, 8, 8, size, size)
    palette = bytes([0, 0, 1, 235, 128, 128, 255])
    row = bytes([1] * size + [0, 0])
    bitmap = struct.pack(">HH", size, size) + row * size
    picture = struct.pack(">HBB", 0, 0, 0xC0) + len(bitmap).to_bytes(3, "big") + bitmap
    clear = struct.pack(">HHBHBBBB", 64, 36, 0x10, 1, 0, 0, 0, 0)
    return b"".join(
        [
            _pgs_segment(1, 0x16, show),
            _pgs_segment(1, 0x17, window),
            _pgs_segment(1, 0x14, palette),
            _pgs_segment(1, 0x15, picture),
            _pgs_segment(1, 0x80, b""),
            _pgs_segment(3, 0x16, clear),
            _pgs_segment(3, 0x17, window),
            _pgs_segment(3, 0x80, b""),
        ]
    )
