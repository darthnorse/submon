import logging
import os
from collections import defaultdict
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import batched
from pathlib import Path, PurePosixPath
from typing import Any

from sqlalchemy import ColumnElement, insert, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from submon.db.models import (
    ACTIVE_SCANS,
    Actor,
    CheckState,
    Event,
    EventKind,
    Health,
    MediaFile,
    MediaFileTitle,
    ProbeState,
    Root,
    Scan,
    ScanState,
    SubtitleFile,
    shown,
)
from submon.kinds import Match
from submon.library.folders import SAMPLE, enough
from submon.library.roots import check_health, known_files, look_for, set_health
from submon.library.sidecars import attach, below, inside, join_pairs, links_of, mark_changed
from submon.library.walk import Folder, Found, Rules, SecondLook, position_of, walk

_log = logging.getLogger(__name__)

_BATCH = 500
_WENT_AWAY = "Files went away while the folder was being read."

type _Model = type[MediaFile | SubtitleFile]


@dataclass(frozen=True)
class _File:
    model: _Model
    id: int
    raw_path: bytes


class RootBusy(Exception):
    """Another scan of the same root is running."""


class _Ended(Exception):
    """Somebody else ended this scan: it was stopped, or deleted together with its root."""


@dataclass(frozen=True)
class _News:
    kind: EventKind
    reason: str
    model: _Model
    raw_path: bytes


def run_scan(sessions: sessionmaker[Session], scan_id: int, *, stop: Callable[[], bool]) -> None:
    """Brings what is known about a root up to date with its folders, which are only read.

    A `queued` scan starts from the beginning, a `running` one continues after its last folder, as after a
    crash. Any other is left alone. When the root is removed or the scan is no longer `running` in the
    database, it ends there. When `stop` raises, the scan stays `running`, to be continued. Raises RootBusy,
    changing nothing.
    """
    try:
        _Run(sessions, scan_id).run(stop)
    except _Ended:
        _log.info("Scan %d ended because it was stopped or its folder was removed", scan_id)


def look_into(root: Root, folder: PurePosixPath) -> Folder:
    """One folder as a scan would read it."""
    return SecondLook(Path(os.fsdecode(root.raw_path)), root.media_type, root.exclusions).at(folder)


def store_subtitles(db: Session, root: Root, folder: Folder, *, told: bytes) -> None:
    """Stores the subtitles of one folder without a scan. Nothing is marked as gone.

    `told` is the path of a new one that the caller records itself. Call `lock_writes` first.
    """
    base = _raw(folder.path)
    files = [file for file in join_pairs(folder.files) if file.kind == "subtitle"]
    news = _store(db, SubtitleFile, root.id, base, files, scan=None)
    if not news:
        return
    attach(db, root.id, base)
    _mark_videos_of(db, root.id, base, news)
    if root.last_complete_scan:
        _record(db, root.id, base, [item for item in news if item.raw_path != told], Actor.SCHEDULE)


def store_removal(db: Session, root_id: int, raw_path: bytes) -> None:
    """SubMon removed this subtitle itself. The caller records that."""
    gone = (
        update(SubtitleFile)
        .where(SubtitleFile.root_id == root_id, SubtitleFile.raw_path == raw_path)
        .where(SubtitleFile.missing_since.is_(None))
        .values(missing_since=datetime.now(UTC))
        .returning(SubtitleFile.id)
    )
    ids = list(db.scalars(gone))
    mark_changed(db, set().union(*links_of(db, ids).values()))


