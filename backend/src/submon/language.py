import codecs
import html
import re
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from functools import cache
from itertools import accumulate
from typing import Literal, NamedTuple

import chardet
import pysubs2
from lingua import Language, LanguageDetector, LanguageDetectorBuilder

DETECTOR_VERSION = 2
WINDOW_CHARS = 300
# 12,000 missed second languages that fill 15% of a file.
SAMPLE_CHARS = 24_000
SAMPLE_RUNS = 20
MAX_BYTES = 5_000_000

# spike/results/language.json holds the measured confusion behind these groups. Danish, Norwegian and Swedish
# were told apart, so they are not one.
CLOSE_LANGUAGES: tuple[frozenset[str], ...] = (frozenset({"bs", "hr", "sr"}), frozenset({"id", "ms"}))
_GROUP_OF = {language: group for group in CLOSE_LANGUAGES for language in group}

type Ranking = list[tuple[str, float]]
type GroupRanking = list[tuple[frozenset[str], float]]


class DetectionReason(StrEnum):
    DETECTED = "detected"
    TOO_SHORT = "too_short"
    LOW_CONFIDENCE = "low_confidence"
    MIXED = "mixed"
    CLOSE_LANGUAGES = "close_languages"
    UNREADABLE = "unreadable"


@dataclass(frozen=True)
class Thresholds:
    min_chars: int = 200
    min_confidence: float = 0.8
    mixed_share: float = 0.1
    min_chars_dense: int = 100


@dataclass(frozen=True)
class LanguageResult:
    language: str | None
    reason: DetectionReason
    confidence: float | None
    runner_up: str | None
    chars: int


class _Cue(NamedTuple):
    event: int
    number: int
    first_line: int
    lines: list[str]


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
# Letters only: Chinese uses the dot U+30FB from the kana block in foreign names.
_KANA = re.compile(r"[\u3041-\u3096\u309d-\u309f\u30a1-\u30fa\u30fc-\u30ff]")
# Chinese and Japanese say in one character what alphabets need several for.
_DENSE = re.compile(rf"{_KANA.pattern}|[\u3005\u3400-\u4dbf\u4e00-\u9fff]")


@cache
def detectable_languages() -> frozenset[str]:
    """The base languages the detector knows. It takes any other for one of these."""
    return frozenset(language.iso_code_639_1.name.lower() for language in Language.all())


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


def cue_times(content: bytes) -> list[tuple[float, float]] | Literal["unreadable", "no_times"]:
    """From when to when each line is shown, in seconds. Lines that never are, are left out.

    `unreadable`: this is not a subtitle SubMon can read. `no_times`: it counts in frames and does not say how
    many there are in a second.
    """
    try:
        spoken = _spoken(content, fps=None)
    except pysubs2.exceptions.UnknownFPSError:
        return "no_times"
    if spoken is None:
        return "unreadable"
    return [(event.start / 1000, event.end / 1000) for event in spoken if event.end > event.start]


@dataclass(frozen=True)
class Line:
    start: float
    end: float
    text: str


def shown_lines(content: bytes) -> list[Line]:
    """What a player shows, as plain text. Nothing when SubMon cannot read it or it has no times."""
    try:
        spoken = _spoken(content, fps=None) or []
    except pysubs2.exceptions.UnknownFPSError:
        return []
    lines = (
        Line(event.start / 1000, event.end / 1000, _unescaped(_TAG.sub("", event.plaintext)).strip())
        for event in spoken
    )
    return [line for line in lines if line.text]


def _unescaped(text: str) -> str:
    try:
        return html.unescape(text)
    except ValueError:
        # A character by a number of thousands of digits.
        return text


def _spoken(content: bytes, *, fps: float | None) -> list[pysubs2.SSAEvent] | None:
    text = decode(content)
    if text is None:
        return None
    text = _UNCLOSED.sub("", text)
    try:
        kind = pysubs2.formats.autodetect_format(text)
        if kind not in _FORMATS:
            return None
        events = pysubs2.SSAFile.from_string(text, format_=kind, fps=fps)
    except pysubs2.exceptions.UnknownFPSError:
        raise
    except Exception:
        return None
    if not len(events):
        return None
    return [event for event in events if not (event.is_comment or event.is_drawing)]


def _cues(content: bytes) -> list[_Cue] | None:
    spoken = _spoken(content, fps=25)
    if spoken is None:
        return None
    cues: list[_Cue] = []
    first_line = 0
    for position, event in enumerate(spoken):
        if cleaned := _clean(event.plaintext):
            lines = cleaned.split("\n")
            cues.append(_Cue(position, len(cues), first_line, lines))
            first_line += len(lines)
    return cues


