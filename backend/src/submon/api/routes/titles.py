import mimetypes
import os
from collections import defaultdict
from datetime import UTC, datetime
from functools import partial
from pathlib import Path, PurePath
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, Request, Response
from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from submon.api.errors import ApiError
from submon.api.routes.servers import FolderSessions, FreeSessions, Looking, look
from submon.api.schemas import (
    Id,
    KindCount,
    KindCounts,
    LaneItem,
    Language,
    ListedTitle,
    Page,
    PageNumber,
    Pick,
    RetryItem,
    Text,
    TitleChange,
    TitleDetail,
    TitlePage,
    turn_to,
)
from submon.api.service import Background, Database
from submon.api.title_page import files_of, pick_of, title_detail, title_items
from submon.db.engine import among, lock_writes, write_if_free
from submon.db.models import (
    Actor,
    CheckState,
    Health,
    MediaFile,
    MediaTitle,
    ProbeState,
    Profile,
    Root,
    SubtitleFile,
    SubtitleVideo,
)
from submon.kinds import Match, MediaKind
from submon.library.languages import is_picture, retry_check
from submon.library.titles import (
    Filters,
    Show,
    Sort,
    count_titles,
    find_titles,
    read_lane,
)
from submon.library.tracks import path_in, retry_probe
from submon.library.walk import NotAsSeen, Seen
from submon.profiles.assign import pick_profile
from submon.worker.schedule import request_scan
from submon.worker.supervisor import Worker

_PER_PAGE = 25
_MOST_LANES = 20

router = APIRouter()


def _artwork(request: Request) -> Path:
    folder: Path = request.app.state.artwork
    return folder


Artwork = Annotated[Path, Depends(_artwork)]


@router.get("/titles")
def list_titles(
    db: Database,
    kind: MediaKind | None = None,
    show: Show = "all",
    lang: Language | None = None,
    profile: Id | None = None,
    q: Text = "",
    sort: Sort = "name",
    page: PageNumber = 1,
) -> TitlePage:
    filters = Filters(show, lang, profile, q)
    counts = count_titles(db, filters)
    total, videos = map(sum, zip(*(counts[each] for each in MediaKind if kind in (None, each)), strict=True))
    page, pages, skipped = turn_to(page, total, _PER_PAGE)
    found = find_titles(db, filters, kind=kind, sort=sort, skip=skipped, limit=_PER_PAGE)
    return TitlePage(
        items=[ListedTitle(**vars(item), matching=found[item.id]) for item in title_items(db, list(found))],
        total=total,
        page=page,
        pages=pages,
        videos=videos,
        kinds=KindCounts(
            **{each.value: KindCount(titles=counts[each][0], videos=counts[each][1]) for each in MediaKind}
        ),
    )


@router.get("/titles/{id}")
def get_title(
    id: Id, db: Database, sessions: FreeSessions, worker: Background, afterwards: BackgroundTasks
) -> TitleDetail:
    """Its files are read before those of titles that nobody opened."""
    title = _get(db, id)
    answer = title_detail(db, title)
    afterwards.add_task(_note_opened, sessions, worker, id)
    return answer


@router.patch("/titles/{id}")
def change_title(id: Id, body: TitleChange, db: Database, worker: Background) -> Pick:
    lock_writes(db)
    _get(db, id)
    if body.profile_id is not None and db.get(Profile, body.profile_id) is None:
        raise ApiError(404, "not_found", "This profile does not exist.")
    pick_profile(db, id, body.profile_id)
    pick = pick_of(db, id)
    db.commit()
    worker.wake()
    return pick


@router.get("/titles/{id}/poster", response_class=Response)
def get_poster(id: Id, db: Database, folder: Artwork, v: Text = "") -> Response:
    return _picture(folder, _get(db, id).poster_file, v)


@router.get("/titles/{id}/background", response_class=Response)
def get_background(id: Id, db: Database, folder: Artwork, v: Text = "") -> Response:
    return _picture(folder, _get(db, id).background_file, v)


