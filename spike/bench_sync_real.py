"""Usage: bench_sync_real.py FOLDER, holding <film>/film.* and <film>/<language>.srt as listed in FILMS."""

import json
import os
import random
import re
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from difflib import SequenceMatcher
from functools import cache
from itertools import pairwise
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

import numpy as np
import pysubs2

from gen.subtitles import Cue, to_srt
from gen.timing import cut, scale, shift, start_errors
from submon.media import probe
from submon.sync import engine, service
from submon.sync.confidence import RATE, Mask, agreement, shared_window, speech_mask
from submon.sync.cues import Span
from submon.sync.service import DEFAULTS, Reference, ReferenceKind, SyncThresholds, Verdict, check_sync

RESULTS = Path(__file__).parent / "results" / "sync_real.json"
WORKERS = 2
RIGHT_RULE = "Accepted, median line of every part within 0.5 s of the published time, 95% of lines within 1 s"
MEDIAN_LIMIT, LINE_LIMIT, LINES_WITHIN = 0.5, 1.0, 0.95
OTHER_TIMING_RULE = "Accepted, and the sound rises within 0.5 s of the line starts in every fifth of the film"
STEP = 0.05
SHORT = 30
PARTS = 5
REACH = 15
PROPOSED: dict[ReferenceKind, dict[str, Any]] = {
    ReferenceKind.AUDIO: {"min_lines": 100, "min_confidence": 0.25, "split": False, "parts_within": 0.5},
    ReferenceKind.SUBTITLE: {"min_lines": 100, "min_confidence": 0.7, "split": True, "parts_within": None},
}
"""Chosen after seeing these results, so the counts under it are a fit and not a test."""

type Row = dict[str, Any]


@dataclass(frozen=True)
class Film:
    title: str
    spoken: str
    video: str
    licence: str
    subtitles: str
    fits: str
    """The subtitle whose published times are taken as the truth."""
    other_timing: tuple[str, ...] = ()
    """Subtitles of the same film with times of their own, which need not fit this copy."""
    track: str | None = None
    """Stands in for a text track inside the video."""
    other_copy: str | None = None
    """A copy of the film that runs differently, for which the subtitle was not made."""


_COMMONS = "https://commons.wikimedia.org/wiki/File:"
_TIMED_TEXT = "TimedText pages of that very file on Wikimedia Commons, CC BY-SA 4.0"
FILMS = {
    "charade": Film(
        "Charade (1963)",
        "en",
        f"{_COMMONS}Charade_(1963).webm (480p)",
        "public domain",
        _TIMED_TEXT,
        fits="fr",
        other_timing=("en", "es"),
        track="en",
    ),
    "living-dead": Film(
        "Night of the Living Dead (1968)",
        "en",
        f"{_COMMONS}Night_of_the_Living_Dead_(1968).webm (480p)",
        "public domain",
        _TIMED_TEXT,
        fits="fr",
        other_timing=("en", "es", "eu"),
        track="en",
    ),
    "mclintock": Film(
        "McLintock! (1963)",
        "en",
        f"{_COMMONS}McLintock!_(1963_film).webm (480p)",
        "public domain",
        _TIMED_TEXT,
        fits="en",
    ),
    "sita": Film(
        "Sita Sings the Blues (2008)",
        "en",
        "https://archive.org/details/Sita_Sings_the_Blues (Sita_Sings_the_Blues.mp4)",
        "CC0",
        "TimedText pages of Sita_Sings_the_Blues.webm on Wikimedia Commons (same length), CC BY-SA 4.0",
        fits="en",
        other_timing=("es", "fi"),
        track="fi",
    ),
    "tears-of-steel": Film(
        "Tears of Steel (2012), 12 minutes",
        "en",
        f"{_COMMONS}Tears_of_Steel_1080p.webm (480p)",
        "CC BY 3.0",
        _TIMED_TEXT,
        fits="en",
    ),
    "valkaama": Film(
        "Valkaama (2010)",
        "pl",
        "https://archive.org/details/valkaama (Valkaama_720p.mp4)",
        "CC BY-SA 4.0",
        "From the makers, published beside the film; CC BY-SA 4.0",
        fits="pl",
        other_copy="valkaama-dvd",
    ),
}


def video(folder: Path, film: str) -> Path:
    return next((folder / film).glob("film.*"))


