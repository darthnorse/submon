"""Clips from asking to playing, and what becomes of them."""

import json
import shutil
import subprocess
import threading
import time
from collections import namedtuple
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from sqlalchemy import update

from api import service_of, sessions_of
from gen.media import AudioSpec, SubSpec, make_media
from gen.speech import speak
from gen.subtitles import make_cues, to_srt
from shelf import Shelf
from submon.db.models import MediaFile
from submon.downloads import run
from submon.language import Line
from submon.media import MediaError
from submon.process import ToolTimeout
from submon.sync.engine import SyncError
from submon.sync.evidence import Mask
from submon.watch import clips as clips_module
from submon.watch.clips import Clips
from test_timing_checks import put, scan


class Clock:
    def __init__(self) -> None:
        self.ahead = 0.0

    def __call__(self) -> float:
        return time.monotonic() + self.ahead


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    clock = Clock()
    monkeypatch.setattr(clips_module, "monotonic", clock)
    return clock


def set_length(shelf: Shelf, seconds: float | None) -> None:
    with sessions_of(shelf.client).begin() as db:
        db.execute(update(MediaFile).values(duration=seconds))


class Film:
    """An hour long, for the clips. What is said in it is what the test says."""

    def __init__(self, shelf: Shelf, monkeypatch: pytest.MonkeyPatch) -> None:
        self.lines: list[tuple[float, float]] = []
        self.tracks = 1
        self.heard: list[tuple[float, float]] = []
        self.made: list[float] = []
        self.during: Callable[[], None] = lambda: None
        self.size = 1000
        probe = clips_module.probe

        def long(video: Path, **options: Any) -> Any:
            info = probe(video, **options)
            changes = {"duration": 3600.0, "audio": info.audio * self.tracks}
            return clips_module.replace(info, **changes)

        def hear(_: Any, __: Any, ___: Any, start: float, seconds: float, **____: Any) -> Mask:
            self.heard.append((start, seconds))
            mask: Mask = np.zeros(round(seconds * 100), bool)
            for first, last in self.lines:
                mask[max(0, round((first - start) * 100)) : max(0, round((last - start) * 100))] = True
            return mask

        def make(_: Any, __: Any, ___: Any, start: float, ____: Any, target: Path, **_____: Any) -> None:
            self.made.append(start)
            self.during()
            target.write_bytes(b"x" * self.size)

        monkeypatch.setattr(clips_module, "probe", long)
        monkeypatch.setattr(clips_module, "hear_part", hear)
        monkeypatch.setattr(clips_module, "make_clip", make)
        set_length(shelf, 3600)

    def talk(self, start: float, end: float) -> None:
        self.lines += [(at, at + 2) for at in np.arange(start, end, 4).tolist()]


@pytest.fixture
def reel(shelf: Shelf, monkeypatch: pytest.MonkeyPatch) -> Film:
    return Film(shelf, monkeypatch)


def clips_of(shelf: Shelf) -> Clips:
    return service_of(shelf.client).clips


def ask(shelf: Shelf, place: str = "start", number: int = 0) -> Any:
    return shelf.ask("POST", f"/files/{shelf.file}/clips", {"place": place, "number": number}, status=202)


def make(shelf: Shelf, place: str = "start", number: int = 0) -> Any:
    id = ask(shelf, place, number)["id"]
    clips_of(shelf).work_off()
    return shelf.get(f"/clips/{id}")


def files(shelf: Shelf) -> list[str]:
    folder = clips_of(shelf)._folder
    return sorted(path.name for path in folder.iterdir()) if folder.exists() else []


def is_gone(shelf: Shelf, id: str) -> bool:
    return shelf.client.get(f"/api/v1/clips/{id}").status_code == 404


