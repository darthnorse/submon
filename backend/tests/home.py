"""A signed-in owner with a fake media server and the folders it lists."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from api import NO_PLEX, config_in, service_of, sessions_of, signed_in
from fake_media_server import (
    TOKEN,
    FakeEpisode,
    FakeLibrary,
    FakeMediaServer,
    FakeTitle,
    serving,
)
from gen.library import make_library
from submon.db.models import (
    MediaServer,
    Scan,
    ScanState,
)
from submon.library.scan import run_scan
from submon.servers.plex_account import PlexHosts

API = "/api/v1"
FILMS = tuple(f"Film {n}/Film {n}.mkv" for n in range(10))
OTHER_TOKEN = "an0ther-T0ken"  # noqa: S105


def films(names: tuple[str, ...] = FILMS, folder: str = "/data/films", id: str = "1") -> FakeLibrary:
    titles = [FakeTitle(f"{id}-{n}", name, files=(f"{folder}/{name}",)) for n, name in enumerate(names)]
    return FakeLibrary(id, "Films", "movie", (folder,), titles)


def shows() -> FakeLibrary:
    episodes = [FakeEpisode(f"e{n}", 1, n, ("",), (f"/data/shows/A/{n}.mkv",)) for n in range(4)]
    return FakeLibrary("2", "Shows", "series", ("/data/shows",), [FakeTitle("20", "A", episodes=episodes)])


@dataclass
class Owner:
    client: TestClient

    def __post_init__(self) -> None:
        self.answers: list[str] = []

    def ask(self, method: str, path: str, body: object = None, *, status: int = 200, **query: object) -> Any:
        answer = self.client.request(method, f"{API}{path}", json=body, params=query or None)
        self.answers.append(answer.text)
        assert answer.status_code == status, answer.text
        return answer.json() if answer.content else None

    def get(self, path: str, **query: object) -> Any:
        return self.ask("GET", path, **query)

    def refused(self, method: str, path: str, body: object, status: int, code: str, **query: object) -> str:
        error = self.ask(method, path, body, status=status, **query)["error"]
        assert error["code"] == code, error
        return str(error["message"])


@dataclass
class Home(Owner):
    fake: FakeMediaServer
    media: Path

    def connect(self) -> int:
        id: int = self.ask("POST", "/servers", self.server(), status=201)["id"]
        return id

    def server(self, **values: object) -> dict[str, object]:
        return {"kind": self.fake.kind, "address": self.fake.address, "token": TOKEN} | values

    def folder(self, **values: object) -> dict[str, object]:
        chosen = {"server_id": 1, "library_id": "1", "server_folder": "/data/films"}
        return chosen | {"path": str(self.media / "films")} | values

    def add(self, **values: object) -> int:
        id: int = self.ask("POST", "/roots", self.folder(**values), status=201)["id"]
        return id

    def scan(self) -> None:
        """What the worker does with the scans that wait."""
        with sessions_of(self.client)() as db:
            waiting = db.scalars(select(Scan.id).where(Scan.state == ScanState.QUEUED)).all()
        for scan in waiting:
            run_scan(sessions_of(self.client), scan, stop=lambda: False)


@contextmanager
def at_home(
    tmp_path: Path,
    kind: str = "jellyfin",
    libraries: list[FakeLibrary] | None = None,
    plex: PlexHosts = NO_PLEX,
) -> Iterator[Home]:
    """With other `libraries`, the test makes their files below `media`."""
    media = tmp_path / "media"
    if libraries is None:
        libraries = [films(), shows()]
        make_library(media / "films", {name: name.encode() for name in FILMS})
        make_library(media / "tv", {f"A/{n}.mkv": b"%d" % n for n in range(4)})
    config = replace(config_in(tmp_path), media=media)
    with serving(FakeMediaServer(kind, libraries)) as fake, signed_in(config, plex) as client:
        found = Home(client, fake, media)
        yield found
        assert not any(TOKEN in text or OTHER_TOKEN in text for text in found.answers)


def stored(home: Home) -> MediaServer | None:
    with sessions_of(home.client)() as db:
        return db.scalars(select(MediaServer)).one_or_none()


def logged(caplog: pytest.LogCaptureFixture) -> str:
    """All of the test until now. After its end, `caplog.text` has only what came later."""
    records = [record for phase in ("setup", "call") for record in caplog.get_records(phase)]
    return "\n".join(caplog.handler.format(record) for record in records)


def read_server(home: Home) -> None:
    """What the worker does with the media server."""
    service_of(home.client).worker._ask_server()
