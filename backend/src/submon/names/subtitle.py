import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from submon.names.tags import VARIANTS, Form, Kind, Word, form_from, read_words

VIDEO_EXTENSIONS = frozenset("avi divx flv iso m2ts m4v mkv mov mp4 mpeg mpg ogm ogv ts vob webm wmv".split())  # noqa: SIM905
_AFTER_STEM = ".-_ "


@dataclass(frozen=True)
class SubtitleName:
    match: Literal["exact", "possible", "none"]
    video: str | None
    language: str | None
    form: str
    unread: tuple[str, ...]


def parse_subtitle(name: str, videos: Sequence[str]) -> SubtitleName:
    """Reads a subtitle's file name; `videos` are the file names of the videos in its folder."""
    stem = name.rpartition(".")[0]
    found = _video_of(stem, videos)
    if found is None:
        only = videos[0] if len(videos) == 1 else None
        return SubtitleName("possible" if only else "none", only, None, "full", ())
    video, tail = found
    language, form, unread = _read(tail)
    return SubtitleName("exact", video, language, form, unread)


def suggest_name(video: str, language: str, form: str, extension: str) -> str:
    """The name for a subtitle of `video`, given as a file name with or without its extension."""
    stem, _, suffix = video.rpartition(".")
    if not stem or suffix.lower() not in VIDEO_EXTENSIONS:
        stem = video
    marker = "" if form == "full" else f".{form}"
    return f"{stem}.{language}{marker}{extension}"


def _video_of(stem: str, videos: Sequence[str]) -> tuple[str, str] | None:
    """The video with the longest name that begins the subtitle's name, and what follows it."""
    ends = [len(stem), *(i for i in range(len(stem) - 1, 0, -1) if stem[i] in _AFTER_STEM)]
    ends.sort(reverse=True)
    stems = {_same(video.rpartition(".")[0] or video): video for video in sorted(videos, reverse=True)}
    for end in ends:
        if video := stems.get(_same(stem[:end])):
            return video, stem[end:]
    return None


def _same(text: str) -> str:
    return unicodedata.normalize("NFC", text).casefold()


def _read(tail: str) -> tuple[str | None, Form, tuple[str, ...]]:
    words = read_words(tail, negation_needs_hyphen=True)
    unknown = any(word.kind is Kind.UNKNOWN for word in words)
    languages: list[Word] = []
    qualifiers: list[Word] = []
    unread: list[Word] = []
    hearing_impaired = False
    for word in words:
        match word.kind:
            case Kind.LANGUAGE:
                languages.append(word)
            case Kind.RARE_LANGUAGE:
                (unread if unknown else languages).append(word)
            case Kind.HI:
                # "hi" after a language means hearing impaired; otherwise it is Hindi.
                if languages:
                    hearing_impaired = True
                else:
                    languages.append(word)
            case Kind.VARIANT:
                qualifiers.append(word)
            case Kind.UNKNOWN:
                unread.append(word)

    stated = {word.language for word in languages}
    variants = {tag for word in languages for tag in word.variants}
    for word in qualifiers:
        described = {tag for tag in word.variants if tag.partition("-")[0] in stated}
        if described:
            variants |= described
        elif word.language:
            languages.append(word)
            stated.add(word.language)
        else:
            unread.append(word)

    language = None
    if len(stated) == 1:
        base = next(iter(stated))
        matching = variants & VARIANTS.get(base or "", {}).keys()
        language = matching.pop() if len(matching) == 1 else base
    elif stated:
        unread += languages
    left = [word for word in words if word in unread]
    form = form_from(words, hi=hearing_impaired)
    return language, form, tuple(text for word in left for text in word.text)
