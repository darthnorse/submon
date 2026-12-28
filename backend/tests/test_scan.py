import ast
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import traceback
from collections.abc import Callable, Iterator, Sequence
from contextlib import nullcontext
from importlib.util import resolve_name
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import event, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

import submon
from gen.files import later, snapshot
from gen.library import die_hard, make_library
from library_db import add_root, opened
from submon.db.engine import open_database
from submon.db.models import (
    Actor,
    CheckState,
    Event,
    Health,
    Identity,
    LanguageResult,
    Match,
    MediaFile,
    MediaFileTitle,
    MediaKind,
    MediaTitle,
    ProbeState,
    Root,
    Scan,
    ScanState,
    SubtitleFile,
    SubtitleVideo,
)
from submon.library import scan as scanning
from submon.library.roots import check_new_root
from submon.library.scan import RootBusy, run_scan
from submon.library.walk import Folder, walk
from submon.worker.schedule import request_scan

type Sessions = sessionmaker[Session]


@pytest.fixture
def sessions(tmp_path: Path) -> Iterator[Sessions]:
    with opened(tmp_path / "config") as factory:
        yield factory


@pytest.fixture
def films(tmp_path: Path) -> Path:
    folder = tmp_path / "films"
    folder.mkdir()
    return folder


def never() -> bool:
    return False


def queue(sessions: Sessions, root_id: int, actor: Actor = Actor.SCHEDULE) -> int:
    with sessions.begin() as db:
        scan = Scan(root_id=root_id, started_by=actor)
        db.add(scan)
        db.flush()
        return scan.id


def finish(
    sessions: Sessions, scan_id: int, *, stop: Callable[[], bool] = never, accept_changes: bool = False
) -> Scan:
    with sessions.begin() as db:
        scan = db.get_one(Scan, scan_id)
        scan.accept_changes = accept_changes
        if scan.state is ScanState.STOPPED:
            # As a shutdown leaves it.
            scan.state = ScanState.RUNNING
        elif scan.state is ScanState.NEEDS_CONFIRMATION:
            scan.state = ScanState.QUEUED
    run_scan(sessions, scan_id, stop=stop)
    with sessions() as db:
        return db.get_one(Scan, scan_id)


def scan(sessions: Sessions, root_id: int, *, actor: Actor = Actor.SCHEDULE, accept: bool = False) -> Scan:
    return finish(sessions, queue(sessions, root_id, actor), accept_changes=accept)


def video(sessions: Sessions, path: str) -> MediaFile:
    with sessions() as db:
        return db.scalars(select(MediaFile).where(MediaFile.raw_path == os.fsencode(path))).one()


def subtitle(sessions: Sessions, path: str) -> SubtitleFile:
    with sessions() as db:
        return db.scalars(select(SubtitleFile).where(SubtitleFile.raw_path == os.fsencode(path))).one()


def paths(sessions: Sessions, *, missing: bool = False) -> list[str]:
    with sessions() as db:
        return sorted(
            os.fsdecode(raw)
            for model in (MediaFile, SubtitleFile)
            for raw in db.scalars(select(model.raw_path).where(model.missing_since.is_not(None) == missing))
        )


def links(sessions: Sessions) -> dict[str, tuple[Match, list[str]]]:
    with sessions() as db:
        found = {}
        for row in db.scalars(select(SubtitleFile).where(SubtitleFile.missing_since.is_(None))):
            videos = db.scalars(
                select(MediaFile.path)
                .join(SubtitleVideo, SubtitleVideo.media_file_id == MediaFile.id)
                .where(SubtitleVideo.subtitle_file_id == row.id)
                .order_by(MediaFile.path)
            )
            found[row.path] = (row.match, list(videos))
        return found


def events(sessions: Sessions) -> list[tuple[str, str | None, str, str]]:
    with sessions() as db:
        rows = db.scalars(select(Event).order_by(Event.id))
        return [(row.kind, row.reason, row.detail["type"], row.detail["path"]) for row in rows]


def settle(sessions: Sessions) -> None:
    """As if everything had been read, checked and counted."""
    with sessions.begin() as db:
        db.execute(
            update(MediaFile).values(coverage_stale=False, probe_state=ProbeState.OK, tracks_version=1)
        )
        db.execute(update(SubtitleFile).values(check_state=CheckState.DONE, language="sv"))


def stale(sessions: Sessions) -> list[str]:
    with sessions() as db:
        return list(
            db.scalars(select(MediaFile.path).where(MediaFile.coverage_stale).order_by(MediaFile.path))
        )


def inventory(sessions: Sessions) -> dict[str, Any]:
    """Everything a scan stores, without ids and times of day."""
    with sessions() as db:
        found: dict[str, Any] = {}
        for model in (MediaFile, SubtitleFile):
            for row in db.scalars(select(model)):
                skipped = {"id", "last_seen_scan", "missing_since", "version_changed_at"}
                values = {c.key: getattr(row, c.key) for c in model.__table__.columns if c.key not in skipped}
                found[row.path] = values | {"missing": row.missing_since is not None}
        last = db.scalars(select(Scan).order_by(Scan.id.desc()).limit(1)).one()
        counts = (last.state, last.files_seen, last.added, last.changed, last.missing, last.links_skipped)
    return {
        "files": found,
        "links": links(sessions),
        "events": sorted(events(sessions), key=str),
        "scan": (*counts, last.unreadable),
    }


def refuse(monkeypatch: pytest.MonkeyPatch, *folders: Path) -> None:
    """Tests may run as root, whom permissions do not stop."""
    real = os.scandir

    def scandir(path: Any) -> Any:
        if Path(os.fsdecode(path)) in folders:
            raise PermissionError(13, "Permission denied")
        return real(path)

    monkeypatch.setattr(os, "scandir", scandir)


def on_folder(monkeypatch: pytest.MonkeyPatch, act: Callable[[Folder], None]) -> list[str]:
    """Calls `act` after each folder is read and before it is saved."""
    seen: list[str] = []

    def watched(root: Path, kind: MediaKind, exclusions: Sequence[str], **where: Any) -> Iterator[Folder]:
        for folder in walk(root, kind, exclusions, **where):
            seen.append(str(folder.path))
            act(folder)
            yield folder

    monkeypatch.setattr(scanning, "walk", watched)
    return seen


def many(count: int) -> dict[str, bytes]:
    return {f"Film {n:03}/Film {n:03}.mkv": b"x" for n in range(count)}


def found(folder: Path, *exclusions: str, kind: MediaKind = MediaKind.MOVIE) -> list[str]:
    return [str(f.path / file.name) for f in walk(folder, kind, exclusions) for file in f.files]


def test_which_files_are_listed(films: Path) -> None:
    videos = "mkv mp4 m4v avi mov ts m2ts webm wmv mpg mpeg flv ogm MKV".split()  # noqa: SIM905
    subtitles = "srt ass ssa vtt sub sup idx SRT".split()  # noqa: SIM905
    others = "nfo jpg txt iso part partial !qB mkv.part".split()  # noqa: SIM905
    make_library(films, {f"A/a{n}.{ext}": b"x" for n, ext in enumerate([*videos, *subtitles, *others])})
    (films / "A" / "folder.mkv").mkdir()
    os.mkfifo(films / "A" / "pipe.mkv")
    [_, folder, _] = walk(films, MediaKind.MOVIE, [])
    assert {file.name.partition(".")[2] for file in folder.files if file.kind == "video"} == set(videos)
    assert {file.name.partition(".")[2] for file in folder.files if file.kind == "subtitle"} == set(subtitles)
    assert [file.name for file in folder.files] == sorted(file.name for file in folder.files)


def test_what_is_skipped_everywhere(films: Path) -> None:
    names = [".hidden", "@eaDir", "#recycle", "$RECYCLE.BIN", "lost+found", "Film.partial", "Plex Versions"]
    spec = {f"{place}{name}/A.mkv": b"x" for place in ("", "B/") for name in names}
    make_library(films, {**spec, "B/B.mkv": b"x", "B/.submon-1.srt": b"x", ".C.mkv": b"x"})
    assert found(films) == ["B/B.mkv"]


def test_extras_series_and_extras_folder(films: Path) -> None:
    names = [
        "Extras", "Featurettes", "Trailers", "Behind The Scenes", "Deleted Scenes", "Interviews",
        "Scenes", "Shorts", "Other", "Sample", "sample",
    ]  # fmt: skip
    show = ["Extras/Season 1/Extras S01E01.mkv", "Film/Film-trailers.mkv", "Film/Film.mkv"]
    skipped = [f"Film/{name}/A.mkv" for name in names]
    skipped += ["Film/Film-trailer.mkv", "Film/Film-SAMPLE.mkv", "Film/Film-trailer.en.srt"]
    make_library(films, dict.fromkeys([*show, *skipped, "Extras/Extras/A.mkv"], b"x"))
    assert found(films) == show


JELLYFIN_ENDINGS = [
    *(f"{sign}{word}" for word in ("trailer", "sample") for sign in "._ "),
    "-scene", "-clip", "-interview", "-behindthescenes", "-deleted", "-deletedscene", "-featurette",
    "-short", "-other", "-extra",
]  # fmt: skip


