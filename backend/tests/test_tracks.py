import os
import shutil
import threading
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from gen.library import MediaSpec, die_hard, make_library
from gen.media import AudioSpec, SubSpec
from gen.subtitles import make_cues, to_srt
from library_db import add_root, opened
from submon.db import models
from submon.db.models import (
    Actor,
    CheckState,
    Health,
    LanguageFrom,
    MediaFile,
    MediaFileTitle,
    MediaTitle,
    ProbeState,
    Root,
    Scan,
    SubtitleFile,
    SubtitleVideo,
    Track,
    TrackKind,
)
from submon.kinds import Form, MediaKind
from submon.language import DETECTOR_VERSION, LanguageResult, Reason
from submon.library import languages, tracks
from submon.library.languages import (
    Checkers,
    Resolved,
    pending_checks,
    resolve_language,
    retry_check,
    save_check,
)
from submon.library.scan import run_scan
from submon.library.tracks import pending_probes, retry_probe, save_probe
from submon.library.walk import NotAsSeen
from submon.media import MediaError, MediaInfo, probe

type Sessions = sessionmaker[Session]

NOTHING = MediaInfo(duration=1.0, audio=(), subtitles=())


@pytest.fixture
def sessions(tmp_path: Path) -> Iterator[Sessions]:
    with opened(tmp_path / "config") as factory:
        yield factory


@pytest.fixture
def films(tmp_path: Path) -> Path:
    folder = tmp_path / "films"
    folder.mkdir()
    return folder


def scan(sessions: Sessions, root_id: int) -> None:
    with sessions.begin() as db:
        row = Scan(root_id=root_id, started_by=Actor.SCHEDULE)
        db.add(row)
        db.flush()
        scan_id = row.id
    run_scan(sessions, scan_id, stop=lambda: False)


def probe_all(sessions: Sessions) -> list[str]:
    with sessions.begin() as db:
        tasks = pending_probes(db, 100)
        for task in tasks:
            try:
                save_probe(db, task, task.file.read(probe))
            except MediaError as error:
                save_probe(db, task, error)
    return [task.file.path.name for task in tasks]


def names(tasks: list[tracks.ProbeTask] | list[languages.CheckTask]) -> list[str]:
    return [task.file.path.name for task in tasks]


def film(sessions: Sessions) -> MediaFile:
    with sessions() as db:
        return db.scalars(select(MediaFile)).one()


def subtitle(sessions: Sessions, name: str = "") -> SubtitleFile:
    with sessions() as db:
        return db.scalars(select(SubtitleFile).where(SubtitleFile.path.endswith(name))).one()


def settle_coverage(sessions: Sessions) -> None:
    with sessions.begin() as db:
        db.execute(update(MediaFile).values(coverage_stale=False))


def later(path: Path) -> None:
    status = path.stat()
    os.utime(path, ns=(status.st_atime_ns, status.st_mtime_ns + 10**9))


def found(
    language: str | None, reason: Reason = Reason.DETECTED, runner_up: str | None = None
) -> LanguageResult:
    return LanguageResult(language, reason, 0.9, runner_up, 1000)


SHORT, UNSURE = found(None, Reason.TOO_SHORT), found(None, Reason.LOW_CONFIDENCE)
MIXED, UNREADABLE = found(None, Reason.MIXED), found(None, Reason.UNREADABLE)
SOUTH_SLAVIC = found(None, Reason.CLOSE_LANGUAGES, "sr")


@pytest.mark.parametrize(
    ("name", "detected", "expected"),
    [
        ("es-419", found("es"), Resolved("es-419", "both", False, None)),
        ("en", found("en"), Resolved("en", "both", False, None)),
        (None, found("sv"), Resolved("sv", "text", False, None)),
        ("es", found("en"), Resolved(None, None, True, "name_disagrees")),
        ("en", MIXED, Resolved(None, None, True, "mixed")),
        ("hr", SOUTH_SLAVIC, Resolved("hr", "name", False, None)),
        ("sv", SOUTH_SLAVIC, Resolved(None, None, True, "name_disagrees")),
        (None, SOUTH_SLAVIC, Resolved(None, None, True, "close_languages")),
        ("sv", SHORT, Resolved("sv", "name", False, None)),
        ("sv", UNSURE, Resolved("sv", "name", False, None)),
        (None, SHORT, Resolved(None, None, False, "too_short")),
        (None, MIXED, Resolved(None, None, True, "mixed")),
        (None, UNSURE, Resolved(None, None, True, "low_confidence")),
        (None, UNREADABLE, Resolved(None, None, True, "unreadable")),
        ("en", UNREADABLE, Resolved(None, None, True, "unreadable")),
        ("en", None, Resolved("en", "name", False, None)),
        (None, None, Resolved(None, None, False, "not_text")),
    ],
)
def test_resolve_language(name: str | None, detected: LanguageResult | None, expected: Resolved) -> None:
    assert resolve_language(name, detected) == expected


