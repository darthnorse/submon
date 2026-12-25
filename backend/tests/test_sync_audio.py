import hashlib
import subprocess
from pathlib import Path
from statistics import median

import pytest

from gen.media import AudioSpec, make_media
from gen.speech import speak
from gen.subtitles import Cue, make_cues, to_srt
from gen.timing import shift
from submon.sync.service import Reference, ReferenceKind, SyncResult, Verdict, check_sync
from test_sync import errors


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
    return check_sync(subtitle, Reference(video, ReferenceKind.AUDIO))


def test_corrects_offset(tmp_path: Path, film: tuple[Path, list[Cue]]) -> None:
    video, cues = film
    result = sync(tmp_path, video, shift(cues, 5))
    assert result.verdict is Verdict.CORRECTED
    assert median(errors(result.content, cues)) <= 0.5


def test_leaves_synced_subtitle_alone(tmp_path: Path, film: tuple[Path, list[Cue]]) -> None:
    video, cues = film
    result = sync(tmp_path, video, cues)
    assert (result.verdict, result.content) == (Verdict.ALREADY_SYNCED, None)


def test_refuses_wrong_episode(tmp_path: Path, film: tuple[Path, list[Cue]]) -> None:
    result = sync(tmp_path, film[0], make_cues("en", count=140, seed=9, start=20))
    assert (result.verdict, result.content) == (Verdict.REFUSED, None)
    assert result.confidence is not None


def test_refuses_video_without_audio(tmp_path: Path) -> None:
    video = make_media(tmp_path / "silent.mkv", duration=5, audio=[], subtitles=[])
    result = sync(tmp_path, video, make_cues("en", count=50, seed=1))
    assert result.verdict is Verdict.REFUSED
    assert "no audio" in result.reason


def test_refuses_a_file_that_is_not_a_video(tmp_path: Path) -> None:
    (tmp_path / "film.mkv").write_text("not a video")
    result = sync(tmp_path, tmp_path / "film.mkv", make_cues("en", count=50, seed=1))
    assert result.verdict is Verdict.REFUSED


def test_media_folder_is_untouched(tmp_path: Path, film: tuple[Path, list[Cue]]) -> None:
    video, cues = film

    def state() -> dict[str, tuple[str, int]]:
        return {
            file.name: (hashlib.sha256(file.read_bytes()).hexdigest(), file.stat().st_mtime_ns)
            for file in video.parent.iterdir()
        }

    before = state()
    sync(tmp_path, video, shift(cues, 5))
    assert state() == before


def test_audio_that_starts_after_the_video(tmp_path: Path, film: tuple[Path, list[Cue]]) -> None:
    video, cues = film
    late = tmp_path / "late.mkv"
    command = ["ffmpeg", "-v", "error", "-i", str(video), "-itsoffset", "3", "-i", str(video)]
    command += ["-map", "0:v", "-map", "1:a", "-c", "copy", str(late)]
    subprocess.run(command, check=True, timeout=60)
    assert sync(tmp_path, late, shift(cues, 3)).verdict is Verdict.ALREADY_SYNCED
