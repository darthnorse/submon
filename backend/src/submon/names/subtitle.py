from collections.abc import Sequence
from dataclasses import dataclass

from babelfish import Language

from submon.extensions import VIDEOS
from submon.kinds import Form, Match
from submon.names.fold import same_name
from submon.names.tags import (
    COUNTRY_CODES,
    RELEASE_CODES,
    VARIANTS,
    Kind,
    Word,
    base_of,
    form_from,
    read_words,
    without_last,
)

_AFTER_STEM = ".-_ "
# Plex takes "hi.sdh" for Southern Kurdish, and Jellyfin takes "ga" for a language of Ghana.
_MISREAD = frozenset({"hi", "ga"})
# Jellyfin shows no language for these two unless the plain one follows.
_UNKNOWN_REGIONS = frozenset({"es-ES", "fr-FR"})


@dataclass(frozen=True)
class SubtitleName:
    match: Match
    videos: tuple[str, ...]
    language: str | None
    form: Form
    unread: tuple[str, ...]


def parse_subtitle(name: str, videos: Sequence[str]) -> SubtitleName:
    """Reads a subtitle's file name; `videos` are the file names of the videos in its folder.

    Videos that share a name share the subtitle. When the match is not "exact", the language and form
    come from the end of the name and are only a suggestion for review.
    """
    stem = name.rpartition(".")[0]
    if found := _videos_of(stem, videos):
        matched, tail = found
        return SubtitleName(Match.EXACT, matched, *_read(read_words(tail, file_name=True)))
    only = tuple(videos) if len({stem_key(video) for video in videos}) == 1 else ()
    return SubtitleName(Match.POSSIBLE if only else Match.NONE, only, *_read_end(stem))


def suggest_name(video: str, language: str, form: Form, extension: str) -> str:
    """The name for a subtitle of `video`, given as a file name with or without its extension."""
    stem, _, suffix = video.rpartition(".")
    if not stem or suffix.lower() not in VIDEOS:
        stem = video
    return _named(stem, language, form, extension)


def example_name(name: str, language: str, form: Form, video: str | None = None) -> str:
    """The name of a subtitle with its language in it, when `name` does not say one and its video may not be
    known. What says the form at its end is replaced by SubMon's own word. Of the whole name of the video only
    its stem stays, as "ts" can be a language too."""
    stem, dot, ending = name.rpartition(".")
    if form != Form.FULL:
        stem = _without_marker(stem)
    if video and same_name(stem) == same_name(video):
        stem = _stem(video)
    return _named(stem, language, form, dot + ending)


def _named(stem: str, language: str, form: Form, extension: str) -> str:
    marker = "" if form == Form.FULL else f".{form}"
    return f"{stem}.{name_code(language)}{marker}{extension}"


def name_code(language: str) -> str:
    """What says this language in a file name, so that Plex, Jellyfin, Emby and SubMon all read it. A code
    that is also a country is replaced by one of three letters."""
    if language in COUNTRY_CODES or language in _MISREAD:
        return str(Language.fromalpha2(language).alpha3b)
    return f"{language}.{base_of(language)}" if language in _UNKNOWN_REGIONS else language


def _without_marker(stem: str) -> str:
    """Without the last word, when it says the form. One before it may belong to the title."""
    words = read_words(stem, file_name=True)
    if not words or words[-1].kind not in (Kind.SDH, Kind.FORCED, Kind.HI):
        return stem
    return without_last(stem, words[-1])


def _videos_of(stem: str, videos: Sequence[str]) -> tuple[tuple[str, ...], str] | None:
    """The videos with the longest name that begins the subtitle's name, and what follows it."""
    ends = [len(stem), *(i for i in range(len(stem) - 1, 0, -1) if stem[i] in _AFTER_STEM)]
    for end in ends:
        start = same_name(stem[:end])
        if matched := tuple(video for video in videos if stem_key(video) == start):
            return matched, stem[end:]
    return None


def stem_key(name: str) -> str:
    """Equal for files whose names differ only in their extension, letter case or Unicode form."""
    return same_name(_stem(name))


