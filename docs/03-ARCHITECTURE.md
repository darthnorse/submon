# Technical architecture

## Proposed stack and boundaries

- Python 3.14, FastAPI, Pydantic and SQLAlchemy/Alembic.
- SQLite WAL on local persistent appdata, foreign keys, transactions and busy timeout, short write transactions, single logical writer for operations-heavy paths. No DB on SMB/NFS; backups via consistent SQLite backup API. Support migration to PostgreSQL later if necessary, not a v1 requirement.
- React/TypeScript, Vite, TanStack Query/Table or equivalent; actual API data, URL-addressable filters, virtualization where needed, accessible UI primitives, CSS variables/themes. Avoid starting with a generic dashboard starter UI.
- FFprobe JSON for inventory; FFmpeg or compatible native extractor for safe text extraction. Use process arguments, no shell string interpolation.
- Subliminal adapter for subtitle search and matching; evaluate guessit/knowit/babelfish compatibility and licenses. Lingua for local detection, pysubs2 for formats it supports; optional file watcher plus periodic scan. No assumption a specific advertised provider works today.
- One deployable Docker image serving frontend plus API and supervised worker loop; workers are separate logical role(s) and bounded. No Redis/Celery dependency required initially. Choose a persistent DB-backed queue; keep extensibility for separate workers. Use non-root service user; controlled UID/GID, least privilege, support NAS volume permissions and Linux amd64 initially (arm64 after smoke tests).
- Intended MIT licensing for new SubMon code. Do not copy GPL Bazarr provider implementations into an MIT codebase. Inventory dependency/component licenses, multimedia binary distribution terms, and provider terms before release; confirm packaging obligations.

```mermaid
flowchart TD
    UI[React UI] --> API[FastAPI]
    API --> DB[(SQLite WAL)]
    FS[Configured roots] --> SCAN[Incremental scanner]
    SCAN --> PROBE[FFprobe / external matching]
    PROBE --> DB
    OPT[Optional metadata integrations] --> DB
    DB --> EVAL[Pure profile evaluator]
    EVAL --> QUEUE[Persistent job queue]
    QUEUE --> WORK[Bounded workers]
    WORK --> PROVIDER[Subliminal provider adapters]
    WORK --> ACTION[Safe file operation service]
    ACTION --> FS
    ACTION --> DB
    ACTION --> AUDIT[Audit journal]
    API --> EVENTS[Progress / SSE]
```

## Filesystem-first inventory

- Roots have durable root_id, mount path, display name, media type, classification rules, exclude patterns, write intent, priority and health. Path comparisons use configured filesystem semantics. Store normalized relative paths, not opaque Sonarr/Radarr path strings.
- Discover video extensions/configured media types via bounded directory traversal; skip hidden/temp/partial downloads, recycle bins, sample files and user exclusions. Do not treat absent root or permission-denied subtree as deletion. Detect mount unavailability/suspicious count drops; preserve last-known inventory and suspend writes/searches for that root until reconciled.
- Default not to follow symlinks out of allowed roots; detect loops and duplicate roots. For nested roots/hardlinks, preserve logical path relationships, prevent double enumeration and conflicting writes; avoid assuming inode numbers stable across NAS/overlay filesystems.
- Track path, file size, nanosecond timestamp when available, device/inode where trustworthy, scan generation, media fingerprint/version. Cheap stat checks detect unchanged candidates. On initial discovery, changed media or explicitly forced scan, probe media; use partial content hash optionally when metadata identity insufficient. Provider-specific hashes computed lazily and cached, not full-content hashes by default.
- Watcher events are hints only: coalesce, debounce until stable size/time, enqueue targeted scans; periodic reconciliation handles missed events and remote mounts. Changed directories and subtitle state need independent checks even when video unchanged. No reliance on Plex or Radarr import events; optional notifications just expedite scan.
- Scan generations commit small batches, durable progress checkpoints and cancellation. Reconcile tombstones only after successful full enumeration of that scope. Never use a partial/failed scan to mark unseen paths deleted. Queue stale versions invalidated when media replaced. No automatic removal of orphan subtitle files.
- The owner can have the folders of one title scanned. Such a scan marks only files in these folders as gone, and does not ask when many are, as the owner knows what became of them. The checks of whether the disk is there are the same. It never stands for a whole scan, neither for the schedule nor as the last complete one. A subtitle that is as it was before its video was replaced is pointed out, until its timing was checked or it is replaced too.
- Media classification: the media server decides, matched by file path; names are not parsed to identify videos. Persist uncertain identity and review status rather than guessing. Support multiple cuts, releases, multi-episode files, specials; manually fix identification. Store actual version identities independent of logical movie/series records. Use matching basenames for external tracks and allow explicitly configured sidecar folder; ambiguous attachments require review. Avoid associating old release sidecars with a new release solely on title.
- On each path update, update file_version and invalidate embedded parse cache/old search fingerprint if changed; retain audit and last-seen info. On unchanged paths, do not re-run FFprobe unless user requested or parser version changes. File stat/probe failures are observable, not swallowed.
- Read only metadata and existing subtitles on ordinary audit. FFprobe may read portions of video; budget I/O and handle corrupted/encrypted/unreadable formats gracefully.

