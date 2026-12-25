import multiprocessing
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from crash_child import KINDS, NEW, change, use_links
from submon.files import primitives
from submon.files.journal import FINISHED, Journal, State
from submon.files.primitives import FileOpError, TargetExists, fingerprint
from submon.files.service import FileService

CHILD = Path(__file__).with_name("crash_child.py")
OLD, OTHER = b"old\r\n", b"someone else\n"
RESULT = {
    "create": {"film.srt": OLD, "new.srt": NEW},
    "rename": {"new.srt": OLD},
    "replace": {"film.srt": NEW},
}
START = {"film.srt": OLD}
both_methods = pytest.mark.parametrize("method", ["renameat2", "link"])


@pytest.fixture(autouse=True)
def _restore_primitives(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(primitives, "_rename_no_replace", primitives._rename_no_replace)


def fresh(folder: Path) -> Path:
    (folder / "library").mkdir(parents=True)
    (folder / "library" / "film.srt").write_bytes(OLD)
    return folder


def run_child(folder: Path, action: str, method: str, steps: int) -> bool:
    """True when the child was killed, False when it finished first."""
    command = [sys.executable, str(CHILD), str(folder), action, method, str(steps)]
    done = subprocess.run(command, capture_output=True, text=True, timeout=30, check=False)
    assert done.returncode in (0, -signal.SIGKILL), done.stderr
    return done.returncode != 0


def files(folder: Path) -> dict[str, bytes]:
    return {path.name: path.read_bytes() for path in (folder / "library").iterdir()}


def visible(folder: Path) -> dict[str, bytes]:
    return {name: content for name, content in files(folder).items() if not name.endswith(".bak")}


def recover(folder: Path) -> list[State]:
    service = FileService(folder / "library", Journal(folder / "journal"))
    return [op.state for op in service.recover()]


def states(folder: Path) -> list[State]:
    journal = Journal(folder / "journal")
    return [journal.get(path.stem).state for path in journal.directory.glob("*.json")]


def each_crash(tmp_path: Path, start: Callable[[Path], str], method: str) -> list[Path]:
    tmp_path.mkdir(exist_ok=True)
    crashed = []
    for steps in range(1, 40):
        folder = fresh(tmp_path / f"{len(list(tmp_path.iterdir()))}-{steps}")
        if not run_child(folder, start(folder), method, steps):
            assert len(crashed) >= 3
            return crashed
        crashed.append(folder)
    raise AssertionError("the operation never finished")


def assert_settled(folder: Path, kind: str) -> None:
    assert visible(folder) in (START, RESULT[kind])
    finished = visible(folder) == RESULT[kind]
    # A crash can come before the first journal entry, so there may be none.
    assert set(states(folder)) <= ({State.COMMITTED} if finished else {State.ROLLED_BACK})
    backups = [content for name, content in files(folder).items() if name.endswith(".bak")]
    assert backups == ([OLD] if kind == "replace" and visible(folder) == RESULT[kind] else [])


def commit(kind: str) -> Callable[[Path], str]:
    def start(folder: Path) -> str:
        service = FileService(folder / "library", Journal(folder / "journal"))
        return change(service, folder / "library", kind).id

    return start


@both_methods
@pytest.mark.parametrize("kind", KINDS)
def test_kill_at_every_step(tmp_path: Path, kind: str, method: str) -> None:
    for folder in each_crash(tmp_path, lambda _: kind, method):
        recover(folder)
        assert_settled(folder, kind)
        settled = files(folder)
        assert recover(folder) == []
        assert files(folder) == settled


@both_methods
@pytest.mark.parametrize("kind", KINDS)
def test_kill_during_rollback(tmp_path: Path, kind: str, method: str) -> None:
    for folder in each_crash(tmp_path, commit(kind), method):
        recover(folder)
        assert files(folder) == START
        assert states(folder) == [State.ROLLED_BACK]


@both_methods
@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("undoing", [False, True])
def test_kill_during_recovery(tmp_path: Path, kind: str, method: str, undoing: bool) -> None:
    start = commit(kind) if undoing else lambda _: kind
    (tmp_path / "second").mkdir()
    for number, folder in enumerate(each_crash(tmp_path / "first", start, method)):
        for steps in range(1, 20):
            copy = tmp_path / "second" / f"{number}-{steps}"
            subprocess.run(["cp", "-a", "--", str(folder), str(copy)], check=True)
            relocate(folder, copy)
            killed = run_child(copy, "recover", method, steps)
            recover(copy)
            assert_settled(copy, kind)
            if undoing:
                assert files(copy) == START
            if not killed:
                break


def relocate(folder: Path, copy: Path) -> None:
    for entry in (copy / "journal").glob("*.json"):
        entry.write_text(entry.read_text().replace(f"{folder}/", f"{copy}/"))


@both_methods
@pytest.mark.parametrize("kind", KINDS)
def test_recovery_preserves_foreign_files(tmp_path: Path, kind: str, method: str) -> None:
    name = "film.srt" if kind == "replace" else "new.srt"
    for folder in each_crash(tmp_path, lambda _: kind, method):
        target = folder / "library" / name
        saved = folder / "library" / "theirs"
        saved.write_bytes(OTHER)
        saved.replace(target)
        recover(folder)
        left = files(folder)
        assert left[name] == OTHER
        assert not [name for name in left if name.endswith(".tmp")]
        if kind == "replace":
            backup = [content for name, content in left.items() if name.endswith(".bak")]
            assert backup in ([OLD], [])
        assert all(state in FINISHED for state in states(folder))


def race_to_create(folder: str, number: int, barrier: Any, wins: Any) -> None:
    if number % 2:
        use_links(None)
    service = FileService(Path(folder) / "library", Journal(Path(folder) / "journal"))
    for turn in range(50):
        barrier.wait()
        try:
            service.create(Path(folder) / "library" / f"{turn}.srt", f"{number}\n".encode() * 500)
            wins.put((turn, number))
        except TargetExists:
            pass


def test_race_to_create(tmp_path: Path) -> None:
    fresh(tmp_path / "race")
    context = multiprocessing.get_context("fork")
    barrier, wins = context.Barrier(16), context.Queue()
    racers = [
        context.Process(target=race_to_create, args=(str(tmp_path / "race"), number, barrier, wins))
        for number in range(16)
    ]
    for racer in racers:
        racer.start()
    winners = dict(sorted(wins.get(timeout=60) for _ in range(50)))
    for racer in racers:
        racer.join(60)
        assert racer.exitcode == 0
    assert wins.empty()
    assert len(winners) == 50
    left = files(tmp_path / "race")
    assert left == START | {f"{turn}.srt": f"{number}\n".encode() * 500 for turn, number in winners.items()}


def keep_editing(path: str, stop: float) -> None:
    number = 0
    while time.monotonic() < stop:
        number += 1
        content = f"edit {number}\n".encode()
        temporary = Path(f"{path}.edit")
        temporary.write_bytes(content)
        temporary.replace(path)
        time.sleep(0.0005 if number % 20 else 0.2)


@both_methods
def test_race_replace_against_editor(tmp_path: Path, method: str) -> None:
    folder = fresh(tmp_path / "race")
    if method == "link":
        use_links(None)
    target = folder / "library" / "film.srt"
    service = FileService(folder / "library", Journal(folder / "journal"))
    context = multiprocessing.get_context("fork")
    editor = context.Process(target=keep_editing, args=(str(target), time.monotonic() + 3))
    editor.start()
    replaced = refused = 0
    while editor.is_alive():
        try:
            expected = fingerprint(target)
            op = service.replace(target, NEW, expected)
        except FileOpError, FileNotFoundError:
            refused += 1
            continue
        replaced += 1
        assert op.backup
        assert fingerprint(Path(op.backup)) == expected
    editor.join()
    assert replaced
    assert refused
    assert not list((folder / "library").glob("*.tmp"))
    assert Journal(folder / "journal").unfinished() == []


@both_methods
@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("undoing", [False, True])
def test_recovery_waits_for_a_missing_library(tmp_path: Path, kind: str, method: str, undoing: bool) -> None:
    start = commit(kind) if undoing else lambda _: kind
    for folder in each_crash(tmp_path / "all", start, method):
        library, away = folder / "library", folder / "unmounted"
        library.rename(away)
        library.mkdir()
        recover(folder)
        assert list(library.iterdir()) == []
        library.rmdir()
        away.rename(library)
        recover(folder)
        assert_settled(folder, kind)
        if undoing:
            assert files(folder) == START


def interrupted(folder: Path, root: Path) -> FileService:
    def stop(state: State) -> None:
        if state is State.PUBLISHED:
            raise KeyboardInterrupt

    service = FileService(root, Journal(folder / "journal"), on_step=stop)
    film = root / "film.srt"
    with pytest.raises(KeyboardInterrupt):
        service.replace(film, NEW, fingerprint(film))
    return FileService(root, Journal(folder / "journal"))


def test_one_broken_folder_does_not_stop_recovery(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    move = primitives.move_no_replace
    for name in ("a", "b"):
        (tmp_path / "library" / name).mkdir(parents=True)
        (tmp_path / "library" / name / "film.srt").write_bytes(OLD)
        interrupted(tmp_path, tmp_path / "library" / name)

    def read_only(source: Path, target: Path) -> str:
        if source.parent.name == "a":
            raise OSError(30, "read-only")
        return move(source, target)

    monkeypatch.setattr("submon.files.service.move_no_replace", read_only)
    service = FileService(tmp_path / "library", Journal(tmp_path / "journal"))
    assert [op.state in FINISHED for op in service.recover()] == [False, True]
    assert (tmp_path / "library" / "b" / "film.srt").read_bytes() == OLD
    monkeypatch.undo()
    assert [op.state for op in service.recover()] == [State.ROLLED_BACK]
    assert (tmp_path / "library" / "a" / "film.srt").read_bytes() == OLD


def test_recovery_leaves_another_library_alone(tmp_path: Path) -> None:
    for name in ("one", "two"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "film.srt").write_bytes(OLD)
    first = interrupted(tmp_path, tmp_path / "one")
    assert FileService(tmp_path / "two", Journal(tmp_path / "journal")).recover() == []
    assert not (tmp_path / "one" / "film.srt").exists()
    assert [op.state for op in first.recover()] == [State.ROLLED_BACK]


def test_recovery_does_not_follow_a_folder_that_became_a_link(tmp_path: Path) -> None:
    folder, outside = tmp_path / "library" / "film", tmp_path / "outside"
    folder.mkdir(parents=True)
    outside.mkdir()
    (folder / "film.srt").write_bytes(OLD)
    interrupted(tmp_path, folder)
    folder.rename(tmp_path / "moved")
    folder.symlink_to(outside)
    for entry in (tmp_path / "moved").iterdir():
        (outside / entry.name).write_bytes(entry.read_bytes())
    before = sorted(path.name for path in outside.iterdir())
    FileService(tmp_path / "library", Journal(tmp_path / "journal")).recover()
    assert sorted(path.name for path in outside.iterdir()) == before


@pytest.mark.parametrize("changed", [False, True])
def test_lost_or_changed_backup_keeps_the_new_file(tmp_path: Path, changed: bool) -> None:
    folder = fresh(tmp_path / "x")
    library, steps = folder / "library", []

    def stop(state: State) -> None:
        steps.append(state)
        if steps.count(State.ROLLING_BACK) == 2:
            raise KeyboardInterrupt

    service = FileService(library, Journal(folder / "journal"), on_step=stop)
    op = change(service, library, "replace")
    with pytest.raises(KeyboardInterrupt):
        service.rollback(op.id)
    backup = Path(str(op.backup))
    backup.unlink()
    if changed:
        backup.write_bytes(OTHER)
    assert recover(folder) == [State.FAILED]
    assert files(folder) == {"film.srt": NEW} | ({backup.name: OTHER} if changed else {})
