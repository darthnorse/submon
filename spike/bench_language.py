import bz2
import hashlib
import itertools
import json
import random
import subprocess
import sys
import time
from collections import Counter
from datetime import date
from functools import cache
from pathlib import Path

from gen.subtitles import to_srt, with_texts
from submon import language
from submon.language import Reason, Thresholds, detect_language

ROOT = Path(__file__).parent
CORPUS = ROOT / "cache" / "tatoeba"
CODES = {
    "en": "eng",
    "es": "spa",
    "sv": "swe",
    "da": "dan",
    "nb": "nob",
    "pt": "por",
    "it": "ita",
    "fr": "fra",
    "de": "deu",
}
OWNER = ("en", "es", "sv")
SIZES = {"full": 300, "short": 5, "forced": 15, "markup": 300}
MIXES = [("en", "es"), ("en", "sv"), ("sv", "da"), ("sv", "nb")]
LAYOUTS = (
    "one_after_the_other",
    "alternating",
    "alternating_pairs",
    "two_and_one",
    "one_and_two",
    "two_and_two",
)
SAMPLES = 200
MEMORY_PROBE = """
import re, sys
from pathlib import Path
from submon.language import detect_language
detect_language(sys.stdin.buffer.read())
print(int(re.search(r"VmHWM:\\s+(\\d+)", Path("/proc/self/status").read_text())[1]) // 1024)
"""


def sentences(code: str) -> tuple[list[str], list[str]]:
    halves: tuple[list[str], list[str]] = ([], [])
    with bz2.open(CORPUS / f"{CODES[code]}.tsv.bz2", "rt") as rows:
        for row in rows:
            number, _, text = row.rstrip("\n").split("\t")
            halves[hashlib.sha256(number.encode()).digest()[0] % 2].append(text)
    return halves


def subtitle(texts: list[str]) -> bytes:
    return to_srt(with_texts(texts)).encode()


def with_markup(texts: list[str], rng: random.Random) -> list[str]:
    decorate = (
        lambda t: f"<i>{t}</i>",
        lambda t: f"[DOOR SLAMS] {t}",
        lambda t: f'<font color="#ffff00">{t}</font>',
        lambda t: f"JOHN: {t}",
        lambda t: t,
    )
    return [rng.choice(decorate)(text) for text in texts]


def bilingual(layout: str, a: list[str], b: list[str]) -> list[str]:
    pairs = range(0, len(a) - 1, 2)
    match layout:
        case "one_after_the_other":
            return a + b
        case "alternating":
            return list(itertools.chain.from_iterable(zip(a, b, strict=True)))
        case "alternating_pairs":
            return [t for n in pairs for t in (f"{a[n]}\n{a[n + 1]}", f"{b[n]}\n{b[n + 1]}")]
        case "two_and_one":
            return [f"{a[n]}\n{a[n + 1]}\n{b[n]}" for n in pairs]
        case "one_and_two":
            return [f"{a[n]}\n{b[n]}\n{b[n + 1]}" for n in pairs]
        case _:
            return [f"{a[n]}\n{a[n + 1]}\n{b[n]}\n{b[n + 1]}" for n in pairs]


def build(pools: dict[str, list[str]], samples: int, seed: int) -> list[tuple[str, str, bytes]]:
    rng = random.Random(seed)
    cases = []
    for code, pool in pools.items():
        for kind, size in SIZES.items():
            for _ in range(samples):
                texts = rng.sample(pool, size)
                cases.append((kind, code, subtitle(with_markup(texts, rng) if kind == "markup" else texts)))
    for a, b in MIXES:
        for layout in LAYOUTS:
            for _ in range(samples // 2):
                texts = bilingual(layout, rng.sample(pools[a], 150), rng.sample(pools[b], 150))
                cases.append(("mixed", f"{a}+{b} {layout}", subtitle(texts)))
    return cases


def outcome(kind: str, expected: str, content: bytes, limits: Thresholds | None) -> tuple[str, str]:
    result = detect_language(content, limits)
    if kind == "mixed":
        return ("correct" if result.reason is Reason.MIXED else "wrong" if result.language else "unknown"), (
            result.language or result.reason
        )
    if result.language is None:
        return "unknown", result.reason
    return ("correct" if result.language == expected else "wrong"), result.language


def tally(cases: list[tuple[str, str, bytes]], limits: Thresholds | None) -> dict[str, dict[str, Counter]]:
    table: dict[str, dict[str, Counter]] = {}
    for kind, expected, content in cases:
        verdict, answer = outcome(kind, expected, content, limits)
        cell = table.setdefault(kind, {}).setdefault(expected, Counter())
        cell[verdict] += 1
        cell[f"answer:{answer}"] += 1
    return table


def score(table: dict[str, dict[str, Counter]]) -> tuple[int, int, int]:
    wrong_owner = sum(table["full"][code]["wrong"] for code in OWNER)
    wrong = sum(cell["wrong"] for kind in table.values() for cell in kind.values())
    unknown = sum(cell["unknown"] for kind in table.values() for cell in kind.values())
    return wrong_owner, wrong, unknown


def main() -> None:
    calibration, evaluation = {}, {}
    for code in CODES:
        calibration[code], evaluation[code] = sentences(code)

    plain_rank, plain_text = language._rank, language.dialogue_text
    language._rank, language.dialogue_text = cache(plain_rank), cache(plain_text)
    cases = build(calibration, 60, seed=1)
    grid = itertools.product((200,), (0.6, 0.7, 0.8, 0.9, 0.95), (0.1, 0.2, 0.3))
    tried = [(score(tally(cases, limits)), limits) for limits in itertools.starmap(Thresholds, grid)]
    tried.sort(key=lambda item: (item[0], -item[1].min_confidence, item[1].mixed_share))
    best_score, best = tried[0]
    print("calibration best", best_score, best)
    for item in tried[:4]:
        print("  ", *item)
    language._rank, language.dialogue_text = plain_rank, plain_text

    cases = build(evaluation, SAMPLES, seed=2)
    started = time.perf_counter()
    table = tally(cases, best)
    elapsed = time.perf_counter() - started
    wrong_owner, wrong, _ = score(table)
    passed = wrong_owner == 0
    print("wrong labels in total", wrong, "of", len(cases))
    for kind, cells in table.items():
        print(
            kind,
            {code: tuple(cell[v] for v in ("correct", "wrong", "unknown")) for code, cell in cells.items()},
        )
    print("PASS" if passed else "FAIL", "zero wrong labels on full-length EN/ES/SV")
    report = {
        "date": date.today().isoformat(),
        "corpus": {
            "name": "Tatoeba sentence exports",
            "url": "https://tatoeba.org/en/downloads",
            "licence": "CC BY 2.0 FR",
            "sentences": {code: len(calibration[code]) + len(evaluation[code]) for code in CODES},
        },
        "samples_per_cell": SAMPLES,
        "sentences_per_sample": SIZES,
        "thresholds": best.__dict__,
        "matches_defaults": best == Thresholds(),
        "criterion_zero_wrong_owner_languages_full": passed,
        "results": table,
        "ms_per_file": round(1000 * elapsed / len(cases), 1),
        "peak_memory_mb": int(
            subprocess.run(
                [sys.executable, "-c", MEMORY_PROBE], input=cases[0][2], capture_output=True, check=True
            ).stdout
        ),
    }
    (ROOT / "results" / "language.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")


main()
