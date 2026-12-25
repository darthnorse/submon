# Stage 0 Technical Spike Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Answer the five technical questions in the stage 0 design with tested code and measured results.

**Architecture:** One Python package, `submon`, of thin adapters (probe, extract, language, sync, providers, files) that share no state. Tests generate their own media. Benchmarks and live probes live in `spike/`, may import `submon`, and are never imported by it.

**Tech Stack:** Python 3.14, uv, FFmpeg, Lingua 2.2.0, ffsubsync 0.5.1, pysubs2 1.9.1, Subliminal 2.8.0, pytest, ruff, mypy, GitHub Actions, espeak-ng (development only).

**Spec:** `docs/superpowers/specs/2026-12-24-stage-0-spike-design.md`

## Global Constraints

- Work on branch `stage-0`. Python `>=3.14`. Take the latest dependency versions, checked live, and commit `uv.lock`.
- No connection to, scan of, or write to the real library. All writes go to temporary directories.
- No Bazarr source is copied or adapted.
- Committed dialogue is original text. Corpora, credentials and `.env` are never committed.
- Live requests: at most 5 per unauthenticated provider; at most 5 searches and 1 download per authenticated provider. Public titles only.
- Language results never carry a region.
- External processes take argument lists, never a shell string, and always have a timeout.
- `submon/files/` imports the standard library only; Task 12 ships it alone.
- Comments only for what code cannot say. No docstrings that restate a signature, no TODOs.
- `/multi-review --codex` at each checkpoint below; fix all but nitpicks before the next task.
- Report synthetic results as synthetic. Never relax a pass criterion to make a result pass.

## Review Focus

- Spanish subtitle saved as Windows-1252: accents decode correctly and it is detected as `es`. (Task 3)
- Media filename with spaces, quotes, a leading dash, a colon or non-ASCII letters: probe and extract work. (Task 2)
- Video with no subtitles or no audio: empty lists, not an error. (Task 2)
- Subtitle with fewer than 20 cues offered for sync: refused, not shifted at random. (Task 5)
- Disk full, or folder gone, between plan and write: existing files untouched, no leftover temporary file, no folder created. (Task 10)

## Files

```
.github/workflows/ci.yml
.gitignore
backend/pyproject.toml, uv.lock
backend/src/submon/media.py              probe and extract
backend/src/submon/language.py           decode, clean, detect
backend/src/submon/sync/engine.py        ffsubsync subprocess wrapper
backend/src/submon/sync/confidence.py    speech masks and correlation
backend/src/submon/sync/service.py       verdicts
backend/src/submon/providers/base.py     interface, types, failures
backend/src/submon/providers/subliminal_adapter.py
backend/src/submon/files/primitives.py   no-clobber move, fingerprint
backend/src/submon/files/journal.py      file-based journal
backend/src/submon/files/service.py      create, rename, replace, rollback, recover
backend/tests/gen/                       dialogue, subtitle, media, speech generators
backend/tests/fakes.py                   FakeProvider
backend/tests/test_*.py
spike/bench_language.py, bench_sync.py, probe_providers.py, build_fs_check.py, fs_check_main.py
spike/results/                           committed JSON summaries
docs/decisions/0001-technical-spike.md
docs/decisions/provider-capabilities.md
docs/stage-1-outline.md
```

Commands run from `backend/`. `uv run pytest` must pass, along with `uv run ruff check . ../spike`, `uv run ruff format --check . ../spike` and `uv run mypy`, before every commit. Spike scripts run as `PYTHONPATH=tests uv run python ../spike/<name>.py`.

---

### Task 1: Project, CI and fixture generators

**Files:** `.gitignore`, `.github/workflows/ci.yml`, `backend/pyproject.toml`, `backend/tests/gen/{__init__,dialogue,subtitles,media}.py`, `backend/tests/test_gen.py`

