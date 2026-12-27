import codecs
import random
import re
import time

import pytest

from gen.subtitles import BILINGUAL_LAYOUTS, Cue, make_cues, to_ass, to_srt, with_texts
from submon.language import (
    _DENSE,
    _KANA,
    CLOSE_LANGUAGES,
    MAX_BYTES,
    SAMPLE_CHARS,
    SAMPLE_RUNS,
    DetectionReason,
    Ranking,
    Thresholds,
    _cues,
    _rank,
    decode,
    detect_language,
)


def dialogue_text(content: bytes) -> list[str] | None:
    cues = _cues(content)
    return None if cues is None else ["\n".join(cue.lines) for cue in cues]


def srt(language: str, count: int, seed: int = 1) -> bytes:
    return to_srt(make_cues(language, count=count, seed=seed)).encode()


@pytest.mark.parametrize("language", ["en", "es", "sv"])
def test_detects_owner_languages(language: str) -> None:
    result = detect_language(srt(language, 200))
    assert result.language == language
    assert result.reason is DetectionReason.DETECTED
    assert result.confidence is not None
    assert result.runner_up != language


def test_short_and_forced_samples_are_unknown() -> None:
    result = detect_language(srt("es", 3))
    assert result.language is None
    assert result.reason is DetectionReason.TOO_SHORT


def test_two_languages_in_each_cue_are_mixed() -> None:
    pairs = zip(make_cues("en", count=100, seed=1), make_cues("sv", count=100, seed=1), strict=True)
    cues = with_texts([f"{a.text}\n{b.text}" for a, b in pairs])
    result = detect_language(to_srt(cues).encode())
    assert (result.language, result.reason) == (None, DetectionReason.MIXED)


@pytest.mark.parametrize("language", ["es", "sv"])
def test_windows_1252(language: str) -> None:
    text = to_srt(make_cues(language, count=200, seed=1))
    content = text.encode("cp1252")
    assert decode(content) == text
    assert detect_language(content).language == language


@pytest.mark.parametrize("encoding", ["utf-8-sig", "utf-16"])
def test_byte_order_marks(encoding: str) -> None:
    text = to_srt(make_cues("sv", count=200, seed=1))
    assert decode(text.encode(encoding)) == text
    assert detect_language(text.encode(encoding)).language == "sv"


def test_markup_does_not_count_as_dialogue() -> None:
    cues = with_texts(
        [
            "<i>Where are you?</i>",
            "[DOOR SLAMS]",
            "(sighs) Come here.",
            "♪ la la la ♪",
            "Subtitles by www.example.com",
            "- Yes.\n- No.",
            "ANNA: Wait!",
        ]
    )
    assert dialogue_text(to_srt(cues).encode()) == ["Where are you?", "Come here.", "Yes.\nNo.", "Wait!"]
    styled = to_ass([Cue(1, 2, r"{\an8}Up here{\b1} now")]).encode()
    assert dialogue_text(styled) == ["Up here now"]


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"   \n",
        random.Random(1).randbytes(4000),
        b"\x00" * 500,
        b'{"info": {}, "styles": {}, "events": [1]}',
        b'{"info":0}',
        b'{"info":' + b"[" * 500_000,
        b'<tt xmlns="http://www.w3.org/ns/ttml"><bo',
    ],
)
def test_unreadable(content: bytes) -> None:
    result = detect_language(content)
    assert (result.language, result.reason) == (None, DetectionReason.UNREADABLE)


def test_only_sound_descriptions_is_too_short() -> None:
    content = to_srt(with_texts(["[MUSIC]", "(wind howling)"] * 50)).encode()
    assert detect_language(content).reason is DetectionReason.TOO_SHORT


def test_never_returns_a_region() -> None:
    for language in ("en", "es", "sv"):
        result = detect_language(srt(language, 100))
        assert "-" not in (result.language or "") + (result.runner_up or "")


def test_drawings_are_not_dialogue() -> None:
    drawing = to_ass([Cue(1, 2, r"{\p1}m 0 0 l 100 0 100 100 0 100{\p0}"), Cue(3, 4, "Hello")]).encode()
    assert dialogue_text(drawing) == ["Hello"]


def lines(language: str, count: int, seed: int) -> list[str]:
    return [cue.text for cue in make_cues(language, count=count, seed=seed)]


@pytest.mark.parametrize(("first", "second"), [("en", "es"), ("en", "sv"), ("sv", "es")])
@pytest.mark.parametrize("layout", BILINGUAL_LAYOUTS)
def test_two_languages_are_mixed_in_every_layout(first: str, second: str, layout: str) -> None:
    a, b = lines(first, 200, seed=1), lines(second, 200, seed=2)
    texts = BILINGUAL_LAYOUTS[layout](a, b)
    result = detect_language(to_srt(with_texts(texts)).encode())
    assert (result.language, result.reason) == (None, DetectionReason.MIXED)


