import errno
import hashlib
import logging
import os
import threading
import time
from pathlib import Path, PurePath
from typing import Any

import pytest

from crash_child import change
from fakes import refuse_new_files, stopped_at
from submon.downloads import permission
from submon.downloads.permission import LibraryFiles, NotAllowed
from submon.files.journal import Journal, State
from submon.files.primitives import Held
from submon.files.service import FileService


@pytest.fixture
def root(tmp_path: Path) -> Path:
    folder = tmp_path / "library"
    folder.mkdir()
    (folder / "film.srt").write_bytes(b"old")
    return folder


@pytest.fixture
def library_files(tmp_path: Path) -> LibraryFiles:
    return LibraryFiles(tmp_path / "journals")


def interrupt(tmp_path: Path, root: Path, root_id: int = 1) -> Journal:
    journal = Journal(tmp_path / "journals" / str(root_id))
    with pytest.raises(KeyboardInterrupt):
        change(FileService(root, journal, on_step=stopped_at(State.PUBLISHED)), root, "replace")
    return journal


def until(done: Any) -> None:
    deadline = time.monotonic() + 20
    while not done():
        assert time.monotonic() < deadline
        time.sleep(0.01)


@pytest.mark.parametrize(
    ("code", "problem"),
    [
        (errno.EROFS, "folder_read_only"),
        (errno.EACCES, "folder_not_permitted"),
        (errno.EPERM, "folder_not_permitted"),
        (errno.ENOSPC, "disk_full"),
        (errno.EDQUOT, "disk_full"),
        (errno.EIO, "folder_not_writable"),
    ],
)
def test_why_a_folder_cannot_be_written(
    library_files: LibraryFiles, root: Path, monkeypatch: pytest.MonkeyPatch, code: int, problem: str
) -> None:
    assert library_files.why_not_writable(1, root) is None
    refuse_new_files(monkeypatch, code)
    assert library_files.why_not_writable(1, root) == problem


def test_a_filesystem_that_cannot_publish_has_words_of_its_own(
    library_files: LibraryFiles, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_: Any, **__: Any) -> None:
        raise OSError(errno.EPERM, "refused")

    monkeypatch.setattr("submon.files.primitives._rename_no_replace", refuse)
    monkeypatch.setattr(os, "link", refuse)
    monkeypatch.setattr(os, "symlink", refuse)
    assert library_files.why_not_writable(1, root) == "folder_not_supported"


