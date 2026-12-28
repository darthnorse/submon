import os
from collections import defaultdict
from collections.abc import Collection, Iterable, Iterator, Sequence
from itertools import batched
from typing import Any

from sqlalchemy import ColumnElement, Row, and_, delete, func, insert, literal, select, update
from sqlalchemy.orm import Session

from submon.db.engine import among
from submon.db.models import CheckState, MediaFile, ServerSubtitle, SubtitleFile, SubtitleVideo
from submon.kinds import Form, Match, OnServer
from submon.library.walk import Found
from submon.names.subtitle import SubtitleName, parse_subtitle, stem_key

_FOLDERS = frozenset({"subs", "subtitles"})
_BATCH = 500


def join_pairs(files: Iterable[Found]) -> list[Found]:
    """Gives an .idx and its .sub as one file under the name of the .idx."""
    files = list(files)
    pictures = {_split(file.name)[0]: file for file in files if _split(file.name)[1] == "sub"}
    paired: set[str] = set()
    joined: list[Found] = []
    for file in files:
        stem, extension = _split(file.name)
        if extension == "idx" and (other := pictures.get(stem)):
            paired.add(other.name)
            time = max(file.mtime_ns, other.mtime_ns)
            file = Found(file.name, file.size + other.size, time, file.kind)
        joined.append(file)
    return [file for file in joined if file.name not in paired]


def inside(model: type[MediaFile | SubtitleFile], root_id: int, folder: bytes) -> ColumnElement[bool]:
    """Files directly in a folder, given as its path below the root; b"" is the root itself."""
    begin = len(folder) + 2 if folder else 1
    directly = func.instr(func.substr(model.raw_path, begin), literal(b"/")) == 0
    return and_(below(model, root_id, folder), directly)


def below(model: type[MediaFile | SubtitleFile], root_id: int, folder: bytes) -> ColumnElement[bool]:
    """Files at any depth in a folder. As a range, because an index can answer that."""
    conditions = [model.root_id == root_id]
    if folder:
        # "0" is the character after "/".
        conditions += [model.raw_path > folder + b"/", model.raw_path < folder + b"0"]
    return and_(*conditions)


def attach(db: Session, root_id: int, folder: bytes) -> None:
    """Works out again which videos the present subtitles of a folder belong to, and what their names say.

    The videos whose subtitles this changes are marked for a new look at their coverage.
    """
    videos = _videos(db, root_id, folder)
    if not videos and _is_for_subtitles(folder):
        folder = _parent(folder)
        videos = _videos(db, root_id, folder)
    by_key: defaultdict[str, list[str]] = defaultdict(list)
    for name in videos:
        by_key[stem_key(name)].append(name)

    rows = [(row, False) for row in _subtitles(db, inside(SubtitleFile, root_id, folder))]
    for beside in _subtitle_folders(db, root_id, folder):
        if not _videos(db, root_id, beside):
            rows += [(row, True) for row in _subtitles(db, inside(SubtitleFile, root_id, beside))]
    linked = links_of(db, [row.id for row, _ in rows])
    sizes = {len(key) for key in by_key}

    changes: list[dict[str, Any]] = []
    added: list[dict[str, int]] = []
    stale: set[int] = set()
    for row, beside_video in rows:
        read = _parse(os.fsdecode(row.raw_path.rpartition(b"/")[2]), by_key, sizes, beside_video=beside_video)
        values = {"name_language": read.language, "form": read.form, "match": read.match}
        before, after = linked.get(row.id, set()), {videos[name] for name in read.videos}
        renamed = (row.name_language, row.form, row.match) != tuple(values.values())
        if renamed:
            # The language was settled with the old name in mind.
            again = row.name_language != read.language
            state = CheckState.PENDING if again else row.check_state
            changes.append({"id": row.id, **values, "check_state": state})
        if before != after:
            if before - after:
                db.execute(
                    delete(SubtitleVideo).where(
                        SubtitleVideo.subtitle_file_id == row.id,
                        SubtitleVideo.media_file_id.in_(before - after),
                    )
                )
            added += [{"subtitle_file_id": row.id, "media_file_id": video} for video in after - before]
        if renamed or before != after:
            stale |= before | after
    if changes:
        db.execute(update(SubtitleFile), changes)
    if added:
        db.execute(insert(SubtitleVideo), added)
    mark_changed(db, stale)


