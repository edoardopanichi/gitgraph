# Changelog

Each release bumps `__version__`, which is what lets `pipx upgrade gitgraph` install it, and is
tagged `vX.Y.Z` on `main`.

## 1.2.0

- **Branch picker**: the branch filter is a list you can search. Press `b` (or click it) and
  type part of a branch, remote branch or tag name; arrows and Enter pick one. `main`, `master`,
  `development` and `dev`, when they exist, sit on top as "Show in graph" buttons, which draw only
  that branch and its history (nothing is checked out).
- **Faster on macOS**: git/git (86k commits) is fully loaded in ~1.4 s instead of ~2.8 s, and a
  reload too. git used to flush its output after every commit; the page now gets it in large
  pieces.
- **Fewer git processes** everywhere: the history request starts 1 instead of 3 to 5, the
  refresh check every 1.5 s 2 instead of 4, the repository info 2 to 4 instead of 3 to 8, and
  the `gitgraph` command 1 instead of 2 to find the repository. This matters most on Windows,
  where starting git is slow.
- Scrolling rebuilds only the rows that come into view (git/git: ~1 ms per frame instead of ~7),
  and search lower-cases each commit once (2x faster on big histories).
- `tests/bench.py` times every phase and counts git processes, to compare two versions.

## 1.1.6

- A Chromium-based default browser (Chrome, Edge, Brave, Chromium, Vivaldi) opens the app
  window, instead of the first Chromium browser found. On macOS a default browser without an app
  window (Safari, Firefox, ...) now gets a tab, which opens at once in the running browser; on
  Windows and Linux an installed Chromium still opens the app window, with gitgraph's own taskbar
  icon. `GITGRAPH_BROWSER` still picks the app window's browser.
- A tab whose connection drops without saying goodbye (browser quit, tab put to sleep) keeps
  gitgraph running for 20 seconds instead of 30 minutes.
- Closing the window or tab ends gitgraph after about 1 second instead of 4.

## 1.1.5

- Python 3.9: an HTTP error without a body (seen only in tests so far) no longer breaks an
  author-picture lookup.
- CI: the no-display test no longer runs its Linux part on macOS.

## 1.1.4 - first public release

- Linux verified by hand on Ubuntu 26.04 (Wayland), see [TESTING.md](TESTING.md).
- Partial (blobless) clones: commit details no longer fail on merges with git 2.53, and the
  changed-files list appears in milliseconds instead of ~5 s on big repositories.
- Without a display (SSH, headless servers) gitgraph serves and prints the URL instead of
  trying to open a browser; a browser that fails to start is reported.
- MIT license, contributing and security notes, README for new users.

## 1.1.3

- GitLab: your own picture is shown even for commits GitLab doesn't know (unpushed work).

## 1.1.2

- GitLab author pictures: ask about the author's newest pushed commit; slow servers and
  temporary errors are retried instead of cached as "no picture".

## 1.1.1

- Faster launch with a branded loading page; cached "no picture" answers are asked again after
  a `gh`/`glab` login or an upgrade.
- GitLab author pictures match any verified email of the author, not only the public one.

## 1.1.0

- Author pictures from GitHub and GitLab, with no setup and bounded network use.
- Branch and tag labels in their own column, a column header, and gitgraph stays in the
  terminal you start it from (`--detach` for the old behaviour).
- Standard large-repository check (git/git, 86k commits).

## 1.0.0

- First version: interactive GitLab-style commit graph for any repository, live refresh,
  filters, search, keyboard navigation, light and dark theme; Windows, Linux and macOS.
