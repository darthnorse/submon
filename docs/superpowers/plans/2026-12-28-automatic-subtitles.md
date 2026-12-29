# Automatic Subtitles Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking. The owner's process takes precedence: no review per task, one `/multi-review --codex` after Task 3 and one of the fixes.

**Goal:** From a new file on the disk to a saved, checked subtitle without a click, for library folders where the owner switched it on.

**Architecture:** The worker asks the media server for its newest videos and scans only their folders. In the thread of the downloads, `Automatic` puts what new videos lack into one standing batch for each folder, and the existing `Batches` searches, fetches, checks and saves. A gap without a good result stays `waiting` in that batch with a later `retry_at`. Subtitles beside a video go through the existing `Checks`.

**Tech Stack:** As stage 2A. No new dependency.

**Spec:** `docs/superpowers/specs/2026-12-28-automatic-subtitles-design.md`

## Global Constraints

- Off by default, for each library folder; needs the permission to save there. Taking that back, or a new path, turns it off.
- Only videos found or replaced after it was switched on. The backlog is another plan.
- 15 minutes without a change; the newest videos asked for every 5 minutes; tries again after 1, 3 and 8 hours, then daily until 14 days, then weekly until 90 days.
- Five downloads for a gap in the first day, then at most one for each try. None is fetched twice.
- Asks after 24 hours at the earliest, and goes on looking while it asks.
- More than 100 new videos waiting in a folder: it asks first.
- The reserve is `min(setting, limit // 4)`, the setting 20 by default, 0 to 1000.
- Saved only with language and timing confirmed. Files of other programs change only through `Files.replace`, which keeps the original.
- Anything away (server, disk, account, site) uses up no try.
- What the owner asked for goes first, always.
- Migrations 0001 to 0005 are frozen. The new one is `0006`.
- Fake site only. At most 8 test processes; large files in `/var/tmp`. Comments only for what the code cannot say.

## Review Focus

- The server lists a file that SubMon never sees (wrong mapping, excluded): its folder is not scanned every five minutes. (Task 1)
- A download is still being copied when it is first seen, for longer than 15 minutes: nothing is searched until it is complete. (Task 2)
- Plex saves its own subtitle beside the video while a gap waits: no download, and that file is judged. (Task 3)
- Sonarr replaces the video while its gap waits or a question stands: begun anew for the new file, and the old question is gone. (Task 2)
- The owner undoes an automatic change: it is not made again. (Tasks 2 and 3)

---

### Task 1: Notice new files

**Files:** Modify `servers/{base,plex,jellyfin}.py`, `worker/supervisor.py`, `db/models.py`, `api/routes/roots.py`, `api/schemas.py`. Create `library/newest.py`, `db/migrations/versions/0006_automatic_subtitles.py`. Test `tests/{test_servers,test_worker,test_newest,test_db,test_roots}.py`; `tests/fake_media_server.py` learns sizes and the order "newest first".

**Interfaces (produced):**
- `servers.base.Newest(file: str, size: int | None)`; `MediaServer.newest(library: Library, most: int = 100) -> list[Newest]`, one request. Plex: `sort=addedAt:desc`; Jellyfin and Emby: `SortBy=DateCreated`, `SortOrder=Descending`.
- `library.newest.folders_to_scan(db, root, listed) -> dict[str, tuple[Newest, ...]]`: by folder below the root, the videos that are not known there, are missing, or have another size. Excluded ones are left out.
- `Root.automatic_since: datetime | None`, `Root.automatic_accepted: datetime | None`, `MediaFile.automatic_version: int | None`, `Batch.root_id: int | None` (cascade, unique; set for the standing batch), `BatchItem.file_version: int | None`, `BatchItem.first_try: datetime | None`, `BatchItem.replaces_id: int | None` (subtitle file, set null).
- `RootChange.automatic: StrictBool | None`; `RootItem.automatic: bool`. Error `not_allowed` (409) without the permission.

