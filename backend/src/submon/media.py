import json
import os
import resource
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any

MAX_OUTPUT_BYTES = 20_000_000

# FFmpeg picks a demuxer by content, so a playlist named .mkv could open files outside the library.
_CONTAINERS = "matroska,webm,mov,mp4,avi,mpegts,mpeg,asf,flv,ogg"

_TEXT_CODECS = frozenset(
    [
        "subrip",
        "ass",
        "ssa",
        "webvtt",
        "mov_text",
        "text",
        "microdvd",
        "sami",
        "realtext",
        "subviewer",
        "subviewer1",
        "mpl2",
        "jacosub",
        "stl",
        "pjs",
        "vplayer",
        "ttml",
        "hdmv_text_subtitle",
    ]
)
_IMAGE_CODECS = frozenset(["hdmv_pgs_subtitle", "dvd_subtitle", "dvb_subtitle", "xsub"])

_EXTRACT_AS = {
    "subrip": (".srt", "copy"),
    "ass": (".ass", "copy"),
    "ssa": (".ass", "copy"),
    "webvtt": (".vtt", "copy"),
    "mov_text": (".srt", "subrip"),
}


@dataclass(frozen=True)
class AudioTrack:
    index: int
    codec: str
    language: str | None
    default: bool
    title: str | None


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


@dataclass(frozen=True)
class MediaInfo:
    duration: float | None
    audio: tuple[AudioTrack, ...]
    subtitles: tuple[SubtitleTrack, ...]


class MediaError(Exception):
    pass


class NotTextTrack(MediaError):
    pass


def probe(path: Path, *, timeout: float = 30) -> MediaInfo:
    data = _probe_json(path, timeout=timeout)
    streams = data["streams"]
    duration = data.get("format", {}).get("duration")
    return MediaInfo(
        duration=float(duration) if duration else None,
        audio=tuple(_audio(s) for s in streams if s.get("codec_type") == "audio"),
        subtitles=tuple(_subtitle(s) for s in streams if s.get("codec_type") == "subtitle"),
    )


def extract_text(path: Path, track: SubtitleTrack, dest_dir: Path, *, timeout: float = 300) -> Path:
    if track.codec not in _EXTRACT_AS:
        raise NotTextTrack(f"{track.codec} cannot be extracted as text")
    suffix, codec = _EXTRACT_AS[track.codec]
    target = dest_dir / f"track-{track.index}{suffix}"
    # FFmpeg's default rebases on the earliest stream, often audio priming, which moves every cue.
    video_start = _video_start(_probe_json(path, timeout=timeout))
    with tempfile.TemporaryDirectory(dir=dest_dir) as scratch:
        partial = Path(scratch) / target.name
        command = ["ffmpeg", "-v", "error", "-nostdin", "-copyts"]
        command += ["-format_whitelist", _CONTAINERS, "-i", _url(path)]
        command += ["-map", f"0:{track.index}", "-c:s", codec]
        command += ["-output_ts_offset", str(-video_start), _url(partial)]
        _run(command, timeout=timeout)
        try:
            os.link(partial, target)
        except FileExistsError:
            raise MediaError(f"{target.name} already exists") from None
    return target


def _probe_json(path: Path, *, timeout: float) -> dict[str, Any]:
    command = ["ffprobe", "-v", "error", "-format_whitelist", _CONTAINERS]
    command += ["-of", "json", "-show_streams", "-show_format", _url(path)]
    with tempfile.TemporaryFile() as output:
        _run(command, timeout=timeout, stdout=output, warnings_are_errors=False)
        output.seek(0)
        try:
            data: dict[str, Any] = json.load(output)
        except ValueError:
            raise MediaError("ffprobe returned invalid JSON") from None
    if not data.get("streams"):
        raise MediaError("no streams found")
    return data


def _video_start(data: dict[str, Any]) -> float:
    videos = [s for s in data["streams"] if s.get("codec_type") == "video"]
    return float(videos[0].get("start_time", 0)) if videos else 0.0


def _url(path: Path) -> str:
    return f"file:{path.absolute()}"


def _run(
    command: list[str],
    *,
    timeout: float,
    stdout: IO[bytes] | int = subprocess.DEVNULL,
    warnings_are_errors: bool = True,
) -> None:
    with tempfile.TemporaryFile() as errors:
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=stdout, stderr=errors)
        try:
            resource.prlimit(process.pid, resource.RLIMIT_FSIZE, (MAX_OUTPUT_BYTES, MAX_OUTPUT_BYTES))
            status = process.wait(timeout)
        except subprocess.TimeoutExpired:
            raise MediaError(f"{command[0]} timed out after {timeout} s") from None
        finally:
            process.kill()
            process.wait()
        size = errors.seek(0, os.SEEK_END)
        # FFmpeg exits 0 after losing data to a truncated or damaged file; only stderr shows it.
        if status or (warnings_are_errors and size):
            errors.seek(max(0, size - 2000))
            detail = errors.read().decode(errors="replace").strip()
            for url in (part for part in command if part.startswith("file:")):
                detail = detail.replace(url, "<file>").replace(url.removeprefix("file:"), "<file>")
            raise MediaError(f"{command[0]} failed: {detail[-500:]}")


def _language(stream: dict[str, Any]) -> str | None:
    tag = stream.get("tags", {}).get("language")
    return None if tag in (None, "", "und") else str(tag)


def _flag(stream: dict[str, Any], name: str) -> bool:
    return bool(stream.get("disposition", {}).get(name))


def _audio(stream: dict[str, Any]) -> AudioTrack:
    return AudioTrack(
        index=stream["index"],
        codec=stream.get("codec_name", "unknown"),
        language=_language(stream),
        default=_flag(stream, "default"),
        title=stream.get("tags", {}).get("title"),
    )


def _subtitle(stream: dict[str, Any]) -> SubtitleTrack:
    return SubtitleTrack(
        index=stream["index"],
        codec=stream.get("codec_name", "unknown"),
        language=_language(stream),
        default=_flag(stream, "default"),
        forced=_flag(stream, "forced"),
        hearing_impaired=_flag(stream, "hearing_impaired"),
        title=stream.get("tags", {}).get("title"),
    )
