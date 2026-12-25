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


class Reason(StrEnum):
    DETECTED = "detected"
    TOO_SHORT = "too_short"
    LOW_CONFIDENCE = "low_confidence"
    MIXED = "mixed"
    UNREADABLE = "unreadable"


@dataclass(frozen=True)
class Thresholds:
    min_chars: int = 200
    min_confidence: float = 0.9
    min_margin: float = 0.5
    mixed_share: float = 0.1


@dataclass(frozen=True)
class LanguageResult:
    language: str | None
    reason: Reason
    confidence: float | None
    runner_up: str | None
    chars: int


_BOMS = (
    (codecs.BOM_UTF8, "utf-8-sig"),
    (codecs.BOM_UTF32_LE, "utf-32"),
    (codecs.BOM_UTF32_BE, "utf-32"),
    (codecs.BOM_UTF16_LE, "utf-16"),
    (codecs.BOM_UTF16_BE, "utf-16"),
)

_SOUND = re.compile(r"\[[^\]]*\]|\([^)]*\)|\{[^}]*\}")
_MUSIC = re.compile(r"[♪♫#].*?(?:[♪♫#]|$)", re.MULTILINE)
_TAG = re.compile(r"<[^>]+>")
_LINK = re.compile(r"https?://|www\.|\b[\w-]+\.(?:com|net|org|tv|io)\b", re.IGNORECASE)
_SPEAKER = re.compile(r"^\s*[A-ZÅÄÖÁÉÍÓÚÑ][A-ZÅÄÖÁÉÍÓÚÑ .'\d-]*:\s*")
_DASH = re.compile(r"^\s*[-–—]\s*")


def decode(content: bytes) -> str | None:
    for bom, encoding in _BOMS:
        if content.startswith(bom):
            return _decode_as(content, encoding)
    text = _decode_as(content, "utf-8")
    if text is None:
        guess = chardet.detect(content)["encoding"]
        text = _decode_as(content, guess) if guess else None
    return text


def dialogue_text(content: bytes) -> list[str] | None:
    text = decode(content)
    if text is None or "\x00" in text:
        return None
    try:
        events = pysubs2.SSAFile.from_string(text)
    except pysubs2.exceptions.Pysubs2Error, ValueError:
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
    if chars < limits.min_chars:
        return LanguageResult(None, Reason.TOO_SHORT, None, None, chars)

    windows = [_rank(window) for window in _windows(lines)]
    totals: defaultdict[str, float] = defaultdict(float)
    for ranking in windows:
        for language, confidence in ranking:
            totals[language] += confidence / len(windows)
    ranked = sorted(totals.items(), key=lambda item: item[1], reverse=True)
    (best, confidence), (runner_up, second) = ranked[:2]

    def result(language: str | None, reason: Reason) -> LanguageResult:
        return LanguageResult(language, reason, confidence, runner_up, chars)

    if _is_mixed(lines, windows, best, limits):
        return result(None, Reason.MIXED)
    if confidence < limits.min_confidence or confidence - second < limits.min_margin:
        return result(None, Reason.LOW_CONFIDENCE)
    return result(best, Reason.DETECTED)


def _decode_as(content: bytes, encoding: str) -> str | None:
    try:
        return content.decode(encoding)
    except UnicodeDecodeError, LookupError:
        return None


def _clean(text: str) -> str:
    text = _MUSIC.sub("", _SOUND.sub("", _TAG.sub("", text)))
    lines = (_SPEAKER.sub("", _DASH.sub("", line)).strip() for line in text.split("\n"))
    return "\n".join(line for line in lines if line and not _LINK.search(line))


@cache
def _detector() -> LanguageDetector:
    return LanguageDetectorBuilder.from_all_languages().build()


def _rank(text: str) -> list[tuple[str, float]]:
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
    if current and (size >= WINDOW_CHARS // 2 or not windows):
        windows.append("\n".join(current))
    return windows


def _is_mixed(
    lines: list[str], windows: list[list[tuple[str, float]]], best: str, limits: Thresholds
) -> bool:
    def confident(ranking: list[tuple[str, float]]) -> str | None:
        language, confidence = ranking[0]
        return language if confidence >= limits.min_confidence else None

    others = Counter(found for w in windows if (found := confident(w)) and found != best)
    if others and others.most_common(1)[0][1] / len(windows) >= limits.mixed_share:
        return True
    # Alternating languages look alike in every window; every second line on its own does not.
    halves = [confident(_rank("\n".join(lines[offset::2]))) for offset in (0, 1) if len(lines) > 1]
    return len(set(halves) - {None}) > 1
