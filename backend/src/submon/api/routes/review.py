from itertools import chain
from typing import Any, cast

from fastapi import APIRouter
from sqlalchemy import select
from sqlalchemy.orm import Session

from submon.api.parts import Asked, place_in
from submon.api.schemas import (
    Detected,
    ReviewCounts,
    ReviewItem,
    ReviewPage,
    UnknownReason,
)
from submon.api.service import Snapshot
from submon.db.models import LanguageResult, MediaFile, Root, SubtitleFile
from submon.library.languages import found_now
from submon.library.review import SUBTITLES, VIDEOS, Tab, count_tabs, example_names, suggest_names
from submon.library.sidecars import links_of
from submon.library.titles import places_of
from submon.profiles.coverage import language_of

router = APIRouter()


@router.get("/review")
def list_review(tab: Tab, db: Snapshot, asked: Asked) -> ReviewPage:
    counts = count_tabs(db)
    of, model = (_videos, MediaFile) if tab in VIDEOS else (_subtitles, SubtitleFile)
    place_of = place_in(db, model.id, _order(model), {**VIDEOS, **SUBTITLES}[tab])
    skip = asked.start(counts[tab], place_of)
    items = of(db, tab, skip, asked.limit)
    return ReviewPage(items=items, total=counts[tab], skip=skip, counts=ReviewCounts(**counts))


def _videos(db: Session, tab: Tab, skip: int, limit: int) -> list[ReviewItem]:
    joined = select(MediaFile, Root.path).join(Root, Root.id == MediaFile.root_id)
    rows = db.execute(_part(joined, MediaFile, skip, limit).where(VIDEOS[tab])).all()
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


def _subtitles(db: Session, tab: Tab, skip: int, limit: int) -> list[ReviewItem]:
    joined = (
        select(SubtitleFile, Root.path, LanguageResult)
        .join(Root, Root.id == SubtitleFile.root_id)
        .outerjoin(LanguageResult, found_now())
    )
    rows = db.execute(_part(joined, SubtitleFile, skip, limit).where(SUBTITLES[tab])).all()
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


def _order(model: type[MediaFile | SubtitleFile]) -> tuple[Any, ...]:
    return model.root_id, model.raw_path


def _part(rows: Any, model: type[MediaFile | SubtitleFile], skip: int, limit: int) -> Any:
    return rows.order_by(*_order(model)).offset(skip).limit(limit)