def test_tracks_of_die_hard(films: Path, sessions: Sessions) -> None:
    die_hard(films)
    scan(sessions, add_root(sessions, films))
    assert probe_all(sessions) == ["Die Hard (1988).mkv"]
    file = film(sessions)
    assert (file.probe_state, file.probe_message, file.tracks_version) == (ProbeState.OK, None, 1)
    assert file.duration
    assert file.duration > 60
    with sessions() as db:
        rows = db.scalars(select(Track).order_by(Track.stream_index)).all()
        assert [
            (t.stream_index, t.kind, t.codec, t.tag, t.language, t.form, t.is_default, t.is_text)
            for t in rows
        ] == [
            (1, TrackKind.AUDIO, "aac", "eng", "en", None, True, None),
            (2, TrackKind.SUBTITLE, "subrip", "eng", "en", Form.FULL, True, True),
            (3, TrackKind.SUBTITLE, "hdmv_pgs_subtitle", "spa", "es-419", Form.FULL, False, False),
        ]
        assert rows[2].title == "Spanish (Latin America)"
    assert probe_all(sessions) == []


def test_forms_and_unknown_tags_of_tracks(films: Path, sessions: Sessions) -> None:
    text = to_srt(make_cues("en", count=2, seed=1))
    spec = MediaSpec(
        duration=20,
        audio=[AudioSpec(None, title="French")],
        subtitles=[
            SubSpec(text, "srt", "eng", forced=True),
            SubSpec(text, "srt", "eng", hearing_impaired=True),
            SubSpec(text, "srt", "swe", title="Svenska (SDH)"),
            SubSpec(text, "srt", None),
        ],
    )
    make_library(films, {"Film/Film.mkv": spec})
    scan(sessions, add_root(sessions, films))
    probe_all(sessions)
    with sessions() as db:
        rows = db.scalars(select(Track).order_by(Track.stream_index)).all()
    assert [(t.tag, t.language, t.form, t.forced, t.hearing_impaired) for t in rows] == [
        (None, None, None, False, False),
        ("eng", "en", Form.FORCED, True, False),
        ("eng", "en", Form.SDH, False, True),
        ("swe", "sv", Form.SDH, False, False),
        (None, None, Form.FULL, False, False),
    ]


def test_partial_probe_is_shown(films: Path, sessions: Sessions) -> None:
    die_hard(films)
    video = next(films.rglob("*.mkv"))
    # Within the first picture: FFprobe does not read as far as a later end.
    first_cluster = video.read_bytes().index(b"\x1f\x43\xb6\x75")
    os.truncate(video, first_cluster + 100)
    scan(sessions, add_root(sessions, films))
    probe_all(sessions)
    file = film(sessions)
    assert (file.probe_state, file.tracks_version) == (ProbeState.PARTIAL, 1)
    assert file.probe_message
    assert str(films) not in file.probe_message
    with sessions() as db:
        assert db.scalars(select(Track.language).where(Track.kind == TrackKind.SUBTITLE)).all()


def test_failed_probe_is_not_repeated_until_changed_or_retried(films: Path, sessions: Sessions) -> None:
    make_library(films, {"Film/Film.mkv": b"not a video"})
    root_id = add_root(sessions, films)
    scan(sessions, root_id)
    assert probe_all(sessions) == ["Film.mkv"]
    file = film(sessions)
    assert (file.probe_state, file.tracks_version) == (ProbeState.FAILED, None)
    assert file.probe_message
    scan(sessions, root_id)
    assert probe_all(sessions) == []

    later(films / "Film/Film.mkv")
    assert probe_all(sessions) == []
    scan(sessions, root_id)
    assert probe_all(sessions) == ["Film.mkv"]

    settle_coverage(sessions)
    with sessions.begin() as db:
        retry_probe(db, file.id)
    assert film(sessions).coverage_stale
    assert probe_all(sessions) == ["Film.mkv"]


