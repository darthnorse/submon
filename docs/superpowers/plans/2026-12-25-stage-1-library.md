# Stage 1 Read-Only Library Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A running app that shows every video in the owner's media server libraries, lists its tracks and subtitles, and shows which wanted languages are missing, without changing any media or subtitle file.

**Architecture:** One Python process serves the API and the built web pages, and runs a background worker. The worker lists the folders, asks the media server which movie or episode each file is, then reads tracks, then recognizes subtitle languages. The disk decides what exists; the server decides what it is. Pending work is found by querying the inventory, so a restart simply continues. A pure profile evaluator fills a `coverage` table that every screen reads.

**Tech Stack:** Python 3.14, FastAPI, SQLAlchemy, Alembic, SQLite, Plex, Jellyfin and Emby over HTTP, FFprobe, Lingua; React, TypeScript, Vite, TanStack Query, React Router, Biome, Vitest, Playwright; Docker.

**Spec:** `docs/stage-1-outline.md`, with `docs/02-PROFILES.md` (evaluation), `docs/03-ARCHITECTURE.md` (inventory, API), `docs/04-UX.md`, `docs/05-DELIVERY-PLAN.md` (stage 1 gate) and `docs/mockups/clickable/` (screens).

## Global Constraints

- Work on branch `stage-1`, which already contains the mockups. Do not push without asking: the repository is public.
- No write, rename or delete inside a library folder. Nothing under `api/`, `library/` or `worker/` imports `submon.files`.
- No outbound network request at run time, except to the media server the owner entered, and to plex.tv while the owner signs in to Plex. No Sonarr or Radarr needed. No connection to the owner's real library or media server until Task 17 and the owner's explicit approval.
- Unknown is stored as null with a reason, never as "no". Times are stored in UTC.
- The database lives on local storage in WAL mode with foreign keys on. All schema changes go through Alembic.
- External processes go through `submon.process.run_tool`: argument lists, always a timeout.
- Any language works everywhere. English, Spanish and Swedish are the owner's profile, never a special case in code or screens.
- Names SubMon suggests or writes must be read correctly by Plex, Jellyfin and Emby: `<video>.<language>[.forced|.sdh].<format>`, with the ISO 639-1 code (`sv` is Swedish; `se` is Northern Sami) or a region tag such as `es-419`. Confirmed on the owner's test servers before stage 2 writes anything.
- Text never decides a regional variant. Only a tag, a track title or a file name does.
- UI: Source Sans, square corners, divider lines, no floating cards, one meaning per color, light and dark from the same tokens. No control for a feature that does not exist yet. No explanatory sentence under a clear heading.
- Latest dependency versions, checked live and locked, except TypeScript `5.x`: openapi-typescript does not accept newer ones. No GPL Python or npm dependency.
- Comments only for what code cannot say. No TODOs, no commented-out code, no issue numbers.
- `/multi-review --codex` at each checkpoint; fix all but nitpicks before the next task.
- The media server is only read: GET requests, never a change. The one exception is signing in to Jellyfin or Emby with a user name and password, a POST that creates a sign-in for SubMon. Its token never appears in an address, log, error or API answer.
- Stored credentials are encrypted, with a key kept outside the database and its backups. Only the bare minimum is stored: a server's token, never a password, a user name or anything else about the account. For a Plex server the owner has, Plex gives out a token that also opens plex.tv; no lasting narrower one exists.
- The owner's test media servers may be read during development, with credentials from `backend/.env`. Automated tests never use them, and their names, addresses and contents are not committed or reported.
- Tests use generated files and a fake media server only. Report results on generated files as such.

## Decisions

These answer the outline's open questions. The first six change what the outline or the mockups say.

| # | Decision | Why |
| --- | --- | --- |
| 1 | **No `job` table yet.** Files carry their own "tracks read" and "language checked" version; pending work is a query | Restart-safe with fewer parts. The general queue arrives in stage 2, where downloads need it |
| 2 | **Added tables:** `media_server`, `title_key`, `track_facts`, `profile_assignment`, `event`, `coverage_day`, `setting`, `account`, `session` | The server connection, stable titles, fast previews, history, sign-in |
| 3 | **Confidence settings wait for stage 2.** Stage 1 uses the measured default | Changing the language limit means checking every file again, and the other two settings have nothing to act on |
| 4 | **Coverage history records from day one**; the chart appears after two days of data | Past days cannot be reconstructed later |
| 5 | **The running-time lanes use separate text subtitles only.** An embedded track says "Inside the video" | Reading embedded cues means reading the whole video |
| 6 | **One new page, "To review"**, reached from "Needs a look": unknown languages, names that disagree, unmatched subtitles, suggested names, videos the media server does not know | The mockups have no place for these |
| 7 | **A media server is required** (Plex, Jellyfin or Emby). It supplies titles, years, ids, seasons, episode names, artwork and descriptions. SubMon never works these out from file names. A wrong title is corrected on the server | Owner's choice, 2026-12-25. Replaces the rule that SubMon works with nothing else connected |
| 8 | **Folders come from the server's libraries.** SubMon suggests where each one is mounted and the owner confirms it, seeing how many of 40 sample videos were found there. Every scan checks 40 known files again; fewer than half present means "unavailable" | Needs no marker file and no disk numbers, and notices when only the cache drive of a share is mounted |
| 9 | **Language detection runs in separate processes** | Measured: four threads are no faster than one |
| 10 | **Time budget** for 60,000 generated files: every title visible within 5 min, tracks read within 30 min, unchanged rescan within 2 min without probing; 50,000 subtitles within 60 min with four workers | Titles show up early because listing does not wait for probing. Disks in a real NAS may be slower; Task 17 measures that |
| 11 | **A version is a file.** Coverage counts videos. An episode or movie with several files takes its worst status: missing, unknown, present, not needed | Matches 02-PROFILES: all versions must satisfy the profile |
| 12 | **A rule covers one language** with ordered variants. Cross-language alternatives and file-format limits are not offered | The approved mockup works this way |
| 13 | **Progress by polling** every 2 s while work runs | Simpler than SSE; allowed by 03-ARCHITECTURE |
| 14 | **One media server at a time, stored as one of a list.** Each root names its server, and API and settings use `/servers`. Adding a second is refused with 409 `one_server`; switching replaces the connection. Several servers come in stage 2, together with telling them about new subtitles | Owner's choice, 2026-12-25. The files are the same for every server, and two servers that disagree about a title would reopen the matching rules now |
| 15 | **A picked profile is stored on the files, not on the title** | Titles merge, split and change ids with the media server; files do not. Three rounds of rules for moving a title's pick along kept leaving gaps |
| 14 | **A show page is a list of seasons and episodes**, not squares: number, name, audio and subtitles per episode. The squares stay on the Coverage page | Owner's choice, 2026-12-25, with Bazarr's show page as the reference |
| 15 | **The server can be away.** Everything already known keeps working. New videos wait as "not identified yet". A title the server drops stays while its file is on disk | A server restart or an emptied trash must not empty SubMon |
| 16 | **A profile can be picked for many titles at once**, in the Library and in stage 1 rather than stage 5. Rules by genre, tag or audio stay in stage 5 | Owner's request, 2026-12-27, after using every page |

