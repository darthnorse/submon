import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass, replace
from enum import Enum, auto
from functools import cache

from babel import Locale, localedata
from babelfish import COUNTRIES, LANGUAGE_MATRIX

from submon.kinds import Form
from submon.language import detectable_languages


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
            ("latino", "latam", "latinoamericano", "latinoamérica", "hispanoamérica", "ea"),
            (
                "latin american",
                "latin america",
                "américa latina",
                "latin",
                "mexican",
                "mexico",
            ),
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
            ("cht", "zt", "zht", "繁體", "繁体", "繁中"),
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
    "zht": "zh-Hant",
    "ea": "es-419",
}
# Retired codes, read only from tags: in a file name "mo" is more likely a word.
_TAG_ALIASES = {"mo": "ro", "mol": "ro"}
# ISO 639-3 codes of the standard or dominant form of a language that has a code of its own, by SIL's table
# of macrolanguages. Read only from tags. Where no form stands for the whole, as in Kurdish, there is none.
_STANDARD_FORMS = {
    "als": "sq",
    "arb": "ar",
    "azj": "az",
    "ekk": "et",
    "gug": "gn",
    "khk": "mn",
    "lvs": "lv",
    "npi": "ne",
    "ory": "or",
    "pes": "fa",
    "plt": "mg",
    "swh": "sw",
    "uzn": "uz",
    "ydd": "yi",
    "zsm": "ms",
}
_NOT_A_LANGUAGE = frozenset({"und", "mul", "mis", "zxx"})
# Small languages whose two-letter code release names use for a country: Sweden, Brazil, Korea, Taiwan,
# Estonia, Slovenia, Belgium, Switzerland, Ireland, Saudi Arabia, Latin America, Colombia, Costa Rica,
# Venezuela, South Africa, Bosnia, Armenia and Malaysia. "ca" is left out: it is how Catalan is written.
COUNTRY_CODES = frozenset("se br kr tw ee si be ch ie sa la co cr ve za ba am my".split())  # noqa: SIM905
# Codes that are also words, release tags or the ends of site names. After an unknown word they say nothing.
RELEASE_CODES = frozenset({"am", "dv", "hi", "lt", "no", "st", "to", "ts"})
# Codes that number a part when a count follows: "pt.1", "Vol.2".
_PART_CODES = frozenset({"pt", "vol"})
# The written pairs of two languages' codes that are a language and its country.
_LOCALES = frozenset(
    {"es-AR", "es-SV", "es-LA", "fr-CA", "fr-BE", "nl-BE", "en-CA", "ca-ES"}
    | {"eu-ES", "sv-FI", "el-CY", "tr-CY", "sq-MK", "es-PA", "en-BE", "de-BE"}
)
# Country codes that release names also put after a language, separated by a dot.
_DOTTED_COUNTRIES = frozenset({"br", "tw"})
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
    "panjabi": "pa",
    "filipino": "tl",
}

_TAG = re.compile(r"[A-Za-z]{2,3}(?:[-_][A-Za-z0-9]{1,8})*")
_SCRIPTS = frozenset({"hans", "hant", "latn", "cyrl", "arab"})
_BETWEEN = r"\s.\[\](){}+,&|"
_SEPARATORS = re.compile(rf"([{_BETWEEN}]+)")
_PART = re.compile(rf"[^{_BETWEEN}_-]+")
# A closing bracket belongs to what is in front of it.
_BEFORE_A_PART = re.compile(rf"(?:(?![\])}}])[{_BETWEEN}_-])+$")
# Subliminal marks what kind of subtitle it saved: hearing impaired or foreign parts only.
_CATEGORIES = {"[hi]": ".sdh.", "[fo]": ".forced."}
_CATEGORY = re.compile(r"\[(?:hi|fo)\]", re.IGNORECASE)
_PHRASE_WORDS = 3
# No real tag has as many. Without a limit, a title of nothing but subtags is read again from each of them.
_MOST_SUBTAGS = 8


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
_DETECTED = detectable_languages()
_ENGLISH = {
    base: _ENGLISH_NAMES.get(base) or language.name.partition(" (")[0]
    for language in LANGUAGE_MATRIX
    if (base := language.alpha2 or language.alpha3) in _KNOWN
}


def base_of(tag: str) -> str:
    return tag.partition("-")[0]


def known_languages() -> list[str]:
    return sorted(_KNOWN)


