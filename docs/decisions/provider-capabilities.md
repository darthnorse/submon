# What each subtitle provider can do

Checked on 2026-12-25 (UTC) with `spike/probe_providers.py`, using *The Matrix* (1999) and *Breaking Bad* S01E01.

- **Verified live**: seen in a real answer that day.
- **Documented**: stated by the provider or present in Subliminal 2.8.0, but not seen in a real answer.
- **Unknown**: not established. Do not build on it.

## OpenSubtitles.com

| Topic | Finding | Status |
|---|---|---|
| Address | `api.opensubtitles.com/api/v1`; VIP accounts use `vip-api.opensubtitles.com/api/v1` | Verified live |
| Authentication | App key, plus username and password. The VIP address answered 401 to a search with only an app key | Verified live |
| Request rate | Login 1 per second. Search and download 50 per second on the VIP address | Verified live |
| Account allowance | The VIP account shows 1,000 downloads a day | Verified live |
| App allowance | While the account showed 0 left, a download worked and reported 99 left. This fits a separate allowance of 100 for an app in dev mode | Verified live; the reason is inferred |
| Allowance after dev mode | Whether SubMon then shares the account's 1,000 with other apps | Unknown |
| Media | Movies verified live. Episodes documented | Mixed |
| Swedish | Results found | Verified live |
| Spanish | Separate codes: `es` Spanish, `sp` Spanish (EU), `ea` Spanish (LA) | Code list verified live; results under `sp` and `ea` not seen |
| `es` results | Some release names say "Europeo", so `es` does not reveal the region | Verified live |
| Flags | Hearing impaired, forced, machine translated, AI translated | Verified live |
| Search quality | A title search for "the matrix" also returned the sequels, *The Silence of the Lambs* and *The Lord of the Rings* | Verified live |
| Terms for third-party apps | Whether a public project may ship one app key | Unknown |

## SubVault (formerly Gestdown)

| Topic | Finding | Status |
|---|---|---|
| Address | `api.subvault.tv` | Verified live |
| Authentication | None | Verified live |
| Limits | No limit reported in the answers | Unknown |
| Media | Episodes only | Documented |
| English | 6 results | Verified live |
| Spanish | The search worked and found nothing for this episode. One generic Spanish code | Verified live |
| Swedish | The language is listed. The request budget ran out before the search | Documented |
| Download | Not tried, for the same reason | Unknown |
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
| Search limit | The owner recalls 2,000 calls a day | Unknown |
| Swedish | 11 results | Verified live |
| Spanish | 6 results, all under one code, `ES` | Verified live |
| Media | Movies verified live. Episodes documented | Mixed |
| File format | Links end in `.zip`, `.rar` or `.txt`. The download was refused by the daily limit, so no file was opened | Links verified live; contents unknown |
| Flags | Hearing impaired yes; no forced field seen | Verified live |
| Terms for third-party apps | The site refuses automated reads | Unknown |

## What this means for SubMon

1. A title match is not enough. Compare title and year, use known ids, and check the timing before replacing anything.
2. Show the Spanish region only when the provider states it. Only OpenSubtitles.com does.
3. Other apps on the same accounts use up the daily allowance. Show what is left, and treat a used-up allowance as "try later", never as "nothing found".
4. SubDL needs its own adapter that removes the key from links and can open ZIP and possibly RAR files.
5. Before release, find out how a public project may supply its OpenSubtitles.com app key.