## Review Focus

- Subtitle named `Film.hi.srt` is Hindi, `Film.en.hi.srt` is English for the hearing impaired. (Task 3)
- A file name that is not valid UTF-8 is listed and probed, and does not stop the scan or break the JSON. (Task 4)
- Searching "amelie" finds "Amélie", and "%" is searched as a plain character. (Task 11)
- The server names a folder `/data/movies` or `D:\Movies` that SubMon sees as `/media/movies`: files still match. (Task 5)
- A file still being copied during a scan is not stuck as "could not be read": it is tried again once its size or time changes. (Task 7)

## Files

```
backend/src/submon/
  config.py               environment: SUBMON_CONFIG (/config), SUBMON_PORT (8383), SUBMON_WEB
  cli.py                  submon serve | backup | reset-password
  db/{engine,models,migrate}.py, db/migrations/
  names/{tags,subtitle,fold}.py       pure parsing, no file access
  servers/{base,http,plex,jellyfin}.py
  library/{folders,roots,walk,scan,sidecars,identity,catalog,artwork,tracks,languages,review,titles}.py
  profiles/{model,evaluate,coverage,assign}.py
  worker/{supervisor,schedule,checkers}.py
  api/{app,auth,schemas,errors}.py, api/routes/{roots,scans,titles,profiles,overview,activity,review,settings,server}.py
  language.py             modified: sampling, DETECTOR_VERSION
backend/tests/gen/library.py          synthetic library trees
backend/tests/fake_media_server.py    local HTTP server speaking all three
frontend/src/{main,api,shell}.tsx, styles.css, components/, pages/
frontend/e2e/
Dockerfile, compose.yaml, docs/install.md
spike/bench_library.py, spike/bench_language.py (modified)
```

Backend commands run from `backend/`: `uv run pytest`, `uv run ruff check . ../spike`, `uv run ruff format --check . ../spike`, `uv run mypy`. Frontend commands run from `frontend/`: `npm run check` (Biome and `tsc`), `npm test`, `npm run build`, `npm run e2e`. Everything that exists must pass before each commit. "Run; expect failure" below means the new tests fail because the code is missing.

---

### Task 1: Database, migrations and backup

**Files:** `config.py`, `cli.py`, `db/`, `tests/test_db.py`; modify `pyproject.toml` (add fastapi, uvicorn, sqlalchemy, alembic; script `submon = "submon.cli:main"`)

**Interfaces produced:**
```python
# config.py
@dataclass(frozen=True)
class Config: folder: Path; port: int; web: Path | None      # .database -> folder / "submon.db"; .backups -> folder / "backups"
def load_config() -> Config
# db/engine.py
def open_database(path: Path) -> sessionmaker[Session]          # WAL, foreign_keys on, busy_timeout 30 s, synchronous NORMAL
# db/migrate.py
class MigrationFailed(Exception)                                # message names the backup file
def migrate(config: Config) -> None
def backup(database: Path, folder: Path, *, keep: int = 5) -> Path   # sqlite3 backup API
```

Tables, all with integer primary keys. Paths are stored as text with `surrogateescape` bytes kept in a `BLOB` column `raw_path`, and a readable `path` for display.

| Table | Columns beyond the outline |
| --- | --- |
| `root` | `health` (`ok`, `unavailable`, `unrecognized`, `empty`), `health_detail` |
| `media_title` | `kind` (`movie`, `series`), `search_name`, `sort_name`, `imdb_id`, `tmdb_id`, `tvdb_id`, `identified_by` (`folder`, `file`, `guess`, `owner`), `needs_review`, `opened_at` |
| `title_key` | `kind`, `key`, `title_id`; unique `kind` + `key` |
| `episode` | unique `title_id` + `season` + `number` |
| `media_file` | `version`, `version_changed_at`, `size`, `mtime_ns`, `duration`, `tracks_version`, `probe_state` (`pending`, `ok`, `partial`, `failed`), `probe_message`, `last_seen_scan`, `missing_since`, `identified_by`, `pinned_profile_id`, `profile_id` (effective), `profile_source`, `facts_id`, `coverage_stale` |
| `media_file_title` | `episode_id` null when the episode is not known; two partial unique indexes, with and without an episode |
| `track` | `kind` (`audio`, `subtitle`), `codec`, `tag`, `title`, `language`, `form` (`full`, `sdh`, `forced`), `is_default`, `is_text` |
| `subtitle_file` | `version`, `name_language`, `form`, `match` (`exact`, `possible`, `none`), `missing_since`, `check_state` (`pending`, `done`, `not_text`), `language`, `language_from` (`name`, `text`, `both`), `needs_review`, `review_reason` |
| `language_result` | for `subtitle_file` + `version` + `detector_version`, unique |
| `track_facts` | `key` unique, `facts` JSON |
| `profile` | `version`, `is_default`, `count_text`, `count_picture`, `hearing_impaired` (`accept`, `require`, `reject`) |
| `profile_rule` | `position`, `language`, `choices` JSON, `required`, `unless_audio`; unique `profile_id` + `language` |
| `profile_assignment` | `root_id`, `folder`, `profile_id`; unique `root_id` + `folder` |
| `coverage` | `media_file_id`, `rule_id`, `language`, `kind`, `profile_id`, `required`, `status`, `reason`; index `language, kind, profile_id, status` |
| `coverage_day` | `day`, `kind`, `profile_id`, `language`, counts per status; unique together |
| `scan` | `state` (`queued`, `running`, `done`, `stopped`, `failed`, `needs_confirmation`), `last_folder`, `files_seen`, `added`, `changed`, `missing`, `unreadable` JSON, `vanished` JSON, `links_skipped` |
| `event` | `at`, `kind`, `actor`, `reason`, `title_id`, `episode_id`, `media_file_id`, `detail` JSON; index on `at` |
| `setting`, `account`, `session` | name + JSON value; password hash; token hash + expiry |

- [ ] **Step 1: Write failing tests:**
  - `test_migrate_creates_schema_matching_models`: Alembic `compare_metadata` returns no difference.
  - `test_pragmas`: `journal_mode` is `wal`, `foreign_keys` is 1; inserting a `track` for a missing file raises `IntegrityError`.
  - `test_backup_before_migration`: a database one revision behind gives exactly one new backup that opens and holds the old rows; an up-to-date one gives none; a sixth backup removes the oldest.
  - `test_failed_migration_restores`: a migration patched to raise gives `MigrationFailed`, and the database equals the backup.
  - `test_database_newer_than_program`: an unknown revision raises `MigrationFailed` and changes nothing.
- [ ] **Step 2:** Run; expect failure. Implement. The migration folder ships in the wheel.
- [ ] **Step 3:** Run; expect pass. Commit "Add the database and migrations".

CI upgrades an empty database here. A filled database from the previous release is added with the first release after this one, since none exists yet.

### Task 2: Reading Plex, Jellyfin and Emby

**Files:** `servers/{base,http,plex,jellyfin}.py`, `tests/fake_media_server.py`, `tests/test_servers.py`; modify `db/models.py`, migration 0001 and `pyproject.toml`

