import contextlib
import json
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from crash_child import METHODS

SPIKE = Path(__file__).parents[2] / "spike"
CHECKS = {
    "create", "rename", "replace", "rollback", "kill_and_recover", "write_test", "swapped_folder", "race",
}  # fmt: skip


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
    assert report["move_method"] in METHODS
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
    published = (SPIKE / "fs_check.pyz").read_bytes()
    assert published == program.read_bytes(), "run: python spike/build_fs_check.py"


REFUSE = "\ndef _refuse(*_, **__):\n    raise OSError(1, 'refused')\n\n_rename_no_replace = _refuse\n"
CLAIM = REFUSE + "os.link = _refuse\n"
NO_CLAIM = """
def move_no_replace(source, target):
    os.replace(source.name, target.name, src_dir_fd=source.folder, dst_dir_fd=target.folder)
    return "overwrite"
"""
BY_PATH = """
Held.entry = lambda self, file: Entry(Path(file), os.open(Path(file).parent, os.O_RDONLY))
"""
HANG = """
import sys, time
if "race" in sys.argv:
    sys.exit(1) if sys.argv[-1] == "0" else time.sleep(60)
"""


def broken(program: Path, folder: Path, **additions: str) -> Path:
    copy = folder / "broken.pyz"
    with zipfile.ZipFile(program) as original, zipfile.ZipFile(copy, "w") as changed:
        for name in original.namelist():
            extra = additions.get(Path(name).stem, "") if name.startswith("submon/files/") else ""
            changed.writestr(name, original.read(name).decode() + extra)
    return copy


@pytest.mark.parametrize(
    ("check", "additions"),
    [
        (
            "race",
            {"primitives": NO_CLAIM, "service": "\n_require_absent = lambda _: None\n"},
        ),
        (
            "kill_and_recover",
            {"primitives": REFUSE, "service": "\n_Change._are_one_file = lambda *_: False\n"},
        ),
        ("kill_and_recover", {"primitives": CLAIM, "service": "\nfinish_claim = lambda *_: False\n"}),
        ("swapped_folder", {"primitives": "\nHeld.are_in_place = lambda _: True\n"}),
        ("swapped_folder", {"primitives": BY_PATH}),
    ],
    ids=[
        "names-not-claimed",
        "interrupted-link-not-recognised",
        "interrupted-claim-not-finished",
        "folder-that-moved-not-noticed",
        "folder-not-held",
    ],
)
def test_broken_filesystem_or_recovery_is_reported(
    program: Path, tmp_path: Path, check: str, additions: dict[str, str]
) -> None:
    (tmp_path / "empty").mkdir()
    done = run(broken(program, tmp_path, **additions), tmp_path / "empty")
    assert done.returncode == 1
    assert json.loads(done.stdout)["checks"][check].startswith("FAIL")
    assert list((tmp_path / "empty").iterdir()) == []


def test_passes_where_a_name_must_be_claimed(program: Path, tmp_path: Path) -> None:
    (tmp_path / "empty").mkdir()
    report = json.loads(run(broken(program, tmp_path, primitives=CLAIM), tmp_path / "empty").stdout)
    assert report["move_method"] == "claim"
    assert report["checks"] == dict.fromkeys(CHECKS, "pass")


def check_between_disks(program: Path, share: Path, disk: Path) -> tuple[int, str]:
    command = [sys.executable, "-I", str(program), str(share), "--disk-folder", str(disk)]
    done = subprocess.run(command, capture_output=True, text=True, timeout=120, check=False)
    assert list(share.iterdir()) == list(disk.iterdir()) == []
    return done.returncode, json.loads(done.stdout)["checks"]["between_disks"]


def test_folders_that_are_not_one_share_are_reported(program: Path, tmp_path: Path) -> None:
    share, disk = tmp_path / "share", tmp_path / "disk"
    share.mkdir()
    disk.mkdir()
    code, result = check_between_disks(program, share, disk)
    assert code == 1
    assert "not part of the share" in result


@pytest.mark.parametrize(("addition", "reason"), [("", "without claiming"), (CLAIM, "same disk")])
def test_move_that_stayed_on_one_disk_is_not_called_tested(
    program: Path, tmp_path: Path, addition: str, reason: str
) -> None:
    share, disk = tmp_path / "share", tmp_path / "disk"
    share.mkdir()
    disk.symlink_to(share)
    code, result = check_between_disks(broken(program, tmp_path, primitives=addition), share, disk)
    assert code == 0
    assert result.startswith("not tested")
    assert reason in result


def test_no_process_is_left_running(program: Path, tmp_path: Path) -> None:
    (tmp_path / "empty").mkdir()
    done = run(broken(program, tmp_path, primitives=HANG), tmp_path / "empty")
    assert json.loads(done.stdout)["checks"]["race"].startswith("FAIL")
    left = []
    for process in Path("/proc").glob("[0-9]*/cmdline"):
        with contextlib.suppress(OSError):
            left += [process] if str(tmp_path).encode() in process.read_bytes() else []
    assert left == []
