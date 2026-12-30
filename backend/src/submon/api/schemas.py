from collections.abc import Iterable
from datetime import date, datetime
from typing import Annotated, Any, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    StrictBool,
    StrictInt,
    StringConstraints,
    model_validator,
)

from submon.db.models import (
    Actor,
    CheckOfTiming,
    CheckState,
    DownloadState,
    EventKind,
    Health,
    LanguageFrom,
    LanguageResult,
    ProbeState,
    ProfileSource,
    ScanState,
    TrackKind,
)
from submon.downloads.accounts import AccountProblem, RefusalCode
from submon.downloads.outcomes import Outcome
from submon.downloads.queue import Answer, Question
from submon.downloads.run import CheckProblem, Problem
from submon.downloads.search import Apart, Doubt, Fit
from submon.kinds import CoverageStatus, Form, HearingImpaired, Match, MediaKind, OnServer, ServerKind
from submon.language import DetectionReason, Line
from submon.library.review import Suggestion
from submon.library.roots import FolderProblem
from submon.library.titles import LaneProblem, Place, Show
from submon.names.tags import known_languages
from submon.profiles.coverage import Tally
from submon.profiles.model import CoverageReason
from submon.providers.base import FailureKind
from submon.providers.sites import Limit, Needs
from submon.servers.base import ErrorCode
from submon.servers.user_sign_in import WithUsers
from submon.watch.clips import ClipProblem, ClipState
from submon.watch.moments import ClipPlace
from submon.worker.schedule import Schedule, TimingCheck


def _is_text[Value: (str, SecretStr)](value: Value) -> Value:
    # JSON can hold half a surrogate pair, which cannot be encoded, and Pydantic lets it through.
    (value.get_secret_value() if isinstance(value, SecretStr) else value).encode()
    return value


Secret = Annotated[SecretStr, AfterValidator(_is_text)]
Text = Annotated[str, StringConstraints(max_length=4096), AfterValidator(_is_text)]
SearchText = Annotated[Text, StringConstraints(max_length=200)]
"""Folding makes a character up to 18 times longer, and SQLite refuses patterns of more than 50,000 bytes."""
Name = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=200),
    AfterValidator(_is_text),
]
ProfileName = Annotated[Name, StringConstraints(max_length=100)]
Tag = Annotated[str, StringConstraints(max_length=35), AfterValidator(_is_text)]
"""A language, with or without its region. The policy decides whether it knows it."""
Id = Annotated[int, Field(ge=1, lt=2**63)]
"""SQLite cannot compare with a larger number."""


def _is_known(language: str) -> str:
    if language not in _LANGUAGES:
        raise ValueError("not a language")
    return language


_LANGUAGES = frozenset(known_languages())
Language = Annotated[str, AfterValidator(_is_known)]
"""Without a region."""
Day = Annotated[date, Field(ge=date(1970, 1, 2), le=date(2200, 1, 1))]
"""In the time zone of this machine. The first and last ones a `date` can have cannot be converted."""


type UnknownReason = Literal[
    "pending", "not_text", "name_disagrees", "too_short", "low_confidence", "mixed", "close_languages",
    "unreadable",
]  # fmt: skip
"""Why the language of a subtitle is not known. `pending`: it was not checked yet."""


class ErrorDetail(BaseModel):
    code: str
    message: str
    retryable: bool
    correlation_id: str
    retry_at: datetime | None = None
    """Left out unless a provider has a limit: before that time, it is not asked again."""


class ErrorBody(BaseModel):
    error: ErrorDetail


class Page[Item](BaseModel):
    items: list[Item]
    total: int

    @classmethod
    def whole(cls, items: list[Item]) -> Self:
        return cls(items=items, total=len(items))


class Part[Item](Page[Item]):
    """Of a long list, whose `total` is that of all of it."""

    skip: int
    """How many items are before these."""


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
    reading: bool
    """From when a reading is asked for until it has ended. What it found is in the other fields then."""
    problem: ErrorCode | None
    """Why the server could not be used or read the last time."""
    problem_message: str | None
    roots: int
    roots_to_link: list[RootToLink]
    """Those that need a library of this server, because another one was connected before."""


class PlexSignInBody(BaseModel):
    link: bool = False
    """With a short code to type at plex.tv/link, for when a window cannot open."""


