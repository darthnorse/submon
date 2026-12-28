# Stage 2A: Search And Download One Subtitle, Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking. The owner's process takes precedence over the skill's: no review per task, one `/multi-review --codex` at each checkpoint named here.

**Goal:** The owner opens a title with a missing subtitle, searches OpenSubtitles.com, picks a result, and SubMon downloads it, checks its language and timing, saves it beside the video, and can undo that.

**Architecture:** A new package `submon/downloads/` joins three parts that exist from the spike: the provider adapter, the timing check and the safe file service. It is the only package that may import `submon.files`. Downloads are rows in the database, worked off one at a time by a thread of the worker, so a restart loses nothing.

**Tech Stack:** As stage 1. Subliminal and pysubs2 are locked already. No new dependency.

**Spec:** `docs/05-DELIVERY-PLAN.md` (stage 2), `docs/03-ARCHITECTURE.md` (file service, provider pipeline, sync), `docs/decisions/0001-technical-spike.md`, `docs/decisions/provider-capabilities.md`.

**Not in 2A:** other providers, several titles at once, automatic search, replacing subtitles that are there with others, re-timing them without being asked, taking text out of a video, statistics, telling the media server. The delivery plan's stage 2 keeps them; each comes as its own small plan after this one.

## Global Constraints

The constraints of `2026-12-25-stage-1-library.md` stay in force, except that these replace what they say on writing and on the network:

- SubMon writes new subtitle files. The one exception is a correction of the timing that the owner asks for by hand: it may replace a subtitle file, whose original is kept. Both only through `submon.files.service.FileService`, and only in a library folder for which the owner turned on "SubMon may save subtitles here". It is off for every folder until then.
- Apart from that correction never overwrite, and never change a video or delete a file that SubMon did not make. A taken name is a refusal, not a second name.
- `submon.downloads` alone may import `submon.files`. `submon.api`, `submon.library` and `submon.worker` get it injected at start.
- The only new address is that of OpenSubtitles.com, and only after the owner stored an account there and pressed a button.
- One app key for SubMon, from `SUBMON_OPENSUBTITLES_KEY`. No page asks for a key: OpenSubtitles.com wants one key for each app, not one for each user.
- User name and password are stored encrypted (`Encrypted("provider_account.password")`), because the sign-in token lasts a day and nothing else can renew it. The token stays in memory. None of the three appears in an answer, address, log, event or error.
- Schema changes are a new migration `0002`. Migration 0001 is not edited any more.
- Tests use a fake provider and generated files. At most 10 real downloads in the whole plan, on generated or test videos, never the owner's library.

## Review Focus

- The video is replaced by another release between the search and the download: nothing is saved, and the page says why. (Task 3)
- The allowance for the day is used up: "try again after 02:00", not "nothing found". (Task 2)
- The folder is mounted read-only in Docker: turning on writing says so at once, before anything is downloaded. (Task 1)
- The file is an HTML page, a ZIP, empty, or in a language other than the one asked for: it is not saved as that language without the owner's yes. (Task 3)
- SubMon is stopped while a file is being saved: after the start there is either the whole subtitle or none, and the page shows which. (Task 3)

## Files

```
backend/src/submon/
  files/{service,primitives}.py     folders held open; can_write
  downloads/__init__.py
  downloads/accounts.py             the stored account, and the adapter made of it
  downloads/search.py               a query from a stored video, ranking, results kept for 30 minutes
  downloads/run.py                  fetch, check, sync, save, undo
  downloads/queue.py                rows, the thread, recovery after a start
  downloads/checks.py               the timing of subtitles that are there: check, correct, undo
  downloads/place.py                what both need of the place of a video
  api/routes/{providers,downloads}.py
  db/migrations/versions/0002_save_subtitles.py
frontend/src/
  pages/Settings.tsx                "Subtitle providers" and the switch for each folder
  components/{FindSubtitle,Found,DownloadState}.tsx
```

| Table | Columns |
| --- | --- |
| `root` | adds `may_write` (false) |
| `provider_account` | `provider` (unique), `user_name`, `password` (encrypted), `vip`, `problem_code` |
| `download` | `media_file_id`, `file_version`, `language`, `provider`, `candidate` (id, release, flags), `state`, `question`, `sync` (verdict, reference, offset, confidence), `operation_id`, `saved_path`, `error_code`, `asked_at`, `ended_at` |

