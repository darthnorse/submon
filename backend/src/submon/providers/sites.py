"""The subtitle sites that SubMon can use. A further one is an adapter and an entry here."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from submon.providers.base import MediaKind, ProviderAdapter

type Needs = Literal["account", "key", "nothing"]


@dataclass(frozen=True)
class Credentials:
    user_name: str | None = None
    secret: str | None = field(default=None, repr=False)
    """The password or the key."""
    options: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Site:
    id: str
    name: str
    address: str
    media: frozenset[MediaKind]
    needs: Needs
    connect: Callable[[Credentials, str | None], ProviderAdapter]
    """With the key of the app, for a site that wants one."""
    needs_app_key: bool = False
    has_limit: bool = True
    """Whether it is known to allow only so many downloads a day."""
    says_left: bool = True
    """Whether it says how many of them are left, so that some can be kept back."""


def _opensubtitles(credentials: Credentials, app_key: str | None) -> ProviderAdapter:
    # Loading Subliminal takes about as long as all the rest of SubMon.
    from submon.providers.subliminal_adapter import opensubtitles_com

    return opensubtitles_com(
        api_key=app_key or "",
        username=credentials.user_name or "",
        password=credentials.secret or "",
        vip=bool(credentials.options.get("vip")),
    )


def _subvault(credentials: Credentials, app_key: str | None) -> ProviderAdapter:
    from submon.providers.subliminal_adapter import subvault

    return subvault()


def _subdl(credentials: Credentials, app_key: str | None) -> ProviderAdapter:
    from submon.providers.subdl import subdl

    return subdl(credentials.secret or "")


OPENSUBTITLES = Site(
    id="opensubtitlescom",
    name="OpenSubtitles.com",
    address="https://www.opensubtitles.com",
    media=frozenset(MediaKind),
    needs="account",
    connect=_opensubtitles,
    needs_app_key=True,
)

SUBVAULT = Site(
    id="subvault",
    name="SubVault",
    address="https://www.subvault.tv",
    media=frozenset({MediaKind.EPISODE}),
    needs="nothing",
    connect=_subvault,
    has_limit=False,
    says_left=False,
)

SUBDL = Site(
    id="subdl",
    name="SubDL",
    address="https://subdl.com",
    media=frozenset(MediaKind),
    needs="key",
    connect=_subdl,
    says_left=False,
)

SITES: tuple[Site, ...] = (OPENSUBTITLES, SUBVAULT, SUBDL)
