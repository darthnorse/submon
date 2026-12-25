# Stage 1 Read-Only Library Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A running app that finds every video on disk by itself, lists its tracks and subtitles, and shows which wanted languages are missing, without changing any media or subtitle file.

**Architecture:** One Python process serves the API and the built web pages, and runs a background worker. The worker lists folders first, then reads tracks, then recognizes subtitle languages. Pending work is found by querying the inventory, so a restart simply continues. A pure profile evaluator fills a `coverage` table that every screen reads.

**Tech Stack:** Python 3.14, FastAPI, SQLAlchemy, Alembic, SQLite, guessit, FFprobe, Lingua; React, TypeScript, Vite, TanStack Query, React Router, Biome, Vitest, Playwright; Docker.

**Spec:** `docs/stage-1-outline.md`, with `docs/02-PROFILES.md` (evaluation), `docs/03-ARCHITECTURE.md` (inventory, API), `docs/04-UX.md`, `docs/05-DELIVERY-PLAN.md` (stage 1 gate) and `docs/mockups/clickable/` (screens).

## Global Constraints

- Work on branch `stage-1`, which already contains the mockups. Do not push without asking: the repository is public.
- No write, rename or delete inside a library folder. Nothing under `api/`, `library/` or `worker/` imports `submon.files`.
- No outbound network request at run time, except to the media server the owner entered, and to TMDB once the owner turns it on. SubMon works fully without either. No connection to the owner's real library until Task 18 and the owner's explicit approval.
- Unknown is stored as null with a reason, never as "no". Times are stored in UTC.
- The database lives on local storage in WAL mode with foreign keys on. All schema changes go through Alembic.
- External processes go through `submon.process.run_tool`: argument lists, always a timeout.
- Text never decides a Spanish region. Only a tag, a track title or a file name does.
- UI: Source Sans, square corners, divider lines, no floating cards, one meaning per color, light and dark from the same tokens. No control for a feature that does not exist yet. No explanatory sentence under a clear heading.
- Latest dependency versions, checked live and locked, except TypeScript `5.x`: openapi-typescript does not accept newer ones. No GPL Python or npm dependency.
- Comments only for what code cannot say. No TODOs, no commented-out code, no issue numbers.
- `/multi-review --codex` at each checkpoint; fix all but nitpicks before the next task.
- Tests use generated files only. Report results on generated files as such.

## Decisions

These answer the outline's open questions. The first six change what the outline or the mockups say.

| # | Decision | Why |
| --- | --- | --- |
| 1 | **No `job` table yet.** Files carry their own "tracks read" and "language checked" version; pending work is a query | Restart-safe with fewer parts. The general queue arrives in stage 2, where downloads need it |
| 2 | **Added tables:** `title_key`, `track_facts`, `profile_assignment`, `event`, `coverage_day`, `setting`, `account`, `session` | Corrections that survive rescans, fast previews, history, sign-in |
| 3 | **Confidence settings wait for stage 2.** Stage 1 uses the measured default | Changing the language limit means checking every file again, and the other two settings have nothing to act on |
| 4 | **Coverage history records from day one**; the chart appears after two days of data | Past days cannot be reconstructed later |
| 5 | **The running-time lanes use separate text subtitles only.** An embedded track says "Inside the video" | Reading embedded cues means reading the whole video |
| 6 | **One new page, "To review"**, reached from "Needs a look": unknown languages, names that disagree, unmatched subtitles, suggested names, unidentified videos | The mockups have no place for these |
| 7 | **Names:** own patterns on the folder first, then the file name, then guessit. An uncertain result is shown under "To review" and can be corrected | Measured: guessit alone reads `9-1-1/Season 01/9-1-1 - S01E01` as title "1" with a date, and misses `Season 01/01 - Pilot` |
| 8 | **Root identity:** the owner confirms the listed folders when adding a root. Every scan then checks 40 known files spread over the library; fewer than half present means "unavailable" | Needs no marker file and no disk numbers, and notices when only the cache drive of a share is mounted |
| 9 | **Language detection runs in separate processes** | Measured: four threads are no faster than one |
| 10 | **Time budget** for 60,000 generated files: every title visible within 5 min, tracks read within 30 min, unchanged rescan within 2 min without probing; 50,000 subtitles within 60 min with four workers | Titles show up early because listing does not wait for probing. Disks in a real NAS may be slower; Task 18 measures that |
| 11 | **A version is a file.** Coverage counts videos. An episode or movie with several files takes its worst status: missing, unknown, present, not needed | Matches 02-PROFILES: all versions must satisfy the profile |
| 12 | **A rule covers one language** with ordered variants. Cross-language alternatives and file-format limits are not offered | The approved mockup works this way |
| 13 | **Progress by polling** every 2 s while work runs | Simpler than SSE; allowed by 03-ARCHITECTURE |
| 14 | **A show page is a list of seasons and episodes**, not squares: number, name, audio and subtitles per episode. The squares stay on the Coverage page | Owner's choice, 2026-12-25, with Bazarr's show page as the reference |
| 15 | **Posters, backgrounds and descriptions come from Plex, Jellyfin or Emby, and from TMDB for what is left.** All optional and read-only, moved here from stage 4 | Owner's wish, 2026-12-25. They never decide what is in the library |

## Review Focus