class PlexSignIn(BaseModel):
    id: str
    window: str | None
    """The address to open."""
    code: str | None
    """To type at plex.tv/link. One of the two is null."""
    expires_at: datetime


class PlexServer(BaseModel):
    server_id: str
    name: str
    owned: bool
    """Only those the owner has can be connected."""
    addresses: list[str]


class PlexSignInState(BaseModel):
    state: Literal["waiting", "ready"]
    expires_at: datetime
    servers: list[PlexServer]


class _Connecting(BaseModel):
    id: Id | None = None
    """The connected server that this takes the place of. Without it, one is added."""
    confirm: bool = False
    """As in `ServerChange`."""


class PlexChoose(_Connecting):
    sign_in: Text
    server_id: Text
    address: Text = ""
    """Instead of those that Plex lists."""


class UserSignIn(_Connecting):
    kind: WithUsers
    address: Text
    username: Name
    password: Secret
    """May be empty: there are users without one."""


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


class LibrarySize(BaseModel):
    titles: int
    episodes: int | None
    """None for movies."""


class LibraryItem(BaseModel):
    id: str | None
    name: str
    kind: MediaKind | None
    problem: Literal["mixed", "other_kind"] | ErrorCode | None
    """The first two are libraries SubMon does not read. With the others no sample could be read."""
    size: LibrarySize | None
    """Of the whole library, as the media server counts. None when it did not tell in time."""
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


class ScanToAccept(BaseModel):
    scan_id: Id
    """The latest one that the owner saw. What a newer one found must be seen first."""


class RootChange(BaseModel):
    """What is left out or null stays."""

    name: Name | None = None
    path: Text | None = None
    link: Link | None = None
    exclusions: Annotated[list[Text], Field(max_length=200)] | None = None
    may_write: StrictBool | None = None
    """Allowing it tries it first. A new path takes the permission back, so it is given apart from that."""
    automatic: StrictBool | None = None
    """Whether SubMon gets subtitles for new videos by itself, for which it must be allowed to save them."""
    older: StrictBool | None = None
    """Whether it does so for the videos too that were there before. Only together with `automatic`."""
    shown_path: Text | None = None
    """The path for which the owner gives that permission. It must be the one the folder has."""
    leave_unfinished: StrictBool = False
    """A new path, although a change of a file at the old one was interrupted and could not be finished."""
    confirm: bool = False

    @model_validator(mode="after")
    def _permission_is_for_the_shown_path(self) -> Self:
        if self.may_write and (self.path is not None or self.shown_path is None):
            raise ValueError("needs shown_path, and no other path")
        return self


class NewVideosAnswer(BaseModel):
    get: StrictBool
    """False leaves out all that are there now. They count as older videos then."""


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
    vanished: list[str]
    """The first folders that went away before they could be read. Their files are left as they were."""
    vanished_total: int
    error: str | None
    folders: list[str] | None
    """Below the library folder, when only these were looked at."""


class ListedScan(ScanItem):
    about: list[Place]
    """What changed, at most three: the movie or episode, or the season when several of its episodes did."""
    about_total: int
    """0 also where very much changed, as in the first scan of a folder."""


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
    may_write: bool
    """SubMon may save subtitles in it."""
    automatic: bool
    """It gets them for new videos by itself."""
    older: bool
    """And for those that were there before."""
    older_lacking: int | None
    """How many of these lack something. Null while the folder is away, as that is not known then."""
    new_videos_waiting: int | None
    """So many came at once that the owner is asked whether to get their subtitles. Null when not asked."""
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
    on_server: int
    """Videos for which subtitles of the media server are still to be checked."""
    subtitles: int
    """Missing ones that a batch gets now or later. Not those that wait for the provider or the owner."""
    paused: bool
    running: RunningScan | None


class SettingsItem(BaseModel):
    probe_workers: int
    language_workers: int
    schedule: Schedule
    paused: bool
    timing_check: TimingCheck
    """Of downloads. One that the owner asks for himself is always made."""
    reserve: int
    """Downloads of each day that are left for the owner. On a small account it is a quarter at most."""
    most_probe_workers: int
    most_language_workers: int


