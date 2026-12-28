# Delivery plan and verification

## Working practice

Use incremental vertical slices, test-driven core logic, Git commits after verified milestones. This is a specification handoff, not functioning code. The owner wants to run this on a large NAS library; do not use real files for destructive tests. Use generated tiny, lawful synthetic videos with known streams and original sample subtitle text, temporary paths and stub providers. No music or real third-party media is needed. Make development fixtures deterministic. Run `/multi-review --codex` at every logical checkpoint and at the end of every stage; fix all but nitpicks before moving on. Choose actual dependency versions and inspect compatibility/licensing before distribution.

### 0: Technical spike (no external write)
- Inspect Subliminal's current public API, supported provider capabilities and dependencies. Prove provider abstraction with fake adapter; optional manually authorized live metadata/auth probe for a configured provider. No mass searches/downloads.
- Generate test containers with audio, embedded text subtitle tracks and multiple tags; probe and extract to temporary folder, evaluate FFmpeg distribution details.
- Prove language detector can recognize EN/ES/SV, distinguish unknown/mixed/short samples, preserve region unknown and measure false positive behavior. Explicitly test other languages.
- Prove subtitle sync on synthetic files with known timing errors, using both an embedded-subtitle reference and an audio reference; measure how reliably bad alignments are refused.
- Prove no-clobber publish and rollback on supported Linux filesystem; document NAS/network caveats. Plan scan/queue schema, migrations, dev/test CI.
- Gate: decision record (dependency versions/constraints + limits + license audit plan), test fixture generation, no real media modifications.

### 1: Inventory and profiles, read-only first
- Bootstrap monorepo, Docker with appdata and read-only roots, health, initial setup/auth, migrations.
- Scanner with generation/health/checkpoints, incremental stat/probe cache, external file discovery and baseline filename classification. Metadata from filesystem, manual correction. All I/O bounded.
- Deterministic profile evaluator and coverage rollups, profile editor/preview and effective assignment source. One profile picked for many titles at once, after a preview of the impact. Local content-language detector with per-file evidence. Read-only audit page incl. unknown languages, safe rename suggestions (dry-run only; applying them is stage 3).
- UI real API: overview, movie/series list/inspector, coverage atlas, missing reasons, job events. Initial dark and light design, filters.
- Gate: synthetic corpus yields correct statuses, no writes to media, absent root does not delete inventory, changed/replaced versions re-index, deleted subtitles disappear only after successful scan, incremental rescan mostly cache hits. User can use app as auditor on read-only mounted NAS.

### 2: Find and download, with sync
- Safe file operation service first, complete and shared by every later write: no-clobber publish, file identity revalidation, operation journal, startup recovery, rollback, explicit per-root write authorization. No separate download-only write path.
- Minimal persistent job queue (restart-safe, dedupe, cancel, retry/backoff) used even by a single manual search.
- Provider adapters: OpenSubtitles.com, SubVault and Subtis through Subliminal; SubDL through an original adapter against its documented API. Explicit credentials, capabilities, quotas and health. Provider errors and no matches distinct.
- Manual search per title/requirement, candidate comparison and reasoned scoring. An unlabeled local file whose detected language may satisfy the requirement is shown before a search is offered.
- Local text extraction from embedded tracks when requested, with no video changes; image subtitles are not converted to text.
- Subtitle sync (see 03-ARCHITECTURE) on new downloads and on request for one existing subtitle.
- Provider statistics recorded from the first search (see 01-PRODUCT).
- Gate: a movie on disk and in the media server but unknown to Sonarr and Radarr can be found, searched, downloaded, sync-checked and rolled back. Collisions, interrupted writes, missing roots, restart, file changed after preview, rollback conflict and malicious path/archive fixtures lose no content and never modify a video. Fake-provider integration tests, then an owner-authorized small live test. Quotas respected and stale jobs rejected.

### 3: Bulk repairs
- Bulk repair plan built on the stage 1 detector evidence, applied through the stage 2 file service. Per-file evidence, subset selection, resumable apply, bulk rollback, export manifest.
- Bulk sync check/fix of existing subtitles, bounded I/O, opt-in per scope. External upload/validation.
- Gate: stage 2 safety fixtures repeated at batch scale, including interruption mid-batch and partial rollback. Temp tree first, then an opt-in pilot on a limited real subset only with owner approval.

### 4: Automation and connections
- Automatic search, disabled by default: priority, fairness, per-provider limits, pause, supersede. Once on, it should need no attention:
  - It begins about 15 minutes after a file stops changing. Without a good result it tries again, often at first and then less often.
  - It looks first at what is there. Media servers and other programs fetch subtitles too, so each new file beside a video is judged by its language and its timing, and something is downloaded only when it is missing or bad. No file of another program is replaced or removed without permission.
  - Subtitles that a media server fetched can be in its own storage instead of beside the video: always in Plex, by a setting of the library in Emby and Jellyfin. SubMon does not see these from the disk. So it asks the server which subtitles it has, judges language and timing where the server hands out the text, and shows such a one as being only in that server. It counts as not missing when both are right. What each of the three servers hands out is to be tried first. The guide says that it is simplest to let only one program download.
  - It has a daily limit of its own, below that of the account, so that downloads by hand are always possible.
  - When very many files are new at once, it asks before it begins.