def test_from_asking_to_playing(shelf: Shelf, tmp_path: Path) -> None:
    voice = tmp_path / "voice.wav"
    cues = speak(make_cues("en", count=20, seed=3), "en", voice)
    texts = [SubSpec(to_srt(cues), "srt", "eng")]
    make_media(shelf.video, duration=100, audio=[AudioSpec("eng", source=voice)], subtitles=texts)
    scan(shelf)
    asked = ask(shelf)
    assert (asked["state"], asked["is_active"], asked["places"]) == ("waiting", True, ["start"])
    shelf.refused("GET", f"/clips/{asked['id']}/video", None, 404, "not_found")
    clips_of(shelf).work_off()
    clip = shelf.get(f"/clips/{asked['id']}")
    assert (clip["state"], clip["has_speech"], clip["seconds"], clip["error"]) == ("ready", True, 20, None)
    assert any(0 <= cue.start - clip["start"] <= 1.5 for cue in cues)
    shown = [cue for cue in cues if cue.end > clip["start"] and cue.start < clip["start"] + 20]
    [text] = clip["texts"]
    assert (text["track"], [line["text"] for line in text["lines"]]) == (2, [cue.text for cue in shown])
    assert text["lines"][0]["start"] == pytest.approx(shown[0].start, abs=0.02)

    address = f"/api/v1/clips/{asked['id']}/video"
    part = shelf.client.get(address, headers={"Range": "bytes=0-1"})
    assert (part.status_code, len(part.content)) == (206, 2)
    assert part.headers["content-range"].startswith("bytes 0-1/")
    whole = shelf.client.get(address)
    assert (whole.headers["content-type"], whole.headers["cache-control"]) == (
        "video/mp4",
        "private, no-cache",
    )
    saved = tmp_path / "saved.mp4"
    saved.write_bytes(whole.content)
    command = ["ffprobe", "-v", "error", "-of", "json", "-show_format", str(saved)]
    said = json.loads(subprocess.run(command, check=True, capture_output=True, timeout=30).stdout)
    assert float(said["format"]["duration"]) == pytest.approx(20, abs=1.1)
    shelf.client.cookies.clear()
    for path in (address, address.removesuffix("/video")):
        assert shelf.client.get(path).status_code == 401


def test_the_three_places(shelf: Shelf, reel: Film) -> None:
    reel.talk(0, 3600)
    found = {place: make(shelf, place)["start"] for place in ("start", "middle", "end")}
    assert found == {"start": 363.0, "middle": 1803.0, "end": 3063.0}
    assert reel.heard == [(360, 120), (1800, 120), (3060, 120)]


def test_the_next_subtitle_uses_it_again(shelf: Shelf, reel: Film) -> None:
    reel.talk(0, 3600)
    first = make(shelf)
    assert make(shelf) == first
    assert len(reel.made) == 1


def test_another_moment(shelf: Shelf, reel: Film) -> None:
    reel.talk(380, 398)
    reel.talk(1000, 1040)
    reel.talk(1500, 1520)
    first = make(shelf)
    assert first["start"] == 379
    second = make(shelf, number=1)
    # Three pieces were heard from the end of the first one, without more than a word.
    assert (second["state"], second["start"], len(reel.heard)) == ("no_speech", None, 4)
    third = make(shelf, number=2)
    assert (third["state"], third["start"]) == ("ready", 999)
    numbers = [make(shelf, number=number) for number in range(3, 8)]
    assert 379 in [each["start"] for each in numbers]
    assert all(each["start"] is None or 360 <= each["start"] <= 1780 for each in numbers)


def test_the_one_with_most_speech_when_none_is_good(shelf: Shelf, reel: Film) -> None:
    reel.lines = [(400, 403.5), (620, 625)]
    assert make(shelf)["start"] == 619
    assert reel.heard == [(360, 120), (480, 120), (600, 120)]


def test_nothing_is_said_there(shelf: Shelf, reel: Film) -> None:
    first = make(shelf)
    assert (first["state"], first["is_active"], reel.made) == ("no_speech", False, [])
    assert reel.heard == [(360, 120), (480, 120), (600, 120)]
    make(shelf, number=1)
    assert reel.heard[3] == (720, 120)


@pytest.mark.parametrize("cause", ["no track", "unreadable"])
def test_without_sound(shelf: Shelf, reel: Film, monkeypatch: pytest.MonkeyPatch, cause: str) -> None:
    def refuse(*_: Any, **__: Any) -> None:
        raise SyncError("listening failed")

    if cause == "no track":
        reel.tracks = 0
    else:
        monkeypatch.setattr(clips_module, "hear_part", refuse)
    clip = make(shelf, "middle")
    assert (clip["state"], clip["has_speech"], clip["start"]) == ("ready", None, 1800)


def test_before_the_one_before_has_ended(shelf: Shelf, reel: Film) -> None:
    reel.talk(0, 3600)
    first = ask(shelf)
    assert ask(shelf, number=1)["id"] == first["id"]
    # As after a restart.
    assert ask(shelf, "middle", 5)["number"] == 0


def test_it_waits_for_no_check(shelf: Shelf, reel: Film, monkeypatch: pytest.MonkeyPatch) -> None:
    reel.talk(0, 3600)
    checking, go_on = threading.Event(), threading.Event()

    def check(*_: Any, **__: Any) -> None:
        checking.set()
        go_on.wait(30)
        raise RuntimeError

    monkeypatch.setattr(run, "check_timing", check)
    shelf.ask("POST", f"/files/{shelf.file}/timing-checks", {"subtitle_id": put(shelf)}, status=202)
    set_length(shelf, 3600)
    downloads, clips = service_of(shelf.client).downloads, clips_of(shelf)
    downloads.start()
    clips.start()
    try:
        assert checking.wait(20)
        id = ask(shelf)["id"]
        deadline = time.monotonic() + 20
        while shelf.get(f"/clips/{id}")["is_active"]:
            assert time.monotonic() < deadline
            time.sleep(0.02)
        assert shelf.get(f"/clips/{id}")["state"] == "ready"
        assert not go_on.is_set()
    finally:
        go_on.set()
        clips.stop(10)
        downloads.stop(10)


