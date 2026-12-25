import errno
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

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
    moving = State.PUBLISHED if kind == "rename" else State.ORIGINAL_MOVED

    def edit(state: State) -> None:
        if state is moving and source.exists():
            write(source, OTHER)

    service, expected = FileService(root, journal, on_step=edit), fingerprint(source)
    calls = {
        "rename": lambda: service.rename(source, root / "film.en.srt", expected),
        "replace": lambda: service.replace(source, NEW, expected),
    }
    with pytest.raises(FingerprintMismatch):
        calls[kind]()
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
