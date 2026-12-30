import os
from datetime import UTC, date, datetime
from enum import StrEnum
from typing import Any, ClassVar

from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    DateTime,
    Dialect,
    Enum,
    ForeignKey,
    Index,
    LargeBinary,
    MetaData,
    String,
    TypeDecorator,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, validates

from submon.kinds import CoverageStatus, Form, HearingImpaired, Match, MediaKind, OnServer, ServerKind
from submon.secrets_store import Encrypted
from submon.servers.base import ErrorCode, ServerError


class Health(StrEnum):
    OK = "ok"
    UNAVAILABLE = "unavailable"
    UNRECOGNIZED = "unrecognized"
    EMPTY = "empty"


class Identity(StrEnum):
    PENDING = "pending"
    KNOWN = "known"
    UNKNOWN = "unknown"


class ProbeState(StrEnum):
    PENDING = "pending"
    OK = "ok"
    PARTIAL = "partial"
    FAILED = "failed"


class ProfileSource(StrEnum):
    TITLE = "title"
    FOLDER = "folder"
    DEFAULT = "default"


class TrackKind(StrEnum):
    AUDIO = "audio"
    SUBTITLE = "subtitle"


class CheckState(StrEnum):
    PENDING = "pending"
    DONE = "done"
    NOT_TEXT = "not_text"


class LanguageFrom(StrEnum):
    NAME = "name"
    TEXT = "text"
    BOTH = "both"


