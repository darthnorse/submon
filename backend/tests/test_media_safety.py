import os
import shutil
import subprocess
from pathlib import Path

import pysubs2
import pytest

from gen.media import AudioSpec, SubSpec, make_media
from gen.subtitles import make_cues, to_srt
from submon import media, process
from submon.media import MediaError, SubtitleTrack, extract_text, probe
from submon.sync.service import Reference, ReferenceKind, Verdict, check_sync

CUES = make_cues("en", count=140, seed=1)
VTT = "WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nprivate text\n"


def make_video(path: Path) -> Path:
    duration = CUES[-1].end + 2
    subtitles = [SubSpec(to_srt(CUES), "srt", "eng")]
    return make_media(path, duration=duration, audio=[AudioSpec("eng")], subtitles=subtitles)


def first_start(path: Path) -> float:
    return pysubs2.load(str(path))[0].start / 1000


@pytest.fixture
def dest(tmp_path: Path) -> Path:
    folder = tmp_path / "out"
    folder.mkdir()
    return folder


@pytest.mark.parametrize("offset", [0, 10])
def test_cue_times_are_relative_to_the_video(tmp_path: Path, dest: Path, offset: int) -> None:
    source = make_video(tmp_path / "source.mkv")
    shifted = tmp_path / "shifted.mkv"
    command = ["ffmpeg", "-v", "error", "-i", source, "-map", "0", "-c", "copy"]
    subprocess.run([*command, "-output_ts_offset", str(offset), shifted], check=True, timeout=60)
    result = extract_text(shifted, probe(shifted).subtitles[0], dest)
    assert first_start(result) == pytest.approx(CUES[0].start, abs=0.002)


