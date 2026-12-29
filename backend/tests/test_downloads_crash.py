"""Kills SubMon at every step of a download, of a correction by hand and of the undo of both, and checks what
a new start makes of it."""

import os
import shutil
import signal
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import pytest
from sqlalchemy import event, select, update
from sqlalchemy.orm import Session

from crash_child import Fuse, burn_inside_moves
from gen.subtitles import make_cues, to_srt, translate_cues
from library_db import add_root, opened
from submon.db.models import (
    CheckOfTiming,
    Download,
    DownloadState,
    Event,
    EventKind,
    Match,
    MediaFile,
    Root,
    SubtitleFile,
    SubtitleVideo,
    TimingCheck,
)
from submon.downloads import run
from submon.downloads.permission import LibraryFiles
from submon.downloads.queue import Downloads
from submon.downloads.search import Found, Results, Video
from submon.downloads.sites import Sites
from submon.files import primitives
from submon.files.journal import Journal
from submon.language import detect_language
from submon.providers.base import Candidate, MediaKind, Work
from submon.sync.cues import with_times_of
from submon.sync.service import ReferenceKind, Suggestion, SyncResult, Verdict
from submon.worker.checkers import Checkers

SUBTITLE = to_srt(translate_cues(make_cues("en", count=60, seed=1), "sv", seed=2)).encode()
CORRECTED = SUBTITLE.replace(b"00:00:", b"00:01:")
TARGET = "Film.sv.srt"
VIDEO = "Film/Film.mkv"

type Act = Callable[[Downloads], object]


