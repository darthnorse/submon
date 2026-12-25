import errno
import fcntl
import os
import subprocess
import types
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, cast

import pytest

from crash_child import KINDS, METHODS, allow_only, change
from submon.files import primitives
from submon.files.journal import Journal, State
from submon.files.primitives import (
    FileOpError,
    FingerprintMismatch,
    OutsideRoot,
    RollbackConflict,
    TargetExists,
    UnsafeName,
    fingerprint,
    move_no_replace,
    take_aside,
)
from submon.files.service import FileService

OLD, NEW, OTHER = b"old\r\n", b"new\n", b"someone else\n"


@pytest.fixture(params=METHODS)
def method(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setattr(primitives, "_rename_no_replace", primitives._rename_no_replace)
    monkeypatch.setattr(os, "link", os.link)
    allow_only(request.param)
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
    assert move_no_replace(write(root / "a.srt", OLD), root / "b.srt") == method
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
    sync, failing, once = primitives.sync_folder, [], [1]

    def fail(folder: Path) -> None:
        if failing and folder == root:
            if not lasting:
                failing.clear()
            raise OSError(errno.EIO, "broken")
        sync(folder)

    monkeypatch.setattr(primitives, "sync_folder", fail)
    monkeypatch.setattr("submon.files.service.sync_folder", fail)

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
    primitives.write_new(root / "film.srt", NEW, cast(os.stat_result, owner))
    assert (root / "film.srt").stat().st_mode & 0o777 == expected


@pytest.fixture
def copying(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(primitives, "_rename_no_replace", refuse(errno.EINVAL))
    monkeypatch.setattr(os, "link", refuse(errno.EPERM))


def during_copy(monkeypatch: pytest.MonkeyPatch, target: Path, action: Callable[[], None]) -> None:
    """Acts once, when the target has its name but not yet its content."""
    real, left = os.write, [action]

    def act_then_write(handle: int, content: Any) -> int:
        if left and target.exists() and os.path.samestat(os.fstat(handle), target.stat()):
            left.pop()()
        return real(handle, content)

    monkeypatch.setattr(os, "write", act_then_write)


@pytest.mark.usefixtures("copying")
def test_copy_keeps_mode_and_time(root: Path) -> None:
    source = write(root / "film.srt", OLD)
    source.chmod(0o640)
    os.utime(source, ns=(1_000_000_000, 2_000_000_000))
    assert move_no_replace(source, root / "new.srt") == "copy"
    assert files(root) == {"new.srt": OLD}
    moved = (root / "new.srt").stat()
    assert (moved.st_mode & 0o777, moved.st_mtime_ns) == (0o640, 2_000_000_000)


@pytest.mark.usefixtures("copying")
@pytest.mark.parametrize("in_place", [False, True])
@pytest.mark.parametrize("kind", KINDS)
def test_file_saved_during_a_copy_survives(
    root: Path, journal: Journal, monkeypatch: pytest.MonkeyPatch, kind: str, in_place: bool
) -> None:
    write(root / "film.srt", OLD)
    target = root / ("film.srt" if kind == "replace" else "new.srt")
    long = OTHER * 1000
    during_copy(monkeypatch, target, lambda: (write if in_place else save_over)(target, long) and None)
    with pytest.raises(TargetExists):
        change(FileService(root, journal), root, kind)
    # Both programs write to one file when the other one does not replace it, so only its tail is its own.
    assert target.read_bytes()[-5000:] == long[-5000:]
    originals = [path for path in root.iterdir() if path != target and path.read_bytes() == OLD]
    assert len(originals) == 1
    assert journal.unfinished() == []


@pytest.mark.usefixtures("copying")
@pytest.mark.parametrize("kind", KINDS)
def test_disk_full_during_a_copy_leaves_no_partial_file(
    root: Path, journal: Journal, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    write(root / "film.srt", OLD)
    target = root / ("film.srt" if kind == "replace" else "new.srt")
    during_copy(monkeypatch, target, refuse(errno.ENOSPC))
    with pytest.raises(OSError, match="No space"):
        change(FileService(root, journal), root, kind)
    assert files(root) == {"film.srt": OLD}
    assert journal.unfinished() == []


@pytest.mark.usefixtures("copying")
@pytest.mark.parametrize("kind", KINDS)
def test_interrupted_return_of_a_changed_file_is_finished(
    root: Path, journal: Journal, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    write(root / "film.srt", OLD)
    target, changed = root / ("film.srt" if kind == "replace" else "new.srt"), OTHER * 1000
    op = change(FileService(root, journal), root, kind)
    before_fallback(monkeypatch, lambda: save_over(target, changed))
    real, written = os.write, []

    def write_a_part_then_stop(handle: int, content: Any) -> int:
        if written:
            raise KeyboardInterrupt
        written.append(1)
        return real(handle, content[:1500])

    with monkeypatch.context() as patch:
        patch.setattr(os, "write", write_a_part_then_stop)
        with pytest.raises(KeyboardInterrupt):
            FileService(root, journal).rollback(op.id)
    assert target.read_bytes() == changed[:1500]
    assert FileService(root, journal).recover()[0].state is State.FAILED
    assert target.read_bytes() == changed
    assert [path for path in root.glob(".submon-*") if path.read_bytes() == changed] == []


def test_taking_aside_never_overwrites(root: Path, method: str) -> None:
    source, private = write(root / "film.srt", OLD), write(root / ".submon-1.bak", OTHER)
    with pytest.raises(TargetExists):
        take_aside(source, private)
    assert files(root) == {"film.srt": OLD, ".submon-1.bak": OTHER}
