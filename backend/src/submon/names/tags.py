import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum, auto
from functools import cache
from typing import Literal

from babel import Locale, localedata
from babelfish import COUNTRIES, LANGUAGE_MATRIX

type Form = Literal["full", "sdh", "forced"]


@dataclass(frozen=True)
class Variant:
    name: str
    regions: frozenset[str]
    # Words that say the language as well as the variant.
    alone: tuple[str, ...]
    # Words that say the variant only of a language already known.
    words: tuple[str, ...]


# "LA" is Laos, but release names use es-LA for Latin America.
_LATIN_AMERICA = "419 AR BO BZ CL CO CR CU DO EC GT HN LA MX NI PA PE PR PY SV US UY VE".split()  # noqa: SIM905

VARIANTS: dict[str, dict[str, Variant]] = {
    "es": {
        "es-ES": Variant(
            "European Spanish",
            frozenset({"ES"}),
            ("castellano", "castilian"),
            ("european", "spain", "españa"),
        ),
        "es-419": Variant(
            "Latin American Spanish",
            frozenset(_LATIN_AMERICA),
            ("latino", "latam", "latinoamericano", "latinoamérica", "hispanoamérica"),
            ("latin american", "latin america", "latin", "mexican", "mexico"),
        ),
    },
    "pt": {
        "pt-PT": Variant("European Portuguese", frozenset({"PT"}), (), ("european", "portugal", "iberian")),
        "pt-BR": Variant(
            "Brazilian Portuguese",
            frozenset({"BR"}),
            ("pob", "pb", "brazilian", "brasileiro"),
            ("brazil", "brasil"),
        ),
    },
    "fr": {
        "fr-FR": Variant("European French", frozenset({"FR"}), ("vff",), ("european", "france", "parisian")),
        "fr-CA": Variant(
            "Canadian French",
            frozenset({"CA"}),
            ("vfq",),
            ("canadian", "canadien", "canada", "quebec", "québécois"),
        ),
    },
    "zh": {
        "zh-Hans": Variant(
            "Simplified Chinese", frozenset({"CN", "SG"}), ("chs", "简体", "简中"), ("simplified",)
        ),
        "zh-Hant": Variant(
            "Traditional Chinese",
            frozenset({"TW", "HK", "MO"}),
            ("cht", "zt", "繁體", "繁体", "繁中"),
            ("traditional", "taiwan", "hong kong"),
        ),
    },
}

_CODE_ALIASES = {
    "no": "nb",
    "nor": "nb",
    "cmn": "zh",
    "fil": "tl",
    "iw": "he",
    "jw": "jv",
    "scr": "hr",
    "scc": "sr",
    "pob": "pt-BR",
    "pb": "pt-BR",
    "chs": "zh-Hans",
    "cht": "zh-Hant",
    "zt": "zh-Hant",
}
# Dolby Vision, special edition, "subtitles" and telesync, as often as they are languages.
_ALSO_RELEASE_WORDS = frozenset({"dv", "se", "st", "ts"})
_NOT_A_LANGUAGE = frozenset({"und", "mul", "mis", "zxx"})
# Where the code table's English name is not what people call the language.
_ENGLISH_NAMES = {
    "el": "Greek",
    "km": "Khmer",
    "ky": "Kyrgyz",
    "ne": "Nepali",
    "or": "Odia",
    "pa": "Punjabi",
    "ps": "Pashto",
    "ug": "Uyghur",
    "yue": "Cantonese",
}
_OTHER_NAMES = {
    "norwegian": "nb",
    "norsk": "nb",
    "bokmål": "nb",
    "nynorsk": "nn",
    "farsi": "fa",
    "flemish": "nl",
    "vlaams": "nl",
    "mandarin": "zh",
    "tagalog": "tl",
    "filipino": "tl",
}

_TAG = re.compile(r"[A-Za-z]{2,3}(?:[-_][A-Za-z0-9]{1,8})*")
_SCRIPTS = frozenset({"hans", "hant", "latn", "cyrl", "arab"})
_SEPARATORS = re.compile(r"[\s.\[\](){}+,&|]+")
_PHRASE_WORDS = 3


