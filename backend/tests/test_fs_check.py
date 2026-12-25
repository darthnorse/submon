import json
import subprocess
import sys
from pathlib import Path

import pytest

SPIKE = Path(__file__).parents[2] / "spike"
CHECKS = {"create", "rename", "replace", "rollback", "kill_and_recover", "race"}


def run(program: Path, folder: Path) -> subprocess.CompletedProcess[str]:
    command = [sys.executable, "-I", str(program), str(folder)]
    return subprocess.run(command, capture_output=True, text=True, timeout=120, check=False)


@pytest.fixture(scope="session")
def program(tmp_path_factory: pytest.TempPathFactory) -> Path:
    built = tmp_path_factory.mktemp("build") / "fs_check.pyz"
    subprocess.run([sys.executable, str(SPIKE / "build_fs_check.py"), str(built)], check=True)
    return built


def test_empty_folder_passes_and_stays_empty(program: Path, tmp_path: Path) -> None:
    done = run(program, tmp_path)
    report = json.loads(done.stdout)
    assert done.returncode == 0, report
    assert report["filesystem"]
    assert report["move_method"] in ("renameat2", "link")
    assert report["checks"] == dict.fromkeys(CHECKS, "pass")
    assert list(tmp_path.iterdir()) == []


def test_folder_with_files_is_left_alone(program: Path, tmp_path: Path) -> None:
    (tmp_path / "film.srt").write_bytes(b"mine")
    done = run(program, tmp_path)
    assert done.returncode == 2
    assert "empty" in done.stderr
    assert [(path.name, path.read_bytes()) for path in tmp_path.iterdir()] == [("film.srt", b"mine")]


def test_missing_folder_is_not_created(program: Path, tmp_path: Path) -> None:
    assert run(program, tmp_path / "missing").returncode == 2
    assert list(tmp_path.iterdir()) == []


def test_published_program_matches_the_code(program: Path) -> None:
    assert (SPIKE / "fs_check.pyz").read_bytes() == program.read_bytes()