class _Run:
    def __init__(self, sessions: sessionmaker[Session], scan_id: int) -> None:
        self._sessions = sessions
        self._id = scan_id
        try:
            with sessions.begin() as db:
                self._claim(db)
        except IntegrityError:
            raise RootBusy from None

    def run(self, stop: Callable[[], bool]) -> None:
        with self._sessions() as db:
            known_before = known_files(db, self._root(db))
        witnesses, _ = look_for(self._folder, known_before)
        before, problem = self._health()
        if before is not Health.OK and not (self._accept_changes and before is Health.UNRECOGNIZED):
            return self._end(ScanState.FAILED, problem)

        whole = Path(os.fsdecode(self._folder))
        for folder in walk(whole, self._kind, self._exclusions, after=self._after, within=self._within):
            self._save(folder)
            if stop():
                return self._end(ScanState.STOPPED)

        known, unseen = self._unseen()
        again = self._second_look()
        gone: dict[PurePosixPath, dict[_File, str]] = {}
        for path, files in unseen.items():
            if reasons := self._gone(again, path, files):
                gone[path] = reasons
            if stop():
                return self._end(ScanState.STOPPED)

        # Last, so that a disk that went away at any time until now is noticed before anything is marked.
        if problem := self._lost(before):
            return self._end(ScanState.FAILED, problem)
        lost_meanwhile = set(look_for(self._folder, witnesses)[1])
        # Whether the owner deleted one or a disk went away cannot be told apart. When every file was a
        # witness, leaving the lost ones to the next scan is enough. Otherwise others may be lost too.
        if lost_meanwhile and len(known_before) > SAMPLE and (gone or self._first):
            return self._end(ScanState.FAILED, _WENT_AWAY)
        lost = sum(reason == "not_found" for files in gone.values() for reason in files.values())
        lost_videos = {file.id for files in gone.values() for file in files if file.model is MediaFile}
        # Who has a single title looked at knows what became of its files, but not of others beside them.
        is_expected = self._accept_changes or (
            self._within is not None
            and all(self._is_of_one_title(folder, lost_videos) for folder in self._within)
        )
        if not is_expected and _is_sharp_drop(lost, known):
            said = f"{lost} of {known} known files were not found."
            if self._within is not None:
                said += " Some may be of other titles. Scan the whole library folder instead."
            return self._end(ScanState.NEEDS_CONFIRMATION, said)
        # A folder inside another goes first, while its subtitles are still linked to the videos above them.
        last = self._second_look()
        for path in sorted(gone, key=position_of, reverse=True):
            files = [file for file in gone[path] if file.raw_path not in lost_meanwhile]
            marked = {
                file: reason
                for file, reason in self._gone(last, path, files).items()
                # One that was only left out before did not count towards the drop. The next scan judges it.
                if reason == gone[path][file] or reason == "excluded"
            }
            if marked:
                self._mark_missing(path, marked)
        self._end(ScanState.DONE)

    def _claim(self, db: Session) -> None:
        scan = _locked(db, Scan.id == self._id, Scan.state.in_(ACTIVE_SCANS))
        root = db.get_one(Root, scan.root_id)
        self._root_id = root.id
        self._folder = root.raw_path
        self._kind = root.media_type
        self._exclusions = tuple(root.exclusions)
        self._rules = Rules(self._exclusions)
        self._actor = scan.started_by
        self._accept_changes = scan.accept_changes
        self._within = None if scan.folders is None else [PurePosixPath(each) for each in scan.folders]
        self._first = root.last_complete_scan is None
        self._after = _begin(db, scan)

    def _own_scan(self, db: Session) -> Scan:
        return _locked(db, Scan.id == self._id, Scan.state == ScanState.RUNNING)

    def _root(self, db: Session) -> Root:
        root = db.get(Root, self._root_id)
        if root is None:
            raise _Ended
        return root

    def _health(self) -> tuple[Health, str | None]:
        with self._sessions() as db:
            root = self._root(db)
            health = check_health(db, root)
            problem = root.health_detail
            self._own_scan(db)
            db.commit()
        return health, problem

    def _lost(self, before: Health) -> str | None:
        """What is wrong when the root is no longer the folder this scan began with."""
        after, problem = self._health()
        if after not in (Health.OK, before):
            return problem
        with self._sessions() as db:
            seen = sorted(
                raw_path
                for model in (MediaFile, SubtitleFile)
                for raw_path in db.scalars(select(model.raw_path).where(model.last_seen_scan == self._id))
            )
        present, absent = look_for(self._folder, seen)
        kept = enough(len(present), len(present) + len(absent)) and (present or not seen)
        return None if kept else _WENT_AWAY

    def _save(self, folder: Folder) -> None:
        if folder.error:
            _log.debug("Could not read all of %r: %s", str(folder.path), folder.error)
        base = _raw(folder.path)
        files = join_pairs(folder.files)
        with self._sessions.begin() as db:
            scan = self._own_scan(db)
            news = [
                item
                for model, kind in ((MediaFile, "video"), (SubtitleFile, "subtitle"))
                for item in _store(
                    db,
                    model,
                    self._root_id,
                    base,
                    [file for file in files if file.kind == kind],
                    scan=self._id,
                )
            ]
            if news:
                attach(db, self._root_id, base)
                _mark_videos_of(db, self._root_id, base, news)
                self._record(db, base, news)
            scan.added += sum(item.kind is not EventKind.REPLACED for item in news)
            scan.changed += sum(item.kind is EventKind.REPLACED for item in news)
            if folder.vanished:
                scan.vanished = [*scan.vanished, str(folder.path)]
            elif folder.error and str(folder.path) not in scan.unreadable:
                scan.unreadable = [*scan.unreadable, str(folder.path)]
            # A folder above the last one comes again when it can no longer be read.
            if self._after is None or position_of(folder.path) > position_of(self._after):
                scan.files_seen += len(files)
                scan.links_skipped += folder.links
                scan.last_folder = str(folder.path)

    def _record(self, db: Session, base: bytes, news: Sequence[_News]) -> None:
        if not self._first:
            _record(db, self._root_id, base, news, self._actor)

    def _unseen(self) -> tuple[int, dict[PurePosixPath, list[_File]]]:
        """How many files were known before this scan where it looks, and by folder those it did not come
        across.

        Files below a folder that could not be read are left out: nothing is known about them.
        """
        by_folder: defaultdict[PurePosixPath, list[_File]] = defaultdict(list)
        with self._sessions() as db:
            scan = db.get(Scan, self._id)
            if scan is None:
                raise _Ended
            unread = {PurePosixPath(folder) for folder in (*scan.unreadable, *scan.vanished)}
            known = -scan.added
            for model in (MediaFile, SubtitleFile):
                rows = db.execute(
                    select(model.id, model.raw_path, model.last_seen_scan)
                    .where(model.root_id == self._root_id, model.missing_since.is_(None))
                    .order_by(model.raw_path)
                )
                for file, raw_path, last_seen in rows:
                    path = PurePosixPath(os.fsdecode(raw_path))
                    if not self._covers(path):
                        continue
                    known += 1
                    if last_seen != self._id and unread.isdisjoint(path.parents):
                        by_folder[path.parent].append(_File(model, file, raw_path))
        return known, by_folder

    def _is_of_one_title(self, folder: PurePosixPath, lost: Collection[int]) -> bool:
        """Whether a folder has, or had until this scan, nothing of another title. A new video that nobody
        knows yet does not count."""
        videos = (
            select(MediaFile.id, MediaFileTitle.title_id)
            .outerjoin(MediaFileTitle, MediaFileTitle.media_file_id == MediaFile.id)
            .where(below(MediaFile, self._root_id, _raw(folder)), MediaFile.missing_since.is_(None))
        )
        with self._sessions() as db:
            rows = db.execute(videos).all()
        titles: defaultdict[int, set[int]] = defaultdict(set)
        for file, title in rows:
            if title is not None:
                titles[file].add(title)
            elif file in lost:
                return False
        return bool(titles) and bool(set.intersection(*titles.values()))

    def _covers(self, path: PurePosixPath) -> bool:
        return self._within is None or any(path.is_relative_to(folder) for folder in self._within)

    def _second_look(self) -> SecondLook:
        return SecondLook(Path(os.fsdecode(self._folder)), self._kind, self._exclusions)

    def _gone(self, look: SecondLook, path: PurePosixPath, files: Sequence[_File]) -> dict[_File, str]:
        """Why files of a folder are no longer listed. Those that are, or may be, there are left out."""
        gone = {file: "excluded" for file in files if self._rules.skip_file(tuple(file.raw_path.split(b"/")))}
        if len(gone) == len(files):
            return gone
        folder = look.at(path)
        if folder.error:
            return gone
        there = {os.fsencode(file.name) for file in join_pairs(folder.files)}
        left_out = {os.fsencode(name) for name in folder.left_out}
        for file in files:
            name = file.raw_path.rpartition(b"/")[2]
            if file not in gone and name not in there:
                gone[file] = "excluded" if name in left_out else "not_found"
        return gone

    def _mark_missing(self, path: PurePosixPath, reasons: Mapping[_File, str]) -> None:
        base = _raw(path)
        now = datetime.now(UTC)
        with self._sessions.begin() as db:
            scan = self._own_scan(db)
            present = {
                (model, file)
                for model in (MediaFile, SubtitleFile)
                for file in db.scalars(
                    select(model.id).where(inside(model, self._root_id, base), model.missing_since.is_(None))
                )
            }
            files = [file for file in reasons if (file.model, file.id) in present]
            if not files:
                return
            for model in (MediaFile, SubtitleFile):
                if ids := [file.id for file in files if file.model is model]:
                    db.execute(update(model), [{"id": file, "missing_since": now} for file in ids])
            videos = [file.id for file in files if file.model is MediaFile]
            links = links_of(db, [file.id for file in files if file.model is SubtitleFile])
            mark_changed(db, set(videos).union(*links.values()))
            if videos:
                attach(db, self._root_id, base)
            news = [_News(EventKind.GONE, reasons[file], file.model, file.raw_path) for file in files]
            self._record(db, base, news)
            scan.missing += len(files)

    def _end(self, state: ScanState, problem: str | None = None) -> None:
        now = datetime.now(UTC)
        with self._sessions.begin() as db:
            scan = self._own_scan(db)
            scan.state, scan.error, scan.finished = state, problem, now
            if state is ScanState.DONE and self._within is None:
                root = db.get_one(Root, self._root_id)
                root.last_complete_scan = now
                set_health(db, root, Health.OK, None)
            _log.info(
                "Scan %d is %s: %d files, %d added, %d changed, %d missing",
                *(self._id, state, scan.files_seen, scan.added, scan.changed, scan.missing),
            )


