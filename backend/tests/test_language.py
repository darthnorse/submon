import codecs
import random
import time
from itertools import chain

import pytest

from gen.subtitles import BILINGUAL_LAYOUTS, Cue, make_cues, to_ass, to_srt, with_texts
from submon.language import MAX_BYTES, Reason, Thresholds, _rank, decode, detect_language, dialogue_text


def srt(language: str, count: int, seed: int = 1) -> bytes:
    return to_srt(make_cues(language, count=count, seed=seed)).encode()


@pytest.mark.parametrize("language", ["en", "es", "sv"])
def test_detects_owner_languages(language: str) -> None:
    result = detect_language(srt(language, 200))
    assert result.language == language
    assert result.reason is Reason.DETECTED
    assert result.confidence is not None
    assert result.runner_up != language


def test_short_and_forced_samples_are_unknown() -> None:
    result = detect_language(srt("es", 3))
    assert result.language is None
    assert result.reason is Reason.TOO_SHORT


def test_second_language_later_in_the_file_is_mixed() -> None:
    english = make_cues("en", count=100, seed=1)
    spanish = make_cues("es", count=100, seed=2, start=english[-1].end + 1)
    result = detect_language(to_srt(english + spanish).encode())
    assert (result.language, result.reason) == (None, Reason.MIXED)


def test_alternating_languages_are_mixed() -> None:
    pairs = zip(make_cues("en", count=100, seed=1), make_cues("es", count=100, seed=1), strict=True)
    cues = with_texts([cue.text for cue in chain.from_iterable(pairs)])
    result = detect_language(to_srt(cues).encode())
    assert (result.language, result.reason) == (None, Reason.MIXED)


def test_two_languages_in_each_cue_are_mixed() -> None:
    pairs = zip(make_cues("en", count=100, seed=1), make_cues("sv", count=100, seed=1), strict=True)
    cues = with_texts([f"{a.text}\n{b.text}" for a, b in pairs])
    result = detect_language(to_srt(cues).encode())
    assert (result.language, result.reason) == (None, Reason.MIXED)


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
    assert (result.language, result.reason) == (None, Reason.UNREADABLE)


def test_only_sound_descriptions_is_too_short() -> None:
    content = to_srt(with_texts(["[MUSIC]", "(wind howling)"] * 50)).encode()
    assert detect_language(content).reason is Reason.TOO_SHORT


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
    assert (result.language, result.reason) == (None, Reason.MIXED)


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


@pytest.mark.parametrize("unit", ["a-", "[", "(", "<", "{", "♪", "# ", "A "])
def test_hostile_text_is_cleaned_quickly(unit: str) -> None:
    content = to_srt([Cue(1, 2, unit * (200_000 // len(unit)))]).encode()
    started = time.perf_counter()
    dialogue_text(content)
    assert time.perf_counter() - started < 1


def test_oversized_input_is_not_parsed() -> None:
    assert detect_language(b"a" * (MAX_BYTES + 1)).reason is Reason.UNREADABLE


def test_no_dialogue_with_a_zero_minimum() -> None:
    content = to_srt(with_texts(["[MUSIC]"] * 5)).encode()
    assert detect_language(content, Thresholds(min_chars=0)).reason is Reason.TOO_SHORT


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
