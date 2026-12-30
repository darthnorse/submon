# Language profiles and evaluation

## Requirements, preferences and assignment are different

A profile contains an ordered list of requirement groups, source/type/quality preferences, and overrides. Assignment decides which profile applies to a file. The evaluator is pure and deterministic over the inventory plus effective policy; queue actions are separate. The UI can preview exactly the same evaluator used by the worker.

### Requirement group

- Mode: ALL (all child requirements), ANY (at least one suitable child), OPTIONAL (search if desired but never penalize required coverage). One language is a one-child ALL.
- Children: canonical BCP 47-style language, optional region; explicit matching rules for generic language vs regional variant. Regional fallback is user-configured, never automatic guess based on text.
- Priority: ordered alternatives (e.g. es-419 preferred, es-ES fallback). Distinguish "accept fallback" from "continue searching for preferred" (default: fallback satisfies and no further search unless upgrade enabled).
- Subtitle kind: full standard, full including SDH/HI, HI only, non-HI only, forced only; never count forced-only tracks as full subtitles.
- Audio condition: Always; when matching audio exists; when matching audio absent; optional original-language match. For unknown audio, defer conditional evaluation as unknown by default. Use canonical audio tags, not an assumed playback preference; expose whether condition is based on any audio or default audio. Allow user override.
- Source condition: accepted embedded, external or both; prefer external/extraction versus embedded. Source precedence is not file availability. An image track can satisfy an embedded-only requirement if format accepted, but cannot satisfy a text-SRT requirement.
- A text subtitle that only the media server has counts as external once its language and timing are right. Until that was checked the language is unknown, and when either is wrong or unconfirmed it is missing.
- Format preference/allowlist: SRT, ASS/SSA, VTT, PGS, VobSub, etc. Preserve formatting unless conversion explicitly requested. Validate actual parser and playback compatibility.
- Minimum quality/match threshold, provider allow/deny list, permitted upgrade behavior and sync preference can inherit from profile defaults or override per child.
- Optional restrictions on release tags, editions, minimum dialogue coverage, or metadata match evidence.

### Example policy (illustrative JSON, not a frozen schema)
```json
{
  "name": "Family",
  "requirements": [
    {"id": "english", "mode": "all", "choices": [
      {"language": "en", "kind": "full", "audio_condition": "always"}
    ]},
    {"id": "spanish", "mode": "any", "choices": [
      {"language": "es-419", "kind": "full", "priority": 1},
      {"language": "es-ES", "kind": "full", "priority": 2}
    ], "allow_generic_es": true, "upgrade_to_preferred": false},
    {"id": "swedish", "mode": "all", "choices": [
      {"language": "sv", "kind": "full", "audio_condition": "always"}
    ]}
  ],
  "sources": {"accept_embedded": true, "accept_external": true,
              "prefer_text": true, "extract_when_needed": true},
  "upgrade": {"enabled": false},
  "minimum_match_score": 85
}
```
The 85 threshold is an example normalized score, not a percent probability. The user may also configure Swedish only if Swedish audio is absent; the original Family preference requires Swedish always. Generic Spanish handling: only count a track tagged es if the profile accepts generic Spanish; do not assume Spain or Latin America; UI shows generic explicitly.

## Assignment and inheritance

- Explicit item/version override > episode override > season override > show override (for TV); movie override for movies; then matching assignment rule, library default, global default. Document the actual precedence and show the effective source next to the profile.
- Rules can match media type, library, root/subdirectory, original audio, tags/collections, genre, country or optional external metadata. Unknown match data does not silently match; warn when rules depend on absent metadata.
- Rule ordering explicit; first match wins unless a documented merge model is introduced later. Do not merge separate profiles implicitly. If same-priority rules conflict, flag and require resolution.
- No-profile/unassigned is its own state, not zero coverage.
- Batch assignment preview counts affected items, added/removed obligation counts, changed search eligibility and potential writes (none until automation authorized). Re-evaluate impacted media incrementally.
- Profiles are versioned. Queue jobs record version/preconditions and revalidate against current profile before writing. Changes never delete existing subtitles.

## Evaluation and coverage semantics

For each eligible requirement instance on a video version, determine one of:
- satisfied_by_embedded, satisfied_by_external, satisfied_by_both (exclusive aggregate source buckets; UI may prefer one for display but never count twice);
- missing (evaluated, no acceptable track);
- unknown (unreadable/probe pending, ambiguous language, unresolved conditional rule);
- not_applicable (audio rule false or policy exclusions);
- optional (tracked separately).

