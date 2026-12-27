import bz2
import hashlib
import itertools
import json
import random
import re
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor
from datetime import date
from functools import cache
from pathlib import Path
from statistics import median

from gen.subtitles import BILINGUAL_LAYOUTS, to_srt, with_texts
from submon import language
from submon.language import (
    CLOSE_LANGUAGES,
    SAMPLE_CHARS,
    SAMPLE_RUNS,
    DetectionReason,
    Thresholds,
    detect_language,
)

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
MORE_CODES = {
    "ar": "ara",
    "bs": "bos",
    "cs": "ces",
    "el": "ell",
    "fi": "fin",
    "he": "heb",
    "hi": "hin",
    "hr": "hrv",
    "id": "ind",
    "ja": "jpn",
    "ko": "kor",
    "ms": "zsm",
    "nl": "nld",
    "pl": "pol",
    "ro": "ron",
    "ru": "rus",
    "sk": "slk",
    "sr": "srp",
    "th": "tha",
    "tr": "tur",
    "uk": "ukr",
    "vi": "vie",
    "zh": "cmn",
}
OWNER = ("en", "es", "sv")
SIZES = {"full": 300, "short": 5, "forced": 15, "markup": 300}
MIXES = [("en", "es"), ("en", "sv"), ("sv", "da"), ("sv", "nb")]
SAMPLES = 200
MIXED_SAMPLES = 100
FILM_SENTENCES = 1200
FILM_SAMPLES = 30
TWO_LINE_SHARE = 0.25
SOUND_SHARE = 0.02
FILM_CELL_SAMPLES = 100
FILM_MIXED_SAMPLES = 40
FILM_MIXES = [
    *MIXES,
    ("cs", "sk"),
    ("ru", "uk"),
    ("en", "zh"),
    ("en", "ja"),
    ("en", "ar"),
    ("hr", "en"),
    ("hr", "sr-Latn"),
    ("id", "en"),
]
BLOCK_SHARES = (0.15, 0.25, 0.5)
BLOCK_PLACES = {"start": 0.0, "middle": 0.5, "end": 1.0}
CLOSE_BLOCKS = {
    f"{a} with {b} {place}" for a, b in (("hr", "sr-Latn"), ("sr-Latn", "hr")) for place in BLOCK_PLACES
}
CONFUSION_WINDOWS = 400
THIN_SHARE = 0.12
THIN_MIXES = [("en", "es"), ("sv", "en")]
THIN_SAMPLES = 60
DENSE_MIXES: dict[str, Callable[[list[str], list[str]], list[str]]] = {
    "zh then ja": lambda a, b: a + b,
    "ja then zh": lambda a, b: b + a,
    "alternating zh first": BILINGUAL_LAYOUTS["alternating"],
    "alternating ja first": lambda a, b: BILINGUAL_LAYOUTS["alternating"](b, a),
    "stacked": lambda a, b: [f"{first}\n{second}" for first, second in zip(a, b, strict=True)],
}
WORKERS = 6

type Case = tuple[str, str, bytes]

MEMORY_PROBE = """
import json, re, sys
from pathlib import Path
from submon.language import detect_language
for text in json.load(sys.stdin):
    detect_language(text.encode())
print(int(re.search(r"VmHWM:\\s+(\\d+)", Path("/proc/self/status").read_text())[1]) // 1024)
"""


def sentences(code: str) -> tuple[list[str], list[str]]:
    halves: tuple[list[str], list[str]] = ([], [])
    with bz2.open(CORPUS / f"{(CODES | MORE_CODES)[code]}.tsv.bz2", "rt") as rows:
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


def build_single(pools: dict[str, list[str]], samples: int, rng: random.Random) -> list[Case]:
    cases = []
    for code, pool in pools.items():
        for kind, size in SIZES.items():
            for _ in range(samples):
                texts = rng.sample(pool, size)
                cases.append((kind, code, subtitle(with_markup(texts, rng) if kind == "markup" else texts)))
    return cases


def build(pools: dict[str, list[str]], samples: int, mixed_samples: int, seed: int) -> list[Case]:
    rng = random.Random(seed)
    cases = build_single(pools, samples, rng)
    for a, b in MIXES:
        for name, layout in BILINGUAL_LAYOUTS.items():
            for _ in range(mixed_samples):
                texts = layout(rng.sample(pools[a], 150), rng.sample(pools[b], 150))
                cases.append(("mixed", f"{a}+{b} {name}", subtitle(texts)))
    return cases


