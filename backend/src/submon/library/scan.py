import logging
import os
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import batched
from pathlib import Path, PurePosixPath
from typing import Any

from sqlalchemy import ColumnElement, insert, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.orm.exc import StaleDataError

from submon.db.models import (
    CheckState,
    Event,
    Health,
    MediaFile,
    ProbeState,
    Root,
    Scan,
    ScanState,
    SubtitleFile,
    shown,
)
from submon.kinds import Match
from submon.library.folders import SAMPLE, enough
from submon.library.roots import check_health, known_files, look_for
from submon.library.sidecars import attach, inside, join_pairs, links_of, mark_stale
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
    kind: str
    reason: str
    model: _Model
    raw_path: bytes


def run_scan(
    sessions: sessionmaker[Session], scan_id: int, *, stop: Callable[[], bool], accept_changes: bool = False
) -> None:
    """Brings what is known about a root up to date with its folders, which are only read.

    A scan that was stopped or killed continues after its last folder; any other starts from the beginning.
    `accept_changes` is the owner's word that the folder is the right one and that files are meant to be gone.
    When the root is removed or the scan is no longer `running` in the database, it ends there. When `stop`
    raises, the scan stays `running`, to be continued. Raises RootBusy, changing nothing.
    """
    try:
        _Run(sessions, scan_id).run(stop, accept_changes)
    except _Ended:
        _log.info("Scan %d ended because it was stopped or its folder was removed", scan_id)


