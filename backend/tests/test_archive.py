import io
import tracemalloc
import zipfile
import zlib
from pathlib import Path

import pytest

from submon.providers.archive import Unfit, subtitle_in


def packed(files: dict[str, bytes], method: int = zipfile.ZIP_DEFLATED) -> bytes:
    kept = io.BytesIO()
    with zipfile.ZipFile(kept, "w", method) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return kept.getvalue()


def film(files: dict[str, bytes]) -> bytes:
    return subtitle_in(packed(files), season=None, episode=None)


def episode(files: dict[str, bytes], number: int = 3, *, whole_season: bool = True) -> bytes:
    return subtitle_in(packed(files), season=1, episode=number, whole_season=whole_season)


SEASON = {f"Show.S01E{n:02}.1080p.WEB-DL.x264-NTb.srt": f"text {n}".encode() for n in range(1, 8)}


def test_the_only_file_of_a_film() -> None:
    files = {"readme.nfo": b"hello", "The Matrix.SRT": b"text", "__MACOSX/._The Matrix.SRT": b"x"}
    assert film(files) == b"text"


def test_the_file_of_the_episode() -> None:
    assert episode(SEASON) == b"text 3"
    assert episode({"S1/show 1x02.ass": b"2", "S1/show 1x03.ass": b"3"}) == b"3"


@pytest.mark.parametrize(
    "name",
    [
        "Show.S01E03-1080p.srt",
        "show s01 e03.srt",
        "Show - S01E03 - 24 Hours.srt",
        "Show.S01E03.1920x1080.10bit.srt",
        "Show.1x03.x264.srt",
        "a\\b\\Show.S01E03.srt",
    ],
)
def test_names_that_say_the_episode(name: str) -> None:
    assert episode({name: b"right", "Show.S01E04.srt": b"wrong"}) == b"right"


@pytest.mark.parametrize(
    "files",
    [
        ["Show.S01E03.srt", "Show.S01E03.HI.srt"],
        ["Show.S01E03E04.srt"],
        ["Show.S01E03-E04.srt"],
        ["Show.S01E02-03.srt"],
        ["Show.1x02x03.srt"],
        ["Show.S01E02.S01E03.srt"],
        ["Show.S02E03.srt", "Show.S01E13.srt", "Show.S01E030.srt"],
        ["03.srt"],
        ["Season 1 S01E03/subtitle.srt"],
        ["readme.txt"],
        [],
    ],
)
def test_it_does_not_guess_the_episode(files: list[str]) -> None:
    with pytest.raises(Unfit):
        episode(dict.fromkeys(files, b"text"))


def test_for_one_episode_the_only_file_is_enough() -> None:
    assert episode({"english.srt": b"text"}, whole_season=False) == b"text"
    for files in ({"Show.S01E04.srt": b"text"}, {"a.srt": b"1", "b.srt": b"2"}):
        with pytest.raises(Unfit):
            episode(files, whole_season=False)


def test_two_files_of_a_film() -> None:
    with pytest.raises(Unfit):
        film({"cd1.srt": b"1", "cd2.srt": b"2"})


def test_no_name_is_used_as_a_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    assert episode({"../../S01E01.srt": b"1", "../../S01E03.srt": b"3"}) == b"3"
    assert list(tmp_path.iterdir()) == []


def test_too_many_entries() -> None:
    with pytest.raises(Unfit):
        film({"film.srt": b"text"} | {f"{n}.nfo": b"" for n in range(200)})
    assert film({"film.srt": b"text"} | {f"{n}.nfo": b"" for n in range(199)}) == b"text"


@pytest.mark.parametrize("content", [b"0" * 1_000_000, zlib.compress(b"") * 700_000])
def test_too_large_or_packed_too_well(content: bytes) -> None:
    method = zipfile.ZIP_DEFLATED if len(content) == 1_000_000 else zipfile.ZIP_STORED
    with pytest.raises(Unfit):
        subtitle_in(packed({"film.srt": content}, method), season=None, episode=None)


def test_a_size_that_is_not_true() -> None:
    whole = packed({"film.srt": b"x" * 5000}, zipfile.ZIP_STORED)
    with pytest.raises(Unfit):
        subtitle_in(
            whole.replace((5000).to_bytes(4, "little"), (10).to_bytes(4, "little")), season=None, episode=None
        )


def test_what_a_false_size_hides_is_not_unpacked() -> None:
    size = 200_000_000
    whole = packed({"film.srt": b"0" * size}, zipfile.ZIP_DEFLATED)
    false = whole.replace(size.to_bytes(4, "little"), (1000).to_bytes(4, "little"))
    tracemalloc.start()
    try:
        with pytest.raises(Unfit):
            subtitle_in(false, season=None, episode=None)
        assert tracemalloc.get_traced_memory()[1] < 5_000_000
    finally:
        tracemalloc.stop()


def test_encrypted_cut_off_and_other_kinds() -> None:
    whole = packed({"film.srt": b"text"})
    marked = bytearray(whole)
    marked[whole.index(b"PK\x01\x02") + 8] |= 1
    for content in (bytes(marked), whole[:-30], b"PK\x03\x04", b"Rar!\x1a\x07", b""):
        with pytest.raises(Unfit):
            subtitle_in(content, season=None, episode=None)
    with pytest.raises(Unfit):
        subtitle_in(packed({"film.srt": b"text"}, zipfile.ZIP_LZMA), season=None, episode=None)