def _store(
    db: Session, model: _Model, root_id: int, base: bytes, files: Sequence[Found], *, scan: int | None
) -> list[_News]:
    """Without a scan, a running one still counts the files as not seen, and looks for them itself."""
    columns = (model.id, model.raw_path, model.size, model.mtime_ns, model.version, model.missing_since)
    rows = db.execute(select(*columns).where(inside(model, root_id, base)))
    known = {row.raw_path: row for row in rows}
    now = datetime.now(UTC)
    news: list[_News] = []
    new: list[dict[str, Any]] = []
    seen: list[dict[str, Any]] = []
    by_scan = {} if scan is None else {"last_seen_scan": scan}
    for file in files:
        name = os.fsencode(file.name)
        raw_path = base + b"/" + name if base else name
        facts = {"size": file.size, "mtime_ns": file.mtime_ns} | by_scan
        row = known.get(raw_path)
        if row is None:
            new.append(
                {"root_id": root_id, "raw_path": raw_path, "path": shown(raw_path)}
                | facts
                | ({"version_changed_at": now} if model is MediaFile else {"match": Match.NONE})
            )
            news.append(_News(EventKind.ADDED, "new_file", model, raw_path))
            continue
        changed = (row.size, row.mtime_ns) != (file.size, file.mtime_ns)
        values: dict[str, Any] = {"id": row.id} | by_scan
        if changed:
            values |= facts | {"version": row.version + 1} | _unread(model, now)
        if row.missing_since:
            values["missing_since"] = None
            reason = "found_again_changed" if changed else "found_again"
            news.append(_News(EventKind.BACK, reason, model, raw_path))
        elif changed:
            news.append(_News(EventKind.REPLACED, "size_or_time_changed", model, raw_path))
        if model is MediaFile and (changed or row.missing_since):
            values["coverage_stale"] = True
        seen.append(values)
    if new:
        db.execute(insert(model), new)
    if seen:
        db.execute(update(model), seen)
    return news


