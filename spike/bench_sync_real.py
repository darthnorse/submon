"""Usage: bench_sync_real.py FOLDER SET, with <film>/film.* and <film>/<language>.srt for FILMS[SET]."""

import json
import os
import random
import re
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import date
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
from submon.sync import engine, service
from submon.sync.evidence import Mask
from submon.sync.service import (
    LEFT_ALONE,
    LIMITS,
    Reference,
    ReferenceKind,
    SyncResult,
    Verdict,
    check_sync,
    time_limit,
)

RESULTS = Path(__file__).parent / "results" / "sync_real.json"
WORKERS = 3
RIGHT = 0.5
RIGHT_RULE = (
    "The median line of every fifth, and of each side of a cut, is within 0.5 s of the published time"
)
OTHER_TIMING_RULE = "The sound rises within 0.5 s of the line starts in every fifth"
STEP = 0.05
SHORT = 30

type Row = dict[str, Any]


@dataclass(frozen=True)
class Film:
    title: str
    spoken: str
    video: str
    licence: str
    subtitles: str
    fits: str | None
    """The subtitle whose published times are taken as the truth. None when no subtitle fits this copy."""
    other_timing: tuple[str, ...] = ()
    """Subtitles of the same film with times of their own, which need not fit this copy."""
    track: str | None = None
    """Stands in for a text track inside the video."""
    other_copy: str | None = None
    """A copy of the film that runs differently, for which the subtitle was not made."""
    series: str | None = None


