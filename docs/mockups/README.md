# Visual concepts

All seven mockups from the design conversation are included. They are static image concepts with fictional/sample data, not working screenshots of the user's library. The user rejected the generic dashboard styling of the early iterations, so **do not use archived designs as a visual target**.

## Selected working direction

| Image | How to use it |
| --- | --- |
| [01-overview-dark.png](selected/01-overview-dark.png) | Primary home screen direction: language coverage first, embedded/external/missing breakdown, language-specific history, concise attention and activity. Improve labels, typography and arithmetic; filter/profile-aware actual counts. |
| [02-coverage-atlas-concept.png](selected/02-coverage-atlas-concept.png) | Distinctive secondary Coverage view: episodes grouped into seasons, click a specific gap, operational rail. Replace serif typography with consistent sans-serif; use proper statuses, accessibility, collapse/zoom/virtualization for long series. |
| [03-library-inspector-light.png](selected/03-library-inspector-light.png) | Functional reference for library master-detail, neutral statuses, filters, action explanations; adopt final styling and horizontal nav, not an inconsistent sidebar template. |
| [04-profile-editor-concept.png](selected/04-profile-editor-concept.png) | Functional reference for Requirements/Preferences/Assignment, ordered regional alternatives and preview. Redesign into final visual system; preserve flexibility and impact preview. |

## Owner feedback (2026-12-24)

The owner likes 01, 02 and 04, wants one cohesive navigation and visual system across them, and does not want the result to look AI-generated. 03 was not among the picks: use it for function only.

- One shell everywhere: the horizontal bar from 01. No sidebar.
- One sans-serif family, one accent color, one icon set.
- A color has one meaning across the app. In 01, green and red mean External and Missing in the bars but Spanish and Swedish in the history chart; do not repeat that.
- Artwork only where it helps identify a title. No decorative image rows such as "Recently added" in 02.
- No explanatory sentence under a heading or control that is already clear, as in 04.
- Every figure is computed. In 02, The Last Crossing shows 100% beside a missing episode.

The [clickable mockups](clickable/index.html) are the proposal for this, waiting for the owner's approval. They use made-up
data; open them with `python3 -m http.server` in that folder.

Owner feedback on the clickable set (2026-12-25): the first version still looked AI-made. Keep divider lines between
sections as in 01, plain compact type, square corners, no floating panels, and an easy light and dark switch.

Agree a cohesive clickable mockup set, including subtitle search results, with the owner before building stage 1 screens.

## Archived iterations (reference only)

- [01-initial-overview-dark.png](archive/01-initial-overview-dark.png) — early generic dashboard, rejected styling.
- [02-initial-movies-dark.png](archive/02-initial-movies-dark.png) — early split-pane view; functionality retained, styling superseded.
- [03-intermediate-overview-light.png](archive/03-intermediate-overview-light.png) — flatter light iteration still too structurally similar to first; not selected.

The latest mockups are not a mandate for pixel-perfect recreation. Final UX should use real data, consistent semantic colors, correct profile-based denominators and no redundant labels while keeping an original and well-designed product.