class SettingsChange(BaseModel):
    """What is left out or null stays."""

    model_config = ConfigDict(extra="forbid")

    probe_workers: StrictInt | None = None
    language_workers: StrictInt | None = None
    schedule: Schedule | None = None
    paused: StrictBool | None = None
    timing_check: TimingCheck | None = None
    reserve: StrictInt | None = None


class Counts(BaseModel):
    """How many videos have a status. A movie or an episode is one video, whatever number of files it has."""

    embedded: int
    """Those that have it beside the file too are counted here, and only here."""
    external: int
    missing: int
    unknown: int
    not_needed: int
    percent: int | None
    """Of those that need it, rounded down. Null when none does."""

    @classmethod
    def of(cls, tally: Tally, **values: Any) -> Self:
        return cls(**vars(tally), percent=tally.percent, **values)


class LanguageCounts(Counts):
    language: str


class WantedLanguage(LanguageCounts):
    required: bool
    """Optional languages are in no other count or filter."""


class TitleLanguage(WantedLanguage):
    status: CoverageStatus | None
    """When it is about a single video."""


class ProfileRef(BaseModel):
    id: int
    name: str


class TitleItem(BaseModel):
    id: int
    kind: MediaKind
    name: str
    year: int | None
    poster: str | None
    """The address of the picture. Another picture has another address."""
    videos: int
    unread: int
    """How many of them have a file that waits to be read, in a folder that is there."""
    away: int
    """How many of them have a file in a folder that is not available."""
    file_count: int
    duration: float | None
    """Of a movie, in seconds. The longest of its files."""
    folders: list[str]
    """The lowest folder that has all its files, for each root."""
    audio: list[str | None]
    """The most frequent first. Null for a track whose language is unknown."""
    profiles: list[ProfileRef]
    languages: list[TitleLanguage]
    """In the order of the profile. Empty while no profile applies or the folder is unavailable. In a list
    of one profile, only what that one asks of its files."""


class ListedTitle(TitleItem):
    matching: int
    """How many of its videos fit the filters."""


class RuleItem(BaseModel):
    language: Tag
    choices: list[Tag]
    """The variants that count, the most wanted first. The language itself stands for an unknown region."""
    required: bool
    unless_audio: bool
    """Not needed when the video is spoken in this language."""


class PolicyBody(BaseModel):
    """Everything is needed, so that what a page forgets to send is not reset."""

    rules: list[RuleItem]
    """In the order they are shown. None at all wants nothing."""
    count_text: bool
    count_picture: bool
    hearing_impaired: HearingImpaired


class NewProfile(PolicyBody):
    name: ProfileName


class ProfileChange(NewProfile):
    version: int
    """The one that was read. Every change of this profile raises it, but not that another one becomes the
    default."""
    make_default: bool = False
    """False changes nothing: another profile becomes the default instead."""


class PreviewBody(PolicyBody):
    title_id: Id | None = None


class ProfileFolder(BaseModel):
    root_id: Id
    folder: Text
    """Below the root, or "" for all of it."""


class FoldersChange(BaseModel):
    version: int
    folders: Annotated[list[ProfileFolder], Field(max_length=500)]


class AssignedFolder(ProfileFolder):
    videos: int
    """The present ones below it, whichever profile they have. 0 when there is no such folder."""


class ProfileItem(PolicyBody):
    id: int
    name: str
    version: int
    is_default: bool
    folders: list[AssignedFolder]
    movies: int
    """Those with a present file that has this profile in effect, as last calculated."""
    series: int


class TitlePreview(TitleLanguage):
    reason: CoverageReason | None
    """Like `status`, only when it is about a single video."""
    choice: str | None


class PreviewItem(BaseModel):
    """In the order of the rules, the optional ones too."""

    now: list[LanguageCounts]
    after: list[LanguageCounts]
    title: list[TitlePreview] | None


class VariantItem(BaseModel):
    code: str
    name: str


class LanguageItem(BaseModel):
    code: str
    name: str
    variants: list[VariantItem]
    """What a new rule for this language accepts, in this order. The first is the one without a region."""
    files: int
    """The present ones that have it as audio or as a subtitle."""


class KindCount(BaseModel):
    titles: int
    videos: int


class KindCounts(BaseModel):
    movie: KindCount
    series: KindCount


class TitlePage(Part[ListedTitle]):
    videos: int
    """How many videos of all these titles fit the filters."""
    kinds: KindCounts
    """The same filters for each kind, whichever one is shown."""


