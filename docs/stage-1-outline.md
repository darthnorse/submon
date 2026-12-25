# Stage 1 outline: the read-only library view

Input for the stage 1 plan, adjusted for the [stage 0 findings](decisions/0001-technical-spike.md). Stage 1 reads the
library and shows it. It changes no media or subtitle file, contacts no subtitle provider, and needs only a media server (Plex, Jellyfin or Emby).

**Changed by the owner on 2026-12-25:** the media server is required and identifies every video, so names are not parsed for
titles or episodes. Where this outline differs, the
[stage 1 plan](superpowers/plans/2026-12-25-stage-1-library.md) applies.

**Done when** *Die Hard* is found on disk without Radarr, its tracks and subtitles are listed, and its missing languages
are shown.

## Before the screens

Agree clickable mockups with the owner first: overview, library, title details, scans, profiles and settings, in one
consistent layout, plus the stage 2 search results so the layout has room for them.

## Tables

Every table has an integer primary key. Times are UTC. Unknown is stored as null with a reason, never as "no".

| Table | Holds | Keys and indexes |
| --- | --- | --- |
| `root` | Path, name, media type, exclusions, health, last complete scan. Always read-only in this stage | Unique path |
| `media_title` | Movie or series, name, year, ids if known, how it was identified, needs review | Index on kind, name, year |
| `episode` | Series, season, number, name | Unique series + season + number |
| `media_file` | Root, relative path, size, modified time, version number, last seen scan, missing since | Unique root + relative path; index on last seen scan |
| `media_file_title` | Which movie or episodes a file holds, so one file can hold several episodes | Unique file + title + episode |
| `track` | File, stream index, kind, codec, language tag, title, forced, default, hearing impaired, is text | Unique file + stream index |
| `subtitle_file` | Root, relative path, size, modified time, language and flags from the name, matched media file, needs review | Unique root + relative path; index on media file |
| `language_result` | Track or subtitle file, file version, detector version, language or reason, confidence | Unique subject + file version + detector version |
| `profile`, `profile_rule` | Wanted languages and options | Unique profile name; rule order within profile |
| `coverage` | File, wanted language, status, reason | Unique file + rule; index on status |
| `scan` | Root, state, started, finished, counts, last finished folder, error | Index on root + started |
| `job` | Kind, payload, state, priority, due time, attempts, lease holder and expiry, unique key | Index on state + due time + priority; unique active key |

File changes, candidates, downloads and provider state are stage 2 tables. The stage 0 journal moves into the database
then; its states and tests stay.

## Migrations

- Alembic from the first table, with one reviewed migration per change.
- SQLite in WAL mode with foreign keys on, on local storage, never on a network share.
- Back up the database before a migration, and stop with a clear message if one fails.
- CI upgrades an empty database, and a filled one from the previous release.

## Scanning

1. Check the root first. Missing, unreadable or unexpectedly empty means "unavailable": keep everything known and stop.
2. Give each root an identity the owner confirms. Do not rely on disk or file numbers, which merged shares may change.
3. Walk one folder at a time and save after each, so a stopped scan continues at the last finished folder.
4. Compare size and modified time. Probe only new or changed files.
5. Mark files as missing only after a complete scan of that root. A sharp drop in the file count needs confirmation.
6. Do not follow links out of the root. Ignore `.submon-*`, hidden, temporary and excluded names.
7. Run a few probes at a time, with a limit the owner can lower.

## How the findings shape it

| Finding | Effect on stage 1 |
| --- | --- |
| Region cannot be read from text | Show "Spanish, region unknown" unless a tag or file name states one |
| Short files are often "unknown" | "Too short" is a normal status, not an error |
| Detecting a film-length file takes about 0.25 s and 200 MB, so 50,000 take about 3 to 4 hours one at a time | Run it in the background, store the result with the detector version, and make it faster as described below |
| FFmpeg can lose data and report success | Store the message, show the file as "could not be read fully", and allow a retry |
| A provider file had the wrong film's name | Never trust a file name alone; show disagreement for review |
| Interrupted changes need proof of the outcome | Use the same "unavailable, not deleted" rule for scans |
| Folder swaps during a write are not handled yet | Rename suggestions are shown but cannot be applied |

## Faster language detection

The faster the first scan the better. Aim for under an hour for 50,000 subtitles with four workers, and measure it.

1. Detect from a sample spread over the whole file instead of every line. Keep this only if the language benchmark still
   gives no wrong label, and add cases where a second language fills only one part of a file.
2. Run several workers, with a number the owner can set. Each needs about 200 MB.
3. Do recently added files and opened titles first.
4. Measure disk reading separately, because it may become the limit.

## Decisions the plan must make

- How to identify films and episodes from names, and what the owner sees when it is uncertain.
- How to confirm a root's identity on unRAID.
- How long a first scan may take. Test with 60,000 generated files: the owner has about 1,650 films and 49,000 episodes.
