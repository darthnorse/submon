import hashlib
import json
from dataclasses import astuple, dataclass
from enum import StrEnum
from functools import cache
from typing import Any, Literal

from submon.kinds import CoverageStatus, HearingImpaired
from submon.names.tags import VARIANTS, base_of, known_languages

Status = CoverageStatus

type PolicyErrorCode = Literal[
    "no_choices", "other_language", "unknown_language", "duplicate_language", "nothing_counted"
]

_LANGUAGES = frozenset(known_languages())


class PolicyError(ValueError):
    """The profile makes no sense. The message can be shown to the owner."""

    def __init__(self, code: PolicyErrorCode, message: str) -> None:
        super().__init__(message)
        self.code = code


class CoverageReason(StrEnum):
    """Why a language has its status. When several fit, the first in this order is given."""

    AUDIO = "audio"
    AUDIO_UNKNOWN = "audio_unknown"
    PRESENT = "present"
    NOT_READ = "not_read"
    SERVER_WAITING = "server_waiting"
    """The media server has one that SubMon still has to judge."""
    FORMAT_UNKNOWN = "format_unknown"
    LANGUAGE_UNKNOWN = "language_unknown"
    SERVER_WRONG_TIMING = "server_wrong_timing"
    SERVER_UNCONFIRMED = "server_unconfirmed"
    SERVER_WRONG_LANGUAGE = "server_wrong_language"
    SERVER_UNREADABLE = "server_unreadable"
    REGION_UNKNOWN = "region_unknown"
    OTHER_VARIANT = "other_variant"
    PICTURE_ONLY = "picture_only"
    TEXT_ONLY = "text_only"
    NOT_HEARING_IMPAIRED = "not_hearing_impaired"
    HEARING_IMPAIRED_ONLY = "hearing_impaired_only"
    FORCED_ONLY = "forced_only"
    NONE = "none"


@dataclass(frozen=True)
class Rule:
    language: str
    choices: tuple[str, ...]
    """The variants that count, the most wanted first. The language itself stands for an unknown region."""
    required: bool = True
    unless_audio: bool = False

    def __post_init__(self) -> None:
        if self.language not in _LANGUAGES:
            raise PolicyError("unknown_language", f"{self.language} is not a language SubMon knows")
        if not self.choices:
            raise PolicyError("no_choices", f"Nothing is chosen for {self.language}")
        for choice in self.choices:
            if base_of(choice) != self.language:
                raise PolicyError("other_language", f"{choice} is not a variant of {self.language}")
            # Tracks never carry any other tag, so such a choice would always be missing.
            if choice != self.language and choice not in VARIANTS.get(self.language, {}):
                raise PolicyError("unknown_language", f"{choice} is not a variant SubMon knows")


@dataclass(frozen=True)
class Policy:
    rules: tuple[Rule, ...]
    count_text: bool = True
    count_picture: bool = True
    hearing_impaired: HearingImpaired = HearingImpaired.ACCEPT

    def __post_init__(self) -> None:
        if not (self.count_text or self.count_picture):
            raise PolicyError("nothing_counted", "Neither text nor picture subtitles count")
        languages = [rule.language for rule in self.rules]
        for language in languages:
            if languages.count(language) > 1:
                raise PolicyError("duplicate_language", f"{language} is listed twice")


@dataclass(frozen=True)
class Sub:
    language: str | None
    form: str
    is_text: bool | None
    external: bool
    reason: str | None = None
    """Why the language is unknown."""
    on_server: str | None = None
    """For one that only the media server has: what SubMon knows of it, as in `OnServer`."""


@dataclass(frozen=True)
class Facts:
    """What is known of one video. Equal for equal tracks, in whatever order they are given."""

    read: bool
    """When false, the tracks given here are proven, but there may be more inside the video."""
    audio: tuple[str | None, ...]
    subs: tuple[Sub, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "audio", tuple(sorted(set(self.audio), key=json.dumps)))
        object.__setattr__(self, "subs", tuple(sorted(set(self.subs), key=_as_text)))

    def key(self) -> str:
        """The same in every process and version of Python, so it can be stored."""
        content = json.dumps([self.read, self.audio, [_as_text(sub) for sub in self.subs]])
        return hashlib.sha256(content.encode()).hexdigest()


@dataclass(frozen=True)
class Outcome:
    status: Status
    reason: CoverageReason
    choice: str | None
    by: tuple[Sub | str, ...] = ()
    """What satisfies the rule: subtitles, or languages of the audio."""
    waits_for: tuple[Sub, ...] = ()
    """With `SERVER_WAITING`, the subtitles that could satisfy it once they are judged."""


def all_choices(language: str) -> tuple[str, ...]:
    """What counts for a language that is newly added: every variant, and also an unknown one."""
    return language, *VARIANTS.get(language, {})


def as_stored(sub: Sub) -> tuple[Any, ...]:
    """As before there was `on_server` when it is not set, so that keys that are stored still hold."""
    fields = astuple(sub)
    return fields if sub.on_server else fields[:-1]


@cache
def _as_text(sub: Sub) -> str:
    return json.dumps(as_stored(sub))
