import hashlib
import json
import mimetypes
import os
from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from pathlib import Path, PurePath
from time import monotonic
from typing import Annotated, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, Request, Response
from sqlalchemy import and_, or_, select, update
from sqlalchemy.orm import Session, sessionmaker

from submon.api.errors import ApiError, not_found
from submon.api.parts import Asked
from submon.api.routes.scans import scan_item
from submon.api.routes.servers import FolderSessions, FreeSessions, Looking, look
from submon.api.schemas import (
    AllMatching,
    Id,
    KindCount,
    KindCounts,
    LaneItem,
    LanePage,
    Language,
    ListedTitle,
    Page,
    Pick,
    PickBody,
    PickPreview,
    PickPreviewBody,
    RetryItem,
    RetryReason,
    ScanItem,
    SearchText,
    Text,
    TitleChange,
    TitleDetail,
    TitlePage,
    WantedLanguage,
)
from submon.api.service import Background, Database, Snapshot
from submon.api.title_page import files_of, pick_of, title_detail, title_items
from submon.db.engine import among, lock_writes, one_moment, write_if_free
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
from submon.kinds import MediaKind
from submon.library.folders import Looks, TooSlow
from submon.library.languages import is_picture, retry_check
from submon.library.titles import (
    Filters,
    Lane,
    Show,
    Sort,
    count_titles,
    find_titles,
    folders_to_scan,
    read_lane,
)
from submon.library.tracks import path_in, retry_probe
from submon.library.walk import NotAsSeen, Seen
from submon.profiles.assign import pick_profile
from submon.profiles.coverage import COUNTS, Counts, Tally, Wanted, preview_pick
from submon.worker.schedule import request_scan
from submon.worker.supervisor import Worker

_MOST_LANES = 20
_LANES_LIMIT = 15.0
"""Seconds for all of them together."""
_LANE_LIMIT = 5.0

router = APIRouter()


def _artwork(request: Request) -> Path:
    folder: Path = request.app.state.artwork
    return folder


Artwork = Annotated[Path, Depends(_artwork)]


@dataclass(frozen=True)
class _Listing:
    """Which titles are listed, and in which order."""

    filters: Filters
    kind: MediaKind | None
    sort: Sort


def _listing(
    kind: MediaKind | None = None,
    show: Show = "all",
    lang: Language | None = None,
    profile: Id | None = None,
    q: SearchText = "",
    sort: Sort = "name",
) -> _Listing:
    return _Listing(Filters(show, lang, profile, q), kind, sort)


Listing = Annotated[_Listing, Depends(_listing)]


@router.get("/titles")
def list_titles(db: Snapshot, asked: Asked, listing: Listing) -> TitlePage:
    filters, kind, sort = listing.filters, listing.kind, listing.sort
    counts = count_titles(db, filters)
    total, videos = map(sum, zip(*(counts[each] for each in MediaKind if kind in (None, each)), strict=True))
    skip = asked.start(total, lambda id: _places(find_titles(db, filters, kind=kind, sort=sort)).get(id))
    found = find_titles(db, filters, kind=kind, sort=sort, skip=skip, limit=asked.limit)
    return TitlePage(
        items=[
            ListedTitle(**vars(item), matching=found[item.id])
            for item in title_items(db, list(found), filters.profile_id)
        ],
        total=total,
        skip=skip,
        videos=videos,
        kinds=KindCounts(
            **{each.value: KindCount(titles=counts[each][0], videos=counts[each][1]) for each in MediaKind}
        ),
    )


def _places(titles: Iterable[int]) -> dict[int, int]:
    return {id: place for place, id in enumerate(titles)}


@router.get("/titles/between")
def list_ids_between(db: Snapshot, first: Id, last: Id, listing: Listing) -> Page[int]:
    """Those of `GET /titles` from one title to another, with both. None when one of them is not listed."""
    ids = list(find_titles(db, listing.filters, kind=listing.kind, sort=listing.sort))
    places = _places(ids)
    if first not in places or last not in places:
        return Page.whole([])
    begin, end = sorted((places[first], places[last]))
    return Page.whole(ids[begin : end + 1])