@pytest.mark.parametrize("ending", [*JELLYFIN_ENDINGS, " - Trailer"])
def test_extras_beside_a_film(films: Path, ending: str) -> None:
    beside = [f"Film/Film{ending}.mkv", f"Film/Film{ending}.en.srt", f"Film/Film{ending}.sub"]
    alone = [f"Alone/Alone{ending}.mkv", f"Alone/Alone{ending}.sv.srt", f"Alone/Other{ending}.mkv"]
    in_the_root = [f"C{ending}.mkv", "D.mkv"]
    kept = [*alone, "Film/Film.en.srt", "Film/Film.mkv", *in_the_root]
    make_library(films, dict.fromkeys([*beside, *kept, "Alone/A-trailer.mkv", "Alone/.A.mkv"], b"x"))
    assert sorted(found(films)) == sorted(kept)


@pytest.mark.parametrize("ending", [*JELLYFIN_ENDINGS, " - The Trailer"])
def test_episodes_named_like_extras_stay(films: Path, ending: str) -> None:
    season = "Show/Season 1/Show"
    kept = [f"{season} S01E01{ending}.mkv", f"{season} S01E01{ending}.en.srt", f"{season} S01E02.mkv"]
    skipped = [f"{season} S01E02-trailer.mkv", f"{season} S01E02-trailer.en.srt"]
    make_library(films, dict.fromkeys([*kept, *skipped], b"x"))
    assert sorted(found(films, kind=MediaKind.SERIES)) == sorted(kept)


def test_scan_of_a_series_keeps_episodes_named_like_extras(films: Path, sessions: Sessions) -> None:
    names = ["Show/Season 1/S01E01 - The Trailer.mkv", "Show/Season 1/S01E02.mkv"]
    make_library(films, dict.fromkeys(names, b"x"))
    root_id = add_root(sessions, films, kind=MediaKind.SERIES)
    scan(sessions, root_id)
    assert paths(sessions) == names
    make_library(films, {"Show/Season 1/S01E03.mkv": b"x"})
    (films / names[1]).unlink()
    assert scan(sessions, root_id).missing == 1
    assert paths(sessions, missing=True) == [names[1]]


@pytest.mark.parametrize("ending", ["-trailer", ".trailer"])
def test_subtitle_of_an_extra_in_other_letters(films: Path, ending: str) -> None:
    beside = [f"A/Caf\u00e9{ending}.mkv", f"A/cafe\u0301{ending.upper()}.en.srt"]
    make_library(films, dict.fromkeys([*beside, "A/Caf\u00e9.mkv"], b"x"))
    assert found(films) == ["A/Caf\u00e9.mkv"]