def _mark_videos_of(db: Session, root_id: int, base: bytes, news: Sequence[_News]) -> None:
    """A subtitle that changed or came back may belong to the same videos as before."""
    paths = {item.raw_path for item in news if item.model is SubtitleFile}
    if paths:
        subtitles = _ids(db, SubtitleFile, root_id, base)
        links = links_of(db, [subtitles[path] for path in paths])
        mark_changed(db, set().union(*links.values()))


def _record(db: Session, root_id: int, base: bytes, news: Sequence[_News], actor: Actor) -> None:
    if not news:
        return
    videos = _ids(db, MediaFile, root_id, base)
    subtitles = _ids(db, SubtitleFile, root_id, base)
    paths = {item.raw_path for item in news if item.model is SubtitleFile}
    owners = _owners(db, [subtitles[path] for path in paths])
    now = datetime.now(UTC)
    rows = []
    for item in news:
        is_video = item.model is MediaFile
        rows.append(
            {
                "at": now,
                "kind": item.kind,
                "actor": actor,
                "reason": item.reason,
                "media_file_id": videos[item.raw_path] if is_video else owners.get(subtitles[item.raw_path]),
                "detail": {"type": "video" if is_video else "subtitle", "path": shown(item.raw_path)},
            }
        )
    db.execute(insert(Event), rows)