**Interfaces produced:**
```python
# base.py
@dataclass(frozen=True)
class Library: id: str; name: str; kind: Literal["movie", "series"]; folders: tuple[str, ...]
@dataclass(frozen=True)
class Title: ref: str; kind: Literal["movie", "series"]; name: str; year: int | None; ids: Mapping[str, str]; summary: str | None; poster: str | None; background: str | None; version: str     # ids: "imdb", "tmdb", "tvdb"
@dataclass(frozen=True)
class Entry: file: str; title_ref: str; season: int | None; episode: int | None; episode_name: str | None
class ServerError(Exception)                  # code: "unreachable", "refused", "wrong_server", "bad_answer", "busy"; never contains the token
class MediaServer(Protocol):
    def check(self) -> ServerInfo             # name and the server's own id
    def libraries(self) -> list[Library]      # movie and show libraries only
    def titles(self, library: Library) -> Iterator[Title]
    def entries(self, library: Library) -> Iterator[Entry]      # one per file and movie or episode
    def image(self, ref: str, *, width: int) -> bytes
def connect(kind: Literal["plex", "jellyfin", "emby"], address: str, token: str) -> MediaServer
```

Schema changes, made in migration 0001 because it is unreleased:
- New `media_server`: `kind`, `address`, `token`, `name`, `server_id`, `last_read`, `problem`. The database file is readable by its owner only.
- `root`: add `library_id`, `server_folder`. `media_title`: drop `identified_by` and `needs_review`; add `summary`, `poster_file`, `background_file`, `artwork_version`. `media_file`: drop `identified_by`; add `identity` (`pending`, `known`, `unknown`).
- Remove the direct guessit dependency.
- `event`: add `actor` and `reason` (in Task 4, migration 0001).

Rules the tests pin:
- Lists are read in pages. A list that ends early, or changes while being read, raises instead of looking complete.
- Redirects are followed only by the question that carries no token, at most three, and never from https to http; the token goes only to the address that answers in the end. Answers have a time and size limit. Images must be JPEG, PNG or WebP by content and at most 10 MB.
- Text from the server is plain text; markup is not interpreted.

- [ ] **Step 1:** Read the owner's own project StreamMon (Go, `/root/streammon/internal/media/{plex,embybase,jellyfin,emby}` and `internal/httputil`) for addresses, parameters, sign-in headers, version differences and response shapes. The owner offered it for this. Write SubMon's code new in Python. It does not read file paths, and it takes a short page for the end of a list, which is not enough here. Do not open its database, `data/` or environment files, and do not copy names from its test data.
- [ ] **Step 2:** Check the current API documentation of all three for libraries, file paths, ids, paging, sign-in headers and image sizes. Note the sources and every difference between Jellyfin and Emby in the report. Never contact a real server.
- [ ] **Step 3: Write failing tests** for each kind: libraries with two folders; a movie with two files; an episode with two files; one file holding two episodes; specials; an episode without a number; a title without year or ids; a wrong token; an address that is another kind of server or a plain web page; a server that stops halfway through a page; an HTML page sent as an image; an address with a path or a trailing slash; the token absent from logs, errors and `repr`.
- [ ] **Step 4:** Run; expect failure. Implement with `requests`. **Step 5:** Run; expect pass. Commit "Read libraries from Plex, Jellyfin and Emby".

### Task 3: Language tags and subtitle names

**Files:** `names/tags.py`, `names/subtitle.py`, `tests/test_names_subtitle.py`

**Interfaces produced:**
```python
# names/tags.py
def normalize(tag: str) -> str | None                # "spa" -> "es", "ger" -> "de", "no"/"nor" -> "nb", "es-MX" -> "es-419", "und" -> None
def region_from_title(language: str, title: str | None) -> str     # "es" + "Latin American" -> "es-419"; "Castellano" -> "es-ES"
def form_of(title: str | None, *, forced: bool, hearing_impaired: bool) -> Literal["full", "sdh", "forced"]
def display_name(tag: str) -> str                    # "es" -> "Spanish, region unknown"; "es-419" -> "Latin American Spanish"
# names/subtitle.py
@dataclass(frozen=True)
class SubtitleName: match: Literal["exact", "possible", "none"]; videos: tuple[str, ...]; language: str | None; form: str; unread: tuple[str, ...]
def parse_subtitle(name: str, videos: Sequence[str]) -> SubtitleName      # videos in the same folder
def suggest_name(video: str, language: str, form: str, extension: str) -> str
```

Variants are one table, not code for Spanish: `es` (`es-ES`, `es-419`), `pt` (`pt-PT`, `pt-BR`), `fr` (`fr-FR`, `fr-CA`), `zh` (`zh-Hans`, `zh-Hant`), each with the words that name it in tags, titles and file names, such as "Brazilian", "Canadien", "Simplified", `chs` and `cht`. `known_languages() -> list[str]` lists every language SubMon can name.

Only the part after the longest matching video stem is read, so words in a title are never taken as languages. The stem must be followed by `.`, `-`, `_` or a space. One video in the folder with a subtitle that does not match it is `possible`: shown for review, not counted. Matching ignores upper and lower case.

- [ ] **Step 1: Write failing tests**, tables for:
  - languages: `.en`, `.eng`, `.English`, `.sv`, `.swe`, `.es`, `.es-419`, `.es_419`, `.es-ES`, `.spa.forced`, `.pt-BR`, `.pob`, `.nob`, `.zh-TW`, `.chs`, `.fr-CA`, `.ja`, `.ar`, `.sr-Latn`; `.srt` alone gives `None`; `.xx` gives `None` with `unread == ("xx",)`.
  - forms: `.en.sdh`, `.en.cc` and `.en.hi` are `sdh`; `.hi` is Hindi, `full`; `.en.forced` is `forced`; track title "Signs & Songs" is `forced`.
  - matching: `The English Patient.srt` beside its video has no language; with `Alien.mkv` and `Alien 3.mkv`, `Alien 3.en.srt` belongs to `Alien 3.mkv`; `Die.Hard.DVDRip.srt` beside one other video is `possible`, beside two is `none`.
  - `suggest_name("Die Hard (1988)", "es", "forced", ".srt") == "Die Hard (1988).es.forced.srt"`.
- [ ] **Step 2:** Run; expect failure. Implement with babelfish for code tables. **Step 3:** Run; expect pass. Commit "Read languages from tags and subtitle names".

### Task 4: Roots and scanning

**Files:** `library/{folders,roots,walk,scan,sidecars}.py`, `tests/gen/library.py`, `tests/test_scan.py`, `tests/test_roots.py`