def block_size(a: list[str], b: list[str], share: float) -> int:
    # The share is of the text, not of the sentences: Chinese sentences have a third of the characters.
    weight_a = (1 - share) * len(a) / sum(map(len, a))
    weight_b = share * len(b) / sum(map(len, b))
    return round(FILM_SENTENCES * weight_b / (weight_a + weight_b))


def build_films(pools: dict[str, list[str]], seed: int) -> list[Case]:
    rng = random.Random(seed)
    cases = [
        ("film", code, subtitle(rng.sample(pool, FILM_SENTENCES)))
        for code, pool in pools.items()
        for _ in range(FILM_CELL_SAMPLES)
    ]
    for a, b in FILM_MIXES:
        for name, layout in BILINGUAL_LAYOUTS.items():
            for _ in range(FILM_MIXED_SAMPLES):
                half = FILM_SENTENCES // 2
                texts = layout(rng.sample(pools[a], half), rng.sample(pools[b], half))
                cases.append(("film_layout", f"{a}+{b} {name}", subtitle(texts)))
        for main, block in ((a, b), (b, a)):
            for share, (place, at) in itertools.product(BLOCK_SHARES, BLOCK_PLACES.items()):
                size = block_size(pools[main], pools[block], share)
                before = round(at * (FILM_SENTENCES - size))
                for _ in range(FILM_MIXED_SAMPLES):
                    texts = rng.sample(pools[main], FILM_SENTENCES - size)
                    texts[before:before] = rng.sample(pools[block], size)
                    cases.append((f"film_block_{share:.0%}", f"{main} with {block} {place}", subtitle(texts)))
    return cases


def build_thin_blocks(pools: dict[str, list[str]], seed: int) -> list[Case]:
    rng = random.Random(seed)
    cases = []
    for main, block in THIN_MIXES:
        size = block_size(pools[main], pools[block], THIN_SHARE)
        for _ in range(THIN_SAMPLES):
            texts = rng.sample(pools[main], FILM_SENTENCES - size)
            before = rng.randint(0, len(texts))
            texts[before:before] = rng.sample(pools[block], size)
            cases.append((f"film_block_{THIN_SHARE:.0%}", f"{main} with {block} anywhere", subtitle(texts)))
    return cases


def build_dense(pools: dict[str, list[str]], seed: int) -> list[Case]:
    rng = random.Random(seed)
    limits = Thresholds()
    cases: list[Case] = []

    def add(kind: str, expected: str, draw: Callable[[], list[str]]) -> None:
        found = 0
        while found < SAMPLES:
            texts = draw()
            if limits.min_chars_dense <= sum(map(len, "".join(texts).split("\n"))) < limits.min_chars:
                cases.append((kind, expected, subtitle(texts)))
                found += 1

    for code in ("zh", "ja"):
        add("dense_short", code, lambda pool=pools[code]: rng.sample(pool, rng.randint(3, 15)))
    for name, layout in DENSE_MIXES.items():
        add(
            "dense_short_mixed",
            name,
            lambda layout=layout: layout(*(rng.sample(pools[c], 5) for c in ("zh", "ja"))),
        )
    return cases


def answers(content: bytes) -> tuple[str, str]:
    whole, sampled = (detect_language(content, sample=sample) for sample in (False, True))
    return whole.language or whole.reason, sampled.language or sampled.reason


def by_script(pools: dict[str, list[str]]) -> dict[str, list[str]]:
    scripts: dict[str, list[str]] = {"sr-Cyrl": [], "sr-Latn": []}
    for text in pools["sr"]:
        scripts["sr-Cyrl" if re.search(r"[\u0400-\u04ff]", text) else "sr-Latn"].append(text)
    return {code: pool for code, pool in pools.items() if code != "sr"} | scripts


def confident_windows(pool: list[str]) -> Counter[str]:
    windows = language._windows(random.Random(4).sample(pool, len(pool)))[:CONFUSION_WINDOWS]
    ranked = [language._rank(window)[0] for window in windows]
    return Counter(best if share >= Thresholds().min_confidence else "unsure" for best, share in ranked)


