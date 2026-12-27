import errno
import fcntl
import os
import shutil
import subprocess
import types
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, cast

import pytest

import crash_child
from crash_child import KINDS, METHODS, RESULT, START, allow_only, change, move
from fakes import refuse_new_files, stopped_at
from submon.files import primitives
from submon.files.journal import Journal, JournalUnusable, State
from submon.files.primitives import (
    CannotWrite,
    FileOpError,
    FingerprintMismatch,
    Held,
    OutsideRoot,
    RollbackConflict,
    TargetExists,
    UnsafeName,
    UnsupportedFilesystem,
    fingerprint,
    take_aside,
)
from submon.files.service import FileService

OLD, NEW, OTHER = b"old\r\n", b"new\n", b"someone else\n"


@pytest.fixture(params=METHODS)
def method(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> str:
    allow_only(request.param, monkeypatch.setattr)
    return str(request.param)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    (tmp_path / "library").mkdir()
    return tmp_path / "library"


@pytest.fixture
def journal(tmp_path: Path) -> Journal:
    return Journal(tmp_path / "journal")


@pytest.fixture
def service(root: Path, journal: Journal, method: str) -> Iterator[FileService]:
    yield FileService(root, journal)
    assert journal.unfinished() == []
    assert list(root.rglob(".submon-*.tmp")) == []


def refuse(code: int) -> Any:
    def fail(*args: Any, **kwargs: Any) -> None:
        raise OSError(code, os.strerror(code))

    return fail


def files(folder: Path) -> dict[str, bytes]:
    return {str(p.relative_to(folder)): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


def write(path: Path, content: bytes) -> Path:
    path.write_bytes(content)
    return path


def test_move_reports_its_method(root: Path, method: str) -> None:
    assert move(write(root / "a.srt", OLD), root / "b.srt") == method
    assert files(root) == {"b.srt": OLD}


def test_create_and_rollback(service: FileService, root: Path) -> None:
    op = service.create(root / "film.en.srt", NEW)
    assert op.state is State.COMMITTED
    assert files(root) == {"film.en.srt": NEW}
    assert service.rollback(op.id).state is State.ROLLED_BACK
    assert files(root) == {}


def test_rename_and_rollback(service: FileService, root: Path) -> None:
    old, new = write(root / "film.srt", OLD), root / "film.en.srt"
    op = service.rename(old, new, fingerprint(old))
    assert op.state is State.COMMITTED
    assert files(root) == {"film.en.srt": OLD}
    assert service.rollback(op.id).state is State.ROLLED_BACK
    assert files(root) == {"film.srt": OLD}


def test_replace_and_rollback(service: FileService, root: Path) -> None:
    target = write(root / "film.en.srt", OLD)
    target.chmod(0o640)
    op = service.replace(target, NEW, fingerprint(target))
    assert op.state is State.COMMITTED
    assert files(root) == {"film.en.srt": NEW, f".submon-{op.id}.bak": OLD}
    assert target.stat().st_mode & 0o777 == 0o640
    assert service.rollback(op.id).state is State.ROLLED_BACK
    assert files(root) == {"film.en.srt": OLD}


def test_rollback_only_once(service: FileService, root: Path) -> None:
    op = service.create(root / "film.en.srt", NEW)
    service.rollback(op.id)
    write(root / "film.en.srt", NEW)
    with pytest.raises(FileOpError):
        service.rollback(op.id)
    assert files(root) == {"film.en.srt": NEW}


@pytest.mark.parametrize("existing", [OTHER, NEW])
def test_create_and_rename_refuse_existing_target(service: FileService, root: Path, existing: bytes) -> None:
    source, target = write(root / "film.srt", NEW), write(root / "film.en.srt", existing)
    before = files(root)
    with pytest.raises(TargetExists):
        service.create(target, NEW)
    with pytest.raises(TargetExists):
        service.rename(source, target, fingerprint(source))
    assert files(root) == before


def test_existing_link_to_the_same_file_is_not_a_finished_rename(service: FileService, root: Path) -> None:
    source = write(root / "film.srt", OLD)
    subprocess.run(["ln", str(source), str(root / "film.en.srt")], check=True)
    with pytest.raises(TargetExists):
        service.rename(source, root / "film.en.srt", fingerprint(source))
    assert files(root) == {"film.srt": OLD, "film.en.srt": OLD}


def test_dangling_link_counts_as_existing(service: FileService, root: Path) -> None:
    source, target = write(root / "film.srt", OLD), root / "film.en.srt"
    target.symlink_to("missing.srt")
    with pytest.raises(TargetExists):
        service.create(target, NEW)
    with pytest.raises(TargetExists):
        service.rename(source, target, fingerprint(source))
    assert target.is_symlink()


def test_changed_file_is_refused(service: FileService, root: Path) -> None:
    source = write(root / "film.srt", OLD)
    expected = fingerprint(source)
    write(source, OTHER)
    with pytest.raises(FingerprintMismatch):
        service.rename(source, root / "film.en.srt", expected)
    with pytest.raises(FingerprintMismatch):
        service.replace(source, NEW, expected)
    with pytest.raises(FingerprintMismatch):
        service.replace(root / "gone.srt", NEW, expected)
    assert files(root) == {"film.srt": OTHER}


@pytest.mark.parametrize("kind", ["rename", "replace"])
def test_change_just_before_the_move_is_put_back(
    root: Path, journal: Journal, method: str, kind: str
) -> None:
    source = write(root / "film.srt", OLD)

    def edit(state: State) -> None:
        if state is State.ORIGINAL_MOVED and source.exists():
            write(source, OTHER)

    service = FileService(root, journal, on_step=edit)
    with pytest.raises(FingerprintMismatch):
        change(service, root, kind)
    assert files(root) == {"film.srt": OTHER}
    assert journal.unfinished() == []


def test_file_appearing_during_replace_survives(root: Path, journal: Journal, method: str) -> None:
    target = write(root / "film.srt", OLD)

    def appear(state: State) -> None:
        if state is State.PUBLISHED and not target.exists():
            write(target, OTHER)

    with pytest.raises(TargetExists):
        FileService(root, journal, on_step=appear).replace(target, NEW, fingerprint(target))
    left = files(root)
    assert left.pop("film.srt") == OTHER
    assert list(left.values()) == [OLD]
    assert journal.unfinished() == []


def test_rollback_conflict(service: FileService, root: Path) -> None:
    created = service.create(root / "a.srt", NEW)
    source, target = write(root / "b.srt", OLD), write(root / "c.srt", OLD)
    renamed = service.rename(source, root / "b.en.srt", fingerprint(source))
    replaced = service.replace(target, NEW, fingerprint(target))
    write(root / "a.srt", OTHER)
    write(source, OTHER)
    write(target, OTHER)
    before = files(root)
    for op in (created, renamed, replaced):
        with pytest.raises(RollbackConflict):
            service.rollback(op.id)
    assert files(root) == before


def test_paths_outside_root(service: FileService, root: Path) -> None:
    outside = root.parent / "outside"
    outside.mkdir()
    source = write(outside / "x.srt", OLD)
    (root / "link").symlink_to(outside)
    for target in (root / ".." / "outside" / "y.srt", outside / "y.srt", root / "link" / "y.srt"):
        with pytest.raises(OutsideRoot):
            service.create(target, NEW)
    with pytest.raises(OutsideRoot):
        service.rename(root / "link" / "x.srt", root / "x.srt", fingerprint(source))
    assert files(outside) == {"x.srt": OLD}


def test_video_files_are_never_targets(service: FileService, root: Path) -> None:
    video, subtitle = write(root / "film.mkv", OLD), write(root / "film.srt", OLD)
    expected = fingerprint(video)
    for call in (
        lambda: service.create(root / "new.mkv", NEW),
        lambda: service.replace(video, NEW, expected),
        lambda: service.rename(video, root / "film.en.srt", expected),
        lambda: service.rename(subtitle, root / "film2.mkv", expected),
        lambda: service.create(root / ".submon-1.srt", NEW),
    ):
        with pytest.raises(UnsafeName):
            call()
    assert files(root) == {"film.mkv": OLD, "film.srt": OLD}


def test_links_and_special_files_are_never_changed(service: FileService, root: Path) -> None:
    video = write(root / "film.mkv", OLD)
    (root / "link.srt").symlink_to(video)
    os.mkfifo(root / "pipe.srt")
    for name in ("link.srt", "pipe.srt"):
        with pytest.raises(UnsafeName):
            service.replace(root / name, NEW, fingerprint(video))
    assert (root / "link.srt").is_symlink()


def test_missing_folder_is_refused_not_created(service: FileService, root: Path) -> None:
    with pytest.raises(FileOpError):
        service.create(root / "missing" / "film.srt", NEW)
    assert list(root.iterdir()) == []


@pytest.mark.parametrize("kind", ["create", "replace"])
def test_disk_full_while_staging(
    root: Path, journal: Journal, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    target = root / "film.srt"
    seen: list[str] = []
    service = FileService(root, journal, on_step=lambda _: seen.extend(o.id for o in journal.unfinished()))
    if kind == "replace":
        write(target, OLD)
    before, expected = files(root), fingerprint(write(root.parent / "same", OLD))
    monkeypatch.setattr(os, "write", refuse(errno.ENOSPC))
    with pytest.raises(OSError, match="No space"):
        service.create(target, NEW) if kind == "create" else service.replace(target, NEW, expected)
    assert files(root) == before
    assert journal.get(seen[0]).state is State.FAILED


def test_journal_ids_cannot_be_paths(journal: Journal) -> None:
    with pytest.raises(FileOpError):
        journal.get("../../etc/passwd")


def before_fallback(monkeypatch: pytest.MonkeyPatch, action: Callable[[], None]) -> None:
    """Acts once, between the refused move and the way that is tried next."""
    left = [action]

    def act_then_refuse(*_: Any) -> None:
        while left:
            left.pop()()
        raise OSError(errno.EINVAL, "refused")

    monkeypatch.setattr(primitives, "_rename_no_replace", act_then_refuse)


def save_over(path: Path, content: bytes) -> None:
    write(path.with_name("theirs"), content).replace(path)


@pytest.mark.parametrize("kind", ["rename", "replace"])
def test_file_saved_before_the_fallback_survives(
    root: Path, journal: Journal, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    source = write(root / "film.srt", OLD)
    service = FileService(root, journal)
    before_fallback(monkeypatch, lambda: save_over(source, OTHER))
    with pytest.raises(FingerprintMismatch):
        change(service, root, kind)
    assert files(root) == {"film.srt": OTHER}


@pytest.mark.parametrize("kind", ["create", "rename", "replace"])
@pytest.mark.parametrize("fallback", [False, True])
def test_file_saved_during_rollback_survives(
    root: Path, journal: Journal, monkeypatch: pytest.MonkeyPatch, kind: str, fallback: bool
) -> None:
    write(root / "film.srt", OLD)
    target = root / ("film.srt" if kind == "replace" else "new.srt")
    service = FileService(root, journal)
    op = change(service, root, kind)
    if fallback:
        before_fallback(monkeypatch, lambda: save_over(target, OTHER))
    else:
        move = primitives._rename_no_replace

        def save_then_move(*args: Any) -> None:
            if not (root / "done").exists():
                (root / "done").touch()
                save_over(target, OTHER)
            move(*args)

        monkeypatch.setattr(primitives, "_rename_no_replace", save_then_move)
    with pytest.raises(RollbackConflict):
        service.rollback(op.id)
    assert target.read_bytes() == OTHER
    assert journal.get(op.id).state is State.FAILED
    assert list(root.glob(".submon-*.tmp")) == []


@pytest.mark.parametrize("kind", ["create", "rename", "replace"])
@pytest.mark.parametrize("lasting", [False, True])
def test_disk_error_after_the_last_move(
    root: Path, journal: Journal, method: str, monkeypatch: pytest.MonkeyPatch, kind: str, lasting: bool
) -> None:
    write(root / "film.srt", OLD)
    sync, failing, once = os.fsync, [], [1]

    def fail(handle: int) -> None:
        if failing and os.path.samestat(os.fstat(handle), root.stat()):
            if not lasting:
                failing.clear()
            raise OSError(errno.EIO, "broken")
        sync(handle)

    monkeypatch.setattr(os, "fsync", fail)

    def break_disk(state: State) -> None:
        if state is State.PUBLISHED and once:
            failing.append(once.pop())

    service = FileService(root, journal, on_step=break_disk)
    if lasting:
        with pytest.raises(OSError, match="broken"):
            change(service, root, kind)
        failing.clear()
        monkeypatch.undo()
        op = FileService(root, journal).recover()[0]
    else:
        op = change(service, root, kind)
    assert op.state is State.COMMITTED
    assert FileService(root, journal).rollback(op.id).state is State.ROLLED_BACK
    assert files(root) == {"film.srt": OLD}


def test_source_swapped_for_a_link_is_put_back(root: Path, journal: Journal, method: str) -> None:
    source, video = write(root / "film.srt", OLD), write(root / "film.mkv", OTHER)

    def swap(state: State) -> None:
        if state in (State.ORIGINAL_MOVED, State.PUBLISHED) and source.is_file() and not source.is_symlink():
            source.unlink()
            source.symlink_to(video)

    with pytest.raises(FileOpError):
        FileService(root, journal, on_step=swap).rename(source, root / "new.srt", fingerprint(source))
    assert source.is_symlink()
    assert sorted(path.name for path in root.iterdir()) == ["film.mkv", "film.srt"]


def test_rollback_refuses_a_folder_that_became_a_link(service: FileService, root: Path) -> None:
    folder, outside = root / "film", root.parent / "outside"
    folder.mkdir()
    outside.mkdir()
    created = service.create(folder / "a.srt", NEW)
    source = write(folder / "b.srt", OLD)
    renamed = service.rename(source, root / "b.srt", fingerprint(source))
    folder.rename(root / "moved")
    folder.symlink_to(outside)
    write(outside / "a.srt", NEW)
    for op in (created, renamed):
        with pytest.raises(OutsideRoot):
            service.rollback(op.id)
    assert files(outside) == {"a.srt": NEW}
    assert (root / "b.srt").exists()


def test_second_rollback_waits_for_the_first(root: Path, journal: Journal) -> None:
    second: list[bool] = []

    def try_lock(state: State) -> None:
        if state is State.ROLLING_BACK and not second:
            with (journal.directory / "lock").open("w") as file:
                try:
                    fcntl.flock(file, fcntl.LOCK_SH | fcntl.LOCK_NB)
                    second.append(True)
                except BlockingIOError:
                    second.append(False)

    service = FileService(root, journal, on_step=try_lock)
    service.rollback(service.create(root / "film.srt", NEW).id)
    assert second == [False]


def test_replacement_never_gets_wider_or_special_permissions(
    root: Path, journal: Journal, monkeypatch: pytest.MonkeyPatch
) -> None:
    target, write_bytes, seen = write(root / "film.srt", OLD), os.write, []

    def watch(handle: int, data: Any) -> int:
        seen.append(os.fstat(handle).st_mode & 0o7777)
        return write_bytes(handle, data)

    target.chmod(0o6750)
    monkeypatch.setattr(os, "write", watch)
    FileService(root, journal).replace(target, NEW, fingerprint(target))
    assert 0o600 in seen
    assert target.stat().st_mode & 0o7777 == 0o750


def test_file_with_the_working_name_is_not_deleted(
    root: Path, journal: Journal, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixed = uuid.UUID(int=1)
    monkeypatch.setattr(uuid, "uuid4", lambda: fixed)
    theirs = write(root / f".submon-{fixed.hex}.tmp", OTHER)
    with pytest.raises(TargetExists):
        FileService(root, journal).create(root / "film.srt", NEW)
    assert files(root) == {theirs.name: OTHER}
    assert journal.unfinished() == []


def test_folder_named_like_a_subtitle(root: Path) -> None:
    (root / "film.srt").mkdir()
    before = len(list(Path("/proc/self/fd").iterdir()))
    for _ in range(5):
        with pytest.raises(UnsafeName):
            fingerprint(root / "film.srt")
    assert len(list(Path("/proc/self/fd").iterdir())) == before


def test_unreadable_file_leaves_nothing_open(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = write(root / "film.srt", OLD)
    before = len(list(Path("/proc/self/fd").iterdir()))
    with monkeypatch.context() as patch:
        patch.setattr(os, "fstat", refuse(errno.EIO))
        with pytest.raises(OSError, match="error"):
            fingerprint(path)
    assert len(list(Path("/proc/self/fd").iterdir())) == before


@pytest.mark.parametrize(("original", "expected"), [(0o640, 0o600), (0o664, 0o644), (0o604, 0o604)])
def test_replacement_in_another_group_gives_that_group_no_extra_access(
    root: Path, monkeypatch: pytest.MonkeyPatch, original: int, expected: int
) -> None:
    owner = types.SimpleNamespace(st_uid=os.getuid(), st_gid=os.getgid() + 1, st_mode=original)
    monkeypatch.setattr(os, "fchown", refuse(errno.EPERM))
    with Held(root, [root / "film.srt"]) as held:
        handle = primitives.create_new(held.entry(root / "film.srt"), private=True)
        primitives.fill(handle, NEW, cast(os.stat_result, owner))
        os.close(handle)
    assert (root / "film.srt").stat().st_mode & 0o777 == expected


@pytest.fixture
def claiming(monkeypatch: pytest.MonkeyPatch) -> None:
    allow_only("claim", monkeypatch.setattr)


def after_claim(monkeypatch: pytest.MonkeyPatch, target: Path, action: Callable[[], object]) -> None:
    """Acts once, when the target name is taken but does not have its file yet."""
    claim, left = os.symlink, [action]

    def claim_then_act(text: str, name: str, *, dir_fd: int) -> None:
        claim(text, name, dir_fd=dir_fd)
        while left and name == target.name:
            left.pop()()

    monkeypatch.setattr(os, "symlink", claim_then_act)


def target_of(kind: str, root: Path) -> Path:
    return root / ("film.srt" if kind == "replace" else "new.srt")


def content_somewhere(root: Path, content: bytes) -> bool:
    return any(path.read_bytes() == content for path in root.iterdir())


@pytest.mark.usefixtures("claiming")
def test_claiming_keeps_the_file_itself(root: Path) -> None:
    source = write(root / "film.srt", OLD)
    with source.open("ab") as editor:
        source.chmod(0o444)
        before = source.stat()
        assert move(source, root / "new.srt") == "claim"
        editor.write(OTHER)
    after = (root / "new.srt").stat()
    assert (after.st_ino, after.st_mode) == (before.st_ino, before.st_mode)
    assert files(root) == {"new.srt": OLD + OTHER}


@pytest.mark.usefixtures("claiming")
@pytest.mark.parametrize("content", [b"x", OLD[:2], OTHER * 1000])
@pytest.mark.parametrize("kind", KINDS)
def test_file_saved_under_a_claimed_name_survives(
    root: Path, journal: Journal, monkeypatch: pytest.MonkeyPatch, kind: str, content: bytes
) -> None:
    write(root / "film.srt", OLD)
    target = target_of(kind, root)
    after_claim(monkeypatch, target, lambda: save_over(target, content))
    with pytest.raises(TargetExists):
        change(FileService(root, journal), root, kind)
    assert target.read_bytes() == content
    assert content_somewhere(root, OLD)
    assert journal.unfinished() == []


@pytest.mark.parametrize("kind", KINDS)
def test_another_program_that_only_just_opened_the_file_is_left_alone(
    root: Path, journal: Journal, method: str, kind: str
) -> None:
    write(root / "film.srt", OLD)
    target, opened = target_of(kind, root), []

    def open_target(state: State) -> None:
        if state is State.PUBLISHED and not opened:
            opened.append(target.open("wb"))

    with pytest.raises(TargetExists):
        change(FileService(root, journal, on_step=open_target), root, kind)
    with opened[0] as editor:
        editor.write(OTHER)
    assert target.read_bytes() == OTHER
    assert content_somewhere(root, OLD)


@pytest.mark.usefixtures("claiming")
@pytest.mark.parametrize("kind", KINDS)
def test_program_that_opens_a_claimed_name_is_told_so(
    root: Path, journal: Journal, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    write(root / "film.srt", OLD)
    target, told = target_of(kind, root), []

    def open_target() -> None:
        with pytest.raises(NotADirectoryError):
            target.open("wb")
        told.append(True)

    after_claim(monkeypatch, target, open_target)
    service = FileService(root, journal)
    op = change(service, root, kind)
    assert told
    assert fingerprint(target) == op.result
    service.rollback(op.id)
    assert files(root) == {"film.srt": OLD}


@pytest.mark.usefixtures("claiming")
@pytest.mark.parametrize("kind", KINDS)
def test_full_disk_loses_no_subtitle(
    root: Path, journal: Journal, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    write(root / "film.srt", OLD)

    def fill_disk(state: State) -> None:
        if state is State.PUBLISHED:
            monkeypatch.setattr(os, "symlink", refuse(errno.ENOSPC))

    with pytest.raises(OSError, match="No space"):
        change(FileService(root, journal, on_step=fill_disk), root, kind)
    assert content_somewhere(root, OLD)
    monkeypatch.undo()
    FileService(root, journal).recover()
    assert files(root) == {"film.srt": OLD}
    assert journal.unfinished() == []


@pytest.mark.usefixtures("claiming")
@pytest.mark.parametrize("kind", KINDS)
def test_unsupported_filesystem_changes_nothing(
    root: Path, journal: Journal, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    write(root / "film.srt", OLD)
    monkeypatch.setattr(os, "symlink", refuse(errno.EPERM))
    with pytest.raises(UnsupportedFilesystem):
        change(FileService(root, journal), root, kind)
    assert files(root) == {"film.srt": OLD}
    assert journal.unfinished() == []


def test_link_whose_old_name_cannot_be_removed_is_not_called_taken(
    root: Path, journal: Journal, monkeypatch: pytest.MonkeyPatch
) -> None:
    allow_only("link", monkeypatch.setattr)
    monkeypatch.setattr(os, "unlink", refuse(errno.EPERM))
    with pytest.raises(PermissionError):
        FileService(root, journal).create(root / "new.srt", NEW)
    monkeypatch.undo()
    assert [op.state for op in FileService(root, journal).recover()] == [State.COMMITTED]
    assert files(root) == {"new.srt": NEW}


def interrupt_when_claimed(
    root: Path, journal: Journal, monkeypatch: pytest.MonkeyPatch, kind: str, target: Path
) -> None:
    with monkeypatch.context() as patch:
        after_claim(patch, target, refuse_with(KeyboardInterrupt))
        with pytest.raises(KeyboardInterrupt):
            change(FileService(root, journal), root, kind)


@pytest.mark.parametrize("kind", KINDS)
def test_recovery_leaves_the_new_file_of_another_program_alone(
    root: Path, journal: Journal, method: str, kind: str
) -> None:
    write(root / "film.srt", OLD)
    target = target_of(kind, root)

    with pytest.raises(KeyboardInterrupt):
        change(FileService(root, journal, on_step=stopped_at(State.PUBLISHED)), root, kind)
    with target.open("wb") as editor:
        target.chmod(0o600)
        FileService(root, journal).recover()
        editor.write(OTHER)
    assert target.read_bytes() == OTHER
    assert content_somewhere(root, OLD)


@pytest.mark.usefixtures("claiming")
@pytest.mark.parametrize("kind", KINDS)
def test_recovery_reports_a_file_edited_meanwhile(
    root: Path, journal: Journal, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    write(root / "film.srt", OLD)
    target = target_of(kind, root)
    interrupt_when_claimed(root, journal, monkeypatch, kind, target)
    write(Path(journal.unfinished()[0].shelf), OTHER)
    assert [op.state for op in FileService(root, journal).recover()] == [State.FAILED]
    assert target.read_bytes() == OTHER


@pytest.mark.usefixtures("claiming")
@pytest.mark.parametrize("kind", ["rename", "replace"])
def test_original_edited_while_its_return_was_interrupted_stays_visible(
    root: Path, journal: Journal, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    film, service = write(root / "film.srt", OLD), FileService(root, journal)
    op = change(service, root, kind)
    stop_after_claim(service, op.id, film, monkeypatch)
    write(Path(str(op.backup)), OTHER)
    assert service.recover()[0].state is State.FAILED
    assert film.read_bytes() == OTHER


@pytest.mark.usefixtures("claiming")
@pytest.mark.parametrize("kind", ["rename", "replace"])
def test_crash_before_the_original_is_taken_leaves_it_there(
    root: Path, journal: Journal, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    film = write(root / "film.srt", OLD)
    monkeypatch.setattr(uuid, "uuid4", lambda: uuid.UUID(int=1))
    interrupt_when_claimed(root, journal, monkeypatch, kind, root / f".submon-{uuid.UUID(int=1).hex}.bak")
    assert film.read_bytes() == OLD
    assert [op.state for op in FileService(root, journal).recover()] == [State.ROLLED_BACK]
    assert files(root) == {"film.srt": OLD}
    assert len(list(root.iterdir())) == 1


def test_empty_private_subtitle_can_be_moved(root: Path, method: str) -> None:
    source = write(root / "a.srt", b"")
    source.chmod(0o600)
    assert move(source, root / "b.srt") == method
    assert files(root) == {"b.srt": b""}


def stop_after_claim(service: FileService, op_id: str, target: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with monkeypatch.context() as patch:
        after_claim(patch, target, refuse_with(KeyboardInterrupt))
        with pytest.raises(KeyboardInterrupt):
            service.rollback(op_id)


@pytest.mark.usefixtures("claiming")
@pytest.mark.parametrize("original", [b"", OLD])
@pytest.mark.parametrize("kind", KINDS)
def test_interrupted_return_of_a_changed_file_is_finished(
    root: Path, journal: Journal, monkeypatch: pytest.MonkeyPatch, kind: str, original: bytes
) -> None:
    write(root / "film.srt", original)
    target, service = target_of(kind, root), FileService(root, journal)
    op = change(service, root, kind)
    before_fallback(monkeypatch, lambda: save_over(target, original + OTHER))
    stop_after_claim(service, op.id, target, monkeypatch)
    assert service.recover()[0].state is State.FAILED
    assert target.read_bytes() == original + OTHER


@pytest.mark.usefixtures("claiming")
def test_interrupted_return_leaves_no_claim(
    root: Path, journal: Journal, monkeypatch: pytest.MonkeyPatch
) -> None:
    film, service = write(root / "film.srt", OLD), FileService(root, journal)
    op = change(service, root, "rename")
    before_fallback(monkeypatch, lambda: write(film, OTHER))
    stop_after_claim(service, op.id, root / "new.srt", monkeypatch)
    film.unlink()
    assert service.recover()[0].state is State.ROLLED_BACK
    assert files(root) == {"film.srt": OLD}


def refuse_with(error: type[BaseException]) -> Callable[[], None]:
    def fail() -> None:
        raise error

    return fail


def test_taking_aside_never_overwrites(root: Path, method: str) -> None:
    source, private = write(root / "film.srt", OLD), write(root / ".submon-1.bak", OTHER)
    with pytest.raises(TargetExists), Held(root, [source]) as held:
        take_aside(held.entry(source), held.entry(private))
    assert files(root) == {"film.srt": OLD, ".submon-1.bak": OTHER}


@pytest.mark.parametrize("kind", KINDS)
def test_changed_file_survives_a_rollback_killed_after_taking_it(
    root: Path, journal: Journal, method: str, kind: str
) -> None:
    write(root / "film.srt", OLD)
    target, steps = target_of(kind, root), []

    def stop_after_taking(state: State) -> None:
        if state is not State.ROLLING_BACK:
            return
        if steps:
            raise KeyboardInterrupt
        steps.append(1)

    service = FileService(root, journal, on_step=stop_after_taking)
    op = change(service, root, kind)
    with pytest.raises(KeyboardInterrupt):
        service.rollback(op.id)
    # As if the other program had saved just before the file was taken.
    write(Path(op.shelf), OLD + OTHER)
    assert FileService(root, journal).recover()[0].state is State.FAILED
    assert target.read_bytes() == OLD + OTHER


@pytest.mark.usefixtures("claiming")
@pytest.mark.parametrize("recovering", [False, True])
def test_swap_that_left_the_claim_is_reported(
    root: Path, journal: Journal, monkeypatch: pytest.MonkeyPatch, recovering: bool
) -> None:
    """A share that merges disks could move the file on one disk and keep showing the claim on another."""
    target, elsewhere = root / "new.srt", root.parent / "other-disk"
    real = os.rename
    if recovering:
        interrupt_when_claimed(root, journal, monkeypatch, "create", target)

    def rename_on_another_disk(source: str, new: str, *, src_dir_fd: int, dst_dir_fd: int) -> None:
        real(source, elsewhere if new == target.name else new, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)

    monkeypatch.setattr(os, "rename", rename_on_another_disk)
    if recovering:
        FileService(root, journal).recover()
    else:
        with pytest.raises(FileOpError, match="did not replace"):
            change(FileService(root, journal), root, "create")
    [op] = journal.unfinished()
    assert fingerprint(elsewhere) == op.result


LOOKS_AND_CHANGES = ("open", "stat", "lstat", "readlink", "scandir", "symlink", "link", "rename", "unlink")


def before_call(patch: pytest.MonkeyPatch, number: int, act: Callable[[], None]) -> list[str]:
    """Acts once, just before that call which looks at the disk or changes it. Gives all calls."""
    calls: list[str] = []
    acting: list[bool] = []

    def count(name: str, real: Callable[..., Any]) -> Callable[..., Any]:
        def counted(*args: Any, **kwargs: Any) -> Any:
            of_the_library = name != "unlink" or "dir_fd" in kwargs
            if not acting and of_the_library:
                calls.append(name)
                if len(calls) == number:
                    acting.append(True)
                    act()
                    acting.clear()
            return real(*args, **kwargs)

        return counted

    for name in LOOKS_AND_CHANGES:
        patch.setattr(os, name, count(name, getattr(os, name)))
    patch.setattr(primitives, "_rename_no_replace", count("move", primitives._rename_no_replace))
    return calls


def everything(folder: Path) -> dict[str, bytes | str]:
    return {
        str(path.relative_to(folder)): str(path.readlink()) if path.is_symlink() else path.read_bytes()
        for path in folder.rglob("*")
        if path.is_symlink() or path.is_file()
    }


@pytest.mark.parametrize("undoing", [False, True])
@pytest.mark.parametrize("swapped", ["film", "film/season"])
@pytest.mark.parametrize("kind", KINDS)
def test_folder_swapped_for_a_link_redirects_nothing(
    tmp_path: Path, method: str, kind: str, swapped: str, undoing: bool
) -> None:
    for number in range(1, 400):
        place = tmp_path / str(number)
        root, outside, away = place / "library", place / "outside", place / "library" / "moved"
        folder = root / "film" / "season"
        folder.mkdir(parents=True)
        write(folder / "film.srt", OLD)
        service, before = FileService(root, Journal(place / "journal")), {}

        def swap(place: Path = root / swapped, outside: Path = outside, away: Path = away) -> None:
            # The same files wait there, so that a check of what they hold cannot tell.
            shutil.copytree(place, outside, symlinks=True)
            before.update(everything(outside))  # noqa: B023
            place.rename(away)
            place.symlink_to(outside)

        op = change(service, folder, kind) if undoing else None
        with pytest.MonkeyPatch.context() as patch:
            calls = before_call(patch, number, swap)
            try:
                service.rollback(op.id) if op else change(service, folder, kind)
                finished = True
            except FileOpError, OSError:
                finished = False
        if len(calls) < number:
            assert finished
            assert number > 20
            return
        assert everything(outside) == before, (number, calls)
        if finished and not undoing:
            assert not {"move", "link", "rename", "symlink", "unlink"} & set(calls[number - 1 :])
        assert FileService(root, Journal(place / "journal")).recover() is not None
        assert everything(outside) == before, (number, calls)

        (root / swapped).unlink()
        away.rename(root / swapped)
        FileService(root, Journal(place / "journal")).recover()
        assert Journal(place / "journal").unfinished() == []
        left = {name: content for name, content in files(folder).items() if not name.endswith(".bak")}
        if undoing and not finished:
            assert left in (START, RESULT[kind]), (number, calls)
        else:
            assert left == (START if undoing or not finished else RESULT[kind]), (number, calls)
    raise AssertionError("never finished")


def test_trying_a_folder_leaves_nothing(root: Path, journal: Journal) -> None:
    write(root / "film.srt", OLD)
    seen: list[set[str]] = []

    def look(_: State) -> None:
        seen.append({path.name for path in root.iterdir()} - {"film.srt"})

    FileService(root, journal, on_step=look).can_write(root)
    made = {name for names in seen for name in names}
    assert {name.rpartition(".")[2] for name in made} == {"tmp", "trial"}
    assert all(name.startswith(".submon-") for name in made)
    assert max(map(len, seen)) == 1
    assert files(root) == {"film.srt": OLD}
    assert journal.unfinished() == []


@pytest.mark.parametrize(
    ("call", "code"),
    [
        ("open", errno.EROFS),
        ("open", errno.EACCES),
        ("write", errno.ENOSPC),
        ("write", errno.EIO),
    ],
)
def test_folder_that_cannot_be_written_says_why(
    root: Path,
    journal: Journal,
    monkeypatch: pytest.MonkeyPatch,
    call: str,
    code: int,
) -> None:
    if call == "open":
        refuse_new_files(monkeypatch, code)
    else:
        monkeypatch.setattr(os, call, refuse(code))
    with pytest.raises(CannotWrite) as raised:
        FileService(root, journal).can_write(root)
    assert raised.value.code == code
    assert list(root.iterdir()) == []
    assert journal.unfinished() == []


def test_only_folders_of_the_library_are_tried(root: Path, journal: Journal) -> None:
    outside = root.parent / "outside"
    outside.mkdir()
    (root / "link").symlink_to(outside)
    for folder in (outside, root / "link", root / ".." / "outside"):
        with pytest.raises(OutsideRoot):
            FileService(root, journal).can_write(folder)
    with pytest.raises(FileOpError):
        FileService(root, journal).can_write(root / "missing")
    assert list(outside.iterdir()) == []


def test_file_that_could_not_be_removed_again_is_a_refusal(
    root: Path, journal: Journal, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Some shares let everybody add files, and nobody remove them."""
    with monkeypatch.context() as patch:
        patch.setattr(os, "unlink", refuse(errno.EACCES))
        with pytest.raises(CannotWrite):
            FileService(root, journal).can_write(root)
    assert [op.state for op in FileService(root, journal).recover()] == [State.ROLLED_BACK]
    assert list(root.iterdir()) == []


def test_filesystem_where_nothing_can_be_published_is_refused(
    root: Path, journal: Journal, monkeypatch: pytest.MonkeyPatch
) -> None:
    allow_only("claim", monkeypatch.setattr)
    monkeypatch.setattr(os, "symlink", refuse(errno.EPERM))
    with pytest.raises(UnsupportedFilesystem):
        FileService(root, journal).can_write(root)
    assert list(root.iterdir()) == []
    assert journal.unfinished() == []


def test_full_disk_of_the_journal_is_not_that_of_the_library(
    root: Path, journal: Journal, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Journal, "_write", refuse(errno.ENOSPC))
    with pytest.raises(JournalUnusable):
        FileService(root, journal).can_write(root)


def test_library_folder_swapped_for_a_link_is_not_followed(root: Path, journal: Journal) -> None:
    outside = root.parent / "outside"
    root.rename(root.parent / "moved")
    outside.mkdir()
    write(outside / "film.srt", OLD)
    root.symlink_to(outside)
    service = FileService(root, journal)
    for act in (
        lambda: service.can_write(root),
        lambda: service.create(root / "new.srt", NEW),
        lambda: service.replace(root / "film.srt", NEW, fingerprint(root / "film.srt")),
    ):
        with pytest.raises(OutsideRoot):
            act()
    assert everything(outside) == {"film.srt": OLD}


@pytest.mark.parametrize("content", [OTHER, b"", crash_child.NEW])
@pytest.mark.parametrize("kind", ["create", "replace"])
def test_file_that_another_program_put_under_the_private_name_is_kept(
    root: Path, journal: Journal, caplog: pytest.LogCaptureFixture, kind: str, content: bytes
) -> None:
    write(root / "film.srt", OLD)
    with pytest.raises(KeyboardInterrupt):
        change(FileService(root, journal, on_step=stopped_at(State.STAGED)), root, kind)
    [op] = journal.unfinished()
    theirs = write(Path(op.shelf), content)
    assert [each.state for each in FileService(root, journal).recover()] == [State.ROLLED_BACK]
    assert files(root) == {"film.srt": OLD, theirs.name: content}
    assert journal.get(op.id).kept == (theirs.name,)
    assert theirs.name in caplog.text
    assert str(root) not in caplog.text


@pytest.mark.parametrize("content", [OTHER, crash_child.NEW + OTHER])
def test_private_file_that_was_replaced_meanwhile_is_kept(
    root: Path, journal: Journal, content: bytes
) -> None:
    with pytest.raises(KeyboardInterrupt):
        change(FileService(root, journal, on_step=stopped_at(State.STAGED, 3)), root, "create")
    [op] = journal.unfinished()
    save_over(Path(op.shelf), content)
    FileService(root, journal).recover()
    assert files(root) == {Path(op.shelf).name: content}


@pytest.mark.parametrize("length", [0, 1, 1500, len(crash_child.NEW)])
def test_private_file_that_was_cut_off_is_removed(root: Path, journal: Journal, length: int) -> None:
    with pytest.raises(KeyboardInterrupt):
        change(FileService(root, journal, on_step=stopped_at(State.STAGED, 2)), root, "create")
    [op] = journal.unfinished()
    write(Path(op.shelf), crash_child.NEW[:length])
    FileService(root, journal).recover()
    assert files(root) == {}
    assert {path.name for path in journal.directory.iterdir()} == {"lock", "done"}


@pytest.mark.parametrize("kind", KINDS)
def test_equal_file_of_another_program_is_not_taken_for_a_finished_change(
    root: Path, journal: Journal, method: str, kind: str
) -> None:
    write(root / "film.srt", OLD)
    target = target_of(kind, root)
    with pytest.raises(KeyboardInterrupt):
        change(FileService(root, journal, on_step=stopped_at(State.PUBLISHED)), root, kind)
    [op] = journal.unfinished()
    theirs = OLD if kind == "rename" else crash_child.NEW
    write(target, theirs)
    service = FileService(root, journal)
    [ended] = service.recover()
    assert ended.state in (State.ROLLED_BACK, State.FAILED)
    with pytest.raises(FileOpError):
        service.rollback(op.id)
    left = files(root)
    assert left.pop(target.name) == theirs
    assert list(left.values()) == [OLD]
    assert list(root.glob("*.tmp")) == []


@pytest.mark.parametrize("kind", KINDS)
def test_undoing_changes_nothing_in_a_folder_that_was_moved_away(
    tmp_path: Path, journal: Journal, method: str, kind: str
) -> None:
    root, away = tmp_path / "library", tmp_path / "away"
    folder = root / "film"
    folder.mkdir(parents=True)
    write(folder / "film.srt", OLD)
    op = change(FileService(root, journal), folder, kind)
    before = everything(folder)

    def move(state: State) -> None:
        if state is State.ROLLING_BACK and folder.exists():
            folder.rename(away)

    with pytest.raises(OutsideRoot):
        FileService(root, journal, on_step=move).rollback(op.id)
    assert everything(away) == before
    assert journal.get(op.id).state is State.COMMITTED
    away.rename(folder)
    assert FileService(root, journal).rollback(op.id).state is State.ROLLED_BACK
    assert files(folder) == {"film.srt": OLD}


def test_recovery_changes_nothing_in_a_folder_that_was_moved_away(
    tmp_path: Path, journal: Journal, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, away = tmp_path / "library", tmp_path / "away"
    folder = root / "film"
    folder.mkdir(parents=True)
    write(folder / "film.srt", OLD)
    with pytest.raises(KeyboardInterrupt):
        change(FileService(root, journal, on_step=stopped_at(State.PUBLISHED)), folder, "replace")
    before, real = everything(folder), os.fsync

    def move_then_sync(handle: int) -> None:
        if folder.exists():
            folder.rename(away)
        real(handle)

    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", move_then_sync)
        FileService(root, journal).recover()
    assert everything(away) == before
    away.rename(folder)
    assert [op.state for op in FileService(root, journal).recover()] == [State.ROLLED_BACK]
    assert files(folder) == {"film.srt": OLD}


@pytest.mark.parametrize("code", [errno.EIO, errno.EACCES])
@pytest.mark.parametrize("lasting", [False, True])
@pytest.mark.parametrize("kind", KINDS)
def test_folder_that_cannot_be_looked_at_after_saving(
    root: Path,
    journal: Journal,
    method: str,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    lasting: bool,
    code: int,
) -> None:
    write(root / "film.srt", OLD)
    real, failing = os.open, []

    def fail(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        if failing and flags & os.O_PATH:
            if not lasting:
                failing.clear()
            raise OSError(code, os.strerror(code))
        return real(path, flags, *args, **kwargs)

    seen: list[State] = []

    def break_disk(state: State) -> None:
        seen.append(state)
        if seen.count(State.PUBLISHED) == 2 and state is State.PUBLISHED:
            failing.append(True)

    monkeypatch.setattr(os, "open", fail)
    service = FileService(root, journal, on_step=break_disk)
    if lasting:
        with pytest.raises(FileOpError):
            change(service, root, kind)
        assert files(root) == {"film.srt": OLD}
    else:
        assert change(service, root, kind).state is State.COMMITTED
    assert journal.unfinished() == []


PARTS = [b"", crash_child.NEW[:20]]


@pytest.mark.parametrize("killed", [False, True])
@pytest.mark.parametrize("content", PARTS)
def test_trial_keeps_a_file_that_has_its_second_name(
    root: Path, journal: Journal, monkeypatch: pytest.MonkeyPatch, method: str, content: bytes, killed: bool
) -> None:
    monkeypatch.setattr(os, "urandom", lambda size: (crash_child.NEW * 9)[:size])
    theirs: list[Path] = []

    def take_the_name(state: State) -> None:
        if state is State.PUBLISHED and not theirs:
            theirs.append(write(Path(journal.unfinished()[0].target), content))
            if killed:
                raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt if killed else FileOpError):
        FileService(root, journal, on_step=take_the_name).can_write(root)
    FileService(root, journal).recover()
    assert files(root) == {theirs[0].name: content}
    assert journal.unfinished() == []


@pytest.mark.parametrize("content", PARTS)
@pytest.mark.parametrize(("state", "times"), [(State.STAGED, 3), (State.PUBLISHED, 1)])
def test_part_of_the_content_is_not_submons_once_all_of_it_was_written(
    root: Path, journal: Journal, state: State, times: int, content: bytes
) -> None:
    with pytest.raises(KeyboardInterrupt):
        change(FileService(root, journal, on_step=stopped_at(state, times)), root, "create")
    [op] = journal.unfinished()
    save_over(Path(op.shelf), content)
    FileService(root, journal).recover()
    assert files(root) == {Path(op.shelf).name: content}
    assert journal.get(op.id).kept == (Path(op.shelf).name,)


def test_private_file_is_checked_after_the_look_at_its_folder(
    root: Path, journal: Journal, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(KeyboardInterrupt):
        change(FileService(root, journal, on_step=stopped_at(State.PUBLISHED)), root, "create")
    [op] = journal.unfinished()
    real = Held.are_in_place

    def look(held: Held) -> bool:
        save_over(Path(op.shelf), OTHER)
        return real(held)

    monkeypatch.setattr(Held, "are_in_place", look)
    FileService(root, journal).recover()
    assert files(root) == {Path(op.shelf).name: OTHER}


@pytest.mark.parametrize("as_link", [False, True])
@pytest.mark.parametrize("kind", ["create", "replace"])
def test_file_that_took_the_place_of_the_staged_one_is_not_published(
    root: Path, journal: Journal, method: str, kind: str, as_link: bool
) -> None:
    write(root / "film.srt", OLD)
    theirs: list[Path] = []

    def swap(state: State) -> None:
        if state is State.PUBLISHED and not theirs:
            theirs.append(Path(journal.unfinished()[0].shelf))
            save_over(theirs[0], OTHER)
            if as_link:
                theirs[0].unlink()
                theirs[0].symlink_to("film.srt")

    with pytest.raises(FileOpError):
        change(FileService(root, journal, on_step=swap), root, kind)
    assert (root / "film.srt").read_bytes() == OLD
    assert {path.name for path in root.iterdir()} == {"film.srt", theirs[0].name}
    assert theirs[0].is_symlink() == as_link
    assert journal.unfinished() == []


@pytest.mark.parametrize("kind", KINDS)
def test_file_that_was_replaced_right_after_publishing_is_not_reported_as_saved(
    root: Path, journal: Journal, method: str, kind: str
) -> None:
    write(root / "film.srt", OLD)
    seen: list[State] = []

    def save_another(state: State) -> None:
        seen.append(state)
        if state is State.PUBLISHED and seen.count(state) == 2:
            save_over(target_of(kind, root), OTHER)

    with pytest.raises(FileOpError):
        change(FileService(root, journal, on_step=save_another), root, kind)
    assert target_of(kind, root).read_bytes() == OTHER
    assert kind == "rename" or content_somewhere(root, OLD)
    assert journal.unfinished() == []


def test_finished_entries_are_not_read_for_open_ones(root: Path, journal: Journal) -> None:
    op = change(FileService(root, journal), root, "create")
    assert journal.get(op.id) == op
    [entry] = journal.directory.rglob("*.json")
    entry.write_text("not JSON")
    assert journal.unfinished() == []


def test_open_entry_counts_when_a_crash_left_the_finished_one_too(root: Path, journal: Journal) -> None:
    write(root / "film.srt", OLD)
    op = change(FileService(root, journal), root, "replace")
    [entry] = journal.directory.rglob("*.json")
    finished = entry.read_bytes()
    with pytest.raises(KeyboardInterrupt):
        FileService(root, journal, on_step=stopped_at(State.ROLLING_BACK)).rollback(op.id)
    entry.write_bytes(finished)
    assert [each.state for each in FileService(root, journal).recover()] == [State.ROLLED_BACK]
    assert journal.get(op.id).state is State.ROLLED_BACK
    assert files(root) == {"film.srt": OLD}