`download.state`: `waiting`, `fetching`, `checking`, `asking`, `saving`, `saved`, `refused`, `failed`, `undone`.

---

### Task 1: Permission to write, and folders that cannot be swapped

**Files:** `files/{service,primitives}.py`, `db/models.py`, migration 0002, `api/routes/roots.py`, `pages/Settings.tsx`; tests `test_files.py`, `test_files_crash.py`, `test_roots.py`, `test_scan.py`

**Interfaces:**
- Produces: `FileService(root, journal)` as now, but every step works relative to an open folder; `can_write(folder: Path) -> None`, raising `FileOpError`; `Root.may_write`; `PATCH /roots/{id}` with `may_write`.

- [ ] **Step 1: Write failing tests:**
  - a folder that is swapped for a link to a place outside after the check, at every step of create and rollback: nothing appears outside, and the operation fails or is recovered;
  - the crash tests that exist pass with folders held open, with all three ways of moving a file;
  - `can_write` makes and removes one `.submon-` file, and refuses a read-only mount, a folder without permission and a full disk with a different error each;
  - `may_write` is false for old and new folders; turning it on for a read-only mount answers 409 `folder_read_only` and changes nothing; a folder whose health is not `ok` answers 409;
  - `test_no_file_changing_code_is_loaded` stays for `api`, `library` and `worker`, and gets a twin: only `submon.downloads` imports `submon.files`.
- [ ] **Step 2: Run them, see them fail.** `uv run --no-sync pytest tests/test_files.py tests/test_files_crash.py tests/test_roots.py`
- [ ] **Step 3: Implement** with `dir_fd` and `O_NOFOLLOW | O_DIRECTORY` for each part of the path below the library folder. The unRAID way of claiming a name keeps its checks.
- [ ] **Step 4:** Rebuild `spike/fs_check.pyz` from the changed code, run it on ZFS and tmpfs, and prepare the one command for the owner to run it on unRAID.
- [ ] **Step 5:** The switch "SubMon may save subtitles here" on each folder in Settings, with what refuses it in words. Commit "Allow writing for each library folder".

**Checkpoint 1, this task alone:** `/multi-review --codex`, fix, review of the fixes. It decides whether SubMon can damage a library, so nothing is built on it before. The owner runs the unRAID check.

### Task 2: The OpenSubtitles.com account, and a search

**Files:** `downloads/{accounts,search}.py`, `api/routes/{providers,downloads}.py`, `config.py`; tests `test_downloads_search.py`, `test_api_downloads.py`, `fakes.py`

**Interfaces:**
- Consumes: `opensubtitles_com(api_key, username, password, vip)`, `VideoQuery`, `Candidate`, `ProviderFailure`.
- Produces: `query_for(db, media_file_id) -> VideoQuery`; `Results.search(media_file_id, language) -> Search` and `Results.take(search_id, result_id) -> Found`; `GET/PUT/DELETE /providers/opensubtitles`, `POST /files/{id}/searches`.

- [ ] **Step 1: Write failing tests:**
  - `PUT` signs in first and stores nothing when that is refused; answers and logs never hold the password, key or token (searched for as text);
  - without `SUBMON_OPENSUBTITLES_KEY` the provider says `no_app_key` and there is no form;
  - the query takes title, year, season, episode and ids from the media server's data, and only size and name from the file; an episode sends the show's ids; a video without a title answers 409 `not_identified`;
  - searching "The Matrix" (1999) with the ids leaves out results that name another film; a result without an id is kept and says "title only";
  - ranking: made for this file, then the same release, then the same source, then the rest; within them no machine translation first, then the profile's wish for hearing-impaired text; each result says why it stands there;
  - a region is shown only when the provider states it; a profile that wants `es-419` shows generic `es` apart, as "Spanish, region not stated";
  - `rate_limit` answers with the time of the next try, `auth` marks the account, `transient` offers another try, and none of them looks like an empty result;
  - results live 30 minutes in memory; an unknown or old one is 410 `search_again`; the provider's links never leave the server.
