import os
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar

from sqlalchemy import ColumnElement, Select, and_, delete, func, insert, select, update
from sqlalchemy.orm import Session

from submon.db.engine import not_among
from submon.db.models import (
    Health,
    MediaFile,
    MediaFileTitle,
    MediaTitle,
    ProbeState,
    Root,
    SubtitleFile,
    Track,
    TrackKind,
)
from submon.library.walk import Seen
from submon.media import AudioTrack, MediaError, MediaInfo, SubtitleTrack
from submon.names.tags import form_of, normalize, region_from_title

_OPENED_LAST = 20
"""How many opened titles are read before the others."""
_PENDING = MediaFile.probe_state == ProbeState.PENDING


@dataclass(frozen=True)
class ProbeTask:
    id: int
    version: int
    root_id: int
    file: Seen
    needs_reading: ClassVar[bool] = True


def pending_probes(db: Session, limit: int, *, skip: Collection[int] = ()) -> list[ProbeTask]:
    """Videos to read: first those of the titles the owner opened last, then the newest files."""
    titles = (
        select(MediaTitle.id, MediaTitle.opened_at)
        .where(MediaTitle.opened_at.is_not(None))
        .order_by(MediaTitle.opened_at.desc())
        .limit(_OPENED_LAST)
        .subquery()
    )
    opened = (
        select(MediaFileTitle.media_file_id, func.max(titles.c.opened_at).label("at"))
        .join(titles, titles.c.id == MediaFileTitle.title_id)
        .group_by(MediaFileTitle.media_file_id)
        .subquery()
    )
    # Asked for first, as one statement would make SQLite go through all waiting files to find these.
    # `concat` keeps it off the index of the state, which would make it do the same here.
    waiting = MediaFile.probe_state.concat("") == ProbeState.PENDING
    first = db.execute(
        _tasks(waiting, skip)
        .join(opened, opened.c.media_file_id == MediaFile.id)
        .order_by(opened.c.at.desc(), MediaFile.id)
        .limit(limit)
    ).all()
    others = _tasks(_PENDING, [*skip, *(row.id for row in first)])
    newest = others.order_by(MediaFile.mtime_ns.desc(), MediaFile.id).limit(limit - len(first))
    return [
        ProbeTask(
            row.id, row.version, row.root_id, Seen(path_in(row.root, row.raw_path), row.size, row.mtime_ns)
        )
        for row in (*first, *db.execute(newest))
    ]


def count_probes(db: Session, *, skip: Collection[int] = ()) -> int:
    files = select(func.count(MediaFile.id)).join(Root, Root.id == MediaFile.root_id)
    return db.scalar(files.where(_PENDING, can_be_read(MediaFile, skip))) or 0


@dataclass(frozen=True)
class Reading:
    """What a video holds, as it is stored."""

    duration: float | None
    problems: str | None
    tracks: tuple[dict[str, Any], ...]


def read_tracks(info: MediaInfo) -> Reading:
    """Apart from `save_probe`, so that nobody waits for the database while titles are read."""
    tracks = (*map(_audio, info.audio), *map(_subtitle, info.subtitles))
    return Reading(info.duration, info.problems, tracks)


def save_probe(db: Session, task: ProbeTask, outcome: Reading | MediaError) -> None:
    """Stores nothing when the file has changed since the task was made."""
    values: dict[str, Any] = {"coverage_stale": True}
    if isinstance(outcome, MediaError):
        values |= {"probe_state": ProbeState.FAILED, "probe_message": str(outcome)}
    else:
        state = ProbeState.PARTIAL if outcome.problems else ProbeState.OK
        values |= {"probe_state": state, "probe_message": outcome.problems}
        values |= {"duration": outcome.duration, "tracks_version": task.version}
    of_this_version = update(MediaFile).where(MediaFile.id == task.id, MediaFile.version == task.version)
    saved = db.scalar(of_this_version.values(values).returning(MediaFile.id))
    if saved is None or isinstance(outcome, MediaError):
        return
    db.execute(delete(Track).where(Track.media_file_id == task.id))
    if outcome.tracks:
        db.execute(insert(Track), [{"media_file_id": task.id, **track} for track in outcome.tracks])


def retry_probe(db: Session, media_file_id: int) -> None:
    """The owner asks to read a video again."""
    db.execute(
        update(MediaFile)
        .where(MediaFile.id == media_file_id)
        .values(probe_state=ProbeState.PENDING, probe_message=None, coverage_stale=True)
    )


def path_in(root: bytes, raw_path: bytes) -> Path:
    return Path(os.fsdecode(root), os.fsdecode(raw_path))


def _tasks(waiting: ColumnElement[bool], skip: Collection[int]) -> Select[*tuple[Any, ...]]:
    return (
        select(
            *(MediaFile.id, MediaFile.version, MediaFile.root_id, MediaFile.raw_path),
            *(MediaFile.size, MediaFile.mtime_ns, Root.raw_path.label("root")),
        )
        .join(Root, Root.id == MediaFile.root_id)
        .where(waiting, can_be_read(MediaFile, skip))
    )


def can_be_read(model: type[MediaFile | SubtitleFile], skip: Collection[int]) -> ColumnElement[bool]:
    """Files that are there, except those to `skip`. The statement must join Root."""
    return and_(model.missing_since.is_(None), Root.health == Health.OK, not_among(model.id, skip))


def _audio(track: AudioTrack) -> dict[str, Any]:
    return _common(track) | {
        "kind": TrackKind.AUDIO,
        "form": None,
        "forced": False,
        "hearing_impaired": False,
        "is_text": None,
    }


def _subtitle(track: SubtitleTrack) -> dict[str, Any]:
    return _common(track) | {
        "kind": TrackKind.SUBTITLE,
        "form": form_of(track.title, forced=track.forced, hearing_impaired=track.hearing_impaired),
        "forced": track.forced,
        "hearing_impaired": track.hearing_impaired,
        "is_text": track.is_text,
    }


def _common(track: AudioTrack | SubtitleTrack) -> dict[str, Any]:
    language = normalize(track.language) if track.language else None
    return {
        "stream_index": track.index,
        "codec": track.codec,
        "tag": track.language,
        "title": track.title,
        "language": language and region_from_title(language, track.title),
        "is_default": track.default,
    }
