"""Picture, sound and the times of a subtitle have to agree in a clip, or a right one looks wrong."""

import json
import re
import subprocess
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from gen.files import snapshot_folder
from gen.speech import speak
from gen.subtitles import make_cues
from submon.media import MediaError, probe
from submon.process import ToolTimeout
from submon.sync.engine import hear_part
from submon.sync.service import sound_of
from submon.watch.clip import make_clip
from submon.watch.moments import CLIP, moment_in

LENGTH, SHOWN = 60, 40.0
"""A flash and a beep come 40 s after the first picture."""


def ffmpeg(*args: object) -> str:
    command = ["ffmpeg", "-y", "-nostdin", *map(str, args)]
    return subprocess.run(command, check=True, capture_output=True, text=True, timeout=300).stderr


def streams(path: Path) -> list[dict[str, Any]]:
    command = ["ffprobe", "-v", "error", "-of", "json", "-show_streams", str(path)]
    done = subprocess.run(command, check=True, capture_output=True, text=True, timeout=30)
    found: list[dict[str, Any]] = json.loads(done.stdout)["streams"]
    return found


@pytest.fixture(scope="module")
def flash(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """With a key frame each five seconds only."""
    path = tmp_path_factory.mktemp("flash") / "flash.mkv"
    white = f"drawbox=c=white:t=fill:enable='between(t,{SHOWN},{SHOWN + 0.5})'"
    ffmpeg("-f", "lavfi", "-i", f"color=black:s=320x180:r=24:d={LENGTH},{white}",
           "-c:v", "libx264", "-preset", "ultrafast", "-g", 120, "-bf", 2, path)  # fmt: skip
    return path


def beep(folder: Path, delay: float) -> Path:
    path = folder / "beep.wav"
    at = SHOWN - delay
    loud = f"volume='if(between(t,{at},{at + 0.5}),1,0)':eval=frame"
    ffmpeg("-f", "lavfi", "-i", f"sine=f=800:r=48000:d={LENGTH},{loud}", path)
    return path


def film(folder: Path, flash: Path, kind: str, delay: float, *, early: bool) -> Path:
    path = folder / f"film.{kind}"
    sound = beep(folder, delay)
    base = max(0.0, -delay, 3.0 if early else 0.0)
    inputs: list[object] = ["-itsoffset", base, "-i", flash, "-itsoffset", base + delay, "-i", sound]
    maps = ["-map", "0:v", "-map", "1:a"]
    if early:
        inputs += ["-itsoffset", base - 3, "-i", sound]
        maps += ["-map", "2:a"]
    ffmpeg(*inputs, *maps, "-c:v", "copy", "-c:a", "aac" if kind == "mp4" else "ac3", path)
    return path


@pytest.mark.parametrize("early", [False, True], ids=["alone", "beside an early track"])
@pytest.mark.parametrize("delay", [0.0, 1.7, -1.3])
@pytest.mark.parametrize("kind", ["mkv", "mp4", "ts"])
def test_flash_and_beep_are_where_they_were(
    tmp_path: Path, flash: Path, kind: str, delay: float, early: bool
) -> None:
    video = film(tmp_path, flash, kind, delay, early=early)
    info = probe(video)
    clip = tmp_path / "clip.mp4"
    # Not at a key frame.
    start = 32.5
    make_clip(video, info, 0, start, CLIP, clip, timeout=60)
    said = ffmpeg("-i", clip, "-vf", "blackdetect=d=0.2:pix_th=0.5", "-af",
                  "silencedetect=n=-30dB:d=0.2", "-f", "null", "-")  # fmt: skip
    seen = re.search(r"black_end:([\d.]+)", said)
    heard = re.search(r"silence_end: ([\d.]+)", said)
    assert seen
    assert heard
    assert float(seen[1]) == pytest.approx(SHOWN - start, abs=0.05)
    assert float(heard[1]) == pytest.approx(SHOWN - start, abs=0.05)
    picture = next(stream for stream in streams(clip) if stream["codec_type"] == "video")
    assert float(picture["start_time"]) < 0.05
    assert float(picture["duration"]) == pytest.approx(CLIP, abs=0.1)


@pytest.mark.parametrize("delay", [0.0, 1.7, -1.3])
@pytest.mark.parametrize("kind", ["mkv", "mp4", "ts"])
def test_speech_is_heard_where_it_is(tmp_path: Path, flash: Path, kind: str, delay: float) -> None:
    voice = tmp_path / "voice.wav"
    cues = [cue for cue in speak(make_cues("en", count=30, seed=1), "en", voice) if cue.end < LENGTH]
    video = tmp_path / f"film.{kind}"
    base = max(0.0, -delay)
    ffmpeg("-itsoffset", base, "-i", flash, "-itsoffset", base + delay, "-i", voice, "-t", LENGTH,
           "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "aac", video)  # fmt: skip
    info = probe(video)
    whole = hear_part(video, info, 0, 0, LENGTH, timeout=60)
    truth = np.zeros(len(whole), bool)
    for cue in cues:
        truth[round((cue.start + delay) * 100) : round((cue.end + delay) * 100)] = True
    assert best_shift(whole, truth) == pytest.approx(0, abs=0.1)
    part = hear_part(video, info, 0, 22.5, 30, timeout=60)
    assert len(part) == pytest.approx(3000, abs=5)
    assert best_shift(part, whole[2250:5250]) == pytest.approx(0, abs=0.05)

    found = moment_in(part, CLIP)
    assert found
    begins = [cue.start + delay - 22.5 - found.start for cue in cues]
    assert any(0 <= at <= 1.5 for at in begins)


def best_shift(heard: Any, truth: Any) -> float:
    size = min(len(heard), len(truth))
    a, b = heard[:size].astype(float), truth[:size].astype(float)
    agree = {n: float(np.mean(np.roll(a, -n) == b)) for n in range(-200, 201)}
    return max(agree, key=lambda n: (agree[n], -abs(n))) / 100


def make(tmp_path: Path, name: str, *args: object) -> list[dict[str, Any]]:
    video, clip = tmp_path / name, tmp_path / "clip.mp4"
    ffmpeg(*args, video)
    info = probe(video)
    make_clip(video, info, sound_of(info), 0, 2, clip, timeout=60)
    return streams(clip)


def picture(size: str, *more: str) -> list[object]:
    return ["-f", "lavfi", "-i", ",".join([f"testsrc=s={size}:r=24:d=3", *more])]


SOUND: list[object] = ["-f", "lavfi", "-i", "anoisesrc=r=48000:d=3"]


def test_plays_on_a_phone(tmp_path: Path) -> None:
    video, sound = make(tmp_path, "hdr.mkv", *picture("1920x1080"), *SOUND, "-pix_fmt", "yuv420p10le",
                        "-c:v", "libx265", "-preset", "ultrafast", "-ac", 6, "-c:a", "ac3")  # fmt: skip
    assert (video["codec_name"], video["pix_fmt"], video["has_b_frames"]) == ("h264", "yuv420p", 0)
    assert (video["width"], video["height"]) == (852, 480)
    assert video["level"] == 40
    assert (sound["codec_name"], sound["channels"], sound["sample_rate"]) == ("aac", 2, "48000")


def test_says_no_bit_rate_of_zero(tmp_path: Path, flash: Path) -> None:
    """FFmpeg does, and WebKit on Linux then stops after four pictures."""
    target = tmp_path / "clip.mp4"
    make_clip(flash, probe(flash), None, 20, 5, target, timeout=60)
    assert b"btrt" not in target.read_bytes()


@pytest.mark.parametrize(
    ("size", "sar", "expected"), [("720x576", "16/11", (872, 480)), ("853x481", "1", (850, 480))]
)
def test_square_pixels_and_even_sizes(tmp_path: Path, size: str, sar: str, expected: tuple[int, int]) -> None:
    [video] = make(tmp_path, "film.mkv", *picture(size, f"setsar={sar}"), "-pix_fmt", "yuv444p")
    assert (video["width"], video["height"]) == expected
    assert video["sample_aspect_ratio"] == "1:1"


def test_a_cover_is_not_the_picture(tmp_path: Path) -> None:
    cover = tmp_path / "cover.png"
    ffmpeg("-f", "lavfi", "-i", "color=red:s=100x300", "-frames:v", 1, cover)
    video, _ = make(tmp_path, "film.mp4", "-i", cover, *picture("320x180"), *SOUND, "-map", "0", "-map", "1",
                    "-map", "2", "-c:v:0", "copy", "-disposition:v:0", "attached_pic")  # fmt: skip
    assert (video["width"], video["height"]) == (320, 180)


def test_a_file_that_is_no_video(tmp_path: Path) -> None:
    video = tmp_path / "sound.mkv"
    ffmpeg(*SOUND, video)
    with pytest.raises(MediaError):
        make_clip(video, probe(video), 0, 0, 2, tmp_path / "clip.mp4", timeout=60)


def test_behind_the_end_there_is_no_clip(tmp_path: Path, flash: Path) -> None:
    with pytest.raises(MediaError):
        make_clip(flash, probe(flash), None, 500, 20, tmp_path / "clip.mp4", timeout=60)


def test_pictures_that_no_film_has(tmp_path: Path) -> None:
    video = tmp_path / "huge.mkv"
    ffmpeg("-f", "lavfi", "-i", "color=s=8192x4352:r=1:d=1", "-c:v", "mjpeg", video)
    with pytest.raises(MediaError):
        make_clip(video, probe(video), None, 0, 1, tmp_path / "clip.mp4", timeout=60)


def test_out_of_time(tmp_path: Path, flash: Path) -> None:
    info = probe(flash)
    with pytest.raises(ToolTimeout):
        make_clip(flash, info, None, 0, 20, tmp_path / "clip.mp4", timeout=0.01)


def test_the_folder_of_the_video_is_untouched(tmp_path: Path, flash: Path) -> None:
    before = snapshot_folder(flash.parent)
    make_clip(flash, probe(flash), None, 0, 2, tmp_path / "clip.mp4", timeout=60)
    assert snapshot_folder(flash.parent) == before