**Interfaces produced:**
```python
# gen/library.py
def make_library(folder: Path, spec: Mapping[str, bytes | MediaSpec]) -> Path
def die_hard(folder: Path) -> Path     # movie with embedded English and es-419 PGS tracks and an external Swedish .srt
# folders.py
def to_relative(server_folder: str, file: str) -> PurePosixPath | None      # also Windows paths; None when the file is elsewhere
def suggest_folder(server_folder: str, files: Sequence[str], media: Path) -> Path | None     # the same path, else a folder below `media` that holds the files
# roots.py
@dataclass(frozen=True)
class RootCheck: ok: bool; problem: str | None; sampled: int; found: int; examples: tuple[str, ...]; writable: bool
def check_new_root(path: Path, existing: Sequence[Path], server_folder: str, files: Sequence[str]) -> RootCheck    # refused below half found
def check_health(db: Session, root: Root) -> Health          # decision 8
# walk.py
@dataclass(frozen=True)
class Found: name: str; size: int; mtime_ns: int; kind: Literal["video", "subtitle"]
@dataclass(frozen=True)
class Folder: path: PurePosixPath; files: tuple[Found, ...]; links: int; error: str | None
def walk(root: Path, exclusions: Sequence[str], *, after: PurePosixPath | None = None) -> Iterator[Folder]
# scan.py
def run_scan(sessions: sessionmaker[Session], scan_id: int, *, stop: Callable[[], bool], accept_changes: bool = False) -> None
```

Rules the tests pin:
- Videos: `.mkv .mp4 .m4v .avi .mov .ts .m2ts .webm .wmv .mpg .mpeg .flv .ogm`. Subtitles: the extensions in `files/service.py`, repeated here because of the import rule. An `.idx` and `.sub` pair is one picture subtitle.
- `suggest_folder` looks below `SUBMON_MEDIA` (default `/media`), at most three levels deep.
- Skipped anywhere: names starting with `.` (so `.submon-*` too), `@eaDir`, `#recycle`, `$RECYCLE.BIN`, `lost+found`, `*.part`, `*.partial`, `*.!qB`, and the owner's exclusion patterns. Skipped below the first level of a root: `Extras`, `Featurettes`, `Trailers`, `Behind The Scenes`, `Deleted Scenes`, `Interviews`, `Scenes`, `Shorts`, `Other`, `Sample`, and files ending in `-trailer` or `-sample`.
- Links are not followed; their number is stored on the scan.
- `Subs` or `Subtitles` beside a single video belongs to that video.
- Folders are visited in sorted order, one transaction per folder, and `last_folder` is saved in the same transaction.
- A new video gets `identity` `pending`; the scan itself never decides what it is.
- A changed size or time raises `version`, sets `probe_state` to `pending` and leaves old tracks out of coverage.
- After a complete walk, unseen files get `missing_since`, except below unreadable folders. Nothing is marked and the scan ends `needs_confirmation` when the unseen files are more than 200, or more than 20 and over 10%, or more than 3 and over 20%.
- Events carry a reason and who started them. They are recorded for videos and subtitles added, replaced, gone and back, but not during a root's first scan.

- [ ] **Step 1: Write failing tests:**
  - Roots: `test_refuses_missing_file_nested_and_duplicate_roots` (also through a link and a second path to the same folder); `test_confirmation_counts_sample_videos`; `test_suggest_folder` for the same path, another mount path, a Windows path, two equally good folders (none suggested) and no match.
  - Health: root missing, unreadable, empty, and holding another library's files: health is set, no file is marked, the scan ends `failed`. `test_half_the_share_missing`: with 100 known files of which 70 vanish, nothing is marked.
  - `test_die_hard`: one video and one subtitle, waiting to be identified.
  - `test_unchanged_rescan`: no version raised, no event, nothing pending.
  - `test_replaced_video`, `test_replaced_same_size_new_time`, `test_deleted_subtitle_disappears_after_complete_scan_only`, `test_returning_file_keeps_its_row`, `test_renamed_file`.
  - `test_stop_and_continue`: stop after each folder in turn, then continue; the result equals one uninterrupted scan and no folder is read twice.
  - `test_process_killed_midway`: a child process killed with `SIGKILL`, then a new run; same result.
  - `test_unreadable_folder_keeps_its_files`, `test_sharp_drop_waits_for_confirmation`, and confirming then marks them.
  - `test_link_loop_and_link_out_of_root`, `test_extras_series_and_extras_folder`, `test_name_not_utf8`, `test_name_with_newline_and_quotes`.
  - `test_scan_writes_nothing`: `snapshot` of every file and the listing of every folder are equal before and after, and a scan of a tree without write permission succeeds.
  - `test_no_file_changing_code_is_loaded`: importing `submon.library`, `submon.worker` and `submon.api` in a new process does not load `submon.files`.
- [ ] **Step 2:** Run; expect failure. Implement with `os.scandir` on bytes paths.
- [ ] **Step 3:** Run; expect pass. Commit "Scan libraries without changing them".

### Task 5: Titles, episodes and artwork from the server

**Files:** `library/{identity,catalog,artwork}.py`, `names/fold.py`, `tests/test_catalog.py`

**Interfaces produced:**
```python
# names/fold.py
def fold(text: str) -> str                    # casefold, strip accents and punctuation, collapse spaces; for searching
# catalog.py
def read_catalog(sessions: sessionmaker[Session], server: MediaServer, *, stop: Callable[[], bool]) -> CatalogResult      # counts: known, unknown, not_on_disk
# artwork.py
def refresh_artwork(sessions: sessionmaker[Session], server: MediaServer, folder: Path, *, stop: Callable[[], bool]) -> int      # images kept in /config/artwork
```

Rules the tests pin:
- A file is matched by its path below the library folder: exact first, then with Unicode forms made equal. Never by a similar name.
- `title_key` holds the server's own references; the ids are columns of `media_title`. A film in two libraries, or on a newly connected server, is one title when an id is shared. Two different ids of one kind are two titles.
- A library is applied only after it was read completely. An error halfway leaves everything as it was.
- A file the server does not list becomes `unknown`, but one that already has a title keeps it. Only when the title turns out to be another film, with an id of the same kind that differs and none shared, does an unlisted file become `unknown`. A file the server moved to another title or episode follows it.
- History and coverage stay with a title when its name, year or artwork changes. A picked profile stays with its files; a file without one takes the title's when it joins it.
- Files the server lists but the disk does not have are counted, never added.
- Artwork is fetched only when its version changed. One bad image does not stop the rest.

- [ ] **Step 1: Write failing tests:** every rule above for Plex and Jellyfin; `test_die_hard` as a movie with its year, ids and artwork, without Sonarr or Radarr; a mount path that differs from the server's; a file name that is not UTF-8 stays `unknown`; one file with two episodes; a rename on the server; the server off, then back; a title removed on the server while its file stays; an id corrected on the server; a second server replacing the first; 50,000 entries applied within 60 s.
- [ ] **Step 2:** Run; expect failure. Implement. **Step 3:** Run; expect pass. Commit "Identify videos through the media server".
- [ ] **Step 4: Checkpoint 1.** `/multi-review --codex` over Tasks 1 to 5; fix and commit.

### Task 6: Sampled language detection

**Files:** `language.py`, `tests/test_language.py`, `spike/bench_language.py`, `spike/results/language.json`

**Interfaces produced:** `DETECTOR_VERSION: int = 2`; `SAMPLE_CHARS = 12_000`; `detect_language(content, thresholds=None, *, sample=True) -> LanguageResult`, unchanged for shorter files.

