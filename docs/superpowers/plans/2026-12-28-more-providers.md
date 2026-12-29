# More Subtitle Sites Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking. The owner's process takes precedence: no review per task, `/multi-review --codex` after Task 2 and after Task 5, each with one review of the fixes if needed.

**Goal:** SubVault and SubDL beside OpenSubtitles.com, by hand, in batches and in the automation, with one site's trouble never holding up the others.

**Architecture:** `providers/sites.py` lists the sites. `downloads/accounts.py` becomes the connection to one site, and the new `downloads/sites.py` is all that search, queue and batches know: it asks the sites side by side and fetches where a result came from. Checks, saving, history and undo stay as they are.

**Tech Stack:** As now. No new dependency.

**Spec:** `docs/superpowers/specs/2026-12-28-more-providers-design.md`; facts in `docs/decisions/provider-capabilities.md`.

## Global Constraints

- Branch `stage-2a` in `/var/tmp/submon-plan-tree`. No push to `dev` before the owner says yes.
- New sites are off until switched on.
- Migrations 0001 to 0006 are frozen. The new one is `0007`.
- A site's name and limits stand only in its adapter, its entry in `SITES` and its own form.
- One request at a time for each site; a search takes 30 seconds in all.
- Five downloads for a gap in all, not for each site. "Nothing found" only when every site that is on and has the language answered.
- The SubDL key is never in a log, an error, an API answer, or the database unencrypted.
- No code from Bazarr. Fake sites only. At most 8 test processes; large files in `/var/tmp`. Comments only for what the code cannot say.

## Review Focus

- SubMon is updated while a batch waits for OpenSubtitles.com: the account still works, is on, and the batch goes on. (Task 1)
- Two sites use the same id, and the owner discarded one: the other is still offered. (Task 2)
- The owner switches a site off or changes its key while a download from it waits: the gap takes another site, a download by hand ends with a reason. (Task 2)
- A season pack has S01E01E02 in one file, or two files for the same episode: none is guessed. (Task 4)
- A key is pasted with spaces around it, or is wrong: it is trimmed, or refused with a clear text and not stored. (Tasks 4 and 5)

---

### Task 1: The seam, with OpenSubtitles.com alone

**Files:** Create `providers/sites.py`, `downloads/sites.py`, `db/migrations/versions/0007_subtitle_sites.py`, `tests/test_sites.py`. Modify `downloads/{accounts,search,queue,batches}.py`, `db/models.py`, `api/{service,app,schemas}.py`, `api/routes/{providers,downloads}.py`, `frontend/src/{api.tsx,api-types.ts}` and the components that ask for the provider. Tests: `tests/{fakes,shelf,test_db,test_downloads_search,test_batches,test_automatic,test_api_downloads}.py`.

**Interfaces (produced):**
- `providers.sites`:
  - `Credentials(user_name: str | None = None, secret: str | None = field(repr=False), options: Mapping[str, Any] = {})`
  - `Site(id: str, name: str, address: str, media: frozenset[MediaKind], needs: Literal["account", "key", "nothing"], connect: Callable[[Credentials, str | None], ProviderAdapter], needs_app_key: bool = False)`; `connect` imports Subliminal inside
  - `SITES: tuple[Site, ...]`, now only `opensubtitlescom`
- Table and model `Provider(site unique, is_on: bool, user_name: str | None, secret: str | None, options: dict, problem_code: str | None)` in place of `provider_account`. `secret` is `Encrypted("provider_account.password")`: the sealed bytes are copied, and their purpose is part of them.
- `downloads.accounts.Account(site, sessions, app_key)`: the present `Accounts` for one site, with `store(credentials)` for `sign_in`; `remove`, `search`, `fetch`, `allowance`, `wait_for_download`, `wait_for_reserve` stay.
- `downloads.sites`:
  - `Said(quota: Quota | None, problem: FailureKind | RefusalCode | None, retry_at: datetime | None)`
  - `Answers(found: list[Candidate], said: dict[str, Said])`, `is_complete: bool` (no problem at any). A site that lacks the language or this kind of video is not asked and not in `said`.
  - `Sites(sessions, sites=SITES, app_keys)`: `search(video, languages, *, with_quota) -> Answers`; `fetch(candidate, *, within) -> bytes`; `waits(reserve: int = 0) -> dict[str, float]` (each site that is on, seconds until it may be used, 0 for now); `account(id) -> Account`. Raises `Refused("no_account")` when none is on, `Refused("language_not_offered")` when none has it.