def load(folder: Path, film: str, language: str) -> list[Cue]:
    events = pysubs2.SSAFile.from_string(
        (folder / film / f"{language}.srt").read_text("utf-8-sig"), format_="srt"
    )
    ordered = sorted(events, key=lambda event: event.start)
    return [Cue(e.start / 1000, e.end / 1000, e.plaintext) for e in ordered if e.end > e.start]


def loudness(path: Path) -> np.ndarray:
    """Speech band only, 50 ms steps. Shares nothing with the engine's voice detector.

    Without async, gaps in the timestamps are dropped and everything after them seems early.
    """
    command = [
        "ffmpeg",
        "-v",
        "error",
        "-nostdin",
        "-i",
        str(path),
        "-map",
        "0:a:0",
        "-ac",
        "1",
        "-ar",
        "8000",
    ]
    command += ["-af", "aresample=async=1,highpass=300,lowpass=3000", "-f", "s16le", "-"]
    samples = np.frombuffer(subprocess.run(command, capture_output=True, check=True).stdout, np.int16)
    size = round(8000 * STEP)
    blocks = samples[: len(samples) // size * size].reshape(-1, size).astype(np.float64)
    return np.log10((blocks**2).mean(axis=1) + 10)


def rises(sound: np.ndarray, starts: list[float], ends: list[float]) -> list[float | None]:
    """Seconds from line start to the sharpest rise of the sound, for each fifth of the film."""
    after_pause = [s for s, previous in zip(starts[1:], ends, strict=False) if s - previous >= 1]
    found: list[float | None] = []
    for n in range(5):
        first, last = starts[-1] * n / 5, starts[-1] * (n + 1) / 5
        centres = [round(s / STEP) for s in after_pause if first <= s < last]
        windows = [sound[c - 60 : c + 60] for c in centres if 60 <= c < len(sound) - 60]
        if len(windows) < 5:
            found.append(None)
            continue
        mean = np.mean(windows, axis=0)
        steps = [mean[i : i + 8].mean() - mean[i - 8 : i].mean() for i in range(8, 112)]
        found.append(round((int(np.argmax(steps)) + 8 - 60) * STEP, 2))
    return found


def rises_of(sound: np.ndarray, cues: list[Cue]) -> list[float | None]:
    return rises(sound, [cue.start for cue in cues], [cue.end for cue in cues])


def recognised(cues: list[Cue], transcript: Path) -> dict[str, float] | None:
    """Compare with the machine transcript archive.org made of the same copy, by words said at line starts."""
    if not transcript.exists():
        return None
    events = pysubs2.SSAFile.from_string(transcript.read_text(), format_="srt")
    spoken = [Cue(e.start / 1000, e.end / 1000, e.plaintext) for e in events]
    ours, theirs = (
        [(w, c.start, n) for c in side for n, w in enumerate(re.findall(r"[a-z']+", c.text.lower()))]
        for side in (cues, spoken)
    )
    blocks = SequenceMatcher(None, [w for w, *_ in ours], [w for w, *_ in theirs], autojunk=False)
    gaps = [
        theirs[b + k][1] - ours[a + k][1]
        for a, b, size in blocks.get_matching_blocks()
        for k in range(size)
        if size >= 3 and ours[a + k][2] == theirs[b + k][2] == 0
    ]
    return {"lines": len(gaps), "median": round(median(gaps), 2)}


@dataclass(frozen=True)
class Case:
    name: str
    cues: list[Cue]
    truth: list[Cue] | None
    """None when nothing may be accepted."""
    parts: tuple[int, ...] = ()


def right_cases(truth: list[Cue]) -> Iterator[Case]:
    yield Case("as_published", truth, truth)
    for seconds in (0.5, 2, 10, 60):
        for sign in (1, -1):
            # A file cannot hold lines before zero.
            kept = [cue for cue in truth if cue.start + sign * seconds >= 0]
            yield Case(f"shift_{sign * seconds:+g}", shift(kept, sign * seconds), kept)
    yield Case("drift_25/23.976", scale(truth, 25 / 23.976), truth)
    yield Case("drift_23.976/25", scale(truth, 23.976 / 25), truth)
    middle, late = len(truth) // 2, len(truth) - 25
    for name, at, seconds in (
        ("cut_middle", middle, 8),
        ("cut_middle", middle, -8),
        ("cut_late", late, 8),
        ("cut_late", late, -1.5),
    ):
        yield Case(f"{name}_{seconds:+g}", cut(truth, truth[at].start, seconds), truth, (at,))
    yield Case("every_second_line_missing", truth[::2], truth[::2])
    chosen = sorted(random.Random(1).sample(range(len(truth)), max(SHORT, len(truth) // 5)))
    some = [truth[n] for n in chosen]
    yield Case("four_fifths_missing", some, some)
    yield Case("second_half_missing", truth[:middle], truth[:middle])
    yield Case("four_fifths_missing_shift_+10", shift(some, 10), some)
    for name, first in (("start", 0), ("middle", middle)):
        few = truth[first : first + SHORT]
        yield Case(f"only_30_lines_{name}_shift_+5", shift(few, 5), few)


def wrong_cases(truth: list[Cue], others: dict[str, list[Cue]]) -> Iterator[Case]:
    yield Case("beyond_reach_+300", shift(truth, 300), None)
    for name, cues in others.items():
        for seconds in (0, 150, 300):
            yield Case(f"other_film:{name}:{seconds:+d}", shift(cues, seconds), None)
        middle = len(cues) // 2
        yield Case(f"other_film_30_lines:{name}", cues[middle : middle + SHORT], None)
        half = truth[: len(truth) // 2]
        tail = [cue for cue in cues if cue.start > half[-1].end]
        if len(tail) >= len(half) // 2:
            yield Case(f"half_other_film:{name}", half + tail, None)


def standing_out(spans: list[Span], speech: Mask) -> float | None:
    """How far the agreement here is above the agreement 3 to 60 s away, in standard deviations."""
    mask = speech_mask(spans)
    here = agreement(mask, speech, shared_window(mask, speech))
    away = []
    for frames in [n for n in range(-6000, 6001, 50) if abs(n) >= 300]:
        moved = np.pad(mask, (frames, 0)) if frames > 0 else mask[-frames:]
        if moved.any():
            away.append(agreement(moved, speech, shared_window(moved, speech)))
    spread = float(np.std(away))
    return (here - float(np.mean(away))) / spread if spread else None


def parts_apart(spans: list[Span], speech: Mask) -> float:
    """The largest shift, up to REACH seconds, that any fifth of the lines would still want for itself."""
    lines = sorted(span for span in spans if span[1] > span[0])
    mask, reach = speech_mask(lines), REACH * RATE
    largest = 0
    for n in range(PARTS):
        part = lines[len(lines) * n // PARTS : len(lines) * (n + 1) // PARTS]
        first, last = round(part[0][0] * RATE), round(max(end for _, end in part) * RATE)
        wanted = mask[first:last].astype(np.float64)
        wanted -= wanted.mean()
        around = np.zeros(len(wanted) + 2 * reach)
        source = speech[max(0, first - reach) : last + reach]
        offset = max(0, reach - first)
        around[offset : offset + len(source)] = source
        size = len(around) + len(wanted)
        match = np.fft.irfft(np.fft.rfft(around, size) * np.conj(np.fft.rfft(wanted, size)), size)
        largest = max(largest, abs(int(match[: 2 * reach + 1].argmax()) - reach))
    return largest / RATE


def errors(off: list[float], case: Case) -> Row:
    edges = [0, *case.parts, len(off)]
    middle = max(median(off[a:b]) for a, b in pairwise(edges))
    within = sum(distance <= LINE_LIMIT for distance in off) / len(off)
    return {
        "median_error": middle,
        "worst_line": max(off),
        "within_a_second": within,
        "timing_right": middle <= MEDIAN_LIMIT and within >= LINES_WITHIN,
    }


def proposed_accepts(row: Row, kind: ReferenceKind) -> bool:
    rule = PROPOSED[kind]
    if row["confidence"] is None or row["lines"] < rule["min_lines"]:
        return False
    confidence = row["confidence"] if rule["split"] else row["whole_confidence"]
    if confidence < rule["min_confidence"]:
        return False
    return rule["parts_within"] is None or row["parts_apart"] <= rule["parts_within"]


def pieces_in(whole: list[Span], pieces: list[Span]) -> int:
    moves = [after[0] - before[0] for before, after in sorted(zip(whole, pieces, strict=True))]
    return 1 + sum(abs(b - a) > 0.1 for a, b in pairwise(moves))


@contextmanager
def recorded(hear: Callable[..., Mask]) -> Iterator[dict[str, Any]]:
    """Reuse what was heard in a film and keep both alignments, which the service does not return."""
    seen: dict[str, Any] = {}

    def align(cues: list[Span], speech: Mask, *, split: bool, timeout: float) -> list[Span]:
        found = engine.align(cues, speech, split=split, timeout=timeout)
        seen["pieces" if split else "whole"], seen["speech"] = found, speech
        return found

    with patch.multiple(service, hear=hear, align=align):
        yield seen


@cache
def _heard(path: Path, track: int) -> Mask:
    return engine.hear(path, track, timeout=900)


def measure(case: Case, reference: Reference, scratch: Path) -> tuple[Row, bytes, list[Span]]:
    subtitle = scratch / "subtitle.srt"
    subtitle.write_text(to_srt(case.cues))
    limits = DEFAULTS[reference.kind]
    anything = SyncThresholds(min_confidence=-1, tolerance=limits.tolerance)
    with recorded(lambda path, track, *, timeout: _heard(path, track)) as seen:
        started = time.perf_counter()
        result = check_sync(subtitle, reference, thresholds=anything)
        seconds = time.perf_counter() - started
    refused = result.verdict is Verdict.REFUSED or (result.confidence or -1) < limits.min_confidence
    row: Row = {
        "case": case.name,
        "lines": len(case.cues),
        "verdict": Verdict.REFUSED if refused else result.verdict,
        "verdict_without_limit": result.verdict,
        "reason": result.reason,
        "confidence": result.confidence,
        "split": result.split,
        "seconds": seconds,
    }
    if "pieces" in seen:
        whole, speech = seen["whole"], seen["speech"]
        mask = speech_mask(whole)
        row["whole_confidence"] = agreement(mask, speech, shared_window(mask, speech))
        row["whole_stands_out"] = standing_out(whole, speech)
        row["pieces"] = pieces_in(whole, seen["pieces"])
        row["parts_apart"] = parts_apart(whole, speech)
    content = result.content or subtitle.read_bytes()
    if case.truth and result.verdict is not Verdict.REFUSED:
        row |= errors(start_errors(content, case.truth), case)
        whole_off = [abs(at - cue.start) for (at, _), cue in zip(seen["whole"], case.truth, strict=True)]
        row |= {f"whole_{name}": value for name, value in errors(whole_off, case).items()}
    elif case.truth is None:
        row["timing_right"] = row["whole_timing_right"] = False
    row["proposed_accepts"] = proposed_accepts(row, reference.kind)
    return row, content, seen.get("whole", [])


def run_film(folder: Path, film: str) -> dict[str, Any]:
    os.environ["OPENBLAS_NUM_THREADS"] = "1"
    facts = FILMS[film]
    path = video(folder, film)
    truth = load(folder, film, facts.fits)
    others = {
        f"{name}-{language}": load(folder, name, language)
        for name, other in FILMS.items()
        if name != film
        for language in (other.fits, *other.other_timing)
    }
    sound = loudness(path)
    rows, other_timing, text_rows = [], [], []
    with TemporaryDirectory(dir=folder) as name:
        scratch = Path(name)
        by_sound = Reference(path, ReferenceKind.AUDIO)
        for case in (*right_cases(truth), *wrong_cases(truth, others)):
            rows.append(measure(case, by_sound, scratch)[0])
        copies = [(f"other_timing:{name}", load(folder, film, name), path) for name in facts.other_timing]
        if facts.other_copy:
            copies.append((f"other_copy:{facts.other_copy}", truth, video(folder, facts.other_copy)))
        for label, cues, copy in copies:
            row, content, whole = measure(
                Case(label, cues, None), Reference(copy, ReferenceKind.AUDIO), scratch
            )
            events = pysubs2.SSAFile.from_string(content.decode())
            heard = sound if copy == path else loudness(copy)
            row["rises_before"] = rises_of(heard, cues)
            row["rises_after"] = rises(
                heard, [e.start / 1000 for e in events], [e.end / 1000 for e in events]
            )
            row["rises_whole"] = rises(heard, *map(list, zip(*sorted(whole), strict=True)))
            for right, found in (("timing_right", "rises_after"), ("whole_timing_right", "rises_whole")):
                row[right] = all(abs(r) <= MEDIAN_LIMIT for r in row[found] if r is not None)
            other_timing.append(row)
        if facts.track:
            by_text = Reference(folder / film / f"{facts.track}.srt", ReferenceKind.SUBTITLE)
            for case in (*right_cases(truth), *wrong_cases(truth, others)):
                text_rows.append(measure(case, by_text, scratch)[0])
    print(film, "done", flush=True)
    return {
        "fit": {
            "sound_rises_after_line_start": rises_of(sound, truth),
            "machine_transcript": recognised(truth, folder / film / "asr.txt"),
        },
        "sound": rows,
        "other_timing": other_timing,
        "text": text_rows,
    }


def _tree(root: int) -> list[int]:
    found = [root]
    for pid in found:
        try:
            for thread in Path(f"/proc/{pid}/task").iterdir():
                found += [int(child) for child in (thread / "children").read_text().split()]
        except OSError:
            continue
    return found[1:]


@contextmanager
def watched() -> Iterator[dict[str, float]]:
    """Memory of all tools running at once, and what FFmpeg read from the video."""
    usage: dict[str, float] = {"peak_tools_mb": 0.0}
    read: dict[int, int] = {}
    stop = threading.Event()

    def look() -> None:
        while not stop.wait(0.05):
            memory = 0
            for pid in _tree(os.getpid()):
                try:
                    memory += int(Path(f"/proc/{pid}/statm").read_text().split()[1])
                    if Path(f"/proc/{pid}/comm").read_text().strip() == "ffmpeg":
                        read[pid] = int(Path(f"/proc/{pid}/io").read_text().split()[1])
                except OSError:
                    continue
            usage["peak_tools_mb"] = max(usage["peak_tools_mb"], memory * os.sysconf("SC_PAGE_SIZE") / 1e6)

    thread = threading.Thread(target=look)
    thread.start()
    try:
        yield usage
    finally:
        stop.set()
        thread.join()
        usage["read_mb"] = sum(read.values()) / 1e6


def _timed(step: str, function: Callable[..., Any], spent: dict[str, float]) -> Callable[..., Any]:
    def run(*arguments: Any, **options: Any) -> Any:
        started = time.perf_counter()
        try:
            return function(*arguments, **options)
        finally:
            name = f"{step}_split" if options.get("split") else step
            spent[name] = spent.get(name, 0) + time.perf_counter() - started

    return run


def full_check(path: Path, subtitle: Path) -> dict[str, float]:
    """One uncached check exactly as the product runs it."""
    spent: dict[str, float] = {}
    timed_probe = _timed("probe", probe, spent)
    listen, align = _timed("listen", engine.hear, spent), _timed("align", engine.align, spent)
    with patch.multiple(service, probe=timed_probe, hear=listen, align=align), watched() as usage:
        started = time.perf_counter()
        check_sync(subtitle, Reference(path, ReferenceKind.AUDIO))
        total = time.perf_counter() - started
    numbers = {"total": total, **spent, **usage, "file_mb": path.stat().st_size / 1e6}
    return {name: round(value, 2) for name, value in numbers.items()}


def decode(source: Path, megabytes_per_second: float | None) -> float:
    """FFmpeg's part alone, from the disk or from a source that delivers at a limited rate."""
    command = ["ffmpeg", "-v", "error", "-i", "pipe:0", "-map", "0:a:0", "-ac", "1", "-ar", "48000"]
    command += ["-af", "aresample=async=1", "-f", "s16le", "-y", "/dev/null"]
    if megabytes_per_second is None:
        command[command.index("pipe:0")] = str(source)
    started = time.perf_counter()
    process = subprocess.Popen(command, stdin=subprocess.PIPE)
    assert process.stdin
    if megabytes_per_second:
        sent = 0
        with source.open("rb") as file:
            while block := file.read(1 << 20):
                process.stdin.write(block)
                sent += len(block)
                time.sleep(max(0, started + sent / 1e6 / megabytes_per_second - time.perf_counter()))
    process.stdin.close()
    assert process.wait() == 0
    return round(time.perf_counter() - started, 2)


def make_large(path: Path, target: Path) -> None:
    """The same sound beside 1 MB of noise a second, as large as a good 1080p copy."""
    command = ["ffmpeg", "-v", "error", "-nostdin", "-f", "rawvideo", "-pix_fmt", "gray", "-s", "320x130"]
    command += ["-r", "24", "-i", "/dev/urandom", "-i", str(path), "-map", "0:v", "-map", "1:a", "-c", "copy"]
    subprocess.run([*command, "-allow_raw_vfw", "1", "-shortest", "-y", str(target)], check=True)


def speed(folder: Path) -> dict[str, Any]:
    os.environ["OPENBLAS_NUM_THREADS"] = "1"
    report: dict[str, Any] = {}
    for film, facts in FILMS.items():
        path = video(folder, film)
        subtitle = folder / film / f"{facts.fits}.srt"
        runs = [full_check(path, subtitle) for _ in range(3)]
        report[film] = sorted(runs, key=lambda run: run["total"])[1]
        first, second = (engine.hear(path, 0, timeout=900) for _ in range(2))
        report[film]["heard_the_same_twice"] = bool(np.array_equal(first, second))
        print(film, report[film], flush=True)
    path = video(folder, "mclintock")
    subtitle = folder / "mclintock" / "en.srt"
    with TemporaryDirectory(dir=folder) as name:
        large = Path(name) / "large.mkv"
        make_large(path, large)
        report["two_hours_large_file"] = full_check(large, subtitle)
        report["ffmpeg_alone"] = {
            "small_from_disk": decode(path, None),
            "small_at_10_mb_a_second": decode(path, 10),
            "large_from_disk": decode(large, None),
            "large_at_100_mb_a_second": decode(large, 100),
        }
    return report


def rounded(value: Any) -> Any:
    if isinstance(value, float):
        return round(value, 3)
    if isinstance(value, dict):
        return {key: rounded(item) for key, item in value.items()}
    return [rounded(item) for item in value] if isinstance(value, list) else value


def summary(rows: list[Row], kind: ReferenceKind) -> dict[str, Any]:
    timing = "timing_right" if PROPOSED[kind]["split"] else "whole_timing_right"
    cells: dict[str, Any] = {}
    for name in dict.fromkeys(row["case"].split(":")[0] for row in rows):
        group = [row for row in rows if row["case"].split(":")[0] == name]
        accepted = [row for row in group if row["verdict"] != Verdict.REFUSED]
        scored = [row["confidence"] for row in group if row["confidence"] is not None]
        timed = [row for row in group if "median_error" in row]
        proposed = [row for row in group if row["proposed_accepts"]]
        cells[name] = {
            "samples": len(group),
            "accepted_right": sum(row["timing_right"] for row in accepted),
            "accepted_wrong": sum(not row["timing_right"] for row in accepted),
            "refused": len(group) - len(accepted),
            "timing_right_without_limit": sum(row.get("timing_right", False) for row in group),
            "whole_timing_right_without_limit": sum(row.get("whole_timing_right", False) for row in group),
            "proposed_accepted_right": sum(row[timing] for row in proposed),
            "proposed_accepted_wrong": sum(not row[timing] for row in proposed),
            "confidence": [min(scored), max(scored)] if scored else None,
            "median_error": median(row["median_error"] for row in timed) if timed else None,
            "median_error_worst_film": max(row["median_error"] for row in timed) if timed else None,
            "worst_line": max(row["worst_line"] for row in timed) if timed else None,
        }
    return cells


def main() -> None:
    folder = Path(sys.argv[1]).absolute()
    with ProcessPoolExecutor(WORKERS) as pool:
        found = dict(zip(FILMS, pool.map(run_film, [folder] * len(FILMS), FILMS), strict=True))
    report = {
        "date": date.today().isoformat(),
        "right_means": RIGHT_RULE,
        "right_means_for_other_timing": OTHER_TIMING_RULE,
        "proposed": PROPOSED,
        "limits": {kind: DEFAULTS[kind].min_confidence for kind in ReferenceKind},
        "films": {name: vars(film) | found[name]["fit"] for name, film in FILMS.items()},
        "sound": summary([row for film in found.values() for row in film["sound"]], ReferenceKind.AUDIO),
        "text": summary([row for film in found.values() for row in film["text"]], ReferenceKind.SUBTITLE),
        "speed": speed(folder),
        "rows": {
            name: {key: film[key] for key in ("sound", "other_timing", "text")}
            for name, film in found.items()
        },
    }
    text = json.dumps(rounded(report), indent=2)
    RESULTS.write_text(re.sub(r"\n {10,}", " ", text).replace("\n        }", " }") + "\n")


if __name__ == "__main__":
    main()