- Subtitle named `Film.hi.srt` is Hindi, `Film.en.hi.srt` is English for the hearing impaired. (Task 3)
- A series called "Extras" at the top of a root is indexed, while `Die Hard (1988)/Extras/` is skipped. (Task 4)
- A file name that is not valid UTF-8 is listed and probed, and does not stop the scan or break the JSON. (Task 4)
- Searching "amelie" finds "Amélie", and "%" is searched as a plain character. (Task 10)
- A file still being copied during a scan is not stuck as "could not be read": it is tried again once its size or time changes. (Task 6)

## Files

```
backend/src/submon/
  config.py               environment: SUBMON_CONFIG (/config), SUBMON_PORT (8383), SUBMON_WEB
  cli.py                  submon serve | backup | reset-password
  db/{engine,models,migrate}.py, db/migrations/
  names/{tags,video,subtitle}.py      pure parsing, no file access
  library/{roots,walk,scan,identify,sidecars,tracks,languages,review,titles}.py
  artwork/{source,http,plex,jellyfin,tmdb,match,refresh}.py
  profiles/{model,evaluate,coverage,assign}.py
  worker/{supervisor,schedule}.py
  api/{app,auth,schemas,errors}.py, api/routes/{roots,scans,titles,profiles,overview,activity,review,settings,artwork}.py
  language.py             modified: sampling, DETECTOR_VERSION
backend/tests/gen/library.py          synthetic library trees
frontend/src/{main,api,shell}.tsx, styles.css, components/, pages/
frontend/e2e/
Dockerfile, compose.yaml, docs/install.md
spike/bench_library.py, spike/bench_language.py (modified)
```

Backend commands run from `backend/`: `uv run pytest`, `uv run ruff check . ../spike`, `uv run ruff format --check . ../spike`, `uv run mypy`. Frontend commands run from `frontend/`: `npm run check` (Biome and `tsc`), `npm test`, `npm run build`, `npm run e2e`. Everything that exists must pass before each commit. "Run; expect failure" below means the new tests fail because the code is missing.

---

### Task 1: Database, migrations and backup

**Files:** `config.py`, `cli.py`, `db/`, `tests/test_db.py`; modify `pyproject.toml` (add fastapi, uvicorn, sqlalchemy, alembic, guessit; script `submon = "submon.cli:main"`)

**Interfaces produced:**
```python
# config.py
@dataclass(frozen=True)
class Config: folder: Path; port: int; web: Path | None      # .database -> folder / "submon.db"; .backups -> folder / "backups"
def load_config() -> Config
# db/engine.py
def open_database(path: Path) -> sessionmaker[Session]          # WAL, foreign_keys on, busy_timeout 10 s, synchronous NORMAL
# db/migrate.py
class MigrationFailed(Exception)                                # message names the backup file
def migrate(config: Config) -> None
def backup(database: Path, folder: Path, *, keep: int = 5) -> Path   # sqlite3 backup API
```

Tables, all with integer primary keys. Paths are stored as text with `surrogateescape` bytes kept in a `BLOB` column `raw_path`, and a readable `path` for display.

| Table | Columns beyond the outline |
| --- | --- |
| `root` | `health` (`ok`, `unavailable`, `unrecognized`, `empty`), `health_detail` |
| `media_title` | `kind` (`movie`, `series`), `search_name`, `sort_name`, `imdb_id`, `tmdb_id`, `tvdb_id`, `identified_by` (`folder`, `file`, `guess`, `owner`), `needs_review`, `profile_id` (pinned), `opened_at` |
| `title_key` | `kind`, `key`, `title_id`; unique `kind` + `key` |
| `episode` | unique `title_id` + `season` + `number` |
| `media_file` | `version`, `version_changed_at`, `size`, `mtime_ns`, `duration`, `tracks_version`, `probe_state` (`pending`, `ok`, `partial`, `failed`), `probe_message`, `last_seen_scan`, `missing_since`, `identified_by`, `profile_id` (effective), `profile_source`, `facts_id`, `coverage_stale` |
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
| `scan` | `state` (`queued`, `running`, `done`, `stopped`, `failed`, `needs_confirmation`), `last_folder`, `files_seen`, `added`, `changed`, `missing`, `unreadable` JSON, `links_skipped` |
| `event` | `at`, `kind`, `title_id`, `episode_id`, `media_file_id`, `detail` JSON; index on `at` |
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

### Task 2: Video names

**Files:** `names/video.py`, `library/identify.py`, `tests/test_names_video.py`

**Interfaces produced:**
```python
# names/video.py
@dataclass(frozen=True)
class VideoName:
    kind: Literal["movie", "series"]; name: str; year: int | None
    season: int | None; episodes: tuple[int, ...]; edition: str | None
    episode_name: str | None             # from the file name, without quality and release words
    ids: Mapping[str, str]               # "imdb", "tmdb", "tvdb"
    source: Literal["folder", "file", "guess"]; certain: bool; key: str
def parse_video(relative: PurePosixPath, kind: Literal["movie", "series"]) -> VideoName
def fold(text: str) -> str               # casefold, strip accents and punctuation, collapse spaces
# library/identify.py
def identify(db: Session, file: MediaFile, root: Root) -> None   # links title and episodes; never touches identified_by == "owner"
```

`key` is the series folder path for series, and `fold(name)|year` for movies, or the id when one is given. Order for movies: parent folder matching `Name (Year)`; the file name instead when it has its own `Name (Year)` with another year; then guessit. Order for series: the folder above a season folder (`Season N`, `Series N`, `SN`, `Specials`, `Säsong N`, `Temporada N`), else the file's folder, else guessit. Episode patterns: `S01E02`, `S01E01-E03`, `S01E01E02`, `1x05`, and a leading number only inside a season folder. No year for a movie, or no episode for a series, gives `certain=False`.