def links_of(db: Session, subtitles: Iterable[int]) -> dict[int, set[int]]:
    found: defaultdict[int, set[int]] = defaultdict(set)
    for ids in batched(subtitles, _BATCH, strict=False):
        links = select(SubtitleVideo.subtitle_file_id, SubtitleVideo.media_file_id)
        for subtitle, video in db.execute(links.where(SubtitleVideo.subtitle_file_id.in_(ids))):
            found[subtitle].add(video)
    return found


def mark_stale(db: Session, videos: Collection[int]) -> None:
    if videos:
        db.execute(update(MediaFile), [{"id": video, "coverage_stale": True} for video in videos])


def mark_changed(db: Session, videos: Collection[int]) -> None:
    """For videos beside which a subtitle came, went or changed. The media server may have kept its own of a
    text that is no longer there."""
    if not videos:
        return
    mark_stale(db, videos)
    db.execute(
        update(ServerSubtitle)
        .where(among(ServerSubtitle.media_file_id, videos), ServerSubtitle.state == OnServer.BESIDE)
        .values(state=OnServer.WAITING, file_version=None),
        execution_options={"synchronize_session": False},
    )


def _parse(
    name: str, by_key: dict[str, list[str]], sizes: Collection[int], *, beside_video: bool
) -> SubtitleName:
    """`sizes` are the lengths of the keys."""
    if len(by_key) == 1:
        [names] = by_key.values()
        read = parse_subtitle(name, names)
        return SubtitleName(Match.EXACT, tuple(names), read.language, read.form, ()) if beside_video else read
    # parse_subtitle compares with every video, which takes minutes in a folder of thousands.
    key = stem_key(name)
    candidates = [video for size in sizes for video in by_key.get(key[:size], ())]
    read = parse_subtitle(name, candidates)
    if read.match is Match.POSSIBLE:
        return SubtitleName(Match.NONE, (), read.language, read.form, read.unread)
    return read


def _videos(db: Session, root_id: int, folder: bytes) -> dict[str, int]:
    rows = db.execute(
        select(MediaFile.raw_path, MediaFile.id)
        .where(inside(MediaFile, root_id, folder), MediaFile.missing_since.is_(None))
        .order_by(MediaFile.raw_path)
    )
    return {os.fsdecode(raw_path.rpartition(b"/")[2]): video for raw_path, video in rows}


def _subtitles(
    db: Session, where: ColumnElement[bool]
) -> Sequence[Row[int, bytes, str | None, Form, Match, CheckState]]:
    return db.execute(
        select(
            SubtitleFile.id,
            SubtitleFile.raw_path,
            SubtitleFile.name_language,
            SubtitleFile.form,
            SubtitleFile.match,
            SubtitleFile.check_state,
        ).where(where, SubtitleFile.missing_since.is_(None))
    ).all()


def _subtitle_folders(db: Session, root_id: int, folder: bytes) -> Iterator[bytes]:
    """The folders named "Subs" or "Subtitles" directly in this one that hold subtitles."""
    base = folder + b"/" if folder else b""
    present = select(SubtitleFile.raw_path).where(
        below(SubtitleFile, root_id, folder), SubtitleFile.missing_since.is_(None)
    )
    names = {raw_path[len(base) :].partition(b"/")[0] for raw_path in db.scalars(present)}
    for name in sorted(names):
        if _is_for_subtitles(name):
            yield base + name


def _is_for_subtitles(folder: bytes) -> bool:
    return os.fsdecode(folder.rpartition(b"/")[2]).casefold() in _FOLDERS


def _parent(folder: bytes) -> bytes:
    return folder.rpartition(b"/")[0]


def _split(name: str) -> tuple[str, str]:
    stem, _, extension = name.rpartition(".")
    return stem, extension.lower()
