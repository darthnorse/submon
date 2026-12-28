# Several Subtitles At Once, Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking. The owner's process takes precedence: no review per task, one `/multi-review --codex` at the checkpoint.

**Goal:** With one press, SubMon gets the missing subtitles of a film, a season, a show or the ticked titles, saves those it is sure of, and lists the others for the owner.

**Architecture:** A *batch* is a list of gaps, each one video and one language, in two new tables. The thread that works off downloads takes one gap at a time when nothing else waits: it searches, chooses, and begins an ordinary `Download`. So checks, saving, crash recovery, history and undo are those of stage 2A.

**Tech Stack:** As stage 2A. No new dependency.

**Spec:** `docs/02-PROFILES.md`, `docs/03-ARCHITECTURE.md`, and the rules agreed with the owner on 2026-12-27, below.

**Not in this plan:** starting by itself, for new files or the backlog; other providers; a second try with another result; undoing a whole batch; showing a clip of the video.

## Global Constraints

Those of `2026-12-27-stage-2a-first-download.md` stay in force. In addition:

- Saved without a question only when all of this holds: the provider's ids name the film or show; the fit is `hash`, `file` or `release`; not a machine translation; the language, region and form are those the profile wants; the text confirms the language; the timing is confirmed, whatever the setting for the timing says.
- What is not sure is never saved. A text that was fetched waits with its question. Where no result is good enough nothing is fetched, and the gap is on the list.
- At most one download for each gap. The dialog says how many that can be, and how many are left. If more is missing by the time it starts, it does not start.
- Before each search and again at the moment of saving, the profile must still want the language and the video still lack it.
- When the allowance is used up the batch waits until the site allows more, and goes on by itself, also after a restart.
- Cancel ends all that waits. The one that is being worked on is finished, as it may be paid for.
- Migration 0002 is frozen. The new one is `0003`.
- Tests use the fake site. No real download.

## Review Focus

- The allowance ends in the middle: nothing is marked failed, no request goes out before the reset, each gap is fetched once. (Task 1)
- SubMon is stopped in the middle: it goes on after the start, and no gap is worked on twice. (Task 1)
- The owner gets a subtitle by hand, or changes the profile, while its gap waits: it is left out. (Task 1)
- A text that the owner discarded or undid is not fetched again by the next batch. (Task 1)
- A disk is away for an hour: its gaps wait, and those of other folders go on. (Task 1)

## Tables

| Table | Columns |
| --- | --- |
| `batch` | `title_id` (set null), `name`, `season`, `titles`, `asked_at`, `held_by`, `retry_at` |
| `batch_item` | `batch_id`, `media_file_id` (both cascade), `language`, `state`, `error_code`, `tries`, `retry_at`, `download_id` (set null) |

`batch_item.state`: `waiting`, `taken` (its download tells the rest), `nothing_found`, `unsure`, `skipped`, `failed`, `cancelled`.

---

### Task 1: The batch, in the backend

**Files:** Create `downloads/{gaps,batches}.py`, `api/routes/batches.py`, `db/migrations/versions/0003_several_at_once.py`, `tests/test_batches.py`, `tests/test_api_batches.py`. Modify `downloads/{queue,search,accounts,run}.py`, `api/routes/{downloads,providers,progress}.py`, `api/{schemas,app}.py`, `db/models.py`.

**Interfaces:**
- `gaps.find_gaps(db, titles, season) -> Gaps`: `open`, each a `Gap(media_file_id, language, required)`, and the numbers `not_allowed` and `under_way`.
- `Results.find(media_file_id, language) -> tuple[list[Found], Wish]`; `search.is_sure(found, wish) -> bool`.
- `Downloads.batches: Batches` with `start(titles, season, languages, most) -> int`, `cancel(id)`, `step() -> bool`.
- `POST /batches/preview` and `POST /batches` with `titles` (as for profiles), `season`; the second also with `languages` and `most`; `GET /batches`; `GET /batches/{id}`; `GET /batches/{id}/items?show=all|for_you|saved|not_saved`; `POST /batches/{id}/cancel`; `GET /providers/opensubtitles/allowance`; `subtitles` in `GET /progress`.

- [ ] **Step 1: Write failing tests** for each rule above and each line of the review focus, and:
  - a film that lacks two languages gets both, with two events that have the batch in them, and each can be undone;
  - a season takes only its own episodes; a video in a folder where SubMon may not save is counted and left out;
  - a gap that waits in another batch, or whose download goes on or asks, is not taken twice;
  - `source`, `other`, title only, machine translated, forced, another region, or the wrong form for the hearing impaired: `unsure`, and nothing is fetched;
  - language only believed from the site (too short, close languages, one the detector does not know): `language_unconfirmed`;
  - the account is refused: the batch waits and goes on once the account is entered again;
  - the site does not answer: later and later tries, and after three the gap has failed;
  - the migration keeps the downloads that are there.
- [ ] **Step 2: See them fail. Step 3: Implement. Step 4: See them pass**, with the tests of downloads, database and API.
- [ ] **Step 5:** Commit "feat(downloads): get several missing subtitles with one press".

### Task 2: The pages

**Files:** Create `components/{GetMissing,Batches}.tsx` with tests, `e2e/several.spec.ts`. Modify `components/{TitleHeader,Seasons,PickBar,DownloadState,downloads,events,reasons}`, `pages/{Library,Activity,Title}.tsx`, `shell.tsx`, `api.tsx`, `styles.css`.

- [ ] **Step 1: Write failing tests** for:
  - "Get missing subtitles" on a title, on each season with a gap, and for ticked titles, which can be ticked with one profile too;
  - the dialog: a box for each language, those that are only optional not ticked; how many downloads at most and how many are left; what is left out and why; a way to the settings where the account or the permission is missing;
  - Activity, tab "Downloads": each batch with what became of it, why it waits and until when, and Cancel; its list with "For you", the questions, Undo, and the way to a search by hand;
  - 320 px, touch, light and dark.
- [ ] **Step 2: Implement. Step 3: See them pass**, with `e2e/{download,library,show,phone}`.
- [ ] **Step 4:** `docs/02-PROFILES.md` and `docs/03-ARCHITECTURE.md` say how a batch chooses. Commit "feat(downloads): the pages for several at once".

**Checkpoint:** `/multi-review --codex` over both tasks, fixes, deslop, the full local tests.