def test_a_full_disk_of_the_journal_is_not_that_of_the_library(
    library_files: LibraryFiles, root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def refuse(*_: Any) -> None:
        raise OSError(errno.ENOSPC, "full", str(root))

    monkeypatch.setattr(Journal, "_write", refuse)
    assert library_files.why_not_writable(1, root) == "folder_not_writable"
    assert "Library folder 1" in caplog.text
    assert str(root) not in caplog.text


def test_a_start_recovers_only_what_is_open(
    library_files: LibraryFiles, tmp_path: Path, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    Journal(tmp_path / "journals" / "2")
    (tmp_path / "journals" / "notes").touch()
    journal = interrupt(tmp_path, root)
    started: list[Any] = []
    real = threading.Thread.start

    def start(thread: threading.Thread) -> None:
        started.append(thread.name)
        real(thread)

    monkeypatch.setattr(threading.Thread, "start", start)
    library_files.start([1, 2])
    until(lambda: not journal.unfinished())
    assert started == ["recover"]
    assert (root / "film.srt").read_bytes() == b"old"


def test_a_thread_that_does_not_start_stops_nothing(
    library_files: LibraryFiles, tmp_path: Path, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    journal = interrupt(tmp_path, root)

    def refuse(_: threading.Thread) -> None:
        raise RuntimeError("can't start new thread")

    with monkeypatch.context() as patch:
        patch.setattr(threading.Thread, "start", refuse)
        library_files.start([1])
    assert journal.unfinished()
    library_files.recover_soon(1)
    until(lambda: not journal.unfinished())


def test_what_stays_open_is_said_without_a_path(
    library_files: LibraryFiles, tmp_path: Path, root: Path, caplog: pytest.LogCaptureFixture
) -> None:
    interrupt(tmp_path, root)
    root.rename(tmp_path / "away")
    assert library_files.recover(1) == 1
    assert "folder 1 still has 1 unfinished" in caplog.text
    assert str(tmp_path) not in caplog.text
    (tmp_path / "away").rename(root)
    assert library_files.recover(1) == 0


def test_a_removed_folder_with_open_work_is_named_at_start(
    library_files: LibraryFiles, tmp_path: Path, root: Path, caplog: pytest.LogCaptureFixture
) -> None:
    journal = interrupt(tmp_path, root)
    library_files.give_up(1)
    library_files.start([])
    assert "folder 1 was removed with 1 unfinished" in caplog.text
    assert len(journal.unfinished(with_given_up=True)) == 1
    assert not (root / "film.srt").exists()


def test_a_folder_is_recovered_once_at_a_time(
    library_files: LibraryFiles, tmp_path: Path, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    interrupt(tmp_path, root)
    release, calls = threading.Event(), []

    def recover(root_id: int) -> int:
        calls.append(root_id)
        release.wait(20)
        return 0

    monkeypatch.setattr(library_files, "recover", recover)
    for _ in range(3):
        library_files.recover_soon(1)
    until(lambda: calls)
    release.set()
    until(lambda: not library_files._recovering)
    assert calls == [1]


@pytest.mark.parametrize("text", ["not JSON", "[]", "{}"])
def test_a_journal_that_cannot_be_read_does_not_pass_for_empty(
    library_files: LibraryFiles, tmp_path: Path, caplog: pytest.LogCaptureFixture, text: str
) -> None:
    folder = tmp_path / "journals" / "1"
    folder.mkdir(parents=True)
    (folder / f"{'a' * 32}.json").write_text(text)
    caplog.set_level(logging.WARNING, permission.__name__)
    library_files.start([1])
    assert library_files.recover(1) == 1
    assert "folder 1 cannot be read" in caplog.text


@pytest.mark.parametrize("broken", ["a file", "listing"])
def test_a_journal_folder_that_cannot_be_looked_into_does_not_pass_for_empty(
    library_files: LibraryFiles, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, broken: str
) -> None:
    folder = tmp_path / "journals" / "1"
    assert library_files.open_work(1) == 0
    folder.parent.mkdir()
    if broken == "a file":
        folder.touch()
    else:
        folder.mkdir()
        for name in ("listdir", "scandir"):
            real = getattr(os, name)

            def refuse(path: Any, real: Any = real) -> Any:
                if str(path) == str(folder):
                    raise OSError(errno.EIO, "broken")
                return real(path)

            monkeypatch.setattr(os, name, refuse)
    assert library_files.open_work(1) == 1
    assert library_files.recover(1) == 1


def test_nothing_new_is_saved_while_a_change_stays_open(
    library_files: LibraryFiles,
    tmp_path: Path,
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    interrupt(tmp_path, root)
    with monkeypatch.context() as patch:
        patch.setattr(FileService, "_recover", lambda _, op: op)
        assert library_files.why_not_writable(1, root) == "unfinished_changes"
        with pytest.raises(NotAllowed) as refused:
            library_files.service(1, root, root)
    assert refused.value.problem == "unfinished_changes"
    assert caplog.text.count("folder 1 still has 1 unfinished") == 2
    assert library_files.why_not_writable(1, root) is None
    library_files.service(1, root, root)


@pytest.mark.parametrize("pause", ["look", "journal"])
def test_a_recovery_that_hangs_changes_nothing_once_it_was_given_up(
    library_files: LibraryFiles, tmp_path: Path, root: Path, monkeypatch: pytest.MonkeyPatch, pause: str
) -> None:
    journal = interrupt(tmp_path, root)
    before = {path.name: path.read_bytes() for path in root.iterdir()}
    hangs, release = threading.Event(), threading.Event()
    owner, name = (Held, "are_in_place") if pause == "look" else (Journal, "save")
    real = getattr(owner, name)

    def hang(*args: Any) -> Any:
        found = real(*args)
        hangs.set()
        assert release.wait(20)
        return found

    monkeypatch.setattr(owner, name, hang)
    recovery = threading.Thread(target=library_files.recover, args=(1,))
    recovery.start()
    assert hangs.wait(20)
    assert library_files.give_up(1)
    release.set()
    recovery.join(20)
    assert {path.name: path.read_bytes() for path in root.iterdir()} == before
    assert journal.unfinished() == []
    assert len(journal.unfinished(with_given_up=True)) == 1


def test_a_replaced_file_stays_beside_the_new_one(library_files: LibraryFiles, root: Path) -> None:
    told: list[str] = []
    before = len(b"old"), hashlib.sha256(b"old").hexdigest()
    place = 1, root, root.resolve(), PurePath("film.srt")
    assert library_files.replace(*place, b"new", (3, "0" * 64), told.append) == "changed_since"
    assert (root / "film.srt").read_bytes() == b"old"
    assert library_files.replace(*place, b"new", before, told.append) is None
    assert (root / "film.srt").read_bytes() == b"new"
    [kept] = root.glob(".submon-*")
    assert kept.read_bytes() == b"old"
    assert library_files.outcome(1, told[-1]) == "saved"
    assert library_files.undo(1, root, root.resolve(), told[-1]) is None
    assert {path.name: path.read_bytes() for path in root.iterdir()} == {"film.srt": b"old"}
