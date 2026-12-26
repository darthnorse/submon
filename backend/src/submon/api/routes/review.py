from itertools import chain
from typing import Any

from fastapi import APIRouter
from sqlalchemy import select
from sqlalchemy.orm import Session

from submon.api.routes.titles import detected, detected_now
from submon.api.schemas import PageNumber, ReviewCounts, ReviewItem, ReviewPage, turn_to
from submon.api.service import Database
from submon.db.models import LanguageResult, MediaFile, Root, SubtitleFile
from submon.library.review import SUBTITLES, UNKNOWN_VIDEOS, Tab, count_tabs, suggest_names
from submon.library.sidecars import links_of
from submon.library.titles import places_of
from submon.profiles.coverage import language_of

_PER_PAGE = 25

router = APIRouter()


@router.get("/review")
def list_review(tab: Tab, db: Database, page: PageNumber = 1) -> ReviewPage:
    counts = count_tabs(db)
    page, pages, skipped = turn_to(page, counts[tab], _PER_PAGE)
    items = _videos(db, skipped) if tab == "unknown_videos" else _subtitles(db, tab, skipped)
    return ReviewPage(items=items, total=counts[tab], page=page, pages=pages, counts=ReviewCounts(**counts))


def _videos(db: Session, skip: int) -> list[ReviewItem]:
    rows = _page(select(MediaFile, Root.path).join(Root, Root.id == MediaFile.root_id), MediaFile, skip)
    return [
        ReviewItem(id=file.id, type="video", root_id=file.root_id, root_path=root, path=file.path, places=[])
        for file, root in db.execute(rows.where(UNKNOWN_VIDEOS))
    ]


def _subtitles(db: Session, tab: Tab, skip: int) -> list[ReviewItem]:
    joined = (
        select(SubtitleFile, Root.path, LanguageResult)
        .join(Root, Root.id == SubtitleFile.root_id)
        .outerjoin(LanguageResult, detected_now())
    )
    rows = db.execute(_page(joined, SubtitleFile, skip).where(SUBTITLES[tab])).all()
    subtitles = [subtitle for subtitle, _, _ in rows]
    videos = links_of(db, [subtitle.id for subtitle in subtitles])
    places = places_of(db, {video for found in videos.values() for video in found})
    names = suggest_names(db, subtitles) if tab == "names" else {}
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
                reason=reason,
                detected=detected(result),
                suggestion=names.get(subtitle.id),
            )
        )
    return items


def _page(rows: Any, model: type[MediaFile | SubtitleFile], skip: int) -> Any:
    return rows.order_by(model.root_id, model.raw_path).offset(skip).limit(_PER_PAGE)
