"""Processes that detect languages. They import this module too, so it loads nothing they do not need."""

import contextlib
import subprocess
import sys
import threading
from multiprocessing import Pipe
from multiprocessing.connection import Connection
from pathlib import Path
from time import monotonic
from typing import Any

from submon.language import MAX_BYTES, DetectionReason, LanguageResult, detect_language
from submon.process import Cancelled

_UNREADABLE = LanguageResult(None, DetectionReason.UNREADABLE, None, None, 0)
_CHECK_LIMIT = 60.0
_START_LIMIT = 60.0
_CANCEL_CHECK = 0.1
_PROGRAM = "import sys; from submon.worker.checkers import serve; serve(int(sys.argv[1]))"


class CheckerFailed(Exception):
    """No process that detects languages could be started, which is not the fault of a file."""


class Checkers:
    """Processes that detect languages, each used by one thread at a time.

    A subtitle can crash one or keep it busy for good. Unlike the pool of the standard library, only the
    process that had the subtitle is lost then, so it is certain which one it was.
    """

    def __init__(self, cancel: threading.Event) -> None:
        self._cancel = cancel
        self._idle: list[_Checker] = []

    def check(self, path: Path) -> LanguageResult:
        """Raises CheckerFailed, and Cancelled once `cancel` is set."""
        try:
            with path.open("rb") as file:
                content = file.read(MAX_BYTES + 1)
        except OSError:
            return _UNREADABLE
        return self._detect(content)

    def close_idle(self) -> None:
        """Each holds some 200 MB, so they do not stay when there is nothing to check."""
        while checker := self._take_idle():
            checker.close()

    def _take_idle(self) -> _Checker | None:
        try:
            return self._idle.pop()
        except IndexError:
            return None

    def _detect(self, content: bytes) -> LanguageResult:
        # Twice, because the system also ends processes when memory runs out.
        for attempt in range(2):
            checker = (None if attempt else self._take_idle()) or _Checker(self._cancel)
            try:
                result: LanguageResult = checker.ask(content)
            except TimeoutError:
                checker.close()
                break
            except EOFError, OSError:
                checker.close()
            except BaseException:
                checker.close()
                raise
            else:
                self._idle.append(checker)
                return result
        return _UNREADABLE


class _Checker:
    def __init__(self, cancel: threading.Event) -> None:
        self._cancel = cancel
        self._pipe, theirs = Pipe()
        with theirs:
            command = [sys.executable, "-P", "-c", _PROGRAM, str(theirs.fileno())]
            try:
                self._process = subprocess.Popen(
                    command, stdin=subprocess.DEVNULL, pass_fds=[theirs.fileno()], start_new_session=True
                )
            except OSError as error:
                self._pipe.close()
                raise CheckerFailed(str(error)) from None
        try:
            self._answer(_START_LIMIT)
        except (EOFError, OSError) as error:
            self.close()
            raise CheckerFailed(f"it did not start: {error!r}") from None
        except BaseException:
            self.close()
            raise

    def ask(self, content: bytes) -> Any:
        self._pipe.send_bytes(content)
        return self._answer(_CHECK_LIMIT)

    def close(self) -> None:
        self._process.kill()
        self._process.wait()
        self._pipe.close()

    def _answer(self, limit: float) -> Any:
        deadline = monotonic() + limit
        while not self._pipe.poll(_CANCEL_CHECK):
            if self._cancel.is_set():
                raise Cancelled
            if monotonic() > deadline:
                raise TimeoutError
        return self._pipe.recv()


def serve(descriptor: int) -> None:
    """Runs in a process of its own until the other end is closed, which also happens when SubMon dies."""
    pipe: Connection[Any, Any] = Connection(descriptor)
    with contextlib.suppress(EOFError, OSError):
        pipe.send("ready")
        while True:
            pipe.send(detect_language(pipe.recv_bytes()))
