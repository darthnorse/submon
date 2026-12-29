import threading
from pathlib import Path
from time import monotonic

from submon.media import CONTAINERS, MediaError, MediaInfo, Part, file_url, probe
from submon.process import ToolError, ToolTimeout, run_tool

_THREADS = "2"
"""The media server may be playing something on the same machine."""
_MOST_PIXELS = 8192 * 4320
_MEMORY = 2_000_000_000
"""Bytes. Pictures of 8K with ten bits took 1.2 GB, and 4K 0.4 GB. FFmpeg goes on without the pictures it has
no room for, so this must not be tight."""
_LINES = r"min(480\,ih)"
_PICTURE = f"scale=trunc({_LINES}*dar/2)*2:trunc({_LINES}/2)*2,setsar=1,format=yuv420p"


def make_clip(
    video: Path,
    info: MediaInfo,
    audio_track: int | None,
    start: float,
    seconds: float,
    target: Path,
    *,
    timeout: float,
    cancel: threading.Event | None = None,
) -> None:
    """An MP4 that every browser plays. `start` counts from the first picture, as the times of subtitles do.

    Raises MediaError, ToolTimeout and Cancelled."""
    deadline = monotonic() + timeout
    part = Part.of(info, start)
    command = ["ffmpeg", "-v", "error", "-nostdin", "-y", "-filter_threads", _THREADS, "-threads", _THREADS]
    command += [*part.options, "-max_pixels", str(_MOST_PIXELS)]
    command += ["-format_whitelist", CONTAINERS, "-i", file_url(video)]
    # The capital V leaves out covers.
    command += ["-map", "0:V:0", "-vf", f"{part.picture},{_PICTURE}"]
    command += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "26", "-maxrate", "3M", "-bufsize", "6M"]
    # The filters lose the rate of the pictures. FFmpeg then assumes 1000 a second and names a level for 8K,
    # which a decoder in hardware can refuse.
    command += ["-level:v", "4.0"]
    # Without reordered pictures, no player has to make up for their delay.
    command += ["-bf", "0", "-threads", _THREADS]
    if audio_track is not None:
        command += ["-map", f"0:a:{audio_track}", "-af", part.sound]
        command += ["-c:a", "aac", "-b:a", "128k", "-ac", "2", "-ar", "48000"]
    command += ["-sn", "-dn", "-map_metadata", "-1", "-map_chapters", "-1", "-movflags", "+faststart"]
    # FFmpeg puts an average bit rate of 0 there, and WebKit on Linux then stops after four pictures.
    command += ["-write_btrt", "0"]
    command += ["-t", str(seconds), "-f", "mp4", file_url(target)]
    try:
        run_tool(command, timeout=timeout, warnings_are_errors=False, cancel=cancel, memory=_MEMORY)
    except ToolTimeout:
        raise
    except ToolError as error:
        raise MediaError(str(error)) from None
    # FFmpeg also ends well when it found nothing to write.
    if not probe(target, timeout=max(1.0, deadline - monotonic()), cancel=cancel).has_picture:
        raise MediaError("the clip has no picture")