def test_video_that_was_still_being_copied_is_read_when_it_is_whole(films: Path, sessions: Sessions) -> None:
    die_hard(films)
    video = next(films.rglob("*.mkv"))
    whole = video.read_bytes()
    video.write_bytes(whole[:200])
    root_id = add_root(sessions, films)
    scan(sessions, root_id)
    probe_all(sessions)
    assert film(sessions).probe_state is ProbeState.FAILED
    video.write_bytes(whole)
    scan(sessions, root_id)
    probe_all(sessions)
    file = film(sessions)
    assert (file.probe_state, file.probe_message, file.tracks_version) == (ProbeState.OK, None, 2)


def test_file_replaced_during_probe(films: Path, sessions: Sessions) -> None:
    die_hard(films)
    video = next(films.rglob("*.mkv"))
    root_id = add_root(sessions, films)
    scan(sessions, root_id)
    probe_all(sessions)
    with sessions.begin() as db:
        retry_probe(db, film(sessions).id)
    with sessions() as db:
        [task] = pending_probes(db, 10)

    def replaced(path: Path) -> MediaInfo:
        info = probe(path)
        later(video)
        return info

    with pytest.raises(NotAsSeen) as raised:
        task.file.read(replaced)
    assert not raised.value.gone

    scan(sessions, root_id)
    settle_coverage(sessions)
    for outcome in (NOTHING, MediaError("damaged")):
        with sessions.begin() as db:
            save_probe(db, task, outcome)
    file = film(sessions)
    assert (file.version, file.probe_state, file.tracks_version) == (2, ProbeState.PENDING, 1)
    assert not file.coverage_stale
    with sessions() as db:
        assert len(db.scalars(select(Track)).all()) == 3


@pytest.mark.parametrize("how", ["deleted", "replaced by a link", "damaged and deleted"])
def test_file_that_is_gone_gives_no_result(films: Path, sessions: Sessions, how: str) -> None:
    make_library(films, {"Film/Film.mkv": b"video"})
    scan(sessions, add_root(sessions, films))
    with sessions() as db:
        [task] = pending_probes(db, 10)
    video = films / "Film/Film.mkv"

    def read(path: Path) -> MediaInfo:
        video.unlink()
        if how == "replaced by a link":
            video.symlink_to("/etc/passwd")
        if how == "damaged and deleted":
            raise MediaError("damaged")
        return NOTHING

    with pytest.raises(NotAsSeen):
        task.file.read(read)


def test_missing_file_is_not_probed(films: Path, sessions: Sessions) -> None:
    make_library(films, {f"Film {n}/Film {n}.{end}": b"x" for n in range(3) for end in ("mkv", "srt")})
    root_id = add_root(sessions, films)
    scan(sessions, root_id)
    shutil.rmtree(films / "Film 1")
    scan(sessions, root_id)
    with sessions.begin() as db:
        assert sorted(names(pending_probes(db, 10))) == ["Film 0.mkv", "Film 2.mkv"]
        assert sorted(names(pending_checks(db, 10))) == ["Film 0.srt", "Film 2.srt"]
        assert (tracks.count_probes(db), languages.count_checks(db)) == (2, 2)
        db.get_one(Root, root_id).health = Health.UNAVAILABLE
        db.flush()
        assert pending_probes(db, 10) == pending_checks(db, 10) == []
        assert (tracks.count_probes(db), languages.count_checks(db)) == (0, 0)