class ScanState(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    STOPPED = "stopped"
    FAILED = "failed"
    NEEDS_CONFIRMATION = "needs_confirmation"


ACTIVE_SCANS = (ScanState.QUEUED, ScanState.RUNNING)


class DownloadState(StrEnum):
    WAITING = "waiting"
    FETCHING = "fetching"
    CHECKING = "checking"
    ASKING = "asking"
    SAVING = "saving"
    SAVED = "saved"
    REFUSED = "refused"
    """Nothing was saved, because of the file, the video, the folder or the owner's answer."""
    FAILED = "failed"
    """Nothing was saved, because the provider or SubMon could not do it."""
    UNDONE = "undone"


ACTIVE_DOWNLOADS = (
    DownloadState.WAITING, DownloadState.FETCHING, DownloadState.CHECKING, DownloadState.ASKING,
    DownloadState.SAVING,
)  # fmt: skip


class CheckOfTiming(StrEnum):
    """Where a check of the timing that the owner asked for is."""

    WAITING = "waiting"
    CHECKING = "checking"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"
    CORRECTING = "correcting"
    """The change of the file began and its end was not stored yet."""
    CORRECTED = "corrected"
    UNDONE = "undone"


ACTIVE_CHECKS = (CheckOfTiming.WAITING, CheckOfTiming.CHECKING, CheckOfTiming.CORRECTING)


class ItemState(StrEnum):
    """Where a gap is that a batch is to fill."""

    WAITING = "waiting"
    TAKEN = "taken"
    """A download was begun for it, which tells the rest."""
    NOTHING_FOUND = "nothing_found"
    UNSURE = "unsure"
    """Something was found, but nothing good enough to take without the owner."""
    SKIPPED = "skipped"
    """It was no gap any more, or was being filled already."""
    FAILED = "failed"
    CANCELLED = "cancelled"


class Actor(StrEnum):
    """Who started something."""

    SCHEDULE = "schedule"
    OWNER = "owner"
    SERVER = "server"


class EventKind(StrEnum):
    ADDED = "added"
    BACK = "back"
    REPLACED = "replaced"
    GONE = "gone"
    IDENTIFIED = "identified"
    MOVED = "moved"
    UNIDENTIFIED = "unidentified"
    RENAMED = "renamed"
    CORRECTED = "corrected"
    PROFILE_PICKED = "profile_picked"
    PROFILE_CREATED = "profile_created"
    PROFILE_CHANGED = "profile_changed"
    PROFILE_FOLDERS_CHANGED = "profile_folders_changed"
    PROFILE_DELETED = "profile_deleted"
    SETTINGS_CHANGED = "settings_changed"
    SUBTITLE_SAVED = "subtitle_saved"
    SUBTITLE_UNDONE = "subtitle_undone"
    SUBTITLE_RETIMED = "subtitle_retimed"
    SUBTITLE_RESTORED = "subtitle_restored"


class UTCDateTime(TypeDecorator[datetime]):
    """SQLite keeps no time zone, so every time is stored as UTC and given it back when read."""

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.utcoffset() is None:
            raise ValueError("a time needs a time zone")
        return value.astimezone(UTC).replace(tzinfo=None)

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        return None if value is None else value.replace(tzinfo=UTC)


class FileName(TypeDecorator[str]):
    """A name from the file system, kept as its bytes because it need not be valid UTF-8."""

    impl = LargeBinary
    cache_ok = True

    def process_bind_param(self, value: str | None, dialect: Dialect) -> bytes | None:
        return None if value is None else os.fsencode(value)

    def process_result_value(self, value: bytes | None, dialect: Dialect) -> str | None:
        return None if value is None else os.fsdecode(value)


def _one_of(values: type[StrEnum], *, constraint: bool = True) -> Enum:
    return Enum(
        values,
        name=values.__name__.lower(),
        native_enum=False,
        create_constraint=constraint,
        validate_strings=not constraint,
        values_callable=lambda members: [member.value for member in members],
    )


# Work and pages hold these ids for a while, and SQLite would give a deleted row's id to the next one.
_NEVER_REUSED = {"sqlite_autoincrement": True}


class Base(DeclarativeBase):
    # Alembic can only change a constraint in SQLite when it has a name.
    metadata = MetaData(
        naming_convention={
            "pk": "pk_%(table_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s",
            "uq": "uq_%(table_name)s_%(column_0_N_name)s",
            "ix": "ix_%(table_name)s_%(column_0_N_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
        }
    )
    type_annotation_map: ClassVar = {datetime: UTCDateTime}

    id: Mapped[int] = mapped_column(primary_key=True)


def shown(raw_path: bytes) -> str:
    return raw_path.decode(errors="replace")


class _HasPath:
    raw_path: Mapped[bytes]
    path: Mapped[str]
    """For display only: two different files can show the same. Bulk statements must set it with shown()."""

    @validates("raw_path")
    def _show(self, key: str, raw_path: bytes) -> bytes:
        self.path = shown(raw_path)
        return raw_path


def _ref(target: str, *, ondelete: str = "CASCADE", index: bool = False) -> Any:
    return mapped_column(ForeignKey(target, ondelete=ondelete), index=index)


class MediaServer(Base):
    __tablename__ = "media_server"

    kind: Mapped[ServerKind] = mapped_column(_one_of(ServerKind))
    address: Mapped[str]
    token: Mapped[str | None] = mapped_column(Encrypted("media_server.token"), nullable=False)
    """None when the stored one cannot be decrypted. It is only sent to the address stored with it."""
    name: Mapped[str]
    server_id: Mapped[str]
    last_read: Mapped[datetime | None]
    problem: Mapped[str | None]
    """The message of the last reading, when it failed."""
    problem_code: Mapped[ErrorCode | None] = mapped_column(String)
    """Set and cleared together with the message, by `note`."""

    @property
    def connection(self) -> tuple[str | None, ...]:
        """What was learned from a server holds only as long as this stays the same.

        Compared here, because equal tokens are not equal in the database."""
        return self.kind, self.address, self.token, self.server_id

    def note(self, error: ServerError | None) -> None:
        """How the last use of it went."""
        self.problem, self.problem_code = (str(error), error.code) if error else (None, None)

    def still(self, db: Session) -> MediaServer | None:
        """The row as it is now, or None when the owner entered something else since this one was read."""
        now = db.get(MediaServer, self.id)
        return now if now and now.connection == self.connection else None


class Provider(Base):
    """A subtitle site that is switched on, or that was and keeps what it needs."""

    __tablename__ = "provider"
    __table_args__ = (UniqueConstraint("site"),)

    site: Mapped[str]
    user_name: Mapped[str | None]
    secret: Mapped[str | None] = mapped_column(Encrypted("provider_account.password"))
    """The password or key. None when the site needs none, or when it cannot be decrypted. Its purpose has the
    name of the column it was first in, as what is stored could not be read with another."""
    options: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    problem_code: Mapped[str | None]
    """`auth`: the site refused it, and is not asked with it again."""
    is_on: Mapped[bool] = mapped_column(default=True, server_default=text("1"))


class Root(_HasPath, Base):
    __tablename__ = "root"
    __table_args__ = (UniqueConstraint("raw_path"), _NEVER_REUSED)

    server_id: Mapped[int] = _ref("media_server.id", ondelete="RESTRICT", index=True)
    name: Mapped[str]
    media_type: Mapped[MediaKind] = mapped_column(_one_of(MediaKind))
    library_id: Mapped[str]
    """Empty after the owner connected another server, until its library is chosen."""
    library_gone: Mapped[bool] = mapped_column(default=False)
    """The media server did not have the library when it was last asked."""
    server_folder: Mapped[str]
    """This folder as the media server names it."""
    exclusions: Mapped[list[str]] = mapped_column(JSON, default=list)
    allowed_place: Mapped[bytes | None]
    """Where `raw_path` led, without links, when the owner allowed SubMon to save subtitles in it.

    A new path takes that back. Nothing is saved once the path leads elsewhere.
    """
    automatic_since: Mapped[datetime | None]
    """When the owner had SubMon get subtitles by itself. Only for videos that came after that."""
    automatic_accepted: Mapped[datetime | None]
    """The owner said yes to all the new videos there were until then, although they were very many."""
    older_since: Mapped[datetime | None]
    """When the owner had it get those for the videos too that were there before."""
    health: Mapped[Health] = mapped_column(_one_of(Health), default=Health.OK)
    health_detail: Mapped[str | None]
    last_complete_scan: Mapped[datetime | None]
    last_read: Mapped[datetime | None]
    """When its videos were last compared with all the media server lists for it."""


class MediaTitle(Base):
    __tablename__ = "media_title"
    __table_args__ = (Index(None, "kind", "name", "year"), _NEVER_REUSED)

    kind: Mapped[MediaKind] = mapped_column(_one_of(MediaKind))
    name: Mapped[str]
    year: Mapped[int | None]
    search_name: Mapped[str]
    sort_name: Mapped[str]
    imdb_id: Mapped[str | None]
    tmdb_id: Mapped[str | None]
    tvdb_id: Mapped[str | None]
    summary: Mapped[str | None]
    source: Mapped[str | None]
    """The key of the server's title that gives the name, description and pictures, as several can be one."""
    source_version: Mapped[str | None]
    poster_ref: Mapped[str | None]
    background_ref: Mapped[str | None]
    poster_file: Mapped[str | None]
    background_file: Mapped[str | None]
    artwork_version: Mapped[str | None]
    """The source and its version for which every picture was fetched."""
    opened_at: Mapped[datetime | None] = mapped_column(index=True)


class TitleKey(Base):
    __tablename__ = "title_key"
    __table_args__ = (UniqueConstraint("kind", "key"),)

    kind: Mapped[MediaKind] = mapped_column(_one_of(MediaKind))
    key: Mapped[str] = mapped_column(FileName)
    title_id: Mapped[int] = _ref("media_title.id", index=True)


class Episode(Base):
    __tablename__ = "episode"
    __table_args__ = (UniqueConstraint("title_id", "season", "number"),)

    title_id: Mapped[int] = _ref("media_title.id")
    season: Mapped[int]
    number: Mapped[int]
    name: Mapped[str | None]


class MediaFile(_HasPath, Base):
    __tablename__ = "media_file"
    __table_args__ = (
        UniqueConstraint("root_id", "raw_path"),
        Index(None, "probe_state", "mtime_ns"),
        Index(None, "identity", "version_changed_at"),
        _NEVER_REUSED,
    )

    root_id: Mapped[int] = _ref("root.id")
    size: Mapped[int] = mapped_column(BigInteger)
    mtime_ns: Mapped[int] = mapped_column(BigInteger)
    version: Mapped[int] = mapped_column(default=1)
    version_changed_at: Mapped[datetime | None]
    duration: Mapped[float | None]
    tracks_version: Mapped[int | None]
    probe_state: Mapped[ProbeState] = mapped_column(_one_of(ProbeState), default=ProbeState.PENDING)
    probe_message: Mapped[str | None]
    last_seen_scan: Mapped[int | None] = mapped_column(index=True)
    missing_since: Mapped[datetime | None]
    identity: Mapped[Identity] = mapped_column(_one_of(Identity), default=Identity.PENDING)
    profile_id: Mapped[int | None] = _ref("profile.id", ondelete="SET NULL", index=True)
    """The profile in effect, derived from the picked ones and the folder assignments."""
    profile_source: Mapped[ProfileSource | None] = mapped_column(_one_of(ProfileSource))
    pinned_profile_id: Mapped[int | None] = _ref("profile.id", ondelete="RESTRICT", index=True)
    """The one the owner picked. Not on the title, because the media server merges and parts those."""
    facts_id: Mapped[int | None] = _ref("track_facts.id", ondelete="SET NULL", index=True)
    coverage_stale: Mapped[bool] = mapped_column(default=True, index=True)
    automatic_version: Mapped[int | None]
    """The version that SubMon takes care of by itself."""


class MediaFileTitle(Base):
    __tablename__ = "media_file_title"
    # NULLs never collide in a unique index, so a file without a known episode needs its own.
    __table_args__ = (
        Index(
            "uq_media_file_title_episode",
            "media_file_id",
            "title_id",
            "episode_id",
            unique=True,
            sqlite_where=text("episode_id IS NOT NULL"),
        ),
        Index(
            "uq_media_file_title_no_episode",
            "media_file_id",
            "title_id",
            unique=True,
            sqlite_where=text("episode_id IS NULL"),
        ),
        Index(None, "media_file_id"),
    )

    media_file_id: Mapped[int] = _ref("media_file.id")
    title_id: Mapped[int] = _ref("media_title.id", index=True)
    episode_id: Mapped[int | None] = _ref("episode.id", index=True)


class Track(Base):
    __tablename__ = "track"
    __table_args__ = (UniqueConstraint("media_file_id", "stream_index"),)

    media_file_id: Mapped[int] = _ref("media_file.id")
    stream_index: Mapped[int]
    kind: Mapped[TrackKind] = mapped_column(_one_of(TrackKind))
    codec: Mapped[str]
    tag: Mapped[str | None]
    title: Mapped[str | None]
    language: Mapped[str | None]
    form: Mapped[Form | None] = mapped_column(_one_of(Form))
    is_default: Mapped[bool] = mapped_column(default=False)
    forced: Mapped[bool] = mapped_column(default=False)
    hearing_impaired: Mapped[bool] = mapped_column(default=False)
    is_text: Mapped[bool | None]


class SubtitleFile(_HasPath, Base):
    __tablename__ = "subtitle_file"
    __table_args__ = (
        UniqueConstraint("root_id", "raw_path"),
        Index(None, "check_state", "mtime_ns"),
        Index(None, "check_state", "detector_version"),
        _NEVER_REUSED,
    )

    root_id: Mapped[int] = _ref("root.id")
    size: Mapped[int] = mapped_column(BigInteger)
    mtime_ns: Mapped[int] = mapped_column(BigInteger)
    version: Mapped[int] = mapped_column(default=1)
    name_language: Mapped[str | None]
    form: Mapped[Form] = mapped_column(_one_of(Form), default=Form.FULL)
    match: Mapped[Match] = mapped_column(_one_of(Match))
    last_seen_scan: Mapped[int | None] = mapped_column(index=True)
    missing_since: Mapped[datetime | None]
    check_state: Mapped[CheckState] = mapped_column(_one_of(CheckState), default=CheckState.PENDING)
    detector_version: Mapped[int | None]
    """The detector that gave the language of a `done` file."""
    language: Mapped[str | None]
    language_from: Mapped[LanguageFrom | None] = mapped_column(_one_of(LanguageFrom))
    needs_review: Mapped[bool] = mapped_column(default=False)
    review_reason: Mapped[str | None]


class SubtitleVideo(Base):
    """Videos that share a name share their subtitles. The subtitle's `match` says whether the link counts."""

    __tablename__ = "subtitle_video"
    __table_args__ = (UniqueConstraint("subtitle_file_id", "media_file_id"),)

    subtitle_file_id: Mapped[int] = _ref("subtitle_file.id")
    media_file_id: Mapped[int] = _ref("media_file.id", index=True)


class ServerSubtitle(Base):
    """A text that the media server lists for a video and that no scan need have seen beside it."""

    __tablename__ = "server_subtitle"
    __table_args__ = (UniqueConstraint("media_file_id", "ref"), _NEVER_REUSED)

    media_file_id: Mapped[int] = _ref("media_file.id")
    ref: Mapped[str]
    tag: Mapped[str | None]
    title: Mapped[str | None]
    form: Mapped[Form] = mapped_column(_one_of(Form))
    ending: Mapped[str]
    apart: Mapped[bool]
    """The server says that it is not beside the video. Plex cannot tell, so it may be an ordinary file."""
    language: Mapped[str | None]
    """By its tag and title, and once it was judged by its text."""
    state: Mapped[OnServer] = mapped_column(_one_of(OnServer), default=OnServer.WAITING)
    file_version: Mapped[int | None]
    """The video that it was judged for. It stays with the next one of the same name."""
    sha256: Mapped[str | None]
    """Of the text that was judged. Another can take its place under the same `ref`."""
    judged_at: Mapped[datetime | None]
    """Or when it was last seen to have the same text still."""


class Download(Base):
    """One subtitle that the owner or a batch chose from a search, until it is saved and after."""

    __tablename__ = "download"
    __table_args__ = (Index(None, "state"), _NEVER_REUSED)

    media_file_id: Mapped[int] = _ref("media_file.id", index=True)
    file_version: Mapped[int]
    """The video as it was searched for. Nothing is saved beside another."""
    language: Mapped[str]
    """As it is written into the name."""
    form: Mapped[Form] = mapped_column(_one_of(Form))
    provider: Mapped[str]
    candidate_id: Mapped[str]
    candidate: Mapped[dict[str, Any]] = mapped_column(JSON)
    """What the provider said of it, for display only."""
    state: Mapped[DownloadState] = mapped_column(_one_of(DownloadState), default=DownloadState.WAITING)
    question: Mapped[str | None]
    """Kept after the answer."""
    detected: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    sync: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    content: Mapped[bytes | None] = mapped_column(deferred=True)
    """What was fetched, then what is to be saved, until the download ends. So it is never fetched twice."""
    corrected: Mapped[bytes | None] = mapped_column(deferred=True)
    """The same with a correction that is likely but not confirmed, for as long as the owner is asked."""
    ending: Mapped[str | None]
    operation_id: Mapped[str | None]
    """In the journal of the library folder. Set before the first change there."""
    saved_path: Mapped[str | None] = mapped_column(FileName)
    """Below the root. Set together with the operation."""
    replaced: Mapped[bool] = mapped_column(default=False)
    """There was a subtitle with that name, which the file service kept."""
    undoing: Mapped[bool] = mapped_column(default=False)
    """An undo began and its end was not stored yet."""
    error_code: Mapped[str | None]
    retry_at: Mapped[datetime | None]
    asked_at: Mapped[datetime]
    ended_at: Mapped[datetime | None]
    batch_item_id: Mapped[int | None] = mapped_column(index=True)
    """The gap that a batch got it for, also when a later one took its place there. No foreign key, as that
    table has one to this already. An id is never used again."""
    wish: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    """What the profile asked for when a batch chose it."""


class Batch(Base):
    """Missing subtitles that the owner wants with one press."""

    __tablename__ = "batch"
    __table_args__ = (_NEVER_REUSED,)

    title_id: Mapped[int | None] = _ref("media_title.id", ondelete="SET NULL", index=True)
    """When it is about one title."""
    name: Mapped[str | None]
    """Of that title, as it was then."""
    season: Mapped[int | None]
    titles: Mapped[int]
    root_id: Mapped[int | None] = mapped_column(index=True)
    """Of a standing one, for the videos of a library folder. No foreign key, as SQLite cannot add one.
    An id is never used again."""
    is_older: Mapped[bool] = mapped_column(default=False, server_default=text("0"))
    """A standing one for the videos that were there before, and not for the new ones."""
    asked_at: Mapped[datetime]
    is_cancelled: Mapped[bool] = mapped_column(default=False)
    """What was handed over and not fetched then does not wait again."""
    held_by: Mapped[str | None]
    """Why the whole batch waits, until `retry_at`."""
    retry_at: Mapped[datetime | None]


class BatchItem(Base):
    """One video and a language that it lacks."""

    __tablename__ = "batch_item"
    __table_args__ = (
        UniqueConstraint("batch_id", "media_file_id", "language"),
        Index(None, "state"),
        _NEVER_REUSED,
    )

    batch_id: Mapped[int] = _ref("batch.id")
    media_file_id: Mapped[int] = _ref("media_file.id", index=True)
    language: Mapped[str]
    """As the rule of the profile names it, without a region."""
    state: Mapped[ItemState] = mapped_column(_one_of(ItemState), default=ItemState.WAITING)
    error_code: Mapped[str | None]
    tries: Mapped[int] = mapped_column(default=0)
    """Searches to which no answer came."""
    retry_at: Mapped[datetime | None]
    download_id: Mapped[int | None] = _ref("download.id", ondelete="SET NULL", index=True)
    file_version: Mapped[int | None]
    """In a standing batch: the video that it is about, so that a new one is begun anew."""
    first_try: Mapped[datetime | None]
    """In a standing batch."""
    replaces_id: Mapped[int | None]
    """The subtitle beside the video whose timing could not be confirmed. No foreign key either."""


class TimingCheck(Base):
    """A subtitle file to be compared with a video. Kept while a correction can be undone."""

    __tablename__ = "timing_check"
    __table_args__ = (Index(None, "state"), _NEVER_REUSED)

    subtitle_file_id: Mapped[int] = _ref("subtitle_file.id", index=True)
    subtitle_version: Mapped[int]
    media_file_id: Mapped[int] = _ref("media_file.id", index=True)
    file_version: Mapped[int]
    state: Mapped[CheckOfTiming] = mapped_column(_one_of(CheckOfTiming), default=CheckOfTiming.WAITING)
    sync: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    content: Mapped[bytes | None] = mapped_column(deferred=True)
    """The subtitle with its times corrected, until that is saved."""
    size: Mapped[int | None]
    sha256: Mapped[str | None]
    """Of the subtitle as it was compared. Nothing else is ever replaced."""
    operation_id: Mapped[str | None]
    """In the journal of the library folder. Set before the first change there."""
    undoing: Mapped[bool] = mapped_column(default=False)
    """An undo began and its end was not stored yet."""
    error_code: Mapped[str | None]
    asked_at: Mapped[datetime]
    ended_at: Mapped[datetime | None]
    is_automatic: Mapped[bool] = mapped_column(default=False, server_default=text("0"))
    corrected_by: Mapped[Actor | None] = mapped_column(_one_of(Actor, constraint=False))
    """Also of a check that nobody asked for, the owner can take the correction."""


class LanguageResult(Base):
    __tablename__ = "language_result"
    __table_args__ = (UniqueConstraint("subtitle_file_id", "version", "detector_version"),)

    subtitle_file_id: Mapped[int] = _ref("subtitle_file.id")
    version: Mapped[int]
    detector_version: Mapped[int]
    language: Mapped[str | None]
    reason: Mapped[str]
    confidence: Mapped[float | None]
    runner_up: Mapped[str | None]


class TrackFacts(Base):
    __tablename__ = "track_facts"
    __table_args__ = (UniqueConstraint("key"),)

    key: Mapped[str]
    facts: Mapped[dict[str, Any]] = mapped_column(JSON)


class Profile(Base):
    __tablename__ = "profile"
    __table_args__ = (UniqueConstraint("name"), _NEVER_REUSED)

    name: Mapped[str]
    version: Mapped[int] = mapped_column(default=1)
    is_default: Mapped[bool] = mapped_column(default=False)
    count_text: Mapped[bool] = mapped_column(default=True)
    count_picture: Mapped[bool] = mapped_column(default=True)
    hearing_impaired: Mapped[HearingImpaired] = mapped_column(
        _one_of(HearingImpaired), default=HearingImpaired.ACCEPT
    )


class ProfileRule(Base):
    __tablename__ = "profile_rule"
    __table_args__ = (UniqueConstraint("profile_id", "language"),)

    profile_id: Mapped[int] = _ref("profile.id")
    position: Mapped[int]
    language: Mapped[str]
    choices: Mapped[list[str]] = mapped_column(JSON)
    required: Mapped[bool] = mapped_column(default=True)
    unless_audio: Mapped[bool] = mapped_column(default=False)


class ProfileAssignment(Base):
    __tablename__ = "profile_assignment"
    __table_args__ = (UniqueConstraint("root_id", "folder"),)

    root_id: Mapped[int] = _ref("root.id")
    folder: Mapped[str] = mapped_column(FileName)
    profile_id: Mapped[int] = _ref("profile.id", ondelete="RESTRICT", index=True)


class Coverage(Base):
    __tablename__ = "coverage"
    __table_args__ = (
        UniqueConstraint("media_file_id", "rule_id"),
        Index(None, "language", "kind", "profile_id", "status"),
    )

    media_file_id: Mapped[int] = _ref("media_file.id")
    rule_id: Mapped[int] = _ref("profile_rule.id", index=True)
    language: Mapped[str]
    kind: Mapped[MediaKind] = mapped_column(_one_of(MediaKind))
    profile_id: Mapped[int] = _ref("profile.id", index=True)
    required: Mapped[bool]
    status: Mapped[CoverageStatus] = mapped_column(_one_of(CoverageStatus))
    reason: Mapped[str]


class CoverageDay(Base):
    __tablename__ = "coverage_day"
    __table_args__ = (
        UniqueConstraint("day", "kind", "profile_id", "language"),
        Index(
            "uq_coverage_day_all_profiles",
            *("day", "kind", "language"),
            unique=True,
            sqlite_where=text("all_profiles"),
        ),
    )

    day: Mapped[date]
    kind: Mapped[MediaKind] = mapped_column(_one_of(MediaKind))
    profile_id: Mapped[int | None] = _ref("profile.id", ondelete="SET NULL", index=True)
    """Empty once the profile is deleted: a past day cannot be rebuilt, so its counts stay."""
    all_profiles: Mapped[bool] = mapped_column(default=False)
    """Of all together, where a video counts once. Files of one can have different profiles, so it is not
    the sum of theirs."""
    language: Mapped[str]
    embedded: Mapped[int] = mapped_column(default=0)
    external: Mapped[int] = mapped_column(default=0)
    both: Mapped[int] = mapped_column(default=0)
    missing: Mapped[int] = mapped_column(default=0)
    unknown: Mapped[int] = mapped_column(default=0)
    not_needed: Mapped[int] = mapped_column(default=0)


class Scan(Base):
    __tablename__ = "scan"
    __table_args__ = (
        Index(None, "root_id", "started"),
        Index("uq_scan_running", "root_id", unique=True, sqlite_where=text("state = 'running'")),
        _NEVER_REUSED,
    )

    root_id: Mapped[int] = _ref("root.id")
    state: Mapped[ScanState] = mapped_column(_one_of(ScanState), default=ScanState.QUEUED)
    started_by: Mapped[Actor] = mapped_column(_one_of(Actor))
    accept_changes: Mapped[bool] = mapped_column(default=False)
    """The owner confirmed that the folder is the right one and that files are meant to be gone."""
    folders: Mapped[list[str] | None] = mapped_column(JSON(none_as_null=True))
    """Below the root. Only these are looked at, with all inside them. None: the whole root."""
    started: Mapped[datetime | None]
    finished: Mapped[datetime | None]
    last_folder: Mapped[str | None] = mapped_column(FileName)
    files_seen: Mapped[int] = mapped_column(default=0)
    added: Mapped[int] = mapped_column(default=0)
    changed: Mapped[int] = mapped_column(default=0)
    missing: Mapped[int] = mapped_column(default=0)
    unreadable: Mapped[list[str]] = mapped_column(JSON, default=list)
    vanished: Mapped[list[str]] = mapped_column(JSON, default=list)
    """Folders that went away before they could be read. Their files are left alone in this scan."""
    links_skipped: Mapped[int] = mapped_column(default=0)
    error: Mapped[str | None]


class Event(Base):
    __tablename__ = "event"

    at: Mapped[datetime] = mapped_column(index=True)
    kind: Mapped[EventKind] = mapped_column(_one_of(EventKind, constraint=False))
    actor: Mapped[Actor] = mapped_column(_one_of(Actor))
    reason: Mapped[str | None]
    title_id: Mapped[int | None] = _ref("media_title.id", ondelete="SET NULL", index=True)
    episode_id: Mapped[int | None] = _ref("episode.id", ondelete="SET NULL", index=True)
    media_file_id: Mapped[int | None] = _ref("media_file.id", ondelete="SET NULL", index=True)
    detail: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class Setting(Base):
    __tablename__ = "setting"
    __table_args__ = (UniqueConstraint("name"),)

    name: Mapped[str]
    value: Mapped[Any] = mapped_column(JSON)


class Account(Base):
    __tablename__ = "account"
    # There is one owner, also when two browsers set the password at the same time.
    __table_args__ = (CheckConstraint("id = 1", name="only_one"),)

    password_hash: Mapped[str]


class LoginSession(Base):
    __tablename__ = "session"
    __table_args__ = (UniqueConstraint("token_hash"),)

    token_hash: Mapped[str]
    expires: Mapped[datetime]
