import os
from collections import defaultdict
from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import ColumnElement, insert, select, update
from sqlalchemy.orm import Session

from submon.db.engine import among, lock_writes
from submon.db.models import (
    Actor,
    Event,
    EventKind,
    MediaFile,
    MediaFileTitle,
    Profile,
    ProfileAssignment,
    ProfileRule,
    ProfileSource,
    Setting,
)
from submon.profiles.model import all_choices

_FIRST_MADE = "first_profile_made"

type Effective = tuple[int | None, ProfileSource | None]


class Assignments:
    """The folder assignments and the default profile, read once for many files."""

    def __init__(self, db: Session) -> None:
        columns = (ProfileAssignment.root_id, ProfileAssignment.folder, ProfileAssignment.profile_id)
        self._folders = {
            (root_id, os.fsencode(folder)): profile
            for root_id, folder, profile in db.execute(select(*columns))
        }
        default = select(Profile.id).where(Profile.is_default).order_by(Profile.id).limit(1)
        self._default = db.scalar(default)

    def profile_of(self, root_id: int, raw_path: bytes, picked: int | None) -> Effective:
        if picked is not None:
            return picked, ProfileSource.TITLE
        folder = raw_path
        while folder:
            folder = folder.rpartition(b"/")[0]
            if (profile := self._folders.get((root_id, folder))) is not None:
                return profile, ProfileSource.FOLDER
        return self._default, None if self._default is None else ProfileSource.DEFAULT


def effective_profile(db: Session, file: MediaFile) -> Effective:
    """The one picked for its title, else that of the longest folder it is in, else the default."""
    return Assignments(db).profile_of(file.root_id, file.raw_path, file.pinned_profile_id)


@dataclass(frozen=True)
class Pick:
    profile_id: int | None
    differs: bool
    """The present files do not all have the same one, and `profile_id` is None."""


def picked_profile(db: Session, title_id: int) -> Pick:
    present = _of_titles([title_id]) & MediaFile.missing_since.is_(None)
    picked = db.scalars(select(MediaFile.pinned_profile_id).where(present).distinct()).all()
    return Pick(picked[0] if len(picked) == 1 else None, differs=len(picked) > 1)


def pick_profile(db: Session, titles: Collection[int], profile_id: int | None) -> None:
    """The owner picks a profile for titles, or None to leave them to the folders and the default.

    Missing files get it too, for when they return.
    """
    lock_writes(db)
    # Read for all titles before anything is changed, as two of them can have the same file.
    before = other_picks(db, titles, profile_id)
    if not before:
        return
    others = _of_titles(before) & MediaFile.pinned_profile_id.is_distinct_from(profile_id)
    db.execute(
        update(MediaFile).where(others).values(pinned_profile_id=profile_id, coverage_stale=True),
        execution_options={"synchronize_session": False},
    )
    wanted = {profile_id}.union(*before.values()) - {None}
    names = dict(db.execute(select(Profile.id, Profile.name).where(Profile.id.in_(wanted))).all())
    shared = {
        "at": datetime.now(UTC),
        "kind": EventKind.PROFILE_PICKED,
        "actor": Actor.OWNER,
        "reason": "owner_picked",
    }
    to = names[profile_id] if profile_id else None
    events = []
    for title_id, picks in before.items():
        old = sorted((names[id] if id else None for id in picks), key=lambda name: name or "")
        events.append({**shared, "title_id": title_id, "detail": {"type": "title", "from": old, "to": to}})
    db.execute(insert(Event), events)


def other_picks(db: Session, titles: Collection[int], profile_id: int | None) -> dict[int, set[int | None]]:
    """What is picked now for the files that `profile_id` is not picked for, by title."""
    picks = (
        select(MediaFileTitle.title_id, MediaFile.pinned_profile_id)
        .join(MediaFile, MediaFile.id == MediaFileTitle.media_file_id)
        .where(among(MediaFileTitle.title_id, titles))
        .where(MediaFile.pinned_profile_id.is_distinct_from(profile_id))
        .distinct()
    )
    found: defaultdict[int, set[int | None]] = defaultdict(set)
    for title_id, picked in db.execute(picks):
        found[title_id].add(picked)
    return found


def make_first_profile(db: Session) -> None:
    """At the first start only: the owner may rename or delete it."""
    if db.scalar(select(Setting.id).where(Setting.name == _FIRST_MADE)) is not None:
        return
    db.add(Setting(name=_FIRST_MADE, value=True))
    profile = Profile(name="Default", is_default=True)
    db.add(profile)
    db.flush()
    db.add(ProfileRule(profile_id=profile.id, position=0, language="en", choices=list(all_choices("en"))))


def _of_titles(titles: Collection[int]) -> ColumnElement[bool]:
    return MediaFile.id.in_(
        select(MediaFileTitle.media_file_id).where(among(MediaFileTitle.title_id, titles))
    )
