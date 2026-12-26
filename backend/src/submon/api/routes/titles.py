import mimetypes
import os
from collections import Counter, defaultdict
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path, PurePath
from typing import Annotated, Any, Literal
from urllib.parse import urlencode

from fastapi import APIRouter, BackgroundTasks, Depends, Request, Response
from sqlalchemy import and_, func, select, update
from sqlalchemy.orm import Session, sessionmaker

from submon.api.errors import ApiError
from submon.api.routes.servers import FolderSessions, FreeSessions, Looking, look
from submon.api.schemas import (
    Detected,
    EpisodeItem,
    FileItem,
    FileLanguage,
    Id,
    KindCount,
    KindCounts,
    LaneItem,
    Language,
    LanguageStatus,
    ListedTitle,
    Page,
    PageNumber,
    Pick,
    ProfileRef,
    RetryItem,
    SeasonItem,
    SubtitleItem,
    Text,
    TitleChange,
    TitleDetail,
    TitleItem,
    TitleLanguage,
    TitlePage,
    TrackItem,
    turn_to,
)
from submon.api.service import API, Background, Database
from submon.db.engine import among, lock_writes, write_if_free
from submon.db.models import (
    Actor,
    CheckState,
    Coverage,
    Episode,
    Health,
    LanguageResult,
    MediaFile,
    MediaFileTitle,
    MediaTitle,
    ProbeState,
    Profile,
    Root,
    SubtitleFile,
    SubtitleVideo,
    Track,
    TrackKind,
)
from submon.kinds import CoverageStatus, Form, Match, MediaKind
from submon.library.languages import is_picture, retry_check
from submon.library.titles import (
    Filters,
    Show,
    Sort,
    common_folders,
    count_titles,
    find_titles,
    present_files,
    read_lane,
)
from submon.library.tracks import path_in, retry_probe
from submon.library.walk import NotAsSeen, Seen
from submon.names.tags import base_of
from submon.profiles.assign import pick_profile, picked_profile
from submon.profiles.coverage import (
    Tally,
    count_statuses,
    has_tracks,
    is_commentary,
    language_of,
    per_video,
    rule_languages,
)
from submon.worker.schedule import request_scan
from submon.worker.supervisor import Worker

_PER_PAGE = 25
_MOST_LANES = 20
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)

router = APIRouter()


def _artwork(request: Request) -> Path:
    folder: Path = request.app.state.artwork
    return folder


Artwork = Annotated[Path, Depends(_artwork)]

type _Order = Callable[[str], tuple[int, str]]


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
        items=[ListedTitle(**vars(item), matching=found[item.id]) for item in _items(db, list(found))],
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
    answer = _detail(db, title)
    afterwards.add_task(_note_opened, sessions, worker, id)
    return answer


@router.patch("/titles/{id}")
def change_title(id: Id, body: TitleChange, db: Database, worker: Background) -> Pick:
    lock_writes(db)
    _get(db, id)
    if body.profile_id is not None and db.get(Profile, body.profile_id) is None:
        raise ApiError(404, "not_found", "This profile does not exist.")
    pick_profile(db, id, body.profile_id)
    pick = _pick(db, id)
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
        files = db.scalars(_files_of(id, MediaFile.missing_since.is_(None)).order_by(MediaFile.path)).all()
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


def _pick(db: Session, id: int) -> Pick:
    return Pick(**vars(picked_profile(db, id)))


def _address(id: int, picture: Literal["poster", "background"], name: str | None) -> str | None:
    return f"{API}/titles/{id}/{picture}?{urlencode({'v': name})}" if name else None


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


def _files_of(title_id: int, *where: Any) -> Any:
    return (
        select(MediaFile.id)
        .join(MediaFileTitle, MediaFileTitle.media_file_id == MediaFile.id)
        .where(MediaFileTitle.title_id == title_id, *where)
        .distinct()
    )


def _items(db: Session, ids: Sequence[int]) -> list[TitleItem]:
    """In the order of `ids`."""
    titles = {title.id: title for title in db.scalars(select(MediaTitle).where(MediaTitle.id.in_(ids)))}
    of_these = MediaFileTitle.title_id.in_(ids)
    videos = count_statuses(db, per_video(of_these, files=present_files()), "title_id")
    files = defaultdict(list)
    linked = (
        select(MediaFileTitle.title_id, MediaFile.path, MediaFile.duration, MediaFile.profile_id)
        .add_columns(Root.path.label("root"))
        .join(MediaFile, MediaFile.id == MediaFileTitle.media_file_id)
        .join(Root, Root.id == MediaFile.root_id)
        .where(of_these, MediaFile.missing_since.is_(None))
        # A file with two episodes is linked twice.
        .group_by(MediaFileTitle.title_id, MediaFile.id)
    )
    for row in db.execute(linked):
        files[row.title_id].append(row)
    audio = _audio(db, of_these)
    names = dict(db.execute(select(Profile.id, Profile.name)).all())
    rules = rule_languages(db)
    statuses = defaultdict(list)
    for required in (True, False):
        found = per_video(of_these, Coverage.required == required)
        for (title, language), counts in count_statuses(db, found, "title_id", "language").items():
            statuses[title].append(_title_language(language, required, counts))
    items = []
    for title in map(titles.__getitem__, ids):
        profiles = {file.profile_id for file in files[title.id]} & names.keys()
        order = _order(rules, profiles)
        durations = [file.duration for file in files[title.id] if file.duration]
        items.append(
            TitleItem(
                id=title.id,
                kind=title.kind,
                name=title.name,
                year=title.year,
                poster=_address(title.id, "poster", title.poster_file),
                videos=sum(videos[title.id,].values()),
                file_count=len(files[title.id]),
                duration=max(durations, default=None) if title.kind is MediaKind.MOVIE else None,
                folders=common_folders((file.root, file.path) for file in files[title.id]),
                audio=[language for language, _ in audio[title.id].most_common()],
                profiles=[ProfileRef(id=id, name=names[id]) for id in sorted(profiles)],
                languages=sorted(statuses[title.id], key=lambda each: order(each.language)),
            )
        )
    return items