### Embedded vs external metadata

Probe stdout JSON only, timeout, limit output, extract stream index, codec, tags, disposition (forced/default/HI if present), language, title, duration and audio track defaults. Record unknown metadata precisely. Don't treat tags as guarantees. Embedded PGS/VobSub image tracks remain recognized. External subtitle discovery supports configurable supported extensions, exact base matching, language suffix parsing (ISO 639 two/three-letter, BCP 47 regions, SDH/HI/forced flags). Filename confidence separate from text-detection confidence. Preserve original path and evidence; when filename and detected content disagree, flag instead of silently renaming.

### Language detection and repair

- Read bounded samples from supported text formats; strip timing numbers, timestamps, tags, rendering codes, obvious non-dialogue noise. Decode robustly with UTF-8 preference and controlled fallback; never destroy original encoding/content.
- Detect broad language locally, ideally unrestricted or constrained by configured set plus other/unknown; do not force English/Spanish/Swedish if actual language differs. Require minimum character/sample count, confidence and margin. Validate calibrated thresholds via synthetic/multilingual fixtures; confidence not probability unless calibrated.
- Detect dominant/mixed language, short/forced-only tracks, HI effects, multiple languages, ambiguous region. Return detected primary language/unknown and reason. Use human review for conflict/ambiguous/short cases. Do not infer es-419 vs es-ES from simplistic language recognition.
- Suggest filename with exact matching stem, canonical suffix, and validated flags; don't alter video, and never fabricate a language if confidence insufficient. Dry-run produces manifest with preconditions, expected destination, collision and rollback plan. The suffix is the one that Plex, Jellyfin and Emby read right: `hin` for Hindi and `gle` for Irish, as Plex takes `hi.sdh` and Jellyfin takes `ga` for another language, and `es-ES.es` and `fr-FR.fr`, as Jellyfin shows no language for the region alone. The flag `sdh` or `forced` comes last.
- Same-directory atomic no-clobber operations. If target exists: skip/conflict by default even if same bytes; optional dedupe later with explicit consent. Detect path and fingerprint changes before apply. User-selected batch repair is idempotent and resumable.
- Only operate on explicitly write-enabled roots. First read-only runs can be mounted :ro. A mount flagged read-only or inaccessible blocks writes and is surfaced in UI.

### Safe filesystem operation service