def measure_modes(cases: list[Case], pool: ProcessPoolExecutor) -> tuple[dict, dict]:
    tables: dict[str, dict[str, dict[str, Counter]]] = {"whole": {}, "sampled": {}}
    gate: Counter[str] = Counter()
    for (kind, expected, _), pair in zip(
        cases, pool.map(answers, [content for *_, content in cases], chunksize=8), strict=True
    ):
        mixed = kind in ("mixed", "dense_short_mixed") or kind.startswith(("film_layout", "film_block"))
        length = "film" if kind.startswith("film") else "shorter"
        group = f"{'two_languages' if mixed else 'one_language'}_{length}"
        if expected.startswith("hr+sr") or expected in CLOSE_BLOCKS:
            group = "within_close_group"
        if kind == f"film_block_{THIN_SHARE:.0%}":
            group = f"outside_gate_blocks_of_{THIN_SHARE:.0%}"
        gate[f"{group}_cases"] += 1
        for mode, answer in zip(tables, pair, strict=True):
            tables[mode].setdefault(kind, {}).setdefault(expected, Counter())[answer] += 1
            named = answer not in set(DetectionReason)
            gate[f"{group}_wrong_{mode}"] += named and answer != expected
        if kind in ("film_block_25%", "film_block_50%") and group == "two_languages_film":
            gate["blocks_from_25%_cases"] += 1
            gate["blocks_from_25%_found_whole_missed_sampled"] += (
                pair[0] == DetectionReason.MIXED and pair[1] != DetectionReason.MIXED
            )
    return tables, gate


def outcome(kind: str, expected: str, content: bytes, limits: Thresholds | None) -> tuple[str, str]:
    result = detect_language(content, limits, sample=False)
    if kind == "mixed":
        return (
            "correct" if result.reason is DetectionReason.MIXED else "wrong" if result.language else "unknown"
        ), (result.language or result.reason)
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


def as_released(texts: list[str], rng: random.Random) -> list[str]:
    released = []
    for text in texts:
        words = text.split(" ")
        if len(words) > 1 and rng.random() < TWO_LINE_SHARE:
            half = len(words) // 2
            text = " ".join(words[:half]) + "\n" + " ".join(words[half:])
        released.append(text)
        if rng.random() < SOUND_SHARE:
            released.append("[DOOR SLAMS]")
    return released


def median_ms(pool: list[str], *, sample: bool, released: bool = False) -> float:
    rng = random.Random(3)
    times = []
    for _ in range(FILM_SAMPLES):
        texts = rng.sample(pool, FILM_SENTENCES)
        content = subtitle(as_released(texts, rng) if released else texts)
        started = time.perf_counter()
        detect_language(content, sample=sample)
        times.append(1000 * (time.perf_counter() - started))
    return round(median(times), 1)


def score(table: dict[str, dict[str, Counter]]) -> tuple[int, int, int]:
    wrong_owner = sum(table["full"][code]["wrong"] for code in OWNER)
    wrong = sum(cell["wrong"] for kind in table.values() for cell in kind.values())
    unknown = sum(cell["unknown"] for kind in table.values() for cell in kind.values())
    return wrong_owner, wrong, unknown


