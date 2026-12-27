import fcntl
import json
import os
import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from enum import StrEnum
from pathlib import Path
from typing import Any

from submon.files.primitives import FileOpError, Fingerprint, sync_folder


class State(StrEnum):
    """A state is saved before the change it names, so that change may or may not have happened."""

    PLANNED = "planned"
    STAGED = "staged"
    ORIGINAL_MOVED = "original_moved"
    PUBLISHED = "published"
    ROLLING_BACK = "rolling_back"
    COMMITTED = "committed"
    ROLLED_BACK = "rolled_back"
    FAILED = "failed"


FINISHED = {State.COMMITTED, State.ROLLED_BACK, State.FAILED}


class JournalUnusable(FileOpError):
    """The disk of the journal failed, not that of the library."""


class Kind(StrEnum):
    CREATE = "create"
    RENAME = "rename"
    REPLACE = "replace"
    TRIAL = "trial"
    """Publishes a file under a private name, to see whether that works, and removes it."""


@dataclass(frozen=True)
class Operation:
    id: str
    kind: Kind
    state: State
    root: str
    """The library folder, without links in its path."""
    target: str
    source: str | None
    backup: str | None
    staged: str | None
    before: Fingerprint | None
    after: Fingerprint | None
    at: str = ""
    made: bool = False
    """SubMon created the staged file. Before that is saved, a file with that name can be anybody's."""
    kept: tuple[str, ...] = ()
    """Private names that still have a file, as SubMon could not prove it to be its own."""
    left: bool = False
    """The owner gave up the folder while this was unfinished, so nothing tries it again."""

    @property
    def home(self) -> str:
        """Where the original belongs."""
        return self.source or self.target

    @property
    def shelf(self) -> str:
        """The private name that is published to the target, and that a rollback takes it back to."""
        return self.staged or self.backup or ""

    @property
    def result(self) -> Fingerprint | None:
        return self.after or self.before


class Journal:
    def __init__(self, directory: Path) -> None:
        with _own_disk():
            directory.mkdir(parents=True, exist_ok=True)
        self.directory = directory

    def save(self, op: Operation) -> None:
        with _own_disk():
            if op.state in FINISHED:
                self._path(op.id, ".content").unlink(missing_ok=True)
            self._write(self._path(op.id), json.dumps(asdict(op)).encode())

    def keep_content(self, op_id: str, content: bytes) -> None:
        """Until the operation is finished. It shows whether a half-written file is SubMon's."""
        with _own_disk():
            self._write(self._path(op_id, ".content"), content)

    def content(self, op_id: str) -> bytes | None:
        with _own_disk():
            try:
                return self._path(op_id, ".content").read_bytes()
            except FileNotFoundError:
                return None

    def _write(self, path: Path, content: bytes) -> None:
        temporary = path.with_suffix(".tmp")
        with temporary.open("wb") as file:
            file.write(content)
            file.flush()
            os.fsync(file.fileno())
        temporary.replace(path)
        sync_folder(self.directory)

    def get(self, op_id: str) -> Operation:
        try:
            with _own_disk():
                return _operation(json.loads(self._path(op_id).read_text("utf-8")))
        except FileNotFoundError:
            raise FileOpError("no such operation") from None

    def unfinished(self, *, with_left: bool = False) -> list[Operation]:
        operations = [self.get(path.stem) for path in self.directory.glob("*.json")]
        open_ones = (op for op in operations if op.state not in FINISHED and (with_left or not op.left))
        return sorted(open_ones, key=lambda op: op.at)

    def leave_unfinished(self) -> int:
        operations = self.unfinished()
        for op in operations:
            self.save(replace(op, left=True))
        return len(operations)

    @contextmanager
    def lock(self, *, exclusive: bool = False) -> Iterator[None]:
        """Recovery takes it alone, so it never mistakes a running operation for an abandoned one."""
        with _own_disk():
            file = (self.directory / "lock").open("w")
        with file:
            with _own_disk():
                fcntl.flock(file, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
            yield

    def _path(self, op_id: str, ending: str = ".json") -> Path:
        if not re.fullmatch(r"[0-9a-f]{32}", op_id):
            raise FileOpError("not an operation id")
        return self.directory / f"{op_id}{ending}"


@contextmanager
def _own_disk() -> Iterator[None]:
    try:
        yield
    except FileNotFoundError:
        raise
    except OSError as error:
        raise JournalUnusable(f"the journal cannot be used: {error.strerror}") from error


def _operation(data: dict[str, Any]) -> Operation:
    marks = {name: Fingerprint(**data[name]) if data[name] else None for name in ("before", "after")}
    states = {"kind": Kind(data["kind"]), "state": State(data["state"]), "kept": tuple(data["kept"])}
    fields: dict[str, Any] = data | marks | states
    return Operation(**fields)