- [ ] **Step 1: Write failing tests**, one parametrized table:

| Path | Expected |
| --- | --- |
| `Die Hard (1988)/Die Hard (1988) Bluray-1080p.mkv` | Die Hard, 1988, certain |
| `Die Hard (1988) {imdb-tt0095016}/Die Hard.mkv` | id `tt0095016` |
| `Alien (1979) [tmdbid-348]/Alien (1979).avi` | id `348`, name "Alien" |
| `1917 (2019)/1917 (2019).mkv`, `2012 (2009)/2012 (2009).mkv` | names "1917" and "2012" |
| `Trilogy (1990)/Second Film (1992).mkv` | Second Film, 1992 |
| `Se7en.1995.1080p.BluRay.x264-GRP.mkv` | Se7en, 1995, source `guess` |
| `random.mkv` | uncertain |
| `9-1-1/Season 01/9-1-1 - S01E01 - Pilot.mkv` | 9-1-1, season 1, episode 1, named "Pilot" |
| `8 Simple Rules/Season 2/8 Simple Rules - S02E23 - Finale Part Un (1) WEBDL-1080p.mkv` | episode 23, named "Finale Part Un (1)" |
| `Show/Season 1/Show.S01E02.1080p.WEB.x264-GRP.mkv` | episode 2, no name |
| `24/Season 01/24 - S01E01 - 12.00 AM.mkv` | 24, season 1, episode 1, named "12.00 AM" |
| `The 100 (2014)/Season 01/01 - Pilot.mkv` | season 1, episode 1 |
| `Kids/Bluey (2018)/Specials/Bluey (2018) - S00E03.mkv` | Bluey, 2018, season 0, episode 3 |
| `Friends (1994)/Season 10/Friends (1994) - S10E17-E18.mkv` | episodes 17 and 18 |
| `The Daily Show/2019/The Daily Show - 2019-03-04.mkv` | The Daily Show, no episode, uncertain |
| `Naruto/Naruto - 134 [1080p].mkv` | Naruto, no episode, uncertain |

  Also: `test_two_files_one_movie` gives one title with two files; `test_same_name_other_year` gives two titles; `test_owner_correction_survives` runs `identify` twice after a correction; `test_corrected_folder_takes_new_files`: a new file in a corrected folder joins the corrected title through `title_key`.
- [ ] **Step 2:** Run; expect failure. Implement. **Step 3:** Run; expect pass. Commit "Identify movies and episodes from names".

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
class SubtitleName: match: Literal["exact", "possible", "none"]; video: str | None; language: str | None; form: str; unread: tuple[str, ...]
def parse_subtitle(name: str, videos: Sequence[str]) -> SubtitleName      # videos in the same folder
def suggest_name(video: str, language: str, form: str, extension: str) -> str
```

Only the part after the longest matching video stem is read, so words in a title are never taken as languages. The stem must be followed by `.`, `-`, `_` or a space. One video in the folder with a subtitle that does not match it is `possible`: shown for review, not counted. Matching ignores upper and lower case.

- [ ] **Step 1: Write failing tests**, tables for:
  - languages: `.en`, `.eng`, `.English`, `.sv`, `.swe`, `.es`, `.es-419`, `.es_419`, `.es-ES`, `.spa.forced`, `.pt-BR`, `.nob`; `.srt` alone gives `None`; `.xx` gives `None` with `unread == ("xx",)`.
  - forms: `.en.sdh`, `.en.cc` and `.en.hi` are `sdh`; `.hi` is Hindi, `full`; `.en.forced` is `forced`; track title "Signs & Songs" is `forced`.
  - matching: `The English Patient.srt` beside its video has no language; with `Alien.mkv` and `Alien 3.mkv`, `Alien 3.en.srt` belongs to `Alien 3.mkv`; `Die.Hard.DVDRip.srt` beside one other video is `possible`, beside two is `none`.
  - `suggest_name("Die Hard (1988)", "es", "forced", ".srt") == "Die Hard (1988).es.forced.srt"`.
- [ ] **Step 2:** Run; expect failure. Implement with babelfish for code tables. **Step 3:** Run; expect pass. Commit "Read languages from tags and subtitle names".

### Task 4: Roots and scanning

**Files:** `library/{roots,walk,scan,sidecars}.py`, `tests/gen/library.py`, `tests/test_scan.py`, `tests/test_roots.py`

**Interfaces produced:**
```python
# gen/library.py
def make_library(folder: Path, spec: Mapping[str, bytes | MediaSpec]) -> Path
def die_hard(folder: Path) -> Path     # movie with embedded English and es-419 PGS tracks and an external Swedish .srt
# roots.py
@dataclass(frozen=True)
class RootCheck: ok: bool; problem: str | None; folders: int; examples: tuple[str, ...]; writable: bool
def check_new_root(path: Path, existing: Sequence[Path]) -> RootCheck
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
- Skipped anywhere: names starting with `.` (so `.submon-*` too), `@eaDir`, `#recycle`, `$RECYCLE.BIN`, `lost+found`, `*.part`, `*.partial`, `*.!qB`, and the owner's exclusion patterns. Skipped only inside a title's folder: `Extras`, `Featurettes`, `Trailers`, `Behind The Scenes`, `Deleted Scenes`, `Interviews`, `Scenes`, `Shorts`, `Other`, `Sample`, and files ending in `-trailer` or `-sample`.
- Links are not followed; their number is stored on the scan.
- `Subs` or `Subtitles` beside a single video belongs to that video.
- Folders are visited in sorted order, one transaction per folder, and `last_folder` is saved in the same transaction.
- A changed size or time raises `version`, sets `probe_state` to `pending` and leaves old tracks out of coverage.
- After a complete walk, unseen files get `missing_since`, except below unreadable folders. More than 20 files and more than 10% unseen gives `needs_confirmation` and marks nothing.
- Events are recorded for videos and subtitles added, replaced, gone and back, but not during a root's first scan.