def _ids(db: Session, model: _Model, root_id: int, base: bytes) -> dict[bytes, int]:
    rows = db.execute(select(model.raw_path, model.id).where(inside(model, root_id, base)))
    return {row.raw_path: row.id for row in rows}


def _locked(db: Session, *where: ColumnElement[bool]) -> Scan:
    """Gives a scan's row for writing. The write lock this takes keeps its root from being removed."""
    own = update(Scan).where(*where).values(root_id=Scan.root_id).returning(Scan)
    scan = db.scalars(own).one_or_none()
    if scan is None:
        raise _Ended
    return scan


def _is_sharp_drop(lost: int, known: int) -> bool:
    """Whether so many files are gone that a lost disk is likelier than an owner tidying up."""
    return lost > 200 or (lost > 20 and lost * 10 > known) or (lost > 3 and lost * 5 > known)


def _begin(db: Session, scan: Scan) -> PurePosixPath | None:
    """Prepares the scan, and gives the folder to continue after."""
    resumed = scan.state is ScanState.RUNNING
    scan.state, scan.error, scan.finished = ScanState.RUNNING, None, None
    if resumed and scan.last_folder is not None:
        return PurePosixPath(scan.last_folder)
    scan.started, scan.last_folder, scan.unreadable = datetime.now(UTC), None, []
    scan.vanished = []
    scan.files_seen = scan.added = scan.changed = scan.missing = scan.links_skipped = 0
    for model in (MediaFile, SubtitleFile):
        db.execute(update(model).where(model.last_seen_scan == scan.id).values(last_seen_scan=None))
    return None


def _unread(model: _Model, now: datetime) -> dict[str, Any]:
    """What no longer holds once a file has other content."""
    if model is MediaFile:
        return {"version_changed_at": now, "probe_state": ProbeState.PENDING, "probe_message": None}
    return {
        "check_state": CheckState.PENDING,
        "language": None,
        "language_from": None,
        "needs_review": False,
        "review_reason": None,
    }


def _owners(db: Session, subtitles: Sequence[int]) -> dict[int, int]:
    """One video for each subtitle that certainly has one."""
    exact: list[int] = []
    for ids in batched(subtitles, _BATCH, strict=False):
        exact += db.scalars(
            select(SubtitleFile.id).where(SubtitleFile.id.in_(ids), SubtitleFile.match == Match.EXACT)
        )
    return {subtitle: min(videos) for subtitle, videos in links_of(db, exact).items()}


def _raw(folder: PurePosixPath) -> bytes:
    return b"/".join(position_of(folder))
