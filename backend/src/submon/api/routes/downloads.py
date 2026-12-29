import hashlib
import os
from collections.abc import Callable, Collection, Iterator
from contextlib import contextmanager
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from sqlalchemy import LargeBinary, or_, select, type_coerce
from sqlalchemy.orm import Session

from submon.api.errors import ApiError, not_found
from submon.api.routes.providers import MOST_AT_ONCE, All, explained
from submon.api.routes.roots import WRITE_PROBLEMS
from submon.api.routes.servers import FreeSessions, Looking, look
from submon.api.schemas import (
    AnswerBody,
    Detected,
    DownloadBody,
    DownloadItem,
    FoundItem,
    Id,
    MoveBody,
    Page,
    SearchBody,
    SearchItem,
    SiteAnswer,
    TextLine,
    TimingCheckBody,
    TimingCheckItem,
    TimingItem,
    WatchedText,
)
from submon.api.service import Queue, Service, Snapshot
from submon.db.models import (
    ACTIVE_CHECKS,
    ACTIVE_DOWNLOADS,
    CheckOfTiming,
    Download,
    DownloadState,
    MediaFile,
    SubtitleFile,
    TimingCheck,
    shown,
)
from submon.downloads.checks import CheckRefusal, CheckRefused, can_correct, told_checks
from submon.downloads.queue import Impossible, NotPossible, can_discard
from submon.downloads.run import Ended
from submon.downloads.search import Found, Results
from submon.downloads.sites import Sites
from submon.language import shown_lines
from submon.names.tags import plain_name
from submon.sync.cues import can_be_moved

_MOST_SHOWN = 25
_UNDO_LIMIT = 30.0
_IMMOVABLE = "SubMon cannot change the times of this subtitle, because of how they are written in it."
_IMPOSSIBLE: dict[Impossible, str] = {
    **dict(WRITE_PROBLEMS.items()),
    "unknown_download": "This download does not exist.",
    "nothing_asked": "SubMon does not wait for an answer about this download any more.",
    "nothing_suggested": "SubMon has no correction to suggest for this download.",
    "cannot_be_moved": _IMMOVABLE,
    "nothing_to_undo": "This download has no saved file to remove.",
    "changed_since": "The file was changed or removed after SubMon saved it, so it stays as it is. "
    "If SubMon corrected its timing since, undo the correction first.",
    "not_allowed": "SubMon may not change files in this library folder. Allow it in the settings.",
    "folder_away": "The library folder is not available. Is its disk or share mounted?",
}
_CHECK_REFUSALS: dict[CheckRefusal, str] = {
    **dict(WRITE_PROBLEMS.items()),
    "nothing_to_correct": "There is no correction for this subtitle. Check its timing again.",
    "cannot_be_moved": _IMMOVABLE,
    "nothing_to_undo": "This correction was undone already.",
    "in_progress": "SubMon is changing this file at the moment.",
    "changed_since": "This file, or the original that SubMon kept, was changed or removed meanwhile. "
    "So it stays as it is.",
    "video_changed": "The video was changed or removed since the check. Check the timing again.",
    "not_allowed": _IMPOSSIBLE["not_allowed"],
    "folder_away": _IMPOSSIBLE["folder_away"],
}

router = APIRouter()


def _results(request: Request) -> Iterator[Results]:
    service: Service = request.app.state.service
    yield service.results


Searching = Annotated[Results, Depends(_results, scope="function", max_concurrency=MOST_AT_ONCE)]


@router.post("/files/{id}/searches", status_code=201)
def search_for_file(id: Id, body: SearchBody, results: Searching) -> SearchItem:
    with explained():
        search = results.search(id, body.language)
    return SearchItem(
        id=search.id,
        expires_at=search.expires_at,
        sites=[
            SiteAnswer(
                id=id,
                name=results.sites.name_of(id),
                left=said.quota.remaining if said.quota else None,
                limit=said.quota.limit if said.quota else None,
                problem=said.problem,
                retry_at=said.retry_at,
            )
            for id, said in search.answers.said.items()
        ],
        items=[_item(found, results.sites.name_of(found.candidate.provider)) for found in search.found],
    )


@contextmanager
def _possible() -> Iterator[None]:
    try:
        yield
    except NotPossible as problem:
        if problem.code == "unknown_download":
            raise not_found("download") from None
        raise ApiError(409, problem.code, _IMPOSSIBLE[problem.code]) from None