class Pick(BaseModel):
    profile_id: int | None
    differs: bool
    """The files do not all have the same one, as after titles were joined on the server."""


class TitleChange(BaseModel):
    profile_id: Id | None
    """Null leaves the choice to the folders and the default."""


_Titles = Annotated[list[Id], Field(max_length=5000)]


class AllMatching(BaseModel):
    """The titles that `GET /titles` finds with the same filters, all of them."""

    # A misspelt filter would otherwise find everything.
    model_config = ConfigDict(extra="forbid")

    kind: MediaKind | None = None
    show: Show = "all"
    lang: Language | None = None
    profile: Id | None = None
    q: SearchText = ""
    without: _Titles = []


class PickPreviewBody(BaseModel):
    titles: Annotated[_Titles, Field(min_length=1)] | AllMatching
    profile_id: Id | None
    """Null leaves the choice to the folders and the default."""


class PickBody(PickPreviewBody):
    seen: Text
    """That of the preview."""


class PickPreview(BaseModel):
    titles: int
    """Those that exist. Of the ids that were sent, some may not."""
    videos: int
    titles_changed: int
    """Those that would get another profile than the one in effect, for some of their files at least."""
    videos_changed: int
    picks: int
    """How many titles have another pick now. Without any, nothing would change."""
    now: list[WantedLanguage]
    after: list[WantedLanguage]
    seen: str
    """Stands for these titles and the profile, so that nothing else is changed than what was shown."""


class LanguageStatus(BaseModel):
    language: str
    required: bool
    status: CoverageStatus


class FileLanguage(LanguageStatus):
    reason: CoverageReason
    choice: str | None
    """The variant that was found, such as `es-419`."""
    tracks: list[int]
    """What satisfies the rule, by `index`: subtitles, or with `not_needed` the audio. Empty, as are the
    other two, while a change is still being calculated."""
    subtitles: list[int]
    """The files beside the video that satisfy it, by `id`."""
    on_server: list[int]
    """Those that only the media server has and that satisfy it, by `id`."""


class TrackItem(BaseModel):
    index: int
    kind: TrackKind
    codec: str
    language: str | None
    tag: str | None
    """The language as the file says it."""
    title: str | None
    form: Form | None
    is_text: bool | None
    is_readable: bool
    """SubMon can read its text. There are kinds of text for which it cannot."""
    is_default: bool
    commentary: bool


class Detected(BaseModel):
    """What the text says."""

    language: str | None
    reason: DetectionReason
    confidence: float | None
    runner_up: str | None

    @classmethod
    def of(cls, result: LanguageResult | None) -> Self | None:
        return None if result is None else cls.model_validate(result, from_attributes=True)


class SubtitleItem(BaseModel):
    """A subtitle file beside a video."""

    id: int
    path: str
    format: str
    is_text: bool
    match: Match
    """Only `exact` ones count."""
    form: Form
    state: CheckState
    language: str | None
    reason: UnknownReason | None
    language_from: LanguageFrom | None
    name_language: str | None
    language_before: str | None
    """While it is `pending`: the language it had before it changed. It counts for nothing."""
    detected: Detected | None
    older_than_video: bool
    """The video was replaced after this came, and nobody has compared the two since."""


class ServerSubtitleItem(BaseModel):
    """A subtitle that only the media server has, in its own storage."""

    id: int
    server: ServerKind
    title: str | None
    format: str
    form: Form
    language: str | None
    tag: str | None
    state: OnServer
    """Only `right` ones count. One stays `waiting` for as long as no language needs it."""
    needed: bool
    """Whether a language waits for it to be checked."""


class FileItem(BaseModel):
    id: int
    root_id: int
    root_name: str
    root_path: str
    root_health: Health
    path: str
    """Below the root."""
    size: int
    modified: datetime
    missing_since: datetime | None
    duration: float | None
    state: ProbeState
    read_before: bool
    """With `pending`: whether it is read again."""
    message: str | None
    profile: ProfileRef | None
    profile_source: ProfileSource | None
    languages: list[FileLanguage]
    tracks: list[TrackItem]
    """Those of the file as it is now, so none until it was read."""
    subtitles: list[SubtitleItem]
    on_server: list[ServerSubtitleItem]
    """Not those that may be files beside the video."""


