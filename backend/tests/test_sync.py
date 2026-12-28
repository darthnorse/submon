import re
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from statistics import median
from typing import Any

import pysubs2
import pytest

from gen.files import snapshot_folder
from gen.media import AudioSpec, SubSpec, make_media
from gen.subtitles import Cue, make_cues, to_ass, to_srt, translate_cues
from gen.timing import cut, scale, shift, start_errors
from submon.media import extract_text, probe
from submon.process import Cancelled
from submon.sync import service
from submon.sync.evidence import speech_mask
from submon.sync.service import Reference, ReferenceKind, SyncResult, Verdict, check_sync, time_limit

TRUTH = make_cues("en", count=400, seed=1, start=60)
REFERENCE = translate_cues(TRUTH, "sv", seed=2)


def check(
    folder: Path, name: str, content: bytes, reference: list[Cue] = REFERENCE, **options: Any
) -> SyncResult:
    subtitle, other = folder / name, folder / "film.sv.srt"
    subtitle.write_bytes(content)
    other.write_text(to_srt(reference))
    return check_sync(subtitle, Reference(other, ReferenceKind.SUBTITLE), **{"timeout": 60} | options)


def sync(folder: Path, cues: list[Cue], reference: list[Cue] = REFERENCE, **options: Any) -> SyncResult:
    return check(folder, "film.en.srt", to_srt(cues).encode(), reference, **options)


def errors(result: SyncResult) -> list[float]:
    assert result.content is not None
    return start_errors(result.content, TRUTH)


@pytest.mark.parametrize("seconds", [-45, -10, 2, 10, 45])
def test_corrects_constant_offset(tmp_path: Path, seconds: float) -> None:
    result = sync(tmp_path, shift(TRUTH, seconds))
    assert result.verdict is Verdict.CORRECTED
    assert median(errors(result)) <= 0.2
    assert result.offset == pytest.approx(-seconds, abs=0.2)


@pytest.mark.parametrize("factor", [25 / 23.976, 23.976 / 25])
def test_corrects_framerate_drift(tmp_path: Path, factor: float) -> None:
    result = sync(tmp_path, scale(TRUTH, factor))
    assert result.verdict is Verdict.CORRECTED
    assert median(errors(result)) <= 0.2
    assert result.scale == pytest.approx(1 / factor, abs=0.001)


@pytest.mark.parametrize("line", [133, 200, 370])
@pytest.mark.parametrize("seconds", [8, -1.5])
def test_lines_that_want_two_shifts_are_not_confirmed(tmp_path: Path, line: int, seconds: float) -> None:
    result = sync(tmp_path, cut(TRUTH, TRUTH[line].start, seconds))
    assert (result.verdict, result.content) == (Verdict.REFUSED, None)


def test_a_late_cut_comes_with_a_suggestion(tmp_path: Path) -> None:
    result = sync(tmp_path, cut(shift(TRUTH, 5), TRUTH[370].start + 5, 8))
    assert (result.verdict, result.content, result.offset) == (Verdict.REFUSED, None, None)
    assert result.suggestion is not None
    assert result.suggestion.offset == pytest.approx(-5, abs=0.2)
    assert result.suggestion.scale == 1
    assert median(start_errors(result.suggestion.content, TRUTH)[:370]) <= 0.2


def test_nothing_is_suggested_when_most_lines_fit_already(tmp_path: Path) -> None:
    result = sync(tmp_path, cut(TRUTH, TRUTH[370].start, 8))
    assert (result.verdict, result.suggestion) == (Verdict.REFUSED, None)
    assert "part of the lines" in result.reason


def test_a_text_that_covers_only_the_opening_confirms_nothing(tmp_path: Path) -> None:
    result = sync(tmp_path, shift(TRUTH, 5), REFERENCE[:150])
    assert (result.verdict, result.content) == (Verdict.REFUSED, None)


def test_a_slow_share_has_time_for_a_large_film() -> None:
    assert time_limit(60_000_000_000) > 60_000 / 100 * 2