def _audio(db: Session, of_these: Any) -> defaultdict[int, Counter[str | None]]:
    columns = (
        *(MediaFileTitle.title_id, Track.language, Track.title),
        *(MediaFile.probe_state, MediaFile.version, MediaFile.tracks_version),
    )
    tracks = (
        select(*columns, func.count().label("tracks"))
        .join(MediaFile, MediaFile.id == MediaFileTitle.media_file_id)
        .join(Track, and_(Track.media_file_id == MediaFile.id, Track.kind == TrackKind.AUDIO))
        .where(of_these, MediaFile.missing_since.is_(None))
        .group_by(*columns)
    )
    found: defaultdict[int, Counter[str | None]] = defaultdict(Counter)
    for row in db.execute(tracks):
        if has_tracks(row) and not is_commentary(row.title):
            found[row.title_id][row.language] += row.tracks
    return found


def _title_language(language: str, required: bool, counts: Mapping[CoverageStatus, int]) -> TitleLanguage:
    only = next(iter(counts)) if sum(counts.values()) == 1 else None
    return TitleLanguage.of(Tally.of(counts), language=language, required=required, status=only)


def _order(rules: Sequence[Any], profiles: Collection[int]) -> _Order:
    """Where a language comes among those of some profiles."""
    languages = list(dict.fromkeys(rule.language for rule in rules if rule.profile_id in profiles))
    places = {language: place for place, language in enumerate(languages)}
    return lambda language: (places.get(language, len(places)), language)


def _detail(db: Session, title: MediaTitle) -> TitleDetail:
    [item] = _items(db, [title.id])
    order = _order(rule_languages(db), {profile.id for profile in item.profiles})
    present = MediaFile.missing_since.is_(None)
    ids = db.scalars(_files_of(title.id, present)).all() or db.scalars(_files_of(title.id)).all()
    files = _file_items(db, ids, order)
    videos = _video_items(db, title.id, files, order) if title.kind is MediaKind.SERIES else []
    seasons = defaultdict(list)
    for season, episode in videos:
        if season is not None:
            seasons[season].append(episode)
    return TitleDetail(
        **vars(item),
        summary=title.summary,
        imdb_id=title.imdb_id,
        tmdb_id=title.tmdb_id,
        tvdb_id=title.tvdb_id,
        background=_address(title.id, "background", title.background_file),
        pick=_pick(db, title.id),
        other_languages=_others(files, {each.language for each in item.languages}),
        files=files,
        seasons=[
            SeasonItem(season=season, languages=_of_season(episodes, order), episodes=episodes)
            for season, episodes in sorted(seasons.items())
        ],
        unnumbered=[episode for season, episode in videos if season is None],
    )


def _of_season(episodes: Iterable[EpisodeItem], order: _Order) -> list[TitleLanguage]:
    counts: defaultdict[tuple[str, bool], Counter[CoverageStatus]] = defaultdict(Counter)
    for episode in episodes:
        for each in episode.languages:
            counts[each.language, each.required][each.status] += 1
    languages = [_title_language(*key, found) for key, found in counts.items()]
    return sorted(languages, key=lambda each: (not each.required, order(each.language)))


def _video_items(
    db: Session, title_id: int, files: Sequence[FileItem], order: _Order
) -> list[tuple[int | None, EpisodeItem]]:
    """The videos of a show with their season, in order. It is None for those that are no known episode."""
    statuses = defaultdict(list)
    for required in (True, False):
        found = per_video(MediaFileTitle.title_id == title_id, Coverage.required == required)
        for row in db.execute(found):
            status = LanguageStatus(language=row.language, required=required, status=row.status)
            statuses[row.episode_id, row.file_id].append(status)
    by_id = {file.id: file for file in files}
    held = defaultdict(list)
    links = select(MediaFileTitle.episode_id, MediaFileTitle.media_file_id).where(
        MediaFileTitle.title_id == title_id
    )
    for id, file in db.execute(links.order_by(MediaFileTitle.media_file_id)):
        if file in by_id:
            held[id, None if id else file].append(by_id[file])
    episodes: dict[int | None, Episode] = {
        episode.id: episode for episode in db.scalars(select(Episode).where(Episode.title_id == title_id))
    }
    items = []
    for video, its_files in held.items():
        episode = episodes.get(video[0])
        languages = sorted(statuses[video], key=lambda each: order(each.language))
        tracks = [track for each in its_files for track in each.tracks]
        audio = [each.language for each in tracks if each.kind is TrackKind.AUDIO and not each.commentary]
        items.append(
            (
                episode.season if episode else None,
                EpisodeItem(
                    id=episode.id if episode else None,
                    number=episode.number if episode else None,
                    name=episode.name if episode else None,
                    file_ids=[each.id for each in its_files],
                    audio=list(dict.fromkeys(audio)),
                    languages=languages,
                    other_languages=_others(its_files, {each.language for each in languages}),
                ),
            )
        )
    return sorted(items, key=lambda each: (each[0] or 0, each[1].number or 0, each[1].file_ids))