def test_truncated_video_is_an_error(tmp_path: Path, dest: Path) -> None:
    path = make_video(tmp_path / "a.mkv")
    track = probe(path).subtitles[0]
    path.write_bytes(path.read_bytes()[: path.stat().st_size // 2])
    with pytest.raises(MediaError):
        extract_text(path, track, dest)
    assert list(dest.iterdir()) == []


def test_playlist_disguised_as_video_is_rejected(tmp_path: Path) -> None:
    (tmp_path / "private.vtt").write_text(VTT)
    (tmp_path / "list.m3u8").write_text(
        f"#EXTM3U\n#EXT-X-TARGETDURATION:5\n#EXTINF:5,\nfile:{tmp_path}/private.vtt\n#EXT-X-ENDLIST\n"
    )
    fake = tmp_path / "movie.mkv"
    fake.write_text("ffconcat version 1.0\nfile list.m3u8\n")
    with pytest.raises(MediaError):
        probe(fake)
    with pytest.raises(MediaError):
        extract_text(fake, SubtitleTrack(0, "webvtt", None, False, False, False, None), tmp_path)


def test_oversized_probe_output_is_stopped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = make_video(tmp_path / "a.mkv")
    monkeypatch.setattr(process, "MAX_OUTPUT_BYTES", 100)
    with pytest.raises(MediaError):
        probe(path)


def test_oversized_subtitle_is_stopped(tmp_path: Path, dest: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    content = to_srt(make_cues("en", count=600, seed=1))
    path = make_media(tmp_path / "a.mkv", duration=5, audio=[], subtitles=[SubSpec(content, "srt", "eng")])
    monkeypatch.setattr(process, "MAX_OUTPUT_BYTES", len(content) // 2)
    track = probe(path).subtitles[0]
    with pytest.raises(MediaError, match="ffmpeg failed"):
        extract_text(path, track, dest)
    assert list(dest.iterdir()) == []


def test_existing_target_is_kept(tmp_path: Path, dest: Path) -> None:
    path = make_video(tmp_path / "a.mkv")
    track = probe(path).subtitles[0]
    target = dest / f"track-{track.index}.srt"
    target.write_text("mine")
    with pytest.raises(MediaError):
        extract_text(path, track, dest)
    assert target.read_text() == "mine"
    assert list(dest.iterdir()) == [target]


def test_dangling_symlink_target_is_not_followed(tmp_path: Path, dest: Path) -> None:
    path = make_video(tmp_path / "a.mkv")
    track = probe(path).subtitles[0]
    (dest / f"track-{track.index}.srt").symlink_to(tmp_path / "elsewhere.srt")
    with pytest.raises(MediaError):
        extract_text(path, track, dest)
    assert not (tmp_path / "elsewhere.srt").exists()


def test_target_created_during_extraction_is_kept(
    tmp_path: Path, dest: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = make_video(tmp_path / "a.mkv")
    track = probe(path).subtitles[0]
    target = dest / f"track-{track.index}.srt"
    run = media.run_media_tool

    def run_after_rival(command: list[str], **kwargs: object) -> None:
        if command[0] == "ffmpeg":
            target.write_text("rival")
        run(command, **kwargs)

    monkeypatch.setattr(media, "run_media_tool", run_after_rival)
    with pytest.raises(MediaError):
        extract_text(path, track, dest)
    assert target.read_text() == "rival"
    assert list(dest.iterdir()) == [target]


def test_errors_do_not_reveal_paths(tmp_path: Path, dest: Path) -> None:
    good = make_video(tmp_path / "good.mkv")
    track = probe(good).subtitles[0]
    bad = tmp_path / "secret-title.mkv"
    bad.write_bytes(b"not a video" * 100)
    calls = [
        lambda: probe(bad),
        lambda: probe(tmp_path / "secret-title-gone.mkv"),
        lambda: extract_text(bad, track, dest),
        lambda: probe(good, timeout=0.0001),
    ]
    for call in calls:
        with pytest.raises(MediaError) as caught:
            call()
        assert str(tmp_path) not in str(caught.value)
        assert "secret-title" not in str(caught.value)
        assert caught.value.__cause__ is None
        assert caught.value.__suppress_context__ or caught.value.__context__ is None


@pytest.mark.parametrize(
    ("codec", "expected"),
    [("subrip", True), ("ttml", True), ("hdmv_pgs_subtitle", False), ("dvd_subtitle", False), ("new", None)],
)
def test_text_image_and_unknown_formats_are_separate(codec: str, expected: bool | None) -> None:
    assert SubtitleTrack(0, codec, None, False, False, False, None).is_text is expected


def test_webvtt_keeps_its_format(tmp_path: Path, dest: Path) -> None:
    path = make_media(tmp_path / "a.mkv", duration=5, audio=[], subtitles=[SubSpec(VTT, "vtt", "eng")])
    result = extract_text(path, probe(path).subtitles[0], dest)
    assert result.suffix == ".vtt"
    assert "private text" in result.read_text()


def test_unsupported_hard_links_are_a_media_error(
    tmp_path: Path, dest: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = make_video(tmp_path / "a.mkv")

    def refuse(source: Path, target: Path) -> None:
        raise PermissionError(1, "Operation not permitted", str(source), None, str(target))

    monkeypatch.setattr(media.os, "link", refuse)
    with pytest.raises(MediaError) as caught:
        extract_text(path, probe(path).subtitles[0], dest)
    assert str(tmp_path) not in str(caught.value)
    assert list(dest.iterdir()) == []


def test_cover_art_does_not_set_the_timeline() -> None:
    cover = {"codec_type": "video", "start_time": "0.000", "disposition": {"attached_pic": 1}}
    video = {"codec_type": "video", "start_time": "10.000", "disposition": {"attached_pic": 0}}
    assert media._video_start({"streams": [cover, video]}) == 10


def test_long_error_output_does_not_reveal_part_of_a_path(tmp_path: Path) -> None:
    path = tmp_path / ("p" * 200)
    script = 'for i in $(seq 40); do printf "%s\\n" "$0" >&2; done; exit 1'
    with pytest.raises(MediaError) as caught:
        media.run_media_tool(["sh", "-c", script, media.file_url(path)], timeout=10)
    assert "ppp" not in str(caught.value)


def test_error_hides_a_path_that_is_not_utf8(tmp_path: Path) -> None:
    bad = tmp_path / os.fsdecode(b"secret-\xe9.mkv")
    bad.write_bytes(b"not a video" * 100)
    with pytest.raises(MediaError) as caught:
        probe(bad)
    assert "secret" not in str(caught.value)


def complaining_ffprobe(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real = shutil.which("ffprobe")
    tool = folder / "bin" / "ffprobe"
    tool.parent.mkdir()
    tool.write_text(f'#!/bin/sh\nfor last; do :; done\necho "$last: damaged" >&2\nexec {real} "$@"\n')
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tool.parent}:{os.environ['PATH']}")


def test_probe_reports_problems_it_worked_around(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    video = make_video(tmp_path / "secret-title.mkv")
    assert probe(video).problems is None
    complaining_ffprobe(tmp_path, monkeypatch)
    problems = probe(video).problems
    assert problems is not None
    assert "damaged" in problems
    assert "secret-title" not in problems


def test_an_incomplete_probe_is_not_used_for_timing(
    tmp_path: Path, dest: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    video, subtitle = make_video(tmp_path / "film.mkv"), tmp_path / "film.srt"
    track = probe(video).subtitles[0]
    subtitle.write_text(to_srt(CUES))
    complaining_ffprobe(tmp_path, monkeypatch)
    with pytest.raises(MediaError, match="not be read fully"):
        extract_text(video, track, dest)
    result = check_sync(subtitle, Reference(video, ReferenceKind.AUDIO), timeout=60)
    assert result.verdict is Verdict.REFUSED
    assert "not be read fully" in result.reason