def test_leaves_synced_subtitle_alone(tmp_path: Path) -> None:
    result = sync(tmp_path, TRUTH)
    assert (result.verdict, result.content) == (Verdict.ALREADY_SYNCED, None)


def test_refuses_wrong_episode(tmp_path: Path) -> None:
    result = sync(tmp_path, make_cues("en", count=400, seed=9, start=60))
    assert (result.verdict, result.content, result.suggestion) == (Verdict.REFUSED, None, None)
    assert result.confidence is not None


@pytest.mark.parametrize("sparse", ["subtitle", "reference"])
def test_refuses_sparse_input(tmp_path: Path, sparse: str) -> None:
    cues, reference = (TRUTH[:10], REFERENCE) if sparse == "subtitle" else (TRUTH, REFERENCE[:10])
    result = sync(tmp_path, cues, reference)
    assert result.verdict is Verdict.REFUSED
    assert "too few cues" in result.reason


def test_keeps_ass_styling(tmp_path: Path) -> None:
    result = check(tmp_path, "film.en.ass", to_ass(shift(TRUTH, 10)).encode())
    assert result.content is not None
    corrected = pysubs2.SSAFile.from_string(result.content.decode())
    assert corrected.format == "ass"
    assert "Dialogue Main" in corrected.styles
    assert {event.style for event in corrected} == {"Dialogue Main"}
    assert [event.text for event in corrected] == [f"{{\\i1}}{cue.text}{{\\i0}}" for cue in TRUTH]


def test_inputs_and_their_folder_are_untouched(tmp_path: Path) -> None:
    sync(tmp_path, shift(TRUTH, 10))
    subtitle, reference = tmp_path / "film.en.srt", tmp_path / "film.sv.srt"
    before = snapshot_folder(tmp_path)
    check_sync(subtitle, Reference(reference, ReferenceKind.SUBTITLE), timeout=60)
    assert snapshot_folder(tmp_path) == before


def test_engine_timeout_is_a_refusal(tmp_path: Path) -> None:
    result = sync(tmp_path, shift(TRUTH, 10), timeout=0.001)
    assert (result.verdict, result.content) == (Verdict.REFUSED, None)
    assert "timed out" in result.reason


class Clock:
    """Each look at it takes a second."""

    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        self.now += 1
        return self.now


def test_the_time_can_run_out_while_it_compares(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service, "time", Clock())
    result = sync(tmp_path, shift(TRUTH, 10), timeout=12)
    assert (result.verdict, result.content) == (Verdict.REFUSED, None)
    assert "timed out" in result.reason


def test_it_can_be_cancelled_while_it_compares(tmp_path: Path) -> None:
    class Later(threading.Event):
        looks = 0

        def is_set(self) -> bool:
            self.looks += 1
            return self.looks > 12

    cancel = Later()
    with pytest.raises(Cancelled):
        sync(tmp_path, shift(TRUTH, 10), cancel=cancel)
    assert cancel.looks == 13


def test_a_mark_over_the_whole_film_moves_with_it(tmp_path: Path) -> None:
    result = sync(tmp_path, [Cue(0, 9000, "mark"), *shift(TRUTH, -10)])
    assert (result.verdict, result.offset) == (Verdict.CORRECTED, pytest.approx(10, abs=0.2))
    assert result.content is not None
    assert result.content.startswith(b"1\n00:00:10,")


def test_a_mark_in_the_text_of_the_video_does_no_harm(tmp_path: Path) -> None:
    result = sync(tmp_path, shift(TRUTH, 10), [Cue(0, 9000, "mark"), *REFERENCE])
    assert result.verdict is Verdict.CORRECTED


def test_unreadable_subtitle_is_refused(tmp_path: Path) -> None:
    assert check(tmp_path, "film.en.srt", b"\x00" * 500).verdict is Verdict.REFUSED


