import os
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import PurePath
from typing import Any, Literal

from sqlalchemy import ColumnElement, and_, func, select
from sqlalchemy.orm import Session

from submon.db.models import CheckState, Identity, MediaFile, SubtitleFile, SubtitleVideo, shown
from submon.kinds import Match
from submon.library.sidecars import inside
from submon.library.titles import UNREADABLE
from submon.names.fold import same_name
from submon.names.subtitle import suggest_name

type Tab = Literal["language", "disagree", "unmatched", "names", "unknown_videos", "unreadable_videos"]

_PRESENT = SubtitleFile.missing_since.is_(None)
_DISAGREES = SubtitleFile.review_reason == "name_disagrees"
_UNNAMED = and_(
    _PRESENT,
    SubtitleFile.match == Match.EXACT,
    SubtitleFile.name_language.is_(None),
    SubtitleFile.language.is_not(None),
    SubtitleFile.check_state != CheckState.PENDING,
)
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


def _name(raw_path: bytes) -> str:
    return os.fsdecode(raw_path.rpartition(b"/")[2])
