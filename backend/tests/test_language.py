import random
from itertools import chain

import pytest

from gen.subtitles import Cue, make_cues, to_ass, to_srt
from submon.language import Reason, decode, detect_language, dialogue_text


def srt(language: str, count: int, seed: int = 1) -> bytes:
    return to_srt(make_cues(language, count=count, seed=seed)).encode()


def with_texts(texts: list[str]) -> list[Cue]:
    return [Cue(n * 3 + 1, n * 3 + 3, text) for n, text in enumerate(texts)]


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


@pytest.mark.parametrize("content", [b"", b"   \n", random.Random(1).randbytes(4000), b"\x00" * 500])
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
