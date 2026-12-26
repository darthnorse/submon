from collections.abc import Collection
from dataclasses import dataclass
from pathlib import PurePath
from typing import Literal

from sqlalchemy import ColumnElement, and_, delete, func, select, update
from sqlalchemy.orm import Session

from submon.db import models
from submon.db.engine import not_among
from submon.db.models import CheckState, Health, LanguageFrom, Root, SubtitleFile
from submon.language import (
    CLOSE_LANGUAGES,
    DETECTOR_VERSION,
    LanguageResult,
    Reason,
    detectable_languages,
)
from submon.library.sidecars import links_of, mark_stale
from submon.library.tracks import path_in
from submon.library.walk import Seen

_PICTURES = frozenset({".idx", ".sup"})


@dataclass(frozen=True)
class Resolved:
    language: str | None
    source: Literal["name", "text", "both"] | None
    needs_review: bool
    reason: str | None
    """Why the language is unknown."""


def resolve_language(name: str | None, detected: LanguageResult | None) -> Resolved:
    """`name` is the language the file name says. `detected` is None for pictures, which are not checked."""
    if detected is None:
        return _trusted(name, "name") if name else _unknown("not_text", review=False)
    reason = detected.reason
    if name is None:
        if detected.language:
            return _trusted(detected.language, "text")
        return _unknown(reason, review=reason is not Reason.TOO_SHORT)
    if reason is Reason.UNREADABLE:
        return _unknown(reason)
    base = name.partition("-")[0]
    if base not in detectable_languages():
        # It takes such a text for one in a related language, or for a mixture.
        return _trusted(name, "name")
    if reason is Reason.DETECTED:
        return _trusted(name, "both") if base == detected.language else _unknown("name_disagrees")
    if reason is Reason.CLOSE_LANGUAGES:
        found = next((group for group in CLOSE_LANGUAGES if detected.runner_up in group), frozenset[str]())
        return _trusted(name, "name") if base in found else _unknown("name_disagrees")
    if reason in (Reason.TOO_SHORT, Reason.LOW_CONFIDENCE):
        return _trusted(name, "name")
    return _unknown(reason)


def _trusted(language: str, source: Literal["name", "text", "both"]) -> Resolved:
    return Resolved(language, source, False, None)


def _unknown(reason: str, *, review: bool = True) -> Resolved:
    return Resolved(None, None, review, str(reason))


@dataclass(frozen=True)
class CheckTask:
    id: int
    version: int
    root_id: int
    file: Seen
    known: LanguageResult | None = None
    """What this detector already found in this version, when only the file's name changed."""

    @property
    def needs_reading(self) -> bool:
        return not self.known and not is_picture(self.file.path)


def pending_checks(db: Session, limit: int, *, skip: Collection[int] = ()) -> list[CheckTask]:
    """The newest files first. Those an older detector checked come last and keep their language till then."""
    found = models.LanguageResult
    waiting = (
        select(
            *(SubtitleFile.id, SubtitleFile.version, SubtitleFile.root_id, SubtitleFile.raw_path),
            *(SubtitleFile.size, SubtitleFile.mtime_ns, Root.raw_path.label("root")),
            *(found.language, found.reason, found.confidence, found.runner_up),
        )
        .join(Root, Root.id == SubtitleFile.root_id)
        .outerjoin(found, _fits())
        .order_by(SubtitleFile.mtime_ns.desc(), SubtitleFile.id)
    )
    rows = list(db.execute(waiting.where(*_unchecked(skip)).limit(limit)))
    if len(rows) < limit:
        rows += db.execute(waiting.where(*_outdated(skip)).limit(limit - len(rows)))
    return [
        CheckTask(
            id=row.id,
            version=row.version,
            root_id=row.root_id,
            file=Seen(path_in(row.root, row.raw_path), row.size, row.mtime_ns),
            known=LanguageResult(row.language, Reason(row.reason), row.confidence, row.runner_up, 0)
            if row.reason
            else None,
        )
        for row in rows
    ]


def count_checks(db: Session, *, skip: Collection[int] = ()) -> int:
    files = select(func.count(SubtitleFile.id)).join(Root, Root.id == SubtitleFile.root_id)
    return sum(db.scalar(files.where(*which(skip))) or 0 for which in (_unchecked, _outdated))


def save_check(db: Session, task: CheckTask, result: LanguageResult | None) -> None:
    """`result` is None for pictures. Stores nothing when the file has changed since the task was made."""
    settled = (
        SubtitleFile.check_state,
        SubtitleFile.language,
        SubtitleFile.language_from,
        SubtitleFile.needs_review,
        SubtitleFile.review_reason,
    )
    same = update(SubtitleFile).where(SubtitleFile.id == task.id, SubtitleFile.version == task.version)
    # Changes nothing, but takes the write lock, so that the name is still the one that is read here.
    row = db.execute(
        same.values(version=SubtitleFile.version).returning(SubtitleFile.name_language, *settled)
    ).one_or_none()
    if row is None:
        return
    if result:
        db.execute(delete(models.LanguageResult).where(models.LanguageResult.subtitle_file_id == task.id))
        db.add(
            models.LanguageResult(
                subtitle_file_id=task.id,
                version=task.version,
                detector_version=DETECTOR_VERSION,
                language=result.language,
                reason=result.reason,
                confidence=result.confidence,
                runner_up=result.runner_up,
            )
        )
    name, *before = row
    resolved = resolve_language(name, result)
    after = [
        CheckState.DONE if result else CheckState.NOT_TEXT,
        resolved.language,
        LanguageFrom(resolved.source) if resolved.source else None,
        resolved.needs_review,
        resolved.reason,
    ]
    db.execute(same.values(dict(zip(settled, after, strict=True)) | {"detector_version": DETECTOR_VERSION}))
    if before != after:
        mark_stale(db, links_of(db, [task.id]).get(task.id, ()))


def retry_check(db: Session, subtitle_file_id: int) -> None:
    """The owner asks to read a subtitle again."""
    results = models.LanguageResult
    db.execute(delete(results).where(results.subtitle_file_id == subtitle_file_id))
    db.execute(
        update(SubtitleFile).where(SubtitleFile.id == subtitle_file_id).values(check_state=CheckState.PENDING)
    )
    mark_stale(db, links_of(db, [subtitle_file_id]).get(subtitle_file_id, ()))


def is_picture(path: PurePath) -> bool:
    return path.suffix.lower() in _PICTURES


def _there(skip: Collection[int]) -> ColumnElement[bool]:
    return and_(
        SubtitleFile.missing_since.is_(None),
        Root.health == Health.OK,
        not_among(SubtitleFile.id, skip),
    )


def _unchecked(skip: Collection[int]) -> tuple[ColumnElement[bool], ...]:
    return SubtitleFile.check_state == CheckState.PENDING, _there(skip)


def _outdated(skip: Collection[int]) -> tuple[ColumnElement[bool], ...]:
    done = SubtitleFile.check_state == CheckState.DONE
    return done, SubtitleFile.detector_version < DETECTOR_VERSION, _there(skip)


def _fits() -> ColumnElement[bool]:
    return and_(
        models.LanguageResult.subtitle_file_id == SubtitleFile.id,
        models.LanguageResult.version == SubtitleFile.version,
        models.LanguageResult.detector_version == DETECTOR_VERSION,
    )
