import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from babelfish import Language

from submon.names.tags import CLEAR_CODES, COUNTRY_CODES, VARIANTS, Form, Kind, Word, form_from, read_words

VIDEO_EXTENSIONS = frozenset("avi divx flv iso m2ts m4v mkv mov mp4 mpeg mpg ogm ogv ts vob webm wmv".split())  # noqa: SIM905
_AFTER_STEM = ".-_ "


@dataclass(frozen=True)
class SubtitleName:
    match: Literal["exact", "possible", "none"]
    videos: tuple[str, ...]
    language: str | None
    form: str
    unread: tuple[str, ...]


def parse_subtitle(name: str, videos: Sequence[str]) -> SubtitleName:
    """Reads a subtitle's file name; `videos` are the file names of the videos in its folder.

    Videos that share a name share the subtitle. When the match is not "exact", the language and form
    come from the end of the name and are only a suggestion for review.
    """
    stem = name.rpartition(".")[0]
    if found := _videos_of(stem, videos):
        matched, tail = found
        return SubtitleName("exact", matched, *_read(read_words(tail, file_name=True)))
    only = tuple(videos) if len({_same(_stem(video)) for video in videos}) == 1 else ()
    return SubtitleName("possible" if only else "none", only, *_read_end(stem))


def suggest_name(video: str, language: str, form: str, extension: str) -> str:
    """The name for a subtitle of `video`, given as a file name with or without its extension."""
    stem, _, suffix = video.rpartition(".")
    if not stem or suffix.lower() not in VIDEO_EXTENSIONS:
        stem = video
    if language in COUNTRY_CODES:
        language = Language.fromalpha2(language).alpha3
    marker = "" if form == "full" else f".{form}"
    return f"{stem}.{language}{marker}{extension}"


def _videos_of(stem: str, videos: Sequence[str]) -> tuple[tuple[str, ...], str] | None:
    """The videos with the longest name that begins the subtitle's name, and what follows it."""
    ends = [len(stem), *(i for i in range(len(stem) - 1, 0, -1) if stem[i] in _AFTER_STEM)]
    for end in ends:
        start = _same(stem[:end])
        if matched := tuple(video for video in videos if _same(_stem(video)) == start):
            return matched, stem[end:]
    return None


def _stem(video: str) -> str:
    return video.rpartition(".")[0] or video


def _same(text: str) -> str:
    return unicodedata.normalize("NFC", text).casefold()


def _read_end(stem: str) -> tuple[str | None, Form, tuple[str, ...]]:
    """Reads the known words that end a name no video begins."""
    words = read_words(stem, file_name=True)
    unknown = [index for index, word in enumerate(words) if word.kind is Kind.UNKNOWN]
    start = unknown[-1] + 1 if unknown else 0
    markers = (Kind.SDH, Kind.FORCED, Kind.SIGNS, Kind.HI)
    stated = any(word.is_code or word.kind in markers for word in words[start:])
    whole = all("".join(word.text).isdigit() for word in words[:start])
    return _read(words, start) if stated or whole else (None, "full", ())


def _doubtful(words: Sequence[Word]) -> set[int]:
    """The unknown words and the language words that cannot be believed beside them."""
    doubtful = {i for i, word in enumerate(words) if word.kind is Kind.UNKNOWN}
    any_unknown = bool(doubtful)
    # A word that is not believed casts the same doubt on its neighbours as an unknown one.
    while found := {
        i for i in range(len(words)) if i not in doubtful and not _trusted(words, i, doubtful, any_unknown)
    }:
        doubtful |= found
    return doubtful


def _trusted(words: Sequence[Word], index: int, doubtful: set[int], any_unknown: bool) -> bool:
    word = words[index]
    if word.kind not in (Kind.LANGUAGE, Kind.RARE_LANGUAGE, Kind.HI) or word.paired:
        return True
    before, after = index - 1 in doubtful, index + 1 in doubtful
    # After a language "hi" says hearing impaired, whatever follows it.
    if word.kind is Kind.HI and index and words[index - 1].kind is Kind.LANGUAGE and not before:
        return True
    if word.kind is Kind.RARE_LANGUAGE:
        return not any_unknown
    if word.code is None:
        return not after
    if word.code in CLEAR_CODES:
        # "es" is also a German word, which begins titles.
        return not (after and word.code == "es")
    return not (before or after)


def _read(words: Sequence[Word], start: int = 0) -> tuple[str | None, Form, tuple[str, ...]]:
    kinds = (Kind.LANGUAGE, Kind.RARE_LANGUAGE)
    doubtful = _doubtful(words)
    accepted = {i for i in range(start, len(words)) if words[i].kind in kinds and i not in doubtful}
    # Languages in the run of known words that ends a name outweigh those among the release words.
    last_unknown = max((i for i, word in enumerate(words) if word.kind is Kind.UNKNOWN), default=-1)
    if any(i > last_unknown for i in accepted):
        accepted = {i for i in accepted if i > last_unknown}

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
                if languages:
                    hearing_impaired = True
                else:
                    (unread if index in doubtful else languages).append(index)
            case Kind.COUNTRY:
                beside = {index - 1, index + 1} & accepted
                (languages if beside else unread).append(index)
            case Kind.VARIANT:
                qualifiers.append(index)
            case Kind.UNKNOWN:
                unread.append(index)
            case Kind.SIGNS:
                # Before any language, "signs" and "songs" are more likely words of a title.
                if languages:
                    form_words.append(word)
            case _:
                form_words.append(word)

    stated = {words[i].language for i in languages}
    variants = {tag for i in languages for tag in words[i].variants}
    for index in qualifiers:
        word = words[index]
        described = {tag for tag in word.variants if tag.partition("-")[0] in stated}
        if described:
            variants |= described
        elif word.language and index + 1 not in doubtful:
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