@router.get("/titles/{id}/lanes")
def get_lanes(id: Id, sessions: FolderSessions, looks: Looking, file: Id | None = None) -> Page[LaneItem]:
    """The first subtitles of the title, or those of one of its files."""
    with sessions() as db:
        _get(db, id)
        files = db.scalars(files_of(id, MediaFile.missing_since.is_(None)).order_by(MediaFile.path)).all()
        if file is not None:
            if file not in files:
                raise _no_file()
            files = [file]
        videos = defaultdict(list)
        links = select(SubtitleVideo.subtitle_file_id, SubtitleVideo.media_file_id)
        for subtitle, video in db.execute(links.where(among(SubtitleVideo.media_file_id, files))):
            videos[subtitle].append(video)
        rows = db.execute(
            select(
                *(SubtitleFile.id, SubtitleFile.raw_path, SubtitleFile.path),
                *(SubtitleFile.size, SubtitleFile.mtime_ns, Root.raw_path.label("root")),
            )
            .join(Root, Root.id == SubtitleFile.root_id)
            .where(
                among(SubtitleFile.id, videos),
                SubtitleFile.match == Match.EXACT,
                SubtitleFile.missing_since.is_(None),
            )
            .order_by(SubtitleFile.path, SubtitleFile.id)
        ).all()
    lanes = []
    for row in [row for row in rows if not is_picture(PurePath(row.path))][:_MOST_LANES]:
        lane = look(looks, partial(read_lane, row.root, row.raw_path, row.size, row.mtime_ns))
        lanes.append(
            LaneItem(
                subtitle_id=row.id,
                file_ids=sorted(videos[row.id]),
                problem=lane.problem,
                lines=lane.lines,
                cues=list(lane.stretches),
                complete=lane.complete,
            )
        )
    return Page.whole(lanes)


@router.post("/files/{id}/retry")
def retry_file(id: Id, sessions: FolderSessions, looks: Looking, worker: Background) -> RetryItem:
    """Reads a video again, and the subtitles beside it whose language is unknown."""
    with sessions() as db:
        file, root = _file_and_root(db, id)
        unknown = db.scalars(
            select(SubtitleFile)
            .join(SubtitleVideo, SubtitleVideo.subtitle_file_id == SubtitleFile.id)
            .where(SubtitleVideo.media_file_id == id, SubtitleFile.missing_since.is_(None))
            .where(SubtitleFile.check_state == CheckState.DONE, SubtitleFile.language.is_(None))
        ).all()
    files: list[MediaFile | SubtitleFile] = [file, *unknown]
    seen = [Seen(path_in(root.raw_path, each.raw_path), each.size, each.mtime_ns) for each in files]
    same = look(looks, lambda: all(map(_is_as_seen, seen)))
    with sessions.begin() as db:
        lock_writes(db)
        now, root = _file_and_root(db, id)
        # One that waits already may be held back because of what happened when it was last tried.
        waits = now.probe_state is ProbeState.PENDING or now.version != file.version
        after_scan = not same or waits or now.missing_since is not None or root.health is not Health.OK
        retry_probe(db, id)
        for subtitle in unknown:
            retry_check(db, subtitle.id)
        if after_scan:
            request_scan(db, root.id, Actor.OWNER)
    worker.wake()
    return RetryItem(state="after_scan" if after_scan else "queued")


def _is_as_seen(file: Seen) -> bool:
    try:
        file.read(lambda path: None)
    except NotAsSeen:
        return False
    return True


def _get(db: Session, id: int) -> MediaTitle:
    title = db.get(MediaTitle, id)
    if title is None:
        raise ApiError(404, "not_found", "This title does not exist.")
    return title


def _file_and_root(db: Session, id: int) -> tuple[MediaFile, Root]:
    file = db.get(MediaFile, id)
    if file is None:
        raise _no_file()
    return file, db.get_one(Root, file.root_id)


def _no_file() -> ApiError:
    return ApiError(404, "not_found", "This file does not exist.")


def _note_opened(sessions: sessionmaker[Session], worker: Worker, id: int) -> None:
    """After the answer. It only decides what is read first, so it need not succeed."""
    write_if_free(sessions, update(MediaTitle).where(MediaTitle.id == id).values(opened_at=datetime.now(UTC)))
    worker.wake()


def _picture(folder: Path, name: str | None, asked: str) -> Response:
    try:
        if not name or PurePath(name).name != name:
            raise FileNotFoundError
        kind = mimetypes.guess_type(name)[0] or ""
        if not kind.startswith("image/"):
            raise FileNotFoundError
        with open(folder / name, "rb", opener=_without_links) as file:
            content = file.read()
    except OSError:
        raise ApiError(404, "no_picture", "There is no picture of this title.") from None
    # The name changes with the picture.
    kept = "private, max-age=31536000, immutable" if asked == name else "no-cache"
    return Response(content, media_type=kind, headers={"Cache-Control": kept})


def _without_links(path: str, flags: int) -> int:
    return os.open(path, flags | os.O_NOFOLLOW)
