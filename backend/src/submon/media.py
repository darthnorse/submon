import json
import os
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any

from submon.process import ToolError, run_tool

# FFmpeg picks a demuxer by content, so a playlist named .mkv could open files outside the library.
CONTAINERS = "matroska,webm,mov,mp4,avi,mpegts,mpeg,asf,flv,ogg"

EXTRACT_AS = {
    "subrip": (".srt", "copy"),
    "ass": (".ass", "copy"),
    "ssa": (".ass", "copy"),
    "webvtt": (".vtt", "copy"),
    "mov_text": (".srt", "subrip"),
}
_TEXT_CODECS = frozenset(EXTRACT_AS) | {"text", "ttml", "hdmv_text_subtitle"}
_LONGEST_TAG = 500
"""Characters kept of a title or language. The file decides how long they are."""
_IMAGE_CODECS = frozenset({"hdmv_pgs_subtitle", "dvd_subtitle", "dvb_subtitle", "xsub"})


def is_extractable(codec: str) -> bool:
    return codec in EXTRACT_AS


@dataclass(frozen=True)
class AudioTrack:
    index: int
    codec: str
    language: str | None
    default: bool
    title: str | None
    delay: float = 0.0


@dataclass(frozen=True)
class SubtitleTrack:
    index: int
    codec: str
    language: str | None
    default: bool
    forced: bool
    hearing_impaired: bool
    title: str | None

    @property
    def is_text(self) -> bool | None:
        if self.codec in _TEXT_CODECS:
            return True
        return False if self.codec in _IMAGE_CODECS else None

    @property
    def is_extractable(self) -> bool:
        return is_extractable(self.codec)


@dataclass(frozen=True)
class MediaInfo:
    duration: float | None
    audio: tuple[AudioTrack, ...]
    subtitles: tuple[SubtitleTrack, ...]
    problems: str | None = None
    """What FFprobe complained about while still answering, so tracks may be missing."""
    video_start: float = 0.0
    """The time in the file of the first picture, from which the times of subtitles count."""
    container: str = ""
    """As FFprobe names it."""
    has_picture: bool = False


_LATE_PICTURES = ("mpegts", "mpeg")
_LEAD = 10.0


@dataclass(frozen=True)
class Part:
    """How FFmpeg reads a part of a file, so that its picture and its sound begin at 0 together.

    By the times in the file itself: FFmpeg would otherwise count from the earliest of the tracks that are
    used, which was 1.5 s off for the sound of a transport stream."""

    options: tuple[str, ...]
    """Before the input."""
    picture: str
    sound: str
    """Filters."""

    @classmethod
    def of(cls, info: MediaInfo, start: float) -> Part:
        """`start` counts from the first picture."""
        begin = info.video_start + start
        # In these, the picture would be missing until the next key frame.
        seek = max(0.0, begin - (_LEAD if info.container in _LATE_PICTURES else 0.0))
        return cls(
            ("-copyts", "-seek_timestamp", "1", "-ss", f"{seek:.6f}"),
            f"trim=start={begin:.6f},setpts=PTS-{begin:.6f}/TB",
            f"atrim=start={begin:.6f},asetpts=PTS-{begin:.6f}/TB,aresample=async=1:first_pts=0",
        )


class MediaError(Exception):
    pass


class NotExtractable(MediaError):
    pass


def probe(path: Path, *, timeout: float = 30, cancel: threading.Event | None = None) -> MediaInfo:
    data, problems = _probe_json(path, timeout=timeout, cancel=cancel)
    streams = data["streams"]
    duration = data.get("format", {}).get("duration")
    video_start = _video_start(data)
    return MediaInfo(
        duration=float(duration) if duration else None,
        audio=tuple(_audio(s, video_start) for s in streams if s.get("codec_type") == "audio"),
        subtitles=tuple(_subtitle(s) for s in streams if s.get("codec_type") == "subtitle"),
        problems=problems or None,
        video_start=video_start,
        container=str(data.get("format", {}).get("format_name", "")),
        has_picture=bool(_pictures(data)),
    )