@router.get("/titles/{id}")
def get_title(
    id: Id, db: Snapshot, sessions: FreeSessions, worker: Background, afterwards: BackgroundTasks
) -> TitleDetail:
    """Its files are read before those of titles that nobody opened."""
    title = _get(db, id)
    answer = title_detail(db, title)
    afterwards.add_task(_note_opened, sessions, worker, id)
    return answer


@router.post("/titles/{id}/scans")
def scan_title(id: Id, db: Database, worker: Background) -> Page[ScanItem]:
    """Looks only at the folders of this title, one scan for each library folder."""
    lock_writes(db)
    if db.get(MediaTitle, id) is None:
        raise not_found("title")
    scans = []
    for root_id, folders in folders_to_scan(db, id).items():
        root = db.get_one(Root, root_id)
        # The first scan of a library folder is always a whole one: what it finds is not news.
        only = folders if root.last_complete_scan else None
        scans.append(scan_item(request_scan(db, root_id, Actor.OWNER, folders=only), root.name))
    db.commit()
    worker.wake()
    return Page.whole(scans)


@router.patch("/titles/{id}")
def change_title(id: Id, body: TitleChange, db: Database, worker: Background) -> Pick:
    lock_writes(db)
    _get(db, id)
    _check_profile(db, body.profile_id)
    pick_profile(db, [id], body.profile_id)
    pick = pick_of(db, id)
    db.commit()
    worker.wake()
    return pick


@router.post("/titles/profile/preview")
def preview_profile_of_titles(body: PickPreviewBody, db: Snapshot) -> PickPreview:
    """What the same titles and profile would change at `POST /titles/profile`. Nothing is stored."""
    _check_profile(db, body.profile_id)
    titles = chosen_titles(db, body.titles)
    impact = preview_pick(db, titles, body.profile_id)
    return PickPreview(
        titles=len(titles),
        videos=impact.videos,
        titles_changed=impact.titles_changed,
        videos_changed=impact.videos_changed,
        picks=impact.picks,
        now=_wanted(impact.now),
        after=_wanted(impact.after),
        seen=_seen(titles, body.profile_id),
    )


@router.post("/titles/profile", status_code=204)
def pick_profile_for_titles(body: PickBody, db: Database, worker: Background) -> None:
    lock_writes(db)
    _check_profile(db, body.profile_id)
    titles = chosen_titles(db, body.titles)
    if _seen(titles, body.profile_id) != body.seen:
        raise ApiError(
            409, "titles_changed", "These are other titles by now. Nothing was changed. Check them again."
        )
    pick_profile(db, titles, body.profile_id)
    db.commit()
    worker.wake()


def _check_profile(db: Session, id: int | None) -> None:
    if id is not None and db.get(Profile, id) is None:
        raise not_found("profile")


def chosen_titles(db: Session, titles: Collection[int] | AllMatching) -> list[int]:
    if isinstance(titles, AllMatching):
        filters = Filters(titles.show, titles.lang, titles.profile, titles.q)
        left_out = set(titles.without)
        return [id for id in find_titles(db, filters, kind=titles.kind) if id not in left_out]
    return list(db.scalars(select(MediaTitle.id).where(among(MediaTitle.id, titles))))


def _seen(titles: Collection[int], profile_id: int | None) -> str:
    return hashlib.sha256(json.dumps([profile_id, sorted(titles)]).encode()).hexdigest()


def _wanted(counts: Mapping[Wanted, Counts]) -> list[WantedLanguage]:
    return [
        WantedLanguage.of(Tally.of(found), language=language, required=required)
        for (language, required), found in counts.items()
    ]


@router.get("/titles/{id}/poster", response_class=Response)
def get_poster(id: Id, sessions: FreeSessions, folder: Artwork, v: Text = "") -> Response:
    with sessions() as db:
        name = _get(db, id).poster_file
    return _picture(folder, name, v)


@router.get("/titles/{id}/background", response_class=Response)
def get_background(id: Id, sessions: FreeSessions, folder: Artwork, v: Text = "") -> Response:
    with sessions() as db:
        name = _get(db, id).background_file
    return _picture(folder, name, v)


