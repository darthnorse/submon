from collections.abc import Collection
from dataclasses import dataclass
from pathlib import PurePath

from sqlalchemy import ColumnElement, and_, delete, func, select, update
from sqlalchemy.orm import Session

from submon.db import models
from submon.db.models import CheckState, LanguageFrom, Root, SubtitleFile
from submon.language import (
    CLOSE_LANGUAGES,
    DETECTOR_VERSION,
    DetectionReason,
    LanguageResult,
    detectable_languages,
)
from submon.library.sidecars import links_of, mark_stale
from submon.library.tracks import can_be_read, path_in
from submon.library.walk import Seen
from submon.names.tags import base_of

_PICTURES = frozenset({".idx", ".sup"})


@dataclass(frozen=True)
class Resolved:
    language: str | None
    source: LanguageFrom | None
    needs_review: bool
    reason: str | None
    """Why the language is unknown."""


def resolve_language(name: str | None, detected: LanguageResult | None) -> Resolved:
    """`name` is the language the file name says. `detected` is None for pictures, which are not checked."""
    if detected is None:
        return _trusted(name, LanguageFrom.NAME) if name else _unknown("not_text", review=False)
    reason = detected.reason
    if name is None:
        if detected.language:
            return _trusted(detected.language, LanguageFrom.TEXT)
        return _unknown(reason, review=reason is not DetectionReason.TOO_SHORT)
    if reason is DetectionReason.UNREADABLE:
        return _unknown(reason)
    base = base_of(name)
    if base not in detectable_languages():
        # It takes such a text for one in a related language, or for a mixture.
        return _trusted(name, LanguageFrom.NAME)
    if reason is DetectionReason.DETECTED:
        return _trusted(name, LanguageFrom.BOTH) if base == detected.language else _unknown("name_disagrees")
    if reason is DetectionReason.CLOSE_LANGUAGES:
        found = next((group for group in CLOSE_LANGUAGES if detected.runner_up in group), frozenset[str]())
        return _trusted(name, LanguageFrom.NAME) if base in found else _unknown("name_disagrees")
    if reason in (DetectionReason.TOO_SHORT, DetectionReason.LOW_CONFIDENCE):
        return _trusted(name, LanguageFrom.NAME)
    return _unknown(reason)


def _trusted(language: str, source: LanguageFrom) -> Resolved:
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


def as_found(stored: models.LanguageResult) -> LanguageResult:
    """How many characters were read is not stored."""
    return LanguageResult(
        stored.language, DetectionReason(stored.reason), stored.confidence, stored.runner_up, 0
    )


def pending_checks(db: Session, limit: int, *, skip: Collection[int] = ()) -> list[CheckTask]:
    """The newest files first. Those an older detector checked come last and keep their language till then."""
    found = models.LanguageResult
    waiting = (
        select(
            *(SubtitleFile.id, SubtitleFile.version, SubtitleFile.root_id, SubtitleFile.raw_path),
            *(SubtitleFile.size, SubtitleFile.mtime_ns, Root.raw_path.label("root")),
            found,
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
            known=as_found(row.LanguageResult) if row.LanguageResult else None,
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
        resolved.source,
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


def _unchecked(skip: Collection[int]) -> tuple[ColumnElement[bool], ...]:
    return SubtitleFile.check_state == CheckState.PENDING, can_be_read(SubtitleFile, skip)


def _outdated(skip: Collection[int]) -> tuple[ColumnElement[bool], ...]:
    done = SubtitleFile.check_state == CheckState.DONE
    return done, SubtitleFile.detector_version < DETECTOR_VERSION, can_be_read(SubtitleFile, skip)


def found_now() -> ColumnElement[bool]:
    """Joins what was found in the text of a subtitle as it is now."""
    results = models.LanguageResult
    return and_(results.subtitle_file_id == SubtitleFile.id, results.version == SubtitleFile.version)


def _fits() -> ColumnElement[bool]:
    return and_(found_now(), models.LanguageResult.detector_version == DETECTOR_VERSION)