def _codes() -> tuple[dict[str, str], frozenset[str]]:
    """Every code of a language, and the languages SubMon names: those of ISO 639-1 and 639-2."""
    codes: dict[str, str] = {}
    known = set()
    for language in LANGUAGE_MATRIX:
        if language.alpha3 in _NOT_A_LANGUAGE:
            continue
        base = language.alpha2 or language.alpha3
        base = _CODE_ALIASES.get(base, base)
        for code in (language.alpha2, language.alpha3, language.alpha3b, language.alpha3t):
            if code:
                codes[code] = base
        # Most other three-letter codes are ordinary words, such as "web".
        if language.alpha2 or language.alpha3b or language.alpha3 == "yue":
            known.add(base)
    return codes | _CODE_ALIASES, frozenset(known)


_ANY_CODE, _KNOWN = _codes()
_ENGLISH = {
    base: _ENGLISH_NAMES.get(base) or language.name.partition(" (")[0]
    for language in LANGUAGE_MATRIX
    if (base := language.alpha2 or language.alpha3) in _KNOWN
}


def known_languages() -> list[str]:
    return sorted(_KNOWN)


def normalize(tag: str) -> str | None:
    tag = tag.strip()
    if alias := _CODE_ALIASES.get(tag.lower()):
        return alias
    if not _TAG.fullmatch(tag):
        return None
    code, *subtags = re.split("[-_]", tag.lower())
    base = _ANY_CODE.get(code)
    if base is None:
        return None
    variants = VARIANTS.get(base, {})
    for subtag in subtags:
        if f"{base}-{subtag.title()}" in variants:
            return f"{base}-{subtag.title()}"
    for subtag in subtags:
        for variant, entry in variants.items():
            if subtag.upper() in entry.regions:
                return variant
    return base


def display_name(tag: str) -> str:
    base = tag.partition("-")[0]
    if tag in VARIANTS.get(base, {}):
        return VARIANTS[base][tag].name
    if tag not in _ENGLISH:
        return tag
    return f"{_ENGLISH[tag]}, region unknown" if tag in VARIANTS else _ENGLISH[tag]


class Kind(Enum):
    LANGUAGE = auto()
    # A code not to be trusted beside words SubMon does not know.
    RARE_LANGUAGE = auto()
    VARIANT = auto()
    SDH = auto()
    FORCED = auto()
    SIGNS = auto()
    FULL = auto()
    HI = auto()
    NOISE = auto()
    UNKNOWN = auto()


@dataclass(frozen=True)
class Word:
    kind: Kind
    text: tuple[str, ...]
    # The language; for a variant word, the language it names when it is not describing another.
    language: str | None = None
    variants: tuple[str, ...] = ()


_MARKERS = {
    Kind.SDH: (
        "sdh",
        "cc",
        "hearing impaired",
        "hard of hearing",
        "closed captions",
        "deaf",
        "sordos",
        "malentendants",
    ),
    Kind.FORCED: ("forced", "forcés", "forzados", "forzado"),
    Kind.SIGNS: ("signs", "songs"),
    Kind.FULL: ("full", "complete", "dialogue", "dialog"),
    Kind.NOISE: ("sub", "subs", "subtitle", "subtitles", "dub", "dubbed", "default", "srt"),
}


