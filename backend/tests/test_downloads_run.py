"""One subtitle from a search to the file beside its video, and back."""

import errno
import os
import shutil
import threading
from collections.abc import Callable, Iterator
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import delete, select, update
from sqlalchemy.exc import OperationalError

from api import config_in, service_of, sessions_of, signed_in
from fakes import FakeOpenSubtitles, refuse_new_files
from gen.files import later, snapshot
from gen.media import AudioSpec, SubSpec, make_media
from gen.speech import speak
from gen.subtitles import Cue, make_cues, to_ass, to_srt, translate_cues
from gen.timing import shift, start_errors
from home import Owner, logged
from library_db import add_root
from submon.db.models import (
    Actor,
    Coverage,
    Download,
    Event,
    Health,
    Identity,
    MediaFile,
    MediaFileTitle,
    MediaTitle,
    Profile,
    Root,
    Scan,
    SubtitleFile,
)
from submon.downloads import accounts as account_module
from submon.downloads import run
from submon.kinds import MediaKind as TitleKind
from submon.language import detect_language
from submon.library.languages import pending_checks, save_check
from submon.library.scan import run_scan
from submon.library.tracks import pending_probes, read_tracks, save_probe
from submon.media import probe
from submon.profiles.coverage import refresh, save_policy
from submon.profiles.model import Policy, Rule
from submon.providers.base import Candidate, FailureKind, MediaKind, ProviderFailure, Work
from submon.sync.service import TOO_FEW_LINES, ReferenceKind, Suggestion, SyncResult, Verdict, time_limit
from submon.worker.checkers import Checkers
from submon.worker.schedule import request_scan

TRUTH = make_cues("en", count=140, seed=1)
SWEDISH = translate_cues(TRUTH, "sv", seed=2)
NAME = "The Matrix (1999)"
IN_SYNC = SyncResult(Verdict.ALREADY_SYNCED, ReferenceKind.SUBTITLE, "already in sync", 0.9)
UNSURE = SyncResult(Verdict.REFUSED, ReferenceKind.AUDIO, "the match is too weak", 0.2)


def candidate(id: str = "11", language: str = "sv", **values: Any) -> Candidate:
    work = Work(MediaKind.MOVIE, "The Matrix", 1999, imdb_id="tt0133093")
    about = {"hearing_impaired": None, "forced": False, "matches": frozenset[str](), "handle": "link"}
    return Candidate("opensubtitlescom", id, language, work=work, **{"release": "A.Release"} | about | values)


@dataclass
class Shelf(Owner):
    """One film in a library folder that is open for writing."""

    site: FakeOpenSubtitles
    films: Path
    file: int

    @property
    def folder(self) -> Path:
        return self.films / NAME

    @property
    def video(self) -> Path:
        return self.folder / f"{NAME}.mkv"

    @property
    def beside(self) -> dict[str, bytes]:
        """All but the video."""
        return {path.name: path.read_bytes() for path in self.folder.iterdir() if path != self.video}

    def request(self, id: str = "11", language: str | None = None, *, status: int = 202) -> Any:
        language = language or self.site.candidates[0].language.partition("-")[0]
        search = self.ask("POST", f"/files/{self.file}/searches", {"language": language}, status=201)
        return self.ask("POST", "/downloads", {"search_id": search["id"], "result_id": id}, status=status)

    def work(self) -> Any:
        """What the thread does. Gives the newest download."""
        service_of(self.client).downloads.work_off()
        return self.get("/downloads", file=self.file)["items"][0]

    def fetch(self, id: str = "11", language: str | None = None) -> Any:
        self.request(id, language)
        return self.work()

    def answer(self, id: int, answer: str) -> Any:
        self.ask("POST", f"/downloads/{id}/answer", {"answer": answer})
        return self.work()

    def change_root(self, **values: Any) -> None:
        with sessions_of(self.client).begin() as db:
            db.execute(update(Root).values(**values))

    def settle(self) -> None:
        """What the worker does with files that were found."""
        with sessions_of(self.client).begin() as db:
            for video in pending_probes(db, 10):
                save_probe(db, video, read_tracks(probe(video.file.path)))
            for text in pending_checks(db, 10):
                save_check(db, text, detect_language(text.file.path.read_bytes()))
            refresh(db)

    def events(self) -> list[tuple[str, str]]:
        with sessions_of(self.client)() as db:
            return [(event.kind, event.detail["path"]) for event in db.scalars(select(Event))]


@pytest.fixture(scope="module")
def film(tmp_path_factory: pytest.TempPathFactory) -> Path:
    inside = SubSpec(to_srt(TRUTH), "srt", "eng", default=True)
    path = tmp_path_factory.mktemp("film") / "film.mkv"
    return make_media(path, duration=TRUTH[-1].end + 2, audio=[AudioSpec("eng")], subtitles=[inside])


@pytest.fixture
def site() -> FakeOpenSubtitles:
    return FakeOpenSubtitles([candidate()], content=to_srt(SWEDISH).encode())


