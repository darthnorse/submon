"""The lines inside a video around a clip are those of the whole text, without reading all of the video."""

import re
import subprocess
import threading
from pathlib import Path
from typing import Any

import pytest

from gen.media import AudioSpec, SubSpec, make_media
from gen.subtitles import Cue, make_pgs, to_ass, to_srt, to_vtt
from submon.language import Line, shown_lines
from submon.media import MediaError, extract_text, probe
from submon.process import Cancelled
from submon.watch import lines as lines_module
from submon.watch.lines import lines_near

LENGTH = 180
AT, SECONDS = 100.0, 20.0
CUES = [
    Cue(2.5, 4, "At the beginning."),
    Cue(74, 76, "It is over."),
    Cue(80.25, 101.5, "It began long before."),
    Cue(103.125, 105, "In the middle."),
    Cue(119.5, 123, "It goes on after."),
    Cue(140, 142, "Later."),
]
NEAR = ["It began long before.", "In the middle.", "It goes on after."]


def film(path: Path, *texts: tuple[str, str | bytes], begins: float = 0, length: int = LENGTH) -> Path:
    subtitles = [SubSpec(content, ending, None) for ending, content in texts]
    return make_media(path, duration=length, audio=[AudioSpec(None)], subtitles=subtitles, begins=begins)


def near(
    video: Path, start: float = AT, seconds: float = SECONDS, timeout: float = 30
) -> dict[int, list[Line]]:
    return lines_near(video, probe(video), start, seconds, timeout=timeout, cancel=threading.Event())


def whole(video: Path, folder: Path, start: float = AT, seconds: float = SECONDS) -> dict[int, list[Line]]:
    folder.mkdir()
    return {
        track.index: [
            line
            for line in shown_lines(extract_text(video, track, folder).read_bytes())
            if line.start < start + seconds and line.end > start
        ]
        for track in probe(video).subtitles
    }


def assert_same(found: dict[int, list[Line]], expected: dict[int, list[Line]]) -> None:
    assert found.keys() == expected.keys()
    for track, lines in found.items():
        assert [line.text for line in lines] == [line.text for line in expected[track]]
        for line, other in zip(lines, expected[track], strict=True):
            assert (line.start, line.end) == pytest.approx((other.start, other.end), abs=0.02)


@pytest.mark.parametrize("begins", [0, 3])
@pytest.mark.parametrize("name", ["film.mkv", "film.mp4"])
def test_they_are_those_of_the_whole_text(tmp_path: Path, name: str, begins: float) -> None:
    texts = [("srt", to_srt(CUES)), ("ass", to_ass(CUES)), ("vtt", to_vtt(CUES))]
    video = film(tmp_path / name, *texts, begins=begins)
    found = near(video)
    assert [[line.text for line in lines] for lines in found.values()] == [NEAR] * 3
    assert found[2][1].start == pytest.approx(103.125, abs=0.02)
    assert_same(found, whole(video, tmp_path / "whole"))
    assert_same(near(video, 0), whole(video, tmp_path / "first", 0))


def test_lines_that_come_late_in_the_file(tmp_path: Path) -> None:
    shifted = [Cue(cue.start + 2, cue.end + 2, cue.text) for cue in CUES]
    video, late = film(tmp_path / "film.mkv", ("srt", to_srt(shifted))), tmp_path / "late.mkv"
    # The filter puts the times right again, but by then the lines are 8 to 14 s behind the pictures. From one
    # input, as FFmpeg reads several side by side and then each file is another.
    command = ["ffmpeg", "-v", "error", "-i", video, "-map", "0", "-c", "copy"]
    command += ["-bsf:s", "setts=ts=TS-2/TB", late]
    subprocess.run([str(part) for part in command], check=True, capture_output=True, timeout=300)
    assert [line.text for line in near(late)[2]] == NEAR


def test_a_track_in_another_encoding_leaves_the_others(tmp_path: Path) -> None:
    old = to_srt([*CUES[:3], Cue(103.125, 105, "Déjà vu à la fenêtre."), *CUES[4:]]).encode("latin-1")
    video = film(tmp_path / "film.mkv", ("srt", old), ("srt", to_srt(CUES)))
    found = near(video)
    assert [line.text for line in found[3]] == NEAR
    # Its encoding is a guess, and so few lines give little to go by.
    assert [line.text for line in found[2] if line.text.isascii()] == [NEAR[0], NEAR[2]]