- `Service.sites` for `Service.accounts`; `create_app(sites=...)` for `connect`.
- API: `GET /providers -> list[ProviderItem]` with `id, name, address, media, needs, is_on, problem, user_name, vip`; `PUT /providers/{id}` with `{user_name?, secret?, vip?}`; `DELETE /providers/{id}`; `GET /providers/{id}/allowance`. An unknown id is 404. `SearchItem.sites: list[{id, name, left, limit, problem, retry_at}]` for `downloads_left` and `downloads_limit`; `FoundItem.site: str` (its name) and `FoundItem.id` is `f"{provider}:{id}"`.

- [ ] **Step 1: Failing tests**
  - `test_db`: a database of 0006 with a stored account becomes one row `opensubtitlescom`, `is_on`, the same password readable, `options == {"vip": True}`; a refused one keeps `auth`; a waiting batch and its items are unchanged; without an account the table is empty.
  - `test_sites`: `search` with none on raises `no_account`; one on gives its candidates and `said["opensubtitlescom"].problem is None`; a failure is in `said` with its kind and `retry_at`, not raised; no secret in `repr(Credentials(...))`.
  - `test_providers_are_listed`; `test_an_unknown_provider_is_404`; the present provider tests on the new addresses.
- [ ] **Step 2: See them fail. Step 3: Implement. Step 4: See them pass:** `uv run pytest -q -n 8 tests/test_sites.py tests/test_db.py tests/test_downloads_search.py tests/test_batches.py tests/test_automatic.py tests/test_api_downloads.py tests/test_downloads_run.py`, then `npm test`. Present tests change only names and addresses; one that needs another expectation is a fault of this task.
- [ ] **Step 5:** Commit "refactor(providers): one connection for each site".

### Task 2: Several sites at once

**Files:** Modify `downloads/{sites,accounts,search,queue,batches,standing}.py`. Test `tests/{fakes,test_sites,test_batches,test_automatic,test_downloads_run}.py`; `fakes.py` gets a second and third site (`needs="nothing"`, `needs="key"`).

**Interfaces:**
- `Account` holds itself: a request without an answer pauses that site for 1, 2, 4 … 60 minutes, and an answer ends that. This takes the place of `Batches.note_unfetched`, `note_fetched` and `_unanswered`.
- `Batches._work`: the first sure result at a site whose wait is 0. Else, a sure one at a site that waits: `_put_off` until that site is free, code `rate_limit`, no try. Else, `not answers.is_complete`: a gap of the owner counts a try and comes back after the growing pause, and after three ends with what was found; a standing one rests as usual when a site answered, and is put off without a try when none did.
- A batch is held only when every site waits, until the smallest wait.
- `rank`: after all present criteria except `downloads`, a site without a known limit, then the larger share left; `rank` takes `quotas: Mapping[str, Quota | None]`.
- Everything that names a candidate uses `(provider, id)`: `Results._kept`, `_no_good`, the counter of failed ones.
- `Sites.switched_on`: after `PUT` of a site that was off, waiting gaps of standing batches get `retry_at = now`. After `DELETE`, waiting downloads from it go back to their gap; those by hand end as `no_account`.

