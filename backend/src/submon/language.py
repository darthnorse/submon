import codecs
import re
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from functools import cache

import chardet
import pysubs2
from lingua import LanguageDetector, LanguageDetectorBuilder

WINDOW_CHARS = 300
MAX_BYTES = 5_000_000

type Ranking = list[tuple[str, float]]


class Reason(StrEnum):
    DETECTED = "detected"
    TOO_SHORT = "too_short"
    LOW_CONFIDENCE = "low_confidence"
    MIXED = "mixed"
    UNREADABLE = "unreadable"


@dataclass(frozen=True)
class Thresholds:
    min_chars: int = 200
    min_confidence: float = 0.8
    mixed_share: float = 0.1


@dataclass(frozen=True)
class LanguageResult:
    language: str | None
    reason: Reason
    confidence: float | None
    runner_up: str | None
    chars: int


_BOMS = (
    (codecs.BOM_UTF32_LE, "utf-32"),
    (codecs.BOM_UTF32_BE, "utf-32"),
    (codecs.BOM_UTF16_LE, "utf-16"),
    (codecs.BOM_UTF16_BE, "utf-16"),
)
_FORMATS = frozenset({"srt", "ass", "ssa", "vtt", "microdvd", "mpl2", "tmp"})

# pysubs2 takes quadratic time on unclosed braces and tags.
_UNCLOSED = re.compile(r"\{(?=[^{}]*(?:\{|\Z))|<(?=[^<>]*(?:<|\Z))")
_SOUND = re.compile(r"\[[^\[\]]{0,200}\]|\([^()]{0,200}\)|\{[^{}]{0,200}\}")
_MUSIC = re.compile(r"[♪♫][^♪♫]*[♪♫]|[♪♫].*$|^[ \t]*#[ \t].*$", re.MULTILINE)
_TAG = re.compile(r"<[^<>]{1,200}>")
_LINK = re.compile(r"https?://|www\.|[\w-]\.(?:com|net|org|tv|io)\b", re.IGNORECASE)
_SPEAKER = re.compile(r"\s*([^\W\d_][\w .'-]{0,40}):\s*")
_DASH = re.compile(r"\s*[-–—]\s*")


def decode(content: bytes) -> str | None:
    if len(content) > MAX_BYTES:
        return None
    text = _decode_any(content)
    return None if text is None or "\x00" in text else text


def _decode_any(content: bytes) -> str | None:
    for bom, encoding in _BOMS:
        if content.startswith(bom):
            return _decode_as(content, encoding)
    content = content.removeprefix(codecs.BOM_UTF8)
    text = _decode_as(content, "utf-8")
    if text is None:
        text = _decode_damaged_utf8(content)
    if text is None:
        guess = chardet.detect(content)["encoding"]
        text = _decode_as(content, guess) if guess else None
    return text


def dialogue_text(content: bytes) -> list[str] | None:
    text = decode(content)
    if text is None:
        return None
    text = _UNCLOSED.sub("", text)
    try:
        kind = pysubs2.formats.autodetect_format(text)
        if kind not in _FORMATS:
            return None
        events = pysubs2.SSAFile.from_string(text, format_=kind, fps=25)
    except Exception:
        return None
    if not len(events):
        return None
    cleaned = (_clean(event.plaintext) for event in events if not (event.is_comment or event.is_drawing))
    return [cue for cue in cleaned if cue]


