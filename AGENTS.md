# SubMon agent instructions

Read docs/00-START-HERE.md and all numbered specification documents in docs/ before changing code. The project is intended to be an original MIT-licensed application (verify all shipped dependencies and binaries). No Bazarr GPL code reuse. Subliminal is a candidate provider engine, not a requirement to support every Bazarr provider.

## Non-negotiable
- The filesystem decides what exists; a media server (Plex, Jellyfin or Emby, required) decides what each video is. Never identify videos from file names. No mandatory Sonarr/Radarr. A missing mount is not a deleted library, and an unreachable server changes nothing already known.
- Read-only mode first. Never modify media video files. Never delete or overwrite existing subtitles silently. Confirm writes per root, and use dry-run/preview, safe no-clobber operation service, audit and conditional rollback.
- Validate current file identity and profile version before any queued mutation. No successful status stale from cache.
- Profile evaluator is deterministic, explainable and tested; use scope-aware denominators and no double counting. Unknown, inapplicable and missing separate.
- Provider calls respect user credentials, terms, quotas and retries. Only verified provider capabilities. No secret/path leaks.
- Real API-driven UX. Latest overview concept + coverage atlas drilldown, dense inspectable library, flexible profile editor. Avoid generic dashboard templates, excessive borders/badges, unnecessary text or fake charts. Original responsive design.
- Use synthetic fixtures and fake providers for tests; no scanning or modifying owner's real library without explicit configured access/authorization.

## Execution
Start with stage 0, then read-only MVP-A. Work in small tested vertical slices. Use type-safe API contracts, migration tests, bounded concurrency, structured errors/logs. Keep decisions, tradeoffs and unresolved risks documented. Run tests/lint/build before marking milestone done. A small change runs only the tests it touches. Everything runs once before something goes to `dev`: `uv run pytest -n 6` in `backend`, then `npm test` and `npm run e2e` in `frontend`. `npm run e2e:release` adds a look at every screen in every size and the tests of speed: before a release, and after changes to the design or to the long lists. Run `/multi-review --codex` at every logical checkpoint and at the end of every stage, and fix all but nitpicks before continuing; this is a hard requirement. Report measured results and limitations; distinguish a mock UI or target from a verified implementation.

If the repo is already populated, inspect the existing structure, CI and instructions and integrate without unnecessary rewrites. If starting empty, propose clean backend/frontend/shared test structure plus Docker and docs. Do not stop after producing disconnected UI mockups or scaffolding; deliver working behavior at each gate.