def main() -> None:
    calibration, evaluation = {}, {}
    for code in CODES:
        calibration[code], evaluation[code] = sentences(code)

    plain_rank, plain_cues = language._rank, language._cues
    language._rank, language._cues = cache(plain_rank), cache(plain_cues)
    cases = build(calibration, 60, 30, seed=1)
    grid = itertools.product((200,), (0.6, 0.7, 0.8, 0.9, 0.95), (0.1, 0.2, 0.3))
    tried = [(score(tally(cases, limits)), limits) for limits in itertools.starmap(Thresholds, grid)]
    tried.sort(key=lambda item: (item[0], -item[1].min_confidence, item[1].mixed_share))
    best_score, best = tried[0]
    print("calibration best", best_score, best)
    for item in tried[:4]:
        print("  ", *item)
    language._rank, language._cues = plain_rank, plain_cues

    cases = build(evaluation, SAMPLES, MIXED_SAMPLES, seed=2)
    started = time.perf_counter()
    table = tally(cases, best)
    elapsed = time.perf_counter() - started
    film_length = {code: median_ms(evaluation[code], sample=False) for code in OWNER}
    released = {
        mode: {code: median_ms(evaluation[code], sample=sample, released=True) for code in OWNER}
        for mode, sample in (("whole", False), ("sampled", True))
    }
    film_length_sampled = {code: median_ms(evaluation[code], sample=True) for code in OWNER}
    wrong_owner, wrong, _ = score(table)
    passed = wrong_owner == 0
    print("wrong labels in total", wrong, "of", len(cases))
    for kind, cells in table.items():
        print(
            kind,
            {code: tuple(cell[v] for v in ("correct", "wrong", "unknown")) for code, cell in cells.items()},
        )
    print("PASS" if passed else "FAIL", "zero wrong labels on full-length EN/ES/SV")
    one_per_cell = {(kind, code): content.decode() for kind, code, content in cases}
    films = [subtitle(evaluation[code][:FILM_SENTENCES]).decode() for code in OWNER]
    peak = subprocess.run(
        [sys.executable, "-c", MEMORY_PROBE],
        input=json.dumps([*one_per_cell.values(), *films]),
        capture_output=True,
        check=True,
        text=True,
    ).stdout

    halves = {code: sentences(code) for code in MORE_CODES}
    more = {code: half[1] for code, half in halves.items()}
    films_from = by_script(evaluation | more | {"bs": halves["bs"][0] + halves["bs"][1]})
    windows_from = by_script(calibration | {code: half[0] for code, half in halves.items()})
    more_cases = build_single(more, SAMPLES, random.Random(5)) + build_films(films_from, seed=6)
    more_cases += build_thin_blocks(evaluation, seed=7) + build_dense(more, seed=8)
    with ProcessPoolExecutor(WORKERS) as pool:
        confusion = dict(zip(windows_from, pool.map(confident_windows, windows_from.values()), strict=True))
        modes, gate = measure_modes(cases + more_cases, pool)
    print("gate", json.dumps(gate, indent=2))

    report = {
        "date": date.today().isoformat(),
        "corpus": {
            "name": "Tatoeba sentence exports",
            "url": "https://tatoeba.org/en/downloads",
            "licence": "CC BY 2.0 FR",
            "sentences": {code: len(calibration[code]) + len(evaluation[code]) for code in CODES},
        },
        "samples_per_cell": SAMPLES,
        "samples_per_mixed_cell": MIXED_SAMPLES,
        "sentences_per_sample": SIZES,
        "thresholds": best.__dict__,
        "matches_defaults": best == Thresholds(),
        "criterion_zero_wrong_owner_languages_full": passed,
        "results": table,
        "ms_mean_all_samples": round(1000 * elapsed / len(cases), 1),
        "ms_median_film_length": {"sentences": FILM_SENTENCES, "files": FILM_SAMPLES} | film_length,
        "ms_median_film_length_sampled": {"sentences": FILM_SENTENCES, "files": FILM_SAMPLES}
        | film_length_sampled,
        "ms_median_film_length_two_line_cues": {
            "sentences": FILM_SENTENCES,
            "files": FILM_SAMPLES,
            "two_line_share": TWO_LINE_SHARE,
            "sound_descriptions_per_sentence": SOUND_SHARE,
        }
        | released,
        "peak_memory_mb": int(peak),
        "sampling": {
            "sample_chars": SAMPLE_CHARS,
            "runs": SAMPLE_RUNS,
            "sentences": {code: len(first) + len(second) for code, (first, second) in halves.items()},
            "notes": {
                "bs": "Too few sentences for halves at film length: those files draw on all of them.",
                "sr": "Split by script at film length and in the windows.",
                "dense_short": "Chinese and Japanese files of 100 to 199 characters.",
                "blocks": "The share is of the characters in the file.",
            },
            "samples_per_cell": SAMPLES,
            "samples_per_film_cell": FILM_CELL_SAMPLES,
            "samples_per_film_mixed_cell": FILM_MIXED_SAMPLES,
            "samples_per_thin_block_cell": THIN_SAMPLES,
            "sentences_per_film": FILM_SENTENCES,
            "gate": gate,
            "close_languages": [sorted(group) for group in CLOSE_LANGUAGES],
            "answers_per_window_before_grouping": confusion,
            "answers": modes,
        },
    }
    (ROOT / "results" / "language.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