@router.get("/titles/{id}/lanes")
def get_lanes(id: Id, sessions: FolderSessions, looks: Looking, file: Id | None = None) -> LanePage:
    """The first subtitles of the title, or those of one of its files."""
    with sessions() as db, one_moment(db):
        _get(db, id)
        files = db.scalars(files_of(id, MediaFile.missing_since.is_(None)).order_by(MediaFile.path)).all()
        if file is not None:
            if file not in files:
                raise not_found("file")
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
            .where(among(SubtitleFile.id, videos), COUNTS)
            .order_by(SubtitleFile.path, SubtitleFile.id)
        ).all()
    texts = [row for row in rows if not is_picture(PurePath(row.path))]
    lanes = []
    slow = set[bytes]()
    end = monotonic() + _LANES_LIMIT
    for row in texts[:_MOST_LANES]:
        read = partial(read_lane, row.root, row.raw_path, row.size, row.mtime_ns)
        # Each try at a disk that hangs would take one of the few places there are for looking at folders.
        within = 0.0 if row.root in slow else min(_LANE_LIMIT, end - monotonic())
        lane = _in_time(looks, read, within)
        if lane.problem == "too_slow":
            slow.add(row.root)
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
    return LanePage(items=lanes, total=len(texts))


def _in_time(looks: Looks, read: Callable[[], Lane], within: float) -> Lane:
    try:
        return looks.run(lambda stopped: read(), within=within)
    except TooSlow:
        return Lane("too_slow")


@router.post("/files/{id}/retry")
def retry_file(id: Id, sessions: FolderSessions, looks: Looking, worker: Background) -> RetryItem:
    """Reads a video again, and the subtitles beside it whose language is unknown."""
    with sessions() as db:
        file, root = _file_and_root(db, id)
        not_understood = and_(SubtitleFile.check_state == CheckState.DONE, SubtitleFile.language.is_(None))
        unknown = db.scalars(
            select(SubtitleFile)
            .join(SubtitleVideo, SubtitleVideo.subtitle_file_id == SubtitleFile.id)
            .where(SubtitleVideo.media_file_id == id, SubtitleFile.missing_since.is_(None))
            .where(or_(not_understood, SubtitleFile.check_state == CheckState.PENDING))
        ).all()
    files: list[MediaFile | SubtitleFile] = [file, *unknown]
    seen = [Seen(path_in(root.raw_path, each.raw_path), each.size, each.mtime_ns) for each in files]
    differs = look(looks, lambda: next(filter(None, map(_difference, seen)), None))
    with sessions.begin() as db:
        lock_writes(db)
        now, root = _file_and_root(db, id)
        waits = now.probe_state is ProbeState.PENDING
        reason: RetryReason | None = None
        if root.health is not Health.OK:
            reason = "folder_unavailable"
        elif now.missing_since is not None:
            reason = "gone"
        elif differs and now.version == file.version:
            # Otherwise a scan has just seen the change.
            reason = differs
        elif any(worker.is_held(type(each), each.id) for each in files):
            reason = "held"
        retry_probe(db, id)
        for subtitle in unknown:
            retry_check(db, subtitle.id)
        if reason:
            request_scan(db, root.id, Actor.OWNER)
    worker.wake()
    if reason:
        return RetryItem(state="after_scan", reason=reason)
    return RetryItem(state="reading" if waits and worker.is_reading(id) else "queued", reason=None)


def _difference(file: Seen) -> Literal["gone", "changed"] | None:
    try:
        file.read(lambda path: None)
    except NotAsSeen as error:
        return "gone" if error.gone else "changed"
    return None


def _get(db: Session, id: int) -> MediaTitle:
    title = db.get(MediaTitle, id)
    if title is None:
        raise not_found("title")
    return title


def _file_and_root(db: Session, id: int) -> tuple[MediaFile, Root]:
    file = db.get(MediaFile, id)
    if file is None:
        raise not_found("file")
    return file, db.get_one(Root, file.root_id)


def _note_opened(sessions: sessionmaker[Session], worker: Worker, id: int) -> None:
    """After the answer. It only decides what is read first, so it need not succeed."""
    opened = update(MediaTitle).where(MediaTitle.id == id).values(opened_at=datetime.now(UTC))
    write_if_free(sessions, lambda db: db.execute(opened))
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
