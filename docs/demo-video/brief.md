# gitgraph — README launch GIF

**Concept:** from a tangle of `git log --graph` text to a living graph with one command.
**Audience:** developers skimming a README. **Length:** 27.5 s. **Format:** 1920×1080 @ 30 fps master,
delivered as a 960×540, 15 fps optimised GIF (no audio: GIFs are silent).

**Palette (the app's own dark theme):** ground #0b0d10, surface #111418, panel #161a20,
border #303844, ink #e6e9ee, muted #7d8796, accent #6e8efb; lane colours #ff6369 #0bd8b6
#f665b4 #7a9cff #ff8b3e #b58aff #3dd68c #f1c21b.
**Type:** Inter 900/700 (titles, captions), JetBrains Mono 400/700 (terminal, code).
**Motion:** arrivals expo.out / power4.out, camera power2.inOut 0.6 s, exits power3.in and
shorter than entrances; titles land and hold still; UI changes are real state swaps on the
click frame (all UI is real gitgraph screenshots of a demo repo, plus git/git for scale).

## Shots
| Time | Shot |
| --- | --- |
| 0.0–3.2 | Hook: real `git log --graph --oneline` output of the demo repo drifts up; "Your history," / "untangled." lands word by word; the text behind blurs and dims; dip cut. |
| 3.2–5.9 | Terminal: prompt types `git graph`, Enter, the real three-line output; the app window grows out of the terminal to full frame while the rows stream in. |
| 5.9–8.0 | Establish the workspace + caption "One command. Your whole history." |
| 7.2–9.6 | Punch-in on the graph; big cursor to a merge dot; tooltip appears (real hover state). |
| 9.8–12.6 | Camera to the details pane; click a commit; details panel opens (real). |
| 12.8–16.0 | Search: click the box, "dark" types in (real per-letter states), Enter. |
| 16.2–18.8 | Pull back; click the theme button; iris from the click reveals the light theme. |
| 18.8–20.6 | Exit blur. |
| 20.6–23.8 | Scale proof: git/git, counter to 86,446 commits · 282 lanes · loaded in 2.3 s (real numbers). |
| 23.8–27.5 | End card: the app's logo draws itself, "gitgraph" wordmark, `$ git graph`, platforms. Held ≥ 2 s. |

**Done when:** no text clipped or overlapping, captions readable at 960 px wide, every UI state
is a real capture, the end card holds ≥ 2 s, GIF ≤ ~8 MB.