Longer files are reduced to 20 evenly spaced runs of consecutive cues of about 600 characters, always including the first and last run. Whole cues are kept so that the check for two languages within a cue still works.

- [ ] **Step 1:** Add benchmark cases of 1,200 sentences: one language; a second language filling one block of 15%, 25% and 50% of the file, placed at the start, middle and end; and every existing two-language layout at that length. Also measure one language at a time for 30 common subtitle languages, including Arabic, Chinese, Czech, Slovak, Croatian, Serbian, Dutch, Finnish, Greek, Hebrew, Hindi, Indonesian, Japanese, Korean, Polish, Romanian, Russian, Thai, Turkish, Ukrainian and Vietnamese, where the corpus has enough sentences. Chinese and Japanese say more in fewer characters, so set the shortest accepted text per writing system if the results call for it. Run with `sample=False` and with `sample=True`; save both.
- [ ] **Step 2: Write failing tests:** `test_sample_covers_start_middle_and_end`; `test_block_of_second_language_is_mixed` at 25% in each position; `test_long_file_reads_at_most_sample_chars` counting characters passed to `_rank`.
- [ ] **Step 3:** Implement. **Gate:** no wrong label in any single-language or two-language case, except within a group of close languages (below), and no block case that `sample=False` finds and `sample=True` misses at 25% or more. If it fails, double `SAMPLE_CHARS` and repeat up to 48,000; then keep `sample=False` as the default. Never loosen the gate.
  Close languages found by the measurement, such as Croatian, Serbian and Bosnian or Indonesian and Malay, go into `CLOSE_LANGUAGES: tuple[frozenset[str], ...]`. Text alone never chooses within a group: it gives unknown with reason `close_languages`. Danish, Norwegian and Swedish are not such a group; stage 0 told them apart without error.
- [ ] **Step 4:** Record the seconds per film-length file. Commit "Detect language from a sample of long files".

### Task 7: Background worker, tracks and languages

**Files:** `library/{tracks,languages}.py`, `worker/{supervisor,schedule}.py`, `tests/test_worker.py`, `tests/test_tracks.py`

**Interfaces produced:**
```python
# library/tracks.py
def pending_probes(db: Session, limit: int) -> list[ProbeTask]          # opened titles first, then newest files
def read_tracks(info: MediaInfo) -> Reading
def save_probe(db: Session, task: ProbeTask, outcome: Reading | MediaError) -> None
# library/languages.py
@dataclass(frozen=True)
class Resolved: language: str | None; source: LanguageFrom | None; needs_review: bool; reason: str | None
def resolve_language(name: str | None, detected: LanguageResult | None) -> Resolved
def pending_checks(db: Session, limit: int) -> list[CheckTask]
def save_check(db: Session, task: CheckTask, result: LanguageResult) -> None
# worker/supervisor.py
class Worker:                             # after each scan: read_catalog, then refresh_artwork; again every 10 minutes while files wait or a recent one is unknown
    def __init__(self, sessions: sessionmaker[Session], config: Config) -> None: ...
    def start(self) -> None: ...
    def stop(self, timeout: float = 20) -> None: ...
    def wake(self) -> None: ...
    def progress(self) -> Progress        # scans running, videos waiting for the server, probes and checks left, evaluation pending
```

Settings read by the worker: `probe_workers` (default 4, 1 to 16), `language_workers` (default 4, 1 to 8), `schedule` (`nightly` at 04:00 local time, `six_hours`, `manual`), `paused`. One supervisor thread writes results in batches; probes run in threads because FFprobe is its own process; checks run in a process pool.

`resolve_language`:

| Name says | Text says | Result |
| --- | --- | --- |
| es-419 | es | es-419, `both` |
| nothing | sv | sv, `text` |
| es | en | unknown, review, `name_disagrees` |
| en | mixed | unknown, review, `mixed` |
| hr | `close_languages`, with hr in that group | hr, `name` |
| sv | too short, or low confidence | sv, `name` |
| nothing | too short | unknown, `too_short` |
| nothing | mixed, low confidence, or cannot be read | unknown, review, with that reason |
| en | a text format that cannot be read | unknown, review, `unreadable` |
| en | picture format, not checked | en, `name` |
| gl, a language the detector does not know | anything it can read | gl, `name` |

- [ ] **Step 1: Write failing tests:**
  - the table above; saved tracks for `die_hard` match its specification, including title-based region, form and `is_text`.
  - `test_partial_probe_is_shown`: a truncated video is `partial` with its message; `test_failed_probe_is_not_repeated_until_changed_or_retried`, then changing the file's time and rescanning reads it again.
  - `test_file_replaced_during_probe`: the result for the old version is dropped.
  - `test_missing_file_is_not_probed`; `test_opened_title_goes_first`; `test_new_detector_version_checks_again`.
  - `test_restart_continues`: kill the process with work half done; a new worker finishes without repeating finished files, and a `running` scan continues.
  - `test_stop_is_prompt`: `stop()` returns within its timeout during a slow probe and leaves no child process.
  - `test_crashing_check_process`: a check that kills its process is recorded as `unreadable`; the others finish.
  - `test_server_away`: scans, probes and checks finish without the server, and waiting videos are identified when it returns.
  - `test_schedule` with a fixed clock, across a daylight-saving change, and never two scans of one root at once.
- [ ] **Step 2:** Run; expect failure. Implement. **Step 3:** Run; expect pass. Commit "Read tracks and languages in the background".

### Task 8: Profile evaluator

**Files:** `profiles/{model,evaluate}.py`, `tests/test_evaluate.py`

**Interfaces produced:**
```python
# model.py
@dataclass(frozen=True)
class Rule: language: str; choices: tuple[str, ...]; required: bool = True; unless_audio: bool = False
@dataclass(frozen=True)
class Policy: rules: tuple[Rule, ...]; count_text: bool = True; count_picture: bool = True; hearing_impaired: Literal["accept", "require", "reject"] = "accept"
@dataclass(frozen=True, order=True)
class Sub: language: str | None; form: str; is_text: bool | None; external: bool; reason: str | None = None
@dataclass(frozen=True)
class Facts: read: bool; audio: tuple[str | None, ...]; subs: tuple[Sub, ...]      # sorted and without duplicates; .key() is stable
class Status(StrEnum): EMBEDDED; EXTERNAL; BOTH; MISSING; UNKNOWN; NOT_NEEDED
@dataclass(frozen=True)
class Outcome: status: Status; reason: str; choice: str | None
# evaluate.py
def evaluate(facts: Facts, policy: Policy) -> tuple[Outcome, ...]     # one per rule, pure
```

Meaning: forced subtitles never count as full. `es` counts only when `es` is among the choices. The first choice that is present wins. A full subtitle whose language is unknown makes an otherwise missing language `UNKNOWN`, except when it is `too_short`. `unless_audio` looks at every audio track except those titled "Commentary"; an untagged audio track with no other match gives `UNKNOWN`. Optional rules are evaluated but left out of percentages.