def _subtitle_languages(file: FileItem) -> set[str | None]:
    """Of those that can count for a rule."""
    subtitles: list[TrackItem | SubtitleItem] = [
        each for each in file.tracks if each.kind is TrackKind.SUBTITLE
    ]
    subtitles += [each for each in file.subtitles if each.match is Match.EXACT]
    return {each.language for each in subtitles if each.form is not Form.FORCED}


def _others(files: Iterable[FileItem], wanted: Collection[str]) -> list[str]:
    found = {language for file in files for language in _subtitle_languages(file) if language}
    return sorted(language for language in found if base_of(language) not in wanted)


def _file_items(db: Session, ids: Sequence[int], order: _Order) -> list[FileItem]:
    languages = defaultdict(list)
    for row in db.scalars(select(Coverage).where(among(Coverage.media_file_id, ids))):
        languages[row.media_file_id].append(
            FileLanguage(language=row.language, required=row.required, status=row.status, reason=row.reason)
        )
    tracks = defaultdict(list)
    in_order = select(Track).where(among(Track.media_file_id, ids)).order_by(Track.stream_index)
    for track in db.scalars(in_order):
        tracks[track.media_file_id].append(_track_item(track))
    subtitles = _subtitle_items(db, ids)
    rows = (
        select(MediaFile, Root, Profile)
        .join(Root, Root.id == MediaFile.root_id)
        .outerjoin(Profile, Profile.id == MediaFile.profile_id)
        .where(among(MediaFile.id, ids))
        .order_by(MediaFile.path, MediaFile.id)
    )
    return [
        FileItem(
            id=file.id,
            root_id=root.id,
            root_name=root.name,
            root_path=root.path,
            root_health=root.health,
            path=file.path,
            size=file.size,
            modified=_EPOCH + timedelta(microseconds=file.mtime_ns // 1000),
            missing_since=file.missing_since,
            duration=file.duration,
            state=file.probe_state,
            read_before=file.tracks_version is not None,
            message=file.probe_message,
            profile=ProfileRef(id=profile.id, name=profile.name) if profile else None,
            profile_source=file.profile_source,
            languages=sorted(languages[file.id], key=lambda each: order(each.language)),
            tracks=tracks[file.id] if has_tracks(file) else [],
            subtitles=subtitles[file.id],
        )
        for file, root, profile in db.execute(rows)
    ]


def _track_item(track: Track) -> TrackItem:
    return TrackItem(
        index=track.stream_index,
        kind=track.kind,
        codec=track.codec,
        language=track.language,
        tag=track.tag,
        title=track.title,
        form=track.form,
        is_text=track.is_text,
        is_default=track.is_default,
        commentary=is_commentary(track.title),
    )


def _subtitle_items(db: Session, files: Collection[int]) -> defaultdict[int, list[SubtitleItem]]:
    found: defaultdict[int, list[SubtitleItem]] = defaultdict(list)
    rows = (
        select(SubtitleVideo.media_file_id, SubtitleFile, LanguageResult)
        .join(SubtitleFile, SubtitleFile.id == SubtitleVideo.subtitle_file_id)
        .outerjoin(LanguageResult, detected_now())
        .where(among(SubtitleVideo.media_file_id, files), SubtitleFile.missing_since.is_(None))
        .order_by(SubtitleFile.path, SubtitleFile.id)
    )
    for file, subtitle, result in db.execute(rows):
        language, reason = language_of(subtitle)
        path = PurePath(subtitle.path)
        found[file].append(
            SubtitleItem(
                id=subtitle.id,
                path=subtitle.path,
                format=path.suffix.lower().removeprefix("."),
                is_text=not is_picture(path),
                match=subtitle.match,
                form=subtitle.form,
                state=subtitle.check_state,
                language=language,
                reason=reason,
                language_from=subtitle.language_from,
                name_language=subtitle.name_language,
                detected=detected(result),
            )
        )
    return found


def detected_now() -> Any:
    """Joins what was found in the text of a subtitle as it is now."""
    return and_(
        LanguageResult.subtitle_file_id == SubtitleFile.id,
        LanguageResult.version == SubtitleFile.version,
    )


def detected(result: LanguageResult | None) -> Detected | None:
    return None if result is None else Detected.model_validate(result, from_attributes=True)
