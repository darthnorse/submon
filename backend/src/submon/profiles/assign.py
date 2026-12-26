import os
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import ColumnElement, select, update
from sqlalchemy.orm import Session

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
    present = _of_title(title_id) & MediaFile.missing_since.is_(None)
    picked = db.scalars(select(MediaFile.pinned_profile_id).where(present).distinct()).all()
    return Pick(picked[0] if len(picked) == 1 else None, differs=len(picked) > 1)


def pick_profile(db: Session, title_id: int, profile_id: int | None) -> None:
    """The owner picks a profile for a title, or None to leave it to the folders and the default.

    Missing files get it too, for when they return.
    """
    others = _of_title(title_id) & MediaFile.pinned_profile_id.is_distinct_from(profile_id)
    # Before the old picks are read, as it takes the write lock.
    files = db.scalars(
        update(MediaFile).where(others).values(coverage_stale=True).returning(MediaFile.id)
    ).all()
    if not files:
        return
    before = set(db.scalars(select(MediaFile.pinned_profile_id).where(others)))
    db.execute(update(MediaFile).where(others).values(pinned_profile_id=profile_id))
    names = dict(
        db.execute(
            select(Profile.id, Profile.name).where(Profile.id.in_({*before, profile_id} - {None}))
        ).all()
    )
    detail = {
        "type": "title",
        "from": sorted((names[id] if id else None for id in before), key=lambda name: name or ""),
        "to": names[profile_id] if profile_id else None,
    }
    db.add(
        Event(
            at=datetime.now(UTC),
            kind=EventKind.PROFILE_PICKED,
            actor=Actor.OWNER,
            reason="owner_picked",
            title_id=title_id,
            detail=detail,
        )
    )


def make_first_profile(db: Session) -> None:
    """At the first start only: the owner may rename or delete it."""
    if db.scalar(select(Setting.id).where(Setting.name == _FIRST_MADE)) is not None:
        return
    db.add(Setting(name=_FIRST_MADE, value=True))
    profile = Profile(name="Default", is_default=True)
    db.add(profile)
    db.flush()
    db.add(ProfileRule(profile_id=profile.id, position=0, language="en", choices=list(all_choices("en"))))


def _of_title(title_id: int) -> ColumnElement[bool]:
    return MediaFile.id.in_(select(MediaFileTitle.media_file_id).where(MediaFileTitle.title_id == title_id))