@contextmanager
def _checking() -> Iterator[None]:
    try:
        yield
    except CheckRefused as refused:
        if refused.code in ("unknown_check", "unknown_subtitle"):
            raise not_found(refused.code.removeprefix("unknown_")) from None
        raise ApiError(409, refused.code, _CHECK_REFUSALS[refused.code]) from None


def _tell_check(sessions: FreeSessions, downloads: Queue) -> Callable[[TimingCheck], TimingCheckItem]:
    def tell(row: TimingCheck) -> TimingCheckItem:
        owed = downloads.checks.owed()
        with sessions() as db:
            return _timing_check(db, row, owed)

    return tell


Tell = Annotated[Callable[[TimingCheck], TimingCheckItem], Depends(_tell_check)]


@router.post("/files/{id}/timing-checks", status_code=202)
def add_timing_check(id: Id, body: TimingCheckBody, downloads: Queue, tell: Tell) -> TimingCheckItem:
    """Gives the one there is while it goes on. It only reads, also where SubMon may not save, unless
    `correct` is set: then a correction follows if it is confirmed, no other video has the same subtitle, and
    SubMon may save."""
    with _checking():
        return tell(downloads.checks.request(id, body.subtitle_id, correct=body.correct))


@router.get("/timing-checks")
def list_timing_checks(file: Id, db: Snapshot, downloads: Queue) -> Page[TimingCheckItem]:
    """The last one for each subtitle of a video, and the last correction. The newest first."""
    owed = downloads.checks.owed()
    if db.get(MediaFile, file) is None:
        raise not_found("file")
    return Page.whole([_timing_check(db, row, owed) for row in told_checks(db, file)])


@router.post("/timing-checks/{id}/cancel")
def cancel_timing_check(id: Id, downloads: Queue, tell: Tell) -> TimingCheckItem:
    """Does nothing to one that has ended."""
    with _checking():
        return tell(downloads.checks.cancel(id))


@router.post("/timing-checks/{id}/correct")
def correct_timing(id: Id, downloads: Queue, looks: Looking, tell: Tell) -> TimingCheckItem:
    """Changes the times in the subtitle file, unless it is another than was checked. Its original is kept."""
    with _checking():
        return tell(look(looks, lambda: downloads.checks.correct(id), within=_UNDO_LIMIT))


@router.post("/timing-checks/{id}/undo")
def undo_correction(id: Id, downloads: Queue, looks: Looking, tell: Tell) -> TimingCheckItem:
    """Puts the original back, unless the file was changed after SubMon corrected it."""
    with _checking():
        return tell(look(looks, lambda: downloads.checks.undo(id), within=_UNDO_LIMIT))


@router.get("/files/{id}/subtitles/{subtitle_id}/text")
def read_subtitle_text(id: Id, subtitle_id: Id, downloads: Queue, looks: Looking) -> WatchedText:
    """For a text beside the video, with the correction of the last check if that is of the file as it is."""
    with _checking():
        try:
            text = look(looks, lambda: downloads.checks.text(id, subtitle_id))
        except Ended as ended:
            raise ApiError(409, ended.code, "This subtitle cannot be read now.") from None
    corrected, check_id = (text.check.content, text.check.id) if text.check else (None, None)
    return _watched(text.content, corrected, video_version=text.video_version, check_id=check_id)


@router.post("/files/{id}/subtitles/{subtitle_id}/move")
def move_subtitle(
    id: Id, subtitle_id: Id, body: MoveBody, downloads: Queue, looks: Looking, tell: Tell
) -> TimingCheckItem:
    """Changes the times in the subtitle file, unless it is another than the page showed. Its original is
    kept."""

    def move() -> TimingCheck:
        return downloads.checks.move(id, subtitle_id, **body.model_dump())

    with _checking():
        return tell(look(looks, move, within=_UNDO_LIMIT))


def _watched(
    content: bytes, corrected: bytes | None, *, video_version: int | None = None, check_id: int | None = None
) -> WatchedText:
    return WatchedText(
        sha256=hashlib.sha256(content).hexdigest(),
        found=_lines(content),
        corrected=None if corrected is None else _lines(corrected),
        video_version=video_version,
        check_id=check_id,
        can_move=can_be_moved(content),
    )


def _lines(content: bytes) -> list[TextLine]:
    return [TextLine(start=line.start, end=line.end, text=line.text) for line in shown_lines(content)]


