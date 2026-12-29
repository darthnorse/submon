# More subtitle sites

Status: approved by the owner, 2026-12-28, with the four proposals at the end as they stand.

## Intent

SubMon finds more of what is missing because it asks several sites instead of one. For the owner it stays one search, one list and one automation. The code is changed once so that a further site is an adapter and one entry in a list, and nothing around it changes.

**Done when** SubVault and SubDL work beside OpenSubtitles.com, by hand, in a batch and in the automation, and a browser test with fake sites shows that one site that is down, used up or refused does not hold up the others.

## Non-goals

- Subtis. It is next, and proves that the seam holds. What it will still need: its adapter must say which film a result is for, which the site itself was seen to get wrong (*Reloaded* filed under *The Matrix*).
- Addic7ed directly: no official API. SubVault says that it searches Addic7ed and SuperSubtitles.
- An order of sites that the owner sets, and different rules for each site.
- Figures on what each site is worth. Downloads already store their site, so those can be counted later. Searches are not stored, so "how often did this site find nothing" will only be known from the day it is built.

It has failed, even if it runs, when a wrong subtitle is saved because a site was vague, when a SubDL key gets into a log, the database in the clear or a page, or when a second site makes the first slower or less reliable.

## Approaches

1. **Ask all sites that are on, at the same time, and make one list (chosen).** Searches cost no downloads, and the best subtitle wins wherever it is. Each search sends a request to every site.
2. Ask one after the other, the next only when the one before has nothing sure. Fewer requests, but "nothing sure" is known only after downloads and timing checks, so the first site's allowance goes on poor matches while a better one waits elsewhere.
3. Put a second account beside the first in the present code. The least work now, and the same refactoring again at the third site.

## For the owner

**Settings, Subtitle providers.** One row for each site, with dividers. New sites are off until switched on, as a search tells the site which title is looked for.

```
OpenSubtitles.com     Movies and series                        On
                      ann, VIP. 812 of 1,000 downloads left.
                      Change   Remove
----------------------------------------------------------------
SubVault              Series only. No account needed.    Turn on
----------------------------------------------------------------
SubDL                 Movies and series. Needs a free key.
                      Key [                    ]            Save
----------------------------------------------------------------
Keep for downloads by hand   [20]  on each site with a daily limit
```

**Search.** One list, the best first, and each result names its site. What is left is shown for each site that says so. A site that did not answer is named above the list, and the results of the others are shown anyway.

```
14 subtitles found. SubDL did not answer.

Show.S01E04.1080p.AMZN.WEB-DL-NTb       Made for the same release
OpenSubtitles.com                                             Get
NTb                                     Made for the same release
SubVault                                                      Get
```

## Rules

| Topic | Rule |
| --- | --- |
| Which result first | The order of today (right language, right work, fit to the release). Between equals, a site without a known limit comes first, then the one with the largest share left. |
| Used up | That site gives no more until its reset. The next best at another site is taken. |
| Only a used-up site has more to try | The gap waits for that reset. This is not a try, and other gaps go on. |
| A site does not answer | It is left alone for 1, 2, 4 and up to 60 minutes, by itself. The others go on. |
| "Nothing found" | Said only when every site that is on and has the language answered. Otherwise a gap the owner asked for tries again, three times at most as now, and then says which site was missing. In the automation it counts as a try when at least one site answered; its later tries reach the missing one. |
| A refused account or key | That site stops and Settings says so. The others go on. |
| All sites are held | Only then does the whole batch wait, until the first is free. |
| Tries for a gap | Five in all, as now, not five for each site. |
| The same subtitle on two sites | One with the release name, language and form of one already tried goes behind the others. If the text turns out to be the same as one tried for this gap, that result stands: no second timing check, and it does not count towards the five. The download itself is spent. |
| Reserve | The one setting holds for each site with a limit: 20, or a quarter when that is less, so 5 of 20. A site that does not say what is left has no reserve, as now; SubDL is one. |
| A site is switched on | Gaps of the automation that wait for a later try become due, one after the other, as there is now somewhere new to look. |
| A site is switched off | It is not asked again, and its account or key is kept until the owner removes it. Subtitles from it stay, with undo. What waits to be fetched there goes back to its gap. |
| No site is on | As today without an account: SubMon says what to do. |

Language, timing, saving, history and undo are the same for every site.

## What the code needs

**Found while reading: the SubVault adapter works, but SubMon would throw away every result.** The ranking drops an episode whose season and number are not stated, and that adapter states neither. So would it for Subtis, which states no title. For SubVault:

