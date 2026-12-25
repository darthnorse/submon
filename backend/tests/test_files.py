import errno
import fcntl
import os
import types
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, cast

import pytest

from crash_child import change
from submon.files import primitives
from submon.files.journal import Journal, State
from submon.files.primitives import (
    FileOpError,
    FingerprintMismatch,
    OutsideRoot,
    RollbackConflict,
    TargetExists,
    UnsafeName,
    UnsupportedFilesystem,
    fingerprint,
    move_no_replace,
)
from submon.files.service import FileService

OLD, NEW, OTHER = b"old\r\n", b"new\n", b"someone else\n"


@pytest.fixture(params=["renameat2", "link"])
def method(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> str:
    if request.param == "link":
        monkeypatch.setattr(primitives, "_rename_no_replace", refuse(errno.EINVAL))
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
    os.link(source, root / "film.en.srt")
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


@pytest.mark.parametrize("code", [errno.EPERM, errno.EINVAL])
def test_unsupported_filesystem(
    root: Path, journal: Journal, monkeypatch: pytest.MonkeyPatch, code: int
) -> None:
    source = write(root / "film.srt", OLD)
    monkeypatch.setattr(primitives, "_rename_no_replace", refuse(code))
    monkeypatch.setattr(os, "link", refuse(code))
    service = FileService(root, journal)
    with pytest.raises(UnsupportedFilesystem):
        service.create(root / "new.srt", NEW)
    with pytest.raises(UnsupportedFilesystem):
        service.rename(source, root / "film.en.srt", fingerprint(source))
    with pytest.raises(UnsupportedFilesystem):
        service.replace(source, NEW, fingerprint(source))
    assert files(root) == {"film.srt": OLD}
    assert journal.unfinished() == []


def test_journal_ids_cannot_be_paths(journal: Journal) -> None:
    with pytest.raises(FileOpError):
        journal.get("../../etc/passwd")


def after_link(monkeypatch: pytest.MonkeyPatch, action: Callable[[], None]) -> None:
    link, left = os.link, [action]

    def link_then_act(*args: Any, **kwargs: Any) -> None:
        link(*args, **kwargs)
        while left:
            left.pop()()

    monkeypatch.setattr(primitives, "_rename_no_replace", refuse(errno.EINVAL))
    monkeypatch.setattr(os, "link", link_then_act)


def save_over(path: Path, content: bytes) -> None:
    write(path.with_name("theirs"), content).replace(path)


@pytest.mark.parametrize("kind", ["rename", "replace"])
def test_file_saved_during_a_link_move_survives(
    root: Path, journal: Journal, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    source = write(root / "film.srt", OLD)
    service = FileService(root, journal)
    after_link(monkeypatch, lambda: save_over(source, OTHER))
    with pytest.raises(FingerprintMismatch):
        change(service, root, kind)
    assert files(root) == {"film.srt": OTHER}


@pytest.mark.parametrize("kind", ["create", "rename", "replace"])
@pytest.mark.parametrize("by_link", [False, True])
def test_file_saved_during_rollback_survives(
    root: Path, journal: Journal, monkeypatch: pytest.MonkeyPatch, kind: str, by_link: bool
) -> None:
    write(root / "film.srt", OLD)
    target = root / ("film.srt" if kind == "replace" else "new.srt")
    service = FileService(root, journal)
    op = change(service, root, kind)
    if by_link:
        after_link(monkeypatch, lambda: save_over(target, OTHER))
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
    sync, failing = primitives.sync_folder, []

    def fail(folder: Path) -> None:
        if failing and folder == root:
            if not lasting:
                failing.clear()
            raise OSError(errno.EIO, "broken")
        sync(folder)

    monkeypatch.setattr(primitives, "sync_folder", fail)
    monkeypatch.setattr("submon.files.service.sync_folder", fail)
    service = FileService(
        root, journal, on_step=lambda state: failing.append(1) if state is State.PUBLISHED else None
    )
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