- [ ] **Step 1: Write failing tests:**
  - Roots: `test_refuses_missing_file_nested_and_duplicate_roots` (also through a link and a second path to the same folder); `test_confirmation_lists_folders`.
  - Health: root missing, unreadable, empty, and holding another library's files: health is set, no file is marked, the scan ends `failed`. `test_half_the_share_missing`: with 100 known files of which 70 vanish, nothing is marked.
  - `test_die_hard`: one movie, one video, one subtitle, no other service configured.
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
- [ ] **Step 4: Checkpoint 1.** `/multi-review --codex` over Tasks 1 to 4; fix and commit.

### Task 5: Sampled language detection

**Files:** `language.py`, `tests/test_language.py`, `spike/bench_language.py`, `spike/results/language.json`

**Interfaces produced:** `DETECTOR_VERSION: int = 2`; `SAMPLE_CHARS = 12_000`; `detect_language(content, thresholds=None, *, sample=True) -> LanguageResult`, unchanged for shorter files.

Longer files are reduced to 20 evenly spaced runs of consecutive cues of about 600 characters, always including the first and last run. Whole cues are kept so that the check for two languages within a cue still works.

- [ ] **Step 1:** Add benchmark cases of 1,200 sentences: one language; a second language filling one block of 15%, 25% and 50% of the file, placed at the start, middle and end; and every existing two-language layout at that length. Run with `sample=False` and with `sample=True`; save both.
- [ ] **Step 2: Write failing tests:** `test_sample_covers_start_middle_and_end`; `test_block_of_second_language_is_mixed` at 25% in each position; `test_long_file_reads_at_most_sample_chars` counting characters passed to `_rank`.
- [ ] **Step 3:** Implement. **Gate:** no wrong label in any single-language or two-language case, and no block case that `sample=False` finds and `sample=True` misses at 25% or more. If it fails, double `SAMPLE_CHARS` and repeat up to 48,000; then keep `sample=False` as the default. Never loosen the gate.
- [ ] **Step 4:** Record the seconds per film-length file. Commit "Detect language from a sample of long files".

### Task 6: Background worker, tracks and languages

**Files:** `library/{tracks,languages}.py`, `worker/{supervisor,schedule}.py`, `tests/test_worker.py`, `tests/test_tracks.py`

**Interfaces produced:**
```python
# library/tracks.py
def pending_probes(db: Session, limit: int) -> list[ProbeTask]          # opened titles first, then newest files
def save_probe(db: Session, task: ProbeTask, outcome: MediaInfo | MediaError) -> None
# library/languages.py
@dataclass(frozen=True)
class Resolved: language: str | None; source: Literal["name", "text", "both"] | None; needs_review: bool; reason: str | None
def resolve_language(name: str | None, detected: LanguageResult | None) -> Resolved
def pending_checks(db: Session, limit: int) -> list[CheckTask]
def save_check(db: Session, task: CheckTask, result: LanguageResult) -> None
# worker/supervisor.py
class Worker:
    def __init__(self, sessions: sessionmaker[Session], config: Config) -> None: ...
    def start(self) -> None: ...
    def stop(self, timeout: float = 20) -> None: ...
    def wake(self) -> None: ...
    def progress(self) -> Progress        # scans running, probes and checks left, evaluation pending
```

Settings read by the worker: `probe_workers` (default 4, 1 to 16), `language_workers` (default 4, 1 to 8), `schedule` (`nightly` at 04:00 local time, `six_hours`, `manual`), `paused`. One supervisor thread writes results in batches; probes run in threads because FFprobe is its own process; checks run in a process pool.

`resolve_language`:

| Name says | Text says | Result |
| --- | --- | --- |
| es-419 | es | es-419, `both` |
| nothing | sv | sv, `text` |
| es | en | unknown, review, `name_disagrees` |
| en | mixed | unknown, review, `mixed` |
| sv | too short, or low confidence | sv, `name` |
| nothing | too short | unknown, `too_short` |
| nothing | mixed, low confidence, or cannot be read | unknown, review, with that reason |
| en | a text format that cannot be read | unknown, review, `unreadable` |
| en | picture format, not checked | en, `name` |

- [ ] **Step 1: Write failing tests:**
  - the table above; saved tracks for `die_hard` match its specification, including title-based region, form and `is_text`.
  - `test_partial_probe_is_shown`: a truncated video is `partial` with its message; `test_failed_probe_is_not_repeated_until_changed_or_retried`, then changing the file's time and rescanning reads it again.
  - `test_file_replaced_during_probe`: the result for the old version is dropped.
  - `test_missing_file_is_not_probed`; `test_opened_title_goes_first`; `test_new_detector_version_checks_again`.
  - `test_restart_continues`: kill the process with work half done; a new worker finishes without repeating finished files, and a `running` scan continues.
  - `test_stop_is_prompt`: `stop()` returns within its timeout during a slow probe and leaves no child process.
  - `test_crashing_check_process`: a check that kills its process is recorded as `unreadable`; the others finish.
  - `test_schedule` with a fixed clock, across a daylight-saving change, and never two scans of one root at once.
