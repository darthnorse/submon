# Product specification

## Positioning

A next-generation subtitle manager: the extensibility and control of existing tools with an independently maintained media inventory and a deliberately designed UX. It is not a video player, download manager, media acquisition service, or clone of an existing UI. It manages subtitle assets for the user's existing library through authorized sources.

### Principles

- Filesystem existence and media fingerprints are authoritative. A required media server (Plex, Jellyfin or Emby) supplies titles, seasons, episodes, ids and artwork.
- Profiles are explicit, flexible, deterministic and explainable.
- Default to simple setup, with advanced controls available on demand.
- Prefer existing good subtitles to unnecessary downloads; do not overwrite by language accident.
- Every real action and failure is visible in the UI and audit trail.
- Directly serve large libraries without repeatedly opening tens of thousands of MKVs or saturating NAS storage.
- No mandatory cloud account, and no external service besides the owner's media server; provider/metadata credentials are optional.

## Setup wizard

1. Start in read-only audit mode. Set movies/series media roots with names, type and read/write intent; permit mixed roots later. Validate actual path visibility from the container, not a host path string.
2. Create or select a profile (e.g. Family: required English, either Latin American or European Spanish, required Swedish). Defaults: no searches or writes during first audit.
3. Optionally connect metadata sources and subtitle providers. Test connection, present capability/rate-limit info if known. Secrets must never appear in logs or browser storage.
4. Begin a cancellable, resumable inventory; show files discovered, analyzed, skipped, unreadable and in progress. Partial data clearly marked.
5. Review coverage, duplicate paths, unmatched releases and unknown language files. Show remediation preview; user explicitly enables writes/search automation.

## Major workflows

### Library inventory
- Movies: list and poster grid; search title/year/path/identifiers; filters by language, profile, source, quality, missing, unknown, date, file state, provider, tags. Server-side pagination/sort/filter.
- Series: series → seasons → episodes; aggregated coverage per season and a compact coverage matrix; show multi-episode files, specials, partial/future seasons only when actually indexed.
- Media can have multiple versions. Never assume different cuts share subtitles. Attach tracks and external sidecars to the video version; present a title-level aggregate with version policy explicitly chosen (default: all available primary versions must satisfy assigned requirements; editions can be opted out).
- Movie/episode inspector: actual path, status, fingerprint age, profile and effective rule source, audio and subtitle streams, external sidecars, format, language/region, HI/forced, source and match evidence; latest activity, actionable missing reason and candidate search.
- Explain what is known and unknown. A file absent from disk is not available merely because the database has an old row.

### Coverage and gaps
- Default landing page: configured language coverage, separate movies/episodes, profile/library filters, present embedded/external/missing/unknown/probe pending state, overall requirement coverage, trend, backlog, actionable exceptions and current jobs.
- Clicking a bar segment drills into the corresponding filtered list. No decorative graphs without meaningful data.
- Coverage Atlas: each season and episode appears as a cell; switch language/overall requirement status and select episodes/seasons for bulk actions. Long-running shows use virtualization, collapse and zoom/grouping.
- Missing work queue: reasons (no candidate, below match threshold, provider unavailable/limited, retry pending, unsupported source/format, not evaluated, file inaccessible); separate policy exceptions from actual missing requirements.
- Show exact denominators: eligible requirement instances, satisfied count, unknown count, missing count; distinguish coverage of a specific language variant from satisfaction of an alternative-language group. Unknown is not success. No double counting when an item has both embedded and external subtitles.
- Snapshot daily trend with definition and scope; profile changes or newly discovered media can change denominator and should be annotated, not presented as a download regression.

### Recovery and remediation
- Audit existing unlabeled SRT files without modifying them: local language detection, candidate rename, confidence and evidence, conflict/ambiguity flags.
- Existing overwritten content cannot be recovered unless available in a backup or another valid file/embedded track. Preserve every surviving subtitle.
- Inspect unlabelled .srt matching a video's exact basename; do not rename subtitles by assuming English or using audio language as subtitle language. Regional Spanish classification is uncertain from text; do not invent a regional suffix.
- Preview batch operations, exact before/after path and count, conflict policy, rollback eligibility, target disk access and current fingerprints. Apply only approved operations. Do not overwrite even if identical by default.
- Embedded subtitle extraction only when requested by source preference or a specific action; no alterations to the video. Text tracks supported where conversion safe; PGS/VobSub image tracks remain usable embedded or native-asset format where supported. OCR is separate opt-in future work.
- Manual candidate selection shows score components, provider, language, flags, release, hash evidence, fallback reasons. User can explicitly override threshold for one candidate; audit override.
- Manual uploads are treated as external user-supplied files; validate type and name safely, never infer region without evidence.
- Optional upgrade checks must prove improvement and keep a reversible backup; never replace higher-quality user-managed tracks merely to prefer a provider.

### Provider value
- Per provider and language: searches, match rate, times selected, times later replaced or rejected, errors, quota used, and how often its subtitles arrived already in sync.
- Unique finds: requirements where no other provider returned an acceptable candidate. Only valid when all enabled providers were searched, so measure on a sample to conserve quota and show the sample size.
- Record raw search outcomes from the first search; statistics are derived from them.

### Operations
- Queue pause/resume/cancel individually or globally; prioritize new media and manually requested items; fairness to backlog.
- Per-provider/account quotas and concurrency, retry/backoff, failure classification, circuit breaker. Never bypass provider terms or rate limits.
- Inspect provider health, last success/failure, capability matrix and known quota/reset only if provided; unknown stays unknown.
- Optional notifications (Pushover/webhook/Discord), with summaries/deduplication.
- Audit every action (scan, detected, search, candidate rejected, downloaded, extracted, renamed, upgraded, failed, user override, rollback).

## Scope and phases

**MVP-A (read-only):** Docker, root setup, inventory, cached FFprobe, external subtitle matching, local language detection, profiles, dashboard and media inspector, coverage atlas, dry-run repair recommendations.

**MVP-B (find and download):** complete safe-write service, verified providers, manual queued search, candidate scoring, text extraction, subtitle sync, rollback, activity, provider backoff and provider statistics.

**MVP-C (bulk and automatic):** bulk repair and bulk sync, automatic search disabled by default, telling the media server about new subtitles, and optional Sonarr/Radarr connections.

**MVP-D (production polish):** flexible profile assignment, saved views, trend history, safe upgrades, accessibility, responsive dark and light themes, operational backup/restore.

**Later optional:** richer provider adapters; OCR for image subtitles; translation and speech recognition as separate opt-in features; richer permissions/multi-user; additional NAS packaging. No hidden calls or sending subtitle/media contents to cloud services by default.
