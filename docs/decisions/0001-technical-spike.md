# 0001: Technical spike

Date: 2026-12-24, updated 2026-12-25 after the checks on unRAID. Design: [stage 0 technical spike](../superpowers/specs/2026-12-24-stage-0-spike-design.md).

## Outcome

SubMon can be built as planned. One criterion was missed at first: an unRAID user share refused both ways SubMon moved
files. A third way was added and passes every check there. Several answers rest on generated data, and some things were
not tested at all.

### Not proven yet

1. **Sync on real films is measured but not solved.** With the current limits SubMon refuses practically every
   subtitle it checks against the sound of a real film. See "Sync on real films" below.
2. **SubDL downloads.** The daily limit was used up, so no SubDL file was opened.
3. **SubVault downloads and Swedish.** The request budget ran out first.
4. **Regional Spanish from OpenSubtitles.com.** The codes exist, but no result under them was seen.
5. **How a public project may supply its OpenSubtitles.com app key.**
6. **Real subtitle files.** Language was measured on sentences from Tatoeba, not on film dialogue.
7. **Folder swaps during a file change.** Someone who can already write to the library could swap a folder for a link
   at that moment and redirect one subtitle file.

## Answers

| # | Question | Answer | Criterion |
| --- | --- | --- | --- |
| 1 | Read tracks and extract text subtitles? | Yes | Met |
| 2 | Recognize subtitle language safely? | Yes, and it says "unknown" when unsure | Met |
| 3 | Sync, and refuse when it should? | Yes on generated data; against real film sound it refuses nearly everything | Met on generated data only |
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

Source: [sync.json](../../spike/results/sync.json). Each subtitle cell has 40 files and each audio cell has 10.

| Case | Subtitle reference: median error (worst file) | Audio reference: median error (worst file) |
| --- | --- | --- |
| Constant offset | 0.000 s (0.010 s) | 0.000 s (0.010 s) |
| Frame rate drift | 0.001 s (0.011 s) | 0.001 s (0.010 s) |
| Cut in the middle | 0.010 s (0.020 s) | 0.010 s (0.010 s) |
| Cut near the end | 0.030 s (0.070 s) | 0.010 s (0.010 s) |
| Short file | 0.020 s (0.054 s) | 0.000 s (0.010 s) |
| Already in sync | None moved | None moved |

All 300 matching files were fixed or correctly left alone. All 190 others were refused: wrong episode, short wrong
file, barely overlapping, and a matching file whose reference is too short to prove it.

- Audio sync is not exactly repeatable. In other runs a file or two came out 0.05 to 0.06 s off instead of 0.01 s. The
  cause was not traced.
- A subtitle with damaged text is refused, because rewriting it would lose the damaged letters for good.
- The lowest accepted confidence is 0.61 for a subtitle reference and 0.62 for audio. Real releases may agree less than
  generated ones, so these limits may refuse good matches.
- ffsubsync decides the timing only. SubMon rewrites the times in the original text, because ffsubsync fails on some
  ASS files and shortens lines longer than 10 seconds.

#### Sync on real films

Measured 2026-12-27. Source: [sync_real.json](../../spike/results/sync_real.json), made by `spike/bench_sync_real.py`,
which lists the films, addresses and licences. Six free films with music and effects: Charade, Night of the Living Dead,
McLintock!, Sita Sings the Blues, Valkaama (Polish) and Tears of Steel (12 minutes); the other five run 82 to 127
minutes. That each subtitle fits its copy was checked apart from the engine, by where the sound rises after line starts.

Right means: accepted, the median line of every part within 0.5 s and 95% of the lines within 1 s. This was fixed before
measuring.

| | Against the sound (limit 0.62) | Against a text track (limit 0.61, three films) |
| --- | --- | --- |
| Right film, 21 known states each | 1 of 126 accepted, 125 refused | 50 of 63 right, 4 accepted wrong, 9 refused |
| Wrong subtitle | 0 of 309 accepted | 9 of 136 accepted |
| Confidence of a fitting, complete subtitle | 0.23 to 0.38 | 0.77 to 0.93 |

- **The timing found is mostly good; the limit is not.** Shifts up to 60 s and 25/23.976 drift come back within 0.5 s for
  five of the six films (four at +60 s). The sound limit was tuned on computer speech and sits far above what real films reach.
- **Lowering the limit alone is unsafe.** The search for cuts finds pieces that fit by chance: complete subtitles of
  other films reach 0.37. It also wrecks a good subtitle: Sita Sings the Blues, already in sync, was moved by up to 233 s.
- **Cuts in the middle** are found against the sound, but usually over 5% of the lines are thrown far off.
- **A cut before the last 25 lines** is usually missed, against sound and text. Those lines stay wrong.
- **Wrong text matches:** four excerpts of 30 lines from other films (up to 0.71), and five files whose second half is
  from another film (up to 0.67).
- **A text track passes on its own error.** Charade's English track is 0.4 s early, and so is what is matched to it.

**Proposal, not built.** Against sound: never use the search for cuts, require 100 lines and a confidence of 0.25, and
refuse unless each fifth of the film, taken alone, wants the same shift within 0.5 s. Against text: require 100 lines and
0.70. On these films this accepts none of the wrong subtitles above and corrects shifts and drift for four of the six
(three at +60 s).
Against sound it still misses the late cut (8 of 12 accepted), refuses films with long songs, short films and files with
many lines missing, and accepts two other releases' subtitles that are off by up to 0.55 and 1 s in one fifth. The numbers
were chosen on the same films, so they need a test on others. Until then, results against sound should only be suggestions.

**Time.** A film of 2 h 7 min takes 17 s from memory: 12 s listening, of which FFmpeg needs 6 s, and 5 s matching. The
tools use up to 400 MB. FFmpeg reads the whole video file, not only the sound, so a slow share decides the time: 7.7 GB
at 100 MB/s took 77 s for FFmpeg alone. By that measure about 60 GB would reach the 10 minute timeout.

Not shown by this: modern surround mixes, other languages than English and Polish, television episodes, real cuts between
releases beyond one example, and a real network share.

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
5. Keep confidence limits as settings. The defaults do not suit real film sound and let some wrong text matches through;
   change them as proposed under "Sync on real films", and test on other films, before anything runs automatically.
6. Hold folders open during a file change, and pass the unRAID check, before writes to a real library are allowed.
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

- **auditok (GPL-3.0) is excluded.** ffsubsync lists it for an optional voice detector that SubMon never selects. The
  exclusion works for installs with uv; the Docker image must be built that way.
- guessit is LGPL-3.0-or-later and faust-cchardet offers MPL, GPL or LGPL. Both are used unmodified as separate
  packages. Include their licence texts in the image.

### FFmpeg plan

1. Install Debian's `ffmpeg` package in the image. That build is configured with `--enable-gpl` and includes x264 and
   x265, so the binary is GPL. SubMon runs it as a separate program.
2. Before the first public image, record the output of `ffmpeg -version` from that image, include the licence texts, and
   state where the matching Debian source is.
3. If shipping a GPL binary is unwanted, use an LGPL build. SubMon only reads media and extracts text, so it needs none
   of the GPL encoders.