def test_what_nobody_looks_at_any_more_is_dropped(shelf: Shelf, reel: Film, clock: Clock) -> None:
    reel.talk(0, 3600)
    first, second, third = (ask(shelf, place)["id"] for place in ("start", "middle", "end"))

    def meanwhile() -> None:
        reel.during = lambda: None
        clock.ahead += 16
        shelf.get(f"/clips/{third}")

    reel.during = meanwhile
    clips_of(shelf).work_off()
    assert reel.made == [363, 3063]
    assert (is_gone(shelf, first), is_gone(shelf, second), is_gone(shelf, third)) == (False, True, False)


def test_the_disk_is_away_and_back(shelf: Shelf, reel: Film) -> None:
    reel.talk(0, 3600)
    away = shelf.films.with_name("away")
    shelf.films.rename(away)
    gone = make(shelf)
    assert (gone["state"], gone["error"]) == ("failed", "folder_away")
    away.rename(shelf.films)
    assert make(shelf)["state"] == "ready"


def replaced(shelf: Shelf) -> None:
    with shelf.video.open("ab") as file:
        file.write(b"more")


def test_the_video_was_replaced(shelf: Shelf, reel: Film) -> None:
    reel.talk(0, 3600)
    before = make(shelf)
    replaced(shelf)
    scan(shelf)
    set_length(shelf, 3600)
    assert is_gone(shelf, before["id"])
    after = make(shelf)
    assert (after["state"], len(reel.made), len(files(shelf))) == ("ready", 2, 1)


def test_the_video_is_replaced_while_it_is_read(shelf: Shelf, reel: Film) -> None:
    reel.talk(0, 3600)
    reel.during = lambda: replaced(shelf)
    clip = make(shelf)
    assert (clip["state"], clip["error"]) == ("failed", "video_changed")
    clips_of(shelf).work_off()
    assert files(shelf) == []


@pytest.mark.parametrize(
    ("error", "code"), [(MediaError("no"), "unreadable"), (ToolTimeout("no"), "too_slow"),
                        (RuntimeError("no"), "unexpected")]
)  # fmt: skip
def test_why_there_is_none(
    shelf: Shelf, reel: Film, monkeypatch: pytest.MonkeyPatch, error: Exception, code: str
) -> None:
    reel.talk(0, 3600)

    def fail(*args: Any, **_: Any) -> None:
        args[5].write_bytes(b"a part")
        raise error

    with monkeypatch.context() as patch:
        patch.setattr(clips_module, "make_clip", fail)
        clip = make(shelf)
    assert (clip["state"], clip["error"]) == ("failed", code)
    assert files(shelf) == []
    assert make(shelf)["state"] == "ready"


def test_a_minute_for_all_of_it(shelf: Shelf, reel: Film, clock: Clock, monkeypatch: Any) -> None:
    def slow(*_: Any, **__: Any) -> Mask:
        clock.ahead += 61
        raise SyncError("listening timed out")

    monkeypatch.setattr(clips_module, "hear_part", slow)
    assert make(shelf)["error"] == "too_slow"


@pytest.mark.parametrize("error", [MediaError("no"), OSError(28, "No space left on device", "/films/secret")])
def test_texts_that_cannot_be_read_leave_the_clip(
    shelf: Shelf,
    reel: Film,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    error: Exception,
) -> None:
    def fail(*_: Any, **__: Any) -> None:
        raise error

    reel.talk(0, 3600)
    monkeypatch.setattr(clips_module, "lines_near", fail)
    clip = make(shelf)
    assert (clip["state"], clip["error"], clip["texts"]) == ("ready", None, None)
    assert "secret" not in caplog.text


def test_no_time_is_left_for_the_texts(shelf: Shelf, reel: Film, clock: Clock) -> None:
    def take_long() -> None:
        clock.ahead += 61

    reel.talk(0, 3600)
    reel.during = take_long
    clip = make(shelf)
    assert (clip["state"], clip["error"], clip["texts"]) == ("ready", None, None)