- [ ] **Step 2:** Run; expect failure. Implement. **Step 3:** Run; expect pass. Commit "Read tracks and languages in the background".

### Task 7: Profile evaluator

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

### Task 8: Assignment, coverage and history

**Files:** `profiles/{assign,coverage}.py`, `tests/test_coverage.py`

**Interfaces produced:**
```python
# assign.py
def effective_profile(db: Session, file: MediaFile) -> tuple[int | None, Literal["title", "folder", "default"] | None]
# coverage.py
def refresh(db: Session, *, limit: int = 2000) -> int          # handles coverage_stale files, returns how many are left
def mark_stale(db: Session, *, profile_id: int | None = None, title_id: int | None = None, root_id: int | None = None) -> None
def preview(db: Session, profile_id: int, policy: Policy) -> Impact    # counts per language and status, now and after
def record_day(db: Session, today: date) -> None               # replaces the same day
```

A profile pinned to a title wins, then the longest matching folder, then the default. Files with equal facts share a `track_facts` row, so preview evaluates each distinct combination once and multiplies. The first start creates one default profile, "Default", with English required; the setup page replaces its languages.

- [ ] **Step 1: Write failing tests:**
  - precedence, including the folder `Kids` not matching `Kids Movies`; no default profile: no coverage rows, counted as unassigned.
  - `test_counts_equal_evaluator`: on 500 random files, `coverage` equals evaluating each file directly, before and after changing a profile, adding a subtitle, replacing a video and losing a file.
  - `test_missing_files_do_not_count`; `test_both_counts_once`; `test_preview_changes_nothing_and_matches_saving`.
  - `test_unavailable_root`: its files stay in the library but are left out of coverage.
  - `test_record_day_twice` keeps one row per combination.
- [ ] **Step 2:** Run; expect failure. Implement; the worker calls `refresh` after each batch and `record_day` when idle and once a day, and deletes events older than 365 days. **Step 3:** Run; expect pass. Commit "Calculate coverage from profiles".
- [ ] **Step 4: Checkpoint 2.** `/multi-review --codex` over Tasks 5 to 8; fix and commit.

### Task 9: API foundation and sign-in

**Files:** `api/{app,auth,errors,schemas}.py`, `cli.py`, `tests/test_auth.py`, `tests/api.py` (client helper)

**Interfaces produced:** `create_app(config: Config, *, worker: bool = True) -> FastAPI`; `ApiError(status: int, code: str, message: str, retryable: bool = False)`, sent as `{"error": {"code", "message", "retryable", "correlation_id"}}`; `GET /healthz`, `GET /readyz`; under `/api/v1`: `GET /session` (`setup`, `signed_out`, `signed_in`), `POST /setup`, `POST /login`, `POST /logout`.

One owner password of at least 10 characters, `hashlib.scrypt`. Sessions last 30 days; the cookie is HttpOnly, SameSite=Strict, and Secure on HTTPS; only its hash is stored. Changing requests need an `Origin` whose host equals `Host`. No CORS. Five wrong passwords delay further attempts from that address by 30 s. Built web files are served with a fallback to `index.html`, with `Content-Security-Policy: default-src 'self'` and `frame-ancestors 'none'`.

- [ ] **Step 1: Write failing tests:** every `/api/v1` route except the four above answers 401 without a session, by walking the app's routes; `/setup` works once, then 409; wrong and missing `Origin` give 403; the delay; `reset-password` ends all sessions; an unexpected exception gives a correlation id and no path or traceback; `/readyz` is 503 before migration finishes; `../` in a web path returns no file from outside the web folder.
- [ ] **Step 2:** Run; expect failure. Implement. **Step 3:** Run; expect pass. Commit "Serve the API behind a password".

### Task 10: Library and coverage API

**Files:** `library/{titles,review}.py`, `api/routes/{roots,scans,titles,overview,activity,review,settings}.py`, `tests/test_api_library.py`, `tests/test_api_overview.py`

**Interfaces produced** (all under `/api/v1`; lists take `page`, 1-based, and return `{items, total, page, pages}`):

| Route | Notes |
| --- | --- |
| `POST /roots/check`, `GET`, `POST /roots`, `PATCH`, `DELETE /roots/{id}` | Delete forgets the inventory only. Adding queues a scan |
| `POST /roots/{id}/accept` | Confirms an unrecognized root or a sharp drop |
| `GET`, `POST /scans`, `POST /scans/{id}/stop` | A second scan of a busy root returns the running one |
| `GET /titles?kind&show&lang&profile&q&sort&page` | `show`: `all`, `missing`, `unknown`, `embedded`, `external`. 25 per page |
| `GET /titles/{id}` | Files, tracks, subtitles, evidence, reasons; for a series, seasons with each episode's number, name, audio languages, status per wanted language and other subtitle languages found; sets `opened_at` |
| `PATCH /titles/{id}` | Name, year, pinned profile. Same name and year as another title joins them |
| `PUT /files/{id}/episodes`, `POST /files/{id}/retry` | Manual correction; read again |
| `GET /titles/{id}/lanes` | Cue times from external text subtitles, at most 5 MB each |
| `GET /atlas?kind&lang&profile&gaps&page` | Series: 12 per page with one status per episode. Movies: by decade |
| `GET /overview?kind&profile`, `GET /coverage/history?kind&profile&days` | Counts per language, split by movies and series; attention list |
| `GET /activity`, `GET /progress` | Events; live counts |
| `GET /review?tab&page` | `language`, `disagree`, `unmatched`, `names`, `unidentified`. Suggested names carry `conflict` when the name is taken or suggested twice |
| `GET`, `PATCH /settings` | Worker counts, schedule, paused |