def _stem(video: str) -> str:
    return video.rpartition(".")[0] or video


def _read_end(stem: str) -> tuple[str | None, Form, tuple[str, ...]]:
    """Reads the known words that end a name no video begins."""
    words = read_words(stem, file_name=True)
    unknown = [index for index, word in enumerate(words) if word.kind is Kind.UNKNOWN]
    start = unknown[-1] + 1 if unknown else 0
    markers = (Kind.SDH, Kind.FORCED, Kind.SIGNS, Kind.HI)
    stated = any(word.is_code or word.kind in markers for word in words[start:])
    whole = all("".join(word.text).isdigit() for word in words[:start])
    return _read(words, start) if stated or whole else (None, Form.FULL, ())


def _doubtful(words: Sequence[Word]) -> set[int]:
    """The unknown words, and the codes after one that are more likely words like it."""
    doubtful: set[int] = set()
    # Counts say nothing either way, as in "DDP5.1.HI". A longer number may be part of a title.
    previous = None
    for index, word in enumerate(words):
        part_of_it = word.code and previous in doubtful and (word.spaced or word.code in RELEASE_CODES)
        if word.kind is Kind.UNKNOWN or part_of_it:
            doubtful.add(index)
        if word.kind is Kind.UNKNOWN or not "".join(word.text).isdecimal():
            previous = index
    return doubtful


def _read(words: Sequence[Word], start: int = 0) -> tuple[str | None, Form, tuple[str, ...]]:
    doubtful = _doubtful(words)
    # A language is believed only in the run of known words that ends the name.
    last_unknown = max((i for i, word in enumerate(words) if word.kind is Kind.UNKNOWN), default=-1)
    closing = {i for i in range(max(start, last_unknown + 1), len(words)) if i not in doubtful}
    # A rare code is too easily a word to be believed beside any unknown one.
    accepted = {
        i
        for i in closing
        if words[i].kind is Kind.LANGUAGE or (words[i].kind is Kind.RARE_LANGUAGE and last_unknown < 0)
    }

    # "hi" with no language before it is Hindi.
    for i in sorted(closing):
        if words[i].kind is Kind.HI and not any(other < i for other in accepted):
            accepted.add(i)

    languages: list[int] = []
    qualifiers: list[int] = []
    unread: list[int] = []
    form_words: list[Word] = []
    hearing_impaired = False
    for index in range(start, len(words)):
        word = words[index]
        match word.kind:
            case Kind.LANGUAGE | Kind.RARE_LANGUAGE:
                (languages if index in accepted else unread).append(index)
            case Kind.HI:
                # "hi" after a language means hearing impaired; otherwise it is Hindi.
                if any(words[i].kind is not Kind.COUNTRY for i in languages):
                    hearing_impaired = True
                else:
                    (languages if index in accepted else unread).append(index)
            case Kind.COUNTRY:
                beside = {index - 1, index + 1} & accepted
                (languages if beside else unread).append(index)
            case Kind.VARIANT:
                qualifiers.append(index)
            case Kind.UNKNOWN:
                unread.append(index)
            case Kind.SIGNS:
                # Before any language, "signs" and "songs" are more likely words of a title.
                if index in closing and languages:
                    form_words.append(word)
            case _:
                # A marker among or before unknown words is more likely part of a title.
                if index in closing:
                    form_words.append(word)

    stated = {words[i].language for i in languages}
    variants = {tag for i in languages for tag in words[i].variants}
    for index in qualifiers:
        word = words[index]
        described = {tag for tag in word.variants if base_of(tag) in stated}
        if described:
            variants |= described
        elif word.language and index in closing:
            languages.append(index)
            stated.add(word.language)
        else:
            unread.append(index)

    language = None
    if len(stated) == 1:
        base = next(iter(stated))
        matching = variants & VARIANTS.get(base or "", {}).keys()
        language = matching.pop() if len(matching) == 1 else base
    elif stated:
        unread += languages
    form = form_from(form_words, hi=hearing_impaired)
    return language, form, tuple(text for i in sorted(unread) for text in words[i].text)
