"""Check, in one empty folder, whether SubMon can change files safely on this filesystem."""

import argparse
import json
import logging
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

from crash_child import (
    KINDS,
    OLD,
    RESULT,
    START,
    assert_settled,
    change,
    each_run,
    files,
    fresh,
    move,
    run_until_killed,
    service_for,
    visible,
)
from submon.files.journal import Journal, State
from submon.files.primitives import FileOpError, TargetExists, fingerprint
from submon.files.service import FileService

RACERS, ROUNDS = 8, 25


def one_change(folder: Path, kind: str) -> None:
    library = fresh(folder) / "library"
    change(service_for(folder), library, kind)
    if visible(folder) != RESULT[kind]:
        raise AssertionError("the change was not made")
    assert_settled(folder, kind)
    if kind != "replace":
        source = library / "other.srt"
        source.write_bytes(OLD)
        before = files(folder)
        try:
            service_for(folder).rename(source, library / "new.srt", fingerprint(source))
        except TargetExists:
            pass
        else:
            raise AssertionError("an existing file was overwritten")
        if before != files(folder):
            raise AssertionError("a refused change still changed something")


def rollback(folder: Path) -> None:
    for kind in KINDS:
        place = fresh(folder / kind)
        service_for(place).rollback(change(service_for(place), place / "library", kind).id)
        if files(place) != START:
            raise AssertionError(f"undoing {kind} did not restore the files")


def kill_and_recover(folder: Path) -> None:
    for kind in KINDS:
        for undoing in (False, True):
            for place, killed in each_run(folder / f"{kind}-{undoing}", kind, undoing, killed_child):
                service_for(place).recover()
                assert_settled(place, kind, undoing=undoing)
                if not killed and not undoing and visible(place) != RESULT[kind]:
                    raise AssertionError(f"{kind} did not reach its result")


def write_test(folder: Path) -> None:
    """What SubMon does before it is allowed to write in a folder."""
    for place, _ in each_run(folder, "try", False, killed_child):
        service_for(place).recover()
        assert_settled(place, "try")


def swapped_folder(folder: Path) -> None:
    """Swaps the folder for a link to another one, at every step of a change and of its undo."""
    for kind in KINDS:
        for undoing in (False, True):
            step = 1
            while swapped_at(folder / f"{kind}-{undoing}-{step}", kind, step, undoing):
                step += 1


def swapped_at(place: Path, kind: str, step: int, undoing: bool) -> bool:
    library = fresh(place) / "library"
    elsewhere = fresh(place / "elsewhere")
    steps = 0

    def swap(_: State) -> None:
        nonlocal steps
        steps += 1
        if steps == step:
            library.rename(place / "moved")
            library.symlink_to(elsewhere / "library")

    service = FileService(place, Journal(place / "journal"), on_step=swap)
    undo = change(service_for(place), library, kind).id if undoing else None
    try:
        service.rollback(undo) if undo else change(service, library, kind)
        finished = True
    except FileOpError:
        finished = False
    if files(elsewhere) != START:
        raise AssertionError(f"{kind} was led to another folder")
    if steps < step:
        return False
    # The last step is saved after the last look at the folder.
    if finished and not undo and steps > step:
        raise AssertionError(f"{kind} did not notice that its folder was moved")
    library.unlink()
    (place / "moved").rename(library)
    service_for(place).recover()
    # An undo that finds the folder moved before its first change leaves everything as it is.
    stays = step == 1 if undo else finished
    expected = RESULT[kind] if stays else START
    if visible(place) != expected or Journal(place / "journal").unfinished():
        raise AssertionError(f"{kind} left {sorted(visible(place))}")
    return True


def killed_child(folder: Path, action: str, steps: int) -> bool:
    with children() as start:
        code = start(folder, action, steps).wait(60)
    if code not in (0, -signal.SIGKILL):
        raise AssertionError("the program failed")
    return code != 0