class EpisodeItem(BaseModel):
    id: int | None
    number: int | None
    name: str | None
    file_ids: list[int]
    audio: list[str | None]
    languages: list[LanguageStatus]
    other_languages: list[str]
    """Of subtitles that are there although no rule asks for their language."""


class SeasonItem(BaseModel):
    season: int
    """0 for specials."""
    languages: list[TitleLanguage]
    episodes: list[EpisodeItem]


class TitleDetail(TitleItem):
    summary: str | None
    imdb_id: str | None
    tmdb_id: str | None
    tvdb_id: str | None
    background: str | None
    pick: Pick
    other_languages: list[str]
    files: list[FileItem]
    """The present ones. When there are none, those that are gone."""
    seasons: list[SeasonItem]
    unnumbered: list[EpisodeItem]
    """Videos of a show that are no known episode, each with one file."""
    unnumbered_languages: list[TitleLanguage]


type RetryReason = Literal["folder_unavailable", "gone", "changed", "held"]


class RetryItem(BaseModel):
    state: Literal["queued", "reading", "after_scan"]
    """`after_scan`: it can only be read after a scan of its folder, which was started."""
    reason: RetryReason | None
    """Why it needs one. `gone` and `changed` are about the video or a subtitle beside it. `held`: it gave no
    result when it was last tried."""


class LaneItem(BaseModel):
    subtitle_id: int
    file_ids: list[int]
    problem: LaneProblem | None
    """`gone`, `changed` and `link`: it is not the file that the last scan saw. `no_times`: it counts in
    frames and does not say how many there are in a second. `too_slow`: it may work the next time."""
    lines: int
    cues: list[tuple[float, float]]
    """From when to when there is text, in seconds. Lines that overlap are one."""
    complete: bool
    """False when only the first ones are given."""


class LanePage(Page[LaneItem]):
    """The first ones. `total` counts all."""


class Square(BaseModel):
    """An episode, or a video of a show that is no known one, which only has a `file_id`."""

    id: int | None
    number: int | None
    name: str | None
    file_id: int | None
    status: CoverageStatus


class AtlasSeason(BaseModel):
    season: int
    episodes: list[Square]


class AtlasShow(Counts):
    type: Literal["show"]
    id: int
    name: str
    year: int | None
    seasons: list[AtlasSeason]
    unnumbered: list[Square]


class MovieSquare(BaseModel):
    id: int
    name: str
    year: int | None
    status: CoverageStatus


class AtlasDecade(Counts):
    """Of a decade with very many movies a part. The counts are those of all of it."""

    type: Literal["decade"]
    id: int
    """Of this part, for as long as the parts are as large as they are."""
    decade: int | None
    skip: int
    """How many of its movies are in the parts before."""
    listed: int
    """How many it has in all of its parts: only those with something missing when `gaps` asks for them."""
    movies: list[MovieSquare]


class AtlasPage(Part[AtlasShow | AtlasDecade]):
    titles: int
    """How many shows or movies there are in all. `total` counts the rows."""

    language: str | None
    """The one that is shown. Null when no profile asks for any."""


class OverviewLanguage(LanguageCounts):
    movie: Counts
    series: Counts


class LeftOutItem(BaseModel):
    """Files that are in no count, each for one reason."""

    unavailable: int
    unidentified: int
    unassigned: int


class AttentionItem(BaseModel):
    code: Literal[
        "server_problem",
        "scan_to_confirm",
        "folder_unavailable",
        "unreadable_videos",
        "unknown_videos",
        "unknown_languages",
        "replaced_videos",
    ]
    count: int
    name: str | None = None
    """Of the server or folder."""
    root_id: int | None = None
    problem: ErrorCode | None = None
    since: date | None = None


class OverviewItem(BaseModel):
    languages: list[OverviewLanguage]
    """The required ones of the profiles in question, those of the default profile first."""
    left_out: LeftOutItem
    attention: list[AttentionItem]
    """Whatever filters the page has."""


class HistoryPoint(Counts):
    day: date


class HistoryLanguage(BaseModel):
    language: str
    points: list[HistoryPoint]
    """Without the days that have no record."""


class HistoryItem(BaseModel):
    from_: date = Field(serialization_alias="from")
    to: date
    languages: list[HistoryLanguage]


