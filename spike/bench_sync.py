import json
import os
import tempfile
import time
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import date
from pathlib import Path
from statistics import median

import pysubs2

from gen.media import AudioSpec, make_media
from gen.speech import speak
from gen.subtitles import Cue, make_cues, to_srt, translate_cues
from gen.timing import cut, scale, shift
from submon.sync.service import DEFAULTS, Reference, ReferenceKind, SyncThresholds, Verdict, check_sync

RESULTS = Path(__file__).parent / "results" / "sync.json"
SEEDS = {ReferenceKind.SUBTITLE: (15, 40), ReferenceKind.AUDIO: (5, 10)}
CUES = {ReferenceKind.SUBTITLE: 400, ReferenceKind.AUDIO: 200}
RESIDUAL_LIMIT = {ReferenceKind.SUBTITLE: 0.2, ReferenceKind.AUDIO: 0.5}
CUT_LIMIT = 0.5
ERRORS = ("offset", "drift", "cut", "none", "wrong_episode")


def damaged(error: str, truth: list[Cue], seed: int) -> list[Cue]:
    match error:
        case "offset":
            return shift(truth, (-45, -10, -2, 2, 10, 45)[seed % 6])
        case "drift":
            return scale(truth, (25 / 23.976, 23.976 / 25, 24 / 23.976, 23.976 / 24)[seed % 4])
        case "cut":
            return cut(truth, truth[len(truth) // (2 + seed % 3)].start, (8, -8, 30, -1.5)[seed % 4])
        case "none":
            return truth
        case _:
            return make_cues("en", count=len(truth), seed=seed + 50_000, start=60)


def run_seed(kind: ReferenceKind, seed: int) -> list[dict]:
    rows = []
    with tempfile.TemporaryDirectory() as scratch:
        folder = Path(scratch)
        truth = make_cues("en", count=CUES[kind], seed=seed, start=60)
        if kind is ReferenceKind.SUBTITLE:
            path = folder / "reference.srt"
            path.write_text(to_srt(translate_cues(truth, "sv", seed=seed)))
        else:
            truth = speak(truth, "en", folder / "speech.wav")
            audio = [AudioSpec("eng", source=folder / "speech.wav")]
            path = make_media(folder / "film.mkv", duration=truth[-1].end + 5, audio=audio, subtitles=[])
        for error in ERRORS:
            subtitle = folder / "subtitle.srt"
            subtitle.write_text(to_srt(damaged(error, truth, seed)))
            accept_all = SyncThresholds(min_confidence=0, tolerance=DEFAULTS[kind].tolerance)
            started = time.perf_counter()
            result = check_sync(subtitle, Reference(path, kind), thresholds=accept_all)
            seconds = time.perf_counter() - started
            events = pysubs2.SSAFile.from_string((result.content or subtitle.read_bytes()).decode())
            off = [abs(e.start / 1000 - c.start) for e, c in zip(events, truth, strict=True)]
            rows.append(
                {
                    "kind": kind,
                    "error": error,
                    "seed": seed,
                    "verdict": result.verdict,
                    "reason": result.reason,
                    "confidence": result.confidence or 0.0,
                    "split": result.split,
                    "median": median(off),
                    "worst": max(off),
                    "far_off": sum(distance > CUT_LIMIT for distance in off),
                    "seconds": seconds,
                    "bytes_read": path.stat().st_size,
                }
            )
    return rows


def summary(kind: ReferenceKind, error: str, rows: list[dict], minimum: float) -> dict:
    accepted = [row for row in rows if row["confidence"] >= minimum]
    cell = {
        "samples": len(rows),
        "refused": len(rows) - len(accepted),
        "confidence_range": [round(f(row["confidence"] for row in rows), 3) for f in (min, max)],
        "seconds_median": round(median(row["seconds"] for row in rows), 2),
        "reference_megabytes": round(median(row["bytes_read"] for row in rows) / 1e6, 2),
    }
    if error == "wrong_episode":
        cell["false_fixes"] = len(accepted)
        return cell | {"verdict": "PASS" if not accepted else "SUGGEST-ONLY"}
    limit = CUT_LIMIT if error == "cut" else RESIDUAL_LIMIT[kind]
    cell["residual_median"] = round(median(row["median"] for row in accepted), 3) if accepted else None
    cell["residual_worst_file"] = round(max(row["median"] for row in accepted), 3) if accepted else None
    cell["residual_worst_cue"] = round(max(row["worst"] for row in accepted), 3) if accepted else None
    cell["cues_over_half_a_second"] = [f(row["far_off"] for row in accepted) for f in (median, max)]
    cell["over_limit"] = sum(row["median"] > limit for row in accepted)
    passed = bool(accepted) and not cell["over_limit"]
    if error == "none":
        cell["moved"] = sum(row["verdict"] == Verdict.CORRECTED for row in accepted)
        passed = passed and not cell["moved"]
    return cell | {"verdict": "PASS" if passed else "SUGGEST-ONLY"}


def main() -> None:
    report: dict = {"date": date.today().isoformat(), "audio_note": "synthetic speech, not film audio"}
    with ProcessPoolExecutor(max(1, (os.cpu_count() or 2) // 2)) as pool:
        for kind, (calibration, evaluation) in SEEDS.items():
            seeds = range(1000, 1000 + calibration + evaluation)
            rows = [row for found in pool.map(run_seed, [kind] * len(seeds), seeds) for row in found]
            tuning = [row for row in rows if row["seed"] < 1000 + calibration]
            wrong = max(row["confidence"] for row in tuning if row["error"] == "wrong_episode")
            right = min(row["confidence"] for row in tuning if row["error"] != "wrong_episode")
            minimum = round((wrong + right) / 2, 2)
            cells = defaultdict(list)
            for row in rows:
                if row["seed"] >= 1000 + calibration:
                    cells[row["error"]].append(row)
            print(
                kind,
                "calibration: best wrong",
                round(wrong, 3),
                "worst right",
                round(right, 3),
                "->",
                minimum,
            )
            report[kind] = {
                "min_confidence": minimum,
                "matches_defaults": minimum == DEFAULTS[kind].min_confidence,
                "cells": {error: summary(kind, error, cells[error], minimum) for error in ERRORS},
            }
            for error, cell in report[kind]["cells"].items():
                print(" ", error, cell)
    RESULTS.write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
