import unicodedata
from pathlib import PurePath

_APOSTROPHES = "'’‘ʼ`´"
# Letters that Unicode does not take apart into a plain letter and a mark.
_PLAIN = str.maketrans(
    {
        "ø": "o", "ł": "l", "đ": "d", "ð": "d", "þ": "th", "æ": "ae", "œ": "oe", "ı": "i", "ħ": "h", "ŧ": "t",
        **dict.fromkeys(_APOSTROPHES, ""),
    }
)  # fmt: skip


def fold(text: str) -> str:
    """The form in which names are searched. Only text without a single letter or digit keeps its signs."""
    plain = unicodedata.normalize("NFKD", text.translate(_PLAIN).casefold()).translate(_PLAIN)
    kept = "".join(" " if _is_sign(c) else c for c in plain if not (_is_accent(c) or _is_invisible(c)))
    # Puts Korean syllables together again.
    folded = unicodedata.normalize("NFKC", " ".join(kept.split()))
    return folded or " ".join(text.casefold().split())


def same_name(text: str) -> str:
    """Equal for file names that differ only in letter case or Unicode form."""
    return unicodedata.normalize("NFC", text).casefold()


def is_name_of(name: str, file_name: str) -> bool:
    """What stands behind the last dot of `name` need not be the ending of a file."""
    return fold(PurePath(file_name).stem) in (fold(name), fold(PurePath(name).stem))


def _is_accent(character: str) -> bool:
    """Not every combining mark: in Hindi, Thai and Japanese some make another letter."""
    place = unicodedata.combining(character)
    return 10 <= place <= 36 or place >= 200


def _is_invisible(character: str) -> bool:
    return unicodedata.category(character) == "Cf"


def _is_sign(character: str) -> bool:
    return unicodedata.category(character)[0] in "PSZC"