def fold(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    return "".join(character for character in decomposed if not unicodedata.combining(character))


def _phrase(text: str) -> tuple[str, ...]:
    return tuple(fold(part) for part in re.split(r"[\s\-_]+", text) if part)


@cache
def _phrases() -> dict[tuple[str, ...], Word]:
    """Language names in English and in the language itself, variant words and form words."""
    names: dict[str, str] = {}
    for base in sorted(_KNOWN, key=lambda code: (len(code), code)):
        own = Locale(base).get_display_name() if localedata.exists(base) else None
        for name in (_ENGLISH[base], (own or "").partition(" (")[0]):
            # Very short names are mostly release words or rare languages' codes.
            plain = fold(name or "")
            short = plain.isascii() and len(plain) < (3 if len(base) == 2 else 4)
            if plain and not short and _ANY_CODE.get(plain, base) == base:
                names.setdefault(name, base)
    names |= _OTHER_NAMES
    phrases = {_phrase(name): Word(Kind.LANGUAGE, (), base) for name, base in names.items()}

    described: dict[str, list[str]] = {}
    for base, variants in VARIANTS.items():
        for tag, variant in variants.items():
            for word in variant.words:
                described.setdefault(word, []).append(tag)
            for word in variant.alone:
                phrases[_phrase(word)] = Word(Kind.LANGUAGE, (), base, (tag,))
    for word, tags in described.items():
        other = phrases.get(_phrase(word))
        phrases[_phrase(word)] = Word(Kind.VARIANT, (), other.language if other else None, tuple(tags))

    for kind, markers in _MARKERS.items():
        phrases |= {_phrase(marker): Word(kind, ()) for marker in markers}
    return phrases


def read_words(text: str, *, negation_needs_hyphen: bool = False) -> list[Word]:
    """Splits a title, or the end of a file name, into what each word says."""
    parts: list[str] = []
    joiners: list[str] = []
    for chunk in _SEPARATORS.split(unicodedata.normalize("NFC", text)):
        joiner = ""
        for piece in re.split("([-_])", chunk):
            if piece in ("-", "_"):
                joiner = piece
            elif piece:
                parts.append(piece)
                joiners.append(joiner if parts[:-1] else "")
                joiner = ""
    folded = [fold(part) for part in parts]

    words: list[Word] = []
    start = 0
    while start < len(parts):
        word, end = _read_at(parts, folded, joiners, start)
        # A release group hangs on the release word before it: "x264-SE".
        if joiners[start] == "-" and words and words[-1].kind is Kind.UNKNOWN:
            word, end = Word(Kind.UNKNOWN, ()), start + 1
        negated = folded[start] in ("non", "not") and start + 1 < len(parts)
        if negated and (not negation_needs_hyphen or joiners[start + 1] == "-"):
            after, after_end = _read_at(parts, folded, joiners, start + 1)
            if after.kind in (Kind.SDH, Kind.FORCED):
                word, end = Word(Kind.NOISE, ()), after_end
        words.append(Word(word.kind, tuple(parts[start:end]), word.language, word.variants))
        start = end
    return words


def _read_at(parts: Sequence[str], folded: list[str], joiners: list[str], start: int) -> tuple[Word, int]:
    code = parts[start].lower()
    if code in _ANY_CODE:
        end = start + 1
        while end < len(parts) and joiners[end] and _is_subtag(folded[end]):
            end += 1
        tag = normalize("-".join(parts[start:end])) if end > start + 1 else None
        if tag:
            base = tag.partition("-")[0]
            if base in _KNOWN:
                return Word(Kind.LANGUAGE, (), base, (tag,) if tag != base else ()), end

    for end in range(min(len(parts), start + _PHRASE_WORDS), start, -1):
        if word := _phrases().get(tuple(folded[start:end])):
            return word, end

    if code == "hi":
        return Word(Kind.HI, (), "hi"), start + 1
    alias = _CODE_ALIASES.get(code)
    if tag := alias or _ANY_CODE.get(code):
        base = tag.partition("-")[0]
        if base in _KNOWN:
            rare = code in _ALSO_RELEASE_WORDS or (len(base) == 3 and base != "yue")
            kind = Kind.RARE_LANGUAGE if rare else Kind.LANGUAGE
            return Word(kind, (), base, (tag,) if tag != base else ()), start + 1
    # Chinese and Japanese titles run words together.
    for phrase, word in _phrases().items():
        if word.variants and not phrase[0].isascii() and phrase[0] in folded[start]:
            return word, start + 1
    return Word(Kind.UNKNOWN, ()), start + 1


def _is_subtag(part: str) -> bool:
    if part in _SCRIPTS or part == "419":
        return True
    # "cc" is also a country, the Cocos Islands.
    return part.upper() in COUNTRIES and (part,) not in _phrases()


def form_from(words: Sequence[Word], *, hi: bool) -> Form:
    kinds = {word.kind for word in words}
    if Kind.FORCED in kinds or (Kind.SIGNS in kinds and Kind.FULL not in kinds):
        return "forced"
    return "sdh" if hi or Kind.SDH in kinds else "full"


def form_of(title: str | None, *, forced: bool, hearing_impaired: bool) -> Form:
    words = read_words(title or "")
    stated = form_from(words, hi=any(word.kind is Kind.HI for word in words[1:]))
    if forced or stated == "forced":
        return "forced"
    return "sdh" if hearing_impaired else stated


def region_from_title(language: str, title: str | None) -> str:
    variants = VARIANTS.get(language, {})
    stated = {tag for word in read_words(title or "") for tag in word.variants if tag in variants}
    return stated.pop() if len(stated) == 1 else language
