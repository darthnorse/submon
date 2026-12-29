"""What the web pages show of titles: a row of the list, and the page of one."""

from collections import Counter, defaultdict
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import PurePath
from typing import Any, Literal, cast
from urllib.parse import urlencode

from sqlalchemy import and_, exists, func, select
from sqlalchemy.orm import Session

from submon.api.schemas import (
    Detected,
    EpisodeItem,
    FileItem,
    FileLanguage,
    LanguageStatus,
    Pick,
    ProfileRef,
    SeasonItem,
    ServerSubtitleItem,
    SubtitleItem,
    TitleDetail,
    TitleItem,
    TitleLanguage,
    TrackItem,
    UnknownReason,
)
from submon.api.service import API
from submon.db.engine import among
from submon.db.models import (
    CheckOfTiming,
    CheckState,
    Coverage,
    Episode,
    Event,
    EventKind,
    Health,
    LanguageResult,
    MediaFile,
    MediaFileTitle,
    MediaTitle,
    ProbeState,
    Profile,
    Root,
    ServerSubtitle,
    SubtitleFile,
    SubtitleVideo,
    TimingCheck,
    Track,
    TrackKind,
)
from submon.kinds import CoverageStatus, Form, Match, MediaKind, OnServer
from submon.library.connection import the_server
from submon.library.languages import as_found, is_picture, resolve_language
from submon.library.titles import common_folders
from submon.media import is_extractable
from submon.names.tags import base_of
from submon.profiles.assign import picked_profile
from submon.profiles.coverage import (
    Evidence,
    Tally,
    count_statuses,
    evidence,
    has_tracks,
    is_commentary,
    language_of,
    per_video,
    rule_languages,
    state_on_server,
    video_columns,
)
from submon.profiles.model import CoverageReason

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)

type _Order = Callable[[str], tuple[int, str]]


def _address(id: int, picture: Literal["poster", "background"], name: str | None) -> str | None:
    return f"{API}/titles/{id}/{picture}?{urlencode({'v': name})}" if name else None


def pick_of(db: Session, id: int) -> Pick:
    return Pick(**vars(picked_profile(db, id)))


def files_of(title_id: int, *where: Any) -> Any:
    return (
        select(MediaFile.id)
        .join(MediaFileTitle, MediaFileTitle.media_file_id == MediaFile.id)
        .where(MediaFileTitle.title_id == title_id, *where)
        .distinct()
    )


