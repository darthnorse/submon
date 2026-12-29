"""A correction that is only likely for one episode, and confirmed for another of the same release."""

import shutil
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy import select

from api import service_of, sessions_of
from gen.subtitles import to_srt
from shelf import SWEDISH, UNSURE, Shelf, candidate
from submon.db.models import Actor, Download, Episode, Identity, MediaFile, MediaFileTitle, MediaTitle, Root
from submon.downloads import run
from submon.downloads.siblings import confirmed_by_another
from submon.kinds import MediaKind as TitleKind
from submon.library.scan import run_scan
from submon.providers.base import MediaKind, VideoQuery, Work
from submon.sync.service import ReferenceKind, Suggestion, SyncResult, Verdict
from submon.worker.schedule import request_scan

SPEED = 25 / 23.976
FIXED = to_srt(SWEDISH).encode()
VIDEO = "1080p.AMZN.WEB-DL.DDP5.1.H.264-ONE"
TEXT = "2160p.PCOK.WEB-DL.DDP5.1.H.265-TWO"
CONFIRMED = SyncResult(
    Verdict.CORRECTED, ReferenceKind.SUBTITLE, "corrected", 0.95, -2.4, SPEED, content=FIXED
)
LIKELY = replace(UNSURE, suggestion=Suggestion(-2.5, SPEED, FIXED))


@pytest.fixture
def season(shelf: Shelf, quick: object, monkeypatch: pytest.MonkeyPatch) -> Callable[..., dict[int, Any]]:
    """Gets the Swedish subtitles of episodes. Each has a result of the timing, and the names can differ."""

    def get(
        timings: dict[int, SyncResult], names: dict[int, str], texts: dict[int, str], *, below: str = "Show"
    ) -> dict[int, Any]:
        folder = shelf.films / below
        folder.mkdir(parents=True)
        for number in timings:
            name = f"Show.S01E{number:02}.Name.{number}.{names.get(number, VIDEO)}.mkv"
            shutil.copy2(shelf.video, folder / name)
        sessions = sessions_of(shelf.client)
        with sessions.begin() as db:
            scan = request_scan(db, db.scalars(select(Root.id)).one(), Actor.OWNER).id
        run_scan(sessions, scan, stop=lambda: False)
        with sessions.begin() as db:
            show = MediaTitle(
                kind=TitleKind.SERIES, name="Show", imdb_id="tt77", search_name="show", sort_name="show"
            )
            db.add(show)
            db.flush()
            for file in db.scalars(select(MediaFile).where(MediaFile.id != shelf.file)):
                number = int(file.path.partition("S01E")[2][:2])
                episode = Episode(title_id=show.id, season=1, number=number, name=None)
                db.add(episode)
                db.flush()
                db.add(MediaFileTitle(media_file_id=file.id, title_id=show.id, episode_id=episode.id))
                file.identity = Identity.KNOWN
            id = show.id
        shelf.settle()

        def search(video: VideoQuery, *_: object, **__: object) -> list[Any]:
            number = video.episode or 0
            work = Work(MediaKind.EPISODE, "Show", imdb_id="tt77", season=1, episode=number)
            release = f"Show.S01E{number:02}.Other.Name.{number}.{texts.get(number, TEXT)}"
            return [replace(candidate(f"sv{number}", release=release), work=work)]

        monkeypatch.setattr(shelf.site, "search", search)
        monkeypatch.setattr(
            run, "check_timing", lambda video, *_, **__: timings[int(str(video).partition("S01E")[2][:2])]
        )
        asked = {"titles": [id], "season": 1, "languages": ["sv"], "most": len(timings)}
        batch = shelf.ask("POST", "/batches", asked, status=202)["id"]
        for _ in range(3):
            service_of(shelf.client).downloads.work_off()
            shelf.settle()
        listed = shelf.get(f"/batches/{batch}/items")["items"]
        return {each["place"]["episode"]: each for each in listed}

    return get


