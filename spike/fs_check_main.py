"""Check, in one empty folder, whether SubMon can change files safely on this filesystem."""

import argparse
import json
import os
import platform
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from submon.files.journal import Journal, State
from submon.files.primitives import TargetExists, fingerprint, move_no_replace
from submon.files.service import FileService

OLD, NEW = b"old\r\n", b"new\n" * 1000
RACERS, ROUNDS = 8, 25


class Check:
    def __init__(self, folder: Path) -> None:
        self.library = folder / "library"
        self.journal = folder / "journal"
        self.library.mkdir(parents=True)
        self.film = self.library / "film.srt"
        self.film.write_bytes(OLD)

    def service(self, on_step: Callable[[State], None] = lambda _: None) -> FileService:
        return FileService(self.library, Journal(self.journal), on_step=on_step)

    def expect(self, **files: bytes) -> None:
        found = {path.stem: path.read_bytes() for path in self.library.glob("[!.]*")}
        if found != files:
            raise AssertionError(f"expected {sorted(files)}, found {sorted(found)}, or their contents differ")


def change(service: FileService, film: Path, kind: str) -> str:
    new = film.with_name("new.srt")
    if kind == "create":
        return service.create(new, NEW).id
    if kind == "rename":
        return service.rename(film, new, fingerprint(film)).id
    return service.replace(film, NEW, fingerprint(film)).id


RESULTS = {"create": {"film": OLD, "new": NEW}, "rename": {"new": OLD}, "replace": {"film": NEW}}


def one_change(folder: Path, kind: str) -> None:
    check = Check(folder)
    change(check.service(), check.film, kind)
    check.expect(**RESULTS[kind])
    if kind != "replace":
        source = check.library / "other.srt"
        source.write_bytes(OLD)
        before = {path.name: path.read_bytes() for path in check.library.iterdir()}
        try:
            check.service().rename(source, check.library / "new.srt", fingerprint(source))
        except TargetExists:
            pass
        else:
            raise AssertionError("an existing file was overwritten")
        if before != {path.name: path.read_bytes() for path in check.library.iterdir()}:
            raise AssertionError("a refused change still changed something")


def rollback(folder: Path) -> None:
    for kind in RESULTS:
        check = Check(folder / kind)
        check.service().rollback(change(check.service(), check.film, kind))
        check.expect(film=OLD)


def kill_and_recover(folder: Path) -> None:
    for kind in RESULTS:
        for steps in range(1, 40):
            check = Check(folder / f"{kind}-{steps}")
            with children() as start:
                code = start(check.library.parent, kind, steps).wait(60)
            if code not in (0, -signal.SIGKILL):
                raise AssertionError(f"{kind} failed")
            check.service().recover()
            if Journal(check.journal).unfinished():
                raise AssertionError("recovery did not finish")
            if list(check.library.glob(".submon-*.tmp")):
                raise AssertionError("a temporary file was left behind")
            try:
                check.expect(film=OLD)
            except AssertionError:
                check.expect(**RESULTS[kind])
            if code == 0:
                check.expect(**RESULTS[kind])
                break
        if steps < 4:
            raise AssertionError("the program was never interrupted")


def race(folder: Path) -> None:
    check = Check(folder)
    with children() as start:
        racers = [start(folder, "race", number) for number in range(RACERS)]
        (folder / "go").touch()
        if any(racer.wait(120) for racer in racers):
            raise AssertionError("a racer failed")
    wins = [line for number in range(RACERS) for line in (folder / f"wins-{number}").read_text().split()]
    if len(wins) != ROUNDS or len({win.split(":")[0] for win in wins}) != ROUNDS:
        raise AssertionError(f"{len(wins)} wins in {ROUNDS} rounds")
    check.expect(film=OLD, **{win.split(":")[0]: win.split(":")[1].encode() * 500 for win in wins})


@contextmanager
def children() -> Iterator[Callable[[Path, str, int], subprocess.Popen[bytes]]]:
    """Starts copies of this program, and stops any that still run at the end."""
    started: list[subprocess.Popen[bytes]] = []

    def start(folder: Path, action: str, number: int) -> subprocess.Popen[bytes]:
        command = [sys.executable, "-I", sys.argv[0], str(folder), "--child", action, str(number)]
        started.append(subprocess.Popen(command, stderr=subprocess.DEVNULL))
        return started[-1]

    try:
        yield start
    finally:
        for process in started:
            process.kill()
            process.wait()


def run_child(folder: Path, action: str, number: int) -> None:
    library, journal = folder / "library", Journal(folder / "journal")
    if action != "race":
        left = [number]

        def burn(_: State | None = None) -> None:
            left[0] -= 1
            if left[0] == 0:
                os.kill(os.getpid(), signal.SIGKILL)

        link = os.link

        def link_then_burn(*args: Any, **kwargs: Any) -> None:
            link(*args, **kwargs)
            burn()

        os.link = link_then_burn
        change(FileService(library, journal, on_step=burn), library / "film.srt", action)
        return
    while not (folder / "go").exists():
        time.sleep(0.001)
    wins = []
    for turn in range(ROUNDS):
        try:
            FileService(library, journal).create(library / f"r{turn}.srt", str(number).encode() * 500)
            wins.append(f"r{turn}:{number}")
        except TargetExists:
            pass
    (folder / f"wins-{number}").write_text("\n".join(wins))


def filesystem(folder: Path) -> str:
    """The mount with the longest path that contains the folder; a later mount hides an earlier one."""
    best = (0, "unknown")
    for line in Path("/proc/self/mountinfo").read_text().splitlines():
        left, right = line.split(" - ")
        mount = Path(left.split()[4].encode().decode("unicode_escape"))
        if folder.is_relative_to(mount) and len(mount.parts) >= best[0]:
            best = (len(mount.parts), right.split()[0])
    return best[1]


def examine(folder: Path) -> dict[str, object]:
    probe = folder / "probe"
    probe.write_bytes(OLD)
    try:
        method = move_no_replace(probe, folder / "probe.moved")
    except Exception as error:
        method = f"none: {error}"
    checks: dict[str, Callable[[Path], None]] = {
        "create": lambda path: one_change(path, "create"),
        "rename": lambda path: one_change(path, "rename"),
        "replace": lambda path: one_change(path, "replace"),
        "rollback": rollback,
        "kill_and_recover": kill_and_recover,
        "race": race,
    }
    results = {}
    for name, check in checks.items():
        try:
            check(folder / name)
            results[name] = "pass"
        except Exception as error:
            results[name] = f"FAIL: {type(error).__name__}: {error}"
    return {
        "filesystem": filesystem(folder),
        "move_method": method,
        "checks": results,
        "kernel": platform.release(),
        "python": platform.python_version(),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--child", nargs=2, metavar=("ACTION", "NUMBER"), help=argparse.SUPPRESS)
    options = parser.parse_args()
    if options.child:
        run_child(options.folder, options.child[0], int(options.child[1]))
        return 0
    if not options.folder.is_dir() or any(options.folder.iterdir()):
        print("Give an existing, empty folder. Nothing was changed.", file=sys.stderr)
        return 2
    work = Path(tempfile.mkdtemp(prefix="submon-check-", dir=options.folder.resolve()))
    try:
        report = examine(work)
    finally:
        shutil.rmtree(work)
    print(json.dumps(report, indent=2))
    checks = report["checks"]
    return 0 if isinstance(checks, dict) and set(checks.values()) == {"pass"} else 1


if __name__ == "__main__":
    sys.exit(main())