- [ ] **Step 2: Run them, see them fail. Step 3: Implement. Step 4: See them pass.**
- [ ] **Step 5:** One live search each for a film and an episode with the key in `backend/.env`; note in `provider-capabilities.md` what came back for Spanish regions and episodes. Commit "Search OpenSubtitles.com for one video".

### Task 3: Download, check, save, undo

**Files:** `downloads/{run,queue}.py`, `worker/supervisor.py` (starts and stops the thread), `api/routes/downloads.py`, `db/models.py`; tests `test_downloads_run.py`, `test_downloads_crash.py`

**Interfaces:**
- Consumes: Task 1's `FileService`, Task 2's `Results.take`, `check_sync`, the language detector, `suggest_name`.
- Produces: `POST /downloads` (`search_id`, `result_id`) -> 202 `Download`; `GET /downloads?file=`; `POST /downloads/{id}/answer` (`save` or `discard`); `POST /downloads/{id}/undo`.

- [ ] **Step 1: Write failing tests:**
  - the way through: fetched, language agrees, timing corrected, saved once in corrected form as `<video>.sv.srt`, found by a scan of that folder alone, coverage goes from missing to present, one event `subtitle_saved`;
  - at most 5 MB; HTML, archives, empty files, and text without 5 cues are `refused` with a reason each, and nothing is written;
  - detected language differs from the one asked for: state `asking`, `question: other_language`; unknown language is said but does not stop it;
  - timing cannot be confirmed: `asking`, `question: timing_unconfirmed`, never called synced; `save` writes the original text unchanged; `discard` writes nothing;
  - reference order: a text track in the video, then its sound; which one it was is stored;
  - before saving: the video's size and time are those of the search, the folder is there and allowed, the name is free; otherwise `refused` with `video_changed`, `folder_away`, `not_allowed`, `name_taken`;
  - the same result asked for twice while it runs gives the same download;
  - undo removes only the file that SubMon wrote and only when its content is unchanged; an edited one is 409 `changed_since`;
  - killed in every state: after the start each download is finished, asked for again or `failed`, a file is whole or absent, and the allowance is not used twice for bytes that were already fetched.
- [ ] **Step 2: Run them, see them fail. Step 3: Implement. Step 4: See them pass.**
- [ ] **Step 5:** Live, on generated videos: two downloads. Commit "Download, check and save one subtitle, with undo".

**Checkpoint 2, Tasks 2 and 3:** `/multi-review --codex` with the password, bytes from outside and writing in view. Fix, review of the fixes.

### Task 4: The pages

**Files:** `pages/{Settings,Title,Activity}.tsx`, `components/{FindSubtitle,Found,DownloadState,Inspector,VideoDetails}.tsx`; Vitest and Playwright tests, `phone` included

- [ ] **Step 1: Write failing tests** for: "Search" beside each missing language of a video, on the title page and in the inspector; the results as one list with release, why it fits, hearing-impaired and machine-translated marks, and the downloads that are left; one tap on "Get" and the steps as they happen; the two questions in words; "Saved" with the file name, what was done to the timing, and "Undo"; every refusal and failure as a sentence that says what to do; without an account or permission a link to the right setting instead of the button.
- [ ] **Step 2: Implement**, in the demo as soon as it runs, with the fake provider there. 44 px, 320 px, light and dark.
- [ ] **Step 3:** `docs/install.md`: the account, the folders mounted writable and only then the switch. Commit "Find and get a subtitle from the page of a title".

### Task 5: First real use

- [ ] Full tests here once. The owner's opinion on the pages in the demo.
- [ ] A review of the pages with whatever changed since Checkpoint 2, only as large as that needs.
- [ ] After a new, explicit yes of the owner and a passed unRAID check: writing on for one small folder, one film, one episode, one undo. Then the owner decides about the rest.

## Decisions for the owner

1. **Password stored, encrypted.** Without it SubMon would ask every day. The rule "never a password" was made for the media server and stays for that.
2. **One app key.** Until a release, the key that is there now is used. Before SubMon is published it needs a free app of its own at OpenSubtitles.com, registered by the owner.
3. **Saved without asking when language and timing are confirmed;** a question only when something does not fit.
4. **A taken name is refused.** Replacing a bad subtitle comes in the next plan, with a backup of the old one.
