import random
from pathlib import Path

import pysubs2
import pytest

from gen.files import snapshot
from gen.media import AudioSpec, SubSpec, make_media
from gen.subtitles import Cue, make_cues, make_pgs, to_ass, to_srt
from submon import media
from submon.media import (
    AudioTrack,
    MediaError,
    NotExtractable,
    SubtitleTrack,
    extract_text,
    probe,
)

ENGLISH = make_cues("en", count=8, seed=1)
SPANISH = make_cues("es", count=8, seed=2)
SWEDISH = make_cues("sv", count=8, seed=3)


def srt(cues: list[Cue], language: str | None, **flags: bool) -> SubSpec:
    return SubSpec(to_srt(cues), "srt", language, **flags)


def assert_same_cues(path: Path, expected: list[Cue], tolerance: float = 0.002) -> None:
    events = list(pysubs2.load(str(path)))
    assert [e.plaintext for e in events] == [c.text for c in expected]
    for event, cue in zip(events, expected, strict=True):
        assert event.start / 1000 == pytest.approx(cue.start, abs=tolerance)
        assert event.end / 1000 == pytest.approx(cue.end, abs=tolerance)


def test_probe_reports_tracks_and_flags(tmp_path: Path) -> None:
    path = make_media(
        tmp_path / "a.mkv",
        duration=60,
        audio=[AudioSpec("eng", default=True, title="Stereo"), AudioSpec("swe")],
        subtitles=[
            srt(SPANISH, "spa"),
            srt(ENGLISH, "eng", forced=True),
            srt(ENGLISH, "eng", hearing_impaired=True),
            SubSpec(to_ass(SWEDISH), "ass", None, title="Extra"),
        ],
    )
    info = probe(path)
    assert info.duration == pytest.approx(60, abs=1.5)
    assert info.audio == (
        AudioTrack(1, "aac", "eng", True, "Stereo", delay=pytest.approx(0, abs=0.05)),
        AudioTrack(2, "aac", "swe", False, None, delay=pytest.approx(0, abs=0.05)),
    )
    assert info.subtitles == (
        SubtitleTrack(3, "subrip", "spa", False, False, False, None),
        SubtitleTrack(4, "subrip", "eng", False, True, False, None),
        SubtitleTrack(5, "subrip", "eng", False, False, True, None),
        SubtitleTrack(6, "ass", None, False, False, False, "Extra"),
    )


def test_image_track_is_not_text(tmp_path: Path) -> None:
    path = make_media(tmp_path / "a.mkv", duration=5, audio=[], subtitles=[SubSpec(make_pgs(), "sup", "spa")])
    track = probe(path).subtitles[0]
    assert track.codec == "hdmv_pgs_subtitle"
    assert track.is_text is False
    dest = tmp_path / "out"
    dest.mkdir()
    with pytest.raises(NotExtractable):
        extract_text(path, track, dest)
    assert list(dest.iterdir()) == []


def test_extracts_the_requested_track(tmp_path: Path) -> None:
    path = make_media(
        tmp_path / "a.mkv",
        duration=60,
        audio=[AudioSpec("eng")],
        subtitles=[srt(ENGLISH, "eng"), srt(SPANISH, "spa"), srt(SWEDISH, "swe")],
    )
    result = extract_text(path, probe(path).subtitles[1], tmp_path)
    assert result.suffix == ".srt"
    assert_same_cues(result, SPANISH)


def test_ass_keeps_its_format(tmp_path: Path) -> None:
    path = make_media(
        tmp_path / "a.mkv", duration=60, audio=[], subtitles=[SubSpec(to_ass(SWEDISH), "ass", "swe")]
    )
    result = extract_text(path, probe(path).subtitles[0], tmp_path)
    assert result.suffix == ".ass"
    assert "Dialogue Main" in pysubs2.load(str(result)).styles
    assert_same_cues(result, SWEDISH, tolerance=0.011)


def test_mp4_text_extracts_as_srt(tmp_path: Path) -> None:
    path = make_media(tmp_path / "a.mp4", duration=60, audio=[], subtitles=[srt(SPANISH, "spa")])
    track = probe(path).subtitles[0]
    assert (track.codec, track.language) == ("mov_text", "spa")
    result = extract_text(path, track, tmp_path)
    assert result.suffix == ".srt"
    assert_same_cues(result, SPANISH)


def test_video_without_subtitles_or_audio(tmp_path: Path) -> None:
    info = probe(make_media(tmp_path / "a.mkv", duration=2, audio=[], subtitles=[]))
    assert info.audio == ()
    assert info.subtitles == ()


@pytest.mark.parametrize("name", ['Amélie\'s "cut".mkv', "-dash.mkv", "a:b.mkv", "日本 (2001).mkv"])
def test_awkward_filenames(tmp_path: Path, name: str) -> None:
    path = make_media(tmp_path / name, duration=60, audio=[], subtitles=[srt(ENGLISH, "eng")])
    assert_same_cues(extract_text(path, probe(path).subtitles[0], tmp_path), ENGLISH)


def test_corrupt_file_raises_media_error(tmp_path: Path) -> None:
    path = tmp_path / "bad.mkv"
    path.write_bytes(random.Random(1).randbytes(4096))
    with pytest.raises(MediaError):
        probe(path)


def test_missing_file_raises_media_error(tmp_path: Path) -> None:
    with pytest.raises(MediaError):
        probe(tmp_path / "gone.mkv")


def test_source_file_is_unchanged(tmp_path: Path) -> None:
    path = make_media(tmp_path / "a.mkv", duration=60, audio=[], subtitles=[srt(ENGLISH, "eng")])
    before = snapshot(path)
    extract_text(path, probe(path).subtitles[0], tmp_path)
    assert snapshot(path) == before


def test_timeouts_raise_media_error_and_leave_nothing(tmp_path: Path) -> None:
    path = make_media(tmp_path / "a.mkv", duration=60, audio=[], subtitles=[srt(ENGLISH, "eng")])
    track = probe(path).subtitles[0]
    with pytest.raises(MediaError):
        probe(path, timeout=0.0001)
    dest = tmp_path / "out"
    dest.mkdir()
    with pytest.raises(MediaError):
        extract_text(path, track, dest, timeout=0.0001)
    assert list(dest.iterdir()) == []


def test_long_titles_and_languages_are_cut(monkeypatch: pytest.MonkeyPatch) -> None:
    named = {"title": "x" * 800_000, "language": "y" * 800_000}
    streams = [
        {"index": n, "codec_type": kind, "tags": named} for n, kind in enumerate(("audio", "subtitle"))
    ]
    monkeypatch.setattr(media, "_probe_json", lambda *args, **how: ({"streams": streams}, ""))
    info = media.probe(Path("Film.mkv"))
    for track in (*info.audio, *info.subtitles):
        assert (track.title, track.language) == ("x" * 500, "y" * 500)
