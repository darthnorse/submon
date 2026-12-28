import os
import subprocess
import threading
import time
from pathlib import Path
from statistics import median

import numpy as np
import pytest

from gen.files import snapshot_folder
from gen.media import AudioSpec, make_media
from gen.speech import speak
from gen.subtitles import Cue, make_cues, to_srt
from gen.timing import shift, start_errors
from submon.media import MediaInfo, probe
from submon.process import Cancelled
from submon.sync import engine, service
from submon.sync.engine import SyncError, hear
from submon.sync.hearing import SAMPLES, STEP, listen
from submon.sync.service import Reference, ReferenceKind, SyncResult, Verdict, check_sync


@pytest.fixture(scope="module")
def film(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, list[Cue]]:
    folder = tmp_path_factory.mktemp("film")
    cues = speak(make_cues("en", count=140, seed=1, start=20), "en", folder / "speech.wav")
    video = folder / "library" / "film.mkv"
    video.parent.mkdir()
    audio = [AudioSpec("eng", source=folder / "speech.wav")]
    return make_media(video, duration=cues[-1].end + 5, audio=audio, subtitles=[]), cues


def sync(folder: Path, video: Path, cues: list[Cue]) -> SyncResult:
    subtitle = folder / "film.en.srt"
    subtitle.write_text(to_srt(cues))
    return check_sync(subtitle, Reference(video, ReferenceKind.AUDIO), timeout=100)


def test_corrects_offset(tmp_path: Path, film: tuple[Path, list[Cue]]) -> None:
    video, cues = film
    result = sync(tmp_path, video, shift(cues, 5))
    assert result.verdict is Verdict.CORRECTED
    assert result.content is not None
    assert median(start_errors(result.content, cues)) <= 0.5


def test_leaves_synced_subtitle_alone(tmp_path: Path, film: tuple[Path, list[Cue]]) -> None:
    video, cues = film
    result = sync(tmp_path, video, cues)
    assert (result.verdict, result.content) == (Verdict.ALREADY_SYNCED, None)


def test_refuses_wrong_episode(tmp_path: Path, film: tuple[Path, list[Cue]]) -> None:
    result = sync(tmp_path, film[0], make_cues("en", count=140, seed=9, start=20))
    assert (result.verdict, result.content, result.suggestion) == (Verdict.REFUSED, None, None)
    assert result.confidence is not None


def test_listening_can_be_stopped(film: tuple[Path, list[Cue]]) -> None:
    stopping = threading.Event()
    stopping.set()
    with pytest.raises(Cancelled):
        hear(film[0], 0, timeout=60, cancel=stopping)


def test_a_video_whose_track_cannot_be_heard(film: tuple[Path, list[Cue]]) -> None:
    with pytest.raises(SyncError):
        hear(film[0], 7, timeout=60)