**Interfaces produced:**
```python
# gen/dialogue.py
LINES: dict[str, list[str]]            # "en", "es", "sv": at least 60 original lines each, same meaning by index
# gen/subtitles.py
@dataclass(frozen=True)
class Cue: start: float; end: float; text: str
def make_cues(language: str, *, count: int, seed: int, start: float = 5.0) -> list[Cue]
def translate_cues(cues: list[Cue], language: str, *, seed: int) -> list[Cue]
def to_srt(cues: list[Cue]) -> str
def to_ass(cues: list[Cue]) -> str
def make_pgs() -> bytes                # smallest valid .sup with one bitmap
# gen/media.py
@dataclass(frozen=True)
class SubSpec: content: str | bytes; ext: str; language: str | None; default: bool = False; forced: bool = False; hearing_impaired: bool = False; title: str | None = None
@dataclass(frozen=True)
class AudioSpec: language: str | None; default: bool = False; source: Path | None = None   # None = sine tone
def make_media(path: Path, *, duration: float, audio: list[AudioSpec], subtitles: list[SubSpec]) -> Path
```

- [ ] **Step 1:** Install uv from its official installer, and `apt-get install espeak-ng`. Create `pyproject.toml` with runtime dependencies `subliminal ffsubsync lingua-language-detector pysubs2 requests`, a dev group `pytest pytest-timeout ruff mypy responses types-requests`, `mypy` strict over `src`, and a 120 s pytest timeout. `.gitignore`: `.env`, `.venv/`, `__pycache__/`, `*.pyz`, `spike/cache/`.
- [ ] **Step 2: Write failing tests** in `test_gen.py`:
  - `test_cues_are_deterministic`: same arguments give equal lists; different seeds differ.
  - `test_cues_do_not_overlap`: every `cue.end <= next.start`; gaps vary between 0.1 s and 12 s.
  - `test_translation_keeps_timing_roughly`: every translated cue starts within 0.15 s of an original cue; 5 to 10% of cues are dropped.
  - `test_mkv_has_requested_streams`: `make_media` with two audio, one SRT, one ASS and one PGS track; raw `ffprobe -of json` reports codecs `subrip`, `ass`, `hdmv_pgs_subtitle`.
- [ ] **Step 3:** Run `uv run pytest tests/test_gen.py`; expect import failures.
- [ ] **Step 4:** Implement the generators. Video is a 64x36 `color` source at 1 fps. Subtitles are muxed with `-c:s copy`, or `mov_text` for `.mp4`. FFmpeg has no PGS encoder, so `make_pgs` writes the PCS, WDS, PDS, ODS and END segments itself.
- [ ] **Step 5:** Run the tests; expect pass.
- [ ] **Step 6:** Add CI on push and pull request: `actions/checkout`, `astral-sh/setup-uv`, install `ffmpeg espeak-ng`, `uv sync --locked`, then ruff check, format check, mypy and pytest. Pin actions to the latest releases by commit hash. Permissions `contents: read`.
- [ ] **Step 7:** Commit "Add project skeleton, CI and synthetic media generators". Push the branch and confirm CI passes.

### Task 2: Probe and extract

**Files:** `backend/src/submon/media.py`, `backend/tests/test_media.py`

**Interfaces**
- Consumes: `make_media`, `SubSpec`, `AudioSpec`.
- Produces:
```python
@dataclass(frozen=True)
class AudioTrack: index: int; codec: str; language: str | None; default: bool; title: str | None
@dataclass(frozen=True)
class SubtitleTrack: index: int; codec: str; language: str | None; default: bool; forced: bool; hearing_impaired: bool; title: str | None; property is_text: bool | None   # None = unknown format
@dataclass(frozen=True)
class MediaInfo: duration: float | None; audio: tuple[AudioTrack, ...]; subtitles: tuple[SubtitleTrack, ...]
class MediaError(Exception): ...
class NotExtractable(MediaError): ...
def probe(path: Path, *, timeout: float = 30) -> MediaInfo
def extract_text(path: Path, track: SubtitleTrack, dest_dir: Path, *, timeout: float = 300) -> Path
```
`index` is the absolute stream index. `language` is the raw tag; `und` and a missing tag are both `None`.