def detect_language(
    content: bytes, thresholds: Thresholds | None = None, *, sample: bool = True
) -> LanguageResult:
    limits = thresholds or Thresholds()
    cues = _cues(content)
    if cues is None:
        return LanguageResult(None, DetectionReason.UNREADABLE, None, None, 0)
    chars = sum(map(_size, cues))
    shortest = _shortest(cues, chars, limits)
    if not chars or chars < shortest:
        return LanguageResult(None, DetectionReason.TOO_SHORT, None, None, chars)
    if sample:
        cues = _sample(cues)

    windows = [
        (_rank(window), len(window)) for window in _windows(line for cue in cues for line in cue.lines)
    ]
    size = sum(length for _, length in windows)
    totals: defaultdict[str, float] = defaultdict(float)
    for ranking, length in windows:
        for language, share in ranking:
            totals[language] += share * length / size
    ranked = sorted(totals.items(), key=lambda item: item[1], reverse=True)
    best, confidence = _by_group(ranked)[0]
    leader = next(language for language, _ in ranked if language in best)
    other = next((language for language, _ in ranked if language not in best), None)

    if _has_second_language(windows, best, limits) or _has_parallel_languages(cues, shortest / 2, limits):
        return LanguageResult(None, DetectionReason.MIXED, confidence, other, chars)
    if confidence < limits.min_confidence:
        return LanguageResult(None, DetectionReason.LOW_CONFIDENCE, confidence, other, chars)
    if len(best) > 1:
        return LanguageResult(None, DetectionReason.CLOSE_LANGUAGES, confidence, leader, chars)
    return LanguageResult(leader, DetectionReason.DETECTED, confidence, other, chars)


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


def _group(language: str) -> frozenset[str]:
    return _GROUP_OF.get(language, frozenset({language}))


def _by_group(ranking: Ranking) -> GroupRanking:
    totals: defaultdict[frozenset[str], float] = defaultdict(float)
    for language, share in ranking:
        totals[_group(language)] += share
    return sorted(totals.items(), key=lambda item: item[1], reverse=True)


def _size(cue: _Cue) -> int:
    return sum(map(len, cue.lines))


def _shortest(cues: list[_Cue], chars: int, limits: Thresholds) -> int:
    if chars >= limits.min_chars:
        return limits.min_chars
    lines = [line for cue in cues for line in cue.lines]
    letters = sum(map(str.isalpha, "".join(lines)))
    # Chinese with some English is ranked as Chinese, and with some Japanese as Japanese. Nearly all Japanese
    # lines have kana, so where some lines have it the others count as another language.
    dense = [line for line in lines if _KANA.search(line)] or lines
    all_dense = len(_DENSE.findall("".join(dense))) > (1 - limits.mixed_share) * letters
    return limits.min_chars_dense if all_dense else limits.min_chars


def _sample(cues: list[_Cue]) -> list[_Cue]:
    starts = list(accumulate(map(_size, cues), initial=0))
    if starts[-1] <= SAMPLE_CHARS:
        return cues
    run = SAMPLE_CHARS // SAMPLE_RUNS
    last = starts[-1] - run
    picked: list[_Cue] = []
    end = 0
    for number in range(SAMPLE_RUNS - 1):
        begin = max(end, bisect_right(starts, number * last / (SAMPLE_RUNS - 1)) - 1)
        end = min(len(cues), max(begin + 1, bisect_right(starts, starts[begin] + run) - 1))
        picked += cues[begin:end]
    return picked + cues[max(end, min(len(cues) - 1, bisect_left(starts, last))) :]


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


def _confident(ranking: Ranking, limits: Thresholds) -> frozenset[str] | None:
    group, confidence = _by_group(ranking)[0]
    return group if confidence >= limits.min_confidence else None


def _has_second_language(
    windows: list[tuple[Ranking, int]], best: frozenset[str], limits: Thresholds
) -> bool:
    sizes: Counter[frozenset[str]] = Counter()
    for ranking, length in windows:
        sizes[_confident(ranking, limits) or best] += length
    total = sizes.total()
    return any(size / total >= limits.mixed_share for group, size in sizes.items() if group != best)


def _has_parallel_languages(cues: list[_Cue], shortest: float, limits: Thresholds) -> bool:
    # Languages that take turns look the same in every window, so compare the parts they turn between.
    # Turns follow the numbers in the whole file: a sample skips cues, which would swap the two sides.
    lines = [(cue.first_line + n, line) for cue in cues for n, line in enumerate(cue.lines)]
    stacked = [cue.lines for cue in cues if len(cue.lines) > 1]
    views = [_turns((cue.number, "\n".join(cue.lines)) for cue in cues)]
    if cues[-1].event != cues[-1].number:
        # A removed credit held a place in the turns; a removed sound description did not.
        views.append(_turns((cue.event, "\n".join(cue.lines)) for cue in cues))
    if stacked:
        views.append(_turns(lines))
        views.append(("\n".join(cue[0] for cue in stacked), "\n".join(cue[-1] for cue in stacked)))
    needed = max(shortest, limits.mixed_share * sum(len(line) for _, line in lines))
    return any(_differ(first, second, needed, limits) for first, second in views)


def _turns(numbered: Iterable[tuple[int, str]]) -> tuple[str, str]:
    sides: tuple[list[str], list[str]] = ([], [])
    for number, text in numbered:
        sides[number % 2].append(text)
    return "\n".join(sides[0]), "\n".join(sides[1])


def _differ(first: str, second: str, needed: float, limits: Thresholds) -> bool:
    if min(len(first), len(second)) < needed:
        return False
    groups = {_confident(_rank(first), limits), _confident(_rank(second), limits)}
    return len(groups - {None}) > 1
