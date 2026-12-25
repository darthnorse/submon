"""Kills file operations at a chosen step and checks what is left. Also packed into spike/fs_check.pyz."""

import os
import signal
import sys
from pathlib import Path

from submon.files import primitives
from submon.files.journal import Journal, Operation, State
from submon.files.primitives import fingerprint
from submon.files.service import FileService

OLD, NEW = b"old\r\n", b"new\n" * 1000
KINDS = ["create", "rename", "replace"]
START = {"film.srt": OLD}
RESULT = {
    "create": {"film.srt": OLD, "new.srt": NEW},
    "rename": {"new.srt": OLD},
    "replace": {"film.srt": NEW},
}


class Fuse:
    def __init__(self, steps: int) -> None:
        self.steps = steps

    def __call__(self, _: State | None = None) -> None:
        self.steps -= 1
        if self.steps == 0:
            os.kill(os.getpid(), signal.SIGKILL)


def refuse_rename() -> None:
    """Leave only the move by hard link."""

    def refuse(*_: object) -> None:
        raise OSError(22, "refused")

    primitives._rename_no_replace = refuse  # type: ignore[assignment]


def burn_after_links(fuse: Fuse) -> None:
    """Adds a chance to die while a file has both names."""
    link = os.link

    def link_then_burn(*args: object, **kwargs: object) -> None:
        link(*args, **kwargs)  # type: ignore[arg-type]
        fuse()

    os.link = link_then_burn  # type: ignore[assignment]


def fresh(folder: Path) -> Path:
    (folder / "library").mkdir(parents=True)
    (folder / "library" / "film.srt").write_bytes(OLD)
    return folder


def files(folder: Path) -> dict[str, bytes]:
    return {path.name: path.read_bytes() for path in (folder / "library").iterdir()}


def visible(folder: Path) -> dict[str, bytes]:
    return {name: content for name, content in files(folder).items() if not name.endswith(".bak")}


def states(folder: Path) -> list[State]:
    journal = Journal(folder / "journal")
    return [journal.get(path.stem).state for path in journal.directory.glob("*.json")]


def service_for(folder: Path) -> FileService:
    return FileService(folder / "library", Journal(folder / "journal"))


def assert_settled(folder: Path, kind: str) -> None:
    left, found = visible(folder), states(folder)
    assert left in (START, RESULT[kind]), f"{kind} left {sorted(left)}"
    finished = left == RESULT[kind]
    # A crash can come before the first journal entry, so there may be none.
    assert set(found) <= {State.COMMITTED if finished else State.ROLLED_BACK}, f"{kind} ended as {found}"
    backups = [content for name, content in files(folder).items() if name.endswith(".bak")]
    assert backups == ([OLD] if kind == "replace" and finished else []), f"{kind} has the wrong backup"


def change(service: FileService, library: Path, kind: str) -> Operation:
    film, new = library / "film.srt", library / "new.srt"
    if kind == "create":
        return service.create(new, NEW)
    if kind == "rename":
        return service.rename(film, new, fingerprint(film))
    return service.replace(film, NEW, fingerprint(film))


def run_until_killed(folder: Path, action: str, steps: int) -> None:
    """The action is a kind of change, "recover", or the id of an operation to roll back."""
    fuse = Fuse(steps)
    burn_after_links(fuse)
    root = folder / "library"
    service = FileService(root, Journal(folder / "journal"), on_step=fuse)
    if action in KINDS:
        change(service, root, action)
    elif action == "recover":
        service.recover()
    else:
        service.rollback(action)


if __name__ == "__main__":
    if sys.argv[3] == "link":
        refuse_rename()
    run_until_killed(Path(sys.argv[1]), sys.argv[2], int(sys.argv[4]))