def title_items(db: Session, ids: Sequence[int], profile_id: int | None = None) -> list[TitleItem]:
    """In the order of `ids`. With a profile the statuses are those of its files."""
    titles = {title.id: title for title in db.scalars(select(MediaTitle).where(MediaTitle.id.in_(ids)))}
    of_these = MediaFileTitle.title_id.in_(ids)
    files: defaultdict[int, dict[int, Any]] = defaultdict(dict)
    videos, unread, away = (defaultdict[int, set[Any]](set) for _ in range(3))
    linked = (
        select(*video_columns(Root.media_type, MediaFile.id), MediaFile.id, MediaFile.path)
        .add_columns(MediaFile.duration, MediaFile.profile_id, MediaFile.probe_state)
        .add_columns(Root.path.label("root"), Root.health)
        .join(MediaFile, MediaFile.id == MediaFileTitle.media_file_id)
        .join(Root, Root.id == MediaFile.root_id)
        .where(of_these, MediaFile.missing_since.is_(None))
    )
    for row in db.execute(linked):
        # A file with two episodes is linked twice.
        files[row.title_id][row.id] = row
        video = row.episode_id, row.file_id
        videos[row.title_id].add(video)
        if row.health is not Health.OK:
            away[row.title_id].add(video)
        elif row.probe_state is ProbeState.PENDING:
            unread[row.title_id].add(video)
    audio = _audio(db, of_these)
    names = dict(db.execute(select(Profile.id, Profile.name)).all())
    rules = rule_languages(db)
    statuses = defaultdict(list)
    for required in (True, False):
        where = [of_these, Coverage.required == required]
        if profile_id is not None:
            where.append(Coverage.profile_id == profile_id)
        found = per_video(*where)
        for (title, language), counts in count_statuses(db, found, "title_id", "language").items():
            statuses[title].append(_title_language(language, required, counts))
    items = []
    for title in map(titles.__getitem__, ids):
        its_files = files[title.id].values()
        profiles = {file.profile_id for file in its_files} & names.keys()
        order = _order(rules, profiles if profile_id is None else {profile_id})
        durations = [file.duration for file in its_files if file.duration]
        items.append(
            TitleItem(
                id=title.id,
                kind=title.kind,
                name=title.name,
                year=title.year,
                poster=_address(title.id, "poster", title.poster_file),
                videos=len(videos[title.id]),
                unread=len(unread[title.id]),
                away=len(away[title.id]),
                file_count=len(its_files),
                duration=max(durations, default=None) if title.kind is MediaKind.MOVIE else None,
                folders=common_folders((file.root, file.path) for file in its_files),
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
        # A file with two episodes is linked twice.
        select(*columns, func.count(Track.id.distinct()).label("tracks"))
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


def title_detail(db: Session, title: MediaTitle) -> TitleDetail:
    [item] = title_items(db, [title.id])
    order = _order(rule_languages(db), {profile.id for profile in item.profiles})
    present = MediaFile.missing_since.is_(None)
    ids = db.scalars(files_of(title.id, present)).all() or db.scalars(files_of(title.id)).all()
    files = _file_items(db, ids, order)
    videos = _video_items(db, title.id, files, order) if title.kind is MediaKind.SERIES else []
    seasons = defaultdict(list)
    for season, episode in videos:
        if season is not None:
            seasons[season].append(episode)
    unnumbered = [episode for season, episode in videos if season is None]
    return TitleDetail(
        **vars(item),
        summary=title.summary,
        imdb_id=title.imdb_id,
        tmdb_id=title.tmdb_id,
        tvdb_id=title.tvdb_id,
        background=_address(title.id, "background", title.background_file),
        pick=pick_of(db, title.id),
        other_languages=_others(files, {each.language for each in item.languages}),
        files=files,
        seasons=[
            SeasonItem(season=season, languages=_of_season(episodes, order), episodes=episodes)
            for season, episodes in sorted(seasons.items())
        ],
        unnumbered=unnumbered,
        unnumbered_languages=_of_season(unnumbered, order),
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
    subtitles: list[TrackItem | SubtitleItem | ServerSubtitleItem] = [
        each for each in file.tracks if each.kind is TrackKind.SUBTITLE
    ]
    subtitles += [each for each in file.subtitles if each.match is Match.EXACT]
    subtitles += [each for each in file.on_server if each.state is OnServer.RIGHT]
    return {each.language for each in subtitles if each.form is not Form.FORCED}


def _others(files: Iterable[FileItem], wanted: Collection[str]) -> list[str]:
    found = {language for file in files for language in _subtitle_languages(file) if language}
    return sorted(language for language in found if base_of(language) not in wanted)


def _file_items(db: Session, ids: Sequence[int], order: _Order) -> list[FileItem]:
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
    found = db.execute(rows).all()
    stored = db.scalars(select(Coverage).where(among(Coverage.media_file_id, ids))).all()
    explained = evidence(db, [file for file, _, _ in found], stored)
    on_server = _server_items(db, ids, {id for why in explained.values() for id in why.waits_for})
    languages = defaultdict(list)
    for row in stored:
        why = explained.get(row.id, Evidence(None, (), ()))
        languages[row.media_file_id].append(
            FileLanguage(
                language=row.language,
                required=row.required,
                status=row.status,
                reason=CoverageReason(row.reason),
                choice=why.choice,
                tracks=sorted(why.tracks),
                subtitles=sorted(why.subtitles),
                on_server=sorted(why.on_server),
            )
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
            on_server=on_server[file.id],
        )
        for file, root, profile in found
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
        is_readable=is_extractable(track.codec),
        is_default=track.is_default,
        commentary=is_commentary(track.title),
    )


def _language_before(subtitle: SubtitleFile, found: LanguageResult | None) -> str | None:
    if found is None or subtitle.check_state is not CheckState.PENDING:
        return None
    return resolve_language(subtitle.name_language, as_found(found)).language


_NEW_TEXT = (
    *(EventKind.ADDED, EventKind.REPLACED, EventKind.BACK),
    *(EventKind.SUBTITLE_SAVED, EventKind.SUBTITLE_RETIMED),
)


def _replaced_since(db: Session, files: Collection[int]) -> set[tuple[int, str]]:
    """By video, the paths of the subtitles beside it that are as they were before it was replaced."""
    changes = (
        select(Event.media_file_id, MediaFile.root_id, Event.at, Event.detail)
        .join(MediaFile, MediaFile.id == Event.media_file_id)
        .where(
            *(among(Event.media_file_id, files), Event.kind.in_(_NEW_TEXT)),
            # One that comes back as it was is not new.
            Event.reason.is_distinct_from("found_again"),
        )
        .order_by(Event.id)
    )
    video_at: dict[int, datetime] = {}
    subtitle_at: dict[tuple[int, str], datetime] = {}
    for file, root, at, detail in db.execute(changes):
        if file is not None and detail["type"] == "video":
            video_at[file] = at
        else:
            subtitle_at[root, detail["path"]] = at
    beside = (
        select(SubtitleVideo.media_file_id, SubtitleFile.root_id, SubtitleFile.path)
        .join(SubtitleFile, SubtitleFile.id == SubtitleVideo.subtitle_file_id)
        .join(MediaFile, MediaFile.id == SubtitleVideo.media_file_id)
        .where(
            *(among(SubtitleVideo.media_file_id, video_at), SubtitleFile.match == Match.EXACT),
            # Its first version came with the video, so that nothing was replaced.
            MediaFile.version > 1,
            ~exists().where(
                *(TimingCheck.subtitle_file_id == SubtitleFile.id, TimingCheck.media_file_id == MediaFile.id),
                TimingCheck.subtitle_version == SubtitleFile.version,
                *(TimingCheck.file_version == MediaFile.version, TimingCheck.state == CheckOfTiming.DONE),
            ),
        )
    )
    return {
        (file, path)
        for file, root, path in db.execute(beside)
        if (root, path) not in subtitle_at or subtitle_at[root, path] < video_at[file]
    }


def _subtitle_items(db: Session, files: Collection[int]) -> defaultdict[int, list[SubtitleItem]]:
    found: defaultdict[int, list[SubtitleItem]] = defaultdict(list)
    rows = (
        select(SubtitleVideo.media_file_id, SubtitleFile, LanguageResult)
        .join(SubtitleFile, SubtitleFile.id == SubtitleVideo.subtitle_file_id)
        .outerjoin(LanguageResult, LanguageResult.subtitle_file_id == SubtitleFile.id)
        .where(among(SubtitleVideo.media_file_id, files), SubtitleFile.missing_since.is_(None))
        .order_by(SubtitleFile.path, SubtitleFile.id)
    )
    older = _replaced_since(db, files)
    for file, subtitle, result in db.execute(rows):
        language, reason = language_of(subtitle)
        path = PurePath(subtitle.path)
        # What was found in the text before it changed is kept until it is read again.
        is_now = result is not None and result.version == subtitle.version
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
                reason=cast("UnknownReason | None", reason),
                language_from=subtitle.language_from,
                name_language=subtitle.name_language,
                language_before=_language_before(subtitle, result),
                detected=Detected.of(result if is_now else None),
                older_than_video=(file, subtitle.path) in older,
            )
        )
    return found


def _server_items(
    db: Session, files: Collection[int], needed: Collection[int]
) -> defaultdict[int, list[ServerSubtitleItem]]:
    found: defaultdict[int, list[ServerSubtitleItem]] = defaultdict(list)
    server = the_server(db)
    rows = (
        select(ServerSubtitle, MediaFile.version)
        .join(MediaFile, MediaFile.id == ServerSubtitle.media_file_id)
        .where(among(ServerSubtitle.media_file_id, files))
        .order_by(ServerSubtitle.id)
    )
    for held, version in db.execute(rows):
        state = state_on_server(held, version)
        may_be_beside = state is OnServer.WAITING and not held.apart
        if server is None or state is OnServer.BESIDE or may_be_beside:
            continue
        found[held.media_file_id].append(
            ServerSubtitleItem(
                id=held.id,
                server=server.kind,
                title=held.title,
                format=held.ending,
                form=held.form,
                language=held.language,
                tag=held.tag,
                state=state,
                needed=held.id in needed,
            )
        )
    return found
