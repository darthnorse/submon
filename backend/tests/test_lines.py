"""The lines inside a video around a clip are those of the whole text, without reading all of the video."""

import re
import subprocess
import threading
from pathlib import Path
from typing import Any

import pytest

from gen.subtitles import Cue, make_pgs, to_ass, to_srt
from submon.language import Line, shown_lines
from submon.media import MediaError, extract_text, probe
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


def vtt(cues: list[Cue]) -> str:
    def time(at: float) -> str:
        return f"{int(at // 3600):02}:{int(at // 60) % 60:02}:{at % 60:06.3f}"

    return "WEBVTT\n\n" + "\n".join(f"{time(c.start)} --> {time(c.end)}\n{c.text}\n" for c in cues)


def film(path: Path, *texts: tuple[str, str | bytes], begins: float = 0, length: int = LENGTH) -> Path:
    inputs: list[object] = ["-itsoffset", begins, "-f", "lavfi", "-i", f"testsrc=s=64x36:r=5:d={length}"]
    inputs += ["-f", "lavfi", "-i", f"sine=r=8000:d={length}"]
    maps = ["-map", "0:v", "-map", "1:a"]
    for n, (ending, content) in enumerate(texts):
        file = path.parent / f"in{n}.{ending}"
        file.write_bytes(content if isinstance(content, bytes) else content.encode())
        inputs += ["-itsoffset", begins, "-i", file]
        maps += ["-map", f"{n + 2}:s"]
    codec = "mov_text" if path.suffix == ".mp4" else "copy"
    command = ["ffmpeg", "-v", "error", "-y", *inputs, *maps, "-c:v", "mpeg4", "-c:a", "aac", "-c:s", codec]
    subprocess.run([*map(str, command), f"file:{path}"], check=True, capture_output=True, timeout=300)
    return path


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
    texts = [("srt", to_srt(CUES)), ("ass", to_ass(CUES)), ("vtt", vtt(CUES))]
    video = film(tmp_path / name, *texts, begins=begins)
    found = near(video)
    assert [[line.text for line in lines] for lines in found.values()] == [NEAR] * 3
    assert found[2][1].start == pytest.approx(103.125, abs=0.02)
    assert_same(found, whole(video, tmp_path / "whole"))
    assert_same(near(video, 0), whole(video, tmp_path / "first", 0))


def test_a_track_of_pictures_is_left_out(tmp_path: Path) -> None:
    video = film(tmp_path / "film.mkv", ("sup", make_pgs()), ("srt", to_srt(CUES)))
    assert list(near(video)) == [3]


def test_without_a_text_nothing_is_started(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    video = film(tmp_path / "film.mkv", ("sup", make_pgs()))
    info = probe(video)
    monkeypatch.setattr(lines_module, "run_tool", None)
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

    monkeypatch.setattr(lines_module, "run_tool", loudly)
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