Never delete or modify original videos. All subtitle writes go through one service enforcing allowed root, canonical relative path, safe extension, validated provider/upload input, max file size, and no traversal/symlink escapes. Do not allow providers to specify arbitrary file paths. Use safe temp file in target directory, fsync as supported, validate layout/encoding, then atomic publish without overwriting; if replacement explicitly requested, preserve original in a recoverable backup and verify its fingerprint. Atomicity varies by filesystem; test on supported mounts with the [filesystem check](unraid-filesystem-check.md). Folders are held open for the whole operation and reached without following a link, so that a swapped folder cannot redirect it. A change in a folder that was moved meanwhile is undone, and an undo looks at the folder before its first change. Only `submon.downloads` may use this service, and only in a library folder that the owner opened for writing. That permission is for the place the folder's path led to at that moment: when a link later leads elsewhere, SubMon refuses until the owner allows it again. Before it is given, a file is saved there under a private name in the same way as a subtitle, and removed.
- Create operation journal before mutation (planned → staged → original moved → published → committed, or rolling back → rolled back, or failed), saving each state before the change it names, record before/after paths, sizes/hash and timestamp, actor, reason and job ID. Each library folder has a journal of its own. Reconcile incomplete operations on startup, when the folder is found healthy again and before anything new is saved in it, and only when the files show the outcome: missing files may mean an unmounted disk; file+DB cannot share one transaction, so audit and recovery are explicit. Recovery deletes a private file only when the journal says that SubMon created it and its content is what SubMon wrote, or a part of that when it was killed while writing; anything else is kept and noted. A file is checked right before and after it is published, so that one another program put in its place is never called saved. While an operation stays unfinished, nothing new is saved in its library folder, and that folder is neither removed nor given another path until the owner gives the operation up. That is noted beside the entry before the database changes, and everything that still works on it stops at its next step. Finished entries move to `done`.
- Undo/rollback only when current target matches expected post-operation fingerprint and original destination is free or controlled backup matches; never overwrite unrelated intervening edits. Show conflict if changed. Audit rollback.
- Batch dry-run token includes version, scope, plan and expiry, revalidate before commit. No UI "success" until actual operation verified. Stop on missing/unmounted root.
- Never auto-delete "orphaned" subtitles after replacement. Flag potential old-release mismatch.
- Archive extraction: limit size, file count, nesting and decompression ratio; reject unsafe paths and unexpected executable files. Treat subtitle bytes and rendered markup as untrusted; sanitize previews.
- Text embedded extraction uses correct stream index and format mapping; do not silently convert ASS formatting to SRT unless allowed. PGS/VobSub cannot become text by extraction alone. Native image extraction optional after format spike; OCR out of scope. Temp output validated before committing.

## Provider adapter and search pipeline

Subliminal is preferred over porting Bazarr, but validate its public API and active provider list. Make a thin adapter rather than forking internals; use entry-point/plugin discovery only for trusted installed code. A capability model describes supported languages/regions, media identification/hash inputs, HI/forced metadata, rate-limit/quota reporting, search and download behavior. Disable unavailable providers with explicit reason; user configuration tests are non-destructive where possible.

```text
ProviderAdapter
  id, display_name, capabilities
  validate_config(config_ref) -> health/status
  search(video_identity, languages, kind, deadline) -> candidate[]
  fetch(candidate_ref, deadline) -> bytes + source metadata
  classify_error(error) -> transient / rate_limit / auth / permanent
  quota_status() -> known values or unknown
```

Normalize candidate IDs, source URL/provenance, language code, variant/flags, release, native score and evidence. Do not return provider secrets or raw untrusted markup to UI. Not every provider returns hash, region or quota; do not invent it. Support authenticated providers only via user-authorized credentials and their permitted API/usage; respect constraints. No automatic bypassing anti-abuse controls.

Pipeline: evaluate missing/optional/upgradable obligations → local suitable embedded text extraction if allowed → search enabled eligible provider adapters (bounded fan-out) → normalize/filter/rank → manual candidate choice or auto-download above threshold if authorized → validate subtitle → safe publish → re-index affected directory → reevaluate → journal/notify. Record reasons for rejected candidates, no matches, transient errors and quota waits. A provider-not-found result and a provider failure are not the same.

A download the owner chose runs in one thread, one after the other: look at the video, the folder and the name → fetch → check the file, its language and its timing (text in the video first, then its sound) → ask the owner if the language is another one, languages are mixed or the timing cannot be confirmed → save → index the folder. The check of the timing can read the whole video, so a setting says when it is made: always, not for a subtitle that the provider knows for the same fingerprint, or never. It is read when the check would begin, and without a check the verdict is `not_checked` and there is no question about the timing. A correction that is likely but not confirmed is stored apart from what was fetched, and is only saved when the owner's answer names it. Each step and the fetched bytes are stored, so after a crash it goes on without fetching again. One that was not fetched yet ends as interrupted, because the provider's handle is only in memory. A save that was cut off is settled by the journal of the file service, whose operation id is stored before its first change. An undo removes the file only if it is still as SubMon saved it.

What was fetched is not paid for twice. The link to a file is kept in memory until the file was fetched or the link expired, and a library folder that goes away is waited for, for a day at most. Meanwhile the owner can discard the download. When a site asks to wait, all downloads from it that were not fetched yet wait with it, and those from other sites go on. Links from a provider are followed only to public addresses, over HTTPS.