An ANY group is one required obligation, not two. An ALL with two eligible distinct children contributes two required obligations. If all children are inapplicable, group is inapplicable. Optional requirements can be scheduled separately only if enabled. Missing and unknown remain separate. Show coverage fraction satisfied / (satisfied + missing + unknown) for eligible known-scope obligations; if applicability itself is unresolved, report evaluation-pending separately and do not quietly pretend it's satisfied or include in a misleading precise denominator. Denominator zero displays N/A.

Language coverage: label aggregate groups accurately (Spanish can be fulfilled by es-419 or es-ES). Report exact variants separately when desired; a single generic track should count at most once for a requirement. Overlapping/duplicate rules require explicit validation. A dashboard may consolidate profile groups only with equivalent semantics or display group definitions separately. Track raw inventory language prevalence as a different statistic. Version/title/episode aggregation and skipped scopes must be visible.

Cases:
| Tracks / conditions | Result |
| --- | --- |
| EN full embedded, ES-419 full external, SV full external | 3/3 |
| EN full, generic ES, SV full; generic accepted | 3/3 |
| EN full, es-ES, no SV | 2/3, Spanish fallback accepted |
| only EN forced, ES-419 full, SV full | 2/3, English full missing |
| Swedish condition "audio absent" and SV audio present | Swedish N/A; other 2 denominator |
| unknown audio with conditional Swedish | pending applicability, not satisfied |
| ES embedded PGS accepted, no external | Spanish satisfied embedded |
| ES embedded PGS when SRT required | Spanish text missing; image track still displayed |
| both English SRT external and embedded SRT | one satisfied obligation, both source |
| missing media path, previous saved records | unavailable/pending; no old records as success |

## UX

Profile editor has Requirements / Preferences / Assignment tabs, plain-language rule builder with ordered alternatives, per-rule advanced disclosure, explicit inherited values, validation, clone and a live preview on an actual selected movie. Preview bulk impact (counts, search jobs, unknowns, estimate based on available quotas; never present a guarantee). Preserve unsaved edits and warn before leaving.

## Scoring

Normalize provider-native scores through a documented adapter (unknown is not zero or a fabricated percent). Use exact hash if supported, edition/release, season/episode identity, year, runtime compatibility where available, language variant, forced/HI preference and source. Avoid overclaiming timing quality: match score is not verified sync. Hard filters first; rank acceptable candidates second. Prefer verified exact match, then release compatibility; weights and threshold documented, reproducible and unit tested. Manual override is explicit and audited; cannot override safe path or content-validation constraints. Preserve negative search history per file fingerprint, language, provider and policy version; recognize profile/media changes and allow user re-search.

## What is saved without a question

When the owner asks for several subtitles at once, one is saved without a question only when all of this holds:

- The site's ids name the movie or episode, not only its title. This counts for each site alike.
- It was not machine translated, and its language, region and form are those that the profile wants.
- Its text confirms the language. Languages that are too much alike to tell apart, and those that the detection does not know, are always asked about.
- Its timing is confirmed, or was corrected with certainty, whatever the setting for the timing says. A correction that is only likely is enough when another episode of the season confirms the same one, and both the videos and the subtitles are of the same release.

When the text is in another language, the timing does not fit or the file is no subtitle, SubMon tries the next result, up to five for one gap. Only then is the owner asked, about the best of them: first one in the right language, then one with a likely correction, then the one of which the largest part fits. When there is nothing in the video to compare with, another subtitle would not help, so the owner is asked about the first.

The release that a subtitle was made for only decides which one is tried first. Its timing says more than a name.

The same holds for what SubMon gets by itself for new videos, with these differences:

- It never saves anything that is not confirmed, and asks only after a day without success, about the best it found. It goes on looking meanwhile, and takes the question back when it finds one that is sure.
- It tries again after 1, 3 and 8 hours, then daily for two weeks, then weekly until three months have passed. After the first day it fetches one subtitle for each try, and never one that was tried before.
- A text subtitle that another program put beside a new video is compared with it. A confirmed correction is made. One that cannot be confirmed is replaced only by one whose timing is confirmed against the same video, and stays otherwise. The original is kept in both cases, and Undo puts it back.
- What the owner undid is left alone from then on, for that video and language.

Where the owner wants it, the videos that were there before are gone through as well, the newest file first. They differ from new ones in this:

- All that is asked for by hand and all new videos go first.
- The owner is asked at once about the best that was found, as nothing better is likely to come the next day. The next try is after 30 days, and then every 90 days. Each site that did not answer is waited for first, for up to three days.
- Subtitles that are beside an older video are neither compared nor corrected nor replaced.
- A video whose file is replaced meanwhile counts as new from then on.

Where no result is good enough nothing is fetched, and the owner is told why and asked to choose. A result that the owner discarded or undid is not taken again for the same video.