class EventItem(BaseModel):
    id: int
    at: datetime
    day: date
    """In the time zone of this machine, as `from` and `to` are."""
    kind: EventKind
    reason: str | None
    actor: Actor
    file_id: int | None
    place: Place | None
    """The title it is about, as it is called now."""
    detail: dict[str, Any]
    """As it was stored. `type` is `video`, `subtitle`, `title`, `profile` or `settings`."""


class ReviewItem(BaseModel):
    id: int
    type: Literal["subtitle", "video"]
    root_id: int
    root_path: str
    path: str
    places: list[Place]
    """What the video is that a subtitle belongs to, or may belong to."""
    form: Form | None = None
    language: str | None = None
    name_language: str | None = None
    reason: UnknownReason | None = None
    detected: Detected | None = None
    suggestion: Suggestion | None = None
    example: str | None = None
    """With an unknown language: how its name could say one."""
    state: ProbeState | None = None
    """Of a video, with the message of FFprobe."""
    message: str | None = None


class ReviewCounts(BaseModel):
    language: int
    disagree: int
    unmatched: int
    names: int
    unknown_videos: int
    unreadable_videos: int


class ReviewPage(Part[ReviewItem]):
    counts: ReviewCounts


class ProviderBody(BaseModel):
    """What the site `needs`: an account, only a key as `secret`, or nothing."""

    user_name: Name | None = None
    secret: Annotated[Secret, Field(min_length=1, max_length=1000)] | None = None
    vip: bool = False
    """VIP accounts have an address of their own."""


VideoKind = Literal["movie", "episode"]
"""By the values of the provider's MediaKind, whose name the API uses for the kind of a title."""


class ProviderItem(BaseModel):
    id: str
    name: str
    address: str
    media: list[VideoKind]
    needs: Needs
    limit: Limit
    is_on: bool
    is_stored: bool
    """Its account or key, also while it is off."""
    problem: Literal["no_app_key"] | AccountProblem | None
    """`no_app_key`: this SubMon cannot use the provider, so there is nothing to fill in. `auth`: it refused
    the account or key. `password_lost`: the stored one can no longer be read. The last two only
    while it is on."""
    user_name: str | None
    vip: bool


class ProviderList(BaseModel):
    items: list[ProviderItem]


class SearchBody(BaseModel):
    language: Language


class FoundItem(BaseModel):
    id: str
    release: str | None
    fit: Fit
    """Why it stands where it does. `hash`: the provider knows it for a file with the same fingerprint.
    `file`: it only has the same name. Then the same release, the same source, or nothing of that."""
    site: str
    """The name of the one that has it."""
    title_only: bool
    """The provider gives no id for it, so only the title says that it is the right film or show."""
    language: str
    """With its region only when the provider states that."""
    language_name: str
    apart: Apart | None
    """Why it does not give the profile what it wants. These come after all others."""
    hearing_impaired: bool | None
    forced: bool | None
    machine_translated: bool | None
    trusted: bool | None
    """Of whoever uploaded it. None where the provider does not say, as for `downloads`."""
    downloads: int | None


class SiteAnswer(BaseModel):
    id: str
    name: str
    left: int | None
    """Downloads, as the site counts them, also for other apps."""
    limit: int | None
    problem: FailureKind | RefusalCode | None
    """Why its results are not here."""
    retry_at: datetime | None


class SearchItem(BaseModel):
    id: str
    expires_at: datetime
    """From then on a result can no longer be used."""
    sites: list[SiteAnswer]
    """Those that were asked."""
    items: list[FoundItem]
    """The best first."""


class DownloadBody(BaseModel):
    search_id: Annotated[Text, StringConstraints(max_length=100)]
    result_id: Annotated[Text, StringConstraints(max_length=200)]


Shift = Annotated[float, Field(ge=-600, le=600, allow_inf_nan=False)]
"""Seconds by which the owner moved a text, later when above 0."""


class AnswerBody(BaseModel):
    answer: Answer
    shift: Shift = 0

    @model_validator(mode="after")
    def _is_for_a_text(self) -> Self:
        if self.answer == "discard" and self.shift:
            raise ValueError("nothing is saved that could be moved")
        return self


class TextLine(BaseModel):
    start: float
    end: float
    text: str
    """Without its markup. It comes from strangers."""

    @classmethod
    def all_of(cls, lines: Iterable[Line]) -> list[Self]:
        return [cls(start=line.start, end=line.end, text=line.text) for line in lines]