@pytest.mark.parametrize("likely", [1, 2])
def test_the_same_correction_is_used_for_both(
    season: Callable[..., dict[int, Any]], shelf: Shelf, likely: int
) -> None:
    done = season({likely: LIKELY, 3 - likely: CONFIRMED}, {}, {})
    assert {number: each["outcome"] for number, each in done.items()} == {1: "saved", 2: "saved"}
    timing = done[likely]["download"]["timing"]
    assert (timing["verdict"], timing["suggestion"]["like_another"]) == ("unconfirmed", True)
    assert done[likely]["download"]["question"] is None
    saved = [path.read_bytes() for path in (shelf.films / "Show").glob("*.sv.srt")]
    assert saved == [FIXED, FIXED]


@pytest.mark.parametrize(
    ("other", "names", "texts"),
    [
        (replace(CONFIRMED, offset=-3.0), {}, {}),
        (replace(CONFIRMED, scale=1.0), {}, {}),
        (LIKELY, {}, {}),
        (CONFIRMED, {2: "1080p.NF.WEB-DL.DDP5.1.H.264-ONE"}, {}),
        (CONFIRMED, {}, {2: "1080p.BluRay.DDP5.1.H.265-TWO"}),
        (CONFIRMED, {1: "1080p", 2: "1080p"}, {}),
        (CONFIRMED, {}, {1: f"{TEXT}.AB1", 2: f"{TEXT}.CD2"}),
    ],
    ids=["shift", "speed", "not confirmed", "video", "subtitle", "says too little", "end of the name"],
)
def test_another_one_says_nothing(
    season: Callable[..., dict[int, Any]], other: SyncResult, names: dict[int, str], texts: dict[int, str]
) -> None:
    assert season({1: LIKELY, 2: other}, names, texts)[1]["outcome"] == "asking"


def test_what_the_owner_undid_confirms_nothing(season: Callable[..., dict[int, Any]], shelf: Shelf) -> None:
    done = season({1: replace(LIKELY, suggestion=None), 2: CONFIRMED}, {}, {})
    shelf.ask("POST", f"/downloads/{done[2]['download']['id']}/undo")
    assert not is_confirmed(shelf, done)


def is_confirmed(shelf: Shelf, done: dict[int, Any]) -> bool:
    with sessions_of(shelf.client)() as db:
        row = db.get_one(Download, done[1]["download"]["id"])
        row.sync = run.told_of(LIKELY)
        return confirmed_by_another(db, row)


def test_a_folder_that_names_the_resolution(season: Callable[..., dict[int, Any]]) -> None:
    done = season({1: LIKELY, 2: CONFIRMED}, {}, {}, below="Show.S01.1080p.AMZN.WEB-DL.DDP5.1.H.264-ONE")
    assert done[1]["outcome"] == "saved"


@pytest.mark.parametrize("change", ["nothing", "replaced", "gone", "same episode", "own replaced"])
def test_only_another_episode_that_is_still_there_confirms(
    season: Callable[..., dict[int, Any]], shelf: Shelf, change: str
) -> None:
    done = season({1: replace(LIKELY, suggestion=None), 2: CONFIRMED}, {}, {})
    with sessions_of(shelf.client).begin() as db:
        first, second = (db.get_one(MediaFile, done[number]["file_id"]) for number in (1, 2))
        if change == "replaced":
            second.version += 1
        elif change == "own replaced":
            first.version += 1
        elif change == "gone":
            second.missing_since = datetime.now(UTC)
        elif change == "same episode":
            links = db.scalars(select(MediaFileTitle).where(MediaFileTitle.media_file_id == first.id))
            [link] = links
            db.add(
                MediaFileTitle(media_file_id=second.id, title_id=link.title_id, episode_id=link.episode_id)
            )
    assert is_confirmed(shelf, done) is (change == "nothing")


def test_what_the_owner_moved_confirms_nothing(season: Callable[..., dict[int, Any]], shelf: Shelf) -> None:
    done = season({1: replace(LIKELY, suggestion=None), 2: CONFIRMED}, {}, {})
    with sessions_of(shelf.client).begin() as db:
        row = db.get_one(Download, done[2]["download"]["id"])
        row.sync = (row.sync or {}) | {"moved": 1.3}
    assert not is_confirmed(shelf, done)
