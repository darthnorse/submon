import hashlib
import re
from dataclasses import replace
from pathlib import Path
from statistics import median

import pysubs2
import pytest

from gen.subtitles import Cue, make_cues, to_ass, to_srt, translate_cues
from gen.timing import cut, scale, shift
from submon.sync.service import Reference, ReferenceKind, SyncResult, Verdict, check_sync

TRUTH = make_cues("en", count=400, seed=1, start=60)
REFERENCE = translate_cues(TRUTH, "sv", seed=2)


def sync(folder: Path, cues: list[Cue], reference: list[Cue] = REFERENCE, **options: float) -> SyncResult:
    subtitle, other = folder / "film.en.srt", folder / "film.sv.srt"
    subtitle.write_text(to_srt(cues))
    other.write_text(to_srt(reference))
    return check_sync(subtitle, Reference(other, ReferenceKind.SUBTITLE), **options)


def errors(content: bytes | None, truth: list[Cue] = TRUTH) -> list[float]:
    assert content is not None
    starts = [event.start / 1000 for event in pysubs2.SSAFile.from_string(content.decode())]
    return [abs(start - cue.start) for start, cue in zip(starts, truth, strict=True)]


@pytest.mark.parametrize("seconds", [-45, -10, 2, 10, 45])
def test_corrects_constant_offset(tmp_path: Path, seconds: float) -> None:
    result = sync(tmp_path, shift(TRUTH, seconds))
    assert result.verdict is Verdict.CORRECTED
    assert median(errors(result.content)) <= 0.2
    assert result.offset == pytest.approx(-seconds, abs=0.2)


@pytest.mark.parametrize("factor", [25 / 23.976, 23.976 / 25])
def test_corrects_framerate_drift(tmp_path: Path, factor: float) -> None:
    result = sync(tmp_path, scale(TRUTH, factor))
    assert result.verdict is Verdict.CORRECTED
    assert median(errors(result.content)) <= 0.2
    assert result.scale == pytest.approx(1 / factor, abs=0.001)


def test_corrects_mid_file_cut(tmp_path: Path) -> None:
    result = sync(tmp_path, cut(TRUTH, TRUTH[200].start, 8))
    assert result.verdict is Verdict.CORRECTED
    assert result.split is True
    found = errors(result.content)
    assert median(found[:200]) <= 0.5
    assert median(found[200:]) <= 0.5


def test_leaves_synced_subtitle_alone(tmp_path: Path) -> None:
    result = sync(tmp_path, TRUTH)
    assert (result.verdict, result.content) == (Verdict.ALREADY_SYNCED, None)


def test_refuses_wrong_episode(tmp_path: Path) -> None:
    result = sync(tmp_path, make_cues("en", count=400, seed=9, start=60))
    assert (result.verdict, result.content) == (Verdict.REFUSED, None)
    assert result.confidence is not None


@pytest.mark.parametrize("sparse", ["subtitle", "reference"])
def test_refuses_sparse_input(tmp_path: Path, sparse: str) -> None:
    cues, reference = (TRUTH[:10], REFERENCE) if sparse == "subtitle" else (TRUTH, REFERENCE[:10])
    result = sync(tmp_path, cues, reference)
    assert result.verdict is Verdict.REFUSED
    assert "too few cues" in result.reason


def test_keeps_ass_styling(tmp_path: Path) -> None:
    subtitle, reference = tmp_path / "film.en.ass", tmp_path / "film.sv.srt"
    subtitle.write_text(to_ass(shift(TRUTH, 10)))
    reference.write_text(to_srt(REFERENCE))
    result = check_sync(subtitle, Reference(reference, ReferenceKind.SUBTITLE))
    assert result.content is not None
    corrected = pysubs2.SSAFile.from_string(result.content.decode())
    assert corrected.format == "ass"
    assert "Dialogue Main" in corrected.styles
    assert {event.style for event in corrected} == {"Dialogue Main"}
    assert [event.text for event in corrected] == [f"{{\\i1}}{cue.text}{{\\i0}}" for cue in TRUTH]


def test_inputs_and_their_folder_are_untouched(tmp_path: Path) -> None:
    def state() -> dict[str, tuple[str, int]]:
        return {
            file.name: (hashlib.sha256(file.read_bytes()).hexdigest(), file.stat().st_mtime_ns)
            for file in tmp_path.iterdir()
        }

    sync(tmp_path, shift(TRUTH, 10))
    subtitle, reference = tmp_path / "film.en.srt", tmp_path / "film.sv.srt"
    before = state()
    check_sync(subtitle, Reference(reference, ReferenceKind.SUBTITLE))
    assert state() == before


def test_engine_timeout_is_a_refusal(tmp_path: Path) -> None:
    result = sync(tmp_path, shift(TRUTH, 10), timeout=0.001)
    assert (result.verdict, result.content) == (Verdict.REFUSED, None)
    assert "timed out" in result.reason


def test_unreadable_subtitle_is_refused(tmp_path: Path) -> None:
    subtitle, reference = tmp_path / "film.en.srt", tmp_path / "film.sv.srt"
    subtitle.write_bytes(b"\x00" * 500)
    reference.write_text(to_srt(REFERENCE))
    result = check_sync(subtitle, Reference(reference, ReferenceKind.SUBTITLE))
    assert result.verdict is Verdict.REFUSED


@pytest.mark.parametrize(
    "stamp", ["99999999:00:00,000 --> 99999999:00:02,000", "00:00:05,000 --> 00:00:05,000"]
)
def test_impossible_timestamps_are_refused(tmp_path: Path, stamp: str) -> None:
    result = check(tmp_path, "film.en.srt", f"1\n{stamp}\nHello\n\n".encode() * 30)
    assert result.verdict is Verdict.REFUSED
    assert "impossible timestamps" in result.reason


def test_windows_1252_subtitle_keeps_its_letters(tmp_path: Path) -> None:
    swedish, reference = tmp_path / "film.sv.srt", tmp_path / "film.en.srt"
    swedish.write_bytes(to_srt(shift(REFERENCE, 10)).encode("cp1252"))
    reference.write_text(to_srt(TRUTH))
    result = check_sync(swedish, Reference(reference, ReferenceKind.SUBTITLE))
    assert result.content is not None
    corrected = pysubs2.SSAFile.from_string(result.content.decode())
    assert [event.plaintext for event in corrected] == [cue.text for cue in REFERENCE]


def without_times(text: str) -> str:
    return re.sub(r"\d+:\d\d:\d\d[.,]\d+", "TIME", text)


def check(folder: Path, name: str, content: bytes) -> SyncResult:
    subtitle, reference = folder / name, folder / "film.sv.srt"
    subtitle.write_bytes(content)
    reference.write_text(to_srt(REFERENCE))
    return check_sync(subtitle, Reference(reference, ReferenceKind.SUBTITLE))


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
