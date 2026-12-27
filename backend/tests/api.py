"""The API in the test's own process, without a port and without the worker's thread."""

import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.routing import iter_route_contexts
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from submon.api.app import create_app
from submon.api.service import Service
from submon.config import Config
from submon.downloads.accounts import Connect
from submon.downloads.permission import LibraryFiles
from submon.servers.plex_account import PlexHosts

ORIGIN = "http://submon.lan"
NO_PLEX = PlexHosts("http://127.0.0.1:1", "http://127.0.0.1:1")
"""So that no test can reach the real one."""
PASSWORD = "correct horse battery"  # noqa: S105


def config_in(folder: Path, *, web: Path | None = None) -> Config:
    return Config(folder=folder / "config", port=8383, web=web)


def browser(app: FastAPI, *, origin: str = ORIGIN, address: str = "192.0.2.1") -> TestClient:
    """Another one for the same app has its own cookies. Only the first one is entered with `with`."""
    return TestClient(
        app, base_url=origin, headers={"Origin": origin}, client=(address, 50000), follow_redirects=False
    )


@contextmanager
def running(
    config: Config, plex: PlexHosts = NO_PLEX, connect: Connect | None = None
) -> Iterator[TestClient]:
    """Before a password is set."""
    files = LibraryFiles(config.journals)
    with browser(create_app(config, files=files, worker=False, plex=plex, connect=connect)) as client:
        wait_until_ready(client)
        yield client


@contextmanager
def signed_in(
    config: Config, plex: PlexHosts = NO_PLEX, connect: Connect | None = None
) -> Iterator[TestClient]:
    with running(config, plex, connect) as client:
        assert client.post("/api/v1/setup", json={"password": PASSWORD}).status_code == 200
        yield client


def wait_until_ready(client: TestClient) -> None:
    deadline = time.monotonic() + 30
    while (answer := client.get("/readyz")).status_code != 200:
        assert answer.json()["error"]["code"] == "starting", answer.text
        assert time.monotonic() < deadline
        time.sleep(0.01)


def service_of(client: TestClient) -> Service:
    service: Service = client.app.state.service  # type: ignore[attr-defined]
    return service


def sessions_of(client: TestClient) -> sessionmaker[Session]:
    return service_of(client).sessions


def api_routes(app: FastAPI) -> set[tuple[str, str]]:
    found = set()
    for route in iter_route_contexts(app.routes):
        if (route.path or "").startswith("/api"):
            # A route that names no methods, such as a mounted app, answers all of them.
            found |= {(method, route.path or "") for method in route.methods or {"GET", "POST"}}
    return found