- [ ] **Step 1: Failing tests**
  - `test_newest_first`: for each kind, two videos give `[Newest(new, size), Newest(old, size)]` in one request; a video without a size gives `None`.
  - `test_a_new_video_has_only_its_folder_scanned`: after the poll one `Scan` with `folders == ["New Film (2026)"]` and `started_by is Actor.SCHEDULE`.
  - `test_a_known_video_of_the_same_size_is_no_reason`, `test_another_size_is_a_reason`, `test_an_excluded_one_is_no_reason`.
  - `test_what_no_scan_finds_is_not_looked_for_every_time`: the same file and size asks for a scan again after an hour, not before.
  - `test_the_server_is_not_asked_without_the_switch`; `test_it_is_asked_every_five_minutes`; not while paused; an unreachable server changes nothing.
  - `test_the_switch_needs_the_permission`; taking the permission back or a new path clears it; turning it on twice keeps the first time.
  - Migration: rows of 0005 stay, all new columns are empty.
- [ ] **Step 2: See them fail. Step 3: Implement. Step 4: See them pass:** `uv run pytest -n 4 tests/test_servers.py tests/test_worker.py tests/test_newest.py tests/test_db.py tests/test_roots.py tests/test_api_servers.py`
- [ ] **Step 5:** Commit "feat(automation): notice new files within minutes".

### Task 2: Get what is missing

**Files:** Create `downloads/automatic.py`, `tests/test_automatic.py`. Modify `downloads/{batches,gaps,queue,accounts,outcomes}.py`, `worker/schedule.py` (setting `reserve`).

**Interfaces:**
- Consumes the columns of Task 1, `Batches`, `request_scan`, `require_video`.
- Produces `Automatic(sessions, batches, checks, clock)` with `step() -> bool` (takes up new videos and their gaps; called after `batches.step()`), `waiting(db, root_id) -> int`, `answer(root_id, *, get: bool)`; `automatic.next_try(first: datetime, tries: int, now: datetime) -> datetime | None`; `Accounts.reserved(reserve: int) -> float` (seconds until more may be fetched, 0 when it may).
- `_ready` orders owner's batches before standing ones. `find_gaps` does not count a gap waiting in a standing batch as under way.

A video is taken up when: `version_changed_at` is after `automatic_since` and 15 minutes ago; it is known, read and not stale; no server subtitle is awaited; `require_video` finds it unchanged. A changed one has its folder scanned, which starts the wait anew.

- [ ] **Step 1: Failing tests**
  - `test_a_new_film_gets_its_subtitles`: nothing at 14 minutes; at 15 both languages are saved, and both events have `Actor.SCHEDULE`.
  - `test_videos_from_before_are_left_alone`; the same in a folder without the switch.
  - `test_a_file_that_still_grows_is_waited_for`: size changes at 14 minutes; no search before 29.
  - `test_tries_again_less_often`: `next_try` gives +1 h, +3 h, +8 h, then each day, then each week, and `None` after 90 days.
  - `test_nothing_is_fetched_twice`; `test_five_in_the_first_day_then_one_a_try`.
  - `test_it_asks_only_after_a_day`: before, no download is `asking`; after, the best one is, and the gap still waits.
  - `test_a_sure_one_takes_the_question_back`; an answer "save" ends the gap; "discard" goes on.
  - `test_a_replaced_video_begins_anew`; the question about the old one is gone.
  - `test_what_was_undone_is_not_got_again`; `test_the_profile_no_longer_wants_it`.
  - `test_the_reserve_is_left`: limit 1000 with 20 left holds the standing batch until the reset, and a batch of the owner still fetches; limit 20 stops at 5; setting 0 uses all.
  - `test_away_uses_up_no_try` for the site, the disk and the account; `test_goes_on_after_a_restart`.
  - `test_very_many_at_once_ask_first`: 100 begin; 101 do not; "get" begins them; "leave out" never does, and later ones are taken up as usual.
- [ ] **Step 2: Fail. Step 3: Implement. Step 4: Pass**, with `tests/test_batches.py tests/test_api_downloads.py tests/test_downloads_*.py`.
- [ ] **Step 5:** Commit "feat(automation): get what new videos lack".

### Task 3: Wrong timing beside a video

**Files:** Modify `downloads/{automatic,checks,batches,queue}.py`. Test `tests/{test_automatic,test_downloads_crash}.py`.

