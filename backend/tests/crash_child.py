"""Kills file operations at a chosen step and checks what is left. Also packed into spike/fs_check.pyz."""

import errno
import os
import signal
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

from submon.files import primitives
from submon.files.journal import Journal, Operation, State
from submon.files.primitives import Held, fingerprint, move_no_replace
from submon.files.service import FileService

OLD, NEW = b"old\r\n", b"new\n" * 1000
KINDS = ["create", "rename", "replace"]
START = {"film.srt": OLD}
RESULT = {
    "try": START,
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


METHODS = ["renameat2", "link", "claim"]


def allow_only(method: str, put: Callable[[object, str, object], None] = setattr) -> None:
    """Refuses the better ways to move a file, as some filesystems do."""

    def refuse(*_: object, **__: object) -> None:
        raise OSError(errno.EPERM, "refused")

    if method != "renameat2":
        put(primitives, "_rename_no_replace", refuse)
    if method == "claim":
        put(os, "link", refuse)


def burn_inside_moves(fuse: Fuse) -> None:
    """Adds chances to die while a file is made, is partly written, has both names or is claimed."""
    open_, link, write, rename = os.open, os.link, os.write, os.rename

    def open_then_burn(path: str, flags: int, *args: int, **kwargs: int) -> int:
        handle = open_(path, flags, *args, **kwargs)
        if flags & os.O_CREAT:
            fuse()
        return handle

    def link_then_burn(*args: object, **kwargs: object) -> None:
        link(*args, **kwargs)  # type: ignore[arg-type]
        fuse()

    def burn_then_write_a_part(handle: int, content: memoryview) -> int:
        fuse()
        return write(handle, content[:1500])

    def burn_then_rename(*args: object, **kwargs: object) -> None:
        fuse()
        rename(*args, **kwargs)  # type: ignore[arg-type]

    os.open = open_then_burn  # type: ignore[assignment]
    os.rename = burn_then_rename  # type: ignore[assignment]
    os.link = link_then_burn  # type: ignore[assignment]
    os.write = burn_then_write_a_part  # type: ignore[assignment]


def fresh(folder: Path) -> Path:
    (folder / "library").mkdir(parents=True)
    (folder / "library" / "film.srt").write_bytes(OLD)
    (folder / "usual-access").touch()
    return folder


def files(folder: Path) -> dict[str, bytes]:
    return {path.name: path.read_bytes() for path in (folder / "library").iterdir()}


def visible(folder: Path) -> dict[str, bytes]:
    """Without backups, and without empty files that SubMon made but was killed before it could note that."""
    noted = kept(folder)
    return {
        name: content
        for name, content in files(folder).items()
        if not name.endswith(".bak") and not (name in noted and not content)
    }


def kept(folder: Path) -> set[str]:
    journal = Journal(folder / "journal")
    return {name for path in journal.directory.rglob("*.json") for name in journal.get(path.stem).kept}


def states(folder: Path) -> list[State]:
    journal = Journal(folder / "journal")
    return [journal.get(path.stem).state for path in journal.directory.rglob("*.json")]


def service_for(folder: Path, on_step: Callable[[State], None] = lambda _: None) -> FileService:
    return FileService(folder / "library", Journal(folder / "journal"), on_step=on_step)


def require(correct: bool, problem: str) -> None:
    """Unlike an assert statement, this also works under "python -O"."""
    if not correct:
        raise AssertionError(problem)


def assert_settled(folder: Path, kind: str, *, undoing: bool = False) -> None:
    left, found = visible(folder), states(folder)
    finished = left == RESULT[kind] and not undoing and kind != "try"
    require(finished or left == START, f"{kind} left {sorted(left)}")
    # Only a change that was killed before its first journal entry leaves none.
    unrecorded = found == [] and not finished and not undoing
    end = State.COMMITTED if finished else State.ROLLED_BACK
    require(unrecorded or found == [end], f"{kind} ended as {found}")
    usual = (folder / "usual-access").stat().st_mode
    modes = {path.stat().st_mode for path in (folder / "library").iterdir() if path.name in left}
    require(modes == {usual}, f"{kind} changed who may read a file")
    backups = [content for name, content in files(folder).items() if name.endswith(".bak")]
    require(backups == ([OLD] if kind == "replace" and finished else []), f"{kind} has the wrong backup")


def move(source: Path, target: Path) -> str:
    with Held(Path("/"), (source, target)) as held:
        return move_no_replace(held.entry(source), held.entry(target))


def change(service: FileService, library: Path, kind: str) -> Operation:
    film, new = library / "film.srt", library / "new.srt"
    if kind == "create":
        return service.create(new, NEW)
    if kind == "rename":
        return service.rename(film, new, fingerprint(film))
    return service.replace(film, NEW, fingerprint(film))


def run_until_killed(folder: Path, action: str, steps: int) -> None:
    """The action is a kind of change, "try", "recover", or the id of an operation to roll back."""
    fuse = Fuse(steps)
    burn_inside_moves(fuse)
    service = service_for(folder, fuse)
    if action in KINDS:
        change(service, folder / "library", action)
    elif action == "try":
        service.can_write(folder / "library")
    elif action == "recover":
        service.recover()
    else:
        service.rollback(action)


def each_run(
    folder: Path, kind: str, undoing: bool, run: Callable[[Path, str, int], bool]
) -> Iterator[tuple[Path, bool]]:
    """Kills the change, or its undo, at every step until it finishes; yields whether it was killed."""
    for steps in range(1, 80):
        place = fresh(folder / str(steps))
        action = change(service_for(place), place / "library", kind).id if undoing else kind
        killed = run(place, action, steps)
        require(killed or steps > 3, f"{kind} was not interrupted at every step")
        yield place, killed
        if not killed:
            return
    raise AssertionError(f"{kind} never finished")


if __name__ == "__main__":
    allow_only(sys.argv[3])
    run_until_killed(Path(sys.argv[1]), sys.argv[2], int(sys.argv[4]))