- [ ] **Step 1: Write failing tests:**
  - `test_probe_reports_tracks_and_flags`: MKV with English default audio, Swedish audio, Spanish SRT, forced English SRT, HI English SRT, untagged ASS; every field equals what was generated.
  - `test_image_track_is_not_text`: PGS gives `is_text is False` and an unknown codec gives `None`; `extract_text` raises `NotExtractable` and leaves `dest_dir` empty.
  - `test_extracts_the_requested_track`: with three SRT tracks, extracting the second returns the second's cue text and times within 0.002 s.
  - `test_ass_keeps_its_format`: result suffix is `.ass` and style names survive.
  - `test_mp4_text_extracts_as_srt`: `mov_text` gives `.srt` with matching text.
  - `test_video_without_subtitles_or_audio`: both tuples empty.
  - `test_awkward_filenames`, parametrized: `Amélie's "cut".mkv`, `-dash.mkv`, `a:b.mkv`, `日本 (2001).mkv`.
  - `test_corrupt_file_raises_media_error`: 4 KB of random bytes.
  - `test_source_file_is_unchanged`: SHA-256 and mtime are the same after probe and extract.
- [ ] **Step 2:** Run; expect import failure.
- [ ] **Step 3:** Implement. Pass inputs as `file:` plus the absolute path, so dashes and colons are safe. Copy SRT, ASS and WebVTT; convert only `mov_text`, to SRT. Cap probe output at 10 MB.
- [ ] **Step 4:** Run; expect pass. Commit "Add media probing and text subtitle extraction".
- [ ] **Step 5: Checkpoint 1.** `/multi-review --codex` over Tasks 1 and 2; fix and commit.

### Task 3: Language detection

**Files:** `backend/src/submon/language.py`, `backend/tests/test_language.py`

**Interfaces produced:**
```python
class Reason(StrEnum): DETECTED; TOO_SHORT; LOW_CONFIDENCE; MIXED; UNREADABLE
@dataclass(frozen=True)
class Thresholds: min_chars: int = 200; min_confidence: float = 0.8; mixed_share: float = 0.1
@dataclass(frozen=True)
class LanguageResult: language: str | None; reason: Reason; confidence: float | None; runner_up: str | None; chars: int
def decode(content: bytes) -> str | None
def dialogue_text(content: bytes) -> list[str] | None     # one cleaned string per cue
def detect_language(content: bytes, thresholds: Thresholds = Thresholds()) -> LanguageResult
```
`language` is a bare two-letter code (`nb` for Bokmål) and is `None` unless `reason` is `DETECTED`.

- [ ] **Step 1: Write failing tests:**
  - `test_detects_owner_languages`: 200 cues of `en`, `es`, `sv` give that language and `DETECTED`.
  - `test_short_and_forced_samples_are_unknown`: 3 cues give `None`, `TOO_SHORT`.
  - `test_mixed_file_is_flagged`: 100 English then 100 Spanish cues give `None`, `MIXED`; alternating bilingual cues give the same.
  - `test_windows_1252_spanish`: encoded as cp1252, `decode` equals the original text and detection gives `es`.
  - `test_utf16_and_bom`: both decode with no BOM left in the text.
  - `test_markup_does_not_count_as_dialogue`: ASS override tags, `<i>`, `[DOOR SLAMS]`, `♪` and URL lines are gone from `dialogue_text`.
  - `test_unreadable`: random bytes and empty input give `None`, `UNREADABLE`.
  - `test_never_returns_region`: no result contains `-`.
- [ ] **Step 2:** Run; expect import failure.
- [ ] **Step 3:** Implement. Decode by BOM, then strict UTF-8, then a chardet guess. Load Lingua with **all** languages, since restricting it to the configured ones would force wrong answers. For mixed content, detect over windows of about 300 characters and flag when confident windows of a second language reach `mixed_share`; test alternating cues by also comparing odd and even cues.
- [ ] **Step 4:** Run; expect pass. Commit "Add subtitle language detection".

### Task 4: Language benchmark

**Files:** `spike/bench_language.py`, `spike/results/language.json`

**Interfaces consumed:** `detect_language`, `Thresholds`.

