# What each subtitle provider can do

Checked on 2026-12-25 (UTC) with `spike/probe_providers.py`, using *The Matrix* (1999) and *Breaking Bad* S01E01.

Searches at OpenSubtitles.com were repeated on 2026-12-27 through SubMon's own search code, with the IMDb ids of both titles, for every kind of Spanish, and for the first page of each answer.

SubVault and SubDL were tried again on 2026-12-28 with 7 and 8 searches and 2 and 3 downloads: *The Matrix*, and *Breaking Bad* S01E01 and S03E02.

- **Verified live**: seen in a real answer that day.
- **Documented**: stated by the provider or present in Subliminal 2.8.0, but not seen in a real answer.
- **Unknown**: not established. Do not build on it.

## OpenSubtitles.com

| Topic | Finding | Status |
|---|---|---|
| Address | `api.opensubtitles.com/api/v1`; VIP accounts use `vip-api.opensubtitles.com/api/v1` | Verified live |
| Authentication | App key, plus username and password. The VIP address answered 401 to a search with only an app key | Verified live |
| Request rate | Login 1 per second. Search and download 50 per second on the VIP address | Verified live |
| Account allowance | VIP accounts show 1,000 downloads a day | Verified live |
| App allowance | While the account showed 0 left, a download worked and reported 99 left. This fits a separate allowance of 100 for an app in dev mode | Verified live; the reason is inferred |
| Allowance after dev mode | Whether SubMon then shares the account's 1,000 with other apps | Unknown |
| Media | Movies and episodes | Verified live |
| Search by id | A film by its IMDb id, an episode by the show's IMDb id with season and episode number. Every result was for the right film or episode: 64 for the film, 26 for the episode | Verified live |
| What a result is for | Each states kind, title, year and ids; an episode also its season, its number and the show's title and ids | Verified live |
| Subtitles in parts | 10 of 50 results for the film were two files, one for each half. SubMon leaves these out | Verified live |
| Swedish | Results found | Verified live |
| Spanish | Separate codes: `es` Spanish, `sp` Spanish (EU), `ea` Spanish (LA) | Code list, `es` and `ea` verified live; results under `sp` not seen |
| Spanish regions | Rarely stated. Film: 48 of 50 results `es`, 2 `ea`. Episode: all 26 `es` | Verified live |
| `es` results | Some release names say "Europeo", so `es` does not reveal the region | Verified live |
| Flags | Hearing impaired, forced, machine translated, AI translated | Verified live |
| Machine translation | One result for the episode was marked as translated by AI. None had the other mark; by the provider's documentation, a search leaves those out unless asked | AI mark verified live; the rest documented |
| Download | Two downloads through SubMon's own code on 2026-12-27: plain subtitles in the language that was stated, read without a problem. With all checks they took 7 and 12 seconds | Verified live |
| Download link | Subliminal counts on three hours. Whether it works more than once is unknown | Documented |
| Search quality | A title search for "the matrix" also returned the sequels, *The Silence of the Lambs* and *The Lord of the Rings*. With the year, the first 50 of 888 were all for the right film. "Breaking Bad" S01E01 also returned 2 results for *The Bad Guys: Breaking In* | Verified live |
| Sign-in answer | Has fields for the address to use and for whether the account is VIP. SubMon does not use them yet | Verified live |
| Terms for third-party apps | Whether a public project may ship one app key | Unknown |

## SubVault (formerly Gestdown)

| Topic | Finding | Status |
|---|---|---|
| Address | `api.subvault.tv` | Verified live |
| Authentication | None | Verified live |
| Limits | No answer says anything about a limit, downloads included | Unknown |
| Media | Episodes only | Documented |
| Where they are from | Its page says Addic7ed and SuperSubtitles. All results seen say Addic7ed | Verified live |
| Show | Found by TVDB id. The answer has its name, TVDB id and TMDB id | Verified live |
| Episode | Each answer states show, season and number | Verified live |
| English | 6 results for each of two episodes | Verified live |
| Swedish | 2 and 1 results | Verified live |
| Spanish | The search worked and found nothing for either episode. One generic Spanish code | Verified live |
| Release | Only a version such as `FQM`, `720p.ORENJI` or `DVDRip ORPHEUS`; the field `release` was empty | Verified live |
| Unfinished ones | Each result says whether it is complete. All seen were | Verified live |
| Download | Two, plain SRT, 412 and 676 lines | Verified live |
| Flags | Hearing impaired yes, forced no | Verified live |
| Terms for third-party apps | Not found on the pages read | Unknown |

## Subtis

| Topic | Finding | Status |
|---|---|---|
| Address | `api.subt.is/v1` | Verified live |
| Authentication | None | Verified live |
| Limits | No limit reported in the answers | Unknown |
| Media | Movies only | Documented |
| Languages | Spanish only. Answers do not state a region | Verified live |
| Download | Plain SRT, through a redirect to another host | Verified live |
| Exact and loose matches | The exact file name was not found; the loose search returned one result | Verified live |
| Labels | That result was filed under *The Matrix* but named `The.Matrix.Reloaded.2003…`. Its dialogue belongs to the first film | Verified live |
| Flags | None | Verified live |
| Terms for third-party apps | Not found on the pages read | Unknown |

## SubDL

| Topic | Finding | Status |
|---|---|---|
| Address | `api.subdl.com/api/v1/subtitles`; files from `dl.subdl.com` | Verified live |
| Authentication | API key in the address | Verified live |
| Key exposure | Each result's download link contains the caller's API key. Never log, store or show these links | Verified live |
| Limits | 50 downloads a day on a free account, reset at midnight UTC | Verified live |
| Used up | 429 with `limit`, `retryAfterSeconds` and `resetAt` | Verified live |
| What is left | Neither searches nor downloads say it | Verified live |
| Search limit | The owner recalls 2,000 calls a day | Unknown |
| Search by id | A film by its IMDb id, an episode by the show's IMDb id with season and number. `results` names the work, with IMDb and TMDB id | Verified live |
| Swedish | 11 results for the film, 1 season pack for the series | Verified live |
| Spanish | 6 results for the film, all under one code, `ES` | Verified live |
| Season packs | A search for one episode also gives packs, marked `full_season`, without an episode number: 22 of 25 in English. The one opened had a file for each episode, named with S01E01 | Verified live |
| File format | ZIP mostly. Of 41 results for film and series, 1 was RAR | Verified live |
| Language codes | `SV`, `EN` and `ES` were seen in answers. The codes of the other languages were not tried | Unknown |
| Hearing impaired | A search with `hi=1` gives only those marked so. Two files with the mark were opened, and neither had sounds or speakers in it. Do not trust a yes | Verified live |
| Forced | No field seen | Verified live |
| Terms for third-party apps | The site refuses automated reads | Unknown |

## What this means for SubMon

1. A title match is not enough. Compare title and year, use known ids, and check the timing before replacing anything.
2. Show the Spanish region only when the provider states it. Only OpenSubtitles.com does.
3. Other apps on the same accounts use up the daily allowance. Show what is left, and treat a used-up allowance as "try later", never as "nothing found".
4. SubDL needs its own adapter that removes the key from links and can open ZIP and possibly RAR files.
5. Before release, find out how a public project may supply its OpenSubtitles.com app key.