@pytest.mark.parametrize(
    "stamp",
    [
        "99999999:00:00,000 --> 99999999:00:02,000",
        f"{'9' * 400}:00:00,000 --> 00:00:02,000",
        f"{'9' * 5000}:00:00,000 --> 00:00:02,000",
        "99:00:00,000 --> 00:00:02,000",
    ],
)
def test_impossible_timestamps_are_refused(tmp_path: Path, stamp: str) -> None:
    result = check(tmp_path, "film.en.srt", f"1\n{stamp}\nHello\n\n".encode() * 30)
    assert result.verdict is Verdict.REFUSED
    assert "impossible timestamps" in result.reason


def test_windows_1252_subtitle_keeps_its_letters(tmp_path: Path) -> None:
    swedish, reference = tmp_path / "film.sv.srt", tmp_path / "film.en.srt"
    swedish.write_bytes(to_srt(shift(REFERENCE, 10)).encode("cp1252"))
    reference.write_text(to_srt(TRUTH))
    result = check_sync(swedish, Reference(reference, ReferenceKind.SUBTITLE), timeout=60)
    assert result.content is not None
    corrected = pysubs2.SSAFile.from_string(result.content.decode())
    assert [event.plaintext for event in corrected] == [cue.text for cue in REFERENCE]


def without_times(text: str) -> str:
    return re.sub(r"\d+:\d\d:\d\d[.,]\d+", "TIME", text)


def test_only_timestamps_change_in_srt(tmp_path: Path) -> None:
    cues = [replace(cue, text=f'<font color="#ff0000">{cue.text}</font>') for cue in shift(TRUTH, 10)]
    original = to_srt(cues).replace("\n", "\r\n")
    result = check(tmp_path, "film.en.srt", original.encode())
    assert result.content is not None
    assert without_times(result.content.decode()) == without_times(original)


def test_only_timestamps_change_in_vtt(tmp_path: Path) -> None:
    body = to_srt(shift(TRUTH, 10)).replace(",", ".")
    body = re.sub(r"(--> \S+)", r"\1 line:80% align:left", body)
    original = f"WEBVTT\n\nSTYLE\n::cue {{ color: red }}\n\nNOTE keep me\n\n{body}"
    result = check(tmp_path, "film.en.vtt", original.encode())
    assert result.content is not None
    assert without_times(result.content.decode()) == without_times(original)


def test_long_cues_keep_their_length(tmp_path: Path) -> None:
    cues = shift(TRUTH, 10)
    cues[-1] = replace(cues[-1], end=cues[-1].start + 25)
    result = check(tmp_path, "film.en.srt", to_srt(cues).encode())
    assert result.content is not None
    last = pysubs2.SSAFile.from_string(result.content.decode())[-1]
    assert last.duration == pytest.approx(25_000, abs=50)


def test_credit_line_pushed_before_the_start_is_kept_at_zero(tmp_path: Path) -> None:
    cues = [Cue(1, 4, "Subtitles by someone"), *shift(TRUTH, 10)]
    result = check(tmp_path, "film.en.srt", to_srt(cues).encode())
    assert result.content is not None
    events = pysubs2.SSAFile.from_string(result.content.decode())
    assert (len(events), events[0].start, events[0].text) == (401, 0, "Subtitles by someone")
    assert events[1].start / 1000 == pytest.approx(TRUTH[0].start, abs=0.2)


def test_word_timings_inside_vtt_cues_move_too(tmp_path: Path) -> None:
    def vtt(cues: list[Cue]) -> str:
        blocks = [
            re.sub(r"(--> (\S+)\n)", r"\1<\2>", block.replace(",", ".", 2))
            for block in to_srt(cues).split("\n\n")
        ]
        return "WEBVTT\n\n" + "\n\n".join(blocks)

    result = check(tmp_path, "film.en.vtt", vtt(shift(TRUTH, 10)).encode())
    assert result.content is not None
    ends = re.findall(r"--> (\S+)\n<(\S+)>", result.content.decode())
    assert len(ends) == len(TRUTH)
    assert all(end == word for end, word in ends)


