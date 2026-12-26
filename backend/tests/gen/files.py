import hashlib
import os
from pathlib import Path


def snapshot(path: Path) -> tuple[str, int]:
    return hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_mtime_ns


def snapshot_folder(folder: Path) -> dict[str, tuple[str, int]]:
    return {file.name: snapshot(file) for file in folder.iterdir()}


def later(path: Path, seconds: float = 1) -> None:
    """As if it was written again some time later."""
    status = path.stat()
    os.utime(path, ns=(status.st_atime_ns, status.st_mtime_ns + round(seconds * 10**9)))