Several can be asked for with one press: those of a movie, a show, a season, an episode or the selected titles. Each is a gap, one video and one language, in a list (`batch` and `batch_item`) that survives a restart. The thread of the downloads takes one gap at a time when it has nothing else to do: it looks again whether the language is still missing, searches, chooses (see 02-PROFILES) and begins an ordinary download. A gap uses up to five downloads, when the ones before do not surely fit. Each gap gets its first try before any gets its second, as the timing of one episode can confirm that of another. What was tried is kept until the gap is settled, and the speech of the last 32 videos stays in memory, so that a video is read only once for several subtitles. When no site can be used for now, the whole list waits, and goes on by itself. A download that gets no answer may have been counted, so its gap ends as failed, and the others wait for a minute at first and up to an hour. Cancelling ends what waits, and finishes the one that is being worked on. At the moment of saving, the profile must still want the language and the video still lack it.

The owner can have any external text subtitle compared with its video. These checks are made in the thread of the downloads, after them, so that two videos are never read at once. A check can be asked to correct as well: the thread then makes the correction right after it, but only a confirmed one, and never of a subtitle that several videos share. That wish is only in memory, the check counts as going on until the correction is made or refused, and a check that is asked for while one goes on joins it. A check by itself only reads, also where SubMon may not save. One that was cut off ends as interrupted. A correction is the only thing that replaces a subtitle file: through the file service's `replace`, only when the file has the size and SHA-256 of what was compared, the video is the same, and the library folder is open for writing. Only the digits of the times change and every other byte stays, except in UTF-16, which becomes UTF-8. A correction that the owner asks for after a check, and every undo, run in the request and not in the thread, so that they wait for no video; the operation id is stored before the first change, and the thread settles what was cut off or held up. The original stays in the same folder as `.submon-<id>.bak`, a hidden name that scans leave out and that no media server takes for a subtitle. It is there until the correction is undone, and SubMon never deletes it. An undo puts it back only if the corrected file is still as SubMon left it.

The owner can also judge a subtitle by eye, with *Watch*. FFmpeg makes a clip of 20 s from the start, the middle or the end of the video (at 10, 50 and 85 %), as MP4 with H.264 and AAC and at most 480 lines, which every browser plays whatever the video is made of. The moment is one with speech, found by listening to pieces of 2 minutes and never by the times of the subtitle, which are what is in doubt. Clips are made in a thread of their own, one at a time, with two threads and a limit of one minute, and only read the video. What nobody looks at any more is not made. They lie in `/config/clips` under names SubMon chose, until an hour after they were last asked for, until all of them take more than 200 MB, or until SubMon starts again. The page draws the text over the clip, so that moving it needs no other clip. The texts inside the video come with the clip: a second look by FFmpeg, through its concat demuxer, reads only the part from 30 s before the clip to 15 s after it, as a line can come late in the file, and as other ways read on to the end of a film whose text has no later line. They are only shown, and kept in memory with the clip. A track with far more text there than anybody can read is left out, as a file from a stranger could fill the memory with it. When they cannot be read, the clip is still made. The browser names a clip by the video, a place and a number, and never by a path or a time. Nothing is written to the library before the owner saves. The text is then moved as by a correction: only the digits of the times change, and only if the text and the video are still the ones that were watched.

Plex always, and Jellyfin and Emby by a setting of the library, keep the subtitles they fetch in their own storage, where no scan sees them. The lists of the server name them, and `server_subtitle` holds them for each video. One is judged only where a language of the profile would be missing without it, because that takes a pass over the video: its text is fetched and compared with the files beside the video, then its language is detected and its timing checked, as for a download. Until then the language is unknown, so that nothing is downloaded for it. It counts as external when both are right. A timing that could not be confirmed does not count. It is judged again when the video changes, as a server keeps the old subtitle for a new video of the same name. A server can also put another text in the same place without saying so, so each judged text is fetched again after a week, and judged again when it is another one. One that the server fails to give is asked for once more an hour later, and then does not count. This is done in the thread of the downloads after everything else, anything the owner asks for interrupts it, and it rests while SubMon is paused.

What differs between the servers: Plex lists its tracks only with `includeElements=Stream`, which is not documented, and does not say which of them are files beside the video. So a text that is also in such a file is taken for that file. That is open again when a subtitle beside the video changes or goes. Jellyfin and Emby give a path, and one outside the video's folder and the library is their own. Pictures are left out.