def test_spaces_around_ass_timestamps_are_kept(tmp_path: Path) -> None:
    original = re.sub(r"(Dialogue: 0),([^,]+),([^,]+),", r"\1, \2 ,\t\3 ,", to_ass(shift(TRUTH, 10)))
    result = check(tmp_path, "film.en.ass", original.encode())
    assert result.content is not None
    assert without_times(result.content.decode()) == without_times(original)


def test_empty_cues_are_not_evidence(tmp_path: Path) -> None:
    cues = [*TRUTH[:12], *(replace(cue, end=cue.start) for cue in TRUTH[12:40])]
    result = sync(tmp_path, cues)
    assert result.verdict is Verdict.REFUSED
    assert "too few cues" in result.reason


def test_only_the_cue_itself_is_retimed_in_vtt(tmp_path: Path) -> None:
    keep = f"<{'9' * 5000}:00:00.000>\n\nNOTE see <00:01:00.000>\n\n<00:02:00.000>\n"
    body = to_srt(shift(TRUTH, 10)).replace(",", ".")
    original = "WEBVTT\n\n" + body.replace(f"{TRUTH[0].text}\n\n2\n", f"{TRUTH[0].text}{keep}", 1)
    result = check(tmp_path, "film.en.vtt", original.encode())
    assert result.content is not None
    assert keep in result.content.decode()


def damage(content: bytes) -> bytes:
    damaged = content.replace("ä".encode(), b"\xe4", 1)
    assert damaged != content
    return damaged


def test_damaged_text_is_refused_rather_than_changed(tmp_path: Path) -> None:
    late = to_srt(shift(TRUTH, 10)).replace("e", "ä").encode()
    result = check(tmp_path, "late.srt", damage(late))
    assert (result.verdict, result.content) == (Verdict.REFUSED, None)
    assert "damaged" in result.reason


def test_damaged_text_in_the_reference_does_no_harm(tmp_path: Path) -> None:
    subtitle, reference = tmp_path / "late.srt", tmp_path / "damaged.srt"
    subtitle.write_text(to_srt(shift(TRUTH, 10)))
    reference.write_bytes(damage(to_srt(REFERENCE).encode()))
    assert (
        check_sync(subtitle, Reference(reference, ReferenceKind.SUBTITLE), timeout=60).verdict
        is Verdict.CORRECTED
    )


@pytest.mark.parametrize(("kind", "write"), [("srt", to_srt), ("ass", to_ass)])
def test_embedded_track_in_another_language_is_a_reference(
    tmp_path: Path, kind: str, write: Callable[[list[Cue]], str]
) -> None:
    track = SubSpec(write(REFERENCE), kind, "swe")
    video = make_media(
        tmp_path / "film.mkv", duration=REFERENCE[-1].end + 5, audio=[AudioSpec("eng")], subtitles=[track]
    )
    extracted = extract_text(video, probe(video).subtitles[0], tmp_path)
    subtitle = tmp_path / "late.srt"
    subtitle.write_text(to_srt(shift(TRUTH, 10)))
    result = check_sync(subtitle, Reference(extracted, ReferenceKind.SUBTITLE), timeout=60)
    assert result.verdict is Verdict.CORRECTED
    assert result.offset == pytest.approx(-10, abs=0.05)


def test_many_overlapping_cues_are_quick() -> None:
    started = time.perf_counter()
    mask = speech_mask([(1.0, 2.0), (5.0, 4.0)] + [(3.0, 86_000.0)] * 250_000)
    assert time.perf_counter() - started < 3
    assert [bool(mask[n]) for n in (50, 150, 250, 350)] == [False, True, False, True]


@pytest.mark.parametrize("sparse", ["subtitle", "reference"])
def test_a_line_drawn_several_times_is_one(tmp_path: Path, sparse: str) -> None:
    few = TRUTH[::20] * 5
    result = sync(tmp_path, few) if sparse == "subtitle" else sync(tmp_path, TRUTH, few)
    assert result.verdict is Verdict.REFUSED
    assert "too few cues" in result.reason