def fake_ffmpeg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Gives silence, $SAID as its messages, and $STATUS."""
    fake = tmp_path / "bin" / "ffmpeg"
    fake.parent.mkdir()
    fake.write_text('#!/bin/sh\nhead -c 3200000 /dev/zero\necho "$SAID" >&2\nexit $STATUS\n')
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake.parent}:{os.environ['PATH']}")
    monkeypatch.setenv("SAID", "")
    monkeypatch.setenv("STATUS", "0")


def test_a_gap_that_was_left_out_is_found_among_other_messages(
    tmp_path: Path, film: tuple[Path, list[Cue]], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_ffmpeg(tmp_path, monkeypatch)
    damage = "Invalid data found when processing input\n" * 500
    monkeypatch.setenv("SAID", damage)
    assert len(hear(film[0], 0, timeout=60))
    monkeypatch.setenv("SAID", f"Failed to compensate for timestamp delta of 3600.000000\n{damage}")
    with pytest.raises(SyncError, match="listening failed"):
        hear(film[0], 0, timeout=60)


def test_a_sound_that_was_read_in_part_is_not_heard(
    tmp_path: Path, film: tuple[Path, list[Cue]], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_ffmpeg(tmp_path, monkeypatch)
    assert len(hear(film[0], 0, timeout=60)) == pytest.approx(10_000, abs=5)
    monkeypatch.setenv("STATUS", "69")
    with pytest.raises(SyncError, match="listening failed"):
        hear(film[0], 0, timeout=60)


def test_an_hour_missing_in_the_sound_does_not_take_all_memory(tmp_path: Path) -> None:
    video = tmp_path / "gap.mkv"
    command = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "anoisesrc=r=48000:a=0.1:d=60"]
    command += ["-af", r"asetpts=PTS+gte(T\,30)*3600/TB", "-c:a", "ac3", str(video)]
    subprocess.run(command, check=True, timeout=60)
    with pytest.raises(SyncError, match="listening failed"):
        hear(video, 0, timeout=60)


def test_too_little_memory_is_a_failure(
    film: tuple[Path, list[Cue]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(engine, "_MEMORY", 100_000_000)
    with pytest.raises(SyncError, match="listening failed"):
        hear(film[0], 0, timeout=60)


def test_pieces_are_heard_as_one(film: tuple[Path, list[Cue]]) -> None:
    """The sound is cut into minutes. What is heard may not depend on where."""
    command = [
        "ffmpeg",
        "-v",
        "error",
        "-i",
        str(film[0]),
        "-ac",
        "1",
        "-ar",
        str(SAMPLES),
        "-f",
        "s16le",
        "-",
    ]
    sound = subprocess.run(command, check=True, capture_output=True, timeout=60).stdout
    later = STEP * 2 * 500
    whole, rest = listen(iter([sound])) > 0.5, listen(iter([sound[later:]])) > 0.5
    assert len(whole) == -(-len(sound) // (STEP * 2))
    assert np.mean(whole[500:] != rest) < 0.01


def test_refuses_video_without_audio(tmp_path: Path) -> None:
    video = make_media(tmp_path / "silent.mkv", duration=5, audio=[], subtitles=[])
    result = sync(tmp_path, video, make_cues("en", count=140, seed=1))
    assert result.verdict is Verdict.REFUSED
    assert "no audio" in result.reason


def test_refuses_a_file_that_is_not_a_video(tmp_path: Path) -> None:
    (tmp_path / "film.mkv").write_text("not a video")
    result = sync(tmp_path, tmp_path / "film.mkv", make_cues("en", count=140, seed=1))
    assert result.verdict is Verdict.REFUSED


def test_media_folder_is_untouched(tmp_path: Path, film: tuple[Path, list[Cue]]) -> None:
    video, cues = film
    before = snapshot_folder(video.parent)
    sync(tmp_path, video, shift(cues, 5))
    assert snapshot_folder(video.parent) == before


def delay_audio(video: Path, target: Path, seconds: float) -> Path:
    command = ["ffmpeg", "-v", "error", "-i", str(video), "-itsoffset", str(seconds), "-i", str(video)]
    command += ["-map", "0:v", "-map", "1:a", "-c", "copy", str(target)]
    subprocess.run(command, check=True, timeout=60)
    return target


def test_audio_that_starts_after_the_video(tmp_path: Path, film: tuple[Path, list[Cue]]) -> None:
    video, cues = film
    late = delay_audio(video, tmp_path / "late.mkv", 3)
    assert sync(tmp_path, late, shift(cues, 3)).verdict is Verdict.ALREADY_SYNCED


def test_audio_with_an_impossible_start_is_refused(tmp_path: Path, film: tuple[Path, list[Cue]]) -> None:
    video, cues = film
    result = sync(tmp_path, delay_audio(video, tmp_path / "late.mp4", 200_000), cues)
    assert result.verdict is Verdict.REFUSED
    assert "impossible timestamps" in result.reason


def test_listens_to_the_track_it_chose(tmp_path: Path, film: tuple[Path, list[Cue]]) -> None:
    video, cues = film
    both = tmp_path / "two.mkv"
    command = ["ffmpeg", "-v", "error", "-i", str(video), "-f", "lavfi", "-i"]
    command += ["anullsrc=channel_layout=stereo:sample_rate=48000", "-map", "0", "-map", "1", "-shortest"]
    command += ["-c:v", "copy", "-c:a", "aac", "-disposition:a", "0", str(both)]
    subprocess.run(command, check=True, timeout=60)
    assert sync(tmp_path, both, cues).verdict is Verdict.ALREADY_SYNCED


def test_whole_check_respects_the_timeout(
    tmp_path: Path, film: tuple[Path, list[Cue]], monkeypatch: pytest.MonkeyPatch
) -> None:
    allowed: list[float] = []

    def slow_probe(path: Path, *, timeout: float, **_: object) -> MediaInfo:
        time.sleep(1)
        return probe(path, timeout=timeout)

    def refuse(*_: object, timeout: float, **__: object) -> None:
        allowed.append(timeout)
        raise SyncError("stopped")

    monkeypatch.setattr(service, "probe", slow_probe)
    monkeypatch.setattr(service, "hear", refuse)
    subtitle = tmp_path / "film.srt"
    subtitle.write_text(to_srt(film[1]))
    check_sync(subtitle, Reference(film[0], ReferenceKind.AUDIO), timeout=30)
    assert allowed[0] <= 29