def _timing_check(db: Session, row: TimingCheck, owed: Collection[int]) -> TimingCheckItem:
    is_owed = row.state is CheckOfTiming.DONE and row.id in owed
    subtitle = db.get(SubtitleFile, row.subtitle_file_id)
    if subtitle is None:
        raise not_found("check")
    return TimingCheckItem.model_validate(
        {
            "id": row.id,
            "file_id": row.media_file_id,
            "subtitle_id": row.subtitle_file_id,
            "path": subtitle.path,
            "state": row.state,
            "timing": row.sync and TimingItem.model_validate(row.sync),
            "error": row.error_code,
            "asked_at": row.asked_at,
            "ended_at": row.ended_at,
            "is_active": row.state in ACTIVE_CHECKS or row.undoing or is_owed,
            "can_correct": can_correct(row) and not is_owed,
            "can_undo": row.state is CheckOfTiming.CORRECTED and not row.undoing,
        }
    )


@router.post("/downloads", status_code=202)
def add_download(body: DownloadBody, downloads: Queue, sites: All) -> DownloadItem:
    """Gives the one there is when this result was asked for already and has not ended."""
    with explained():
        return download_item(downloads.request(body.search_id, body.result_id), sites)


@router.get("/downloads")
def list_downloads(file: Id, db: Snapshot, sites: All) -> Page[DownloadItem]:
    """The last ones for one video, the newest first. Not those after which a batch tried another, nor those
    whose file somebody removed since."""
    video = db.get(MediaFile, file)
    if video is None:
        raise not_found("file")
    of_file = select(Download).where(
        Download.media_file_id == file,
        or_(Download.error_code.is_(None), Download.error_code.not_in(("another_tried", "same_text"))),
    )
    gone = (
        select(SubtitleFile.id)
        .where(
            *(SubtitleFile.root_id == video.root_id, SubtitleFile.missing_since.is_not(None)),
            SubtitleFile.raw_path == type_coerce(Download.saved_path, LargeBinary),
        )
        .exists()
    )
    there = of_file.where(or_(Download.state != DownloadState.SAVED, ~gone))
    rows = db.scalars(there.order_by(Download.id.desc()).limit(_MOST_SHOWN))
    return Page.whole([download_item(row, sites) for row in rows])


@router.post("/downloads/{id}/answer")
def answer_download(id: Id, body: AnswerBody, downloads: Queue, sites: All) -> DownloadItem:
    """`discard` is also possible while nothing is asked, as long as nothing is being fetched or saved."""
    with _possible():
        return download_item(downloads.answer(id, body.answer, body.shift), sites)


@router.get("/downloads/{id}/text")
def read_download_text(id: Id, downloads: Queue) -> WatchedText:
    """While the owner is asked about it."""
    with _possible():
        return _watched(*downloads.text(id))


@router.post("/downloads/{id}/undo")
def undo_download(id: Id, downloads: Queue, looks: Looking, sites: All) -> DownloadItem:
    """Removes the file, unless it was changed after SubMon saved it."""
    with _possible():
        return download_item(look(looks, lambda: downloads.undo(id), within=_UNDO_LIMIT), sites)


def download_item(row: Download, sites: Sites) -> DownloadItem:
    saved = row.state is DownloadState.SAVED
    has_file = saved or row.state is DownloadState.UNDONE
    return DownloadItem.model_validate(
        {
            "id": row.id,
            "file_id": row.media_file_id,
            "site": sites.name_of(row.provider),
            "language": row.language,
            "language_name": plain_name(row.language),
            "form": row.form,
            "release": row.candidate["release"],
            "machine_translated": row.candidate["machine_translated"],
            "same_file": row.candidate.get("same_file", False),
            "state": row.state,
            "question": row.question,
            "detected": row.detected and Detected.model_validate(row.detected),
            "timing": row.sync and TimingItem.model_validate(row.sync),
            "path": shown(os.fsencode(row.saved_path)) if has_file and row.saved_path else None,
            "replaced": row.replaced,
            "error": row.error_code,
            "retry_at": row.retry_at,
            "asked_at": row.asked_at,
            "ended_at": row.ended_at,
            "is_active": row.state in ACTIVE_DOWNLOADS,
            "can_discard": can_discard(row),
            "can_undo": saved,
        }
    )


def _item(found: Found, site: str) -> FoundItem:
    candidate = found.candidate
    return FoundItem(
        id=found.id,
        site=site,
        release=found.release,
        fit=found.fit,
        title_only=found.title_only,
        language=found.language,
        language_name=found.language_name,
        apart=found.apart,
        hearing_impaired=candidate.hearing_impaired,
        forced=candidate.forced,
        machine_translated=candidate.machine_translated,
        trusted=candidate.trusted,
        downloads=candidate.downloads,
    )
