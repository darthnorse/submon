"""The example library that is shown to people."""

from collections import Counter
from pathlib import Path

from gen.household import MOVIES, SERIES, household, make_household


def test_household(tmp_path: Path) -> None:
    make_household(tmp_path)
    movies, series = household(tmp_path).libraries
    listed = [file for title in movies.titles for file in title.files]
    listed += [file for show in series.titles for episode in show.episodes for file in episode.files]
    made = {
        str(path.relative_to(tmp_path))
        for kind in (MOVIES, SERIES)
        for path in tmp_path.glob(f"{kind}/**/*.mkv")
    }
    assert len(listed) == len(set(listed)) > 700
    assert made - {file.removeprefix("/data/") for file in listed} == {f"{MOVIES}/Holiday 2019/Beach.mkv"}
    assert {file.removeprefix("/data/") for file in listed} <= made
    assert len({title.name for title in movies.titles}) == len(movies.titles)
    assert len(Counter((title.year or 0) // 10 for title in movies.titles)) == 10
    assert sum(file.stat().st_size for file in tmp_path.rglob("*") if file.is_file()) < 400_000_000
