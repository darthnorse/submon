import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class SubSpec:
    content: str | bytes
    ext: str
    language: str | None
    default: bool = False
    forced: bool = False
    hearing_impaired: bool = False
    title: str | None = None


@dataclass(frozen=True)
class AudioSpec:
    language: str | None
    default: bool = False
    source: Path | None = None
    title: str | None = None


def _tags(selector: str, spec: AudioSpec | SubSpec) -> list[str]:
    flags = ["default"] if spec.default else []
    if isinstance(spec, SubSpec):
        flags += ["forced"] if spec.forced else []
        flags += ["hearing_impaired"] if spec.hearing_impaired else []
    args = [f"-disposition:{selector}", "+".join(flags) or "0"]
    if spec.language:
        args += [f"-metadata:s:{selector}", f"language={spec.language}"]
    if spec.title:
        args += [f"-metadata:s:{selector}", f"title={spec.title}"]
    return args


def make_media(
    path: Path, *, duration: float, audio: list[AudioSpec], subtitles: list[SubSpec], begins: float = 0
) -> Path:
    """`begins`: when the picture and the subtitles do, in seconds after the sound."""
    with tempfile.TemporaryDirectory() as scratch:
        late = ["-itsoffset", str(begins)]
        inputs = [*late, "-f", "lavfi", "-i", f"color=size=64x36:rate=1:duration={duration}"]
        maps = ["-map", "0:v"]
        tags: list[str] = []
        for n, track in enumerate(audio):
            if track.source:
                inputs += ["-i", str(track.source)]
            else:
                inputs += ["-f", "lavfi", "-i", f"sine=frequency={300 + 100 * n}:duration={duration}"]
            maps += ["-map", f"{n + 1}:a"]
            tags += _tags(f"a:{n}", track)
        for n, sub in enumerate(subtitles):
            file = Path(scratch) / f"{n}.{sub.ext}"
            file.write_bytes(sub.content.encode() if isinstance(sub.content, str) else sub.content)
            inputs += [*late, "-i", str(file)]
            maps += ["-map", f"{len(audio) + n + 1}:s"]
            tags += _tags(f"s:{n}", sub)
        subtitle_codec = "mov_text" if path.suffix == ".mp4" else "copy"
        codecs = ["-c:v", "mpeg4", "-c:a", "aac", "-ac", "1", "-c:s", subtitle_codec]
        command = ["ffmpeg", "-v", "error", "-y", *inputs, *maps, *codecs, *tags, f"file:{path.absolute()}"]
        subprocess.run(command, check=True, capture_output=True, timeout=300)
    return path
