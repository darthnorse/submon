import fcntl
import json
import os
import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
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


class Kind(StrEnum):
    CREATE = "create"
    RENAME = "rename"
    REPLACE = "replace"


@dataclass(frozen=True)
class Operation:
    id: str
    kind: Kind
    state: State
    target: str
    source: str | None
    backup: str | None
    staged: str | None
    before: Fingerprint | None
    after: Fingerprint | None
    at: str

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
        directory.mkdir(parents=True, exist_ok=True)
        self.directory = directory

    def save(self, op: Operation) -> None:
        path = self._path(op.id)
        temporary = path.with_suffix(".tmp")
        with temporary.open("w", encoding="utf-8") as file:
            json.dump(asdict(op), file)
            file.flush()
            os.fsync(file.fileno())
        temporary.replace(path)
        sync_folder(self.directory)

    def get(self, op_id: str) -> Operation:
        try:
            return _operation(json.loads(self._path(op_id).read_text("utf-8")))
        except FileNotFoundError:
            raise FileOpError("no such operation") from None

    def unfinished(self) -> list[Operation]:
        operations = (self.get(path.stem) for path in self.directory.glob("*.json"))
        return sorted((op for op in operations if op.state not in FINISHED), key=lambda op: op.at)

    @contextmanager
    def lock(self, *, exclusive: bool = False) -> Iterator[None]:
        """Recovery takes it alone, so it never mistakes a running operation for an abandoned one."""
        with (self.directory / "lock").open("w") as file:
            fcntl.flock(file, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
            yield

    def _path(self, op_id: str) -> Path:
        if not re.fullmatch(r"[0-9a-f]{32}", op_id):
            raise FileOpError("not an operation id")
        return self.directory / f"{op_id}.json"


def _operation(data: dict[str, Any]) -> Operation:
    marks = {name: Fingerprint(**data[name]) if data[name] else None for name in ("before", "after")}
    fields: dict[str, Any] = data | marks | {"kind": Kind(data["kind"]), "state": State(data["state"])}
    return Operation(**fields)