def test_opened_title_goes_first(films: Path, sessions: Sessions) -> None:
    make_library(films, {f"Film {n}/Film {n}.mkv": b"x" for n in range(6)})
    for n in range(6):
        os.utime(films / f"Film {n}/Film {n}.mkv", (1000 + n, 1000 + n))
    scan(sessions, add_root(sessions, films))
    with sessions.begin() as db:
        assert names(pending_probes(db, 3)) == ["Film 5.mkv", "Film 4.mkv", "Film 3.mkv"]
        for number, opened_at in (
            (1, datetime(2026, 1, 1, tzinfo=UTC)),
            (2, datetime(2026, 1, 2, tzinfo=UTC)),
        ):
            title = MediaTitle(
                kind=MediaKind.MOVIE, name="F", search_name="f", sort_name="f", opened_at=opened_at
            )
            db.add(title)
            db.flush()
            file = db.scalars(select(MediaFile).where(MediaFile.path.endswith(f"{number}.mkv"))).one()
            db.add(MediaFileTitle(media_file_id=file.id, title_id=title.id))
            if number == 2:
                skipped = file.id
        db.flush()
        assert names(pending_probes(db, 4)) == ["Film 2.mkv", "Film 1.mkv", "Film 5.mkv", "Film 4.mkv"]
        assert names(pending_probes(db, 1)) == ["Film 2.mkv"]
        assert names(pending_probes(db, 2, skip=[skipped])) == ["Film 1.mkv", "Film 5.mkv"]


def test_check_settles_the_language(films: Path, sessions: Sessions) -> None:
    make_library(films, {"Film/Film.mkv": b"x", "Film/Film.es.srt": b"x"})
    scan(sessions, add_root(sessions, films))
    with sessions() as db:
        [task] = pending_checks(db, 10)
    settle_coverage(sessions)
    with sessions.begin() as db:
        save_check(db, task, found("en"))
    row = subtitle(sessions)
    assert (row.check_state, row.language, row.language_from) == (CheckState.DONE, None, None)
    assert (row.needs_review, row.review_reason) == (True, "name_disagrees")
    assert film(sessions).coverage_stale

    settle_coverage(sessions)
    with sessions.begin() as db:
        save_check(db, task, found("en"))
    assert not film(sessions).coverage_stale
    with sessions.begin() as db:
        assert pending_checks(db, 10) == []
        save_check(db, task, found("es"))
    row = subtitle(sessions)
    assert (row.language, row.language_from, row.needs_review) == ("es", LanguageFrom.BOTH, False)
    assert row.review_reason is None


def test_check_of_an_older_version_is_dropped(films: Path, sessions: Sessions) -> None:
    make_library(films, {"Film/Film.mkv": b"x", "Film/Film.srt": b"x"})
    root_id = add_root(sessions, films)
    scan(sessions, root_id)
    with sessions() as db:
        [task] = pending_checks(db, 10)
    later(films / "Film/Film.srt")
    scan(sessions, root_id)
    with sessions.begin() as db:
        save_check(db, task, found("en"))
        assert db.scalars(select(models.LanguageResult)).all() == []
    assert subtitle(sessions).check_state is CheckState.PENDING


@pytest.mark.parametrize("result", [found("es"), found(None, Reason.CLOSE_LANGUAGES, "bs")])
def test_new_name_is_settled_without_reading_again(
    films: Path, sessions: Sessions, result: LanguageResult
) -> None:
    make_library(films, {"Film/Film.mkv": b"x", "Film/Film.srt": b"x"})
    scan(sessions, add_root(sessions, films))
    with sessions.begin() as db:
        [task] = pending_checks(db, 10)
        assert task.needs_reading
        save_check(db, task, result)
        db.execute(
            update(SubtitleFile).values(name_language=result.language or "hr", check_state=CheckState.PENDING)
        )
    with sessions.begin() as db:
        [task] = pending_checks(db, 10)
        assert not task.needs_reading
        (films / "Film/Film.srt").unlink()
        save_check(db, task, Checkers(threading.Event()).check(task))
    row = subtitle(sessions)
    assert (row.check_state, row.language) == (CheckState.DONE, result.language or "hr")

    with sessions.begin() as db:
        retry_check(db, row.id)
        [task] = pending_checks(db, 10)
        assert task.needs_reading


def test_pictures_are_not_read(films: Path, sessions: Sessions) -> None:
    make_library(
        films,
        {"F/F.mkv": b"x", "F/F.en.idx": b"x", "F/F.en.sub": b"x", "F/F.SUP": b"x", "F/F.sv.sub": b"x"},
    )
    scan(sessions, add_root(sessions, films))
    with sessions.begin() as db:
        tasks = pending_checks(db, 10)
        assert {task.file.path.name: task.needs_reading for task in tasks} == {
            "F.en.idx": False,
            "F.SUP": False,
            "F.sv.sub": True,
        }
        for task in tasks:
            if not task.needs_reading:
                save_check(db, task, Checkers(threading.Event()).check(task))
    pair, lone = subtitle(sessions, ".idx"), subtitle(sessions, ".SUP")
    assert (pair.check_state, pair.language, pair.language_from) == (
        CheckState.NOT_TEXT,
        "en",
        LanguageFrom.NAME,
    )
    assert (lone.check_state, lone.language, lone.review_reason) == (CheckState.NOT_TEXT, None, "not_text")


