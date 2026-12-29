# Automatic subtitles

Status: approved by the owner, 2026-12-28.

## Intent

Set and forget. A new episode lands on the disk; SubMon notices it, looks at what is there, gets only what is missing or bad, confirms the timing and saves it, without a click. Off by default, switched on for each library folder.

**Done when** a browser test with the fake subtitle site shows that whole way, from a new file to a saved and checked subtitle, and it goes on by itself after a restart, a used-up limit, a media server or disk that is away, and when no good subtitle exists yet.

## Non-goals

- The backlog. It is the next plan, on the same parts, after new files have worked on the real library.
- Other providers, Sonarr/Radarr hints, upgrades of subtitles that are good already.

It has failed, even if it runs, when it saves a wrong subtitle, changes a file that cannot be put back, spends downloads on what is not missing or bad, or asks so often that it is no less work than by hand.

## Approaches to noticing a new file

Scans run every night, every six hours or by hand, so none of them can begin 15 minutes after a file arrives.

1. **Ask the media server for its newest videos every five minutes (chosen).** One short request for each library, no disk is woken. A video that SubMon does not know, or of another size, has its folder scanned, and that scan decides what exists. Tried on test servers: Plex, Jellyfin and Emby list the newest first, with path and size.
2. Watch the folders (inotify). Immediate, but changes made on a disk below a union or network filesystem are not reported, without any error.
3. Scan everything more often. Simple, but it reads every folder and keeps disks awake.

The usual scans stay and find what 1 misses, such as a video replaced under the same name on a server that keeps its old date.

## How it goes

| Step | Rule |
| --- | --- |
| Which videos | Found or replaced after the switch was turned on, in a folder where SubMon may save. |
| Wait | 15 minutes after SubMon last saw the file change. It looks at the file again first; one that has changed waits anew. |
| Ready | The server has said what it is, its tracks and the languages beside it are read, and nothing is left to judge on the server. |
| Look first | A text inside the video counts. A text beside it is compared with the video once for each version of both files. |
| Beside it, right | Nothing is done. |
| Beside it, off by a confirmed correction | Corrected, original kept, undo in Activity. |
| Beside it, not confirmed | A replacement is looked for. It takes its place only when its own timing is confirmed against the same video; original kept, undo in Activity. Otherwise the file stays as it is. |
| Missing | As in a batch: up to five subtitles, saved only with language and timing confirmed, and only if the profile still wants it. |

A file that SubMon changed and another program changed again is left alone from then on. Undo by the owner also ends automation for that video and language.

**No good subtitle yet:** again after 1, 3 and 8 hours, then daily for two weeks, then weekly until three months have passed. After the first five downloads, one more a day at most, and never one that was tried before.

**Asking:** only after a day without success, about the best that was found. It goes on looking meanwhile, and takes the question back when it finds a sure one.

**Very many at once:** more than 100 new videos waiting in a folder stop the automation there, and one question asks whether to get them. Yes, or leave these out.

**A reserve for downloads by hand:** the automation stops when 20 of the account's downloads are left for the day, or a quarter on a small account (5 of 20). The setting can be 0, which uses everything. (owner, 2026-12-28) It goes by what the site says is left, and goes on by itself after the reset. What the owner asks for goes first and may use the reserve.

**Away:** a server, disk, account or site that is away uses up no try.

## Shape

- `servers`: `newest(library)` for the three kinds, a single page.
- `worker`: asks every five minutes for libraries with the switch on, and queues scans of single folders.
- `downloads/automatic.py`: decides what is due and hands it to the existing downloads and timing checks, in the same thread, after everything the owner asked for. No second way to fetch, check, save or undo.
- Migration `0006`: the switch and its time on `root`; a table with one row for each video and language: state, tries, next try, last reason. 0001 to 0005 stay as they are.
- Events carry who did it. Until now every saved subtitle is recorded as the owner's.
- Pages: the switch with the library folder, the reserve under Subtitle providers, Activity shows what was got, what is tried again and when, and the questions.

## Order of work

1. Noticing. 2. Missing subtitles: waiting, tries, the reserve, a used-up account, very many at once. 3. Wrong timing beside the video. 4. Pages. 5. The browser test of the whole way, with restart, a used-up account and outages.

One review after 3, as 2 and 3 write to the library, and one of the fixes. Fake site only; no real download and no change to the real library while building.