- [ ] **Step 1: Failing tests** (A and B are fake sites)
  - `test_sites_are_asked_side_by_side`: A and B take 0.3 s each, the search less than 0.5 s; one that hangs ends at the limit and the other's results are there.
  - `test_equal_ids_are_two_results`; `test_a_discarded_one_does_not_hide_the_other_site`.
  - `test_used_up_takes_the_next_site`: A refuses the download with a reset in 5 h; the gap is saved from B, no batch is held, and `item.tries` is 0.
  - `test_only_the_used_up_site_has_it`: the gap waits for A's reset, the next gap is saved meanwhile.
  - `test_all_used_up_holds_the_batch_until_the_first_reset`.
  - `test_one_down_does_not_hold_up_others`; the site is asked again after 1, 2 and 4 minutes, not before.
  - `test_nothing_found_needs_all_answers`: A empty, B down: not `nothing_found`; after three tries it ends as `transient`. With B back and empty: `nothing_found`.
  - `test_automation_counts_a_try_when_one_site_answered`; none when none did.
  - `test_a_refused_key_stops_only_its_site`.
  - `test_the_reserve_is_for_each_site`: limit 1000 with 20 left and a site without a figure: the automation goes on at the second only, the owner uses both.
  - `test_the_better_fit_wins_over_the_free_site`; `test_between_equals_the_site_without_a_limit`.
  - `test_the_same_release_elsewhere_comes_later`; `test_the_same_text_is_not_checked_twice`: one timing check, and four more downloads are still possible.
  - `test_five_downloads_in_all`.
  - `test_switching_on_makes_gaps_due`; `test_switching_off_while_a_download_waits`; `test_goes_on_after_a_restart`.
- [ ] **Step 2: Fail. Step 3: Implement. Step 4: Pass**, with the files of Task 1 and `tests/test_downloads_crash.py`.
- [ ] **Step 5:** Commit "feat(providers): several sites at once".

**Checkpoint:** `/multi-review --codex` over Tasks 1 and 2 (credentials, database, what is saved), fixes, one review of the fixes if needed.

### Task 3: SubVault

**Files:** Modify `providers/{base,sites,subliminal_adapter}.py`, `downloads/search.py`. Test `tests/{test_subliminal_adapter,test_provider_contract,test_downloads_search}.py`, with answers in the form that the trial saw.

**Interfaces:** `Work.tvdb_id: str | None`, compared in `_is_same` like the other two ids. `Site("subvault", "SubVault", "https://www.subvault.tv", {EPISODE}, "nothing", ...)`. The adapter reads the answer itself and keeps Subliminal's class for matching.

- [ ] **Step 1: Failing tests**
  - `test_subvault_states_the_work`: `Work(EPISODE, title="Breaking Bad", season=1, episode=1, tvdb_id="81189", tmdb_id="1396")`, `downloads=186`, `release="DVDRip ORPHEUS"`.
  - `test_unfinished_ones_are_left_out` (`completed: false`).
  - `test_found_by_tvdb_id_is_sure`: `rank` gives `title_only is False`; found by name, with no id in the query, `True`; an answer with another TVDB id is dropped.
  - `test_the_release_group_alone_is_the_same_release`: version `NTb` and file `Show.S01E04.1080p.AMZN.WEB-DL.DDP5.1.H.264-NTb.mkv` give `fit == "release"`; `FQM` gives `"other"`; a version that states another source gives `"other"`.
  - The provider contract holds.
- [ ] **Step 2: Fail. Step 3: Implement. Step 4: Pass. Step 5:** Commit "feat(providers): SubVault".

### Task 4: SubDL

**Files:** Create `providers/subdl.py`, `providers/archive.py`, `tests/{test_subdl,test_archive}.py`. Modify `providers/{sites,subliminal_adapter}.py` (the session, the limits and the reading of names move to `providers/http.py`, as both use them), `cli.py` or the module itself for the log filter.

**Interfaces:**
- `archive.subtitle_in(content: bytes, *, season: int | None, episode: int | None) -> bytes`; raises `Unfit`. Limits: 200 entries, 5 MB for the entry taken, unpacked at most 100 times its packed size, no encrypted ones. Endings `srt ass ssa vtt sub`. Film: exactly one such file. Episode: exactly one whose name says this season and episode and no other (`S01E01`, `1x01`); in an archive for a single episode, the only file is enough.
- `subdl(key: str) -> ProviderAdapter`: search with `imdb_id` (`tmdb_id` without it, never the title alone), `type`, `season_number`, `episode_number`, `languages`, `subs_per_page=30`, `releases=1`, never `hi`. `quota` gives `None`.
- Candidate: `id` is the path without query, such as `561231-514801.zip`; the handle is that path; `Work` from `results` when that names exactly one, with this season, and this episode for the single and for `full_season`; `hi: true` → `None`, `hi: false` → `False`; `forced=None`; matches from the best of `release_name` and `releases`. `.rar`, another episode, and ranges of episodes are left out.
- 429 → `RATE_LIMIT` with `retry_after=retryAfterSeconds`; `status: false` about the key, 401 and 403 → `AUTH`.
- Storing a key makes one search to prove it.