def normalize(tag: str) -> str | None:
    tag = tag.strip()
    if alias := _CODE_ALIASES.get(tag.lower()) or _TAG_ALIASES.get(tag.lower()):
        return alias
    if not _TAG.fullmatch(tag):
        return None
    code, *subtags = re.split("[-_]", tag.lower())
    base = _STANDARD_FORMS.get(code) or _ANY_CODE.get(code)
    if base is None:
        return None
    variants = VARIANTS.get(base, {})
    for subtag in subtags:
        alias = _CODE_ALIASES.get(subtag)
        if alias in variants:
            return alias
        if f"{base}-{subtag.title()}" in variants:
            return f"{base}-{subtag.title()}"
    for subtag in subtags:
        for variant, entry in variants.items():
            if subtag.upper() in entry.regions:
                return variant
    return base


def language_name(base: str) -> str:
    return _ENGLISH.get(base, base)


def display_name(tag: str) -> str:
    """Of a subtitle's language, so that one without a region is told apart from its variants."""
    base = base_of(tag)
    if tag in VARIANTS.get(base, {}):
        return VARIANTS[base][tag].name
    return f"{language_name(tag)}, region unknown" if tag in VARIANTS else language_name(tag)


def plain_name(tag: str) -> str:
    """Of a language that somebody chose, where a region that is not stated is nothing to point out."""
    return language_name(tag) if tag in VARIANTS else display_name(tag)


class Kind(Enum):
    LANGUAGE = auto()
    # A code not to be trusted beside words SubMon does not know.
    RARE_LANGUAGE = auto()
    # A lone country code that is also a small language.
    COUNTRY = auto()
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
    # The code as written, when one word was read as a code.
    code: str | None = None
    # A code with its region or script.
    paired: bool = False
    # Written after a space or "_", as words of a sentence are.
    spaced: bool = False

    @property
    def is_code(self) -> bool:
        return self.paired or bool(self.code) or "".join(self.text).lower() in _CODE_ALIASES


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
    Kind.FORCED: ("forced", "foreign", "forcés", "forzados", "forzado"),
    Kind.SIGNS: ("signs", "songs"),
    Kind.FULL: ("full", "complete", "dialogue", "dialog"),
    Kind.NOISE: (
        "sub",
        "subs",
        "subtitle",
        "subtitles",
        "dub",
        "dubbed",
        "default",
        "srt",
        # Credits as Addic7ed and others write them.
        "orig",
        "updated",
        "synced",
        "utf8",
        "utf 8",
        "c",
        "addic7ed",
        "addic7ed com",
        "opensubtitles",
        "opensubtitles org",
    ),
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


def read_words(text: str, *, file_name: bool = False) -> list[Word]:
    """Splits a title, or the end of a file name, into what each word says."""
    parts: list[str] = []
    joiners: list[str] = []
    spaced: list[bool] = []
    text = _CATEGORY.sub(lambda found: _CATEGORIES[found[0].lower()], unicodedata.normalize("NFC", text))
    separator = ""
    for index, chunk in enumerate(_SEPARATORS.split(text)):
        if index % 2:
            separator = chunk
            continue
        joiner = ""
        for piece in re.split("([-_])", chunk):
            if piece in ("-", "_"):
                joiner = piece
            elif piece:
                spaced.append(joiner == "_" or (not joiner and separator.isspace()))
                joiners.append(joiner if parts else "")
                parts.append(piece)
                joiner = ""
    folded = [fold(part) for part in parts]
    # In a file name "no" is Norwegian, and only a hyphen ties "non" to what it cancels.
    negations = ("non", "not") if file_name else ("non", "not", "no")

    words: list[Word] = []
    start = 0
    while start < len(parts):
        word, end = _read_at(parts, folded, joiners, start)
        # A release group hangs on the release word before it: "x264-SE". A full name is still a name.
        hanging = joiners[start] == "-" and words and words[-1].kind is Kind.UNKNOWN
        if hanging and (word.kind is not Kind.LANGUAGE or word.is_code):
            word, end = Word(Kind.UNKNOWN, ()), start + 1
        if word.code in _PART_CODES and end < len(parts) and _is_count(parts[end]) and int(parts[end]):
            word = Word(Kind.UNKNOWN, ())
        negates = folded[start] in negations and start + 1 < len(parts)
        if negates and (not file_name or joiners[start + 1] == "-"):
            after, after_end = _read_at(parts, folded, joiners, start + 1)
            if after.kind in (Kind.SDH, Kind.FORCED, Kind.SIGNS, Kind.HI):
                word, end = Word(Kind.NOISE, ()), after_end
        words.append(replace(word, text=tuple(parts[start:end]), spaced=spaced[start]))
        start = end
    return words