def detect_language(content: bytes, thresholds: Thresholds | None = None) -> LanguageResult:
    limits = thresholds or Thresholds()
    cues = dialogue_text(content)
    if cues is None:
        return LanguageResult(None, Reason.UNREADABLE, None, None, 0)
    lines = [line for cue in cues for line in cue.split("\n")]
    chars = sum(map(len, lines))
    if not chars or chars < limits.min_chars:
        return LanguageResult(None, Reason.TOO_SHORT, None, None, chars)

    windows = [(_rank(window), len(window)) for window in _windows(lines)]
    size = sum(length for _, length in windows)
    totals: defaultdict[str, float] = defaultdict(float)
    for ranking, length in windows:
        for language, share in ranking:
            totals[language] += share * length / size
    ranked = sorted(totals.items(), key=lambda item: item[1], reverse=True)
    (best, confidence), (runner_up, _) = ranked[:2]

    def result(language: str | None, reason: Reason) -> LanguageResult:
        return LanguageResult(language, reason, confidence, runner_up, chars)

    if _has_second_language(windows, best, limits) or _has_parallel_languages(cues, limits):
        return result(None, Reason.MIXED)
    if confidence < limits.min_confidence:
        return result(None, Reason.LOW_CONFIDENCE)
    return result(best, Reason.DETECTED)


def _decode_as(content: bytes, encoding: str) -> str | None:
    try:
        return content.decode(encoding)
    except UnicodeDecodeError, LookupError:
        return None


def _decode_damaged_utf8(content: bytes) -> str | None:
    text = content.decode("utf-8", errors="replace")
    damaged = text.count("\ufffd")
    intact = sum(character > "\x7f" for character in text) - damaged
    return text if intact >= 10 * damaged else None


def _clean(text: str) -> str:
    text = _MUSIC.sub("", _SOUND.sub("", _TAG.sub("", text)))
    lines = (_without_speaker(line) for line in text.split("\n"))
    return "\n".join(line for line in lines if line and not _LINK.search(line))


def _without_speaker(line: str) -> str:
    if dash := _DASH.match(line):
        line = line[dash.end() :]
    speaker = _SPEAKER.match(line)
    return (line[speaker.end() :] if speaker and speaker[1].isupper() else line).strip()


@cache
def _detector() -> LanguageDetector:
    return LanguageDetectorBuilder.from_all_languages().build()


def _rank(text: str) -> Ranking:
    values = _detector().compute_language_confidence_values(text)
    return [(value.language.iso_code_639_1.name.lower(), value.value) for value in values[:5]]


def _windows(lines: Iterable[str]) -> list[str]:
    windows = []
    current: list[str] = []
    size = 0
    for line in lines:
        current.append(line)
        size += len(line)
        if size >= WINDOW_CHARS:
            windows.append("\n".join(current))
            current, size = [], 0
    if current:
        windows.append("\n".join(current))
    return windows


def _confident(ranking: Ranking, limits: Thresholds) -> str | None:
    language, confidence = ranking[0]
    return language if confidence >= limits.min_confidence else None


def _has_second_language(windows: list[tuple[Ranking, int]], best: str, limits: Thresholds) -> bool:
    sizes: Counter[str] = Counter()
    for ranking, length in windows:
        sizes[_confident(ranking, limits) or best] += length
    total = sizes.total()
    return any(size / total >= limits.mixed_share for language, size in sizes.items() if language != best)


def _has_parallel_languages(cues: list[str], limits: Thresholds) -> bool:
    # Languages that take turns look the same in every window, so compare the parts they turn between.
    split = [cue.split("\n") for cue in cues]
    lines = [line for cue in split for line in cue]
    stacked = [cue for cue in split if len(cue) > 1]
    views = [(cues[::2], cues[1::2])]
    if stacked:
        views.append((lines[::2], lines[1::2]))
        views.append(([cue[0] for cue in stacked], [cue[-1] for cue in stacked]))
    needed = max(limits.min_chars / 2, limits.mixed_share * sum(map(len, lines)))
    return any(_differ("\n".join(first), "\n".join(second), needed, limits) for first, second in views)


def _differ(first: str, second: str, needed: float, limits: Thresholds) -> bool:
    if min(len(first), len(second)) < needed:
        return False
    languages = {_confident(_rank(first), limits), _confident(_rank(second), limits)}
    return len(languages - {None}) > 1
