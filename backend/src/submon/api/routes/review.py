from itertools import chain
from typing import Any, cast

from fastapi import APIRouter
from sqlalchemy import select
from sqlalchemy.orm import Session

from submon.api.schemas import (
    Detected,
    PageNumber,
    ReviewCounts,
    ReviewItem,
    ReviewPage,
    UnknownReason,
    turn_to,
)
from submon.api.service import Snapshot
from submon.db.models import LanguageResult, MediaFile, Root, SubtitleFile
from submon.library.languages import found_now
from submon.library.review import SUBTITLES, VIDEOS, Tab, count_tabs, example_names, suggest_names
from submon.library.sidecars import links_of
from submon.library.titles import places_of
from submon.profiles.coverage import language_of

_PER_PAGE = 25

router = APIRouter()


@router.get("/review")
def list_review(tab: Tab, db: Snapshot, page: PageNumber = 1) -> ReviewPage:
    counts = count_tabs(db)
    page, pages, skipped = turn_to(page, counts[tab], _PER_PAGE)
    items = _videos(db, tab, skipped) if tab in VIDEOS else _subtitles(db, tab, skipped)
    return ReviewPage(items=items, total=counts[tab], page=page, pages=pages, counts=ReviewCounts(**counts))


def _videos(db: Session, tab: Tab, skip: int) -> list[ReviewItem]:
    joined = select(MediaFile, Root.path).join(Root, Root.id == MediaFile.root_id)
    rows = db.execute(_page(joined, MediaFile, skip).where(VIDEOS[tab])).all()
    places = places_of(db, [file.id for file, _ in rows])
    return [
        ReviewItem(
            id=file.id,
            type="video",
            root_id=file.root_id,
            root_path=root,
            path=file.path,
            places=places.get(file.id, []),
            state=file.probe_state,
            message=file.probe_message,
        )
        for file, root in rows
    ]


def _subtitles(db: Session, tab: Tab, skip: int) -> list[ReviewItem]:
    joined = (
        select(SubtitleFile, Root.path, LanguageResult)
        .join(Root, Root.id == SubtitleFile.root_id)
        .outerjoin(LanguageResult, found_now())
    )
    rows = db.execute(_page(joined, SubtitleFile, skip).where(SUBTITLES[tab])).all()
    subtitles = [subtitle for subtitle, _, _ in rows]
    videos = links_of(db, [subtitle.id for subtitle in subtitles])
    places = places_of(db, {video for found in videos.values() for video in found})
    names = suggest_names(db, subtitles) if tab == "names" else {}
    of_text = ((subtitle, result) for subtitle, _, result in rows)
    examples = example_names(db, of_text) if tab == "language" else {}
    items = []
    for subtitle, root, result in rows:
        language, reason = language_of(subtitle)
        of_videos = (places.get(video, ()) for video in sorted(videos.get(subtitle.id, ())))
        items.append(
            ReviewItem(
                id=subtitle.id,
                type="subtitle",
                root_id=subtitle.root_id,
                root_path=root,
                path=subtitle.path,
                places=list(dict.fromkeys(chain.from_iterable(of_videos))),
                form=subtitle.form,
                language=language,
                name_language=subtitle.name_language,
                reason=cast("UnknownReason | None", reason),
                detected=Detected.of(result),
                suggestion=names.get(subtitle.id),
                example=examples.get(subtitle.id),
            )
        )
    return items


def _page(rows: Any, model: type[MediaFile | SubtitleFile], skip: int) -> Any:
    return rows.order_by(model.root_id, model.raw_path).offset(skip).limit(_PER_PAGE)
