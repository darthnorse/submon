"""docker/licenses.py, which runs while the image is built."""

import importlib.util
import json
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

SCRIPT = Path(__file__).parents[2] / "docker" / "licenses.py"


@pytest.fixture
def licenses() -> ModuleType:
    spec = importlib.util.spec_from_file_location("licenses", SCRIPT)
    assert spec
    assert spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def wheel(folder: Path, *parts: dict[str, Any]) -> Any:
    listed = folder / "sboms" / "parts.json"
    listed.parent.mkdir()
    listed.write_text(json.dumps({"components": parts}))
    code = SimpleNamespace(parts=("code.so",), suffix=".so", suffixes=[".so"], read_binary=lambda: b"")
    return SimpleNamespace(name="Some", version="1", files=[listed, code])


LIBRARY = {
    "name": "library",
    "version": "2",
    "purl": "pkg:generic/library?download_url=https://example.org/library.tar.gz",
    "hashes": [{"alg": "SHA-256", "content": "0"}],
}


@pytest.mark.parametrize("name", ["../LICENSE", "a/../../LICENSE", "/LICENSE"])
def test_an_archive_cannot_write_elsewhere(licenses: ModuleType, tmp_path: Path, name: str) -> None:
    with pytest.raises(SystemExit):
        licenses.write(tmp_path / "out" / "deep", {name: b"x"})
    assert list(tmp_path.rglob("LICENSE")) == []


def test_a_part_with_its_text(licenses: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(licenses, "from_archive", lambda *_: {"LICENSE": b"text"})
    licenses.write_bundled(tmp_path / "out", wheel(tmp_path, LIBRARY))
    assert (tmp_path / "out" / "library-2" / "LICENSE").read_bytes() == b"text"


def test_a_part_without_a_text_stops_the_build(
    licenses: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(licenses, "from_archive", lambda *_: {})
    with pytest.raises(SystemExit, match="library 2 in Some"):
        licenses.write_bundled(tmp_path / "out", wheel(tmp_path, LIBRARY))


@pytest.mark.parametrize("skipped", [{"scope": "excluded"}, {"name": "wit-bindgen-rt"}])
def test_a_list_of_nothing_that_is_used_does_not_count(
    licenses: ModuleType, tmp_path: Path, skipped: dict[str, str]
) -> None:
    with pytest.raises(SystemExit, match="What does Some 1 contain"):
        licenses.write_bundled(tmp_path / "out", wheel(tmp_path, LIBRARY | skipped))


@pytest.mark.parametrize("purl", [LIBRARY["purl"], "pkg:cargo/library"])
@pytest.mark.parametrize("wrong", [{"name": "../x"}, {"name": "/x"}, {"version": "1/../../x"}])
def test_a_part_cannot_name_another_folder(
    licenses: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    purl: str,
    wrong: dict[str, str],
) -> None:
    monkeypatch.setattr(licenses, "from_archive", lambda *_: {"LICENSE": b"text"})
    monkeypatch.setattr(licenses.Path, "write_bytes", lambda *_: pytest.fail("it was written"))
    with pytest.raises(SystemExit, match="out of its folder"):
        licenses.write_bundled(tmp_path / "out", wheel(tmp_path, LIBRARY | {"purl": purl} | wrong))