class WatchedText(BaseModel):
    """A subtitle to be shown with its video."""

    sha256: str
    """Of the subtitle as it is, which names it when it is to be changed."""
    video_version: int | None
    """Of the video it is beside, for the same reason. None for a download, which holds on to its own."""
    found: list[TextLine]
    corrected: list[TextLine] | None
    """With the correction that SubMon knows."""
    check_id: int | None
    """The check that this correction is from, for a subtitle beside a video."""
    can_move: bool
    """Whether SubMon can change its times."""


class ClipBody(BaseModel):
    """Not a time in the video, as that would end in a command."""

    model_config = ConfigDict(extra="forbid")

    place: ClipPlace
    number: Annotated[int, Field(ge=0, le=10_000)] = 0
    """How often another moment was wanted there."""


class ClipText(BaseModel):
    """What a text inside a video shows during a clip."""

    track: int
    """Its index, as in `tracks` of the video."""
    lines: list[TextLine]


class ClipItem(BaseModel):
    """A short part of a video, to judge a subtitle by."""

    id: str
    file_id: int
    place: ClipPlace
    number: int
    places: list[ClipPlace]
    """All that this video has."""
    state: ClipState
    """`no_speech`: SubMon listened and found none, so there is no clip. Another moment can have some."""
    start: float | None
    """In the video, as the times of its subtitles."""
    seconds: float | None
    has_speech: bool | None
    """None: SubMon could not listen to it."""
    error: ClipProblem | None
    texts: list[ClipText] | None
    """None: they could not be read, or the clip is not ready."""
    is_active: bool
    """It goes on."""


class MoveBody(BaseModel):
    shift: Shift
    sha256: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
    video_version: Id
    check_id: Id | None = None
    """To begin with the correction of this check."""


class SuggestedTiming(BaseModel):
    """The most likely correction where none could be confirmed. Some lines may stay wrong."""

    offset: float
    """Seconds by which it moves the text."""
    scale: float
    is_used: bool
    """The owner took it, or `like_another`."""
    like_another: bool = False
    """It was used without a question, as another episode of the same release confirms it."""


class TimingItem(BaseModel):
    verdict: Literal["already_synced", "corrected", "unconfirmed", "not_checked"]
    """`unconfirmed`: it may be right or wrong. It is saved as fetched, unless `suggestion` was used.
    `not_checked`: as the owner wants it in the settings, so nothing is known of it."""
    reference: Literal["subtitle", "audio"] | None
    """What it was compared with: a text in the video, or its sound. None when with neither."""
    offset: float | None
    """Seconds by which it was moved. None when nothing was."""
    scale: float | None
    suggestion: SuggestedTiming | None
    too_few_lines: bool
    """It has fewer lines than SubMon needs to confirm a timing."""
    moved: float | None = None
    """Seconds by which the owner moved the text by hand, after anything else."""


class TimingCheckBody(BaseModel):
    subtitle_id: Id
    correct: bool = False
    """Also corrects it, if that is confirmed and no other video has the same subtitle."""


class TimingCheckItem(BaseModel):
    """A subtitle file compared with a video."""

    id: int
    file_id: int
    subtitle_id: int
    path: str
    """Of the subtitle, below the library folder. It is told while the file is gone, too."""
    state: CheckOfTiming
    timing: TimingItem | None
    """Once it is `done`. Nothing was moved then: `corrected` says what a correction would do."""
    error: CheckProblem | None
    """Why it `failed`."""
    asked_at: datetime
    ended_at: datetime | None
    is_active: bool
    """Also while its original is put back: it is `corrected` until that is done."""
    can_correct: bool
    """Also with what is likely but not confirmed, which is in `suggestion`."""
    can_undo: bool


