from datetime import datetime
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    StrictBool,
    StrictInt,
    StringConstraints,
)

from submon.db.models import Actor, Health, ScanState
from submon.kinds import MediaKind, ServerKind
from submon.servers.base import ErrorCode
from submon.worker.schedule import Schedule


def _is_text[Value: (str, SecretStr)](value: Value) -> Value:
    # JSON can hold half a surrogate pair, which cannot be encoded, and Pydantic lets it through.
    (value.get_secret_value() if isinstance(value, SecretStr) else value).encode()
    return value


Secret = Annotated[SecretStr, AfterValidator(_is_text)]
Text = Annotated[str, StringConstraints(max_length=4096), AfterValidator(_is_text)]
Name = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=200),
    AfterValidator(_is_text),
]
Id = Annotated[int, Field(ge=1, lt=2**63)]
"""SQLite cannot compare with a larger number."""


class ErrorDetail(BaseModel):
    code: str
    message: str
    retryable: bool
    correlation_id: str


class ErrorBody(BaseModel):
    error: ErrorDetail


class Page[Item](BaseModel):
    items: list[Item]
    total: int
    page: int
    """From 1. One beyond the end gives the last."""
    pages: int

    @classmethod
    def whole(cls, items: list[Item]) -> Self:
        """For short lists, which take no `page`."""
        return cls(items=items, total=len(items), page=1, pages=1)


class PasswordBody(BaseModel):
    password: Secret


class SessionState(BaseModel):
    state: Literal["setup", "signed_out", "signed_in"]


class ServerBody(BaseModel):
    kind: ServerKind
    address: Text
    token: Secret = SecretStr("")
    """Empty for the stored one, which only goes to the address it was entered for."""


class ServerChange(ServerBody):
    confirm: bool = False
    """The owner knows that this is another server, and that every root needs its library again."""


class ServerTest(BaseModel):
    address: str
    """The one that works, which may have more than what was typed."""
    name: str
    same_as: int | None
    """The connected server that this is."""


class RootToLink(BaseModel):
    id: int
    name: str
    path: str
    kind: MediaKind


class ServerItem(BaseModel):
    id: int
    kind: ServerKind
    address: str
    name: str
    token_stored: bool
    last_read: datetime | None
    problem: ErrorCode | None
    """Why the server could not be used or read the last time."""
    problem_message: str | None
    roots: int
    roots_to_link: list[RootToLink]
    """Those that need a library of this server, because another one was connected before."""


type FolderProblem = Literal[
    "not_absolute",
    "missing",
    "not_a_folder",
    "unreadable",
    "already_added",
    "inside_another",
    "contains_another",
    "empty",
    "few_files_found",
    "few_compared",
    "not_in_sample",
    "nothing_to_compare",
    "server_folder_added",
    "other_kind",
]


class FolderCheck(BaseModel):
    path: str
    confirmed: bool
    """At least half of the sample was found there, and the sample says enough."""
    problem: FolderProblem | None
    """`nothing_to_compare`: the server lists no videos for it. `not_in_sample`: it may, but the part of its
    list that was read in time has none. `few_compared`: that part has too few to be sure.
    `server_folder_added`: another root has this folder of the server."""
    sampled: int
    found: int
    examples: list[str]
    """Some that were not found."""


class LibraryFolder(BaseModel):
    server_folder: str
    root_id: int | None
    """The root that has it already. Nothing is suggested then."""
    sampled: int
    """How many videos of the server were looked for."""
    problem: Literal["nothing_to_compare", "not_in_sample", "not_found", "too_slow"] | None
    """Why nothing is suggested. The first two are as in `FolderCheck`. `not_found`: no folder has them.
    `too_slow`: the folders here did not answer in time."""
    suggestion: FolderCheck | None


class LibraryItem(BaseModel):
    id: str | None
    name: str
    kind: MediaKind | None
    problem: Literal["mixed", "other_kind"] | ErrorCode | None
    """The first two are libraries SubMon does not read. With the others no sample could be read."""
    folders: list[LibraryFolder]


class Link(BaseModel):
    library_id: Text
    server_folder: Text


class FolderToCheck(Link):
    server_id: Id
    path: Text
    root_id: Id | None = None
    """The root whose path or library is about to change."""


class NewRoot(Link):
    server_id: Id
    path: Text
    name: Name | None = None
    """The library's name when left out."""
    exclusions: Annotated[list[Text], Field(max_length=200)] = []
    confirm: bool = False
    """The owner wants the folder although few or no videos of the server were found there."""


class RootChange(BaseModel):
    """What is left out or null stays."""

    name: Name | None = None
    path: Text | None = None
    link: Link | None = None
    exclusions: Annotated[list[Text], Field(max_length=200)] | None = None
    confirm: bool = False


class ScanItem(BaseModel):
    id: int
    root_id: int
    root_name: str
    state: ScanState
    started_by: Actor
    started: datetime | None
    finished: datetime | None
    files_seen: int
    added: int
    changed: int
    missing: int
    links_skipped: int
    last_folder: str | None
    unreadable: list[str]
    """The first folders that could not be read."""
    unreadable_total: int
    vanished_total: int
    error: str | None


class RootItem(BaseModel):
    id: int
    server_id: int
    library_id: str
    library_state: Literal["ok", "gone", "not_set"]
    """`gone`: the server did not have it when it was last read. `not_set`: another server was connected."""
    server_folder: str
    name: str
    kind: MediaKind
    path: str
    exclusions: list[str]
    health: Health
    health_message: str | None
    last_complete_scan: datetime | None
    videos: int
    needs_accept: bool
    """The last scan stopped at a sharp drop, or the folder is not recognized."""
    scan: ScanItem | None
    """The latest one."""


class NewScan(BaseModel):
    root_id: Id


class RunningScan(BaseModel):
    id: int
    root_id: int
    root_name: str
    files_seen: int


class ProgressItem(BaseModel):
    """What is left to do."""

    scans: int
    waiting: int
    """Videos the media server was not asked about yet."""
    probes: int
    checks: int
    evaluations: int
    paused: bool
    running: RunningScan | None


class SettingsItem(BaseModel):
    probe_workers: int
    language_workers: int
    schedule: Schedule
    paused: bool
    most_probe_workers: int
    most_language_workers: int


class SettingsChange(BaseModel):
    """What is left out or null stays."""

    model_config = ConfigDict(extra="forbid")

    probe_workers: StrictInt | None = None
    language_workers: StrictInt | None = None
    schedule: Schedule | None = None
    paused: StrictBool | None = None
