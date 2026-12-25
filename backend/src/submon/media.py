import json
import subprocess
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

MAX_PROBE_BYTES = 10_000_000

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
    is_text: bool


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
    with tempfile.TemporaryFile() as output:
        _run(
            ["ffprobe", "-v", "error", "-of", "json", "-show_streams", "-show_format", _url(path)],
            timeout=timeout,
            stdout=output,
        )
        if output.tell() > MAX_PROBE_BYTES:
            raise MediaError("ffprobe output is too large")
        output.seek(0)
        try:
            data = json.load(output)
        except ValueError as error:
            raise MediaError("ffprobe returned invalid JSON") from error
    streams = data.get("streams", [])
    if not streams:
        raise MediaError("no streams found")
    duration = data.get("format", {}).get("duration")
    return MediaInfo(
        duration=float(duration) if duration else None,
        audio=tuple(_audio(s) for s in streams if s.get("codec_type") == "audio"),
        subtitles=tuple(_subtitle(s) for s in streams if s.get("codec_type") == "subtitle"),
    )


def extract_text(path: Path, track: SubtitleTrack, dest_dir: Path, *, timeout: float = 300) -> Path:
    if track.codec not in _EXTRACT_AS:
        raise NotTextTrack(f"{track.codec} is not a text subtitle format")
    suffix, codec = _EXTRACT_AS[track.codec]
    target = dest_dir / f"track-{track.index}{suffix}"
    if target.exists():
        raise MediaError(f"{target.name} already exists")
    command = ["ffmpeg", "-v", "error", "-nostdin", "-n", "-i", _url(path)]
    command += ["-map", f"0:{track.index}", "-c:s", codec, _url(target)]
    try:
        _run(command, timeout=timeout)
    except MediaError:
        target.unlink(missing_ok=True)
        raise
    return target


def _url(path: Path) -> str:
    return f"file:{path.absolute()}"


def _run(command: Sequence[str], *, timeout: float, stdout: Any = subprocess.DEVNULL) -> None:
    try:
        subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            stdout=stdout,
            stderr=subprocess.PIPE,
            timeout=timeout,
            check=True,
        )
    except subprocess.TimeoutExpired as error:
        raise MediaError(f"{command[0]} timed out after {timeout} s") from error
    except subprocess.CalledProcessError as error:
        detail = error.stderr.decode(errors="replace").strip()[-500:]
        raise MediaError(f"{command[0]} failed: {detail}") from error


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
    codec = stream.get("codec_name", "unknown")
    return SubtitleTrack(
        index=stream["index"],
        codec=codec,
        language=_language(stream),
        default=_flag(stream, "default"),
        forced=_flag(stream, "forced"),
        hearing_impaired=_flag(stream, "hearing_impaired"),
        title=stream.get("tags", {}).get("title"),
        is_text=codec in _EXTRACT_AS,
    )
