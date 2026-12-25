from submon.providers.base import ProviderAdapter, VideoQuery, base_language


def contract_checks(adapter: ProviderAdapter, video: VideoQuery, languages: frozenset[str]) -> None:
    found = adapter.search(video, languages, timeout=5)
    assert found, "the contract needs a search that finds something"
    assert {base_language(candidate.language) for candidate in found} <= {
        base_language(tag) for tag in languages
    }
    for candidate in found:
        assert candidate.provider == adapter.id
        assert "handle" not in repr(candidate)
    assert adapter.fetch(found[0], timeout=5)
    assert adapter.search(video, frozenset({"tlh"}), timeout=5) == []
