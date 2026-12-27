import os
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import pytest

from submon.files.journal import State
from submon.providers.base import (
    Candidate,
    Capabilities,
    MediaKind,
    ProviderFailure,
    Quota,
    VideoQuery,
    base_language,
)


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
    calls: int = 0

    def search(self, video: VideoQuery, languages: frozenset[str], *, timeout: float) -> list[Candidate]:
        if video.kind not in self.capabilities.media:
            return []
        self._call()
        wanted = {base_language(tag) for tag in languages}
        return [found for found in self.candidates if base_language(found.language) in wanted]

    def fetch(self, candidate: Candidate, *, timeout: float) -> bytes:
        self._call()
        return b"1\n00:00:01,000 --> 00:00:02,000\nHello\n"

    def quota(self) -> Quota | None:
        return None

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