- [ ] **Step 1:** Read Tatoeba's current licence page and record licence, URL and date in the results file. If it does not permit this use, stop and choose another open corpus.
- [ ] **Step 2:** Download the sentence exports for `eng spa swe dan nob por ita fra deu` to `spike/cache/`. Split sentences by a hash of their id into calibration and evaluation halves.
- [ ] **Step 3:** From each half build, per language, 200 samples each of: full-length (300 sentences), short (5), forced-like (15), markup-heavy (300, with tags and sound cues). Add 100 mixed samples per pair and bilingual layout (six layouts) for `en+es`, `en+sv`, `sv+da`, `sv+nb`. Wrap all as SRT.
- [ ] **Step 4:** Choose thresholds on the calibration half only, giving zero wrong labels on full-length EN/ES/SV with the lowest unknown rate. Set them as the `Thresholds` defaults.
- [ ] **Step 5:** Report on the evaluation half: correct, wrong and unknown counts per language and sample type, the full confusion table for `sv/da/nb`, time per file and peak memory. Print PASS or FAIL for "zero wrong labels on full-length EN/ES/SV".
- [ ] **Step 6:** Rerun `uv run pytest tests/test_language.py`. Commit "Calibrate language detection against an open corpus".
- [ ] **Step 7: Checkpoint 2.** `/multi-review --codex` over Tasks 3 and 4; fix and commit.

### Task 5: Sync against a subtitle reference

ffsubsync reports no normalized confidence, and its own guard rejects only negative scores, so SubMon measures agreement itself.

**Files:** `backend/src/submon/sync/{__init__,engine,confidence,service}.py`, `backend/tests/gen/timing.py`, `backend/tests/test_sync.py`

**Interfaces produced:**
```python
# gen/timing.py
def shift(cues, seconds) -> list[Cue]
def scale(cues, factor) -> list[Cue]
def cut(cues, at: float, seconds: float) -> list[Cue]     # cues after `at` move by `seconds`
def start_errors(content: bytes, truth: list[Cue]) -> list[float]
# sync/service.py
class ReferenceKind(StrEnum): SUBTITLE; AUDIO
class Verdict(StrEnum): ALREADY_SYNCED; CORRECTED; REFUSED
@dataclass(frozen=True)
class Reference: path: Path; kind: ReferenceKind
@dataclass(frozen=True)
class SyncThresholds: min_confidence: float; tolerance: float; min_cues: int = 20; min_coverage: float = 0.5; split_gain: float = 0.05; split_section_gain: float = 0.3
DEFAULTS: dict[ReferenceKind, SyncThresholds]             # tolerance 0.1 subtitle, 0.3 audio
@dataclass(frozen=True)
class SyncResult: verdict: Verdict; reference: ReferenceKind; confidence: float | None; offset: float | None; scale: float | None; split: bool; content: bytes | None; reason: str
def check_sync(subtitle: Path, reference: Reference, *, thresholds: SyncThresholds | None = None, timeout: float = 600) -> SyncResult
```
`content` is set only for `CORRECTED`.

- [ ] **Step 1: Write failing tests**, using 400 English cues and a Swedish reference from `translate_cues`:
  - `test_corrects_constant_offset`, parametrized -45, -10, 2, 10, 45 s: `CORRECTED`, median absolute residual at most 0.2.
  - `test_corrects_framerate_drift`, factors 25/23.976 and 23.976/25: same limit.
  - `test_corrects_mid_file_cut`: 8 s cut halfway; median residual at most 0.5 on each side; `split is True`.
  - `test_leaves_synced_subtitle_alone`: `ALREADY_SYNCED`, `content is None`.
  - `test_refuses_wrong_episode`: cues from another seed; `REFUSED`, `content is None`.
  - `test_refuses_sparse_subtitle`: 10 cues; `REFUSED`, reason mentions too few cues.
  - `test_keeps_ass_styling`: corrected ASS keeps its style names and override tags.
  - `test_inputs_and_their_folder_are_untouched`: names, hashes and mtimes in both input folders are the same afterwards.
  - `test_engine_timeout_is_a_refusal`: `timeout=0.001` gives `REFUSED`.
