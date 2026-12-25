# Stage 0: technical spike

Status: approved by the owner, 2026-12-24.

## Intent

SubMon replaces Bazarr for an owner whose complaint is its UX and its dependence on Sonarr/Radarr. The motivating case: Die Hard is on disk but not in Radarr, so Bazarr could not get subtitles for it. SubMon works from folders alone; media servers and Sonarr/Radarr are optional additions.

Stage 0 answers the technical questions that could change the design of stages 1 and 2, before product code depends on the answers.

## Goals

Each question ends with a measured answer in the decision record.

| # | Question | Evidence |
| --- | --- | --- |
| 1 | Can we read tracks and extract text subtitles correctly? | Generated MKV/MP4 files with known audio, text subtitle, forced/default/HI and language tags. Probe output matches what was generated; extracted text matches the source. An image track is recognized and not treated as text. |
| 2 | Can we recognize subtitle language safely? | EN/ES/SV plus at least DA, NB, PT, IT, FR and DE. Full-length, short, mixed-language, forced-only and markup-heavy samples. Report per-language accuracy, wrong-label rate and "unknown" rate. Region is always reported unknown. |
| 3 | Does sync work, and does it refuse when it should? | Known errors applied to known-good subtitles: constant offset, framerate drift, mid-file cut, none, and a wrong-episode subtitle. Run with an embedded reference in another language and with an audio reference. Report residual error, false-fix rate and runtime. |
| 4 | Can we use the owner's providers? | Subliminal 2.8.0 driven through SubMon's adapter interface with a fake provider. For SubVault, Subtis, OpenSubtitles.com and SubDL: API address, authentication, limits, Swedish support and Spanish variant handling, each marked verified live, documented, or unknown. |
| 5 | Can we write without ever overwriting? | Three operations: create a new file, rename without overwriting, and replace with the original kept recoverable. Each with rollback, concurrent writers, and a process killed at every step followed by recovery. Results per filesystem. |

## Non-goals

- No product UI, API, database schema code or Docker image.
- No finished provider integrations; those are stage 2.
- No scan of, or connection to, the real library. No writes outside temporary directories.
- No bulk provider traffic.

Failure even if everything runs: a decision record that reports success where the evidence is synthetic or untested.

## Pass criteria

- Language: zero wrong labels on full-length EN/ES/SV samples; uncertain samples return unknown. Danish/Norwegian/Swedish confusion is reported explicitly.
- Sync, judged separately for subtitle and audio references: median residual at most 0.2 s (subtitle) or 0.5 s (audio) for constant offset and drift; every wrong-episode case refused; no already-correct subtitle moved by more than 0.1 s (subtitle) or 0.3 s (audio).
- Mid-file cuts: median residual at most 0.5 s on each side of the cut with a subtitle reference; audio is measured and reported only.
- A sync case that fails becomes suggest-only for that reference type and error type; the others are unaffected. Do not add a second engine or write one in this stage. Record the gap and options.
- Writes: no lost or replaced bytes in any interruption or race test.
- A missed criterion does not block the stage. It is recorded with the design change it forces.

## Approaches

1. **Throwaway scripts.** Quickest, but fixtures and measurements must be rebuilt for stage 1.
2. **Small tested package (chosen).** Fixture generators, the provider interface, and tests are kept; experiments and benchmarks live apart and may be deleted. Slightly slower, and stage 1 starts with a working test corpus.
3. **Fold the spike into stage 1.** No separate phase, but a bad answer on sync or providers would arrive after code depends on it.

The builder chose 2; the owner delegated implementation choices and can change it here.

## Shape

```
backend/
  pyproject.toml
  src/submon/        thin adapters: probe, extract, language, sync, providers, publish
  tests/             behavior tests and fixture generators
spike/               benchmarks and experiments, not imported by backend
docs/decisions/      decision records
```

- Python, newest release for which every dependency installs and passes; try 3.14 first, since all of the stack must have wheels. Latest dependency versions, checked live and locked.
- The write prototype uses a small file-based journal so crash recovery is genuinely tested. Stage 2 moves the journal into the database and keeps the operations and tests.
- Provider code is the adapter interface, a fake provider, and one Subliminal-backed adapter covering SubVault, Subtis and OpenSubtitles.com. SubDL gets a manual probe and a written capability record; its adapter is built in stage 2.
- ffsubsync, Lingua, pysubs2 and Subliminal sit behind SubMon's own interfaces so any can be replaced.
- Media fixtures are generated by FFmpeg at test time. Committed dialogue is original text written for this repository.
- Language accuracy is measured on an openly licensed multilingual corpus, downloaded locally by a benchmark script after a licence check, never committed and not run in CI. CI uses a small set of original samples. Reported rates name the corpus and sample size.
- Speech audio comes from a locally run open text-to-speech tool, installed for development only; tones cannot exercise voice detection.
- Audio-sync results on synthetic speech are labeled as such. They do not prove performance on real film audio, which gets an owner-approved check in stage 2.
- No Bazarr source is copied or adapted. SubDL work uses only its own documentation and responses.

## Provider access

Unauthenticated SubVault and Subtis: at most five manual requests each, using public well-known titles, never the owner's file names. OpenSubtitles.com and SubDL need the owner's API keys, supplied through an uncommitted `.env`; without them those rows stay "documented" or "unknown" and the stage can still finish. At most five searches and one download per authenticated provider. Recorded responses are scrubbed of credentials before they become fixtures.

SubDL's site refused an automated read of its documentation, so its limits and language codes are currently unknown.

## Filesystems

Test the development machine's ZFS and tmpfs. unRAID's user shares (`/mnt/user`) are untested until the owner runs a small supplied check in an empty test folder there; that check is a deliverable, and running it is optional for this stage.

## Deliverables

1. The tested package and fixture generators, with lint, type checks and tests running in GitHub Actions.
2. `docs/decisions/0001-technical-spike.md`: answers, measurements, versions, dependency and FFmpeg licence audit plan, limits, and what remains unproven.
3. A written stage 1 outline for the scan and queue schema and migrations, adjusted for the findings.
4. The standalone filesystem check for unRAID.

## Reviews

`/multi-review --codex` after each of: fixtures with probe/extract, language, sync, providers, publish; then once over the whole stage. All but nitpicks are fixed before continuing.

## Left to the builder

Test sample sizes (enough to state the rates above), text-to-speech tool, tooling, detection and sync thresholds, module boundaries.
