import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any

import pytest

from submon.files.journal import State
from submon.providers.base import (
    QUOTA_TIMEOUT,
    Candidate,
    Capabilities,
    FailureKind,
    MediaKind,
    ProviderFailure,
    Quota,
    VideoQuery,
    base_language,
)
from submon.providers.sites import OPENSUBTITLES, Credentials, Site


@dataclass
class FakeProvider:
    candidates: list[Candidate]
    failure: ProviderFailure | None = None
    id: str = "fake"
    capabilities: Capabilities = field(
        default_factory=lambda: Capabilities(
            media=frozenset({MediaKind.MOVIE}),
            languages=frozenset({"en", "es", "sv"}),
            reports_region=False,
            needs_credentials=False,
        )
    )
    allowance: Quota | None = None
    content: bytes = b"1\n00:00:01,000 --> 00:00:02,000\nHello\n"
    calls: int = 0
    fetched: list[str] = field(default_factory=list)

    def search(self, video: VideoQuery, languages: frozenset[str], *, timeout: float) -> list[Candidate]:
        if video.kind not in self.capabilities.media:
            return []
        self._call()
        wanted = {base_language(tag) for tag in languages}
        return [found for found in self.candidates if base_language(found.language) in wanted]

    def fetch(self, candidate: Candidate, *, timeout: float) -> bytes:
        self._call()
        self.fetched.append(candidate.id)
        return self.content

    def quota(self, *, timeout: float = QUOTA_TIMEOUT) -> Quota | None:
        return self.allowance

    def prove(self, *, timeout: float) -> None:
        self._call()

    def _call(self) -> None:
        self.calls += 1
        if self.failure:
            raise self.failure


def refuse_new_files(monkeypatch: pytest.MonkeyPatch, code: int) -> None:
    """As a library folder that is mounted read-only, or not SubMon's. The tests may run as root."""
    real = os.open

    def refuse(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        if flags & os.O_CREAT and str(path).startswith(".submon-"):
            raise OSError(code, os.strerror(code))
        return real(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", refuse)


def stopped_at(state: State, times: int = 1) -> Callable[[State], None]:
    """For `on_step` of the file service: as if SubMon was killed after it saved that state so many times."""
    seen: list[State] = []

    def stop(now: State) -> None:
        seen.append(now)
        if seen.count(state) == times:
            raise KeyboardInterrupt

    return stop


@dataclass
class FakeSite(FakeProvider):
    """Another site. It needs nothing, or a key."""

    id: str = "free"
    capabilities: Capabilities = field(
        default_factory=lambda: Capabilities(
            media=frozenset(MediaKind),
            languages=frozenset({"en", "es", "sv"}),
            reports_region=False,
            needs_credentials=False,
        )
    )
    accepted: str | None = None
    """The key, if it needs one."""
    slow: float = 0.0

    @property
    def site(self) -> Site:
        return Site(
            id=self.id,
            name=self.id.title(),
            address=f"https://{self.id}.example",
            media=self.capabilities.media,
            needs="key" if self.accepted else "nothing",
            connect=self.connect,
            has_limit=self.accepted is not None,
        )

    def connect(self, credentials: Credentials, app_key: str | None) -> FakeSite:
        assert app_key is None
        if credentials.secret != self.accepted:
            self.failure = ProviderFailure(FailureKind.AUTH, "answered 403")
        return self

    def search(self, video: VideoQuery, languages: frozenset[str], *, timeout: float) -> list[Candidate]:
        time.sleep(self.slow)
        return super().search(video, languages, timeout=timeout)


@dataclass
class FakeOpenSubtitles(FakeProvider):
    """Stands for the website: `connect` is what makes an adapter for an account."""

    id: str = "opensubtitlescom"
    capabilities: Capabilities = field(
        default_factory=lambda: Capabilities(
            media=frozenset(MediaKind),
            languages=frozenset({"en", "es", "es-419", "es-ES", "no", "sv"}),
            reports_region=True,
            needs_credentials=True,
        )
    )
    accepted: str = "right password"
    accounts: list[tuple[str, str, str, bool]] = field(default_factory=list)
    """All that were tried: app key, user name, password and VIP."""
    asked: list[tuple[VideoQuery, frozenset[str]]] = field(default_factory=list)
    others: list[FakeSite] = field(default_factory=list)

    @property
    def sites(self) -> tuple[Site, ...]:
        return (replace(OPENSUBTITLES, connect=self.connect), *(other.site for other in self.others))

    def connect(self, credentials: Credentials, app_key: str | None) -> FakeAccount:
        name, password = credentials.user_name or "", credentials.secret or ""
        self.accounts.append((app_key or "", name, password, bool(credentials.options.get("vip"))))
        return FakeAccount(self, password)


@dataclass
class FakeAccount:
    site: FakeOpenSubtitles
    password: str
    id: str = "opensubtitlescom"

    @property
    def capabilities(self) -> Capabilities:
        return self.site.capabilities

    def search(self, video: VideoQuery, languages: frozenset[str], *, timeout: float) -> list[Candidate]:
        self._sign_in()
        self.site.asked.append((video, languages))
        return self.site.search(video, languages, timeout=timeout)

    def fetch(self, candidate: Candidate, *, timeout: float) -> bytes:
        self._sign_in()
        return self.site.fetch(candidate, timeout=timeout)

    def quota(self, *, timeout: float = QUOTA_TIMEOUT) -> Quota | None:
        self._sign_in()
        return self.site.quota()

    def prove(self, *, timeout: float) -> None:
        self.quota()

    def _sign_in(self) -> None:
        if self.password != self.site.accepted:
            raise ProviderFailure(FailureKind.AUTH, "answered 401")
