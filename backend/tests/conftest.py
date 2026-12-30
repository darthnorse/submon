from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import update

from api import config_in, sessions_of, signed_in
from home import Owner
from shelf import film, quick, shelf, site  # noqa: F401
from submon.api import auth
from submon.db.models import Profile
from submon.kinds import MediaKind
from submon.profiles.model import Policy
from world import ENGLISH, SWEDISH, World


@pytest.fixture(autouse=True)
def quick_password(monkeypatch: pytest.MonkeyPatch) -> None:
    """The real one takes a fifth of a second for each, by design."""
    monkeypatch.setattr(auth, "_N", 2**4)


@pytest.fixture
def owner(tmp_path: Path) -> Iterator[Owner]:
    with signed_in(config_in(tmp_path)) as client:
        yield Owner(client)


@pytest.fixture
def world(owner: Owner, tmp_path: Path) -> World:
    """Without a default profile."""
    world = World(sessions_of(owner.client), tmp_path)
    with world.sessions.begin() as db:
        db.execute(update(Profile).values(is_default=False))
    return world


@pytest.fixture
def simple(world: World) -> World:
    """A folder of films, one of shows, and the default profile for English and Swedish."""
    world.root()
    world.root(MediaKind.SERIES)
    world.profile(Policy((ENGLISH, SWEDISH)), default=True)
    return world