- [ ] **Step 1: Write failing tests:**
  - `test_die_hard_end_to_end`: add a root through the API, run the worker until idle; `GET /titles/{id}` shows English embedded, Swedish external, Latin American Spanish as a picture track, and with the profile en, es-419 and da, Danish missing.
  - `test_drill_down_matches_overview`: for every language, kind, profile and status in a random library, the overview count equals the number of videos behind the linked list.
  - `test_percent_never_rounds_up_to_100`: 999 of 1,000 is 99; an empty scope is null.
  - search: "amelie" finds "Amélie"; "%" and "_" match themselves; a path fragment and `tt0095016` find the title.
  - `test_pages_are_stable` with equal sort names; page beyond the end returns the last page.
  - corrections survive a rescan; joining two titles keeps both files; an unknown id is 404 and a bad filter is 422, both in the error format.
  - `test_suggested_names_change_nothing`, with a conflict and with two subtitles wanting the same name.
  - `test_lanes_file_gone_or_replaced_by_link`: a clear error, and nothing outside the root is read.
- [ ] **Step 2:** Run; expect failure. Implement with counts from `coverage`, never by loading the library into memory.
- [ ] **Step 3:** Run; expect pass. Commit "Add the library and coverage API".

### Task 11: Profile API

**Files:** `api/routes/profiles.py`, `tests/test_api_profiles.py`

**Interfaces produced:** `GET`, `POST /profiles`; `PUT`, `DELETE /profiles/{id}`; `POST /profiles/{id}/preview` returning `Impact` and, for an optional `title_id`, the outcome per rule; `PUT /profiles/{id}/folders`. `PUT` carries `version`; a stale one gives 409 `profile_changed`.

- [ ] **Step 1: Write failing tests:** preview equals the result after saving; a stale version is refused; the default and an assigned profile cannot be deleted; duplicate languages, a choice of another language, and an empty choice list are 422; a folder outside its root is 422; saving marks only that profile's files stale.
- [ ] **Step 2:** Run; expect failure. Implement. **Step 3:** Run; expect pass. Commit "Edit profiles through the API".

### Task 12: Artwork and descriptions from Plex, Jellyfin and Emby

**Files:** `artwork/{source,http,plex,jellyfin,match,refresh}.py`, `api/routes/artwork.py`, `worker/supervisor.py`, a migration, `tests/fake_media_server.py`, `tests/test_artwork.py`

**Interfaces produced:**
```python
# source.py
@dataclass(frozen=True)
class Item: ref: str; kind: Literal["movie", "series"]; name: str; year: int | None; ids: Mapping[str, str]; files: tuple[str, ...]; summary: str | None; poster: str | None; background: str | None; version: str
class SourceError(Exception)                  # code: "unreachable", "refused", "wrong_server", "bad_answer", "busy"; never contains the token
class MediaServer(Protocol):
    def check(self) -> str                    # server name
    def items(self) -> Iterator[Item]         # movie and show libraries, in pages of 200
    def image(self, ref: str, *, width: int) -> bytes
# plex.py, jellyfin.py
class PlexServer(MediaServer)                 # PlexServer(address, token)
class JellyfinServer(MediaServer)             # JellyfinServer(address, token, flavor: Literal["jellyfin", "emby"])
# match.py
def match(titles: Sequence[TitleRef], items: Iterable[Item]) -> dict[int, Item]
# refresh.py
def refresh(sessions: sessionmaker[Session], server: MediaServer, folder: Path) -> None
```

Table `title_artwork`: `title_id` unique, `source`, `ref`, `source_version`, `summary`, `poster_file`, `background_file`, `fetched_at`. Images are kept in `/config/artwork`.

Routes: `GET`, `PUT`, `DELETE /connections/media-server` (`kind`: `plex`, `jellyfin`, `emby`), `POST /connections/media-server/test`, `GET /titles/{id}/poster`, `GET /titles/{id}/background`. `GET /titles/{id}` also returns `summary`, `has_poster` and `has_background`; lists return `has_poster`. One media server at a time.

Rules the tests pin:
- GET requests only. The token goes in a header, never in an address, log, error or API answer. `GET` on the connection says only that a token is stored.
- Matching: a shared id, then for movies the same folder and file name at the end of the path, then the same folded name and year. Two equally good matches give none. No picture is better than a wrong one.
- Nothing from a source changes titles, files, episodes or coverage.
- Redirects are not followed. Images must be JPEG, PNG or WebP by content and at most 10 MB; answers have a time and size limit.
- Refresh runs after a scan that added titles and once a day, only for new or changed items. When the server is off, stored artwork stays.
- Removing a connection removes its artwork and token.

- [ ] **Step 1:** Check the current API documentation of all three for libraries, ids, paging, sign-in headers and image sizes; note the sources and any difference between Jellyfin and Emby in the report. Never contact a real server.
- [ ] **Step 2: Write failing tests** against `fake_media_server.py`, a local HTTP server that speaks all three: every rule above, for each kind; a different path prefix on the server; two films with one name; a wrong token; an address that is another kind of server; a server that stops halfway through a page; an HTML page sent as an image; a summary with markup returned as plain text; coverage and titles equal before and after a refresh; the token absent from all log output, errors and answers.
- [ ] **Step 3:** Run; expect failure. Implement with `requests`. **Step 4:** Run; expect pass. Commit "Show artwork and descriptions from a media server".

