"""The one subtitle that fits, out of a ZIP file. It is opened in memory, and no name in it becomes a path."""

import io
import re
import zipfile
import zlib
from struct import error as StructError

MOST_ENTRIES = 200
LARGEST = 5_000_000
MOST_PACKED = 100
"""How many times larger a file may become. Subtitles become about three times as large."""
_ENTRY = b"PK\x01\x02"
_ENDINGS = (".srt", ".ass", ".ssa", ".vtt", ".sub")
_METHODS = (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)

_MORE = r"(?:[ ._]?-?[ ._]?e\d{1,3}(?!\d)|-\d{1,3}(?![0-9a-z]))*"
_SEASON_EPISODE = re.compile(rf"(?<![0-9a-z])s(\d{{1,2}})[ ._-]?(e\d{{1,3}}(?!\d){_MORE})", re.IGNORECASE)
_CROSS = re.compile(r"(?<![0-9a-z])(\d{1,2})(x\d{2,3}(?!\d)(?:[x-]\d{2,3}(?![0-9a-z]))*)", re.IGNORECASE)


class Unfit(Exception):
    """Nothing in it is surely the right one, or it is not safe to open."""


def subtitle_in(
    content: bytes, *, season: int | None, episode: int | None, whole_season: bool = False
) -> bytes:
    """The only subtitle of a film, or the one whose name says this episode and no other. Raises Unfit."""
    # Before zipfile makes an object of each, as a small file can list very many.
    if content.count(_ENTRY) > MOST_ENTRIES:
        raise Unfit("too many files")
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            chosen = _choose(archive.infolist(), season, episode, whole_season=whole_season)
            if chosen.flag_bits & 1 or chosen.compress_type not in _METHODS:
                raise Unfit("encrypted or packed in an unusual way")
            if chosen.file_size > min(LARGEST, MOST_PACKED * chosen.compress_size):
                raise Unfit("too large")
            # Without a number all is unpacked first, whatever size it says it has.
            with archive.open(chosen) as file:
                return file.read(chosen.file_size)
    except (
        *(zipfile.BadZipFile, zlib.error, StructError, EOFError, OSError),
        *(RuntimeError, ValueError, OverflowError),
    ):
        raise Unfit("not a ZIP file that can be read") from None


def _choose(
    entries: list[zipfile.ZipInfo], season: int | None, episode: int | None, *, whole_season: bool
) -> zipfile.ZipInfo:
    named = {
        entry: name
        for entry in entries
        # What macOS adds has the same ending.
        if (name := re.split(r"[\\/]", entry.filename)[-1]).lower().endswith(_ENDINGS) and name[:2] != "._"
    }
    fits = list(named)
    if episode is not None:
        said = {entry: _episodes(name) for entry, name in named.items()}
        fits = [entry for entry, episodes in said.items() if episodes == {(season, episode)}]
        if not fits and not whole_season and len(said) == 1:
            fits = [entry for entry, episodes in said.items() if not episodes]
    if len(fits) != 1:
        raise Unfit(f"{len(fits)} files fit")
    return fits[0]


def _episodes(name: str) -> set[tuple[int, int]]:
    return {
        (int(season), int(number))
        for pattern in (_SEASON_EPISODE, _CROSS)
        for season, numbers in pattern.findall(name)
        for number in re.findall(r"\d+", numbers)
    }