def test_a_clip_that_is_there_already_has_its_texts_too(
    shelf: Shelf, reel: Film, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(clips_module, "lines_near", lambda *_, **__: {4: [Line(364, 365, "Hello")]})
    reel.talk(0, 3600)
    make(shelf)
    clips_of(shelf)._clips.clear()
    told = [{"track": 4, "lines": [{"start": 364, "end": 365, "text": "Hello"}]}]
    assert (make(shelf)["texts"], len(reel.made)) == (told, 1)


def test_no_space(shelf: Shelf, reel: Film, monkeypatch: pytest.MonkeyPatch) -> None:
    reel.talk(0, 3600)
    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr(shutil, "disk_usage", lambda _: usage(2 * 10**9, 10**9 + 1, 10**9 - 1))
    assert make(shelf)["error"] == "no_space"
    assert reel.made == []


def test_an_hour_later(shelf: Shelf, reel: Film, clock: Clock) -> None:
    reel.talk(0, 3600)
    first, second = make(shelf)["id"], make(shelf, "middle")["id"]
    clock.ahead = 3000
    shelf.client.get(f"/api/v1/clips/{second}/video")
    clock.ahead = 3700
    clips_of(shelf).work_off()
    assert (is_gone(shelf, first), is_gone(shelf, second), len(files(shelf))) == (True, False, 1)


def test_above_200_mb_the_oldest_go(
    shelf: Shelf, reel: Film, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(clips_module, "_MOST_BYTES", 2500)
    reel.talk(0, 3600)
    ids = []
    for place in ("start", "middle", "end"):
        ids.append(make(shelf, place)["id"])
        clock.ahead += 1
    assert [is_gone(shelf, id) for id in ids] == [True, False, False]
    assert len(files(shelf)) == 2


def test_emptied_at_the_start(shelf: Shelf, tmp_path: Path) -> None:
    folder = tmp_path / "old"
    folder.mkdir()
    for name in ("1-1-363000-0.mp4", "1-1-5-silent.part", "holiday.mp4"):
        (folder / name).write_bytes(b"x")
    Clips(sessions_of(shelf.client), folder)
    assert [path.name for path in folder.iterdir()] == ["holiday.mp4"]


@pytest.mark.parametrize(
    "body",
    [
        {"place": "elsewhere"},
        {"place": "start", "number": -1},
        {"place": "start", "start": 5},
        {"place": "start", "path": "/etc/passwd"},
        {},
    ],
)
def test_the_api_takes_no_path_or_time(shelf: Shelf, body: dict[str, Any]) -> None:
    reply = shelf.client.post(f"/api/v1/files/{shelf.file}/clips", json=body)
    assert reply.status_code == 422


def test_what_there_is_not(shelf: Shelf, reel: Film) -> None:
    shelf.refused("POST", "/files/999/clips", {"place": "start"}, 404, "not_found")
    set_length(shelf, 100)
    shelf.refused("POST", f"/files/{shelf.file}/clips", {"place": "middle"}, 404, "not_found")
    for id in ("nothing", "..%2f..%2fsubmon.db"):
        assert shelf.client.get(f"/api/v1/clips/{id}/video").status_code == 404


def test_a_video_that_went_missing(shelf: Shelf, reel: Film) -> None:
    shelf.video.unlink()
    with sessions_of(shelf.client).begin() as db:
        db.execute(update(MediaFile).values(missing_since=datetime.now(UTC)))
    assert make(shelf)["error"] in ("video_changed", "folder_away")


def test_one_without_sound_is_not_taken_for_one_with(
    shelf: Shelf, reel: Film, monkeypatch: pytest.MonkeyPatch
) -> None:
    hear = clips_module.hear_part

    def fail(*_: Any, **__: Any) -> None:
        raise SyncError("no")

    monkeypatch.setattr(clips_module, "hear_part", fail)
    assert make(shelf)["has_speech"] is None
    monkeypatch.setattr(clips_module, "hear_part", hear)
    # Its line begins where the silent clip does.
    reel.talk(361, 460)
    clips_of(shelf)._clips.clear()
    clip = make(shelf)
    assert (clip["start"], clip["has_speech"]) == (360.0, True)
    assert reel.made == [360.0, 360.0]


def test_the_oldest_go_while_others_wait(shelf: Shelf, reel: Film, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(clips_module, "_MOST_BYTES", 1500)
    reel.talk(361, 3500)
    counts: list[int] = []
    reel.during = lambda: counts.append(len(files(shelf)))
    for place in ("start", "middle", "end"):
        ask(shelf, place)
    clips_of(shelf).work_off()
    assert max(counts) <= 1


def test_a_look_at_the_video_that_takes_too_long(
    shelf: Shelf, reel: Film, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    def slow(*_: Any, **__: Any) -> None:
        clock.ahead += 61
        raise MediaError("ffprobe timed out")

    monkeypatch.setattr(clips_module, "probe", slow)
    assert make(shelf)["error"] == "too_slow"


def test_speech_without_a_pause_still_gives_a_clip(shelf: Shelf, reel: Film) -> None:
    reel.lines = [(0, 3600)]
    clip = make(shelf)
    assert (clip["state"], clip["start"], clip["has_speech"]) == ("ready", 360.0, True)