- [ ] **Step 2:** Run; expect import failure.
- [ ] **Step 3:** Implement `engine.py`: run ffsubsync as a subprocess in a temporary directory. ffsubsync can write files beside its reference, so link inputs into that directory and never pass original paths. Derive offset and scale by a linear fit of output cue starts against input cue starts.
- [ ] **Step 4:** Implement `confidence.py`: `speech_mask(cues, duration) -> numpy.ndarray` at 100 Hz and `agreement(a, b) -> float` as the Pearson correlation over the shared span. Then `service.py`: check cue count, run a single-offset pass, run a second pass with `--split-penalty` and accept it only if agreement improves by `split_gain`, refuse below `min_confidence`, and return `ALREADY_SYNCED` when no cue moves more than `tolerance`.
- [ ] **Step 5:** Run; expect pass. If a case cannot meet its limit, mark it `xfail(strict=True)` with the measured value in the reason; Task 6 records it. Commit "Add subtitle sync with refusal of weak matches".

### Task 6: Audio reference and sync benchmark

**Files:** `backend/tests/gen/speech.py`, `backend/tests/test_sync_audio.py`, `spike/bench_sync.py`, `spike/results/sync.json`; modify `sync/engine.py`, `sync/confidence.py`, `sync/service.py`

**Interfaces**
- Consumes: Task 5's interface, unchanged.
- Produces: `def speak(cues: list[Cue], language: str, path: Path) -> list[Cue]`, which writes a WAV and returns cues whose ends match the spoken audio.

- [ ] **Step 1: Write failing tests** with 10 minutes of espeak-ng speech in an MKV: a 5 s offset is corrected with median residual at most 0.5; an already synced file is not moved by more than 0.3; a wrong episode is `REFUSED`; a video with no audio is `REFUSED` with that reason; the media folder is untouched.
- [ ] **Step 2:** Implement. Get the engine's own speech signal with `--serialize-speech` from inside the temporary directory, and use it as the mask for `agreement`. First check that voice detection marks 50 to 110% of the truly spoken time; if espeak-ng fails that, switch the generator to Piper and note it.
- [ ] **Step 3:** Run; expect pass, with the same `xfail` rule as Task 5. Commit "Support audio as a sync reference".
- [ ] **Step 4:** Write `bench_sync.py`. Cells are error type (offset, drift, cut, none, wrong episode) by reference kind; 40 seeds per subtitle cell and 10 per audio cell. Pick each kind's `min_confidence` on separate calibration seeds, then report on the rest: median and worst residual, false-fix count, wrongly refused count, runtime, bytes read.
- [ ] **Step 5:** Print PASS or SUGGEST-ONLY per cell against the design's criteria and save the results. Do not add another engine. Commit "Benchmark sync accuracy and refusal".
- [ ] **Step 6: Checkpoint 3.** `/multi-review --codex` over Tasks 5 and 6; fix and commit.

### Task 7: Provider interface and fake

**Files:** `backend/src/submon/providers/{__init__,base}.py`, `backend/tests/fakes.py`, `backend/tests/test_provider_contract.py`

**Interfaces produced:**
```python
class MediaKind(StrEnum): MOVIE; EPISODE
@dataclass(frozen=True)
class VideoQuery: kind: MediaKind; title: str; file_name: str; year: int | None = None; season: int | None = None; episode: int | None = None; size: int | None = None; imdb_id: str | None = None; tvdb_id: str | None = None
@dataclass(frozen=True)
class Candidate: provider: str; id: str; language: str; release: str | None; hearing_impaired: bool | None; forced: bool | None; matches: frozenset[str]; handle: object = field(repr=False, compare=False)
@dataclass(frozen=True)
class Capabilities: media: frozenset[MediaKind]; languages: frozenset[str]; reports_region: bool; needs_credentials: bool
@dataclass(frozen=True)
class Quota: remaining: int | None; limit: int | None; resets_at: datetime | None
class FailureKind(StrEnum): TRANSIENT; RATE_LIMIT; AUTH; PERMANENT
class ProviderFailure(Exception): kind: FailureKind; retry_after: float | None
class ProviderAdapter(Protocol):
    id: str
    capabilities: Capabilities
    def search(self, video: VideoQuery, languages: frozenset[str], *, timeout: float) -> list[Candidate]: ...
    def fetch(self, candidate: Candidate, *, timeout: float) -> bytes: ...
    def quota(self) -> Quota | None: ...
```
Languages are BCP 47 strings. An empty list means "searched, nothing found"; every failure raises.

