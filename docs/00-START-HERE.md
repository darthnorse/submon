# SubMon — implementation handoff

**Working name:** SubMon  
**Target:** Self-hosted, filesystem-first subtitle management for movies and TV.  
**Primary deployment:** Docker on unRAID; portable to other Linux/NAS platforms.  
**Reference library:** 1,650+ movies and 49,000+ episodes.  
**Status:** Product/architecture and visual concepts, not an existing application or tested implementation.

## The problem

The owner currently uses Plex and Bazarr, and occasionally removes completed series or preferred movie versions from Sonarr/Radarr without deleting the media itself. Subtitle management must continue to cover those files. A configuration error caused different-language subtitle files to share one basename with no language suffix. That can leave only one surviving file per media item while metadata incorrectly suggests multiple subtitles exist. A replacement movie also demonstrated why a stale external manager's path must never become SubMon's source of truth.

SubMon independently discovers and reconciles the media filesystem, understands subtitle coverage, recovers mislabeled/unlabeled subtitles safely, and obtains missing subtitles through existing provider libraries. It works without Sonarr or Radarr. It requires one media server, Plex, Jellyfin or Emby, which tells it what each video is (owner's decision, 2026-12-25).

## Read in this order

1. [01-PRODUCT.md](01-PRODUCT.md) — scope, workflows, coverage, MVP and later features.
2. [02-PROFILES.md](02-PROFILES.md) — expressive rule semantics, inheritance, scoring and examples.
3. [03-ARCHITECTURE.md](03-ARCHITECTURE.md) — stack, model, scanner, safety, providers, APIs, operations and scale.
4. [04-UX.md](04-UX.md) — interaction design, visual constraints, navigation and accessible responsive behavior.
5. [05-DELIVERY-PLAN.md](05-DELIVERY-PLAN.md) — staged development, acceptance gates, test plan, target metrics and risks.
6. [06-REFERENCES.md](06-REFERENCES.md) — upstream projects and verification checklist.
7. [mockups/README.md](mockups/README.md) — which designs to follow and which to treat as archived.
8. [AGENTS.md](../AGENTS.md) — durable implementation instructions for a coding agent.

## Suggested prompt for Codex or Claude Code

> Read all the SubMon handoff documents and reference mockups. Treat the latest language-centric Overview as the primary design direction; use the Coverage Atlas and inspector/profile editor as functional references, not pixel-perfect targets. Start a new MIT-intended application (verify dependencies before distribution). Do not fork Bazarr or require Sonarr/Radarr. First validate the Subliminal adapter and native media analysis tools in a small technical spike, then build the read-only inventory and profile evaluator with tests and realistic synthetic fixtures. Follow the staged plan and acceptance gates. Implement the responsive frontend against real APIs, not a permanent fake dashboard. Make filesystem mutations opt-in and reviewed, with dry-run, conflict detection and recovery. Work incrementally with tests and concise status, make decisions according to the spec, and record unresolved decisions. Do not scan or write my real media until I explicitly configure and authorize those actions.

## Decisions made in this handoff

Python/FastAPI, React/TypeScript, SQLite (WAL on local storage), bounded background workers and a single-container initial deployment are the proposed stack. Subliminal is the intended starting provider engine, but each adapter's capabilities, current availability and licenses must be checked before adding it. FFprobe/FFmpeg and language detection must be proven using fixtures. Exact frameworks, versions and performance budgets are recommendations to validate, not claims of currently measured results.

Do not interpret visual mockup names, dates, coverage values or provider quotas as real library measurements. Final numerical coverage must use actual eligible requirements and mutually exclusive source categories.
