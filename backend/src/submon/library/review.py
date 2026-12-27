import os
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import PurePath
from typing import Any, Literal

from sqlalchemy import ColumnElement, and_, func, select
from sqlalchemy.orm import Session

from submon.db.models import (
    Identity,
    LanguageResult,
    MediaFile,
    Profile,
    ProfileRule,
    SubtitleFile,
    SubtitleVideo,
    shown,
)
from submon.kinds import Match
from submon.language import DetectionReason
from submon.library.sidecars import inside
from submon.library.titles import UNREADABLE
from submon.names.fold import same_name
from submon.names.subtitle import example_name, suggest_name
from submon.profiles.coverage import COUNTS, LANGUAGE_IS_KNOWN

type Tab = Literal["language", "disagree", "unmatched", "names", "unknown_videos", "unreadable_videos"]

_PRESENT = SubtitleFile.missing_since.is_(None)
_DISAGREES = SubtitleFile.review_reason == "name_disagrees"
_UNNAMED = and_(COUNTS, SubtitleFile.name_language.is_(None), LANGUAGE_IS_KNOWN)
"""The text says the language, but the name does not."""

SUBTITLES: Mapping[Tab, ColumnElement[bool]] = {
    "language": and_(_PRESENT, SubtitleFile.needs_review, func.coalesce(~_DISAGREES, True)),
    "disagree": and_(_PRESENT, SubtitleFile.needs_review, _DISAGREES),
    "unmatched": and_(_PRESENT, SubtitleFile.match != Match.EXACT),
    "names": _UNNAMED,
}
VIDEOS: Mapping[Tab, ColumnElement[bool]] = {
    "unknown_videos": and_(MediaFile.missing_since.is_(None), MediaFile.identity == Identity.UNKNOWN),
    # Whether or not it is known what they are.
    "unreadable_videos": and_(MediaFile.missing_since.is_(None), UNREADABLE),
}


@dataclass(frozen=True)
class Suggestion:
    name: str
    conflict: Literal["taken", "twice"] | None
    """`taken`: a subtitle has the name. `twice`: it is suggested for another one too."""


def count_tabs(db: Session) -> dict[Tab, int]:
    return {
        tab: db.scalar(select(func.count(model.id)).where(fits)) or 0
        for model, tabs in ((SubtitleFile, SUBTITLES), (MediaFile, VIDEOS))
        for tab, fits in tabs.items()
    }


def suggest_names(db: Session, subtitles: Iterable[Any]) -> dict[int, Suggestion]:
    """For rows of the tab `names`, with `id`, `root_id` and `raw_path`. Renames nothing."""
    subtitles = list(subtitles)
    asked = {subtitle.id for subtitle in subtitles}
    found: dict[int, Suggestion] = {}
    for root_id, folder in {(row.root_id, row.raw_path.rpartition(b"/")[0]) for row in subtitles}:
        here = inside(SubtitleFile, root_id, folder)
        present = db.scalars(select(SubtitleFile.raw_path).where(here, _PRESENT))
        taken = {same_name(_name(raw_path)) for raw_path in present}
        unnamed = (
            select(
                *(SubtitleFile.id, SubtitleFile.raw_path, SubtitleFile.language, SubtitleFile.form),
                func.min(MediaFile.raw_path).label("video"),
            )
            .join(SubtitleVideo, SubtitleVideo.subtitle_file_id == SubtitleFile.id)
            .join(MediaFile, MediaFile.id == SubtitleVideo.media_file_id)
            .where(here, _UNNAMED, MediaFile.missing_since.is_(None))
            .group_by(SubtitleFile.id)
        )
        names = {
            row.id: suggest_name(
                _name(row.video), row.language, row.form, PurePath(_name(row.raw_path)).suffix.lower()
            )
            for row in db.execute(unnamed)
        }
        wanted = Counter(map(same_name, names.values()))
        for id in names.keys() & asked:
            key = same_name(names[id])
            conflict: Literal["taken", "twice"] | None = (
                "taken" if key in taken else "twice" if wanted[key] > 1 else None
            )
            found[id] = Suggestion(shown(os.fsencode(names[id])), conflict)
    return found


def example_names(
    db: Session, subtitles: Iterable[tuple[SubtitleFile, LanguageResult | None]]
) -> dict[int, str]:
    """For subtitles whose language is not known, each with what was found in its text: the name with the
    likeliest language in it, else with the first one that the profile of its video wants. Renames nothing."""
    subtitles = list(subtitles)
    rules = (
        select(ProfileRule.profile_id, ProfileRule.choices)
        .join(Profile, Profile.id == ProfileRule.profile_id)
        .order_by(Profile.is_default.desc(), Profile.id, ProfileRule.position)
    )
    first: dict[int | None, str] = {}
    for profile, choices in db.execute(rules):
        first.setdefault(profile, choices[0])
    usual = next(iter(first.values()), None)
    videos = {
        row.subtitle_file_id: row
        for row in db.execute(
            select(
                SubtitleVideo.subtitle_file_id,
                func.min(MediaFile.profile_id).label("profile"),
                func.min(MediaFile.raw_path).label("raw_path"),
            )
            .join(MediaFile, MediaFile.id == SubtitleVideo.media_file_id)
            .where(SubtitleVideo.subtitle_file_id.in_([subtitle.id for subtitle, _ in subtitles]))
            .group_by(SubtitleVideo.subtitle_file_id)
        )
    }
    examples = {}
    for subtitle, result in subtitles:
        video = videos.get(subtitle.id)
        # For the other reasons it is the language that comes after the likeliest one.
        is_close = result and result.reason == DetectionReason.CLOSE_LANGUAGES
        found = result and (result.runner_up if is_close else result.language)
        if language := found or (video and first.get(video.profile)) or usual:
            name = example_name(
                _name(subtitle.raw_path), language, subtitle.form, _name(video.raw_path) if video else None
            )
            examples[subtitle.id] = shown(os.fsencode(name))
    return examples


def _name(raw_path: bytes) -> str:
    return os.fsdecode(raw_path.rpartition(b"/")[2])