def without_last(text: str, word: Word) -> str:
    """`text` as it is written, without the last of the words that `read_words` found in it. Whole when
    there is no other."""
    # The words themselves are normalized, but have as many parts.
    start = [part.start() for part in _PART.finditer(text)][-len(word.text)]
    return _BEFORE_A_PART.sub("", text[:start]) or text


def _read_at(parts: Sequence[str], folded: list[str], joiners: list[str], start: int) -> tuple[Word, int]:
    code = parts[start].lower()
    if _is_count(code):
        return Word(Kind.NOISE, ()), start + 1
    base = base_of(_ANY_CODE.get(code, ""))
    if base in _KNOWN:
        end = start + 1
        while end < min(len(parts), start + 1 + _MOST_SUBTAGS) and _is_subtag(
            base, folded[end], joiners[end]
        ):
            end += 1
        tag = normalize("-".join(parts[start:end])) if end > start + 1 else None
        if tag:
            return Word(Kind.LANGUAGE, (), base, (tag,) if tag != base else (), paired=True), end

    for end in range(min(len(parts), start + _PHRASE_WORDS), start, -1):
        if word := _phrases().get(tuple(folded[start:end])):
            return word, end

    if code == "hi":
        return Word(Kind.HI, (), "hi", code=code), start + 1
    if tag := _CODE_ALIASES.get(code) or _ANY_CODE.get(code):
        base = base_of(tag)
        if base in _KNOWN:
            if code in COUNTRY_CODES:
                kind = Kind.COUNTRY
            elif len(base) == 3 and base != "yue":
                kind = Kind.RARE_LANGUAGE
            else:
                kind = Kind.LANGUAGE
            return Word(kind, (), base, (tag,) if tag != base else (), code=code), start + 1
    # Chinese and Japanese titles run words together.
    for phrase, word in _phrases().items():
        if word.variants and not phrase[0].isascii() and phrase[0] in folded[start]:
            return word, start + 1
    return Word(Kind.UNKNOWN, ()), start + 1


def _is_subtag(base: str, part: str, joiner: str) -> bool:
    """Whether `part` is the region or script of the language before it, not a word of its own."""
    # "cc" is also a country, the Cocos Islands.
    if (part,) in _phrases():
        return False
    variant = normalize(f"{base}-{part}") in VARIANTS.get(base, {})
    if part in _SCRIPTS or part == "419":
        return bool(joiner) or variant
    if part.upper() not in COUNTRIES:
        return False
    if not joiner:
        return variant and (part not in _ANY_CODE or part in _DOTTED_COUNTRIES)
    # "en-fr" names two languages; "es-AR" is a language and its country.
    if base not in _DETECTED or _ANY_CODE.get(part) not in _DETECTED:
        return True
    same = _norwegian(_ANY_CODE[part]) == _norwegian(base)
    return same or f"{base}-{part.upper()}" in _LOCALES


def _norwegian(language: str) -> str:
    """Norway's country code is also the code for either written Norwegian."""
    return "nb" if language == "nn" else language


def _is_count(part: str) -> bool:
    return len(part) <= 2 and part.isdecimal()


def form_from(words: Sequence[Word], *, hi: bool) -> Form:
    kinds = {word.kind for word in words}
    if Kind.FORCED in kinds or (Kind.SIGNS in kinds and Kind.FULL not in kinds):
        return Form.FORCED
    return Form.SDH if hi or Kind.SDH in kinds else Form.FULL


def form_of(title: str | None, *, forced: bool, hearing_impaired: bool) -> Form:
    words = read_words(title or "")
    stated = form_from(words, hi=any(word.kind is Kind.HI for word in words[len(words) > 1 :]))
    if forced or stated == Form.FORCED:
        return Form.FORCED
    return Form.SDH if hearing_impaired else stated


def stated_language(tag: str | None, title: str | None) -> str | None:
    """What a tag says, with the region that the title may add."""
    language = normalize(tag) if tag else None
    return language and region_from_title(language, title)


def region_from_title(language: str, title: str | None) -> str:
    variants = VARIANTS.get(language, {})
    stated = {tag for word in read_words(title or "") for tag in word.variants if tag in variants}
    return stated.pop() if len(stated) == 1 else language
