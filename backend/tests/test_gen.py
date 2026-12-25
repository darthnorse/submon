import itertools
import json
import subprocess
from pathlib import Path

from gen.media import AudioSpec, SubSpec, make_media
from gen.subtitles import make_cues, make_pgs, to_ass, to_srt, translate_cues


def test_cues_are_deterministic() -> None:
    assert make_cues("en", count=50, seed=1) == make_cues("en", count=50, seed=1)
    assert make_cues("en", count=50, seed=1) != make_cues("en", count=50, seed=2)


def test_cues_do_not_overlap() -> None:
    cues = make_cues("sv", count=500, seed=3)
    gaps = [b.start - a.end for a, b in itertools.pairwise(cues)]
    assert min(gaps) >= 0.1
    assert max(gaps) <= 12
    assert max(gaps) > 5


def test_translation_keeps_timing_roughly() -> None:
    original = make_cues("en", count=400, seed=4)
    translated = translate_cues(original, "sv", seed=5)
    starts = [c.start for c in original]
    assert all(min(abs(c.start - s) for s in starts) <= 0.15 for c in translated)
    assert 0.05 <= 1 - len(translated) / len(original) <= 0.10
    assert all(a.end <= b.start for a, b in itertools.pairwise(translated))


def test_mkv_has_requested_streams(tmp_path: Path) -> None:
    cues = make_cues("en", count=5, seed=1)
    path = make_media(
        tmp_path / "a.mkv",
        duration=30,
        audio=[AudioSpec("eng", default=True), AudioSpec("swe")],
        subtitles=[
            SubSpec(to_srt(cues), "srt", "eng"),
            SubSpec(to_ass(cues), "ass", "spa"),
            SubSpec(make_pgs(), "sup", "swe"),
        ],
    )
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-of", "json", "-show_streams", path], capture_output=True, check=True
    )
    streams = json.loads(out.stdout)["streams"]
    assert [s["codec_type"] for s in streams] == [
        "video",
        "audio",
        "audio",
        "subtitle",
        "subtitle",
        "subtitle",
    ]
    assert [s["codec_name"] for s in streams if s["codec_type"] == "subtitle"] == [
        "subrip",
        "ass",
        "hdmv_pgs_subtitle",
    ]