def test_new_detector_version_checks_again(
    films: Path, sessions: Sessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_library(films, {"F/F.mkv": b"x", "F/F.srt": b"x", "F/F.idx": b"x"})
    scan(sessions, add_root(sessions, films))
    with sessions.begin() as db:
        for task in pending_checks(db, 10):
            save_check(db, task, found("en") if task.needs_reading else None)
        assert pending_checks(db, 10) == []
    settle_coverage(sessions)

    monkeypatch.setattr(languages, "DETECTOR_VERSION", DETECTOR_VERSION + 1)
    with sessions.begin() as db:
        [task] = pending_checks(db, 10)
        assert (task.file.path.name, task.needs_reading) == ("F.srt", True)
        assert languages.count_checks(db) == 1
        assert subtitle(sessions, ".srt").language == "en"
        save_check(db, task, found("en"))
        assert pending_checks(db, 10) == []
        assert languages.count_checks(db) == 0
    assert not film(sessions).coverage_stale


def test_subtitle_of_two_videos_marks_both(films: Path, sessions: Sessions) -> None:
    make_library(films, {"F/F.mkv": b"x", "F/F.mp4": b"x", "F/F.srt": b"x", "G/G.mkv": b"x"})
    scan(sessions, add_root(sessions, films))
    settle_coverage(sessions)
    with sessions.begin() as db:
        assert len(db.scalars(select(SubtitleVideo)).all()) == 2
        [task] = pending_checks(db, 10)
        save_check(db, task, found("en"))
    with sessions() as db:
        stale = db.scalars(select(MediaFile.path).where(MediaFile.coverage_stale).order_by(MediaFile.path))
        assert stale.all() == ["F/F.mkv", "F/F.mp4"]


@pytest.fixture
def checkers() -> Iterator[Checkers]:
    pool = Checkers(threading.Event())
    yield pool
    pool.close_idle()


def task_for(sessions: Sessions, films: Path, content: bytes) -> languages.CheckTask:
    make_library(films, {"F/F.mkv": b"x", "F/F.srt": content})
    scan(sessions, add_root(sessions, films))
    with sessions() as db:
        [task] = pending_checks(db, 10)
    return task


def test_language_is_detected_in_another_process(films: Path, sessions: Sessions, checkers: Checkers) -> None:
    task = task_for(sessions, films, to_srt(make_cues("sv", count=40, seed=1)).encode())
    result = checkers.check(task)
    assert result
    assert (result.language, result.reason) == ("sv", Reason.DETECTED)


def test_process_that_died_while_idle_is_replaced(
    films: Path, sessions: Sessions, checkers: Checkers, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        languages, "_PROGRAM", _answering('LanguageResult("en", Reason.DETECTED, 1, None, 9)')
    )
    task = task_for(sessions, films, b"text")
    assert checkers.check(task)
    [idle] = checkers._idle
    idle._process.kill()
    idle._process.wait()
    result = checkers.check(task)
    assert result
    assert result.language == "en"


def test_process_that_cannot_start_blames_no_file(
    films: Path, sessions: Sessions, checkers: Checkers, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(languages, "_PROGRAM", "raise SystemExit(1)")
    with pytest.raises(languages.CheckerFailed):
        checkers.check(task_for(sessions, films, b"text"))


def test_file_without_permission_is_unreadable(
    films: Path, sessions: Sessions, checkers: Checkers, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = task_for(sessions, films, b"text")

    def refuse(*args: object) -> None:
        raise PermissionError

    monkeypatch.setattr(Path, "open", refuse)
    result = checkers.check(task)
    assert result
    assert result.reason is Reason.UNREADABLE


def _answering(answer: str) -> str:
    return (
        "import sys; from submon.library import languages; from submon.language import *; "
        f"languages.detect_language = lambda content: {answer}; languages.serve(int(sys.argv[1]))"
    )
