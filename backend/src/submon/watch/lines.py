import tempfile
import threading
from pathlib import Path
from time import monotonic

from submon.language import Line, shown_lines
from submon.media import CONTAINERS, EXTRACT_AS, MediaError, MediaInfo, file_url, run_media_tool
from submon.process import Cancelled

_BEFORE = 30.0
"""Seconds. No line of speech is there for longer."""
_AFTER = 15.0
"""Seconds. FFmpeg can put a line into a Matroska file 13 s behind the pictures it belongs to."""

# A file from a stranger can have millions of lines there, and what is found stays in memory with the clip.
_MOST_TRACKS = 60
_MOST_BYTES = 1_000_000
"""Of the text of one track. Signs that move with the picture take hundreds of thousands."""
_MOST_LINES = 1_000
_MOST_CHARACTERS = 100_000


def lines_near(
    video: Path,
    info: MediaInfo,
    start: float,
    seconds: float,
    *,
    timeout: float,
    cancel: threading.Event,
) -> dict[int, list[Line]]:
    """What the texts inside a video show during a part of it, by the index of the track. `start` counts from
    the first picture, as the times of the lines do. A track with far more than anybody can read is left out.

    Raises MediaError and Cancelled."""
    deadline = monotonic() + timeout
    tracks = [track for track in info.subtitles if track.is_extractable][:_MOST_TRACKS]
    if not tracks:
        return {}
    begin = max(0.0, info.video_start + start - _BEFORE)
    end = info.video_start + start + seconds + _AFTER
    with tempfile.TemporaryDirectory() as scratch:
        folder = Path(scratch)
        # A link has no name that would have to be quoted.
        (folder / "video").symlink_to(video.absolute())
        parts = folder / "parts"
        # With -ss and -to, FFmpeg reads on to the end when a track has no later line.
        parts.write_text(f"ffconcat version 1.0\nfile 'video'\ninpoint {begin:.6f}\noutpoint {end:.6f}\n")
        command = ["ffmpeg", "-v", "error", "-nostdin", "-copyts"]
        command += ["-format_whitelist", f"concat,{CONTAINERS}", "-f", "concat", "-safe", "0"]
        command += ["-i", file_url(parts)]
        offset = f"{begin - info.video_start:.6f}"
        files: dict[int, Path] = {}
        for track in tracks:
            # As another kind, a drawing would become a text, and one line in an old encoding fail all tracks.
            suffix, codec = EXTRACT_AS[track.codec]
            files[track.index] = folder / f"{track.index}{suffix}"
            command += ["-map", f"0:{track.index}", "-c:s", codec, "-output_ts_offset", offset]
            command += ["-fs", str(_MOST_BYTES), file_url(files[track.index])]
        run_media_tool(command, timeout=timeout, cancel=cancel)
        found: dict[int, list[Line]] = {}
        for index, file in files.items():
            if cancel.is_set():
                raise Cancelled
            if monotonic() > deadline:
                raise MediaError("the texts took too long to read")
            if file.stat().st_size >= _MOST_BYTES:
                continue
            lines = [
                line
                for line in shown_lines(file.read_bytes())
                if line.start < start + seconds and line.end > start
            ]
            if len(lines) <= _MOST_LINES and sum(len(line.text) for line in lines) <= _MOST_CHARACTERS:
                found[index] = lines
        return found
