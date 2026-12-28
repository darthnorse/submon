"""The Docker image and compose.yaml, as somebody installs them. Needs Docker and FFmpeg:

    uv run pytest tests/check_image.py

The variable SUBMON_IMAGE names an image to test instead of building one.

A plain `pytest` leaves it out because of its name: building the image takes minutes and needs the internet.
"""

import fnmatch
import json
import os
import subprocess
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx2
import pytest

from api import PASSWORD
from fake_media_server import TOKEN
from gen.library import die_hard
from home import Owner
from image_media_server import PORT

pytestmark = pytest.mark.timeout(1800)

ROOT = Path(__file__).parents[2]
NAME = f"submon-t16-{os.getpid()}"
IMAGE = "submon-t16"
ZONE = "America/New_York"


def docker(*arguments: str | Path, **environment: str) -> str:
    done = subprocess.run(
        ["docker", *arguments], capture_output=True, text=True, env=os.environ | environment
    )
    assert done.returncode == 0, f"{arguments}\n{done.stdout}\n{done.stderr}"
    return done.stdout.strip()


@pytest.fixture(scope="module")
def image() -> str:
    if given := os.environ.get("SUBMON_IMAGE"):
        return given
    docker("build", "--tag", IMAGE, ROOT)
    return IMAGE


@pytest.fixture(scope="module")
def media(tmp_path_factory: pytest.TempPathFactory) -> Path:
    # Docker's user must get in, and pytest keeps its own folders private.
    folder = tmp_path_factory.mktemp("library") / "media"
    die_hard(folder / "films")
    return folder


@pytest.fixture
def internal() -> Iterator[str]:
    """A network that leads nowhere else."""
    docker("network", "create", "--internal", NAME)
    yield NAME
    docker("network", "rm", NAME)


@pytest.fixture
def config() -> Iterator[str]:
    docker("volume", "create", NAME)
    yield NAME
    docker("volume", "rm", NAME)


@contextmanager
def container(name: str, *arguments: str | Path) -> Iterator[str]:
    try:
        docker("run", "--detach", "--name", name, *arguments)
        yield name
    finally:
        docker("rm", "--force", name)


def state(name: str) -> dict[str, Any]:
    found: dict[str, Any] = json.loads(docker("inspect", name))[0]
    return found


def wait_until(name: str, ready: Callable[[], bool], limit: float = 60) -> None:
    deadline = time.monotonic() + limit
    while not ready():
        assert time.monotonic() < deadline, docker("logs", name)
        time.sleep(0.2)


def answers(address: str) -> bool:
    try:
        return httpx2.get(f"{address}/readyz").status_code == 200
    except httpx2.TransportError:
        return False


@contextmanager
def browser(name: str, cookies: dict[str, str] | None = None) -> Iterator[Owner]:
    [network] = state(name)["NetworkSettings"]["Networks"].values()
    address = f"http://{network['IPAddress']}:8383"
    wait_until(name, lambda: answers(address))
    with httpx2.Client(base_url=address, headers={"Origin": address}, cookies=cookies, timeout=60) as client:
        yield Owner(client)  # type: ignore[arg-type]


def statuses(owner: Owner) -> dict[str, dict[str, str]]:
    return {
        title["name"]: {each["language"]: each["status"] for each in title["languages"]}
        for title in owner.get("/titles")["items"]
    }


COMPLETE = {"Die Hard": {"en": "embedded", "es": "embedded", "sv": "external"}}


