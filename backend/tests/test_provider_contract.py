import pytest

from fakes import FakeProvider
from provider_contract import contract_checks
from submon.providers.base import Candidate, FailureKind, MediaKind, ProviderFailure, VideoQuery

FILM = VideoQuery(kind=MediaKind.MOVIE, title="The Matrix", year=1999, file_name="The.Matrix.1999.mkv")
EPISODE = VideoQuery(MediaKind.EPISODE, "Show", "Show.S01E01.mkv", season=1, episode=1)


def candidate(language: str) -> Candidate:
    return Candidate(
        provider="fake",
        id=f"1-{language}",
        language=language,
        release=None,
        hearing_impaired=None,
        forced=None,
        matches=frozenset(),
        handle="secret-link",
    )


def test_fake_meets_the_contract() -> None:
    contract_checks(FakeProvider([candidate("es"), candidate("sv")]), FILM, frozenset({"es-419"}))


def test_nothing_found_is_an_empty_list() -> None:
    assert FakeProvider([]).search(FILM, frozenset({"es"}), timeout=1) == []


@pytest.mark.parametrize("kind", list(FailureKind))
def test_failures_are_raised_with_their_details(kind: FailureKind) -> None:
    provider = FakeProvider([candidate("es")], failure=ProviderFailure(kind, "busy", retry_after=30))
    with pytest.raises(ProviderFailure) as caught:
        provider.search(FILM, frozenset({"es"}), timeout=1)
    assert (caught.value.kind, caught.value.retry_after) == (kind, 30)


def test_unsupported_media_makes_no_call() -> None:
    provider = FakeProvider([candidate("es")])
    assert provider.search(EPISODE, frozenset({"es"}), timeout=1) == []
    assert provider.calls == 0


def test_handle_is_hidden() -> None:
    assert "secret-link" not in repr(candidate("es"))