- It states season and number from the answer, and the show.
- A show found by its TVDB id counts as known by id. `Work` gets `tvdb_id`, and the ranking compares it. Without that, the automation would never take anything from SubVault, as it takes nothing found by title alone. That stays so for shows without a TVDB id.
- Its results name only a version such as "NTb", so they would always rank last. The release group alone, when it is that of the file, counts as the same release. The timing check decides anyway.
- A version is too short for the rule that lets one episode confirm the timing of another. Likely corrections from SubVault are therefore asked about more often.

**Parts**

- `providers/sites.py`: the list of sites. For each its id, name, web address, what it has, what it needs (account, key or nothing) and how to connect. Limits and names stand only here and in the adapter.
- `downloads/accounts.py` becomes the connection to *one* site: sign-in, lock, pauses, what is left. Its rules stay, its constants go.
- `downloads/sites.py`, new, is all that search, queue and batches know. It asks the sites side by side, at most one request for each site at a time and 30 seconds in all, and returns the results, which sites did not answer and why. It fetches at the site of the result, and says which sites are free, and when the next one is.
- Results are told apart by site *and* id in all four places that now use the id alone (kept searches, refused ones, failed ones, API). Ids of two sites can be equal.
- `queue.py`: a refusal puts off only the downloads that wait for the same site.
- `batches.py`: `held_by` stays, for when all are held. A single gap waits by its own `retry_at`.

**Migration 0007.** The table `provider` takes the place of `provider_account`: site, on or off, user name (may be empty), secret (may be empty), options (VIP), problem. The account of today is copied and is on. The sealed value is copied as it is and keeps its purpose string, or it could no longer be read. "Cannot be decrypted" and "needs none" are told apart by what the site needs. 0001 to 0006 stay as they are.

**API.** `GET /providers` lists all with name, needs, state and problem. `PUT` and `DELETE /providers/{id}`, and `GET /providers/{id}/allowance`, take the place of `/providers/opensubtitles`. Search answers carry the site of each result, and for each site what is left or why it did not answer.

**Texts.** Of the 45 lines that say "OpenSubtitles.com", those about its account and key stay with it. The others name the site that is meant, or say "the subtitle sites" when it is about all.

**SubDL**, an original adapter, no Bazarr code:

- The key is in every address, and the site repeats it in its links. The adapter keeps only the path without the key, and adds the key when it sends. Failures never carry an address, and the log filter that hides Plex PINs gets the same for this key. A test searches log, database and API answers for the key.
- A ZIP is opened in memory, with limits on files, unpacked size and ratio. No name in it is ever used as a path. Exactly one file must fit: the only subtitle of a film, or the one of a season pack that names this episode. Otherwise the result is unusable, and SubMon does not guess. Reading the episode from a name is allowed here because it is the subtitle's, and language and timing are still checked.
- A pack that was fetched is kept in memory for an hour, 20 MB at most for all, so that a season from one pack costs one download and not ten.
- RAR is left out: opening it needs a program whose licence does not fit. One of 41 results in the trial was one.

## What the trial showed (2026-12-28)

7 and 8 searches, 2 and 3 downloads; details in `provider-capabilities.md`. It changes this:

- Both sites work, with Swedish on both. SubVault states show, season, number, TVDB and TMDB id.
- SubVault says whether a subtitle is complete. Unfinished ones are left out.
- Most SubDL results for an episode are season packs, so keeping a fetched pack matters as much as thought. RAR is rare (1 of 41) and can be left out.
- SubDL never says what is left, only that it is used up, with the time of the reset. **So the reserve cannot work there, and the automation may use all 50.**
- SubDL's mark "hearing impaired" was wrong on both files opened. A yes counts as not known, a no as a no. With a profile that asks for one form, the automation then leaves the marked ones for the owner to choose.

Terms for apps are still unknown for both. If they forbid the use, that site is dropped and the rest stands.

## Order of work

1. Try both sites. Done.
2. The seam with OpenSubtitles.com alone, migration included. Nothing changes for the owner, and the present tests must pass with changes to names only.
3. The rules above, with two fake sites: used up, down, refused, equal ids, the same text twice.
4. SubVault, then SubDL.
5. Pages and texts, phone included.
6. The browser test, and one full local run.

Reviews with `/multi-review --codex`: after 3, as 2 and 3 touch credentials, the database and what is saved, and after 5. Steps 2 to 6 use fake sites only.

Nothing goes to `dev` before the owner has judged the automation on its first new episodes and says yes.

## For the owner to decide

Each has a proposal that holds unless changed.

1. **New sites are off until switched on.** The other way finds more at once, but contacts new sites without being asked.
2. **The best match wins, limits only decide between equals.** The other way, free sites first, saves allowance and takes poorer matches.
3. **One reserve number, applied to each site.**
4. **SubVault before SubDL.** If the gaps are mostly films, SubDL goes first, as SubVault has only series.
