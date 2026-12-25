from dataclasses import dataclass, field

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
