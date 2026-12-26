"""Runs a worker until it is killed. Usage: worker_child.py CONFIG_FOLDER LOG STEPS

It reads the tracks of STEPS videos and scans as many folders, and then hangs in the middle of both.
"""

import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from library_db import opened
from submon.config import Config
from submon.library import scan as scanning
from submon.library.walk import Folder
from submon.media import MediaInfo
from submon.worker import supervisor

config, log, steps = Path(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3])
forever = threading.Event()
turns = threading.Lock()
real_walk = scanning.walk


def walk(*args: Any, **kwargs: Any) -> Iterator[Folder]:
    for number, folder in enumerate(real_walk(*args, **kwargs)):
        if number > steps:
            forever.wait()
        yield folder


def probe(path: Path, **_: object) -> MediaInfo:
    with turns:
        if len(log.read_text().splitlines()) == steps:
            forever.wait()
        with log.open("a") as file:
            file.write(f"{path.name}\n")
    return MediaInfo(duration=1.0, audio=(), subtitles=())


scanning.walk = walk
supervisor.probe = probe  # type: ignore[assignment]
with opened(config) as sessions:
    supervisor.Worker(sessions, Config(folder=config, port=8383, web=None)).start()
    forever.wait()
