import tempfile
import threading
from pathlib import Path

from submon.language import Line, shown_lines
from submon.media import CONTAINERS, MediaError, MediaInfo, file_url
from submon.process import ToolError, run_tool

_BEFORE = 30.0
"""Seconds. No line of speech is there for longer."""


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
    the first picture, as the times of the lines do.

    Raises MediaError and Cancelled."""
    tracks = [track.index for track in info.subtitles if track.is_extractable]
    if not tracks:
        return {}
    begin = max(0.0, info.video_start + start - _BEFORE)
    end = info.video_start + start + seconds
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
        for track in tracks:
            command += ["-map", f"0:{track}", "-c:s", "srt", "-output_ts_offset", offset]
            command.append(file_url(folder / f"{track}.srt"))
        try:
            run_tool(command, timeout=timeout, cancel=cancel)
        except ToolError as error:
            raise MediaError(str(error)) from None
        return {
            track: [
                line
                for line in shown_lines((folder / f"{track}.srt").read_bytes())
                if line.start < start + seconds and line.end > start
            ]
            for track in tracks
        }