**Interfaces:**
- `Checks.request(file_id, subtitle_id, *, actor: Actor = Actor.OWNER)`, `Checks.correct(id, *, actor=Actor.OWNER)`; `TimingCheck.actor` (migration 0006).
- `BatchItem.replaces_id` makes a gap of a subtitle whose timing could not be confirmed. `is_gap` is then true while that file is there unchanged and is the only one for the language.

Judged: full or SDH texts that count for a language of the profile, beside a taken-up video whose own tracks do not have that language, that SubMon did not save, once for each version of both files. Not judged again: one that SubMon changed or whose change was undone. A video with nothing to compare with (no confidence) leads to no replacement.

- [ ] **Step 1: Failing tests**
  - `test_a_right_one_is_left_alone`: no search, bytes unchanged.
  - `test_a_confirmed_correction_is_made`: bytes corrected, original kept, event `SUBTITLE_RETIMED` by the schedule, undo gives the first bytes back.
  - `test_a_likely_correction_is_not_made`; `test_a_worse_one_is_replaced_only_by_a_confirmed_one`: not confirmed → bytes unchanged; confirmed → replaced, undo gives the first bytes back.
  - `test_another_ending_is_saved_beside_it`: an `.ass` stays, the `.srt` is added.
  - `test_nothing_to_compare_with_fetches_nothing`; `test_one_built_into_the_video_is_enough`.
  - `test_a_file_that_plex_adds_later_is_judged`; `test_what_another_program_changes_back_is_left_alone`; `test_an_undone_correction_is_not_made_again`.
  - `test_changed_during_the_check`: the other program's new bytes are never replaced.
  - Crash at each step of a replacement: after the restart either the old or the new bytes, and undo works.
- [ ] **Step 2: Fail. Step 3: Implement. Step 4: Pass**, with `tests/test_downloads_crash.py tests/test_files*.py`.
- [ ] **Step 5:** Commit "feat(automation): put wrong timing right".

**Checkpoint:** `/multi-review --codex` over Tasks 1 to 3, fixes, one review of the fixes.

### Task 4: The pages

**Files:** Modify `api/{schemas,routes/{roots,batches,settings}}.py`, `frontend/src/components/{RootFolder,ProviderAccount,Batches,events,reasons}`, `pages/Activity.tsx`, `api-types.ts` (generated), `docs/{02-PROFILES,03-ARCHITECTURE,install}.md`. Tests beside them and in `tests/test_api_*.py`.

**Interfaces:** `RootItem.new_videos_waiting: int | None` (set while it asks); `POST /roots/{id}/new-videos` with `{"get": bool}`; `BatchDetail.root_id`; `BatchItemDetail.next_try`; `SettingsItem.reserve: int`.

Texts: switch "Get subtitles for new videos by itself"; question "{n} new videos in {folder}. Get their subtitles?" with "Get subtitles" and "Leave them out"; reserve "Downloads to keep for yourself each day"; list "New videos in {folder}"; "Tries again {time}".

- [ ] **Step 1: Failing tests** for each text above, the switch being off and explained without the permission, the question on Overview and Activity, 320 px, touch, light and dark.
- [ ] **Step 2: Fail. Step 3: Implement. Step 4: Pass:** `npm test`, `npm run lint`, `npm run build`.
- [ ] **Step 5:** Commit "feat(automation): the pages".

### Task 5: The whole way in a browser

**Files:** Create `frontend/e2e/automatic.spec.ts`. Modify `backend/tests/web_server.py` (commands: add a video to disk and server; shorter waits; stop and start the server, the disk and SubMon; let the allowance run out).

- [ ] **Step 1: Write the tests:** switch on → new episode → saved subtitle in Activity, without a click between; the same with a restart after it was noticed; with the allowance used up and reset; with the server and then the disk away and back; with no good subtitle at first and one later; a badly timed file beside the video is corrected and undone.
- [ ] **Step 2: Run them, fix what they find.** Then the full backend, Vitest and e2e runs, in the background.
- [ ] **Step 3:** Commit "test(automation): from a new file to a saved subtitle".