- [ ] **Step 1: Write failing tests**, one table with every case in 02-PROFILES "Cases", plus:
  - `es` only, choices `es-419`: `MISSING`, reason `region_unknown`; `es-ES` only, choices `es-419, es-ES`: present, choice `es-ES`.
  - no subtitles: `MISSING`, `none`; only forced: `MISSING`, `forced_only`; not read yet: `UNKNOWN`, `not_read`; failed read with an external English file: English `EXTERNAL`, the rest `UNKNOWN`.
  - SDH with `accept`, `require` and `reject`; picture track with `count_picture=False`: `MISSING`, `picture_only`.
  - one unknown external subtitle: missing languages become `UNKNOWN`, present ones do not change.
  - a property test over 2,000 seeded random facts: order of tracks never matters, and adding a subtitle never turns present into missing.
- [ ] **Step 2:** Run; expect failure. Implement. **Step 3:** Run; expect pass. Commit "Evaluate language profiles".

### Task 9: Assignment, coverage and history

**Files:** `profiles/{assign,coverage}.py`, `tests/test_coverage.py`

**Interfaces produced:**
```python
# assign.py
def effective_profile(db: Session, file: MediaFile) -> tuple[int | None, Literal["title", "folder", "default"] | None]
# coverage.py
def refresh(db: Session, *, limit: int = 2000) -> int          # handles coverage_stale files, returns how many are left
def mark_stale(db: Session, *, profile_id: int | None = None, title_id: int | None = None, root_id: int | None = None) -> None
def preview(db: Session, profile_id: int, policy: Policy) -> Impact    # counts per language and status, now and after
def record_day(db: Session, today: date) -> bool               # replaces the same day; False, changing nothing, while a root is not ok or a file is stale
```

A profile the owner picked wins, then the longest matching folder, then the default. Picking a profile for a title stores it on all its files, present and missing (`media_file.pinned_profile_id`), so a changed match on the media server cannot move or lose it. A file that newly joins a title takes what most of the title's other files have. A title shows one pick when its present files agree, otherwise that they differ. Files with equal facts share a `track_facts` row, so preview evaluates each distinct combination once and multiplies. The first start creates one default profile, "Default", with English required; the setup page replaces its languages.

- [ ] **Step 1: Write failing tests:**
  - precedence, including the folder `Kids` not matching `Kids Movies`; no default profile: no coverage rows, counted as unassigned.
  - `test_counts_equal_evaluator`: on 500 random files, `coverage` equals evaluating each file directly, before and after changing a profile, adding a subtitle, replacing a video and losing a file.
  - `test_missing_files_do_not_count`; `test_both_counts_once`; `test_preview_changes_nothing_and_matches_saving`.
  - `test_unavailable_root`: its files stay in the library but are left out of coverage.
  - `test_record_day_twice` keeps one row per combination.
- [ ] **Step 2:** Run; expect failure. Implement; the worker calls `refresh` after each batch and `record_day` when idle and once a day, and deletes events older than 365 days, except changes SubMon made to files, which arrive in stage 2 and are kept. **Step 3:** Run; expect pass. Commit "Calculate coverage from profiles".
- [ ] **Step 4: Checkpoint 2.** `/multi-review --codex` over Tasks 6 to 9; fix and commit.

### Task 10: API foundation and sign-in

**Files:** `api/{app,auth,errors,schemas}.py`, `cli.py`, `tests/test_auth.py`, `tests/api.py` (client helper)

**Interfaces produced:** `create_app(config: Config, *, worker: bool = True) -> FastAPI`; `ApiError(status: int, code: str, message: str, retryable: bool = False)`, sent as `{"error": {"code", "message", "retryable", "correlation_id"}}`; `GET /healthz`, `GET /readyz`; under `/api/v1`: `GET /session` (`setup`, `signed_out`, `signed_in`), `POST /setup`, `POST /login`, `POST /logout`.

One owner password of at least 10 characters, `hashlib.scrypt`. Sessions last 30 days; the cookie is HttpOnly, SameSite=Strict, and Secure on HTTPS; only its hash is stored. Changing requests need an `Origin` whose host equals `Host`. No CORS. Five wrong passwords delay further attempts from that address by 30 s. Built web files are served with a fallback to `index.html`, with `Content-Security-Policy: default-src 'self'` and `frame-ancestors 'none'`.

- [ ] **Step 1: Write failing tests:** every `/api/v1` route except the four above answers 401 without a session, by walking the app's routes; `/setup` works once, then 409; wrong and missing `Origin` give 403; the delay; `reset-password` ends all sessions; an unexpected exception gives a correlation id and no path or traceback; `/readyz` is 503 before migration finishes; `../` in a web path returns no file from outside the web folder.
- [ ] **Step 2:** Run; expect failure. Implement. **Step 3:** Run; expect pass. Commit "Serve the API behind a password".

### Task 11: Library and coverage API

**Files:** `library/{titles,review}.py`, `api/routes/{roots,scans,titles,overview,activity,review,settings,servers}.py`, `tests/test_api_library.py`, `tests/test_api_overview.py`

**Interfaces produced** (all under `/api/v1`; lists take `page`, 1-based, and return `{items, total, page, pages}`):

| Route | Notes |
| --- | --- |
| `GET`, `POST /servers`, `PUT`, `DELETE /servers/{id}`, `POST /servers/test`, `GET /servers/{id}/libraries` | `GET` gives a list; a second server gives 409 `one_server`. Libraries come with a suggested folder for each. `GET` says only that a token is stored. Another server asks for confirmation first |
| `POST /roots/check`, `GET`, `POST /roots`, `PATCH`, `DELETE /roots/{id}` | Delete forgets the inventory only. Adding queues a scan |
| `POST /roots/{id}/accept` | Confirms an unrecognized root or a sharp drop |
| `GET`, `POST /scans`, `POST /scans/{id}/stop` | A second scan of a busy root returns the running one |
| `GET /titles?kind&show&lang&profile&q&sort&page` | `show`: `all`, `missing`, `unknown`, `embedded`, `external`. 25 per page |
| `GET /titles/{id}`, `GET /titles/{id}/poster`, `GET /titles/{id}/background` | Description, files, tracks, subtitles, evidence, reasons; for a series, seasons with each episode's number, name, audio languages, status per wanted language and other subtitle languages found; sets `opened_at` |
| `PATCH /titles/{id}` | Pinned profile |
| `POST /files/{id}/retry` | Read again |
| `GET /titles/{id}/lanes` | Cue times from external text subtitles, at most 5 MB each |
| `GET /atlas?kind&lang&profile&gaps&page` | Series: 12 per page with one status per episode. Movies: by decade |
| `GET /overview?kind&profile`, `GET /coverage/history?kind&profile&days` | Counts per language, split by movies and series; attention list |
| `GET /activity?kind&title&q&from&to&page`, `GET /progress` | Events, newest first, each with time, title and episode, what happened and why, and who started it (`schedule`, `owner`, `server`); live counts |
| `GET /review?tab&page` | `language`, `disagree`, `unmatched`, `names`, `unknown_videos`. Suggested names carry `conflict` when the name is taken or suggested twice |
| `GET`, `PATCH /settings` | Worker counts, schedule, paused |

