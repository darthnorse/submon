"""Runs one file operation and kills itself without warning at the chosen step."""

import os
import signal
import sys
from pathlib import Path

from submon.files import primitives
from submon.files.journal import Journal, State
from submon.files.primitives import fingerprint
from submon.files.service import FileService

NEW = b"new\n" * 1000


class Fuse:
    def __init__(self, steps: int) -> None:
        self.steps = steps

    def __call__(self, _: State | None = None) -> None:
        self.steps -= 1
        if self.steps == 0:
            os.kill(os.getpid(), signal.SIGKILL)


def use_links(fuse: Fuse | None) -> None:
    """Move by hard link, with an extra chance to die while the file has both names."""

    def refuse(*_: object) -> None:
        raise OSError(22, "refused")

    primitives._rename_no_replace = refuse  # type: ignore[assignment]
    if fuse:
        link = os.link

        def link_then_burn(*args: object, **kwargs: object) -> None:
            link(*args, **kwargs)  # type: ignore[arg-type]
            fuse()

        os.link = link_then_burn  # type: ignore[assignment]


def main() -> None:
    folder, action, method, steps = Path(sys.argv[1]), sys.argv[2], sys.argv[3], int(sys.argv[4])
    fuse = Fuse(steps)
    if method == "link":
        use_links(fuse)
    root, journal = folder / "library", Journal(folder / "journal")
    service = FileService(root, journal, on_step=fuse)
    film = root / "film.srt"
    if action == "create":
        service.create(root / "new.srt", NEW)
    elif action == "rename":
        service.rename(film, root / "new.srt", fingerprint(film))
    elif action == "replace":
        service.replace(film, NEW, fingerprint(film))
    elif action == "recover":
        service.recover()
    else:
        service.rollback(action)


if __name__ == "__main__":
    main()