@pytest.fixture
def shelf(
    tmp_path: Path, site: FakeOpenSubtitles, film: Path, caplog: pytest.LogCaptureFixture
) -> Iterator[Shelf]:
    films = tmp_path / "films"
    (films / NAME).mkdir(parents=True)
    shutil.copy2(film, films / NAME / f"{NAME}.mkv")
    config = replace(config_in(tmp_path), opensubtitles_key="key")
    with signed_in(config, connect=site.connect) as client:
        sessions = sessions_of(client)
        root = add_root(sessions, films)
        with sessions.begin() as db:
            db.execute(update(Root).values(allowed_place=os.fsencode(films.resolve())))
            scan = request_scan(db, root, Actor.OWNER).id
        run_scan(sessions, scan, stop=lambda: False)
        with sessions.begin() as db:
            file = db.scalars(select(MediaFile)).one()
            title = MediaTitle(
                kind=TitleKind.MOVIE, name="The Matrix", year=1999, imdb_id="tt0133093",
                search_name="the matrix", sort_name="matrix",
            )  # fmt: skip
            db.add(title)
            db.flush()
            db.add(MediaFileTitle(media_file_id=file.id, title_id=title.id))
            file.identity = Identity.KNOWN
            profile = db.scalars(select(Profile)).one()
            save_policy(
                db, profile.id, Policy((Rule("sv", ("sv",)), Rule("es", ("es", "es-419")))), version=1
            )
            id = file.id
        shelf = Shelf(client, site, films, id)
        shelf.ask("PUT", "/providers/opensubtitles", {"user_name": "ann", "password": site.accepted})
        shelf.settle()
        yield shelf
        assert str(tmp_path) not in "".join(shelf.answers)
        assert str(tmp_path) not in logged(caplog)


@pytest.fixture
def quick(monkeypatch: pytest.MonkeyPatch) -> Callable[[SyncResult], None]:
    """The language is found in this process, and the timing is what the test says."""
    said = [IN_SYNC]
    monkeypatch.setattr(Checkers, "detect", lambda _, content: detect_language(content))
    monkeypatch.setattr(run, "check_timing", lambda *_, **__: said[0])
    return lambda result: said.__setitem__(0, result)


def coverage(shelf: Shelf) -> dict[str, str]:
    with sessions_of(shelf.client)() as db:
        return {row.language: str(row.status) for row in db.scalars(select(Coverage))}


def test_the_way_through(shelf: Shelf) -> None:
    shelf.site.content = to_srt(shift(SWEDISH, 3)).encode()
    before = snapshot(shelf.video)
    assert coverage(shelf)["sv"] == "missing"
    asked = shelf.request()
    assert (asked["state"], asked["file_id"], asked["language"]) == ("waiting", shelf.file, "sv")
    done = shelf.work()
    assert (done["id"], done["state"], done["error"]) == (asked["id"], "saved", None)
    assert (done["path"], done["can_undo"]) == (f"{NAME}/{NAME}.sv.srt", True)
    assert done["timing"]["verdict"] == "corrected"
    assert done["timing"]["reference"] == "subtitle"
    assert done["timing"]["offset"] == pytest.approx(-3, abs=0.2)
    [(name, content)] = shelf.beside.items()
    assert name == f"{NAME}.sv.srt"
    assert max(start_errors(content, SWEDISH)) < 0.5
    assert snapshot(shelf.video) == before
    with sessions_of(shelf.client)() as db:
        assert len(db.scalars(select(Scan)).all()) == 1
        assert db.scalars(select(SubtitleFile)).one().path == done["path"]
        assert db.scalars(select(Download)).one().content is None
    shelf.settle()
    assert coverage(shelf)["sv"] == "external"
    assert shelf.events() == [("subtitle_saved", done["path"])]
    with sessions_of(shelf.client)() as db:
        detail = db.scalars(select(Event)).one().detail
    assert (detail["timing"], detail["compared_with"]) == ("corrected", "subtitle")
    assert detail["offset"] == done["timing"]["offset"]
    with sessions_of(shelf.client).begin() as db:
        scan = request_scan(db, 1, Actor.OWNER).id
    run_scan(sessions_of(shelf.client), scan, stop=lambda: False)
    assert len(shelf.events()) == 1
    assert shelf.site.fetched == ["11"]


@pytest.mark.usefixtures("quick")
@pytest.mark.parametrize(
    ("content", "error"),
    [
        (b"x" * 5_000_001, "too_large"),
        (to_srt([Cue(n, n + 0.5, "x") for n in range(20_001)]).encode(), "too_large"),
        (to_srt([*TRUTH, Cue(900, 901, "x" * 5_001)]).encode(), "too_large"),
        (b"", "empty"),
        (b"\xef\xbb\xbf \r\n", "empty"),
        (b"\n <!DOCTYPE html><html><body>" + to_srt(TRUTH).encode(), "web_page"),
        (b"PK\x03\x04" + to_srt(TRUTH).encode(), "archive"),
        (b"Rar!\x1a\x07\x00", "archive"),
        (b"7z\xbc\xaf\x27\x1c", "archive"),
        (b"\x1f\x8b\x08\x00", "archive"),
        (b"\x00\x01\x02" * 100, "not_subtitle"),
        (b"Only some words.\n" * 50, "not_subtitle"),
        (b"{1}{100}Frames\n" * 50, "not_subtitle"),
        (to_srt(TRUTH[:4]).encode(), "too_few_lines"),
        (to_srt([Cue(5, 5, "x")] * 50).encode(), "too_few_lines"),
        (to_srt([*TRUTH, *[Cue(5, 5, "x")] * 20_000]).encode(), "too_large"),
    ],
    ids=lambda value: value if isinstance(value, str) else "",
)
def test_what_is_no_subtitle_is_refused(shelf: Shelf, content: bytes, error: str) -> None:
    shelf.site.content = content
    done = shelf.fetch()
    assert (done["state"], done["error"], done["can_undo"]) == ("refused", error, False)
    assert shelf.beside == {}
    assert shelf.events() == []


