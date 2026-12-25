from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from gen.media import AudioSpec, SubSpec, make_media
from gen.subtitles import make_cues, make_pgs, to_srt


@dataclass(frozen=True)
class MediaSpec:
    duration: float = 5
    audio: list[AudioSpec] = field(default_factory=list)
    subtitles: list[SubSpec] = field(default_factory=list)


def make_library(folder: Path, spec: Mapping[str, bytes | MediaSpec]) -> Path:
    for name, content in spec.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            make_media(path, duration=content.duration, audio=content.audio, subtitles=content.subtitles)
    return folder


def die_hard(folder: Path) -> Path:
    """A movie with English text and Latin American Spanish pictures inside, and Swedish beside it."""
    english, swedish = (make_cues(language, count=40, seed=1) for language in ("en", "sv"))
    video = MediaSpec(
        duration=max(english[-1].end, swedish[-1].end) + 2,
        audio=[AudioSpec("eng", default=True)],
        subtitles=[
            SubSpec(to_srt(english), "srt", "eng", default=True),
            SubSpec(make_pgs(), "sup", "spa", title="Spanish (Latin America)"),
        ],
    )
    name = "Die Hard (1988)/Die Hard (1988)"
    return make_library(folder, {f"{name}.mkv": video, f"{name}.sv.srt": to_srt(swedish).encode()})