def extract_text(
    path: Path,
    track: SubtitleTrack,
    dest_dir: Path,
    *,
    timeout: float = 300,
    cancel: threading.Event | None = None,
) -> Path:
    if not track.is_extractable:
        raise NotExtractable(f"{track.codec} cannot be extracted as text")
    suffix, codec = EXTRACT_AS[track.codec]
    target = dest_dir / f"track-{track.index}{suffix}"
    # FFmpeg's default rebases on the earliest stream, often audio priming, which moves every cue.
    data, problems = _probe_json(path, timeout=timeout, cancel=cancel)
    if problems:
        raise MediaError("the video could not be read fully")
    video_start = _video_start(data)
    with tempfile.TemporaryDirectory(dir=dest_dir) as scratch:
        partial = Path(scratch) / target.name
        command = ["ffmpeg", "-v", "error", "-nostdin", "-copyts"]
        command += ["-format_whitelist", CONTAINERS, "-i", file_url(path)]
        command += ["-map", f"0:{track.index}", "-c:s", codec]
        command += ["-output_ts_offset", str(-video_start), file_url(partial)]
        run_media_tool(command, timeout=timeout, cancel=cancel)
        try:
            os.link(partial, target)
        except FileExistsError:
            raise MediaError(f"{target.name} already exists") from None
        except OSError as error:
            raise MediaError(f"cannot publish {target.name}: {error.strerror}") from None
    return target


def _probe_json(
    path: Path, *, timeout: float, cancel: threading.Event | None = None
) -> tuple[dict[str, Any], str]:
    command = ["ffprobe", "-v", "error", "-format_whitelist", CONTAINERS]
    command += ["-of", "json", "-show_streams", "-show_format", file_url(path)]
    with tempfile.TemporaryFile() as output:
        problems = run_media_tool(command, timeout=timeout, stdout=output, strict=False, cancel=cancel)
        output.seek(0)
        try:
            data: dict[str, Any] = json.load(output)
        except ValueError:
            raise MediaError("ffprobe returned invalid JSON") from None
    if not data.get("streams"):
        raise MediaError("no streams found")
    return data, problems


def _pictures(data: dict[str, Any]) -> list[dict[str, Any]]:
    return [s for s in data["streams"] if s.get("codec_type") == "video" and not _flag(s, "attached_pic")]


def _video_start(data: dict[str, Any]) -> float:
    videos = _pictures(data)
    return float(videos[0].get("start_time", 0)) if videos else 0.0


def file_url(path: Path) -> str:
    return f"file:{path.absolute()}"


def run_media_tool(
    command: list[str],
    *,
    timeout: float,
    stdout: IO[bytes] | None = None,
    strict: bool = True,
    cancel: threading.Event | None = None,
) -> str:
    try:
        return run_tool(command, timeout=timeout, stdout=stdout, warnings_are_errors=strict, cancel=cancel)
    except ToolError as error:
        raise MediaError(str(error)) from None


def _tag(stream: dict[str, Any], name: str) -> str | None:
    tag = stream.get("tags", {}).get(name)
    return None if tag is None else str(tag)[:_LONGEST_TAG]


def _language(stream: dict[str, Any]) -> str | None:
    tag = _tag(stream, "language")
    return None if tag in ("", "und") else tag


def _flag(stream: dict[str, Any], name: str) -> bool:
    return bool(stream.get("disposition", {}).get(name))


def _audio(stream: dict[str, Any], video_start: float) -> AudioTrack:
    return AudioTrack(
        index=stream["index"],
        codec=stream.get("codec_name", "unknown"),
        language=_language(stream),
        default=_flag(stream, "default"),
        title=_tag(stream, "title"),
        delay=float(stream.get("start_time", video_start)) - video_start,
    )


def _subtitle(stream: dict[str, Any]) -> SubtitleTrack:
    return SubtitleTrack(
        index=stream["index"],
        codec=stream.get("codec_name", "unknown"),
        language=_language(stream),
        default=_flag(stream, "default"),
        forced=_flag(stream, "forced"),
        hearing_impaired=_flag(stream, "hearing_impaired"),
        title=_tag(stream, "title"),
    )