### Task 13: Artwork and descriptions from TMDB

**Files:** `artwork/{tmdb,refresh}.py`, `api/routes/artwork.py`, `tests/test_tmdb.py`

**Interfaces produced:** `Config.tmdb_key: str | None`, `class Tmdb: __init__(token: str)`, `check() -> None`, `find(title: TitleRef) -> Item | None`, `image(ref: str, *, width: int) -> bytes`; `refresh` takes `tmdb: Tmdb | None` as well; routes `GET`, `PUT`, `DELETE /connections/tmdb` and `POST /connections/tmdb/test`.

Rules the tests pin:
- SubMon ships its own TMDB key, added to the image at build time from `SUBMON_TMDB_KEY` and never committed. The owner can use another one in Settings. A build without a key says that one is needed.
- Nothing is sent to TMDB until the owner turns it on, in setup or in Settings. Only a title's name, year and ids are sent: never a path, a file name or an unidentified title.
- TMDB fills only what the media server left empty, and is used alone when there is no media server.
- A stored id is looked up directly. Otherwise exactly one result with the same folded name and year is accepted; anything else gives nothing and is not asked again for 30 days unless the title changes.
- A `Retry-After` answer is obeyed. Stored data is refreshed before the age limit in TMDB's terms.
- The attribution TMDB requires is returned with the connection, for Settings to show.

- [ ] **Step 1:** Check TMDB's current API documentation and terms: sign-in header, image addresses, rate limits, caching limit, attribution wording and whether a key may ship inside a public application; note them in the report. Make no live request.
- [ ] **Step 2: Write failing tests** with `responses`: every rule above; a rejected key; a remake with the same name and another year; a series without a year; a limit reached halfway, then continued; the key absent from logs, errors and answers.
- [ ] **Step 3:** Run; expect failure. Implement. **Step 4:** Run; expect pass. Commit "Fill in missing artwork from TMDB".
- [ ] **Step 5: Checkpoint 3.** `/multi-review --codex` over Tasks 9 to 13; fix and commit.

### Task 14: Web app shell, setup and settings

**Files:** `frontend/` project, `src/{main,api,shell}.tsx`, `src/styles.css`, `src/api-types.ts` (generated), `src/components/{Mark,Legend,Pager,Select,Tabs,Dialog,Empty,Failure}.tsx`, `src/pages/{SignIn,Setup,Settings}.tsx`, `.github/workflows/ci.yml` (frontend job)

**Interfaces produced:**
```ts
type Status = "embedded" | "external" | "both" | "missing" | "unknown" | "not_needed"
function Mark(props: { status: Status; text?: string }): JSX.Element       // color, shape and text
function useFilters<T extends Record<string, string>>(defaults: T): [T, (changes: Partial<T>) => void]   // in the URL; a change resets page
const api: ReturnType<typeof createClient<paths>>                          // openapi-fetch; 401 leads to sign-in
```

`styles.css` starts from `docs/mockups/clickable/style.css` with the same tokens. The font and its licence move into `frontend/`. `npm run types` writes the types from the exported OpenAPI schema; CI fails when they are out of date.

Setup has three steps: password; folders, each showing what was found so the owner can confirm it; wanted languages, with a choice to get posters and descriptions from TMDB. Settings has Libraries, Reading (videos and subtitles at once, schedule), Connections (one media server: Plex, Jellyfin or Emby, with address and token; TMDB on or off, with an optional key of your own; a test button for each; nothing else) and Appearance. The mockup's Providers and Confidence sections are left out until they work.

- [ ] **Step 1: Write failing tests** (Vitest): `useFilters` round trip and page reset; the theme follows the device until chosen, then is remembered; an API error shows its message and a retry button; every `Mark` status has a distinct text and shape.
- [ ] **Step 2:** Implement; run; expect pass.
- [ ] **Step 3: Playwright** against a real server with a generated library: finish setup, add a folder, see scan progress; a missing folder is explained; sign out and in. An axe check with no serious finding on each page, in light and dark.
- [ ] **Step 4:** Commit "Add the web app with setup and settings".

### Task 15: Library, title and review pages

**Files:** `src/pages/{Library,Title,Review}.tsx`, `src/components/{TitleTable,Inspector,Lanes,Seasons,LanguageTag,CorrectTitle}.tsx`, `frontend/e2e/library.spec.ts`

Follow the mockup's `library`, `titlePage` and `movieDetails`. The show page follows decision 14 instead of `seriesDetails`:

- Movie and show pages open with the poster, name, facts and description over the dimmed background picture. Text keeps a contrast of at least 4.5 to 1 on any picture in both themes. Without artwork the header is plain, with no placeholder picture.
- Show header: name, year, folder, number of videos, missing per language, audio, and the profile with its languages.
- One table with a heading row per season that opens and closes, newest season first, specials last. The heading row shows what the season lacks, or "Complete", also when closed. The newest season starts open; "Open all" and "Close all" are above the table. What is open survives reload.
- One row per episode, in order: number, name (blank when the file name has none), audio, and the subtitle languages. Each wanted language is a `LanguageTag` with its short code, always in the profile's order: filled when present, in the embedded or external color; an empty outline in the missing color when missing; a dashed outline with "?" when unknown; left out when not needed. Other languages found follow as plain text. Each tag names its language and status on hover, on focus and for screen readers, and a legend sits above the table. A row opens to its files and tracks.
- On a phone, languages move under the name. Actions are left out until stage 2 has some.