def test_what_a_subtitle_draws_is_no_line(tmp_path: Path) -> None:
    drawing = "{\\p1}m 0 0 l 100 0 100 100 0 100{\\p0}"
    video = film(tmp_path / "film.mkv", ("ass", to_ass([*CUES[:4], Cue(106, 108, drawing), *CUES[4:]])))
    assert [line.text for line in near(video)[2]] == NEAR


@pytest.mark.parametrize(
    "crowd",
    [
        [Cue(100 + n / 1000, 101 + n / 1000, "x") for n in range(5_000)],
        [Cue(100 + n / 100, 101 + n / 100, "x" * 2_000) for n in range(900)],
        [Cue(100 + n / 100, 101 + n / 100, "x" * 500) for n in range(900)],
    ],
    ids=["lines", "bytes", "characters"],
)
def test_a_track_with_far_too_much_is_left_out(tmp_path: Path, crowd: list[Cue]) -> None:
    video = film(tmp_path / "film.mkv", ("srt", to_srt(crowd)), ("srt", to_srt(CUES)))
    found = near(video)
    assert list(found) == [3]
    assert [line.text for line in found[3]] == NEAR


def test_only_so_many_tracks_are_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lines_module, "_MOST_TRACKS", 2)
    video = film(tmp_path / "film.mkv", *[("srt", to_srt(CUES))] * 3)
    assert list(near(video)) == [2, 3]


@pytest.mark.parametrize("ending", ["time", "stop"])
def test_the_reading_of_the_lines_can_end_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ending: str
) -> None:
    video = film(tmp_path / "film.mkv", *[("srt", to_srt(CUES))] * 2)
    info, cancel, read = probe(video), threading.Event(), []
    clock = [0.0]

    def slowly(content: bytes) -> list[Line]:
        read.append(content)
        if ending == "stop":
            cancel.set()
        clock[0] += 31
        return []

    monkeypatch.setattr(lines_module, "shown_lines", slowly)
    monkeypatch.setattr(lines_module, "monotonic", lambda: clock[0])
    with pytest.raises(Cancelled if ending == "stop" else MediaError):
        lines_near(video, info, AT, SECONDS, timeout=30, cancel=cancel)
    assert len(read) == 1


def test_a_track_of_pictures_is_left_out(tmp_path: Path) -> None:
    video = film(tmp_path / "film.mkv", ("sup", make_pgs()), ("srt", to_srt(CUES)))
    assert list(near(video)) == [3]


def test_without_a_text_nothing_is_started(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    video = film(tmp_path / "film.mkv", ("sup", make_pgs()))
    info = probe(video)
    monkeypatch.setattr(lines_module, "run_media_tool", None)
    assert lines_near(video, info, AT, SECONDS, timeout=30, cancel=threading.Event()) == {}


def test_a_track_that_says_nothing_there(tmp_path: Path) -> None:
    video = film(tmp_path / "film.mkv", ("srt", to_srt(CUES[:1])), ("srt", to_srt(CUES)))
    assert [len(lines) for lines in near(video).values()] == [0, 3]


def test_any_name_will_do(tmp_path: Path) -> None:
    folder = tmp_path / "It's\nhere 'and' there"
    folder.mkdir()
    video = film(folder / "it's a\n'film' %03d.mkv", ("srt", to_srt(CUES)))
    assert [line.text for line in near(video)[2]] == NEAR


def test_only_a_part_of_the_video_is_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    video = film(tmp_path / "film.mkv", ("srt", to_srt([Cue(5, 7, "The only one.")])), length=1200)
    said: list[str] = []

    def loudly(command: list[str], **_: Any) -> str:
        louder = [{"error": "debug"}.get(word, word) for word in command]
        said.append(subprocess.run(louder, check=True, capture_output=True, timeout=60).stderr.decode())
        return ""

    monkeypatch.setattr(lines_module, "run_media_tool", loudly)
    assert near(video, 600) == {2: []}
    read = sum(int(count) for count in re.findall(r"Statistics: (\d+) bytes read", said[0]))
    assert 0 < read < 0.15 * video.stat().st_size


def test_what_cannot_be_read(tmp_path: Path) -> None:
    video = film(tmp_path / "film.mkv", ("srt", to_srt(CUES)))
    info = probe(video)
    with pytest.raises(MediaError):
        near(video, timeout=0.0001)
    video.write_bytes(video.read_bytes()[:2000])
    with pytest.raises(MediaError) as caught:
        lines_near(video, info, AT, SECONDS, timeout=30, cancel=threading.Event())
    assert str(tmp_path) not in str(caught.value)