@pytest.mark.parametrize(
    "text",
    [
        "1\n00:00:01,000 --> " * 200_000,
        ("<" * 4_000 + "\n") * 1_000,
        ("{" * 4_000 + "\n") * 1_000,
        ("9" * 4_000 + ":00:01,000 --> 00:00:02,000\n") * 1_000,
        "\n" * 4_900_000,
        "1\n00:00:01,000 --> 00:00:02,000\n" * 19_000 + " \t" * 2_000,
        ("Dialogue: " + "0:00:01.00," * 400 + "\n") * 1_000,
    ],
)
def test_hostile_text_takes_little_time(text: str) -> None:
    before = os.times()
    with suppress(run.Ended):
        run.read_subtitle(text.encode())
    after = os.times()
    assert after.user - before.user < 5


@pytest.mark.usefixtures("quick")
def test_the_ending_comes_from_the_content(shelf: Shelf) -> None:
    shelf.site.content = to_ass(SWEDISH).encode()
    assert shelf.fetch()["state"] == "saved"
    assert shelf.beside == {f"{NAME}.sv.ass": shelf.site.content}


@pytest.mark.usefixtures("quick")
@pytest.mark.parametrize(
    ("found", "name"),
    [
        (candidate(language="es"), "es"),
        (candidate(language="es-419"), "es-419"),
        (candidate(language="es-ES"), "es-ES.es"),
        (candidate(language="es", hearing_impaired=True), "es.sdh"),
        (candidate(language="es", forced=True, hearing_impaired=True), "es.forced"),
    ],
)
def test_the_name_says_what_the_provider_stated(shelf: Shelf, found: Candidate, name: str) -> None:
    """A region that is not stated is no reason to ask."""
    shelf.site.candidates = [found]
    shelf.site.content = to_srt(translate_cues(TRUTH, "es", seed=3)).encode()
    done = shelf.fetch()
    assert (done["state"], done["question"]) == ("saved", None)
    assert list(shelf.beside) == [f"{NAME}.{name}.srt"]


@pytest.mark.usefixtures("quick")
def test_nothing_the_provider_says_becomes_a_path(shelf: Shelf) -> None:
    shelf.site.candidates = [candidate(language="sv-../../x", release="../../release", file_name="../a.srt")]
    shelf.fetch(language="sv")
    assert list(shelf.beside) == [f"{NAME}.sv.srt"]


@pytest.mark.usefixtures("quick")
def test_another_language_is_asked_about(shelf: Shelf) -> None:
    shelf.site.content = to_srt(TRUTH).encode()
    done = shelf.fetch()
    assert (done["state"], done["question"]) == ("asking", "other_language")
    assert done["detected"]["language"] == "en"
    assert shelf.beside == {}
    done = shelf.answer(done["id"], "save")
    assert (done["state"], done["question"]) == ("saved", "other_language")
    assert shelf.beside == {f"{NAME}.sv.srt": shelf.site.content}


@pytest.mark.usefixtures("quick")
def test_a_mixture_of_languages_is_asked_about(shelf: Shelf) -> None:
    """The library would send this file to review."""
    shelf.site.content = to_srt([*TRUTH[:70], *SWEDISH[70:]]).encode()
    done = shelf.fetch()
    assert done["detected"]["reason"] == "mixed"
    assert (done["state"], done["question"]) == ("asking", "mixed_languages")
    assert shelf.beside == {}


@pytest.mark.usefixtures("quick")
def test_an_unknown_language_is_said_and_stops_nothing(shelf: Shelf) -> None:
    shelf.site.content = to_srt([Cue(n * 3, n * 3 + 1, "Ja.") for n in range(1, 9)]).encode()
    done = shelf.fetch()
    assert (done["state"], done["detected"]["language"]) == ("saved", None)
    assert done["detected"]["reason"] == "too_short"


def test_timing_that_cannot_be_confirmed(shelf: Shelf, quick: Callable[[SyncResult], None]) -> None:
    quick(UNSURE)
    shelf.site.content = "\ufeff".encode() + to_srt(shift(SWEDISH, 3)).replace("\n", "\r\n").encode()
    done = shelf.fetch()
    assert (done["state"], done["question"]) == ("asking", "timing_unconfirmed")
    assert (done["timing"]["verdict"], done["timing"]["reference"]) == ("unconfirmed", "audio")
    done = shelf.answer(done["id"], "save")
    assert (done["state"], done["timing"]["verdict"]) == ("saved", "unconfirmed")
    assert shelf.beside == {f"{NAME}.sv.srt": shelf.site.content}
    shelf.refused("POST", f"/downloads/{done['id']}/answer", {"answer": "save"}, 409, "nothing_asked")


MOVED = to_srt(shift(SWEDISH, 3)).encode()
SUGGESTING = replace(UNSURE, suggestion=Suggestion(3.0, 1.0, MOVED))


def test_a_likely_correction_is_offered_and_named(shelf: Shelf, quick: Callable[[SyncResult], None]) -> None:
    quick(SUGGESTING)
    done = shelf.fetch()
    assert (done["state"], done["question"]) == ("asking", "timing_unconfirmed")
    assert done["timing"]["suggestion"] == {"offset": 3.0, "scale": 1.0, "is_used": False}
    assert (done["timing"]["verdict"], done["timing"]["offset"]) == ("unconfirmed", None)
    done = shelf.answer(done["id"], "save_corrected")
    assert (done["state"], done["timing"]["verdict"]) == ("saved", "unconfirmed")
    assert done["timing"]["suggestion"]["is_used"] is True
    assert shelf.beside == {f"{NAME}.sv.srt": MOVED}
    with sessions_of(shelf.client)() as db:
        row = db.scalars(select(Download)).one()
        assert (row.content, row.corrected) == (None, None)
        detail = db.scalars(select(Event)).one().detail
    assert (detail["timing"], detail["suggestion"]) == ("unconfirmed", done["timing"]["suggestion"])


