import os
import subprocess
import tempfile
from pathlib import Path
from typing import IO

MAX_OUTPUT_BYTES = 20_000_000


class ToolError(Exception):
    pass


class ToolTimeout(ToolError):
    pass


def run_tool(
    command: list[str],
    *,
    timeout: float,
    stdout: IO[bytes] | None = None,
    warnings_are_errors: bool = True,
) -> None:
    with tempfile.TemporaryFile() as errors:
        limited = ["prlimit", f"--fsize={MAX_OUTPUT_BYTES}", *command]
        name = Path(command[0]).name
        process = subprocess.Popen(
            limited, stdin=subprocess.DEVNULL, stdout=stdout or subprocess.DEVNULL, stderr=errors
        )
        try:
            status = process.wait(timeout)
        except subprocess.TimeoutExpired:
            raise ToolTimeout(f"{name} timed out after {timeout} s") from None
        finally:
            process.kill()
            process.wait()
        size = errors.seek(0, os.SEEK_END)
        # FFmpeg exits 0 after losing data to a truncated or damaged file; only stderr shows it.
        if status or (warnings_are_errors and size):
            errors.seek(max(0, size - 64_000))
            detail = errors.read().decode(errors="replace").strip()
            for part in command:
                if part.startswith("file:"):
                    detail = detail.replace(part.removeprefix("file:"), "<file>")
            raise ToolError(f"{name} failed: {detail[-500:]}")