- [ ] **Step 1:** Write `contract_checks(adapter, video, languages)` with failing tests against `FakeProvider(candidates, failure=None)`: results only in requested base languages; no match returns `[]`; each `FailureKind` propagates with `retry_after`; `fetch` returns non-empty bytes; `repr(candidate)` contains no handle; unsupported media kind returns `[]` without a call.
- [ ] **Step 2:** Run, implement both files, run again; expect pass. Commit "Define the provider interface with a fake provider".

### Task 8: Subliminal adapter

Two behaviors in Subliminal 2.8.0 break SubMon's rules and must be corrected here. Its Gestdown provider catches HTTP errors and returns an empty list. Its Subtis provider labels each result with whichever Spanish region was requested.

**Files:** `backend/src/submon/providers/subliminal_adapter.py`, `backend/tests/test_subliminal_adapter.py`

**Interfaces**
- Consumes: Task 7.
- Produces: `def subvault() -> ProviderAdapter`, `def subtis() -> ProviderAdapter`, `def opensubtitles_com(*, api_key: str, username: str, password: str, vip: bool = False) -> ProviderAdapter`, with ids `subvault`, `subtis`, `opensubtitlescom`.

- [ ] **Step 1: Write failing tests** with HTTP stubbed by `responses` and hand-written payloads:
  - `test_subvault_uses_new_address`: requests go to `https://api.subvault.tv`.
  - `test_server_error_is_not_no_results`, parametrized over adapters: 503 is `TRANSIENT`; 429 with `Retry-After: 30` is `RATE_LIMIT` and 30.0; 401 is `AUTH`; 404 on search is `[]`.
  - `test_connection_error_and_timeout_are_transient`.
  - `test_malformed_json_is_permanent`.
  - `test_subtis_never_invents_a_region`: request `es-419`, candidate language is `es`.
  - `test_regional_request_searches_generic_spanish`: `es-419` and `es-ES` each search Spanish once and return `es`.
  - `test_subtis_ignores_episodes` and `test_subvault_ignores_movies`: `[]` and zero HTTP calls.
  - `test_download_limit_is_rate_limit` for OpenSubtitles.com.
  - `test_vip_uses_vip_address`: `vip=True` sends requests to `https://vip-api.opensubtitles.com`.
  - `test_secrets_do_not_leak`: API key and password appear in no log record, exception text or `repr`.
  - Task 7's `contract_checks` for each adapter.
- [ ] **Step 2:** Run; expect import failure.
- [ ] **Step 3:** Implement. Subclass Subliminal's provider classes, and install a session response hook that raises `ProviderFailure` for every 4xx or 5xx except 404, which gets past the swallowed exceptions. Build `Movie` and `Episode` objects directly from `VideoQuery`; never let Subliminal open a file. Identify as `SubMon v0.1` in the User-Agent.
- [ ] **Step 4:** Run; expect pass. Commit "Add Subliminal-backed provider adapters".

### Task 9: Live provider probe

**Files:** `spike/probe_providers.py`, `docs/decisions/provider-capabilities.md`, `backend/.env.example`

**Interfaces consumed:** Task 8's factories.

- [ ] **Step 1:** Write the script: `--provider NAME`, credentials from `backend/.env` only, and a request counter saved in `spike/cache/` that refuses to exceed the Global Constraints limits across runs. Print and save responses with credentials, tokens and account names removed.
- [ ] **Step 2:** Run for `subvault` (Breaking Bad S01E01; `en`, `es`, `sv`) and `subtis` (The Matrix, 1999; `es`). If the renamed SubVault address fails, record that and try the old one within the same limit.
- [ ] **Step 3:** If `.env` has keys, run OpenSubtitles.com: the languages endpoint, one search each for `es` and `sv`, one download, and quota. The owner has a VIP account (1,000 downloads a day): use `vip=True` and confirm the reported limit. Record whether raw language codes separate Latin American from European Spanish, since Subliminal's own list does not.
- [ ] **Step 4:** For SubDL, if a key exists, make plain documented requests for `es` and `sv` and record parameters, language codes, limits and archive format. The site refuses automated reads of its documentation, so ask the owner to paste the API page if it is needed. Do not work around the block.
- [ ] **Step 5:** Write `provider-capabilities.md`, one table per provider: address, authentication, limits, media kinds, Swedish, Spanish variants, HI and forced flags, terms on third-party apps. Mark each cell **verified live**, **documented** or **unknown**, with the date. Without keys, those rows stay documented or unknown and the task still completes.
- [ ] **Step 6:** Search the diff for secrets, then commit "Record provider capabilities".
- [ ] **Step 7: Checkpoint 4.** `/multi-review --codex` over Tasks 7 to 9; fix and commit.

