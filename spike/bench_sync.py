import json
import os
import tempfile
import time
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import date
from pathlib import Path
from statistics import median

from gen.media import AudioSpec, make_media
from gen.speech import speak
from gen.subtitles import Cue, make_cues, to_srt, translate_cues
from gen.timing import cut, scale, shift, start_errors
from submon.sync.service import DEFAULTS, Reference, ReferenceKind, SyncThresholds, Verdict, check_sync

RESULTS = Path(__file__).parent / "results" / "sync.json"
SEEDS = {ReferenceKind.SUBTITLE: (15, 40), ReferenceKind.AUDIO: (5, 10)}
CUES = {ReferenceKind.SUBTITLE: 400, ReferenceKind.AUDIO: 200}
RESIDUAL_LIMIT = {ReferenceKind.SUBTITLE: 0.2, ReferenceKind.AUDIO: 0.5}
CUT_LIMIT = 0.5
EXPECTED_REFUSALS = {"the reference covers too little of the subtitle"}
LATE_CUTS = (10, 15, 25)
CUTS = ("cut", "late_cut")
RIGHT = ("offset", "drift", "cut", "late_cut", "none", "short")
MUST_REFUSE = ("wrong_episode", "wrong_short", "wrong_barely_overlapping", "short_reference")


def cases(kind: ReferenceKind) -> tuple[str, ...]:
    return tuple(e for e in RIGHT + MUST_REFUSE if kind is ReferenceKind.SUBTITLE or e != "short_reference")


def cut_cue(error: str, count: int, seed: int) -> int:
    return count // (2 + seed % 3) if error == "cut" else count - LATE_CUTS[seed % 3]


def damaged(error: str, truth: list[Cue], seed: int) -> list[Cue]:
    match error:
        case "offset":
            return shift(truth, (-45, -10, -2, 2, 10, 45)[seed % 6])
        case "drift":
            return scale(truth, (25 / 23.976, 23.976 / 25, 24 / 23.976, 23.976 / 24)[seed % 4])
        case "cut":
            return cut(truth, truth[cut_cue(error, len(truth), seed)].start, (8, -8, 30, -1.5)[seed % 4])
        case "late_cut":
            return cut(truth, truth[cut_cue(error, len(truth), seed)].start, (8, -1.5)[seed % 2])
        case "none":
            return truth
        case "short":
            return shift(truth[:40], (-20, 5, 20)[seed % 3])
        case "short_reference":
            return shift(truth, 10)
        case "wrong_short":
            return make_cues("en", count=40, seed=seed + 50_000, start=(60, 300)[seed % 2])
        case "wrong_barely_overlapping":
            start = truth[-1].end - (10, 60, -20)[seed % 3]
            return make_cues("en", count=len(truth), seed=seed + 50_000, start=start)
        case _:
            return make_cues("en", count=len(truth), seed=seed + 50_000, start=60)


def run_seed(kind: ReferenceKind, seed: int) -> list[dict]:
    rows = []
    with tempfile.TemporaryDirectory() as scratch:
        folder = Path(scratch)
        truth = make_cues("en", count=CUES[kind], seed=seed, start=60)
        if kind is ReferenceKind.AUDIO:
            truth = speak(truth, "en", folder / "speech.wav")
            audio = [AudioSpec("eng", source=folder / "speech.wav")]
            full = make_media(folder / "film.mkv", duration=truth[-1].end + 5, audio=audio, subtitles=[])
        else:
            translated = translate_cues(truth, "sv", seed=seed)
            full, opening = folder / "reference.srt", folder / "opening.srt"
            full.write_text(to_srt(translated))
            opening.write_text(to_srt(translated[: (25, 40)[seed % 2]]))
        for error in cases(kind):
            path = full
            if error in ("wrong_short", "short_reference") and kind is ReferenceKind.SUBTITLE:
                path = opening
            subtitle = folder / "subtitle.srt"
            subtitle.write_text(to_srt(damaged(error, truth, seed)))
            anything = SyncThresholds(min_confidence=-1, tolerance=DEFAULTS[kind].tolerance)
            started = time.perf_counter()
            result = check_sync(subtitle, Reference(path, kind), thresholds=anything)
            row = {
                "error": error,
                "seed": seed,
                "verdict": result.verdict,
                "confidence": result.confidence,
                "reason": result.reason,
                "seconds": time.perf_counter() - started,
                "bytes_read": path.stat().st_size,
            }
            if error in RIGHT:
                expected = truth[:40] if error == "short" else truth
                off = start_errors(result.content or subtitle.read_bytes(), expected)
                at = cut_cue(error, len(truth), seed)
                parts = [off[:at], off[at:]] if error in CUTS else [off]
                row["residual"] = max(median(part) for part in parts)
                row["far_off"] = sum(distance > CUT_LIMIT for distance in off)
            rows.append(row)
    return rows


def summary(kind: ReferenceKind, error: str, rows: list[dict], minimum: float) -> dict:
    scored = [row["confidence"] for row in rows if row["confidence"] is not None]
    accepted = [row for row in rows if row["confidence"] is not None and row["confidence"] >= minimum]
    cell = {
        "samples": len(rows),
        "refused": len(rows) - len(accepted),
        "refused_without_score": len(rows) - len(scored),
        "confidence_range": [round(min(scored), 3), round(max(scored), 3)] if scored else None,
        "seconds_median": round(median(row["seconds"] for row in rows), 2),
        "reference_megabytes": round(median(row["bytes_read"] for row in rows) / 1e6, 2),
    }
    failed = {row["reason"] for row in rows if row["confidence"] is None} - EXPECTED_REFUSALS
    if failed:
        raise RuntimeError(f"{error}: {failed}")
    if error in MUST_REFUSE:
        return cell | {"false_fixes": len(accepted), "verdict": "SUGGEST-ONLY" if accepted else "PASS"}
    if not accepted:
        return cell | {"verdict": "SUGGEST-ONLY"}
    limit = CUT_LIMIT if error in CUTS else RESIDUAL_LIMIT[kind]
    cell["residual_median"] = round(median(row["residual"] for row in accepted), 3)
    cell["residual_worst_file"] = round(max(row["residual"] for row in accepted), 3)
    cell["most_cues_over_half_a_second"] = max(row["far_off"] for row in accepted)
    cell["files_over_limit"] = sum(row["residual"] > limit for row in accepted)
    passed = not cell["files_over_limit"] and not cell["refused"]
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
            scored = [row for row in tuning if row["confidence"] is not None]
            wrong = max(row["confidence"] for row in scored if row["error"] in MUST_REFUSE)
            right = min(row["confidence"] for row in scored if row["error"] in RIGHT)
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
                "cells": {error: summary(kind, error, cells[error], minimum) for error in cases(kind)},
            }
            for error, cell in report[kind]["cells"].items():
                print(" ", error, cell)
    RESULTS.write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