- Tell the media server about new subtitles, and optional Sonarr/Radarr import hints. The core stays fully functional without Sonarr and Radarr, and removing a title from a manager changes nothing in SubMon.
- Gate: restarts do not duplicate writes, quotas respected, integration loss or path mismatch leaves the inventory correct.

### 5: Production usability
- Saved views, profile assignment by rules (genre, tag, audio) and for seasons, advanced policies, historical coverage snapshots, notifications, backup/restore, logs/support bundle.
- Responsive testing and accessibility, stable API and docs. Docker release with reproducible pinned deps, migrations and restore procedures. unRAID template and integration guides.
- Gate: full scale synthetic load, UI correctness and security review, verified restore and rollback. Pilot limited library, then read-only full scan, review findings, explicitly enable selected recovery and automation only when comfortable.

## Tests (minimum acceptance suites)

| Area | Key cases |
| --- | --- |
| Scanner | cold scan, unchanged scan cache, exact/new file path, rename, replacement, subtitle add/delete, nonmatching old sidecar, multi-video title, long TV season, multi-episode file, symlink loop, duplicate root, root unmounted, unreadable subtree, cancelled/partial scan, event lost, process restart |
| Parsing | multilingual filename tags (en/eng/es/es-419/es-ES/sv/swe), forced/SDH/HI, malformed input, unknown tags, non-text image tracks, mixed text, empty/truncated file, encoding fallback, ambiguous sidecar association |
| Profiles | ALL/ANY/optional, region fallback, generic ES, audio condition & unknown, source/format restrictions, forced vs full, inheritance conflict, stale changes, N/A denominator, both-source no double count, no eligible media |
| Repair | dry-run no writes, no-target overwrite, hash mismatch, mutation while plan open, source path traversal, symlink escape, concurrent operations, crash recovery, rollback conflict, existing unknown backup preserved, never touches video |
| Sync | constant offset, framerate drift, mid-file cut, already in sync, wrong episode, sparse dialogue, embedded reference in another language, no usable reference, low confidence refused, original recoverable |
| Provider | stub search/rank/error classes, auth failure, timeout, known/unknown quota, retry-after, rate limits and deduplication, malicious archive/input, superseded media, candidate no language metadata, manual override audit |
| Queue & storage | transaction constraints, lease reclaim, cancellation, restart, priority fairness, rollup reconciliation, backup consistent restore, migration tests |
| API/UI | auth and mutation guards, filters/pagination, real progress, profile preview, drill-down correctness, empty/error/partial results, keyboard, accessible chart legends/cells, tablet/mobile inspector, actual API contract |
| Integrations | no Sonarr or Radarr installed, media server unreachable or replaced, removed manager title but present on disk, path mapping mismatch, library root stale; core remains correct |

## Initial non-binding engineering targets (measure on representative hardware)

Synthetic load: 50k+ versions / 150k+ requirement instances / 200k+ detected tracks; aim for 100k version headroom. Generate metadata fixtures for scale, avoid spinning up actual 50k video files unless necessary for specific scan tests.

- No FFprobe calls for unchanged, successfully parsed video versions on routine reconciliation, except explicit forced probe or parser version change.
- Cold discovery scales with files. Expose throughput, queue, elapsed time and cache hit rate. No promises about scan time on spinning disks/NFS; tune concurrency on user hardware.
- Warm overview p95 target <500 ms, common filtered lists p95 <750 ms on local appdata, documented test hardware and dataset. Add rollups/indexes before raising concurrency. Initial frontend interaction appears within ~1s on LAN after assets cached; verify real timings, not fake data.
- Default modest I/O (e.g. 2–4 media probe workers configurable per root) and independent bounded text detection/provider worker counts. Measure CPU/RSS and disk impact. No unbounded process or task fan-out.
- All jobs persistent, restart resumable, no unreconciled duplicate sidecar writes. Manual operations preserve before state where feasible. Test safety gates before scaling.
- Include baseline metrics report, benchmark script and acceptance evidence. Treat any unmet target as documented work, not a claim of success.

## Risks and decisions to validate

- Current Subliminal provider support may differ by release; start with capability spike and do not promise parity with Bazarr. Regional code support, scoring and provider-specific API auth need validation.
- NAS mount semantics, inconsistent mtimes/inodes, path length and file permission differences. Detect mount loss safely, conservative no-clobber and journal.
- Media identity reliability for nonstandard filenames, split cuts and multi-episode tracks. Permit manual corrections. No metadata-service dependency.
- Conditional profile resolution/aggregation can be complex; write pure evaluator tests before UI; group-level coverage must match actual rules.
- Language confidence calibration, short texts and generic vs regional Spanish; no forced classification. Unknown is legitimate.
- FFmpeg extraction image-vs-text, binary redistribution and codecs/format conversion. Verify supported formats and licenses.
- Quotas cap real recovery pace; do not estimate completion without known rates. Respect authorized usage.
- Distinguish profile-driven repairs from recovery of lost bytes; backups are the only route for overwritten files that do not exist elsewhere.
- Security threat model: untrusted subtitle contents, archives, filenames, external responses, metadata paths, credentials and public exposure. Test and document mitigations.
