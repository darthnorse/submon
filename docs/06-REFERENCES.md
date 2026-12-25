# Upstream references and pre-release checks

The design is independent of Bazarr. These links are research checkpoints, not endorsements of current provider availability, API stability, or dependency license compliance. Verify current releases and terms while implementing.

## Existing projects

- [Subliminal source](https://github.com/Diaoul/subliminal) — MIT-licensed upstream at time of design discussion; search/download providers and scoring. Use its public APIs.
- [Subliminal provider documentation](https://subliminal.readthedocs.io/en/latest/api/providers.html) and [how it works](https://subliminal.readthedocs.io/en/latest/user/how_it_works.html) — provider abstraction/selection; published provider list may lag implementation.
- [Bazarr source](https://github.com/morpheus65535/bazarr) — GPLv3 upstream; reference behavior only; do not copy its provider implementation into MIT-intended SubMon. Its wider provider set demonstrates how much ongoing adapter maintenance is involved.
- [Bazarr language settings](https://wiki.bazarr.media/Additional-Configuration/Settings/Languages/) — identifies why the Single Language mode omits language codes. SubMon must enforce language-distinct filenames.
- [Bazarr subtitle settings](https://wiki.bazarr.media/Additional-Configuration/Settings/Subtitles/) — embedded satisfaction vs external subtitle handling.
- [Plex external subtitle naming](https://support.plex.tv/articles/200471133-adding-local-subtitles-to-your-media/) — filename matching, ISO language code and flags; confirm regional variants and behavior in actual Plex version.
- [FFprobe docs](https://ffmpeg.org/ffprobe.html) and [FFmpeg docs](https://ffmpeg.org/ffmpeg.html) — probing and stream extraction; check native binary packaging/licensing separately.
- Candidate libraries to validate: [Lingua Python](https://github.com/pemistahl/lingua-py), [pysubs2](https://github.com/tkarabela/pysubs2), [Watchdog](https://github.com/gorakhargosh/watchdog), [GuessIt](https://github.com/guessit-io/guessit), [SQLite WAL](https://sqlite.org/wal.html), [FastAPI](https://fastapi.tiangolo.com/), [TanStack Table](https://tanstack.com/table/latest).

## Design references

- [Linear custom views](https://linear.app/docs/custom-views) and [display options](https://linear.app/docs/display-options) — saved/filtered views, focus and information density.
- [Stripe dashboard insights](https://support.stripe.com/questions/dashboard-home-page-charts-for-business-insights) — customization and information hierarchy.
- [Grafana dashboard best practices](https://grafana.com/docs/grafana/latest/visualizations/dashboards/build-dashboards/best-practices/) — question-driven graphs, reduced cognitive load.

Borrow interaction and clarity principles, not proprietary assets or indistinguishable layouts. Final SubMon visual identity must be original.

## Check before external distribution

1. Inspect actual license texts and notices for every shipped dependency/binary, including optional sections and distribution flags; choose compatible builds and record attribution/SBOM.
2. Verify provider API terms, availability, authentication, quota policy and regional subtitle support. Do not claim all Bazarr provider clients are available in Subliminal or bypass abuse restrictions.
3. Validate sidecar naming for Plex, Emby, Jellyfin and other supported players, including region codes, forced/HI flags and text/image format. Do not mislabel generic Spanish as regional.
4. Keep provider credentials and media paths private; do not log or publish them. Use synthetic fixtures in repository and CI. No protected media or third-party artwork bundled in fixtures.
5. Document limitations and measured performance with actual workload and hardware.