### Task 10: Safe file operations

**Files:** `backend/src/submon/files/{__init__,primitives,journal,service}.py`, `backend/tests/test_files.py`

**Interfaces produced:**
```python
# primitives.py
@dataclass(frozen=True)
class Fingerprint: size: int; sha256: str
def fingerprint(path: Path) -> Fingerprint
def move_no_replace(source: Path, target: Path) -> str    # returns the method used: "renameat2" or "link"
class FileOpError(Exception): ...
class TargetExists(FileOpError), FingerprintMismatch(FileOpError), OutsideRoot(FileOpError), UnsafeName(FileOpError), RollbackConflict(FileOpError), UnsupportedFilesystem(FileOpError): ...
# journal.py
class State(StrEnum): PLANNED; STAGED; ORIGINAL_MOVED; PUBLISHED; COMMITTED; ROLLED_BACK; FAILED
class Kind(StrEnum): CREATE; RENAME; REPLACE
@dataclass(frozen=True)
class Operation: id: str; kind: Kind; state: State; target: str; source: str | None; backup: str | None; staged: str | None; before: Fingerprint | None; after: Fingerprint | None; at: str
class Journal:
    def __init__(self, directory: Path) -> None: ...
    def save(self, op: Operation) -> None: ...
    def get(self, op_id: str) -> Operation: ...
    def unfinished(self) -> list[Operation]: ...
# service.py
class FileService:
    def __init__(self, root: Path, journal: Journal, *, on_step: Callable[[State], None] = lambda _: None) -> None: ...
    def create(self, target: Path, content: bytes) -> Operation: ...
    def rename(self, source: Path, target: Path, expected: Fingerprint) -> Operation: ...
    def replace(self, target: Path, content: bytes, expected: Fingerprint) -> Operation: ...
    def rollback(self, op_id: str) -> Operation: ...
    def recover(self) -> list[Operation]: ...
```

Rules the tests pin:
- Save and fsync the journal state **before** the filesystem change it describes; call `on_step` after the save and again after the change.
- Staged files and backups sit in the target's own folder as `.submon-<id>.tmp` and `.submon-<id>.bak`, so moves never cross filesystems.
- `replace` moves the original to the backup, re-checks the backup's fingerprint, then publishes. A mismatch puts the original back.
- Allowed target extensions: `.srt .ass .ssa .vtt .sub .sup .idx`.
- `move_no_replace` tries `renameat2(RENAME_NOREPLACE)`, then hard link plus unlink, then raises `UnsupportedFilesystem`. It never falls back to a plain rename, which would overwrite.

- [ ] **Step 1: Write failing tests:**
  - create, rename and replace each give the expected files and `COMMITTED`; rollback restores the exact starting bytes and names.
  - `test_create_and_rename_refuse_existing_target`, including identical bytes and a dangling symlink at the target: `TargetExists`, target unchanged.
  - `test_changed_file_is_refused` for rename and replace: `FingerprintMismatch`, nothing changed.
  - `test_rollback_conflict`: a later edit, or a new file at the old name, gives `RollbackConflict` and is preserved.
  - `test_paths_outside_root`: `..`, an absolute path elsewhere, and a symlinked folder leading out all raise `OutsideRoot`.
  - `test_video_files_are_never_targets`: `.mkv` as source or target raises `UnsafeName`.
  - `test_missing_folder_is_refused_not_created`.
  - `test_disk_full_while_staging`: patched `os.write` raises `ENOSPC`; no temporary file remains, original intact, state `FAILED`.
  - `test_both_move_methods`: the full suite above passes with `renameat2` forced off.
  - `test_unsupported_filesystem`: both methods failing with `EPERM` or `EINVAL` raises and changes nothing.