@pytest.mark.parametrize("answer", ["save", "discard"])
def test_a_likely_correction_is_never_taken_unasked(
    shelf: Shelf, quick: Callable[[SyncResult], None], answer: str
) -> None:
    quick(SUGGESTING)
    done = shelf.answer(shelf.fetch()["id"], answer)
    assert done["timing"]["suggestion"]["is_used"] is False
    assert shelf.beside == ({f"{NAME}.sv.srt": shelf.site.content} if answer == "save" else {})
    with sessions_of(shelf.client)() as db:
        assert db.scalars(select(Download)).one().corrected is None


def test_without_a_likely_correction_none_can_be_saved(
    shelf: Shelf, quick: Callable[[SyncResult], None]
) -> None:
    quick(UNSURE)
    done = shelf.fetch()
    assert done["timing"]["suggestion"] is None
    path = f"/downloads/{done['id']}/answer"
    shelf.refused("POST", path, {"answer": "save_corrected"}, 409, "nothing_suggested")
    assert shelf.work()["state"] == "asking"


NOT_CHECKED = {
    "verdict": "not_checked",
    "reference": None,
    "offset": None,
    "scale": None,
    "suggestion": None,
    "too_few_lines": False,
}


@pytest.mark.parametrize(
    ("setting", "same_file", "is_checked"),
    [
        ("always", True, True),
        ("unless_exact_file", True, False),
        ("unless_exact_file", False, True),
        ("never", True, False),
        ("never", False, False),
    ],
)
def test_the_owner_says_when_the_timing_is_checked(
    shelf: Shelf, monkeypatch: pytest.MonkeyPatch, setting: str, same_file: bool, is_checked: bool
) -> None:
    calls: list[int] = []
    monkeypatch.setattr(run, "check_timing", lambda *_, **__: calls.append(1) or UNSURE)
    shelf.site.candidates = [candidate(same_file=same_file)]
    shelf.ask("PATCH", "/settings", {"timing_check": setting})
    done = shelf.fetch()
    assert len(calls) == is_checked
    if is_checked:
        assert (done["state"], done["question"]) == ("asking", "timing_unconfirmed")
        return
    assert (done["state"], done["question"], done["timing"]) == ("saved", None, NOT_CHECKED)
    assert shelf.beside == {f"{NAME}.sv.srt": shelf.site.content}
    with sessions_of(shelf.client)() as db:
        [detail] = [event.detail for event in db.scalars(select(Event)) if event.kind == "subtitle_saved"]
    assert (detail["timing"], "compared_with" in detail) == ("not_checked", False)


def test_the_language_is_checked_in_all_cases(shelf: Shelf) -> None:
    shelf.ask("PATCH", "/settings", {"timing_check": "never"})
    shelf.site.content = to_srt(TRUTH).encode()
    done = shelf.fetch()
    assert (done["state"], done["question"]) == ("asking", "other_language")
    assert done["timing"] == NOT_CHECKED


def test_the_setting_counts_when_the_check_would_begin(shelf: Shelf, monkeypatch: pytest.MonkeyPatch) -> None:
    def detect_and_change_it(_: object, content: bytes) -> Any:
        shelf.ask("PATCH", "/settings", {"timing_check": "never"})
        return detect_language(content)

    monkeypatch.setattr(Checkers, "detect", detect_and_change_it)
    assert shelf.fetch()["timing"]["verdict"] == "not_checked"


def test_the_limit_grows_with_the_video(shelf: Shelf, monkeypatch: pytest.MonkeyPatch) -> None:
    """Two texts and the sound are a pass over the file each."""
    limits: list[float] = []

    def note(*_: object, limit: float, **__: object) -> SyncResult:
        limits.append(limit)
        return IN_SYNC

    monkeypatch.setattr(run, "check_timing", note)
    shelf.fetch()
    assert limits == [3 * time_limit(shelf.video.stat().st_size)]