def test_one_foreign_phrase_does_not_make_a_file_mixed() -> None:
    texts = [" ".join(lines("en", 60, seed=1)), "Jag vet inte var nycklarna är, tyvärr."]
    assert detect_language(to_srt(with_texts(texts)).encode()).language == "en"


def test_short_second_language_ending_is_noticed() -> None:
    english = " ".join(lines("en", 60, seed=1))[:310].rsplit(" ", 1)[0]
    spanish = " ".join(lines("es", 60, seed=1))[:145].rsplit(" ", 1)[0]
    texts = [english[:100], english[100:200], english[200:], spanish[:70], spanish[70:]]
    assert detect_language(to_srt(with_texts(texts)).encode()).language is None


RUSSIAN = [
    "Где ты оставил ключи?",
    "Я положил их на кухонный стол.",
    "Мы должны уехать до начала бури.",
    "Он хочет вернуться домой.",
    "Поезд прибывает через двадцать минут.",
]


@pytest.mark.parametrize("damage", ["middle", "end"])
def test_one_damaged_byte_does_not_change_the_language(damage: str) -> None:
    content = to_srt(with_texts(RUSSIAN * 40)).encode()
    middle = content.index("Поезд".encode(), len(content) // 2)
    broken = content + b"\xff" if damage == "end" else content[:middle] + b"\x92" + content[middle:]
    assert detect_language(broken).language == "ru"


@pytest.mark.parametrize("unit", ["a-", "[", "(", "<", "<font ", "{", "♪", "# ", "A "])
def test_hostile_text_is_cleaned_quickly(unit: str) -> None:
    content = to_srt([Cue(1, 2, unit * (1_000_000 // len(unit)))]).encode()
    started = time.perf_counter()
    dialogue_text(content)
    assert time.perf_counter() - started < 3


def test_oversized_input_is_not_parsed() -> None:
    assert detect_language(b"a" * (MAX_BYTES + 1)).reason is DetectionReason.UNREADABLE


def test_no_dialogue_with_a_zero_minimum() -> None:
    content = to_srt(with_texts(["[MUSIC]"] * 5)).encode()
    assert detect_language(content, Thresholds(min_chars=0)).reason is DetectionReason.TOO_SHORT


def test_number_signs_lyrics_and_speakers() -> None:
    texts = [
        "We're #1 in the world",
        "♪ la la\nla la ♪",
        "# la la la",
        "ИВАН: Да",
        "ØYVIND: Nei",
        "Note: this",
    ]
    expected = ["We're #1 in the world", "Да", "Nei", "Note: this"]
    assert dialogue_text(to_srt(with_texts(texts)).encode()) == expected


def test_frame_based_subtitles_are_read() -> None:
    assert dialogue_text(b"{25}{50}Where are you?|Over here.\n{60}{90}Wait.\n") == [
        "Where are you?\nOver here.",
        "Wait.",
    ]


def test_a_few_bilingual_cues_do_not_make_a_long_file_mixed() -> None:
    english, spanish = lines("en", 600, seed=1), lines("es", 12, seed=2)
    texts = english[:588] + [f"{a}\n{b}" for a, b in zip(english[588:], spanish, strict=True)]
    assert detect_language(to_srt(with_texts(texts)).encode()).language == "en"


def test_unmatched_music_marker_only_removes_its_own_line() -> None:
    texts = ["♪ singing\nWait for me!", "♪ la la\nla la ♪\nStop!"]
    assert dialogue_text(to_srt(with_texts(texts)).encode()) == ["Wait for me!", "Stop!"]


def test_damaged_utf8_with_a_byte_order_mark_is_read() -> None:
    content = codecs.BOM_UTF8 + to_srt(with_texts(RUSSIAN * 40)).encode() + b"\xff"
    assert detect_language(content).language == "ru"


def test_single_line_files_are_compared_once(monkeypatch: pytest.MonkeyPatch) -> None:
    ranked: list[str] = []
    monkeypatch.setattr("submon.language._rank", lambda text: ranked.append(text) or _rank(text))
    detect_language(to_srt(make_cues("en", count=200, seed=1)).encode())
    assert len(ranked) == len(set(ranked))


def numbered(texts: list[str]) -> list[str]:
    return [f"{text} {n}" for n, text in enumerate(texts)]


def ranked_lines(monkeypatch: pytest.MonkeyPatch, texts: list[str]) -> set[str]:
    ranked: list[str] = []
    monkeypatch.setattr("submon.language._rank", lambda text: ranked.append(text) or _rank(text))
    detect_language(to_srt(with_texts(texts)).encode())
    return {line for text in ranked for line in text.split("\n")}


def test_sample_covers_start_middle_and_end(monkeypatch: pytest.MonkeyPatch) -> None:
    texts = numbered(lines("en", 1200, seed=1))
    sampled = ranked_lines(monkeypatch, texts)
    assert texts[0] in sampled
    assert texts[-1] in sampled
    assert all(sampled & set(texts[start : start + 120]) for start in range(0, 1200, 120))


def test_distinct_lines_read_from_a_long_file_fit_the_sample(monkeypatch: pytest.MonkeyPatch) -> None:
    texts = numbered(lines("en", 1200, seed=1))
    sampled = ranked_lines(monkeypatch, texts)
    assert sampled <= set(texts)
    assert SAMPLE_CHARS * 0.9 < sum(map(len, sampled)) <= SAMPLE_CHARS


def test_file_just_over_the_sample_size_is_read_once(monkeypatch: pytest.MonkeyPatch) -> None:
    texts = [f"{n:03} {'word ' * 23}end" for n in range(SAMPLE_CHARS // 122 + 2)]
    sampled = ranked_lines(monkeypatch, texts)
    assert {texts[0], texts[-1]} <= sampled <= set(texts)
    assert sum(map(len, sampled)) <= SAMPLE_CHARS


def test_long_cues_are_not_cut(monkeypatch: pytest.MonkeyPatch) -> None:
    texts = numbered([" ".join(lines("en", 60, seed=n)) for n in range(30)])
    assert ranked_lines(monkeypatch, texts) <= set(texts)
    ending = [*numbered(lines("en", 400, seed=1)), " ".join(lines("en", 600, seed=2))]
    assert ending[-1] in ranked_lines(monkeypatch, ending)


def test_sample_can_be_turned_off() -> None:
    content = srt("en", 1200)
    whole = detect_language(content, sample=False)
    sampled = detect_language(content)
    assert whole.language == sampled.language == "en"
    assert whole.chars == sampled.chars > SAMPLE_CHARS


@pytest.mark.parametrize("position", ["start", "middle", "end"])
@pytest.mark.parametrize(("first", "second"), [("en", "es"), ("sv", "en")])
def test_block_of_second_language_is_mixed(first: str, second: str, position: str) -> None:
    main, block = lines(first, 900, seed=1), lines(second, 300, seed=2)
    at = {"start": 0, "middle": 450, "end": 900}[position]
    content = to_srt(with_texts(main[:at] + block + main[at:])).encode()
    assert detect_language(content).reason is DetectionReason.MIXED


@pytest.mark.parametrize("layout", BILINGUAL_LAYOUTS)
def test_two_languages_are_mixed_in_every_layout_of_a_long_file(layout: str) -> None:
    a, b = lines("en", 600, seed=1), lines("sv", 600, seed=2)
    content = to_srt(with_texts(BILINGUAL_LAYOUTS[layout](a, b))).encode()
    assert detect_language(content).reason is DetectionReason.MIXED


CROATIAN = [
    "Gdje si ostavio ključeve?",
    "Stavio sam ih na kuhinjski stol.",
    "Moramo otići prije nego što počne oluja.",
    "Htio bih se vratiti kući sljedeći tjedan.",
    "Vlak stiže za dvadeset minuta.",
]


def in_turns(rankings: list[Ranking], monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Ranking] = {}
    monkeypatch.setattr(
        "submon.language._rank", lambda text: seen.setdefault(text, rankings[len(seen) % len(rankings)])
    )


def test_close_languages_are_not_chosen_between() -> None:
    result = detect_language(to_srt(with_texts(CROATIAN * 40)).encode())
    assert (result.language, result.reason) == (None, DetectionReason.CLOSE_LANGUAGES)
    assert result.runner_up in {"hr", "bs", "sr"}


@pytest.mark.parametrize("group", CLOSE_LANGUAGES, ids=lambda group: "+".join(sorted(group)))
def test_close_languages_are_judged_as_one(group: frozenset[str], monkeypatch: pytest.MonkeyPatch) -> None:
    first, second, *_ = sorted(group)
    in_turns([[(first, 0.95), ("en", 0.05)], [(second, 0.5), (first, 0.45), ("en", 0.05)]], monkeypatch)
    result = detect_language(srt("en", 200))
    assert (result.language, result.reason) == (None, DetectionReason.CLOSE_LANGUAGES)
    assert result.confidence == pytest.approx(0.95)
    assert result.runner_up in group


def test_unsure_about_the_whole_group_is_low_confidence(monkeypatch: pytest.MonkeyPatch) -> None:
    in_turns([[("hr", 0.4), ("bs", 0.3), ("sl", 0.3)]], monkeypatch)
    assert detect_language(srt("en", 200)).reason is DetectionReason.LOW_CONFIDENCE


@pytest.mark.parametrize("layout", BILINGUAL_LAYOUTS)
def test_close_language_with_another_language_is_mixed(layout: str) -> None:
    texts = BILINGUAL_LAYOUTS[layout](CROATIAN * 40, lines("en", 200, seed=1))
    assert detect_language(to_srt(with_texts(texts)).encode()).reason is DetectionReason.MIXED


JAPANESE = [
    "鍵をどこに置いたの？",
    "台所のテーブルの上に置きました。",
    "嵐が来る前に出発しなければならない。",
]
CHINESE = ["你把钥匙放在哪里了？", "我把它们放在厨房的桌子上。", "我们必须在暴风雨来临之前离开。"]


@pytest.mark.parametrize(("language", "texts"), [("ja", JAPANESE), ("zh", CHINESE)])
def test_dense_scripts_need_fewer_characters(language: str, texts: list[str]) -> None:
    result = detect_language(to_srt(with_texts(texts * 3)).encode())
    assert result.chars < Thresholds().min_chars
    assert result.language == language
    assert detect_language(to_srt(with_texts(texts)).encode()).reason is DetectionReason.TOO_SHORT


def test_short_chinese_with_english_is_too_short() -> None:
    english = "Where did you leave the keys?"
    result = detect_language(to_srt(with_texts([*CHINESE * 3, english])).encode())
    assert Thresholds().min_chars_dense < result.chars < Thresholds().min_chars
    assert result.reason is DetectionReason.TOO_SHORT


@pytest.mark.parametrize(
    "texts",
    [
        CHINESE * 2 + JAPANESE * 2,
        JAPANESE * 2 + CHINESE * 2,
        BILINGUAL_LAYOUTS["alternating"](CHINESE * 2, JAPANESE * 2),
        [f"{a}\n{b}" for a, b in zip(CHINESE * 2, JAPANESE * 2, strict=True)],
    ],
    ids=["chinese_first", "japanese_first", "alternating", "stacked"],
)
def test_short_chinese_with_japanese_is_too_short(texts: list[str]) -> None:
    result = detect_language(to_srt(with_texts(texts)).encode())
    assert Thresholds().min_chars_dense < result.chars < Thresholds().min_chars
    assert result.reason is DetectionReason.TOO_SHORT


@pytest.mark.parametrize("chinese_first", [True, False])
def test_dots_do_not_make_chinese_lines_japanese(chinese_first: bool) -> None:
    chinese = [f"{text}・・・" for text in CHINESE * 2]
    texts = chinese + JAPANESE * 2 if chinese_first else JAPANESE * 2 + chinese
    result = detect_language(to_srt(with_texts(texts)).encode())
    assert Thresholds().min_chars_dense < result.chars < Thresholds().min_chars
    assert result.reason is DetectionReason.TOO_SHORT


def test_short_chinese_with_a_dotted_name_is_chinese() -> None:
    result = detect_language(to_srt(with_texts([*CHINESE * 3, "唐纳德・特朗普来了。"])).encode())
    assert Thresholds().min_chars_dense < result.chars < Thresholds().min_chars
    assert result.language == "zh"


@pytest.mark.parametrize("pattern", [_KANA, _DENSE], ids=["kana", "dense"])
def test_scripts_are_counted_by_letters_only(pattern: re.Pattern[str]) -> None:
    matched = [character for character in map(chr, range(0x3000, 0xA000)) if pattern.match(character)]
    assert [character for character in matched if not character.isalpha()] == []


def test_text_without_letters_is_too_short() -> None:
    assert detect_language(to_srt(with_texts(["1984"] * 30)).encode()).reason is DetectionReason.TOO_SHORT


def rank_by_letter(text: str) -> Ranking:
    lines = text.split("\n")
    share = sum(line.startswith("a") for line in lines) / len(lines)
    return sorted([("en", share), ("sv", 1 - share)], key=lambda item: -item[1])


def test_sample_keeps_the_turns_of_the_file(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("submon.language._rank", rank_by_letter)
    # Runs of 15 cues that all start on an even one: counting within the sample would swap every other run.
    size = SAMPLE_CHARS // SAMPLE_RUNS // 15
    turns = ["a" * size, "b" * size] * 578
    assert detect_language(to_srt(with_texts(turns[:-1])).encode()).reason is DetectionReason.MIXED


@pytest.mark.parametrize("middle", [["www.example.com", "b" * 40], ["[DOOR SLAMS]"]])
def test_a_cue_without_dialogue_does_not_hide_turns(
    middle: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("submon.language._rank", rank_by_letter)
    turns = ["a" * 40, "b" * 40] * 60
    assert (
        detect_language(to_srt(with_texts(turns + middle + turns)).encode()).reason is DetectionReason.MIXED
    )