class _Run:
    def __init__(self, sessions: sessionmaker[Session], scan_id: int) -> None:
        self._sessions = sessions
        self._id = scan_id
        try:
            with sessions.begin() as db:
                self._claim(db)
        except IntegrityError:
            raise RootBusy from None

    def run(self, stop: Callable[[], bool], accept_changes: bool) -> None:
        with self._sessions() as db:
            known_before = known_files(db, self._root(db))
        witnesses, _ = look_for(self._folder, known_before)
        before, problem = self._health()
        if before is not Health.OK and not (accept_changes and before is Health.UNRECOGNIZED):
            return self._end(ScanState.FAILED, problem)

        for folder in walk(Path(os.fsdecode(self._folder)), self._kind, self._exclusions, after=self._after):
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
        if not accept_changes and _is_sharp_drop(lost, known):
            return self._end(ScanState.NEEDS_CONFIRMATION, f"{lost} of {known} known files were not found.")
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
        scan = _locked(db, Scan.id == self._id)
        root = db.get_one(Root, scan.root_id)
        self._root_id = root.id
        self._folder = root.raw_path
        self._kind = root.media_type
        self._exclusions = tuple(root.exclusions)
        self._rules = Rules(self._exclusions)
        self._actor = scan.started_by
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
            try:
                with db.no_autoflush:
                    self._own_scan(db)
                db.commit()
            except StaleDataError:
                raise _Ended from None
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
                for item in self._store(db, model, base, [file for file in files if file.kind == kind])
            ]
            if news:
                attach(db, self._root_id, base)
                self._mark_videos_of(db, base, news)
                self._record(db, base, news)
            scan.added += sum(item.kind != "replaced" for item in news)
            scan.changed += sum(item.kind == "replaced" for item in news)
            if folder.vanished:
                scan.vanished = [*scan.vanished, str(folder.path)]
            elif folder.error and str(folder.path) not in scan.unreadable:
                scan.unreadable = [*scan.unreadable, str(folder.path)]
            # A folder above the last one comes again when it can no longer be read.
            if self._after is None or position_of(folder.path) > position_of(self._after):
                scan.files_seen += len(files)
                scan.links_skipped += folder.links
                scan.last_folder = str(folder.path)

    def _store(self, db: Session, model: _Model, base: bytes, files: Sequence[Found]) -> list[_News]:
        columns = (model.id, model.raw_path, model.size, model.mtime_ns, model.version, model.missing_since)
        rows = db.execute(select(*columns).where(inside(model, self._root_id, base)))
        known = {row.raw_path: row for row in rows}
        now = datetime.now(UTC)
        news: list[_News] = []
        new: list[dict[str, Any]] = []
        seen: list[dict[str, Any]] = []
        for file in files:
            name = os.fsencode(file.name)
            raw_path = base + b"/" + name if base else name
            facts = {"size": file.size, "mtime_ns": file.mtime_ns, "last_seen_scan": self._id}
            row = known.get(raw_path)
            if row is None:
                new.append(
                    {"root_id": self._root_id, "raw_path": raw_path, "path": shown(raw_path)}
                    | facts
                    | ({"version_changed_at": now} if model is MediaFile else {"match": Match.NONE})
                )
                news.append(_News("added", "new_file", model, raw_path))
                continue
            changed = (row.size, row.mtime_ns) != (file.size, file.mtime_ns)
            values: dict[str, Any] = {"id": row.id, "last_seen_scan": self._id}
            if changed:
                values |= facts | {"version": row.version + 1} | _unread(model, now)
            if row.missing_since:
                values["missing_since"] = None
                reason = "found_again_changed" if changed else "found_again"
                news.append(_News("back", reason, model, raw_path))
            elif changed:
                news.append(_News("replaced", "size_or_time_changed", model, raw_path))
            if model is MediaFile and (changed or row.missing_since):
                values["coverage_stale"] = True
            seen.append(values)
        if new:
            db.execute(insert(model), new)
        if seen:
            db.execute(update(model), seen)
        return news

    def _mark_videos_of(self, db: Session, base: bytes, news: Sequence[_News]) -> None:
        """A subtitle that changed or came back may belong to the same videos as before."""
        paths = {item.raw_path for item in news if item.model is SubtitleFile}
        if paths:
            subtitles = self._ids(db, SubtitleFile, base)
            links = links_of(db, [subtitles[path] for path in paths])
            mark_stale(db, set().union(*links.values()))

    def _record(self, db: Session, base: bytes, news: Sequence[_News]) -> None:
        if self._first:
            return
        videos, subtitles = self._ids(db, MediaFile, base), self._ids(db, SubtitleFile, base)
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
                    "actor": self._actor,
                    "reason": item.reason,
                    "media_file_id": videos[item.raw_path]
                    if is_video
                    else owners.get(subtitles[item.raw_path]),
                    "detail": {"type": "video" if is_video else "subtitle", "path": shown(item.raw_path)},
                }
            )
        db.execute(insert(Event), rows)

    def _ids(self, db: Session, model: _Model, base: bytes) -> dict[bytes, int]:
        rows = db.execute(select(model.raw_path, model.id).where(inside(model, self._root_id, base)))
        return {row.raw_path: row.id for row in rows}

    def _unseen(self) -> tuple[int, dict[PurePosixPath, list[_File]]]:
        """How many files were known before this scan, and by folder those it did not come across.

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
                    known += 1
                    if last_seen != self._id:
                        path = PurePosixPath(os.fsdecode(raw_path))
                        if unread.isdisjoint(path.parents):
                            by_folder[path.parent].append(_File(model, file, raw_path))
        return known, by_folder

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
            mark_stale(db, set(videos).union(*links.values()))
            if videos:
                attach(db, self._root_id, base)
            news = [_News("gone", reasons[file], file.model, file.raw_path) for file in files]
            self._record(db, base, news)
            scan.missing += len(files)

    def _end(self, state: ScanState, problem: str | None = None) -> None:
        now = datetime.now(UTC)
        with self._sessions.begin() as db:
            scan = self._own_scan(db)
            scan.state, scan.error, scan.finished = state, problem, now
            if state is ScanState.DONE:
                root = db.get_one(Root, self._root_id)
                root.last_complete_scan = now
                root.health, root.health_detail = Health.OK, None
            _log.info(
                "Scan %d is %s: %d files, %d added, %d changed, %d missing",
                *(self._id, state, scan.files_seen, scan.added, scan.changed, scan.missing),
            )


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
    resumable = (ScanState.RUNNING, ScanState.STOPPED)
    resumed = scan.state in resumable and scan.last_folder is not None
    scan.state, scan.error, scan.finished = ScanState.RUNNING, None, None
    if resumed and scan.last_folder is not None:
        return PurePosixPath(scan.last_folder)
    scan.started, scan.last_folder, scan.unreadable = datetime.now(UTC), None, []
    scan.vanished = []
    scan.files_seen = scan.added = scan.changed = scan.missing = scan.links_skipped = 0
    # Each file remembers only the last scan that saw it, so an older one cannot continue after this.
    db.execute(
        update(Scan)
        .where(Scan.root_id == scan.root_id, Scan.id != scan.id, Scan.state.in_(resumable))
        .values(last_folder=None)
    )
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