- [ ] **Step 2:** Run; expect import failure.
- [ ] **Step 3:** Implement; journal entries are one JSON file per operation, written by temporary file, fsync and `os.replace`, with a folder fsync.
- [ ] **Step 4:** Run; expect pass. Commit "Add no-overwrite file operations with rollback".

### Task 11: Crashes and concurrent writers

**Files:** `backend/tests/{crash_child.py,test_files_crash.py}`; modify `files/service.py`

**Interfaces consumed:** Task 10, unchanged.

- [ ] **Step 1: Write failing tests:**
  - `test_kill_at_every_step`, for each kind and each `on_step` call: a child process sends itself `SIGKILL` there. After `recover()` in a new process, the folder holds either exactly the starting files or exactly the finished result, no `.submon-*.tmp` remains, and the journal entry is `COMMITTED`, `ROLLED_BACK` or `FAILED`.
  - `test_recover_twice_changes_nothing`, and killing `recover()` itself partway, then recovering again.
  - `test_kill_during_rollback`: same guarantee.
  - `test_recovery_preserves_foreign_files`: a different file placed at the target while the process was dead survives, and the original stays available as the backup.
  - `test_race_to_create`: 16 processes create the same target 50 times over; exactly one wins each round and its bytes are intact.
  - `test_race_replace_against_editor`: another process rewrites the file throughout; no version seen by either side is lost without a backup.
- [ ] **Step 2:** Run; implement `recover()` until they pass. Recovery decides from fingerprints of what is on disk, not from the state name alone.
- [ ] **Step 3:** Run the file with `TMPDIR` on ZFS, then on tmpfs; record both. Commit "Recover file operations after crashes".

### Task 12: Filesystem check for unRAID

unRAID has no built-in Python, so the check runs in a container and carries the real `submon/files` code.

**Files:** `spike/{fs_check_main,build_fs_check}.py`, `docs/unraid-filesystem-check.md`, `backend/tests/test_fs_check.py`

- [ ] **Step 1: Write failing tests:** the built `fs_check.pyz` exits 0 on an empty temporary folder and leaves it empty; exits 2 and touches nothing when the folder is not empty or is missing; prints one JSON report with filesystem type, move method, and pass or fail for create, rename, replace, rollback, kill-and-recover, and race.
- [ ] **Step 2:** Implement with `zipapp`, bundling only `submon/files` and the entry script.
- [ ] **Step 3:** Run it on ZFS and tmpfs, saving to `spike/results/filesystems.json`.
- [ ] **Step 4:** Write the guide: make an empty folder on a user share, run one `docker run --rm --network none` command with `python:3.14-slim`, paste back the JSON. State that it touches only that folder. Commit "Add standalone filesystem check".
- [ ] **Step 5: Checkpoint 5.** `/multi-review --codex` over Tasks 10 to 12; fix and commit.

### Task 13: Decision record and stage 1 outline

**Files:** `docs/decisions/0001-technical-spike.md`, `docs/stage-1-outline.md`; modify `docs/03-ARCHITECTURE.md` where a finding contradicts it

- [ ] **Step 1:** Write the decision record. For each of the five questions: answer, evidence with sample size and a link to its results file, pass or miss against the design's criteria, and what stays unproven. State plainly that sync audio was synthetic and that unRAID is untested unless the owner ran the check.
- [ ] **Step 2:** Add exact versions from `uv.lock`, and a licence table for every runtime dependency read from its installed metadata. Include the FFmpeg audit plan: which build the Docker image will ship, its configure flags, and whether that makes it LGPL or GPL.
- [ ] **Step 3:** Write the stage 1 outline: tables, keys and indexes for roots, files, tracks, detected language, scans and jobs; migration approach; scan checkpoints; and how each finding changes the design. No code.
- [ ] **Step 4:** Commit "Record stage 0 findings".
- [ ] **Step 5: Stage review.** `/multi-review --codex` over `main..stage-0`; fix all but nitpicks; confirm CI passes on the final commit.
- [ ] **Step 6:** Present the results to the owner, misses first, and ask whether to merge.