class DownloadItem(BaseModel):
    id: int
    file_id: int
    site: str
    """The name of the one that it comes from."""
    language: str
    """With its region only when the provider stated that."""
    language_name: str
    form: Form
    release: str | None
    machine_translated: bool | None
    same_file: bool
    """The provider knew it for a file with the same fingerprint."""
    state: DownloadState
    question: Question | None
    """What the owner is asked, or was asked before it ended. `mixed_languages`: the text is in more than
    one. With a question about the language, `timing` can be unconfirmed too."""
    detected: Detected | None
    timing: TimingItem | None
    path: str | None
    """Below the library folder, once it was saved."""
    replaced: bool
    """It took the place of a subtitle whose timing could not be confirmed. That one was kept, and Undo puts
    it back."""
    error: Problem | None
    """Why it was refused or failed. `folder_away` while it is `checking` or `saving`: SubMon waits for the
    folder, for a day at most. It can be discarded meanwhile."""
    retry_at: datetime | None
    """The provider wants no download before. One that is `waiting` goes on by itself then."""
    asked_at: datetime
    ended_at: datetime | None
    is_active: bool
    """It has not ended."""
    can_discard: bool
    can_undo: bool


class AllowanceItem(BaseModel):
    """The downloads that the provider allows in a day, as it counts them, also for other apps."""

    left: int | None
    limit: int | None
    resets_at: datetime | None


class GapsBody(BaseModel):
    titles: Annotated[_Titles, Field(min_length=1)] | AllMatching
    season: Annotated[int, Field(ge=0, lt=2**31)] | None = None
    """Only with one title. Null for all of it."""
    episode: Id | None = None
    """Likewise, and without `season`."""

    @model_validator(mode="after")
    def _part_of_one(self) -> Self:
        parts = [part for part in (self.season, self.episode) if part is not None]
        if len(parts) > 1:
            raise ValueError("ask for a season or for an episode")
        if parts and not (isinstance(self.titles, list) and len(self.titles) == 1):
            raise ValueError("a season or an episode is that of one title")
        return self


class MissingLanguage(BaseModel):
    language: str
    missing: int
    """Videos that lack it."""
    required: bool
    """By some of them at least. Otherwise it is only wished for."""


class GapsItem(BaseModel):
    """What a batch could get."""

    languages: list[MissingLanguage]
    most_each: int
    """Downloads for one of them, when the first does not surely fit."""
    not_allowed: int
    """Missing ones in folders where SubMon may not save. They are not in `languages`, nor are the next."""
    under_way: int
    """Those that another batch or a download is about, which can also wait for the owner's answer."""
    media: list[VideoKind]
    """What the videos of `languages` are. Some sites have only one of the two."""


class BatchBody(GapsBody):
    languages: Annotated[list[Language], Field(min_length=1, max_length=200)]
    most: Annotated[int, Field(ge=1)]
    """The missing ones that the owner saw. If more are missing by now, nothing is begun."""


class BatchCounts(BaseModel):
    waiting: int
    later: int
    """Nothing sure was found yet. SubMon tries these again by itself, each at its `next_try`."""
    working: int
    for_you: int
    """Those with a question, and those for which only something doubtful was found."""
    saved: int
    not_saved: int


class BatchDetail(BaseModel):
    id: int
    title_id: int | None
    name: str | None
    """Of the title, when it is about one, or of the library folder."""
    season: int | None
    titles: int
    root_id: int | None
    """The library folder for whose videos SubMon fills this one by itself. It cannot be cancelled."""
    is_older: bool
    """For the videos that were there before, and not for the new ones."""
    goes_on: bool
    """False once the owner switched that off."""
    asked_at: datetime
    counts: BatchCounts
    left: int | None
    """Of older videos while it goes on: what SubMon has not looked for yet, listed or not. Null while
    the folder is away."""
    days_left: int | None
    """At the pace of the last week. Null in the first day, and when nothing is left."""
    held_by: Problem | Literal["reserve"] | None
    """Why all that waits is held up. It goes on by itself, `retry_at` or when that was put right."""
    retry_at: datetime | None
    last_saved: list[Place]
    """The videos that a subtitle was last saved for, at most three, the newest first."""


class BatchItemDetail(BaseModel):
    id: int
    file_id: int
    place: Place | None
    path: str
    """Of the video, below its library folder."""
    language: str
    outcome: Outcome
    error: Problem | Doubt | Literal["not_missing", "under_way", "none_left"] | None
    """Why it was skipped or failed, why it still waits, or what is doubtful about the best that was found."""
    next_try: datetime | None
    """When SubMon tries it again by itself, also while the owner is asked."""
    others_tried: int
    """Subtitles that were fetched for it and fitted no better than the one in `download`."""
    download: DownloadItem | None