def test_extra_deleted_before_it_is_marked_waits_for_the_next_scan(
    films: Path, sessions: Sessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    trailers = {f"A/A{n} trailer.mkv": b"x" for n in range(30)}
    make_library(films, {**many(60), **trailers})
    root_id = add_root(sessions, films)
    scan(sessions, root_id)
    make_library(films, {"A/A.mkv": b"x"})
    real = scanning._is_sharp_drop

    def judge(lost: int, known: int) -> bool:
        for name in trailers:
            (films / name).unlink()
        return real(lost, known)

    with monkeypatch.context() as during:
        during.setattr(scanning, "_is_sharp_drop", judge)
        done = scan(sessions, root_id)
    assert (done.state, done.missing) == (ScanState.DONE, 0)
    assert scan(sessions, root_id).state is ScanState.NEEDS_CONFIRMATION


def test_film_that_begins_to_have_a_trailer(films: Path, sessions: Sessions) -> None:
    trailer = {"A/A trailer.mkv": b"x", "A/A trailer.en.srt": b"x", "A/A-b.mkv": b"x", "A/A-b.srt": b"x"}
    make_library(films, {**many(40), "A/A trailer.mkv": b"x", "A/A trailer.en.srt": b"x"})
    root_id = add_root(sessions, films)
    scan(sessions, root_id)
    assert set(trailer) - set(paths(sessions)) == {"A/A-b.mkv", "A/A-b.srt"}

    make_library(films, {"A/A.mkv": b"x"})
    done = scan(sessions, root_id)
    assert (done.state, done.added, done.missing) == (ScanState.DONE, 1, 2)
    assert paths(sessions, missing=True) == ["A/A trailer.en.srt", "A/A trailer.mkv"]
    gone = {(path, reason) for kind, reason, _, path in events(sessions) if kind == "gone"}
    assert gone == {("A/A trailer.mkv", "excluded"), ("A/A trailer.en.srt", "excluded")}
    assert scan(sessions, root_id).missing == 0

    (films / "A/A.mkv").unlink()
    done = scan(sessions, root_id)
    assert (done.added, done.missing) == (2, 1)
    assert paths(sessions, missing=True) == ["A/A.mkv"]


def test_subtitle_of_a_new_trailer_leaves_as_excluded(films: Path, sessions: Sessions) -> None:
    make_library(films, {"A/A.mkv": b"x", "A/A-trailer.en.srt": b"x"})
    root_id = add_root(sessions, films)
    scan(sessions, root_id)
    make_library(films, {"A/A-trailer.mkv": b"x"})
    scan(sessions, root_id)
    assert {reason for kind, reason, _, _ in events(sessions) if kind == "gone"} == {"excluded"}


def test_trailer_beside_a_film_that_cannot_be_looked_at(
    films: Path, sessions: Sessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_library(films, {"A/A trailer.mkv": b"x"})
    real = os.scandir

    def fail() -> bool:
        raise OSError(5, "Input/output error")

    def scandir(path: Any) -> Any:
        if not path.endswith(b"/A"):
            return real(path)
        with real(path) as entries:
            return nullcontext([*entries, SimpleNamespace(name=b"A.mkv", is_symlink=fail)])

    monkeypatch.setattr(os, "scandir", scandir)
    [_, folder] = walk(films, MediaKind.MOVIE, [])
    assert folder.error
    assert folder.files == ()


def test_exclusion_patterns(films: Path) -> None:
    kept = ["A/A.mkv", "Kids Movies/B.mkv"]
    skipped = ["A/A [raw].mkv", "Kids/C.mkv", "A/deep/Kids/D.mkv", "4K/HDR/E.mkv", "caf\u00e9/F.mkv"]
    make_library(films, dict.fromkeys([*kept, *skipped, "B/4K/HDR/G.mkv"], b"x"))
    patterns = ("kids/", "*[[]raw].*", "/4K/HDR", "cafe\u0301", "", " ")
    assert found(films, *patterns) == ["A/A.mkv", "B/4K/HDR/G.mkv", "Kids Movies/B.mkv"]


def test_walk_continues_after_any_folder(films: Path) -> None:
    names = ["A/1/x", "A/2", "A b/1", "A-b", "B/1/x/y", "B/1 x", "C"]
    make_library(films, {f"{name}/F.mkv": b"x" for name in names})
    whole = [folder.path for folder in walk(films, MediaKind.MOVIE, [])]
    assert whole == sorted(whole, key=lambda path: [os.fsencode(part) for part in path.parts])
    for place, folder in enumerate(whole):
        assert [f.path for f in walk(films, MediaKind.MOVIE, [], after=folder)] == whole[place + 1 :]
    assert [str(f.path) for f in walk(films, MediaKind.MOVIE, [], after=PurePosixPath("A b/0 gone"))][:2] == [
        "A b/1",
        "A-b",
    ]


def test_walk_reports_a_parent_it_can_no_longer_read(films: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    make_library(films, {"A/1/F.mkv": b"x", "A/2/F.mkv": b"x", "B/F.mkv": b"x"})
    refuse(monkeypatch, films / "A")
    left = list(walk(films, MediaKind.MOVIE, [], after=PurePosixPath("A/1")))
    assert [(str(f.path), f.error is not None) for f in left] == [("A", True), ("B", False)]


def test_die_hard(films: Path, sessions: Sessions) -> None:
    die_hard(films)
    done = scan(sessions, add_root(sessions, films))
    name = "Die Hard (1988)/Die Hard (1988)"
    assert paths(sessions) == [f"{name}.mkv", f"{name}.sv.srt"]
    film, swedish = video(sessions, f"{name}.mkv"), subtitle(sessions, f"{name}.sv.srt")
    assert (film.identity, film.probe_state) == (Identity.PENDING, ProbeState.PENDING)
    assert (film.version, film.tracks_version, film.coverage_stale) == (1, None, True)
    assert film.size == (films / f"{name}.mkv").stat().st_size
    assert (swedish.name_language, swedish.check_state) == ("sv", CheckState.PENDING)
    assert links(sessions) == {f"{name}.sv.srt": (Match.EXACT, [f"{name}.mkv"])}
    assert (done.state, done.files_seen, done.added, done.changed) == (ScanState.DONE, 2, 2, 0)
    assert done.started
    assert done.finished
    assert events(sessions) == []


def test_unchanged_rescan(films: Path, sessions: Sessions) -> None:
    make_library(films, {**many(3), "Film 000/Film 000.sv.srt": b"x", "Loose.en.srt": b"x"})
    root_id = add_root(sessions, films)
    scan(sessions, root_id)
    settle(sessions)
    before = inventory(sessions)["files"]
    done = scan(sessions, root_id)
    assert inventory(sessions)["files"] == before
    assert (done.files_seen, done.added, done.changed, done.missing) == (5, 0, 0, 0)
    assert events(sessions) == []
    assert stale(sessions) == []


@pytest.mark.parametrize("same_size", [False, True])
def test_replaced_video(films: Path, sessions: Sessions, same_size: bool) -> None:
    make_library(films, {**many(2), "Film 000/Film 000.sv.srt": b"x"})
    root_id = add_root(sessions, films)
    scan(sessions, root_id)
    settle(sessions)
    before = video(sessions, "Film 000/Film 000.mkv")
    path = films / "Film 000" / "Film 000.mkv"
    path.write_bytes(b"y" if same_size else b"longer")
    later(path)
    done = scan(sessions, root_id, actor=Actor.OWNER)
    after = video(sessions, "Film 000/Film 000.mkv")
    assert after.id == before.id
    assert (after.version, after.probe_state, after.tracks_version) == (2, ProbeState.PENDING, 1)
    assert after.version_changed_at
    assert (after.size, after.mtime_ns) == (path.stat().st_size, path.stat().st_mtime_ns)
    assert stale(sessions) == ["Film 000/Film 000.mkv"]
    assert (done.added, done.changed) == (0, 1)
    assert events(sessions) == [("replaced", "size_or_time_changed", "video", "Film 000/Film 000.mkv")]
    with sessions() as db:
        row = db.scalars(select(Event)).one()
        assert (row.actor, row.media_file_id) == (Actor.OWNER, before.id)


def test_replaced_subtitle_loses_its_language(films: Path, sessions: Sessions) -> None:
    make_library(films, {"A/A.mkv": b"x", "A/A.sv.srt": b"x"})
    root_id = add_root(sessions, films)
    scan(sessions, root_id)
    settle(sessions)
    (films / "A/A.sv.srt").write_bytes(b"longer")
    scan(sessions, root_id)
    row = subtitle(sessions, "A/A.sv.srt")
    assert (row.version, row.check_state, row.language) == (2, CheckState.PENDING, None)
    assert stale(sessions) == ["A/A.mkv"]
    assert events(sessions) == [("replaced", "size_or_time_changed", "subtitle", "A/A.sv.srt")]


def test_deleted_subtitle_disappears_after_complete_scan_only(films: Path, sessions: Sessions) -> None:
    make_library(films, {"A/A.mkv": b"x", "A/A.sv.srt": b"x", "B/B.mkv": b"x"})
    root_id = add_root(sessions, films)
    scan(sessions, root_id)
    settle(sessions)
    (films / "A/A.sv.srt").unlink()
    scan_id = queue(sessions, root_id)
    for _ in range(3):
        assert finish(sessions, scan_id, stop=lambda: True).state is ScanState.STOPPED
        assert paths(sessions, missing=True) == []
    done = finish(sessions, scan_id)
    assert (done.state, done.missing) == (ScanState.DONE, 1)
    assert paths(sessions, missing=True) == ["A/A.sv.srt"]
    assert stale(sessions) == ["A/A.mkv"]
    assert events(sessions) == [("gone", "not_found", "subtitle", "A/A.sv.srt")]


@pytest.mark.parametrize("changed", [False, True])
def test_returning_file_keeps_its_row(films: Path, sessions: Sessions, changed: bool) -> None:
    make_library(films, {"A/A.mkv": b"x", "A/A.sv.srt": b"x", **many(4)})
    root_id = add_root(sessions, films)
    scan(sessions, root_id)
    before = video(sessions, "A/A.mkv"), subtitle(sessions, "A/A.sv.srt")
    (films / "A").rename(films.parent / "away")
    scan(sessions, root_id)
    assert paths(sessions, missing=True) == ["A/A.mkv", "A/A.sv.srt"]
    settle(sessions)
    (films.parent / "away").rename(films / "A")
    if changed:
        later(films / "A/A.mkv")
        later(films / "A/A.sv.srt")
    done = scan(sessions, root_id)
    after = video(sessions, "A/A.mkv"), subtitle(sessions, "A/A.sv.srt")
    assert [row.id for row in after] == [row.id for row in before]
    assert [row.version for row in after] == ([2, 2] if changed else [1, 1])
    assert after[1].language == (None if changed else "sv")
    assert after[0].probe_state is (ProbeState.PENDING if changed else ProbeState.OK)
    assert paths(sessions, missing=True) == []
    assert links(sessions) == {"A/A.sv.srt": (Match.EXACT, ["A/A.mkv"])}
    assert stale(sessions) == ["A/A.mkv"]
    assert (done.added, done.changed) == (2, 0)
    reason = "found_again_changed" if changed else "found_again"
    assert events(sessions)[2:] == [
        ("back", reason, "video", "A/A.mkv"),
        ("back", reason, "subtitle", "A/A.sv.srt"),
    ]


def test_returning_subtitle_marks_its_video(films: Path, sessions: Sessions) -> None:
    make_library(films, {"A/A.mkv": b"x", "A/A.sv.srt": b"x", "B/B.mkv": b"x"})
    root_id = add_root(sessions, films)
    scan(sessions, root_id)
    away = films.parent / "away.srt"
    (films / "A/A.sv.srt").rename(away)
    scan(sessions, root_id)
    settle(sessions)
    away.rename(films / "A/A.sv.srt")
    scan(sessions, root_id)
    assert stale(sessions) == ["A/A.mkv"]


def test_renamed_file(films: Path, sessions: Sessions) -> None:
    make_library(films, {"A/A.mkv": b"x", "A/A.sv.srt": b"x", "B/B.mkv": b"x"})
    root_id = add_root(sessions, films)
    scan(sessions, root_id)
    with sessions.begin() as db:
        subtitle_id = db.scalars(select(SubtitleFile.id)).one()
        result = {"version": 1, "detector_version": 1, "language": "sv", "reason": "detected"}
        db.add(LanguageResult(subtitle_file_id=subtitle_id, **result))
    settle(sessions)
    (films / "A/A.mkv").rename(films / "A/A better.mkv")
    scan(sessions, root_id)
    assert paths(sessions) == ["A/A better.mkv", "A/A.sv.srt", "B/B.mkv"]
    assert paths(sessions, missing=True) == ["A/A.mkv"]
    assert links(sessions) == {"A/A.sv.srt": (Match.POSSIBLE, ["A/A better.mkv"])}
    assert stale(sessions) == ["A/A better.mkv", "A/A.mkv"]
    after = subtitle(sessions, "A/A.sv.srt")
    assert (after.id, after.version, after.language) == (subtitle_id, 1, "sv")
    with sessions() as db:
        assert db.scalar(select(func.count()).select_from(LanguageResult)) == 1
    assert events(sessions) == [
        ("added", "new_file", "video", "A/A better.mkv"),
        ("gone", "not_found", "video", "A/A.mkv"),
    ]


def test_subtitle_of_two_videos(films: Path, sessions: Sessions) -> None:
    make_library(films, {"A/A.mkv": b"x", "A/A.sv.srt": b"x", "B/B.mkv": b"x"})
    root_id = add_root(sessions, films)
    scan(sessions, root_id)
    settle(sessions)
    make_library(films, {"A/A.mp4": b"x"})
    scan(sessions, root_id)
    assert links(sessions) == {"A/A.sv.srt": (Match.EXACT, ["A/A.mkv", "A/A.mp4"])}
    assert subtitle(sessions, "A/A.sv.srt").check_state is CheckState.DONE
    (films / "A/A.mkv").unlink()
    scan(sessions, root_id)
    assert links(sessions) == {"A/A.sv.srt": (Match.EXACT, ["A/A.mp4"])}


def test_changed_name_language_is_checked_again(films: Path, sessions: Sessions) -> None:
    make_library(films, {"A/A.mkv": b"x", "A/A.en.srt": b"x"})
    root_id = add_root(sessions, films)
    scan(sessions, root_id)
    settle(sessions)
    assert subtitle(sessions, "A/A.en.srt").name_language == "en"
    make_library(films, {"A/A.en.mkv": b"x"})
    scan(sessions, root_id)
    row = subtitle(sessions, "A/A.en.srt")
    assert (row.name_language, row.check_state, row.language, row.version) == (
        None,
        CheckState.PENDING,
        "sv",
        1,
    )
    assert links(sessions) == {"A/A.en.srt": (Match.EXACT, ["A/A.en.mkv"])}
    assert stale(sessions) == ["A/A.en.mkv", "A/A.mkv"]


def test_subs_folder_beside_a_single_video(films: Path, sessions: Sessions) -> None:
    spec = {
        "A/A.mkv": b"x", "A/A.mp4": b"x", "A/Subs/2_English.srt": b"x", "A/subtitles/A.sv.srt": b"x",
        "B/B1.mkv": b"x", "B/B2.mkv": b"x", "B/Subs/English.srt": b"x", "B/Subs/B2.sv.srt": b"x",
        "C/C.mkv": b"x", "C/Other things/English.srt": b"x",
        "D/D.mkv": b"x", "D/Subs/Own.mkv": b"x", "D/Subs/Own.sv.srt": b"x",
        "Subs/Season 1/E.mkv": b"x", "Subs/E.srt": b"x",
    }  # fmt: skip
    make_library(films, spec)
    root_id = add_root(sessions, films)
    scan(sessions, root_id)
    assert links(sessions) == {
        "A/Subs/2_English.srt": (Match.EXACT, ["A/A.mkv", "A/A.mp4"]),
        "A/subtitles/A.sv.srt": (Match.EXACT, ["A/A.mkv", "A/A.mp4"]),
        "B/Subs/English.srt": (Match.NONE, []),
        "B/Subs/B2.sv.srt": (Match.EXACT, ["B/B2.mkv"]),
        "C/Other things/English.srt": (Match.NONE, []),
        "D/Subs/Own.sv.srt": (Match.EXACT, ["D/Subs/Own.mkv"]),
        "Subs/E.srt": (Match.NONE, []),
    }
    assert subtitle(sessions, "A/Subs/2_English.srt").name_language == "en"
    settle(sessions)
    (films / "B/B1.mkv").unlink()
    scan(sessions, root_id)
    assert links(sessions)["B/Subs/English.srt"] == (Match.EXACT, ["B/B2.mkv"])
    assert stale(sessions) == ["B/B1.mkv", "B/B2.mkv"]


def test_idx_and_sub_are_one_subtitle(films: Path, sessions: Sessions) -> None:
    make_library(films, {"A/A.mkv": b"x", "A/A.en.idx": b"12", "A/A.en.SUB": b"345", "A/A.sv.sub": b"x"})
    root_id = add_root(sessions, films)
    assert scan(sessions, root_id).files_seen == 3
    assert sorted(links(sessions)) == ["A/A.en.idx", "A/A.sv.sub"]
    assert subtitle(sessions, "A/A.en.idx").size == 5
    later(films / "A/A.en.SUB")
    scan(sessions, root_id)
    assert subtitle(sessions, "A/A.en.idx").version == 2
    make_library(films, {"A/A.sv.idx": b"x"})
    scan(sessions, root_id)
    assert sorted(links(sessions)) == ["A/A.en.idx", "A/A.sv.idx"]


def test_many_videos_in_one_folder(films: Path, sessions: Sessions) -> None:
    names = [f"Show - {n:04} - Part" for n in range(1500)]
    make_library(films, {f"Show/{name}{end}": b"x" for name in names for end in (".mkv", ".en.srt")})
    scan(sessions, add_root(sessions, films))
    assert links(sessions) == {f"Show/{name}.en.srt": (Match.EXACT, [f"Show/{name}.mkv"]) for name in names}


def changed_library(base: Path) -> None:
    """A scanned library, and then changes of every kind for the next scan."""
    films = base / "films"
    spec = {
        **many(4),
        "Film 000/Film 000.sv.srt": b"x",
        "Film 001/Subs/en.srt": b"x",
        "Film 002/Film 002.en.srt": b"x",
    }
    make_library(films, spec)
    with opened(base / "config") as sessions:
        root_id = add_root(sessions, films)
        scan(sessions, root_id)
        settle(sessions)
        (films / "Film 000/Film 000.mkv").rename(films / "Film 000/Film 000.mp4")
        (films / "Film 002/Film 002.en.srt").unlink()
        (films / "Film 003/Film 003.mkv").write_bytes(b"longer")
        (films / "Film 003/link.mkv").symlink_to("Film 003.mkv")
        make_library(films, {"Film 004/Film 004.mkv": b"x", "Film 001/Film 001b.mkv": b"x"})
        queue(sessions, root_id)


def test_stop_and_continue(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    changed_library(tmp_path)
    shutil.copytree(tmp_path / "config", tmp_path / "whole")
    with opened(tmp_path / "whole") as sessions:
        expected_folders = on_folder(monkeypatch, lambda folder: None)
        finish(sessions, 2)
        expected = inventory(sessions)
    assert expected["scan"][0] is ScanState.DONE

    with opened(tmp_path / "config") as sessions:
        seen = on_folder(monkeypatch, lambda folder: None)
        states = [finish(sessions, 2, stop=lambda: True).state for _ in expected_folders]
        assert set(states) == {ScanState.STOPPED}
        assert finish(sessions, 2).state is ScanState.DONE
        assert seen == expected_folders
        assert inventory(sessions) == expected


def run_and_die(config: Path, steps: int) -> bool:
    """Runs scan 2 in a child killed at the given step. True when it was killed, False when it finished."""
    child = os.fork()
    if not child:
        left = steps

        def burn(session: Session) -> None:
            nonlocal left
            left -= 1
            if left == 0:
                os.kill(os.getpid(), signal.SIGKILL)

        status = 1
        try:
            event.listen(Session, "before_commit", burn)
            event.listen(Session, "after_commit", burn)
            with opened(config) as sessions:
                run_scan(sessions, 2, stop=never)
            status = 0
        finally:
            os._exit(status)
    result = os.waitstatus_to_exitcode(os.waitpid(child, 0)[1])
    assert result in (0, -signal.SIGKILL)
    return result != 0


def test_process_killed_midway(tmp_path: Path) -> None:
    changed_library(tmp_path)
    shutil.copytree(tmp_path / "config", tmp_path / "whole")
    with opened(tmp_path / "whole") as sessions:
        finish(sessions, 2)
        expected = inventory(sessions)
    steps = 1
    while True:
        config = tmp_path / f"config-{steps}"
        shutil.copytree(tmp_path / "config", config)
        if not run_and_die(config, steps):
            break
        with opened(config) as sessions:
            with sessions() as db:
                finished = db.get_one(Scan, 2).state is ScanState.DONE
            if not finished:
                finish(sessions, 2)
            assert inventory(sessions) == expected, steps
        steps += 1
    assert steps > 20


def test_coverage_follows_the_health_of_the_root(films: Path, sessions: Sessions) -> None:
    make_library(films, many(3))
    root_id = add_root(sessions, films)
    scan(sessions, root_id)
    everything = paths(sessions)
    settle(sessions)
    scan(sessions, root_id)
    assert stale(sessions) == []
    films.rename(films.parent / "away")
    assert scan(sessions, root_id).state is ScanState.FAILED
    assert stale(sessions) == everything
    settle(sessions)
    scan(sessions, root_id)
    assert stale(sessions) == []
    (films.parent / "away").rename(films)
    assert scan(sessions, root_id).state is ScanState.DONE
    assert stale(sessions) == everything


def broken(films: Path, how: str, monkeypatch: pytest.MonkeyPatch) -> None:
    films.rename(films.parent / "away")
    if how == "empty":
        films.mkdir()
    elif how == "unreadable":
        films.mkdir()
        refuse(monkeypatch, films)
    elif how == "another library":
        make_library(films, {"Else/Else.mkv": b"x"})


BROKEN = [
    ("missing", Health.UNAVAILABLE),
    ("unreadable", Health.UNAVAILABLE),
    ("empty", Health.EMPTY),
    ("another library", Health.UNRECOGNIZED),
]


@pytest.mark.parametrize(("how", "health"), BROKEN)
def test_unhealthy_root_marks_nothing(
    films: Path, sessions: Sessions, monkeypatch: pytest.MonkeyPatch, how: str, health: Health
) -> None:
    make_library(films, many(5))
    root_id = add_root(sessions, films)
    scan(sessions, root_id)
    with monkeypatch.context() as during:
        broken(films, how, during)
        done = scan(sessions, root_id)
    assert done.state is ScanState.FAILED
    assert done.error
    assert str(films) not in done.error
    assert paths(sessions) == sorted(many(5))
    with sessions() as db:
        assert db.get_one(Root, root_id).health is health

    shutil.rmtree(films, ignore_errors=True)
    (films.parent / "away").rename(films)
    assert scan(sessions, root_id).state is ScanState.DONE
    with sessions() as db:
        assert db.get_one(Root, root_id).health is Health.OK


@pytest.mark.parametrize("accept", [False, True])
@pytest.mark.parametrize("folders", [0, 1, 3])
@pytest.mark.parametrize("how", [how for how, _ in BROKEN])
def test_disk_unmounted_during_the_walk(
    films: Path, sessions: Sessions, monkeypatch: pytest.MonkeyPatch, how: str, folders: int, accept: bool
) -> None:
    make_library(films, many(5))
    root_id = add_root(sessions, films)
    scan(sessions, root_id)

    def unmount(folder: Folder) -> None:
        if len(seen) == folders + 1:
            broken(films, how, monkeypatch)

    seen = on_folder(monkeypatch, unmount)
    done = scan(sessions, root_id, accept=accept)
    assert done.state is ScanState.FAILED
    assert paths(sessions, missing=True) == []


@pytest.mark.parametrize("accept", [False, True])
def test_part_of_the_disks_lost_during_the_walk(
    films: Path, sessions: Sessions, monkeypatch: pytest.MonkeyPatch, accept: bool
) -> None:
    make_library(films, many(15))
    root_id = add_root(sessions, films)
    scan(sessions, root_id)

    def lose(folder: Folder) -> None:
        if folder.path.name == "Film 008":
            for name in list(many(15))[6:12]:
                shutil.rmtree((films / name).parent, ignore_errors=True)

    with monkeypatch.context() as during:
        on_folder(during, lose)
        done = scan(sessions, root_id, accept=accept)
        assert (done.state, done.missing) == (ScanState.DONE, 0)
    assert paths(sessions, missing=True) == []
    assert scan(sessions, root_id).state is ScanState.NEEDS_CONFIRMATION
    assert scan(sessions, root_id, accept=True).missing == 6


def test_disk_that_comes_back_during_the_scan(
    films: Path, sessions: Sessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_library(films, many(5))
    root_id = add_root(sessions, films)
    scan(sessions, root_id)
    away = films.parent / "away"

    def flicker(folder: Folder) -> None:
        if folder.path.name == "Film 001":
            films.rename(away)
        elif folder.path.name == "Film 004":
            away.rename(films)

    on_folder(monkeypatch, flicker)
    scan(sessions, root_id)
    assert paths(sessions, missing=True) == []


def test_first_scan_of_a_disk_that_goes_away_is_not_complete(
    films: Path, sessions: Sessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_library(films, many(5))
    root_id = add_root(sessions, films)
    with monkeypatch.context() as during:
        on_folder(during, lambda folder: broken(films, "empty", during) if folder.path.name == "" else None)
        assert scan(sessions, root_id).state is ScanState.FAILED
    films.rmdir()
    (films.parent / "away").rename(films)
    assert scan(sessions, root_id).added == 5
    assert events(sessions) == []


def test_half_the_share_missing(films: Path, sessions: Sessions) -> None:
    make_library(films, many(100))
    root_id = add_root(sessions, films)
    scan(sessions, root_id)
    for name in list(many(100))[:70]:
        shutil.rmtree((films / name).parent)
    assert scan(sessions, root_id).state is ScanState.FAILED
    assert paths(sessions, missing=True) == []
    done = scan(sessions, root_id, accept=True)
    assert (done.state, done.missing) == (ScanState.DONE, 70)
    with sessions() as db:
        assert db.get_one(Root, root_id).health is Health.OK


@pytest.mark.parametrize("resumed", [False, True])
def test_unreadable_folder_keeps_its_files(
    films: Path, sessions: Sessions, monkeypatch: pytest.MonkeyPatch, resumed: bool
) -> None:
    make_library(films, {**many(6), "Kids/A/A.mkv": b"x", "Kids/B/B.mkv": b"x", "Kids 2/C.mkv": b"x"})
    root_id = add_root(sessions, films)
    scan(sessions, root_id)
    (films / "Kids/B/B.mkv").unlink()
    (films / "Kids 2/C.mkv").unlink()
    scan_id = queue(sessions, root_id)
    if resumed:
        while finish(sessions, scan_id, stop=lambda: True).last_folder != "Kids/A":
            pass
    with monkeypatch.context() as during:
        refuse(during, films / "Kids")
        done = finish(sessions, scan_id)
    assert (done.state, done.unreadable) == (ScanState.DONE, ["Kids"])
    assert paths(sessions, missing=True) == ["Kids 2/C.mkv"]
    scan(sessions, root_id)
    assert paths(sessions, missing=True) == ["Kids 2/C.mkv", "Kids/B/B.mkv"]


def test_file_that_cannot_be_looked_at_is_kept(
    films: Path, sessions: Sessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_library(films, many(3))
    root_id = add_root(sessions, films)
    scan(sessions, root_id)
    real = os.scandir

    class Entry:
        def __init__(self, entry: os.DirEntry[bytes]) -> None:
            self.name, self.is_symlink, self.is_dir = entry.name, entry.is_symlink, entry.is_dir
            self.is_file = entry.is_file

        def stat(self, *, follow_symlinks: bool) -> os.stat_result:
            raise OSError(5, "Input/output error")

    class Listing:
        def __init__(self, path: bytes) -> None:
            self.entries = [Entry(e) if e.name == b"Film 001.mkv" else e for e in real(path)]

        def __enter__(self) -> Any:
            return iter(self.entries)

        def __exit__(self, *_: object) -> None:
            pass

    monkeypatch.setattr(os, "scandir", Listing)
    done = scan(sessions, root_id)
    assert (done.state, done.unreadable) == (ScanState.DONE, ["Film 001"])
    assert paths(sessions, missing=True) == []


def test_sharp_drop_waits_for_confirmation(films: Path, sessions: Sessions) -> None:
    make_library(films, many(100))
    root_id = add_root(sessions, films)
    scan(sessions, root_id)
    gone = list(many(100))[10:31]
    for name in gone:
        (films / name).unlink()
    make_library(films, {"New/New.mkv": b"x"})
    (films / "Film 000/Film 000.mkv").write_bytes(b"longer")
    waiting = scan(sessions, root_id)
    assert waiting.state is ScanState.NEEDS_CONFIRMATION
    assert waiting.error
    assert "21 of 100" in waiting.error
    assert (waiting.added, waiting.changed, waiting.missing) == (1, 1, 0)
    assert paths(sessions, missing=True) == []
    assert "New/New.mkv" in paths(sessions)

    make_library(films, {gone[0]: b"x"})
    (films / "Film 099/Film 099.mkv").unlink()
    done = finish(sessions, waiting.id, accept_changes=True)
    assert (done.state, done.error) == (ScanState.DONE, None)
    assert paths(sessions, missing=True) == [*gone[1:], "Film 099/Film 099.mkv"]


@pytest.mark.parametrize(
    ("known", "gone", "asks"),
    [
        (15, 3, False), (15, 4, True), (15, 7, True), (4, 2, False), (20, 4, False), (21, 5, True),
        (100, 20, False), (100, 21, True), (210, 21, False), (209, 21, True),
        (2100, 200, False), (2100, 201, True),
    ],
)  # fmt: skip
def test_how_many_files_may_go_without_asking(
    films: Path, sessions: Sessions, known: int, gone: int, asks: bool
) -> None:
    make_library(films, {Path(name).name: content for name, content in many(known).items()})
    root_id = add_root(sessions, films)
    scan(sessions, root_id)
    for path in sorted(films.iterdir())[:gone]:
        path.unlink()
    done = scan(sessions, root_id)
    assert done.state is (ScanState.NEEDS_CONFIRMATION if asks else ScanState.DONE)
    assert len(paths(sessions, missing=True)) == done.missing == (0 if asks else gone)


def test_newly_excluded_files_leave_with_that_reason(films: Path, sessions: Sessions) -> None:
    make_library(films, {**many(5), **{f"Kids/{name}": b"x" for name in many(40)}})
    root_id = add_root(sessions, films)
    scan(sessions, root_id)
    with sessions.begin() as db:
        db.get_one(Root, root_id).exclusions = ["Kids"]
    done = scan(sessions, root_id)
    assert (done.state, done.missing) == (ScanState.DONE, 40)
    assert paths(sessions) == sorted(many(5))
    assert {reason for _, reason, _, _ in events(sessions)} == {"excluded"}


def lose_on(folder: str, *lost: Path) -> Callable[[Folder], None]:
    def lose(read: Folder) -> None:
        if str(read.path) == folder:
            for path in lost:
                path.unlink()

    return lose


def test_file_deleted_during_the_scan_of_a_small_library(
    films: Path, sessions: Sessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_library(films, many(10))
    root_id = add_root(sessions, films)
    scan(sessions, root_id)
    (films / "Film 007/Film 007.mkv").unlink()
    with monkeypatch.context() as during:
        lost = [films / f"Film {n:03}/Film {n:03}.mkv" for n in (1, 8)]
        on_folder(during, lose_on("Film 003", *lost))
        assert scan(sessions, root_id).state is ScanState.DONE
    assert paths(sessions, missing=True) == ["Film 007/Film 007.mkv"]
    assert scan(sessions, root_id).missing == 2


@pytest.mark.parametrize("to_mark", [False, True])
def test_sampled_file_deleted_during_the_scan_of_a_larger_library(
    films: Path, sessions: Sessions, monkeypatch: pytest.MonkeyPatch, to_mark: bool
) -> None:
    make_library(films, many(80))
    root_id = add_root(sessions, films)
    scan(sessions, root_id)
    if to_mark:
        (films / "Film 051/Film 051.mkv").unlink()
    with monkeypatch.context() as during:
        on_folder(during, lose_on("Film 003", films / "Film 000/Film 000.mkv"))
        done = scan(sessions, root_id)
    assert done.state is (ScanState.FAILED if to_mark else ScanState.DONE)
    assert paths(sessions, missing=True) == []
    assert scan(sessions, root_id).missing == 1 + to_mark


def test_folder_that_vanishes_is_not_called_unreadable(
    films: Path, sessions: Sessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_library(films, many(60))
    root_id = add_root(sessions, films)
    scan(sessions, root_id)
    scan_id = queue(sessions, root_id)
    with monkeypatch.context() as during:
        # Losing a sampled file would end the scan, and this one is not in the sample.
        on_folder(during, lambda f: shutil.rmtree(films / "Film 002") if f.path.name == "" else None)
        answers = iter([False] * 5)
        stopped = finish(sessions, scan_id, stop=lambda: next(answers, True))
        assert (stopped.state, stopped.vanished) == (ScanState.STOPPED, ["Film 002"])
    done = finish(sessions, scan_id)
    assert (done.state, done.unreadable) == (ScanState.DONE, [])
    assert paths(sessions, missing=True) == []
    assert scan(sessions, root_id).missing == 1


def test_subtitles_that_go_with_their_video_name_it(films: Path, sessions: Sessions) -> None:
    make_library(films, {**many(20), "A/A.mkv": b"x", "A/A.sv.srt": b"x", "A/Subs/en.srt": b"x"})
    root_id = add_root(sessions, films)
    scan(sessions, root_id)
    shutil.rmtree(films / "A")
    assert scan(sessions, root_id).missing == 3
    with sessions() as db:
        assert set(db.scalars(select(Event.media_file_id))) == {video(sessions, "A/A.mkv").id}


def ignore_case(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """Finds files as SMB does: under any letter case, while listings give the real one."""
    listed: list[Path] = []
    scandir, lstat = os.scandir, os.lstat

    def real(path: Any) -> bytes:
        place = b"/"
        for part in os.fsencode(path).split(b"/"):
            names = os.listdir(place) if part and Path(os.fsdecode(place)).is_dir() else []  # noqa: PTH208
            same = [name for name in names if name.lower() == part.lower()]
            place = b"/".join((place.rstrip(b"/"), part if part in names or not same else same[0]))
        return place

    def watched(path: Any) -> Any:
        listed.append(Path(os.fsdecode(path)))
        return scandir(real(path) if isinstance(path, bytes) else os.fsdecode(real(path)))

    monkeypatch.setattr(os, "scandir", watched)
    monkeypatch.setattr(os, "lstat", lambda path: lstat(real(path)))
    return listed


def test_folder_renamed_only_in_letter_case(
    films: Path, sessions: Sessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_library(films, {**many(30), "Kids/A/A.mkv": b"x", "B/B.mkv": b"x"})
    root_id = add_root(sessions, films)
    scan(sessions, root_id)
    (films / "Kids").rename(films / "kids")
    (films / "B/B.mkv").rename(films / "B/b.mkv")
    ignore_case(monkeypatch)
    assert os.lstat(films / "Kids/A/A.mkv")
    done = scan(sessions, root_id)
    assert (done.state, done.added, done.missing) == (ScanState.DONE, 2, 2)
    assert paths(sessions, missing=True) == ["B/B.mkv", "Kids/A/A.mkv"]
    assert scan(sessions, root_id).missing == 0


def test_second_look_lists_a_parent_once(
    films: Path, sessions: Sessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_library(films, many(400))
    root_id = add_root(sessions, films)
    scan(sessions, root_id)
    for name in list(many(400))[:30]:
        shutil.rmtree((films / name).parent)
    listed = ignore_case(monkeypatch)
    assert scan(sessions, root_id).missing == 30
    # Two health checks, the walk, the second look and the last one.
    assert listed.count(films) == 5


def test_file_that_is_back_before_it_is_marked(
    films: Path, sessions: Sessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_library(films, many(10))
    root_id = add_root(sessions, films)
    scan(sessions, root_id)
    for number in (3, 4):
        (films / f"Film 00{number}/Film 00{number}.mkv").unlink()
    real = scanning._Run._lost

    def lost(*args: Any) -> str | None:
        make_library(films, {"Film 003/Film 003.mkv": b"x"})
        return real(*args)

    monkeypatch.setattr(scanning._Run, "_lost", lost)
    assert scan(sessions, root_id).missing == 1
    assert paths(sessions, missing=True) == ["Film 004/Film 004.mkv"]


def replace_root(sessions: Sessions, root_id: int, folder: Path) -> tuple[int, int]:
    with sessions.begin() as db:
        db.delete(db.get_one(Root, root_id))
    new_root = add_root(sessions, folder)
    return new_root, queue(sessions, new_root)


def everything_about(sessions: Sessions) -> dict[str, list[tuple[Any, ...]]]:
    with sessions() as db:
        models = (Root, Scan, MediaFile, SubtitleFile, SubtitleVideo, Event)
        return {m.__tablename__: [tuple(row) for row in db.execute(select(m.__table__))] for m in models}


@pytest.mark.parametrize(
    "moment", ["first folder", "last folder", "second look", "last check", "marking", "end"]
)
def test_root_removed_during_a_scan(
    films: Path, sessions: Sessions, monkeypatch: pytest.MonkeyPatch, moment: str
) -> None:
    make_library(films, many(20))
    other = make_library(films.parent / "other", {**many(3), "Film 000/Film 000.sv.srt": b"x"})
    root_id = add_root(sessions, films)
    scan(sessions, root_id)
    for n in (4, 6):
        (films / f"Film {n:03}/Film {n:03}.mkv").unlink()
    scan_id = queue(sessions, root_id)
    after: list[dict[str, Any]] = []
    replaced: list[int] = []

    def replace() -> None:
        if not after:
            replaced.extend(replace_root(sessions, root_id, other))
            finish(sessions, replaced[1])
            after.append(everything_about(sessions))

    def before(name: str) -> None:
        real = getattr(scanning._Run, name)

        def replace_first(*args: Any, **kwargs: Any) -> Any:
            if args[0]._id == scan_id:
                replace()
            return real(*args, **kwargs)

        monkeypatch.setattr(scanning._Run, name, replace_first)

    folders = {"first folder": "", "last folder": "Film 019"}
    steps = {"second look": "_gone", "last check": "_lost", "marking": "_mark_missing", "end": "_end"}
    if moment in folders:
        busy: list[bool] = []

        def act(folder: Folder) -> None:
            if not busy and folder.path.name == folders[moment]:
                busy.append(True)
                replace()

        on_folder(monkeypatch, act)
    else:
        before(steps[moment])
    run_scan(sessions, scan_id, stop=never)
    assert after
    assert everything_about(sessions) == after[0]
    with sessions() as db:
        assert db.get(Scan, scan_id) is None
        assert db.get_one(Scan, replaced[1]).state is ScanState.DONE
        assert replaced[0] != root_id


def test_root_removed_before_its_scan_begins(films: Path, sessions: Sessions) -> None:
    root_id = add_root(sessions, films)
    scan_id = queue(sessions, root_id)
    with sessions.begin() as db:
        db.delete(db.get_one(Root, root_id))
    run_scan(sessions, scan_id, stop=never)
    assert everything_about(sessions)["scan"] == []


def test_root_removed_during_a_health_check(
    films: Path, sessions: Sessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_library(films, many(3))
    root_id = add_root(sessions, films)
    scan_id = queue(sessions, root_id)
    real = scanning.check_health

    def check(db: Session, root: Root) -> Health:
        with sessions.begin() as other:
            other.delete(other.get_one(Root, root_id))
        return real(db, root)

    films.rename(films.parent / "away")
    monkeypatch.setattr(scanning, "check_health", check)
    run_scan(sessions, scan_id, stop=never)
    assert everything_about(sessions)["root"] == []


def test_health_is_not_stored_for_a_scan_that_is_gone(
    films: Path, sessions: Sessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_library(films, many(3))
    root_id = add_root(sessions, films)
    scan_id = queue(sessions, root_id)
    real = scanning.check_health

    def check(db: Session, root: Root) -> Health:
        with sessions.begin() as other:
            other.delete(other.get_one(Scan, scan_id))
        return real(db, root)

    films.rename(films.parent / "away")
    monkeypatch.setattr(scanning, "check_health", check)
    run_scan(sessions, scan_id, stop=never)
    with sessions() as db:
        assert db.get_one(Root, root_id).health is Health.OK


@pytest.mark.parametrize("moment", ["", "Film 003", "Film 010", "marking"])
def test_overlapping_scans_of_one_root(
    films: Path, sessions: Sessions, monkeypatch: pytest.MonkeyPatch, moment: str
) -> None:
    make_library(films, many(20))
    root_id = add_root(sessions, films)
    scan(sessions, root_id)
    (films / "Film 004/Film 004.mkv").unlink()
    (films / "Film 006/Film 006.mkv").write_bytes(b"longer")
    make_library(films, {"Film 002/Film 002.sv.srt": b"x", "Film 030/Film 030.mkv": b"x"})
    first, second = queue(sessions, root_id), queue(sessions, root_id)
    refused: list[bool] = []

    def overlap() -> None:
        if not refused:
            before = everything_about(sessions)
            with pytest.raises(RootBusy):
                finish(sessions, second)
            refused.append(everything_about(sessions) == before)

    if moment == "marking":
        real = scanning._Run._mark_missing

        def mark(*args: Any) -> None:
            overlap()
            real(*args)

        monkeypatch.setattr(scanning._Run, "_mark_missing", mark)
    else:
        on_folder(monkeypatch, lambda folder: overlap() if folder.path.name == moment else None)
    done = finish(sessions, first)
    assert refused == [True]
    assert (done.state, done.missing, done.added) == (ScanState.DONE, 1, 2)
    assert sorted(events(sessions)) == [
        ("added", "new_file", "subtitle", "Film 002/Film 002.sv.srt"),
        ("added", "new_file", "video", "Film 030/Film 030.mkv"),
        ("gone", "not_found", "video", "Film 004/Film 004.mkv"),
        ("replaced", "size_or_time_changed", "video", "Film 006/Film 006.mkv"),
    ]
    assert paths(sessions, missing=True) == ["Film 004/Film 004.mkv"]
    assert finish(sessions, second).state is ScanState.DONE


@pytest.mark.parametrize("moment", ["", "Film 003", "Film 019", "marking"])
@pytest.mark.parametrize("state", [ScanState.STOPPED, ScanState.QUEUED])
def test_scan_that_is_no_longer_running_writes_nothing(
    films: Path, sessions: Sessions, monkeypatch: pytest.MonkeyPatch, moment: str, state: ScanState
) -> None:
    make_library(films, many(20))
    root_id = add_root(sessions, films)
    scan(sessions, root_id)
    (films / "Film 004/Film 004.mkv").unlink()
    make_library(films, {"Film 030/Film 030.mkv": b"x"})
    scan_id = queue(sessions, root_id)
    after: list[dict[str, Any]] = []

    def end() -> None:
        if not after:
            with sessions.begin() as db:
                db.get_one(Scan, scan_id).state = state
            after.append(everything_about(sessions))

    if moment == "marking":
        real = scanning._Run._mark_missing

        def mark(*args: Any) -> None:
            end()
            real(*args)

        monkeypatch.setattr(scanning._Run, "_mark_missing", mark)
    else:
        on_folder(monkeypatch, lambda folder: end() if folder.path.name == moment else None)
    run_scan(sessions, scan_id, stop=never)
    assert [everything_about(sessions)] == after


@pytest.mark.parametrize("state", sorted(set(ScanState) - {ScanState.QUEUED, ScanState.RUNNING}))
def test_scan_that_has_ended_does_not_begin_again(films: Path, sessions: Sessions, state: ScanState) -> None:
    make_library(films, many(2))
    scan_id = queue(sessions, add_root(sessions, films))
    with sessions.begin() as db:
        db.get_one(Scan, scan_id).state = state
    before = everything_about(sessions)
    run_scan(sessions, scan_id, stop=never)
    assert everything_about(sessions) == before


def test_two_running_scans_of_one_root_are_impossible(films: Path, sessions: Sessions) -> None:
    root_id = add_root(sessions, films)
    first, second = queue(sessions, root_id), queue(sessions, root_id)
    with sessions.begin() as db:
        db.get_one(Scan, first).state = ScanState.RUNNING
    with pytest.raises(IntegrityError), sessions.begin() as db:
        db.get_one(Scan, second).state = ScanState.RUNNING


def test_link_loop_and_link_out_of_root(films: Path, sessions: Sessions) -> None:
    make_library(films, {"A/A.mkv": b"x"})
    outside = make_library(films.parent / "outside", {"B.mkv": b"x"})
    (films / "A/loop").symlink_to(films)
    (films / "out").symlink_to(outside)
    (films / "A/B.mkv").symlink_to(outside / "B.mkv")
    (films / "A/broken.mkv").symlink_to("nothing")
    (films / ".hidden").symlink_to(outside)
    done = scan(sessions, add_root(sessions, films))
    assert paths(sessions) == ["A/A.mkv"]
    assert done.links_skipped == 4


def test_folder_replaced_by_a_link_is_gone(films: Path, sessions: Sessions) -> None:
    make_library(films, many(3))
    root_id = add_root(sessions, films)
    scan(sessions, root_id)
    (films / "Film 001").rename(films.parent / "moved")
    (films / "Film 001").symlink_to(films.parent / "moved")
    scan(sessions, root_id)
    assert paths(sessions, missing=True) == ["Film 001/Film 001.mkv"]


def test_name_not_utf8(films: Path, sessions: Sessions) -> None:
    folder = os.fsdecode(b"S\xe9rie")
    names = [
        os.fsdecode(name)
        for name in (b"S\xe9rie/caf\xe9.mkv", b"S\xe9rie/caf\xe8.mkv", b"S\xe9rie/caf\xe9.sv.srt")
    ]
    make_library(films, dict.fromkeys(names, b"x"))
    root_id = add_root(sessions, films)
    scan(sessions, root_id)
    assert paths(sessions) == sorted(names)
    assert video(sessions, names[0]).path == video(sessions, names[1]).path == "S\ufffdrie/caf\ufffd.mkv"
    with sessions() as db:
        [link] = db.scalars(select(SubtitleVideo))
        assert link.media_file_id == video(sessions, names[0]).id
    (films / names[1]).unlink()
    scan_id = queue(sessions, root_id)
    finish(sessions, scan_id, stop=lambda: True)
    assert finish(sessions, scan_id, stop=lambda: True).last_folder == folder
    finish(sessions, scan_id)
    assert paths(sessions, missing=True) == [names[1]]
    json.dumps(events(sessions), ensure_ascii=False).encode()


def test_name_with_newline_and_quotes(films: Path, sessions: Sessions) -> None:
    names = ["A\n\"b\" 'c'/A\n\"b\" 'c' % _ [1].mkv", "A\n\"b\" 'c'/A\n\"b\" 'c' % _ [1].sv.srt"]
    make_library(films, dict.fromkeys(names, b"x"))
    root_id = add_root(sessions, films)
    scan(sessions, root_id)
    assert scan(sessions, root_id).added == 0
    assert links(sessions) == {names[1]: (Match.EXACT, [names[0]])}


def test_empty_file_and_strange_times(films: Path, sessions: Sessions) -> None:
    make_library(films, {"A/A.mkv": b"", "B/B.mkv": b"x", "C/C.mkv": b"x", "D/D.mkv": b"x"})
    year = 365 * 24 * 3600 * 10**9
    os.utime(films / "B/B.mkv", ns=(0, 100 * year))
    os.utime(films / "C/C.mkv", ns=(0, 400 * year))
    os.utime(films / "D/D.mkv", ns=(0, -year))
    root_id = add_root(sessions, films)
    done = scan(sessions, root_id)
    assert (done.state, done.added) == (ScanState.DONE, 4)
    assert video(sessions, "A/A.mkv").size == 0
    assert video(sessions, "B/B.mkv").mtime_ns == 100 * year
    done = scan(sessions, root_id)
    assert (done.added, done.changed) == (0, 0)


def test_scan_writes_nothing(films: Path, sessions: Sessions) -> None:
    die_hard(films)
    make_library(films, {"A/A.idx": b"x", "A/A.sub": b"x"})

    def everything() -> dict[Path, object]:
        return {
            p: snapshot(p) if p.is_file() else (sorted(p.iterdir()), p.stat().st_mtime_ns)
            for p in films.rglob("*")
        }

    before = everything(), sorted(films.iterdir()), films.stat().st_mtime_ns
    root_id = add_root(sessions, films)
    folders = [films, *(p for p in films.rglob("*") if p.is_dir())]
    for path in films.rglob("*.*"):
        if path.is_file():
            path.chmod(0o444)
    for folder in folders:
        folder.chmod(0o555)
    try:
        assert scan(sessions, root_id).state is ScanState.DONE
        assert scan(sessions, root_id).state is ScanState.DONE
    finally:
        for folder in folders:
            folder.chmod(0o755)
    assert (everything(), sorted(films.iterdir()), films.stat().st_mtime_ns) == before


def as_ordinary_user(act: Callable[[], None], *owned: Path) -> None:
    """Runs `act` in a child that permissions do stop, giving it the folders in `owned`."""
    failure = owned[0] / "failure"
    is_root = os.geteuid() == 0
    if is_root:
        for path in [p for folder in owned for p in (folder, *folder.rglob("*"))]:
            os.chown(path, 65534, 65534)
    child = os.fork()
    if not child:
        status = 1
        try:
            if is_root:
                os.setgroups([])
                os.setgid(65534)
                os.setuid(65534)
            act()
            status = 0
        except BaseException:
            failure.write_text(traceback.format_exc())
        finally:
            os._exit(status)
    result = os.waitstatus_to_exitcode(os.waitpid(child, 0)[1])
    assert result == 0, failure.read_text() if failure.exists() else result


@pytest.fixture
def open_folder() -> Iterator[Path]:
    """Unlike tmp_path, one that other users can reach."""
    with tempfile.TemporaryDirectory() as name:
        folder = Path(name)
        folder.chmod(0o755)
        yield folder
        for path in (folder, *folder.rglob("*")):
            if path.is_dir():
                path.chmod(0o755)


def test_real_permissions(open_folder: Path) -> None:
    films, config = open_folder / "films", open_folder / "config"
    shut = {"No list/A.mkv": b"x", "No list/In/B.mkv": b"x", "No look/C.mkv": b"x"}
    make_library(films, {**many(6), **shut})
    with opened(config) as sessions:
        root_id = add_root(sessions, films)
        scan(sessions, root_id)
    before = {path: path.stat().st_mtime_ns for path in films.rglob("*")}
    (films / "No list").chmod(0o000)
    (films / "No look").chmod(0o444)
    folders = [films, *films.glob("Film *")]
    for folder in folders:
        folder.chmod(0o555)

    def act() -> None:
        with pytest.raises(PermissionError):
            (films / "new").touch()
        with pytest.raises(PermissionError):
            os.listdir(films / "No list")  # noqa: PTH208
        assert not check_new_root(films, [], "/data", []).writable
        sessions = open_database(config / "submon.db")
        done = scan(sessions, root_id)
        assert (done.state, sorted(done.unreadable)) == (ScanState.DONE, ["No list", "No look"])
        assert done.files_seen == 6
        assert paths(sessions, missing=True) == []

    as_ordinary_user(act, config)
    (films / "No list").chmod(0o755)
    (films / "No look").chmod(0o755)
    assert {path: path.stat().st_mtime_ns for path in films.rglob("*")} == before


def test_real_root_without_permission(open_folder: Path) -> None:
    films, config = make_library(open_folder / "films", many(6)), open_folder / "config"
    with opened(config) as sessions:
        root_id = add_root(sessions, films)
        scan(sessions, root_id)
    films.chmod(0o000)

    def act() -> None:
        assert check_new_root(films, [], "/data", []).problem == "unreadable"
        sessions = open_database(config / "submon.db")
        assert scan(sessions, root_id).state is ScanState.FAILED
        with sessions() as db:
            assert db.get_one(Root, root_id).health is Health.UNAVAILABLE
        assert paths(sessions, missing=True) == []

    as_ordinary_user(act, config)


def test_database_is_free_while_folders_are_read(
    films: Path, sessions: Sessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_library(films, many(3))
    root_id = add_root(sessions, films)
    scan(sessions, root_id)
    (films / "Film 000/Film 000.mkv").unlink()
    scan_id = queue(sessions, root_id)
    real = os.scandir

    def scandir(path: Any) -> Any:
        with sessions() as db:
            connection = db.connection().connection.driver_connection
            assert connection
            connection.execute("PRAGMA busy_timeout=0")
            connection.execute("BEGIN IMMEDIATE")
            connection.rollback()
            connection.execute("PRAGMA busy_timeout=30000")
        return real(path)

    monkeypatch.setattr(os, "scandir", scandir)
    assert finish(sessions, scan_id).missing == 1


def test_no_file_changing_code_is_loaded() -> None:
    code = (
        "import importlib, pkgutil, sys, submon.api, submon.library, submon.worker\n"
        "packages = (submon.api, submon.library, submon.worker)\n"
        "names = [m.name for p in packages for m in pkgutil.walk_packages(p.__path__, p.__name__ + '.')]\n"
        "for name in names: importlib.import_module(name)\n"
        "assert {'submon.api.app', 'submon.library.scan', 'submon.worker.supervisor'} <= set(names)\n"
        "assert {'submon.downloads.accounts', 'submon.downloads.search'} <= set(sys.modules)\n"
        "print([name for name in sys.modules if name.startswith('submon.files')])\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=60, check=True
    )
    assert done.stdout.strip() == "[]"


def imports(module: Path, name: str) -> set[str]:
    """All that the module names in an import, wherever that stands in it."""
    package = name if module.name == "__init__.py" else name.rpartition(".")[0]
    found = set()
    for node in ast.walk(ast.parse(module.read_text("utf-8"))):
        if isinstance(node, ast.Import):
            found |= {each.name for each in node.names}
        elif isinstance(node, ast.ImportFrom):
            source = resolve_name("." * node.level + (node.module or ""), package)
            found |= {source} | {f"{source}.{each.name}" for each in node.names}
    return found


def test_only_downloads_imports_the_file_service() -> None:
    package = Path(submon.__file__).parent
    names = {
        path: ".".join(("submon", *path.relative_to(package).with_suffix("").parts)).removesuffix(".__init__")
        for path in package.rglob("*.py")
    }
    users = {
        name
        for path, name in names.items()
        if any(f"{each}.".startswith("submon.files.") for each in imports(path, name))
    }
    outside = {name for name in users if not f"{name}.".startswith("submon.files.")}
    assert outside
    assert {name for name in outside if not f"{name}.".startswith("submon.downloads.")} == set()


@pytest.mark.parametrize(
    "line",
    [
        "import submon.files",
        "from submon import files",
        "from ..files import service",
        "import submon.files as f",
    ],
)
def test_every_way_to_import_is_seen(tmp_path: Path, line: str) -> None:
    module = tmp_path / "x.py"
    module.write_text(f"def later():\n    {line}\n")
    assert any(f"{each}.".startswith("submon.files.") for each in imports(module, "submon.api.x"))


def scan_of(sessions: Sessions, root_id: int, *folders: str, stop: Callable[[], bool] = never) -> Scan:
    with sessions.begin() as db:
        id = request_scan(db, root_id, Actor.OWNER, folders=folders).id
    run_scan(sessions, id, stop=stop)
    with sessions() as db:
        return db.get_one(Scan, id)


def test_a_scan_of_one_folder_leaves_the_others_alone(films: Path, sessions: Sessions) -> None:
    others = {f"D/{n}.mkv": b"1" for n in range(3)}
    make_library(
        films, {"A/A.mkv": b"1", "A/Subs/A.sv.srt": b"1", "AB/AB.mkv": b"1", "C/C.mkv": b"1"} | others
    )
    root_id = add_root(sessions, films)
    scan(sessions, root_id)
    with sessions() as db:
        before = db.get_one(Root, root_id).last_complete_scan
    make_library(films, {"A/A2.mkv": b"1", "AB/AB2.mkv": b"1"})
    for path in ("A/A.mkv", "AB/AB.mkv", "C/C.mkv"):
        (films / path).unlink()
    done = scan_of(sessions, root_id, "A")
    assert (done.state, done.files_seen, done.added, done.missing) == (ScanState.DONE, 2, 1, 1)
    assert paths(sessions) == ["A/A2.mkv", "A/Subs/A.sv.srt", "AB/AB.mkv", "C/C.mkv", *others]
    assert paths(sessions, missing=True) == ["A/A.mkv"]
    with sessions() as db:
        assert db.get_one(Root, root_id).last_complete_scan == before


def test_a_title_whose_files_are_all_gone_needs_no_confirmation(films: Path, sessions: Sessions) -> None:
    root_id = show_and_others(films, sessions, titles=1)
    done = scan_of(sessions, root_id, "Show")
    assert (done.state, done.missing) == (ScanState.DONE, 30)


@pytest.mark.parametrize("titles", [0, 2])
def test_a_folder_with_files_of_others_may_be_a_lost_disk(
    films: Path, sessions: Sessions, titles: int
) -> None:
    root_id = show_and_others(films, sessions, titles=titles)
    done = scan_of(sessions, root_id, "Show")
    assert (done.state, done.missing) == (ScanState.NEEDS_CONFIRMATION, 0)
    assert "30 of 30" in (done.error or "")
    assert paths(sessions, missing=True) == []


def test_one_title_may_be_scanned_where_only_another_lost_its_files(films: Path, sessions: Sessions) -> None:
    root_id = show_and_others(films, sessions, titles=2)
    make_library(films, {f"Show/{n}.mkv": b"1" for n in range(0, 30, 2)})
    done = scan_of(sessions, root_id, "Show")
    assert (done.state, done.missing) == (ScanState.NEEDS_CONFIRMATION, 0)


def test_a_title_whose_files_were_replaced_by_others(films: Path, sessions: Sessions) -> None:
    root_id = show_and_others(films, sessions, titles=1)
    make_library(films, {f"Show/New {n}.mkv": b"1" for n in range(5)})
    done = scan_of(sessions, root_id, "Show")
    assert (done.state, done.added, done.missing) == (ScanState.DONE, 5, 30)


def show_and_others(films: Path, sessions: Sessions, *, titles: int) -> int:
    """A folder with 30 files that are gone after a scan, of so many titles. With none, nobody knows them."""
    make_library(films, {f"Show/{n}.mkv": b"1" for n in range(30)} | {f"O/{n}.mkv": b"1" for n in range(40)})
    root_id = add_root(sessions, films)
    scan(sessions, root_id)
    with sessions.begin() as db:
        rows = [
            MediaTitle(kind=MediaKind.MOVIE, name="A", search_name="a", sort_name="a") for _ in range(titles)
        ]
        db.add_all(rows)
        db.flush()
        shows = db.scalars(select(MediaFile.id).where(MediaFile.path.startswith("Show/"))).all()
        if titles:
            db.add_all(
                MediaFileTitle(media_file_id=file, title_id=rows[n % titles].id)
                for n, file in enumerate(shows)
            )
    shutil.rmtree(films / "Show")
    return root_id


def test_a_disk_that_is_away_loses_nothing_of_one_folder(films: Path, sessions: Sessions) -> None:
    make_library(films, {"A/A.mkv": b"1", "B/B.mkv": b"1"})
    root_id = add_root(sessions, films)
    scan(sessions, root_id)
    shutil.rmtree(films)
    films.mkdir()
    assert scan_of(sessions, root_id, "A").state is ScanState.FAILED
    assert paths(sessions, missing=True) == []


def test_a_scan_of_one_folder_goes_on_after_a_restart(films: Path, sessions: Sessions) -> None:
    make_library(films, {f"A/{n}/{n}.mkv": b"1" for n in range(3)} | {"B/B.mkv": b"1"})
    root_id = add_root(sessions, films)
    looks = iter([False, True])
    stopped = scan_of(sessions, root_id, "A", stop=lambda: next(looks))
    assert (stopped.state, stopped.files_seen) == (ScanState.STOPPED, 1)
    assert finish(sessions, stopped.id).files_seen == 3
    assert paths(sessions) == ["A/0/0.mkv", "A/1/1.mkv", "A/2/2.mkv"]


def test_an_excluded_folder_is_not_scanned_by_itself_either(films: Path, sessions: Sessions) -> None:
    make_library(films, {"A/A.mkv": b"1", "B/B.mkv": b"1"})
    root_id = add_root(sessions, films)
    scan(sessions, root_id)
    with sessions.begin() as db:
        db.get_one(Root, root_id).exclusions = ["A"]
    assert scan_of(sessions, root_id, "A").missing == 1
    assert paths(sessions, missing=True) == ["A/A.mkv"]
