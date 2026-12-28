# 0001: Technical spike

Date: 2026-12-24, updated 2026-12-25 and 2026-12-27 after the checks on unRAID, and with sync on real films. Design: [stage 0 technical spike](../superpowers/specs/2026-12-24-stage-0-spike-design.md).

## Outcome

SubMon can be built as planned. One criterion was missed at first: an unRAID user share refused both ways SubMon moved
files. A third way was added and passes every check there. Several answers rest on generated data, and some things were
not tested at all.

### Not proven yet

1. **Sync against modern surround sound, with real cuts between releases, and from a real network share.** The film with
   six channels that was tested is from 1946 and was not confirmed. See "Sync" below.
2. **SubDL downloads.** The daily limit was used up, so no SubDL file was opened.
3. **SubVault downloads and Swedish.** The request budget ran out first.
4. **Regional Spanish from OpenSubtitles.com.** The codes exist, but no result under them was seen.
5. **How a public project may supply its OpenSubtitles.com app key.**
6. **Real subtitle files.** Language was measured on sentences from Tatoeba, not on film dialogue.

Folder swaps during a file change were on this list, too. SubMon now holds the folders open, and the check of
2026-12-27 swaps one in the middle of a change: see [5. File changes](#5-file-changes).

## Answers

| # | Question | Answer | Criterion |
| --- | --- | --- | --- |
| 1 | Read tracks and extract text subtitles? | Yes | Met |
| 2 | Recognize subtitle language safely? | Yes, and it says "unknown" when unsure | Met |
| 3 | Sync, and refuse when it should? | Yes, also against the sound of films that were not used to choose the limits | Met on 11 films, see what they do not show |
| 4 | Use the owner's providers? | Search works on all four; downloads work on two and are unproven on two | Recorded per provider |
| 5 | Write without ever overwriting? | Yes on ZFS, tmpfs and an unRAID share | Met, after a third way to move files was added |

### 1. Tracks and text

Generated MKV and MP4 files with known tracks are probed with FFprobe and extracted with FFmpeg. Languages, titles,
forced, default and hearing-impaired flags and the extracted text match what was generated. Image subtitles are
recognized and never treated as text. The evidence is the test suite; there is no separate benchmark.

- FFmpeg can report success after losing data, so any error message counts as a failed extraction. Healthy real files
  with harmless messages may be refused; check this on real files.
- Subtitle times are measured from the start of the video track.

### 2. Language

Source: [language.json](../../spike/results/language.json). Tatoeba sentences in nine languages: English, Spanish,
Swedish, Danish, Norwegian Bokmål, Portuguese, Italian, French and German.

| Sample | Files | Correct | Unknown | Wrong |
| --- | --- | --- | --- | --- |
| Full length, 300 sentences | 1,800 | 1,800 | 0 | 0 |
| Heavy markup | 1,800 | 1,800 | 0 | 0 |
| Forced only, 15 sentences | 1,800 | 1,796 | 4 | 0 |
| Very short, 5 sentences | 1,800 | 565 | 1,235 | 0 |
| Two languages in one file | 2,400 | 2,400 | 0 | 0 |

- Danish, Norwegian and Swedish were never confused with each other.
- A film-length file (1,200 sentences) takes 0.21 to 0.28 s, so 50,000 of them take about 3 to 4 hours one at a time.
  Memory peaks at 199 MB.
- Text under 200 characters is reported as too short.
- A second language scattered thinly through a file can be missed.
- Region is always unknown. Text never decides between es-ES and es-419.

### 3. Sync

Source: [sync_real.json](../../spike/results/sync_real.json), made by `spike/bench_sync_real.py`, which lists the films,
addresses and licences. First built on ffsubsync, which passed on generated speech but refused 125 of 126 fitting
subtitles against real film sound and accepted 9 of 136 wrong ones against a text track. It was replaced.

**How it decides.** One shift and one speed are looked for over the whole film. Then every stretch of 80 lines (50 against
a text track) looks for a shift of its own within a minute of that. A subtitle is confirmed only if:

- it has at least 100 lines;
- stretches holding 70% of the lines want the same shift, within 0.6 s;
- no stretch clearly wants another one;
- the first 25 and the last 25 lines, each looked at alone, want it too;
- at most a quarter of the lines in a row says nothing, as during songs.

There is no search for cuts: on real films it found pieces that fit by chance and moved good lines by minutes. When 80% of
the lines agree but something above fails, the correction is only offered as a suggestion.

The limits are `LIMITS` in `backend/src/submon/sync/service.py` and the constants in `evidence.py`. They were chosen on six
films (`tuning` in the results) and committed before any film of the test was looked for.

**Test on other films, run once.** Twelve titles of 32 to 101 minutes: eight films, one documentary and three episodes of
one series; spoken English, Swedish, Mandarin and Hindi. Which subtitle fits which copy was decided before, and without the
engine, by where the sound rises after line starts. For Neecha Nagar none did, so it only counts under other releases.
Right means the median line of every part is within 0.5 s.

| | Against the sound, 11 titles | Against a text track, 4 titles |
| --- | --- | --- |
| Fitting, as published | 10 of 11 confirmed right | 4 of 4 |
| Shifted by 0.5 to 60 s | 80 of 88 | 32 of 32 |
| 25/23.976 drift, both ways | 20 of 22 | 8 of 8 |
| **Together** | **110 of 121 (91%)** | **44 of 44** |
| Cut in the middle, by 1.5 or 8 s | 0 of 44 confirmed | 0 of 16 |
| Cut at the last 25 lines | 0 of 44 | 0 of 16 |
| Cut at the first 25 lines | 0 of 44 | 0 of 16 |
| Other film | 0 of 489 | 0 of 165 |
| Other episode of the same series | 0 of 24 | 0 of 24 |
| Second half from another film | 0 of 123 | 0 of 56 |
| Excerpt of 30 lines, right or wrong film | 0 of 193 | 0 of 71 |
| Right film, 300 s off, out of reach | 0 of 11 | 0 of 4 |

- **Nothing wrong was confirmed**, and no part of a confirmed one was more than 0.5 s off. The cases are not independent:
  they are made from the subtitles of twelve titles.
- **All 11 misses are one title:** The Stranger, the only one with six channels. Its last 25 lines did not agree. The only
  subtitle that fits this copy was written by speech recognition from that very sound. All other stretches agreed within
  0.02 s, and all nine suggestions made for it were right. Without this title it is 110 of 110.
- **Subtitles of other releases, six:** one was corrected rightly (His Girl Friday, French), five were refused.
- **A suggestion can be wrong.** Neecha Nagar got one that leaves lines up to 2.5 s off. After a cut of 1.5 s in the middle,
  54% to 74% of the lines are right; after one near the start, at least 93%. It must never be saved unasked.
- **Lines missing** make it say less: with every second line gone 7 of 11 are still confirmed, with four of five gone 3.
- **A text track passes on its own error,** as the subtitle is matched to it and not to the film.

**The ear.** Speech is found by Silero VAD 6.3 (MIT), computed with numpy from its published weights (1 MB,
`silero.npz`, made by `spike/silero_weights.py`; the licence is beside it). The webrtc detector, with the same rule,
confirmed 1 of 66 fitting subtitles of the tuning films where Silero confirmed 65. Running it with onnxruntime gives the
same answers but would add about 41 MB and more packages.

**Time and memory.** An episode takes 2 to 3 s and a film 6 to 13 s when the file is in memory. The tools use up to
350 MB. FFmpeg reads the whole video file, so a slow share decides the time: 7.7 GB at 100 MB/s took 77 s for FFmpeg
alone. The time limit therefore grows with the file: 5 minutes and 40 s for each GB, 45 minutes for 60 GB, for one pass
over the file. Reading each text track is a pass of its own.

Other facts:

- A subtitle with damaged text is refused, because rewriting it would lose the damaged letters for good.
- SubMon rewrites the times in the original text and leaves everything else in it alone.

Not shown by this: modern surround mixes, animation and music films beyond one, languages other than those above and
Polish, real cuts between releases beyond these six, text tracks inside a video (another language's subtitle of the
same film stood in for them), and a real network share.

### 4. Providers

Details: [what each provider can do](provider-capabilities.md).

| Provider | Search | Download | Swedish | Spanish region |
| --- | --- | --- | --- | --- |
| OpenSubtitles.com | Works | Works | Works | Stated by the provider; results not seen |
| SubVault | Works, episodes only | Not tested | Listed, not tested | Not stated |
| Subtis | Works, movies only | Works | Not offered | Not stated |
| SubDL | Works | Refused by the daily limit | Works | Not stated |

### 5. File changes

Two sources: the test suite (`backend/tests/test_files.py` and `test_files_crash.py`), run on ZFS and tmpfs, and the
standalone check that also runs on unRAID, with results in [filesystems.json](../../spike/results/filesystems.json).

- **Test suite:** create, rename, replace and undo were each killed at every step, with all three ways of moving a file.
  Recovery always ended with the original files or the finished result, also when recovery itself was killed. Sixteen
  processes racing to create the same file 50 times gave exactly one winner each time.
- **Standalone check:** the same kills for changes and undo, using the way of moving files that the filesystem supports,
  and 8 processes racing 25 times.

- **unRAID** (`shfs`, with hard links switched off): a rename that refuses to overwrite gives `EINVAL` and a hard
  link gives `EPERM`. Creating a file only if its name is free works: 8 processes racing for 200 names gave one winner
  each.
- There SubMon claims the free name with a small link that leads nowhere and names the operation. It checks that the
  link is still its own and renames the finished subtitle over it. No half-written file is ever visible, no content is
  copied, and the file keeps its date and permissions. After a crash, the link shows whose claim it was.
- A program that opens the claimed name in that instant gets an error instead of losing its work.
- Before SubMon takes an original away, it claims the private name the same way. If that is not possible, nothing has
  been moved yet.
- On a completely full disk, claiming can fail after the original was taken. The original is then kept under its private
  name and put back by the next recovery that finds space.
- **Known limit of this method:** a file that another program moves to the same name between that last check and the
  rename, a few microseconds, is lost. The other two methods do not have this gap. Turning on hard links in unRAID
  avoids it.
- unRAID may put the claim on another disk than the subtitle. SubMon checks afterwards that the claim is gone. The
  [unRAID check](../unraid-filesystem-check.md) passes for this case too, between a cache drive and an array disk.
- On 2026-12-27 the check was run again on an unRAID share with the code that holds folders open, on kernel
  6.18.58-Unraid. All nine checks passed, with the claim as the way to move files. New are the write test that comes
  before a folder may be written, and the swap of a folder for a link in the middle of a change.
- Two earlier versions claimed the name with an empty file. Reviews found that recovery could mistake another program's
  new file for the claim, so they were replaced.
- A file others can reach is moved to a private name and checked there, so an edit saved meanwhile is kept.
- Recovery finishes only when the files show the outcome. An unmounted library that shows
  an empty folder is left for later. One whose mount folder holds other files is not recognized yet; stage 1 gives each
  library an identity for that.
- After a replacement, the original stays beside the new file as `.submon-<id>.bak`. How long to keep it is undecided.

## What changes in the design

1. Match on year and known ids as well as title. A title search returned other films, and one provider's file carried
   the name of a different film.
2. Show a Spanish region only when the provider or an existing tag states it.
3. Treat a used-up allowance as "try later", never as "nothing found", and show what is left.
4. Write the SubDL adapter ourselves. Its links contain the user's key and must never be stored, logged or shown.
5. Confirm timing by many stretches that agree, not by one confidence number. Whatever is not confirmed is a suggestion
   that a person has to accept.
6. Hold folders open during a file change, and pass the unRAID check, before writes to a real library are allowed.
   Both were done on 2026-12-27. Each library folder still needs its own yes in the settings.
7. Ignore names that start with `.submon-` when scanning.

## Versions and licences

Python 3.14, FFmpeg 7.1.5 (Debian). Exact versions are locked in `backend/uv.lock`. Direct dependencies are in bold;
licences are as stated in each package's own metadata.

| Package | Version | Licence |
| --- | --- | --- |
| **chardet** | 7.8.0 | 0BSD |
| **ffsubsync** | 0.5.1 | MIT |
| **lingua-language-detector** | 2.2.0 | Apache-2.0 |
| **numpy** | 2.5.5 | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 |
| **pysubs2** | 1.9.1 | MIT |
| **requests** | 2.34.2 | Apache-2.0 |
| **subliminal** | 2.8.0 | MIT |
| babelfish | 0.6.1 | BSD-3-Clause |
| beautifulsoup4 | 4.15.0 | MIT |
| certifi | 2026.11.20 | MPL-2.0 |
| charset-normalizer | 3.5.3 | MIT |
| click | 8.5.1 | BSD-3-Clause |
| click-option-group | 0.5.10 | BSD-3-Clause |
| decorator | 5.3.2 | BSD-2-Clause |
| defusedxml | 0.7.1 | PSF-2.0 |
| dogpile-cache | 1.5.0 | MIT |
| enzyme | 0.5.2 | MIT |
| faust-cchardet | 3.2.0 | MPL-1.1 OR GPL-2.0-or-later OR LGPL-2.1-or-later |
| ffmpeg-python | 0.2.0 | Apache-2.0 |
| future | 1.0.0 | MIT |
| guessit | 4.5.5 | LGPL-3.0-or-later |
| idna | 3.22 | BSD-3-Clause |
| knowit | 0.8.2 | MIT |
| markdown-it-py | 4.4.0 | MIT |
| mdurl | 0.1.2 | MIT |
| platformdirs | 4.16.0 | MIT |
| pygments | 2.21.1 | BSD-2-Clause |
| pymediainfo | 8.0.0 | MIT |
| python-dateutil | 4.0.0 | BSD-3-Clause |
| pyyaml | 6.0.5 | MIT |
| rebulk | 6.0.6 | MIT |
| rich | 15.0.0 | MIT |
| soupsieve | 4.1.6 | MIT |
| srt | 3.5.3 | MIT |
| stevedore | 5.10.0 | Apache-2.0 |
| tomlkit | 0.15.3 | MIT |
| tqdm | 4.70.2 | MPL-2.0 AND MIT |
| trakit | 0.7.0 | MIT |
| typing-extensions | 4.16.0 | PSF-2.0 |
| tzdata | 2026.6 | Apache-2.0 |
| urllib3 | 2.8.1 | MIT |
| webrtcvad-wheels | 2.0.14.post1 | MIT |

- **ffsubsync is no longer used** and can be removed, with webrtcvad-wheels and the exclusion of auditok (GPL-3.0) that it
  needs. Until then, the Docker image must be built with uv, where that exclusion works.
- **Silero VAD's weights** (MIT) are part of SubMon's own package. Their licence text has to be in the image.
- guessit is LGPL-3.0-or-later and faust-cchardet offers MPL, GPL or LGPL. Both are used unmodified as separate
  packages. Include their licence texts in the image.

### FFmpeg plan

1. Install Debian's `ffmpeg` package in the image. That build is configured with `--enable-gpl` and includes x264 and
   x265, so the binary is GPL. SubMon runs it as a separate program.
2. Before the first public image, record the output of `ffmpeg -version` from that image, include the licence texts, and
   state where the matching Debian source is.
3. If shipping a GPL binary is unwanted, use an LGPL build. SubMon only reads media and extracts text, so it needs none
   of the GPL encoders.