@pytest.fixture(autouse=True, params=["sure", "asks", "suggests"])
def timing(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> str:
    sure = SyncResult(Verdict.CORRECTED, ReferenceKind.SUBTITLE, "corrected", 0.9, 3.0, content=CORRECTED)
    unsure = SyncResult(Verdict.REFUSED, ReferenceKind.AUDIO, "the match is too weak", 0.2)
    likely = replace(unsure, suggestion=Suggestion(3.0, 1.0, CORRECTED))
    said = {"sure": sure, "asks": unsure, "suggests": likely}[request.param]
    monkeypatch.setattr(Checkers, "detect", lambda _, content: detect_language(content))
    monkeypatch.setattr(run, "check_timing", lambda *_, **__: said)
    return cast(str, request.param)


class Place:
    """One film, SubMon's own folder, and a list of what the provider was asked for."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.films = folder / "films"
        self.fetches = folder / "fetches"

    @property
    def beside(self) -> dict[str, bytes]:
        """Without the empty files that the file service leaves and notes: it cannot know they are its own."""
        root_journals = [Journal(path) for path in (self.folder / "config" / "journals").glob("*")]
        noted = {
            name
            for journal in root_journals
            for path in journal.directory.rglob("*.json")
            for name in journal.get(path.stem).kept
        }
        return {
            path.name: content
            for path in (self.films / "Film").iterdir()
            if path.suffix != ".mkv" and ((content := path.read_bytes()) or path.name not in noted)
        }

    @property
    def fetched(self) -> int:
        return len(self.fetches.read_bytes()) if self.fetches.exists() else 0

    @contextmanager
    def submon(self, burn: Callable[[], None] = lambda: None) -> Iterator[Downloads]:
        work = Work(MediaKind.MOVIE, "Film", 1999)
        found = Found(
            video=Video(1, 1),
            candidate=Candidate(
                *("site", "11", "sv", "Release"),
                **{"hearing_impaired": None, "forced": False, "matches": frozenset(), "work": work},  # type: ignore[arg-type]
                handle="link",
            ),
            **{"wanted": "sv", "language": "sv", "release": "Release"},  # type: ignore[arg-type]
            **{"fit": None, "title_only": False, "apart": None},  # type: ignore[arg-type]
        )
        fetches = self.fetches

        class Site:
            def take(self, *_: str) -> Found:
                return found

            def wait_for_download(self, _: str) -> float:
                return 0.0

            def busy(self) -> list[str]:
                return []

            def waits(self, *_: object) -> dict[str, None]:
                return {"site": None}

            def hold(self, _: str) -> None:
                return None

            def fetch(self, *_: object, **__: object) -> bytes:
                burn()
                with fetches.open("ab", buffering=0) as file:
                    file.write(b"1")
                burn()
                return SUBTITLE

        with opened(self.folder / "config") as sessions:
            files = LibraryFiles(self.folder / "config" / "journals")
            files.recover(1)
            site = Site()
            yield Downloads(sessions, cast(Sites, site), cast(Results, site), files)

    def rows(self) -> tuple[Download | None, list[str], bool]:
        """The download, its events, and whether the library lists its file."""
        with opened(self.folder / "config") as sessions, sessions() as db:
            listed = select(SubtitleFile.id).where(SubtitleFile.missing_since.is_(None))
            row = db.scalars(select(Download)).one_or_none()
            if row:
                db.refresh(row, ["content", "corrected"])
            kinds = [event.kind for event in db.scalars(select(Event))]
            return row, [str(kind) for kind in kinds], db.scalar(listed) is not None


def prepared(folder: Path) -> Path:
    films = folder / "films"
    (films / "Film").mkdir(parents=True)
    (films / VIDEO).write_bytes(b"video")
    with opened(folder / "config") as sessions:
        root = add_root(sessions, films)
        seen = (films / VIDEO).stat()
        with sessions.begin() as db:
            db.add(
                MediaFile(
                    root_id=root,
                    raw_path=VIDEO.encode(),
                    path=VIDEO,
                    size=seen.st_size,
                    mtime_ns=seen.st_mtime_ns,
                    version_changed_at=datetime.now(UTC),
                )
            )
    return folder


def copied(folder: Path, to: Path) -> Place:
    shutil.copytree(folder, to)
    place = Place(to)
    with opened(to / "config") as sessions, sessions.begin() as db:
        where = os.fsencode(place.films.resolve())
        db.execute(update(Root).values(raw_path=where, allowed_place=where))
    return place


def burn_around_moves(fuse: Fuse) -> None:
    """The usual way to move a file is one call, which `burn_inside_moves` leaves alone."""
    move = primitives._rename_no_replace

    def burn_then_move(*args: object) -> None:
        fuse()
        move(*args)  # type: ignore[arg-type]
        fuse()

    primitives._rename_no_replace = burn_then_move


def killed(place: Place, act: Act, steps: int) -> bool:
    """False when it was finished before that step."""
    child = os.fork()
    if not child:
        status = 1
        try:
            fuse = Fuse(steps)
            burn_inside_moves(fuse)
            burn_around_moves(fuse)
            event.listen(Session, "before_commit", lambda _: fuse())
            event.listen(Session, "after_commit", lambda _: fuse())
            with place.submon(fuse) as downloads:
                act(downloads)
            status = 0
        finally:
            os._exit(status)
    result = os.waitstatus_to_exitcode(os.waitpid(child, 0)[1])
    assert result in (0, -signal.SIGKILL)
    return result != 0


def go_on(downloads: Downloads) -> None:
    downloads.recover()
    downloads.work_off()


def all_of_it(downloads: Downloads) -> None:
    row = downloads.request("search", "11")
    downloads.work_off()
    if row_state(downloads, row.id) is DownloadState.ASKING:
        answer(downloads, row.id)


def answer(downloads: Downloads, id: int) -> None:
    with downloads._sessions() as db:
        is_likely = db.get_one(Download, id).corrected is not None
    downloads.answer(id, "save_corrected" if is_likely else "save")
    downloads.work_off()


def row_state(downloads: Downloads, id: int) -> DownloadState:
    with downloads._sessions() as db:
        return db.get_one(Download, id).state


def each_step(tmp_path: Path, start: Path, act: Act) -> Iterator[tuple[Place, int]]:
    for steps in range(1, 200):
        place = copied(start, tmp_path / str(steps))
        if not killed(place, act, steps):
            assert steps > 15
            return
        yield place, steps
        shutil.rmtree(place.folder)
    raise AssertionError("it never finished")


@pytest.mark.parametrize("again", [False, True], ids=["once", "also-while-recovering"])
def test_killed_while_downloading(tmp_path: Path, timing: str, again: bool) -> None:
    whole = SUBTITLE if timing == "asks" else CORRECTED
    ends: set[tuple[str, str | None]] = set()
    for place, steps in each_step(tmp_path, prepared(tmp_path / "start"), all_of_it):
        assert place.beside.get(TARGET, whole) == whole
        before, _, _ = place.rows()
        if again:
            killed(place, go_on, steps % 11 + 1)
            assert place.beside.get(TARGET, whole) == whole
        with place.submon() as downloads:
            go_on(downloads)
            row, _, _ = place.rows()
            if row and row.state is DownloadState.ASKING:
                assert place.beside == {}
                ends.add(("asking", None))
                answer(downloads, row.id)
        row, events, listed = place.rows()
        assert place.fetched <= 1
        if row is None:
            assert (place.beside, place.fetched) == ({}, 0)
            continue
        ends.add((row.state, row.error_code))
        assert (row.content, row.corrected) == (None, None)
        if row.state is DownloadState.SAVED:
            assert (place.beside, events, listed) == ({TARGET: whole}, [EventKind.SUBTITLE_SAVED], True)
        else:
            assert before is not None
            assert before.state in (DownloadState.WAITING, DownloadState.FETCHING)
            assert (place.beside, events, listed) == ({}, [], False)
    asked = {("asking", None)} if timing != "sure" else set()
    assert ends == {("failed", "interrupted"), ("saved", None)} | asked


@pytest.mark.parametrize("again", [False, True], ids=["once", "also-while-recovering"])
def test_killed_while_undoing(tmp_path: Path, timing: str, again: bool) -> None:
    start = prepared(tmp_path / "start")
    saved = copied(start, tmp_path / "saved")
    with saved.submon() as downloads:
        all_of_it(downloads)
    whole = SUBTITLE if timing == "asks" else CORRECTED
    assert saved.beside == {TARGET: whole}
    # The journal holds the path of the library folder, so each run needs the same one.
    kept = saved.folder.rename(tmp_path / "kept")
    ends = set()
    for steps in range(1, 200):
        place = Place(Path(shutil.copytree(kept, tmp_path / "saved")))
        if not killed(place, lambda downloads: downloads.undo(1), steps):
            assert steps > 5
            break
        assert place.beside.get(TARGET, whole) == whole
        if again:
            killed(place, go_on, steps % 5 + 1)
        with place.submon() as downloads:
            go_on(downloads)
            row, events, listed = place.rows()
            assert row is not None
            ends.add(row.state)
            assert not row.undoing
            if row.state is DownloadState.UNDONE:
                assert (place.beside, listed) == ({}, False)
                assert events == [EventKind.SUBTITLE_SAVED, EventKind.SUBTITLE_UNDONE]
            else:
                assert (row.state, place.beside, listed) == (DownloadState.SAVED, {TARGET: whole}, True)
                downloads.undo(1)
                assert place.beside == {}
        assert place.fetched == 1
        shutil.rmtree(place.folder)
    assert ends == {DownloadState.SAVED, DownloadState.UNDONE}


def with_a_check(folder: Path) -> Path:
    """The subtitle is there already, and was found to come too early."""
    prepared(folder)
    path = "Film/" + TARGET
    file = folder / "films" / path
    file.write_bytes(SUBTITLE)
    seen = file.stat()
    with opened(folder / "config") as sessions, sessions.begin() as db:
        row = SubtitleFile(
            root_id=db.scalars(select(Root.id)).one(),
            raw_path=path.encode(),
            path=path,
            size=seen.st_size,
            mtime_ns=seen.st_mtime_ns,
            match=Match.EXACT,
        )
        db.add(row)
        db.flush()
        db.add(SubtitleVideo(subtitle_file_id=row.id, media_file_id=1))
    # The library is found by its place, which the copies have to share.
    return copied(folder, folder.with_name("ready")).folder


def one_check(place: Place) -> tuple[TimingCheck, list[EventKind]]:
    with opened(place.folder / "config") as sessions, sessions() as db:
        row = db.scalars(select(TimingCheck)).one()
        db.refresh(row, ["content"])
        return row, [event.kind for event in db.scalars(select(Event))]


def original_survives(place: Place, *, corrected: bytes) -> dict[str, bytes]:
    """In its place or beside it. Nothing but it and the correction is ever seen under a name."""
    beside = place.beside
    assert SUBTITLE in beside.values()
    seen = {name: content for name, content in beside.items() if not name.startswith(".")}
    assert seen in ({}, {TARGET: SUBTITLE}, {TARGET: corrected})
    return seen


@pytest.mark.parametrize("again", [False, True], ids=["once", "also-while-recovering"])
@pytest.mark.parametrize("act", ["correct", "undo"])
def test_killed_while_changing_what_is_there(tmp_path: Path, timing: str, act: str, again: bool) -> None:
    if timing == "asks":
        pytest.skip("there is nothing to correct")
    ready = Place(with_a_check(tmp_path / "start"))
    with ready.submon() as downloads:
        downloads.checks.request(1, 1)
        downloads.work_off()
        if act == "undo":
            downloads.checks.correct(1)
    kept = ready.folder.rename(tmp_path / "kept")
    before, after = {
        "correct": (CheckOfTiming.DONE, CheckOfTiming.CORRECTED),
        "undo": (CheckOfTiming.CORRECTED, CheckOfTiming.UNDONE),
    }[act]
    kinds = [EventKind.SUBTITLE_RETIMED, EventKind.SUBTITLE_RESTORED]
    noted = {CheckOfTiming.DONE: [], CheckOfTiming.CORRECTED: kinds[:1], CheckOfTiming.UNDONE: kinds}
    ends = set()
    # Its digits alone, so each other byte is as before.
    new = with_times_of(CORRECTED, SUBTITLE)
    for steps in range(1, 200):
        place = Place(Path(shutil.copytree(kept, ready.folder)))
        if not killed(place, lambda downloads: getattr(downloads.checks, act)(1), steps):
            assert steps > 8
            break
        original_survives(place, corrected=new)
        if again:
            killed(place, go_on, steps % 7 + 1)
            original_survives(place, corrected=new)
        with place.submon() as downloads:
            go_on(downloads)
        seen = original_survives(place, corrected=new)
        row, events = one_check(place)
        ends.add(row.state)
        assert not row.undoing
        assert events == noted[row.state]
        assert seen == {TARGET: new if row.state is CheckOfTiming.CORRECTED else SUBTITLE}
        assert (row.content is None) == (row.state is not CheckOfTiming.DONE)
        if row.state is before:
            with place.submon() as downloads:
                getattr(downloads.checks, act)(1)
            assert one_check(place)[0].state is after
            original_survives(place, corrected=new)
        shutil.rmtree(place.folder)
    assert ends == {before, after}