- [ ] **Step 1: Write failing tests:**
  - `test_die_hard_end_to_end`: connect the fake server and add its library through the API, run the worker until idle; `GET /titles/{id}` shows English embedded, Swedish external, Latin American Spanish as a picture track, and with the profile en, es-419 and da, Danish missing.
  - `test_drill_down_matches_overview`: for every language, kind, profile and status in a random library, the overview count equals the number of videos behind the linked list.
  - `test_percent_never_rounds_up_to_100`: 999 of 1,000 is 99; an empty scope is null.
  - search: "amelie" finds "Amélie"; "%" and "_" match themselves; a path fragment and `tt0095016` find the title.
  - `test_pages_are_stable` with equal sort names; page beyond the end returns the last page.
  - an unknown id is 404 and a bad filter is 422, both in the error format; no answer from any route contains the token.
  - `test_suggested_names_change_nothing`, with a conflict and with two subtitles wanting the same name.
  - `test_lanes_file_gone_or_replaced_by_link`: a clear error, and nothing outside the root is read.
- [ ] **Step 2:** Run; expect failure. Implement with counts from `coverage`, never by loading the library into memory.
- [ ] **Step 3:** Run; expect pass. Commit "Add the library and coverage API".

### Task 12: Profile API, and signing in to the server

**Files:** `api/routes/profiles.py`, `tests/test_api_profiles.py`; `servers/plex_account.py`, `servers/user_sign_in.py`, `api/routes/servers.py`, `tests/test_plex_account.py`, `tests/test_user_sign_in.py`

**Interfaces produced:** `GET`, `POST /profiles`; `PUT`, `DELETE /profiles/{id}`; `POST /profiles/{id}/preview` returning `Impact` and, for an optional `title_id`, the outcome per rule; `PUT /profiles/{id}/folders`. `PUT` carries `version`; a stale one gives 409 `profile_changed`.

- [ ] **Step 1: Write failing tests:** preview equals the result after saving; a stale version is refused; the default and an assigned profile cannot be deleted; duplicate languages, a choice of another language, and an empty choice list are 422; a folder outside its root is 422; saving marks only that profile's files stale.
- [ ] **Step 2:** Run; expect failure. Implement. **Step 3:** Run; expect pass. Commit "Edit profiles through the API".

Signing in to Plex replaces typing a token. Two ways, both from Plex's own sign-in service: a Plex window opened from SubMon, and a short code to type at plex.tv/link, for when a window cannot open.

```python
# servers/plex_account.py
@dataclass(frozen=True)
class SignIn: id: str; code: str; window: str | None; expires_at: datetime      # window: the address to open; None for a plex.tv/link code
@dataclass(frozen=True)
class PlexChoice: name: str; server_id: str; addresses: tuple[str, ...]; owned: bool
class PlexAccount:
    def start(self, *, link: bool) -> SignIn
    def finish(self, sign_in: SignIn) -> list[PlexChoice] | None                 # None while waiting
```

Routes: `POST /servers/plex/sign-in`, `GET /servers/plex/sign-in/{id}`, `POST /servers/plex/choose`. Rules the tests pin:
- SubMon keeps one random client id per installation and the token Plex lists for the chosen server, encrypted.
- No token reaches the browser. A sign-in belongs to the session that started it, works once and expires.
- Each address of the chosen server is tried, local ones first; the first that answers as that server is kept, and the owner can change it.
- plex.tv is contacted only during a sign-in. Entering an address and token by hand still works.

Jellyfin and Emby accept a user name and password instead of an API key:

```python
# servers/user_sign_in.py
def sign_in(kind: Literal["jellyfin", "emby"], address: str, username: str, password: str) -> str      # the token; ServerError "refused" when wrong
```

- `POST /servers/sign-in` stores the token it gets, never the password. The password appears in no log, error or answer.
- A user without administrator rights may not see file paths or every library. SubMon says so instead of connecting with an incomplete view.
- When the token is refused later, SubMon asks the owner to sign in again.

The tests cover both kinds: right, wrong and empty passwords, a user who is not an administrator, a disabled user, a server that is off, a token refused later.

- [ ] **Step 4:** Check Plex's current sign-in documentation, and read `/root/streammon/internal/auth/plex.go` as a reference. **Step 5: Write failing tests** against a fake plex.tv: both ways; waiting, refused and expired; no servers; a server that is offline; a server shared by someone else; another session asking for the sign-in; no token in any answer or log. **Step 6:** Run; expect failure. Implement. **Step 7:** Run; expect pass. Commit "Sign in to the media server".
- [ ] **Step 8: Checkpoint 3.** `/multi-review --codex` over Tasks 10 to 12; fix and commit.

### Task 13: Web app shell, setup and settings

**Files:** `frontend/` project, `src/{main,api,shell}.tsx`, `src/styles.css`, `src/api-types.ts` (generated), `src/components/{Mark,Legend,Pager,Select,Tabs,Dialog,Empty,Failure}.tsx`, `src/pages/{SignIn,Setup,Settings}.tsx`, `.github/workflows/ci.yml` (frontend job)

**Interfaces produced:**
```ts
type Status = "embedded" | "external" | "both" | "missing" | "unknown" | "not_needed"
function Mark(props: { status: Status; text?: string }): JSX.Element       // color, shape and text
function useFilters<T extends Record<string, string>>(defaults: T): [T, (changes: Partial<T>) => void]   // in the URL; a change resets page
const api: ReturnType<typeof createClient<paths>>                          // openapi-fetch; 401 leads to sign-in
```

`styles.css` starts from `docs/mockups/clickable/style.css` with the same tokens. The font and its licence move into `frontend/`. `npm run types` writes the types from the exported OpenAPI schema; CI fails when they are out of date.

Setup has four steps: password; media server: for Plex, "Sign in with Plex", a code for plex.tv/link, or address and token; for Jellyfin and Emby, address with user name and password, or address and API key; then a test; libraries, each with its suggested folder and how many sample videos were found there; wanted languages, from a searchable list of all languages with the ones already found in the library first. Settings has Media server (connect, test, sign in again, switch to another), Libraries, Reading (videos and subtitles at once, schedule) and Appearance. The mockup's Providers, Confidence and Connections sections are left out until they work.

- [ ] **Step 1: Write failing tests** (Vitest): `useFilters` round trip and page reset; the theme follows the device until chosen, then is remembered; an API error shows its message and a retry button; every `Mark` status has a distinct text and shape.
- [ ] **Step 2:** Implement; run; expect pass.
- [ ] **Step 3: Playwright** against the real backend with a generated library and the fake media server: finish setup, add a library, see scan progress; a wrong token, a server that is off and a folder that is not mounted are each explained; sign out and in. An axe check with no serious finding on each page, in light and dark.
- [ ] **Step 4:** Commit "Add the web app with setup and settings".

### Task 14: Library, title and review pages

**Files:** `src/pages/{Library,Title,Review}.tsx`, `src/components/{TitleTable,Inspector,Lanes,Seasons,LanguageTag}.tsx`, `frontend/e2e/library.spec.ts`

Follow the mockup's `library`, `titlePage` and `movieDetails`. The show page follows decision 14 instead of `seriesDetails`:

- Movie and show pages open with the poster, name, facts and description over the dimmed background picture. Text keeps a contrast of at least 4.5 to 1 on any picture in both themes. Without artwork the header is plain, with no placeholder picture.
- Show header: name, year, folder, number of videos, missing per language, audio, and the profile with its languages.
- One table with a heading row per season that opens and closes, newest season first, specials last. The heading row shows what the season lacks, or "Complete", also when closed. The newest season starts open; "Open all" and "Close all" are above the table. What is open survives reload.
- One row per episode, in order: number, name (blank when the server has none), audio, and the subtitle languages. Each wanted language is a `LanguageTag` with its short code, always in the profile's order: filled when present, in the embedded or external color; an empty outline in the missing color when missing; a dashed outline with "?" when unknown; left out when not needed. Other languages found follow as plain text. Each tag names its language and status on hover, on focus and for screen readers, and a legend sits above the table. A row opens to its files and tracks.
- On a phone, languages move under the name. Actions are left out until stage 2 has some.

Other differences from the mockup: no Find buttons; decision 5 for the lanes; a file section per version when there are several; a video the server does not know is listed under "To review" with its path, and told apart from one still waiting; a video that could not be read fully says so with "Read again".

- [ ] **Step 1: Write failing Playwright tests:**
  - `Die Hard`: found by search, its three tracks listed, "Danish" shown as missing.
  - filters, selection and page survive reload and the back button; arrow keys move the selected row; Enter opens it.
  - at 390 px wide a row opens the title page and nothing scrolls sideways.
  - a show with three seasons and specials: order, open and closed seasons after reload, a missing language visible on a closed season, an episode without a name, filled, empty and dashed tags with their spoken names, and a file holding two episodes shown on both rows.
  - with and without artwork, also on a white and on a black background picture: readable, and nothing moves when the picture arrives.
  - with the media server off, the library still opens and says that new videos are waiting.
  - each review tab lists its generated example; a suggested name shows before and after, and no button applies it.
  - a title containing `<img onerror>` is shown as text.
- [ ] **Step 2:** Run; expect failure. Implement. **Step 3:** Run; expect pass. Commit "Add the library, title and review pages".

### Task 15: Overview, coverage, profiles and activity pages

**Files:** `src/pages/{Overview,Coverage,Profiles,Activity}.tsx`, `src/components/{LanguageBar,HistoryChart,Atlas,EpisodePopover,RuleEditor,Progress}.tsx`, `frontend/e2e/overview.spec.ts`

Follow the mockup's functions of the same names. Differences: attention items only for things that exist in this stage (unavailable folder, unknown language, replaced videos of the last 7 days, videos the server does not know, a server that cannot be reached, unreadable videos, a scan waiting for confirmation); history says "Starts tomorrow" with fewer than two days; Activity has Scans and History. History is grouped by day and can be filtered by kind of event, title and period, with the filters in the address; a row opens its details, such as the old and new file. Movie and show pages have a History section with the same rows for that title. No Undo until stage 2; profile preferences are the three stage 1 options. Load the dataviz skill before writing the chart.

- [ ] **Step 1: Write failing Playwright tests:**
  - a profile with eight languages, among them Arabic, Brazilian Portuguese and Simplified Chinese: overview, chart, atlas, show page tags and profile editor stay readable, also at 390 px.
  - each bar segment opens a list whose total equals the segment's number.
  - during a first scan the page says that counts are not complete yet.
  - an unavailable root is named and its titles are still in the library.
  - atlas: arrow keys move between episodes, Enter opens the popover, Escape returns focus; status is readable without color; a series with 600 episodes responds within 200 ms.
  - profiles: a change shows "120 becomes 80" before saving; leaving with unsaved changes asks first; another tab's change gives a clear message and keeps the edit.
  - history: a replaced video, a new subtitle, a removed subtitle and a changed profile each appear with their reason; filters survive reload; a title's page shows only its own; 100,000 events stay fast.
  - pause, continue and stop a scan.
- [ ] **Step 2:** Run; expect failure. Implement. **Step 3:** Run; expect pass.
- [ ] **Step 4:** Take screenshots of every page at 1440, 1024 and 390 px in light and dark; compare with `docs/mockups/selected/` and the clickable set; fix overflow, contrast and anything that looks like a template. Commit "Add overview, coverage, profiles and activity".
- [ ] **Step 5: Checkpoint 4.** `/multi-review --codex` over Tasks 13 to 15; fix and commit. Show the owner the screenshots, with the new "To review" page, before Task 16.

### Task 16: Docker image and scale

**Files:** `Dockerfile`, `.dockerignore`, `compose.yaml`, `docs/install.md`, `spike/bench_library.py`, `spike/results/library.json`, `.github/workflows/ci.yml` (image job)

Stages: Node LTS builds the web files; `python:3.14-slim` with Debian's `ffmpeg` and `uv sync --locked --no-dev`, so the auditok exclusion holds. Runs as 99:100 by default, works with any `--user`, exposes 8383, and has a health check. Media mounts are `:ro` in every example. Licence texts of all packages and FFmpeg's build details are in `/licenses`. The image is built and tested, not published.

- [ ] **Step 1: Write a failing image test** in CI: start with a read-only library, `--read-only` root filesystem, a `/config` volume and user 1234:1234; set up through the API; Die Hard is complete; restart keeps everything; `docker stop` ends within 20 s; `pip list` has no auditok; on an internal network with only the fake media server everything works.
- [ ] **Step 2:** Implement until it passes. Write `docs/install.md` for Compose and unRAID, with `media` as the share name, and how to get a Plex token or a Jellyfin or Emby API key.
- [ ] **Step 3:** `bench_library.py` generates 1,650 movies, 49,000 episodes and 50,000 subtitles as about 60,000 videos and sidecars of varied small content, served as libraries by the fake media server, then measures decision 10's times, memory, disk-read time separately from detection time, and p95 of 200 requests each for overview (target 500 ms) and filtered lists (target 750 ms).
- [ ] **Step 4:** Fix misses with indexes and queries first, not with more workers. Record results and any remaining miss in `spike/results/library.json`. Commit "Package SubMon and measure a full-size library".

### Task 17: Stage gate and first look at the real library

- [ ] **Step 1:** Write `docs/decisions/0002-read-only-library.md`: each line of the stage 1 gate in 05-DELIVERY-PLAN with the test that proves it, measured times, what was only tested on generated files, and changes to the outline. Update `docs/03-ARCHITECTURE.md` where decisions 1 and 13 differ.
- [ ] **Step 2: Stage review.** `/multi-review --codex` over `main..stage-1`; fix all but nitpicks; everything passes on the final commit.
- [ ] **Step 3: Ask the owner** for permission to connect to the real media server and run on the real library, mounted `:ro`, starting with movies only. The owner enters the token in the app, never in the chat. Do not proceed without a clear yes.
- [ ] **Step 4:** With the owner, record: scan, track and language times on their disks; the number of videos the server does not know, and why; and 20 titles compared by hand, including *Die Hard*. Turn each mistake into a test with invented names, fix it, and add only totals to the decision record.
- [ ] **Step 5:** Present the results, misses first, and ask about merging, pushing and publishing an image.
