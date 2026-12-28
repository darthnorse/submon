import contextlib
import os
import re
import resource
import signal
import subprocess
import tempfile
import threading
from pathlib import Path
from time import monotonic
from typing import IO

MAX_OUTPUT_BYTES = 20_000_000
MOST_SAID = 64_000
_CANCEL_CHECK = 0.1
_ADDRESS = re.compile(r" @ 0x[0-9a-f]+")


class ToolError(Exception):
    pass


class ToolTimeout(ToolError):
    pass


class Cancelled(Exception):
    """Not a ToolError: work that was called off says nothing about its file."""


def run_tool(
    command: list[str],
    *,
    timeout: float,
    stdout: IO[bytes] | None = None,
    warnings_are_errors: bool = True,
    cancel: threading.Event | None = None,
    memory: int | None = None,
    longest: int = 500,
) -> str:
    """Returns what the tool complained about, without the paths it was given and its memory addresses.

    `memory`: the most bytes for each of its processes. `longest`: how many characters of its end to give."""
    with tempfile.TemporaryFile() as errors:
        limits = [f"--fsize={MAX_OUTPUT_BYTES}"]
        if memory is not None:
            _, hard = resource.getrlimit(resource.RLIMIT_DATA)
            # Raising a hard limit would need rights that a container does not have.
            limits.append(f"--data={memory if hard == resource.RLIM_INFINITY else min(memory, hard)}")
        limited = ["prlimit", *limits, *command]
        name = Path(command[0]).name
        process = subprocess.Popen(
            limited,
            stdin=subprocess.DEVNULL,
            stdout=stdout or subprocess.DEVNULL,
            stderr=errors,
            start_new_session=True,
        )
        try:
            status = _wait(process, timeout, cancel)
        except subprocess.TimeoutExpired:
            raise ToolTimeout(f"{name} timed out after {timeout} s") from None
        finally:
            # The process that listens starts FFmpeg itself, so stop the whole group and not only the tool.
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            process.wait()
        size = errors.seek(0, os.SEEK_END)
        errors.seek(max(0, size - MOST_SAID))
        output = errors.read()
        for part in command:
            if part.startswith("file:"):
                output = output.replace(os.fsencode(part.removeprefix("file:")), b"<file>")
        detail = _ADDRESS.sub("", output.decode(errors="replace")).strip()[-longest:]
        # FFmpeg exits 0 after losing data to a truncated or damaged file; only stderr shows it.
        if status or (warnings_are_errors and size):
            raise ToolError(f"{name} failed: {detail}")
        return detail


def _wait(process: subprocess.Popen[bytes], timeout: float, cancel: threading.Event | None) -> int:
    if cancel is None:
        return process.wait(timeout)
    deadline = monotonic() + timeout
    while True:
        try:
            return process.wait(max(0, min(_CANCEL_CHECK, deadline - monotonic())))
        except subprocess.TimeoutExpired:
            if cancel.is_set():
                raise Cancelled from None
            if monotonic() >= deadline:
                raise