def test_a_correction_that_a_text_suggests_outlives_the_sound(
    film: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    likely = replace(UNSURE, reference=ReferenceKind.SUBTITLE, suggestion=Suggestion(2.0, 1.0, MOVED))
    results = {ReferenceKind.SUBTITLE: likely, ReferenceKind.AUDIO: UNSURE}
    monkeypatch.setattr(run, "check_sync", lambda _, reference, **__: results[reference.kind])
    assert timing(film, SWEDISH) == likely
    results[ReferenceKind.AUDIO] = IN_SYNC
    assert timing(film, SWEDISH) == IN_SYNC


def test_too_few_lines_cost_no_look_at_the_video(film: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*_: object, **__: object) -> None:
        raise AssertionError("the video was read")

    monkeypatch.setattr(run, "probe", fail)
    result = timing(film, SWEDISH[:99])
    assert (result.verdict, result.reference, result.reason) == (Verdict.REFUSED, None, TOO_FEW_LINES)


def test_what_is_discarded_leaves_nothing(shelf: Shelf, quick: Callable[[SyncResult], None]) -> None:
    quick(UNSURE)
    done = shelf.answer(shelf.fetch()["id"], "discard")
    assert (done["state"], done["error"]) == ("refused", "discarded")
    assert shelf.beside == {}
    with sessions_of(shelf.client)() as db:
        assert db.scalars(select(Download)).one().content is None


@pytest.fixture(scope="module")
def spoken(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, list[Cue]]:
    folder = tmp_path_factory.mktemp("spoken")
    cues = speak(make_cues("en", count=140, seed=1, start=20), "en", folder / "speech.wav")
    # Another film's text, which cannot confirm anything.
    wrong = SubSpec(to_srt(make_cues("en", count=140, seed=9, start=20)), "srt", "eng")
    audio = [AudioSpec("eng", source=folder / "speech.wav")]
    video = make_media(folder / "film.mkv", duration=cues[-1].end + 5, audio=audio, subtitles=[wrong])
    return video, cues


def timing(video: Path, cues: list[Cue]) -> SyncResult:
    return run.check_timing(video, to_srt(cues).encode(), "srt", cancel=threading.Event(), limit=100)


def test_the_text_in_the_video_comes_before_its_sound(film: Path, spoken: tuple[Path, list[Cue]]) -> None:
    result = timing(film, shift(SWEDISH, 2))
    assert (result.verdict, result.reference) == (Verdict.CORRECTED, ReferenceKind.SUBTITLE)
    video, cues = spoken
    result = timing(video, shift(cues, 4))
    assert (result.verdict, result.reference) == (Verdict.CORRECTED, ReferenceKind.AUDIO)
    result = timing(video, make_cues("en", count=140, seed=5, start=20))
    assert (result.verdict, result.reference) == (Verdict.REFUSED, ReferenceKind.AUDIO)


def test_a_check_of_the_timing_can_be_stopped(spoken: tuple[Path, list[Cue]]) -> None:
    stopping = threading.Event()
    stopping.set()
    video, cues = spoken
    with pytest.raises(run.Cancelled):
        run.check_timing(video, to_srt(cues).encode(), "srt", cancel=stopping, limit=100)


def change_video(shelf: Shelf) -> None:
    later(shelf.video)


def remove_video(shelf: Shelf) -> None:
    (shelf.films / "Other").mkdir()
    (shelf.films / "Other/Other.mkv").touch()
    shelf.video.rename(shelf.films / "gone")
    with sessions_of(shelf.client).begin() as db:
        db.add(MediaFile(root_id=1, raw_path=b"Other/Other.mkv", size=0, mtime_ns=0))


def scan_another(shelf: Shelf) -> None:
    with sessions_of(shelf.client).begin() as db:
        db.execute(update(MediaFile).values(version=MediaFile.version + 1))


def take_folder_away(shelf: Shelf) -> None:
    shelf.films.rename(shelf.films.with_name("away"))


def unmount(shelf: Shelf) -> None:
    take_folder_away(shelf)
    shelf.films.mkdir()


def lead_elsewhere(shelf: Shelf) -> None:
    take_folder_away(shelf)
    shelf.films.symlink_to("away")


def lead_title_elsewhere(shelf: Shelf) -> None:
    shelf.folder.rename(shelf.films / "moved")
    shelf.folder.symlink_to("moved")


def take_name(shelf: Shelf) -> None:
    (shelf.folder / f"{NAME}.sv.srt").write_bytes(b"mine")


def mark_away(shelf: Shelf) -> None:
    shelf.change_root(health=Health.UNRECOGNIZED)


def forbid(shelf: Shelf) -> None:
    shelf.change_root(allowed_place=None)


CHANGES = [
    (change_video, "video_changed"),
    (remove_video, "video_changed"),
    (scan_another, "video_changed"),
    (take_folder_away, "folder_away"),
    (unmount, "folder_away"),
    (mark_away, "folder_away"),
    (forbid, "not_allowed"),
    (lead_elsewhere, "not_allowed"),
    (lead_title_elsewhere, "not_allowed"),
    (take_name, "name_taken"),
]


@pytest.mark.usefixtures("quick")
@pytest.mark.parametrize(("change", "error"), CHANGES)
def test_what_changed_since_the_search_costs_no_download(
    shelf: Shelf, change: Callable[[Shelf], None], error: str
) -> None:
    shelf.request()
    change(shelf)
    done = shelf.work()
    assert (done["state"], done["error"]) == ("refused", error)
    assert shelf.site.fetched == []


@pytest.mark.parametrize(("change", "error"), CHANGES)
def test_what_changed_before_saving_is_refused(
    shelf: Shelf, quick: Callable[[SyncResult], None], change: Callable[[Shelf], None], error: str
) -> None:
    quick(UNSURE)
    id = shelf.fetch()["id"]
    change(shelf)
    before = {path: path.read_bytes() for path in shelf.films.parent.rglob("*.srt")}
    done = shelf.answer(id, "save")
    assert (done["state"], done["error"]) == ("saving" if error == "folder_away" else "refused", error)
    assert {path: path.read_bytes() for path in shelf.films.parent.rglob("*.srt")} == before
    assert shelf.events() == []


@pytest.mark.usefixtures("quick")
@pytest.mark.parametrize(
    ("code", "error"), [(errno.EACCES, "folder_not_permitted"), (errno.EROFS, "folder_read_only")]
)
def test_a_folder_that_refuses_costs_no_download(
    shelf: Shelf, monkeypatch: pytest.MonkeyPatch, code: int, error: str
) -> None:
    refuse_new_files(monkeypatch, code)
    done = shelf.fetch()
    assert (done["state"], done["error"]) == ("refused", error)
    assert shelf.site.fetched == []


def test_a_disk_that_is_full_by_then(
    shelf: Shelf, quick: Callable[[SyncResult], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    quick(UNSURE)
    id = shelf.fetch()["id"]
    refuse_new_files(monkeypatch, errno.ENOSPC)
    done = shelf.answer(id, "save")
    assert (done["state"], done["error"]) == ("refused", "disk_full")
    assert shelf.beside == {}


def test_a_name_that_is_too_long_costs_no_download(shelf: Shelf) -> None:
    long = shelf.folder / f"{'x' * 250}.mkv"
    shelf.video.rename(long)
    with sessions_of(shelf.client).begin() as db:
        db.execute(update(MediaFile).values(raw_path=os.fsencode(long.relative_to(shelf.films))))
    assert shelf.fetch()["error"] == "name_too_long"
    assert shelf.site.fetched == []


@pytest.mark.usefixtures("quick")
def test_the_same_result_twice_is_one_download(shelf: Shelf) -> None:
    first, second = shelf.request(), shelf.request()
    assert first["id"] == second["id"]
    assert shelf.work()["state"] == "saved"
    assert shelf.site.fetched == ["11"]
    assert shelf.request()["id"] != first["id"]


@pytest.mark.usefixtures("quick")
def test_a_second_result_for_the_same_name(shelf: Shelf) -> None:
    shelf.site.candidates.append(candidate("12"))
    shelf.request("11")
    shelf.request("12")
    shelf.work()
    newest, oldest = shelf.get("/downloads", file=shelf.file)["items"]
    assert (oldest["state"], newest["state"], newest["error"]) == ("saved", "refused", "name_taken")
    assert shelf.site.fetched == ["11"]


def test_an_unknown_result_is_searched_again(shelf: Shelf) -> None:
    body = {"search_id": "x", "result_id": "11"}
    shelf.refused("POST", "/downloads", body, 410, "search_again")
    assert shelf.get("/downloads", file=shelf.file)["items"] == []


@pytest.mark.usefixtures("quick")
@pytest.mark.parametrize("kind", list(FailureKind))
def test_what_the_provider_does_not_give(shelf: Shelf, kind: FailureKind) -> None:
    shelf.request()
    shelf.site.failure = ProviderFailure(kind, "failed", retry_after=600)
    done = shelf.work()
    assert (done["state"], done["error"]) == ("failed", kind)
    assert (done["retry_at"] is not None) is (kind is FailureKind.RATE_LIMIT)
    assert shelf.beside == {}


@pytest.mark.usefixtures("quick")
def test_an_unexpected_error_ends_one_download(shelf: Shelf, monkeypatch: pytest.MonkeyPatch) -> None:
    shelf.site.candidates.append(candidate("12"))
    shelf.request("11")
    shelf.request("12")
    real = run.read_subtitle
    calls: list[int] = []

    def fail(content: bytes) -> Any:
        calls.append(1)
        if len(calls) == 1:
            raise KeyError("x")
        return real(content)

    monkeypatch.setattr(run, "read_subtitle", fail)
    shelf.work()
    newest, oldest = shelf.get("/downloads", file=shelf.file)["items"]
    assert (oldest["state"], oldest["error"], newest["state"]) == ("failed", "unexpected", "saved")


def undo(shelf: Shelf, id: int, status: int = 200) -> Any:
    return shelf.ask("POST", f"/downloads/{id}/undo", status=status)


@pytest.mark.usefixtures("quick")
def test_undo_removes_what_was_saved(shelf: Shelf) -> None:
    other = shelf.folder / f"{NAME}.en.srt"
    mine = to_srt(TRUTH).encode()
    other.write_bytes(mine)
    id = shelf.fetch()["id"]
    shelf.settle()
    done = undo(shelf, id)
    assert (done["state"], done["can_undo"]) == ("undone", False)
    assert shelf.beside == {other.name: mine}
    shelf.settle()
    assert coverage(shelf)["sv"] == "missing"
    path = f"{NAME}/{NAME}.sv.srt"
    assert [event for event in shelf.events() if event[1] == path] == [
        ("subtitle_saved", path),
        ("subtitle_undone", path),
    ]
    shelf.refused("POST", f"/downloads/{id}/undo", None, 409, "nothing_to_undo")
    assert shelf.fetch()["state"] == "saved"


def edit(path: Path) -> None:
    path.write_bytes(path.read_bytes() + b"\n")


@pytest.mark.usefixtures("quick")
@pytest.mark.parametrize("change", [edit, Path.unlink])
def test_undo_leaves_what_was_changed(shelf: Shelf, change: Callable[[Path], None]) -> None:
    id = shelf.fetch()["id"]
    change(shelf.folder / f"{NAME}.sv.srt")
    before = shelf.beside
    shelf.refused("POST", f"/downloads/{id}/undo", None, 409, "changed_since")
    assert shelf.beside == before
    assert shelf.get("/downloads", file=shelf.file)["items"][0]["state"] == "saved"


@pytest.mark.usefixtures("quick")
@pytest.mark.parametrize(
    ("change", "error"),
    [(forbid, "not_allowed"), (mark_away, "folder_away"), (take_folder_away, "folder_away")],
)
def test_undo_needs_the_same_folder(shelf: Shelf, change: Callable[[Shelf], None], error: str) -> None:
    id = shelf.fetch()["id"]
    change(shelf)
    shelf.refused("POST", f"/downloads/{id}/undo", None, 409, error)


def test_unknown_downloads(shelf: Shelf) -> None:
    shelf.refused("POST", "/downloads/9/undo", None, 404, "not_found")
    shelf.refused("POST", "/downloads/9/answer", {"answer": "save"}, 404, "not_found")
    shelf.refused("GET", "/downloads?file=99", None, 404, "not_found")


@pytest.mark.usefixtures("quick")
def test_a_removed_library_folder_ends_its_downloads(shelf: Shelf) -> None:
    shelf.request()
    shelf.ask("DELETE", "/roots/1", status=204)
    service_of(shelf.client).downloads.work_off()
    assert shelf.site.fetched == []
    assert shelf.beside == {}


@pytest.mark.usefixtures("quick")
def test_the_thread_starts_and_stops_with_the_worker(shelf: Shelf) -> None:
    worker = service_of(shelf.client).worker
    worker.start()
    try:
        shelf.request()
        ended = threading.Event()
        for _ in range(400):
            if shelf.get("/downloads", file=shelf.file)["items"][0]["state"] == "saved":
                break
            ended.wait(0.05)
        assert list(shelf.beside) == [f"{NAME}.sv.srt"]
    finally:
        worker.stop()
    assert "downloads" not in {thread.name for thread in threading.enumerate()}


def put_back(shelf: Shelf) -> None:
    shelf.films.with_name("away").rename(shelf.films)


def go_on(shelf: Shelf) -> Any:
    """As after the wait before it looks again."""
    service_of(shelf.client).downloads._not_before.clear()
    return shelf.work()


def test_a_folder_that_is_away_costs_nothing_that_was_fetched(
    shelf: Shelf, quick: Callable[[SyncResult], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    def detect_and_lose_the_folder(_: object, content: bytes) -> Any:
        take_folder_away(shelf)
        return detect_language(content)

    monkeypatch.setattr(Checkers, "detect", detect_and_lose_the_folder)
    done = shelf.fetch()
    assert (done["state"], done["error"]) == ("checking", "folder_away")
    put_back(shelf)
    monkeypatch.setattr(Checkers, "detect", lambda _, content: detect_language(content))
    quick(UNSURE)
    done = go_on(shelf)
    assert (done["state"], done["error"]) == ("asking", None)
    take_folder_away(shelf)
    done = shelf.answer(done["id"], "save")
    assert (done["state"], done["error"]) == ("saving", "folder_away")
    put_back(shelf)
    done = go_on(shelf)
    assert (done["state"], done["error"]) == ("saved", None)
    assert shelf.site.fetched == ["11"]


def test_a_folder_that_stays_away_is_not_waited_for_longer_than_a_day(
    shelf: Shelf, quick: Callable[[SyncResult], None]
) -> None:
    quick(UNSURE)
    id = shelf.fetch()["id"]
    take_folder_away(shelf)
    assert shelf.answer(id, "save")["state"] == "saving"
    with sessions_of(shelf.client).begin() as db:
        db.execute(update(Download).values(asked_at=datetime.now(UTC) - timedelta(hours=25)))
    done = go_on(shelf)
    assert (done["state"], done["error"]) == ("refused", "folder_away")


def test_what_waits_for_a_folder_can_be_discarded(shelf: Shelf, quick: Callable[[SyncResult], None]) -> None:
    quick(UNSURE)
    id = shelf.fetch()["id"]
    take_folder_away(shelf)
    waiting = shelf.answer(id, "save")
    assert (waiting["is_active"], waiting["can_discard"]) == (True, True)
    done = shelf.answer(id, "discard")
    assert (done["state"], done["error"]) == ("refused", "discarded")
    assert (done["is_active"], done["can_discard"]) == (False, False)
    put_back(shelf)
    assert go_on(shelf)["error"] == "discarded"
    assert shelf.beside == {}


@pytest.mark.usefixtures("quick")
def test_what_is_discarded_while_it_is_checked_stays_so(
    shelf: Shelf, monkeypatch: pytest.MonkeyPatch
) -> None:
    id = shelf.request()["id"]

    def detect_and_discard(_: object, content: bytes) -> Any:
        shelf.ask("POST", f"/downloads/{id}/answer", {"answer": "discard"})
        return detect_language(content)

    monkeypatch.setattr(Checkers, "detect", detect_and_discard)
    done = shelf.work()
    assert (done["state"], done["error"]) == ("refused", "discarded")
    assert shelf.beside == {}


def forget_folder(shelf: Shelf) -> None:
    with sessions_of(shelf.client).begin() as db:
        db.execute(delete(Root))


@pytest.mark.usefixtures("quick")
@pytest.mark.parametrize(
    ("change", "error"), [(forbid, "not_allowed"), (scan_another, "video_changed"), (forget_folder, None)]
)
def test_what_changes_just_before_the_first_entry_of_the_journal(
    shelf: Shelf, monkeypatch: pytest.MonkeyPatch, change: Callable[[Shelf], None], error: str | None
) -> None:
    """After all was looked at, but before the file service begins."""
    downloads = service_of(shelf.client).downloads
    real = downloads._files.save

    def change_then_save(*args: Any) -> Any:
        change(shelf)
        return real(*args)

    monkeypatch.setattr(downloads._files, "save", change_then_save)
    shelf.request()
    downloads.work_off()
    assert shelf.beside == {}
    with sessions_of(shelf.client)() as db:
        ends = [(row.state, row.error_code, row.operation_id) for row in db.scalars(select(Download))]
    assert ends == ([("refused", error, None)] if error else [])


@pytest.mark.usefixtures("quick")
def test_a_limit_of_the_provider_holds_for_all_downloads(
    shelf: Shelf, monkeypatch: pytest.MonkeyPatch
) -> None:
    shelf.site.candidates += [candidate("12"), candidate("13")]
    shelf.request("11")
    shelf.request("12")
    calls = shelf.site.calls
    shelf.site.failure = ProviderFailure(FailureKind.RATE_LIMIT, "failed", retry_after=600)
    shelf.work()
    shelf.site.failure = None
    shelf.request("13")
    shelf.work()
    assert shelf.site.calls - calls == 2, "the first download, and the search for the third"
    newest, second, first = shelf.get("/downloads", file=shelf.file)["items"]
    assert [each["state"] for each in (first, second, newest)] == ["failed", "waiting", "waiting"]
    for each in (first, second, newest):
        wait = datetime.fromisoformat(each["retry_at"]) - datetime.now(UTC)
        assert wait == pytest.approx(timedelta(minutes=10), abs=timedelta(seconds=30))
    assert shelf.answer(newest["id"], "discard")["error"] == "discarded"
    now = account_module.monotonic()
    monkeypatch.setattr(account_module, "monotonic", lambda: now + 601)
    shelf.work()
    second = shelf.get("/downloads", file=shelf.file)["items"][1]
    assert (second["state"], second["retry_at"]) == ("saved", None)
    assert shelf.site.fetched == ["12"]


@pytest.mark.usefixtures("quick")
def test_a_busy_database_ends_only_this_download(shelf: Shelf, monkeypatch: pytest.MonkeyPatch) -> None:
    accounts = service_of(shelf.client).accounts
    shelf.request()

    def fail(*_: object) -> None:
        raise OperationalError("x", {}, Exception("database is locked"))

    with monkeypatch.context() as patch:
        patch.setattr(accounts, "_connection", fail)
        with suppress(OperationalError):
            shelf.work()
    done = shelf.work()
    assert (done["state"], done["error"]) == ("failed", "unexpected")
    assert shelf.fetch()["state"] == "saved"


@pytest.mark.usefixtures("quick")
def test_what_was_not_asked_for_yet_can_be_tried_again(shelf: Shelf, monkeypatch: pytest.MonkeyPatch) -> None:
    downloads = service_of(shelf.client).downloads
    shelf.request()

    def fail(*_: object) -> None:
        raise OperationalError("x", {}, Exception("database is locked"))

    with monkeypatch.context() as patch:
        patch.setattr(downloads, "_read", fail)
        with pytest.raises(OperationalError):
            downloads.work_off()
    assert shelf.work()["state"] == "saved"


@pytest.mark.usefixtures("quick")
def test_the_log_has_no_text_of_an_error(
    shelf: Shelf, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def fail(content: bytes) -> Any:
        raise RuntimeError(f"cannot read {shelf.video}")

    monkeypatch.setattr(run, "read_subtitle", fail)
    id = shelf.fetch()["id"]
    assert str(shelf.video) not in logged(caplog)
    [said] = [text for text in caplog.messages if "RuntimeError" in text]
    assert f"Download {id} failed" in said
    assert "_check" in said


@pytest.mark.usefixtures("quick")
def test_an_undo_that_was_held_up_is_noted_later(shelf: Shelf, monkeypatch: pytest.MonkeyPatch) -> None:
    id = shelf.fetch()["id"]
    downloads = service_of(shelf.client).downloads
    files = downloads._files
    with monkeypatch.context() as patch:
        patch.setattr(files, "undo", lambda *_: "unfinished_changes")
        patch.setattr(files, "outcome", lambda *_: "open")
        shelf.refused("POST", f"/downloads/{id}/undo", None, 409, "unfinished_changes")
        shelf.work()
    with sessions_of(shelf.client)() as db:
        row = db.get_one(Download, id)
        assert (row.state, row.undoing) == ("saved", True)
        operation = row.operation_id or ""
    # As when the files are recovered once the disk is there again.
    assert files.undo(1, shelf.films, shelf.films.resolve(), operation) is None
    assert shelf.work()["state"] == "undone"
    assert [kind for kind, _ in shelf.events()] == ["subtitle_saved", "subtitle_undone"]


@pytest.mark.usefixtures("quick")
def test_an_undo_is_left_to_the_request_that_makes_it(shelf: Shelf, monkeypatch: pytest.MonkeyPatch) -> None:
    id = shelf.fetch()["id"]
    downloads = service_of(shelf.client).downloads
    real = downloads._files.undo
    seen = []

    def look_then_undo(*args: Any) -> Any:
        downloads.work_off()
        with sessions_of(shelf.client)() as db:
            seen.append(db.get_one(Download, id).undoing)
        return real(*args)

    monkeypatch.setattr(downloads._files, "undo", look_then_undo)
    assert undo(shelf, id)["state"] == "undone"
    assert seen == [True]


@pytest.mark.usefixtures("quick")
def test_a_subtitle_with_another_ending_takes_no_name(shelf: Shelf) -> None:
    (shelf.folder / f"{NAME}.sv.ass").write_bytes(b"mine")
    assert shelf.fetch()["state"] == "saved"
    assert shelf.beside == {f"{NAME}.sv.ass": b"mine", f"{NAME}.sv.srt": shelf.site.content}


@pytest.mark.usefixtures("quick")
@pytest.mark.parametrize("change", [take_name, take_folder_away, scan_another, forget_folder])
def test_the_handle_of_a_download_that_ended_is_forgotten(
    shelf: Shelf, change: Callable[[Shelf], None]
) -> None:
    downloads = service_of(shelf.client).downloads
    shelf.request()
    assert len(downloads._found) == 1
    change(shelf)
    downloads.work_off()
    assert downloads._found == {}


@pytest.mark.usefixtures("quick")
def test_the_handle_of_a_download_that_waits_is_kept(shelf: Shelf) -> None:
    downloads = service_of(shelf.client).downloads
    shelf.site.candidates.append(candidate("12"))
    shelf.request("11")
    shelf.request("12")
    shelf.site.failure = ProviderFailure(FailureKind.RATE_LIMIT, "failed", retry_after=600)
    shelf.work()
    assert len(downloads._found) == 1
    forget_folder(shelf)
    downloads.work_off()
    assert downloads._found == {}
