"""One film in a library folder, and a provider of subtitles. Its fixtures are in conftest.py."""

import os
import shutil
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select, update

from api import config_in, service_of, sessions_of, signed_in
from fakes import FakeOpenSubtitles
from gen.media import AudioSpec, SubSpec, make_media
from gen.subtitles import make_cues, to_srt, translate_cues
from home import Owner, logged
from library_db import add_root
from submon.db.models import (
    Actor,
    Event,
    Identity,
    MediaFile,
    MediaFileTitle,
    MediaTitle,
    Profile,
    Root,
)
from submon.downloads import run
from submon.downloads.accounts import Account
from submon.kinds import MediaKind as TitleKind
from submon.language import detect_language
from submon.library.languages import pending_checks, save_check
from submon.library.scan import run_scan
from submon.library.tracks import pending_probes, read_tracks, save_probe
from submon.media import probe
from submon.profiles.coverage import refresh, save_policy
from submon.profiles.model import Policy, Rule
from submon.providers.base import Candidate, MediaKind, Work
from submon.sync.service import ReferenceKind, SyncResult, Verdict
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
        result = id if ":" in id else f"opensubtitlescom:{id}"
        return self.ask("POST", "/downloads", {"search_id": search["id"], "result_id": result}, status=status)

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


def account_of(shelf: Shelf, site: str = "opensubtitlescom") -> Account:
    return service_of(shelf.client).sites.account(site)


def end_waits(shelf: Shelf) -> None:
    """As if the time had come for all that a site wanted to wait for."""
    for account in service_of(shelf.client).sites:
        account._pauses.clear()
        account._rests = {what: (times, 0.0) for what, (times, _) in account._rests.items()}
        account._left = None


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
    with signed_in(config, sites=site.sites) as client:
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
        shelf.ask("PUT", "/providers/opensubtitlescom", {"user_name": "ann", "secret": site.accepted})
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