Other differences from the mockup: no Find buttons; decision 5 for the lanes; a file section per version when there are several; "Correct title" opens a dialog; a video that could not be read fully says so with "Read again".

- [ ] **Step 1: Write failing Playwright tests:**
  - `Die Hard`: found by search, its three tracks listed, "Danish" shown as missing.
  - filters, selection and page survive reload and the back button; arrow keys move the selected row; Enter opens it.
  - at 390 px wide a row opens the title page and nothing scrolls sideways.
  - a show with three seasons and specials: order, open and closed seasons after reload, a missing language visible on a closed season, an episode without a name, filled, empty and dashed tags with their spoken names, and a file holding two episodes shown on both rows.
  - with and without artwork, also on a white and on a black background picture: readable, and nothing moves when the picture arrives.
  - correct a wrong title, rescan, still correct.
  - each review tab lists its generated example; a suggested name shows before and after, and no button applies it.
  - a title containing `<img onerror>` is shown as text.
- [ ] **Step 2:** Run; expect failure. Implement. **Step 3:** Run; expect pass. Commit "Add the library, title and review pages".

### Task 16: Overview, coverage, profiles and activity pages

**Files:** `src/pages/{Overview,Coverage,Profiles,Activity}.tsx`, `src/components/{LanguageBar,HistoryChart,Atlas,EpisodePopover,RuleEditor,Progress}.tsx`, `frontend/e2e/overview.spec.ts`

Follow the mockup's functions of the same names. Differences: attention items only for things that exist in this stage (unavailable folder, unknown language, replaced videos of the last 7 days, unidentified videos, unreadable videos, a scan waiting for confirmation); history says "Starts tomorrow" with fewer than two days; Activity has Scans and History; no Undo; profile preferences are the three stage 1 options. Load the dataviz skill before writing the chart.

- [ ] **Step 1: Write failing Playwright tests:**
  - each bar segment opens a list whose total equals the segment's number.
  - during a first scan the page says that counts are not complete yet.
  - an unavailable root is named and its titles are still in the library.
  - atlas: arrow keys move between episodes, Enter opens the popover, Escape returns focus; status is readable without color; a series with 600 episodes responds within 200 ms.
  - profiles: a change shows "120 becomes 80" before saving; leaving with unsaved changes asks first; another tab's change gives a clear message and keeps the edit.
  - pause, continue and stop a scan.
- [ ] **Step 2:** Run; expect failure. Implement. **Step 3:** Run; expect pass.
- [ ] **Step 4:** Take screenshots of every page at 1440, 1024 and 390 px in light and dark; compare with `docs/mockups/selected/` and the clickable set; fix overflow, contrast and anything that looks like a template. Commit "Add overview, coverage, profiles and activity".
- [ ] **Step 5: Checkpoint 4.** `/multi-review --codex` over Tasks 14 to 16; fix and commit. Show the owner the screenshots, with the new "To review" page, before Task 17.

### Task 17: Docker image and scale

**Files:** `Dockerfile`, `.dockerignore`, `compose.yaml`, `docs/install.md`, `spike/bench_library.py`, `spike/results/library.json`, `.github/workflows/ci.yml` (image job)

Stages: Node LTS builds the web files; `python:3.14-slim` with Debian's `ffmpeg` and `uv sync --locked --no-dev`, so the auditok exclusion holds. Runs as 99:100 by default, works with any `--user`, exposes 8383, and has a health check. Media mounts are `:ro` in every example. Licence texts of all packages and FFmpeg's build details are in `/licenses`. The TMDB key is a build argument that the owner's CI secret supplies; a build without it works. The image is built and tested, not published.

- [ ] **Step 1: Write a failing image test** in CI: start with a read-only library, `--read-only` root filesystem, a `/config` volume and user 1234:1234; set up through the API; Die Hard is complete; restart keeps everything; `docker stop` ends within 20 s; `pip list` has no auditok; with `--network none` everything still works.
- [ ] **Step 2:** Implement until it passes. Write `docs/install.md` for Compose and unRAID, with `media` as the share name.
- [ ] **Step 3:** `bench_library.py` generates 1,650 movies, 49,000 episodes and 50,000 subtitles as about 60,000 videos and sidecars of varied small content, then measures decision 10's times, memory, disk-read time separately from detection time, and p95 of 200 requests each for overview (target 500 ms) and filtered lists (target 750 ms).
- [ ] **Step 4:** Fix misses with indexes and queries first, not with more workers. Record results and any remaining miss in `spike/results/library.json`. Commit "Package SubMon and measure a full-size library".

### Task 18: Stage gate and first look at the real library

- [ ] **Step 1:** Write `docs/decisions/0002-read-only-library.md`: each line of the stage 1 gate in 05-DELIVERY-PLAN with the test that proves it, measured times, what was only tested on generated files, and changes to the outline. Update `docs/03-ARCHITECTURE.md` where decisions 1, 8 and 13 differ.
- [ ] **Step 2: Stage review.** `/multi-review --codex` over `main..stage-1`; fix all but nitpicks; everything passes on the final commit.
- [ ] **Step 3: Ask the owner** for permission to run on the real library, mounted `:ro`, starting with movies only. Do not proceed without a clear yes.
- [ ] **Step 4:** With the owner, record: scan, track and language times on their disks; the share of videos under "To review"; and 20 titles compared by hand, including *Die Hard*. Turn each wrong identification into a test using an invented name with the same pattern, fix it, and add only totals to the decision record.
- [ ] **Step 5:** Present the results, misses first, and ask about merging, pushing and publishing an image.