- [ ] **Step 1: Failing tests**
  - `test_archive`: one film file; a pack of seven gives the right bytes for E03; two for one episode, `S01E01E02`, none, two film files, a path `../../x.srt` beside the fitting one, 201 entries, a bomb, an encrypted entry, a cut-off ZIP: each `Unfit` except the path one, which gives the fitting file and writes nothing.
  - `test_a_film_and_an_episode`: the parameters sent, and the candidates of the trial's answers; `test_hearing_impaired_yes_is_not_known`; `test_rar_is_left_out`.
  - `test_a_season_from_one_pack_costs_one_download`: seven fetches, one request; after an hour, or above 20 MB in all, it is fetched again.
  - `test_used_up_says_until_when`; `test_a_wrong_key`.
  - `test_the_key_is_nowhere`: with every logger at DEBUG, search, fetch, a refusal, a redirect and an unreachable site; the key is in no record, exception, `repr`, row or API answer. The database file has it only sealed.
  - A file that is no ZIP goes on to the present check of the text. The provider contract holds.
- [ ] **Step 2: Fail. Step 3: Implement. Step 4: Pass**, with `tests/test_subliminal_adapter.py` after the move. **Step 5:** Commit "feat(providers): SubDL".

### Task 5: The pages

**Files:** Modify `frontend/src/components/{ProviderAccount,Found,FindSubtitle,GetMissing,Batches,DownloadState,reasons}`, `pages/Settings.tsx`, `api/routes/providers.py`, `docs/{02-PROFILES,03-ARCHITECTURE,04-UX,install}.md`. Create `components/ProviderSite.tsx`: a row with name, what it has, state and buttons, and the form that the site needs (account, key or none). Tests beside them.

**Texts:** "Series only. No account needed."; "Turn on", "Turn off"; "Needs a free key. You can make one on SubDL."; "SubDL does not say how many downloads are left, so nothing is kept back for you there."; "{site} did not answer. These are from the others."; "None of the sites has a {language} subtitle for this video."; "All subtitle sites allow no more downloads for now. SubMon goes on by itself {time}."; reserve "Keep for downloads by hand, on each site that says what is left".

- [ ] **Step 1: Failing tests:** each text; each result names its site; the allowance of two sites; a site that failed is named with the others' results below; key trimmed, never shown again, `autoComplete="new-password"`; a refused key keeps the form; no page says "OpenSubtitles.com" where it means all (search the sources, the site's own form left out); 320 px, touch, light and dark.
- [ ] **Step 2: Fail. Step 3: Implement. Step 4: Pass:** `npm test`, `npm run lint`, `npm run build`. **Step 5:** Commit "feat(providers): the pages".

**Checkpoint:** `/multi-review --codex` over Tasks 3 to 5, fixes, one review of the fixes if needed.

### Task 6: The whole way in a browser

**Files:** Create `frontend/e2e/providers.spec.ts`. Modify `backend/tests/{web_server,fake_subtitle_site}.py`: three sites, and commands for one that is down, used up or refuses its key.

- [ ] **Step 1: Write the tests:** switch on the second site and get a subtitle from it by hand; a season with the first site used up; an automation with one site down; a wrong key and then a right one; switch a site off and undo its subtitle; the same on the phone.
- [ ] **Step 2: Run them, fix what they find.** Then the full backend, Vitest and e2e runs, in the background.
- [ ] **Step 3:** Commit "test(providers): three sites, one down". Tell the owner; push `stage-2a` as a backup after the scan for secrets, `dev` only with their yes.