_COMMONS = "https://commons.wikimedia.org/wiki/File:"
_ARCHIVE = "https://archive.org/details/"
_PIONEER_ONE = f"{_ARCHIVE}pioneer.one.season1.720p.x264-vodo"
_TIMED_TEXT = "TimedText pages of that very file on Wikimedia Commons, CC BY-SA 4.0"
FILMS: dict[str, dict[str, Film]] = {
    "tuning": {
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
    },
    "test": {
        "pioneer-one-1": Film(
            "Pioneer One, episode 1 (2010)",
            "en",
            f"{_PIONEER_ONE} (Pioneer.One.S01E01.720p.x264-VODO.mp4)",
            "CC BY-NC-SA 4.0",
            "Made by viewers, published beside the episode; en-refix belongs to an earlier, longer cut",
            fits="en",
            other_timing=("en-refix",),
            track="es",
            series="pioneer-one",
        ),
        "pioneer-one-2": Film(
            "Pioneer One, episode 2 (2010)",
            "en",
            f"{_PIONEER_ONE} (Pioneer.One.S01E02.720p.x264-VODO.mp4)",
            "CC BY-NC-SA 4.0",
            "Made by viewers, published beside the episode",
            fits="en",
            track="es",
            series="pioneer-one",
        ),
        "pioneer-one-3": Film(
            "Pioneer One, episode 3 (2010)",
            "en",
            f"{_PIONEER_ONE} (Pioneer.One.S01E03.720p.x264-VODO.mp4)",
            "CC BY-NC-SA 4.0",
            "Made by viewers, published beside the episode",
            fits="en",
            track="es",
            series="pioneer-one",
        ),
        "carnival": Film(
            "Carnival of Souls (1962)",
            "en",
            f"{_COMMONS}Carnival_of_Souls_(1962)_by_Herk_Harvey.webm (480p)",
            "public domain",
            _TIMED_TEXT,
            fits="en",
        ),
        "his-girl-friday": Film(
            "His Girl Friday (1940)",
            "en",
            f"{_COMMONS}His_Girl_Friday_(1940).webm (480p)",
            "public domain",
            _TIMED_TEXT,
            fits="en",
            other_timing=("es", "fr"),
        ),
        "captain-kidd": Film(
            "Captain Kidd (1945)",
            "en",
            f"{_COMMONS}Captain_Kidd_(1945)_by_Rowland_V._Lee.webm (480p)",
            "public domain",
            f"{_TIMED_TEXT}; en-other from those of Captain_Kidd_(1945).webm, another copy",
            fits="it",
            other_timing=("en-other",),
        ),
        "the-stranger": Film(
            "The Stranger (1946), sound in six channels",
            "en",
            f"{_ARCHIVE}TheStranger720p (the AC-3 track of TheStranger720p.mkv)",
            "public domain",
            "machine: written by the archive's speech recognition from this very sound; "
            "en: TimedText pages of The_stranger_(1946).webm on Wikimedia Commons, another copy",
            fits="machine",
            other_timing=("en",),
        ),
        "just-do-it": Film(
            "Just Do It (2011), a documentary",
            "en",
            f"{_ARCHIVE}Just.Do.It.2011.720p.x264-VODO (Just.Do.It.2011.720p.x264-VODO.mp4)",
            "CC BY-NC-ND 4.0",
            "From the makers, published beside the film",
            fits="en",
            track="de",
        ),
        "the-tunnel": Film(
            "The Tunnel (2011)",
            "en",
            f"{_ARCHIVE}the.-tunnel.-2011.720p.x-264-vodo (The.Tunnel.2011.720p.x264-VODO.mp4)",
            "CC BY-NC-ND 4.0",
            "Published beside the film",
            fits="en",
        ),
        "nasty-old-people": Film(
            "Nasty Old People (2009)",
            "sv",
            f"{_ARCHIVE}VisionOntv-NastyOldPeopleFeatureFilm625-3 (the _512kb.mp4)",
            "CC BY-NC-SA 3.0",
            "Published beside the film",
            fits="en",
        ),
        "the-bridge": Film(
            "The Bridge (1949)",
            "zh",
            f"{_COMMONS}The_Bridge_(1949)_(桥)_dir._Wang_Bin.webm (480p)",
            "public domain",
            _TIMED_TEXT,
            fits="en",
        ),
        "neecha-nagar": Film(
            "Neecha Nagar (1946)",
            "hi",
            f"{_COMMONS}Neecha_Nagar_(1946).webm (480p)",
            "public domain",
            _TIMED_TEXT,
            fits=None,
            other_timing=("en",),
        ),
    },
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


@dataclass(frozen=True)
class Case:
    group: str
    name: str
    cues: list[Cue]
    truth: list[Cue] | None
    """None when nothing may be confirmed."""
    parts: tuple[int, ...] = ()


def right_cases(truth: list[Cue]) -> Iterator[Case]:
    yield Case("as_published", "", truth, truth)
    for seconds in (0.5, -0.5, 2, -2, 10, -10, 60, -60):
        # A file cannot hold lines before zero.
        kept = [cue for cue in truth if cue.start + seconds >= 0]
        yield Case("shifted", f"{seconds:+g}", shift(kept, seconds), kept)
    yield Case("drifted", "25/23.976", scale(truth, 25 / 23.976), truth)
    yield Case("drifted", "23.976/25", scale(truth, 23.976 / 25), truth)
    count = len(truth)
    for seconds in (8, -8, 1.5, -1.5):
        for group, at in (("cut_middle", count // 2), ("cut_late", count - 25), ("cut_early", 25)):
            yield Case(group, f"{seconds:+g}", cut(truth, truth[at].start, seconds), truth, (at,))
    yield Case("lines_missing", "every second", truth[::2], truth[::2])
    some = [truth[n] for n in sorted(random.Random(1).sample(range(count), count // 5))]
    yield Case("lines_missing", "four of five", some, some)
    for first in (0, count // 2):
        few = truth[first : first + SHORT]
        yield Case("excerpt", f"line {first}", shift(few, 5), few)


def wrong_cases(film: str, films: dict[str, Film], folder: Path, truth: list[Cue]) -> Iterator[Case]:
    yield Case("beyond_reach", "+300", shift(truth, 300), None)
    series = films[film].series
    for name, other in films.items():
        if name == film:
            continue
        group = "other_episode" if series and other.series == series else "other_film"
        for language in filter(None, (other.fits, *other.other_timing)):
            cues, label = load(folder, name, language), f"{name}-{language}"
            for seconds in (0, 150, 300):
                yield Case(group, f"{label} {seconds:+d}", shift(cues, seconds), None)
            middle = len(cues) // 2
            yield Case("excerpt_of_another", label, cues[middle : middle + SHORT], None)
            half = truth[: len(truth) // 2]
            tail = [cue for cue in cues if cue.start > half[-1].end]
            if len(tail) >= len(half) // 2:
                yield Case("half_wrong", label, half + tail, None)


@cache
def _heard(path: Path, track: int) -> Mask:
    return engine.hear(path, track, timeout=900)


def check(cues: list[Cue], reference: Reference, scratch: Path) -> SyncResult:
    subtitle = scratch / "subtitle.srt"
    subtitle.write_text(to_srt(cues))
    with patch.object(service, "hear", lambda path, track, **_: _heard(path, track)):
        return check_sync(subtitle, reference, timeout=time_limit(reference.path.stat().st_size))


def worst_part(content: bytes, truth: list[Cue], parts: tuple[int, ...]) -> float:
    off = start_errors(content, truth)
    fifths = [len(off) * n // 5 for n in range(6)]
    pieces = [*pairwise(fifths), *zip((0, *parts), (*parts, len(off)), strict=True)]
    return max(median(off[a:b]) for a, b in pieces if b > a)


def measure(case: Case, reference: Reference, scratch: Path) -> Row:
    result = check(case.cues, reference, scratch)
    row: Row = {
        "group": case.group,
        "case": case.name,
        "lines": len(case.cues),
        "verdict": result.verdict,
        "reason": result.reason,
        "share": result.confidence,
        "suggested": result.suggestion is not None,
    }
    if case.truth and result.verdict is not Verdict.REFUSED:
        content = result.content or to_srt(case.cues).encode()
        row["worst_part"] = worst_part(content, case.truth, case.parts)
    if case.truth and result.suggestion:
        off = start_errors(result.suggestion.content, case.truth)
        row["suggestion_right_lines"] = sum(distance <= RIGHT for distance in off) / len(off)
    return row


def measure_other(cues: list[Cue], path: Path, scratch: Path, label: str) -> Row:
    result = check(cues, Reference(path, ReferenceKind.AUDIO), scratch)
    sound = loudness(path)
    events = pysubs2.SSAFile.from_string((result.content or to_srt(cues).encode()).decode())
    after = rises(sound, [e.start / 1000 for e in events], [e.end / 1000 for e in events])
    return {
        "case": label,
        "verdict": result.verdict,
        "share": result.confidence,
        "suggested": result.suggestion is not None,
        "rises_before": rises_of(sound, cues),
        "rises_after": after,
        "right": all(r is not None and abs(r) <= RIGHT for r in after),
    }


def run_film(folder: Path, name: str, film: str) -> dict[str, Any]:
    os.environ["OPENBLAS_NUM_THREADS"] = "1"
    films = FILMS[name]
    facts = films[film]
    path = video(folder, film)
    truth = load(folder, film, facts.fits) if facts.fits else []
    cases = [*right_cases(truth), *wrong_cases(film, films, folder, truth)] if truth else []
    with TemporaryDirectory(dir=folder) as scratch_name:
        scratch = Path(scratch_name)
        found: dict[str, Any] = {
            "lines": len(truth),
            "sound_rises_after_line_start": rises_of(loudness(path), truth) if truth else None,
            "sound": [measure(case, Reference(path, ReferenceKind.AUDIO), scratch) for case in cases],
            "other_timing": [
                measure_other(load(folder, film, language), path, scratch, language)
                for language in facts.other_timing
            ],
            "text": [],
        }
        if facts.other_copy:
            copy = video(folder, facts.other_copy)
            found["other_timing"].append(measure_other(truth, copy, scratch, facts.other_copy))
        if facts.track:
            track = Reference(folder / film / f"{facts.track}.srt", ReferenceKind.SUBTITLE)
            found["text"] = [measure(case, track, scratch) for case in cases]
    print(film, "done", flush=True)
    return found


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


def full_check(path: Path, subtitle: Path) -> dict[str, float]:
    """One check exactly as the product runs it."""
    with watched() as usage:
        started = time.perf_counter()
        check_sync(subtitle, Reference(path, ReferenceKind.AUDIO), timeout=time_limit(path.stat().st_size))
        total = time.perf_counter() - started
    started = time.perf_counter()
    engine.hear(path, 0, timeout=900)
    listening = time.perf_counter() - started
    numbers = {"total": total, "listening": listening, **usage, "file_mb": path.stat().st_size / 1e6}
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


def speed(folder: Path, name: str) -> dict[str, Any]:
    os.environ["OPENBLAS_NUM_THREADS"] = "1"
    report: dict[str, Any] = {}
    for film, facts in FILMS[name].items():
        subtitle = folder / film / f"{facts.fits or facts.other_timing[0]}.srt"
        runs = [full_check(video(folder, film), subtitle) for _ in range(3)]
        report[film] = sorted(runs, key=lambda run: run["total"])[1]
        print(film, report[film], flush=True)
    if name == "tuning":
        path = video(folder, "mclintock")
        with TemporaryDirectory(dir=folder) as scratch:
            large = Path(scratch) / "large.mkv"
            make_large(path, large)
            report["two_hours_large_file"] = full_check(large, folder / "mclintock" / "en.srt")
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


def summary(rows: list[Row]) -> dict[str, Any]:
    cells: dict[str, Any] = {}
    for name in dict.fromkeys(row["group"] for row in rows):
        group = [row for row in rows if row["group"] == name]
        confirmed = [row for row in group if row["verdict"] != Verdict.REFUSED]
        worst = [row["worst_part"] for row in confirmed if "worst_part" in row]
        cells[name] = {
            "samples": len(group),
            "confirmed_right": sum(distance <= RIGHT for distance in worst),
            "confirmed_wrong": len(confirmed) - sum(distance <= RIGHT for distance in worst),
            "suggested": sum(row["suggested"] for row in group),
            "worst_part": max(worst, default=None),
        }
    return cells


def main() -> None:
    folder, name = Path(sys.argv[1]).absolute(), sys.argv[2]
    films = FILMS[name]
    with ProcessPoolExecutor(WORKERS) as pool:
        found = dict(
            zip(films, pool.map(run_film, [folder] * len(films), [name] * len(films), films), strict=True)
        )
    about = ("lines", "sound_rises_after_line_start")
    report = {
        "date": date.today().isoformat(),
        "limits": {kind: asdict(LIMITS[kind]) | {"left_alone": LEFT_ALONE[kind]} for kind in ReferenceKind},
        "films": {
            key: asdict(film) | {part: found[key][part] for part in about} for key, film in films.items()
        },
        "sound": summary([row for film in found.values() for row in film["sound"]]),
        "text": summary([row for film in found.values() for row in film["text"]]),
        "speed": speed(folder, name),
        "rows": {
            key: {part: film[part] for part in ("sound", "other_timing", "text")}
            for key, film in found.items()
        },
    }
    everything = json.loads(RESULTS.read_text()) if RESULTS.exists() else {}
    everything |= {"right_means": RIGHT_RULE, "right_means_for_other_timing": OTHER_TIMING_RULE}
    everything[name] = rounded(report)
    text = json.dumps(everything, indent=1)
    # One line for each case, so that the file can be read.
    RESULTS.write_text(re.sub(r"\n {6,}|\n {5}(?=[\]}])", " ", text) + "\n")


if __name__ == "__main__":
    main()