def race(folder: Path) -> None:
    fresh(folder)
    with children() as start:
        racers = [start(folder, "race", number) for number in range(RACERS)]
        (folder / "go").touch()
        if any(racer.wait(120) for racer in racers):
            raise AssertionError("a racer failed")
    wins = [line for number in range(RACERS) for line in (folder / f"wins-{number}").read_text().split()]
    if len(wins) != ROUNDS or len({win.split(":")[0] for win in wins}) != ROUNDS:
        raise AssertionError(f"{len(wins)} wins in {ROUNDS} rounds")
    made = {f"{turn}.srt": number.encode() * 500 for turn, number in (win.split(":") for win in wins)}
    if files(folder) != START | made:
        raise AssertionError("a file does not match its winner")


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
    if action != "race":
        run_until_killed(folder, action, number)
        return
    while not (folder / "go").exists():
        time.sleep(0.001)
    wins = []
    for turn in range(ROUNDS):
        try:
            service_for(folder).create(folder / "library" / f"r{turn}.srt", str(number).encode() * 500)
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


def between_disks(folder: Path, disk_folder: Path) -> str:
    """Moves a file that lies on one disk of a merged share, while new files go to another."""
    on_disk = disk_folder / "library"
    on_disk.mkdir(parents=True)
    (on_disk / "film.srt").write_bytes(OLD)
    library = folder / "library"
    library.mkdir(parents=True, exist_ok=True)
    if files(folder) != START:
        raise AssertionError("the disk folder is not part of the share")
    rename, on_same_disk = os.rename, []

    def watch(source: str, target: str, **folders: int) -> None:
        if (library / target).is_symlink():
            on_same_disk.append((on_disk / target).is_symlink())
        rename(source, target, **folders)

    os.rename = watch  # type: ignore[assignment]
    try:
        done = change(service_for(folder), library, "rename")
    finally:
        os.rename = rename
    if files(folder) != RESULT["rename"]:
        raise AssertionError("the file was not renamed")
    service_for(folder).rollback(done.id)
    if files(folder) != START:
        raise AssertionError("undoing the rename did not restore the file")
    if not on_same_disk:
        return "not tested: SubMon moves files here without claiming a name first"
    return "not tested: new files go to the same disk" if all(on_same_disk) else "pass"


def examine(folder: Path, disk_folder: Path | None) -> dict[str, object]:
    probe = folder / "probe"
    probe.write_bytes(OLD)
    try:
        method = move(probe, folder / "probe.moved")
    except Exception as error:
        method = f"none: {error}"
    checks: dict[str, Callable[[Path], str | None]] = {
        "create": lambda path: one_change(path, "create"),
        "rename": lambda path: one_change(path, "rename"),
        "replace": lambda path: one_change(path, "replace"),
        "rollback": rollback,
        "kill_and_recover": kill_and_recover,
        "write_test": write_test,
        "swapped_folder": swapped_folder,
        "race": race,
    }
    if disk_folder:
        checks["between_disks"] = lambda path: between_disks(path, disk_folder / path.name)
    results = {}
    for name, check in checks.items():
        try:
            results[name] = check(folder / name) or "pass"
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
    parser.add_argument("--disk-folder", type=Path, help="the same folder on one disk of the share")
    options = parser.parse_args()
    # What recovery keeps after a kill is judged by the checks, not by who reads the output.
    logging.getLogger("submon").addHandler(logging.NullHandler())
    if options.child:
        run_child(options.folder, options.child[0], int(options.child[1]))
        return 0
    given = [folder for folder in (options.folder, options.disk_folder) if folder]
    if any(not folder.is_dir() or any(folder.iterdir()) for folder in given):
        print("Give an existing, empty folder. Nothing was changed.", file=sys.stderr)
        return 2
    work = Path(tempfile.mkdtemp(prefix="submon-check-", dir=options.folder.resolve()))
    try:
        report = examine(work, options.disk_folder and options.disk_folder / work.name)
    finally:
        shutil.rmtree(work)
        if options.disk_folder:
            shutil.rmtree(options.disk_folder / work.name, ignore_errors=True)
    print(json.dumps(report, indent=2))
    checks = report["checks"]
    return int(not isinstance(checks, dict) or any(result.startswith("FAIL") for result in checks.values()))


if __name__ == "__main__":
    sys.exit(main())