A download that the owner chose by hand checks the identity of the file: its version, and right before the file service begins also the permission for the folder. It does not check the version of the profile, as the choice is the owner's, and a search may be for a language outside the profile. What SubMon gets by itself is only saved while the profile still wants the same as when it was chosen.

For new videos SubMon can do all of this by itself, in the library folders where the owner switched it on. It asks the media server for its newest videos every five minutes, and scans the folder of each one that it does not know. When the scan does not find a video as the server lists it, SubMon looks again after an hour, and then less and less often, down to once a day. No disk is woken for that, and what the server does not list is found by the usual scans. A video is taken up 15 minutes after its file last changed, once its title, its tracks and the subtitles beside it are known. What it lacks goes into the standing batch of the library folder, a list without an end that uses the same gaps, downloads and checks as one that the owner asked for. All that the owner asked for goes first. The gaps of a standing batch wait for a time of their own when nothing sure was found, and a question to the owner stands beside that. A server, disk, account or site that is away uses up no try. While the disk of such a library folder is away, SubMon looks every minute whether it is back, and then scans the folder.

Of the downloads of each day a number is left for the owner at each site, 20 unless they change it, and a quarter at most on a small account. SubMon goes by what the site says is left, and where it says nothing, as SubDL never does, it goes on. When more than 100 new videos wait in one folder, nothing is begun there until the owner says whether to get their subtitles.

For the videos that were there before, each library folder can have a second standing batch. It is the last thing that the loop of the downloads looks at: first come the downloads of the owner, then what a batch of the owner has left, then new videos, then the gaps of older videos that are due, and only then one more older video is taken up. So the batch grows by one video at a time, and what is not in it yet is counted from what the videos lack. At most 100 of its gaps wait for a site or a folder at the same time. It leaves 50 downloads of each day more than new videos do, and half of a small account. A disk that is full, closed or away stops the older videos of its library folder for ten minutes, and uses up no try.

All sites that are on are searched side by side, at most one request at a time for each and 30 seconds in all. Their results are one list, and how well one fits decides before where it comes from. Only between equals the site with more downloads left comes first. A site that does not answer, allows no more or refuses the account holds up nothing at the others: a search by hand names it above the results, and "nothing found" is only said when every site answered. A refused account or key stops its site until the owner enters it again.

Each site is an entry in `providers/sites.py`, which says what it has and what it needs: an account, a key or nothing. SubDL puts the key of the user in the links to its files, so SubMon keeps only the name of a file, and the log leaves such keys out.

Providers in use: OpenSubtitles.com and SubVault (formerly Gestdown, episodes only) from Subliminal, and an original SubDL adapter. Subtis (Spanish, movies only) from Subliminal is next. Add more where measured coverage shows gaps, especially Swedish and Spanish. Do not enable Subliminal's BSPlayer or OpenSubtitles.org providers: they identify themselves as other applications. Verify user may bring credentials/API key. Match quality scoring is a heuristic; sync testing cannot be implied by an exact language match. Do not fetch user media from any external source.

## Subtitle sync