def test_a_library_on_a_network_with_only_the_media_server(
    image: str, media: Path, internal: str, config: str
) -> None:
    fake, submon = f"{NAME}-media", f"{NAME}-submon"
    beside = ("--network", internal)
    script = ("--entrypoint", "python", image, "/tests/image_media_server.py")
    safely = ("--read-only", "--user", "1234:1234", "--cap-drop", "ALL", "--env", f"TZ={ZONE}")
    mounts = ("--volume", f"{config}:/config", "--volume", f"{media}:/media:ro")
    with (
        container(fake, *beside, "--volume", f"{ROOT}/backend/tests:/tests:ro", *script),
        container(submon, *beside, *safely, *mounts, image),
    ):
        assert docker("exec", submon, "id", "-u") == "1234"
        assert docker("exec", submon, "date", "+%Z") in ("EST", "EDT")
        with browser(submon) as owner:
            owner.ask("POST", "/setup", {"password": PASSWORD})
            address = f"http://{fake}:{PORT}"
            server = owner.ask(
                "POST", "/servers", {"kind": "jellyfin", "address": address, "token": TOKEN}, status=201
            )
            [library] = owner.get(f"/servers/{server['id']}/libraries")["items"]
            [folder] = library["folders"]
            chosen = {"server_id": server["id"], "library_id": library["id"], "confirm": True}
            chosen |= {"server_folder": folder["server_folder"], "path": folder["suggestion"]["path"]}
            assert chosen["path"] == "/media/films"
            owner.ask("POST", "/roots", chosen, status=201)

            [profile] = owner.get("/profiles")["items"]
            wanted = {"en": ["en"], "es": ["es-419"], "sv": ["sv"]}
            rules = [
                {"language": language, "choices": choices, "required": True, "unless_audio": False}
                for language, choices in wanted.items()
            ]
            kept = ("name", "version", "count_text", "count_picture", "hearing_impaired")
            change = {name: profile[name] for name in kept} | {"rules": rules}
            owner.ask("PUT", f"/profiles/{profile['id']}", change)
            wait_until(submon, lambda: statuses(owner) == COMPLETE, limit=120)
            cookies = dict(owner.client.cookies)

        begin = time.monotonic()
        docker("stop", "--time", "60", submon)
        assert time.monotonic() - begin < 20
        assert state(submon)["State"]["ExitCode"] == 0, docker("logs", submon)
        assert "Traceback" not in docker("logs", submon)

        docker("start", submon)
        with browser(submon, cookies) as owner:
            assert statuses(owner) == COMPLETE
            [again] = owner.get("/servers")["items"]
            assert (again["name"], again["token_stored"], again["problem"]) == ("Living room", True, None)
            [library] = owner.get(f"/servers/{again['id']}/libraries")["items"]
            assert library["folders"][0]["root_id"] is not None


def test_what_is_in_the_image(image: str) -> None:
    listing = ("--entrypoint", "sh", image, "-c")
    packages = docker("run", "--rm", *listing, "pip --python /app/.venv/bin/python list --format json")
    names = {each["name"].lower(): each["version"] for each in json.loads(packages)}
    assert "pysubs2" in names
    assert not {"ffsubsync", "auditok", "webrtcvad-wheels", "pytest", "ruff"} & names.keys()

    folders = docker("run", "--rm", *listing, "ls /licenses/python")
    assert {folder.lower() for folder in folders.splitlines()} == {f"{n}-{v}" for n, v in names.items()}
    files = docker("run", "--rm", *listing, "cd /licenses && find -L . -type f -size +0").splitlines()
    assert {
        "./LICENSE",
        "./README",
        "./web/licenses.md",
        "./web/vite.md",
        "./web/font-license.txt",
        "./python.txt",
        "./python-contains/license.rst",
        "./ffmpeg/version.txt",
        "./debian/packages.txt",
        "./debian/doc/ffmpeg/copyright",
        "./debian/common-licenses/GPL-3",
    } <= set(files)
    [silero] = fnmatch.filter(files, "./python/submon-*/silero.LICENSE")
    texts = docker("run", "--rm", *listing, f"cat /licenses/{silero} /licenses/README")
    assert "Silero Team" in texts
    assert "https://github.com/snakers4/silero-vad" in texts
    assert not [name for name in files if name.endswith(".env")]
    for inside in ("cffi-*/bundled/libffi-*", "cryptography-*/bundled/openssl-*", "lingua-*/bundled/rust"):
        assert fnmatch.filter(files, f"./python/{inside}/LICENSE*"), inside


def test_compose(image: str, media: Path, tmp_path: Path) -> None:
    """With what compose.yaml sets: another user, limits, and the health check of the image."""
    other = tmp_path / "other.yaml"
    other.write_text(f"services: {{submon: {{image: {image}, pull_policy: never}}}}\n")
    files = ("--file", ROOT / "compose.yaml", "--file", other)
    compose = ("compose", "--project-name", NAME, *files)
    settings = {"MEDIA": str(media), "TZ": ZONE, "PORT": "18383"}
    inside = (*compose, "exec", "--no-TTY", "submon")
    try:
        docker(*compose, "up", "--detach", "--no-build", "--wait", "--wait-timeout", "90", **settings)
        assert httpx2.get("http://127.0.0.1:18383/").text.startswith("<!doctype html>")
        assert docker(*inside, "id", **settings).startswith("uid=99 gid=100")
        assert docker(*inside, "date", "+%Z", **settings) in ("EST", "EDT")
        assert docker(*inside, "sh", "-c", "touch /media/new 2>&1 || true", **settings).endswith(
            "Read-only file system"
        )
        assert docker(*inside, "submon", "backup", **settings).startswith("/config/backups/submon-manual-")
        begin = time.monotonic()
        docker(*compose, "stop", **settings)
        assert time.monotonic() - begin < 20
    finally:
        docker(*compose, "down", "--volumes", **settings)