SubMon compares when lines are shown with when somebody speaks, and rewrites the timestamps in the original text. Speech is found with the weights of Silero VAD (MIT), computed with numpy. How it decides and how well: [decision 0001](decisions/0001-technical-spike.md#3-sync).
- Reference order: embedded text track in the same video (any language), then audio analysis. Another external subtitle is a reference only if its own sync was verified.
- Check before changing: already aligned subtitles are left alone. Support constant offset and framerate drift. Cuts are recognized and not confirmed, never repaired.
- When not enough of the film agrees, keep the original and report sync as unconfirmed, with a suggestion where one is likely. Never present a match score as verified sync.
- A corrected new download is published once, in corrected form. Correcting an existing file goes through the safe file service with a recoverable original.
- Record reference used, correction applied and confidence. Audio analysis has its own low concurrency limit and never runs library-wide without an explicit request.

## Data model (conceptual)

- library, root, root_health, scan_run, scan_checkpoint
- media_title, season, episode, media_version, version_episode_link, file_identity, metadata_link
- audio_track, embedded_track, external_subtitle, subtitle_attachment, probe_cache, language_detection_result
- profile, profile_version, requirement_group, requirement_choice, assignment_rule, profile_binding
- requirement_evaluation (effective policy, status, evidence), coverage_rollup, coverage_snapshot
- provider_config (secret reference), provider_state (quota/backoff/health), candidate, search_attempt, sync_result
- job, job_lease, job_event, operation_plan, operation_journal, audit_event, notification_outbox
- user_settings, saved_view, integration_config

Use migrations, foreign keys, unique constraints for active path/version, stable IDs, operation/idempotency keys. Index common filters (library/media type/profile/source, missing status/language, job due time, search fingerprint, title/episode identity). Use normalized requirement rows plus cached materialized rollups, not every dashboard request scanning entire subtitle inventory. Rebuild rollups on version/policy changes, atomically swap generation; double-check correctness against evaluator. Track last successful scan and known/pending counts.

## Queue and operations

Persistent jobs states: queued, running, waiting_rate_limit, retry_scheduled, succeeded, failed, cancelled, superseded; attempts, due_at, priority, progress, cancellation, lease and heartbeat. Atomic lease acquisition, startup reclaim expired leases, bounded retry with jitter, distinguish user cancel from error. Dedupe by media version + obligation + job type, reevaluate before mutation. Global/provider/per-root I/O concurrency and memory caps; lower priority on spinning disks. Pause automatic downloads and upgrades independently. Resume from checkpoints without duplicating actions. SSE or polling fallback for live progress and events; do not stream arbitrary full file paths publicly.

## API outline

Versioned /api/v1. List endpoints use server-side pagination, stable sort and filters; cursor or tested offset strategy. Return structured errors with codes, user-safe message, correlation id and retryability. Validate all IDs and inputs. No hidden destructive GET.
- GET /overview?library=&profile=&media_type= — computed coverage/status and job summary
- GET /coverage/history and /coverage/series/{id} — scoped trend and matrix, group/season paging
- GET/POST/PATCH /libraries, GET /roots/{id}/health
- POST /scans, GET /scans/{id}, POST /scans/{id}/cancel
- GET /media, GET /media/{id}, GET /versions/{id}/tracks, GET /versions/{id}/evaluation
- GET/POST/PATCH /profiles, POST /profiles/preview, POST /assignments/preview, POST /assignments/apply
- POST /searches, GET /searches/{id}/candidates, POST /candidates/{id}/download
- POST /operations/plan (repair/extract/upload/upgrade), POST /operations/{id}/apply, POST /operations/{id}/rollback
- GET /jobs, POST /jobs/{id}/pause|resume|cancel, GET /activity, GET /events
- GET/POST/PATCH /providers, POST /providers/{id}/test; secret writes separate from read representation
- GET/POST /saved-views, GET /healthz, /readyz, backup/restore documented CLI/admin path.

Expose OpenAPI schema, generate/validate frontend types, contract tests. Include CSRF/origin constraints for cookie auth, no open CORS by default. Secure authentication for LAN deployments (password setup/session or supported reverse proxy mode with trusted headers and explicit configuration). No default credentials; bind appropriately and warn against public exposure. Protect mutation and admin routes. Keep encryption/secret storage expectations documented for self-hosted environment; file permissions plus external secret/env support; redact all logs. HTTP clients use TLS verification; optional integrations only user-configured, protect against unintended SSRF with clear admin-only policy and validated endpoints.

## Deployment / maintenance

Single documented container, example Compose and unRAID template later. Persistent /config on local appdata (database, audit, settings), /media/movies and /media/tv as separate bind mounts, read-only initial setup, optional write after consent. Configurable port, timezone, UID/GID/umask, backup location, graceful shutdown. Low-footprint idle operation and bounded logs. Provide health/readiness, migration with pre-upgrade backup/rollback instructions, diagnostics export with credential redaction and opt-in paths. No outbound requests during read-only audit unless metadata/provider explicitly enabled. Do not require GPU, cloud, LLM or remote scan.

## Integration rules
Plex, Emby or Jellyfin is required and identifies videos: map its paths to inventoried paths explicitly and match on the path, never on a similar name. Unmatched records never create fictitious available files, and an unreachable server changes nothing already known. Sonarr/Radarr: optional metadata and import-trigger hints; removal from manager does not delete or unmanage existing media. Integration sync cannot override a verified absence/presence; timestamps and provenance visible. Metadata service optional; cache and respect its limits and terms. No other integration is a prerequisite for core inventory or queue.
