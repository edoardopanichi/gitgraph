# Changelog

Each release bumps `__version__`, which is what lets `pipx upgrade gitgraph` install it, and is
tagged `vX.Y.Z` on `main`.

## 2.1.2

- **Fix, possible loss of work**: Discard is refused while a merge, cherry-pick, revert or
  rebase is in progress. It used to put the files back to the last commit but leave the merge
  open, so the next Commit & Push recorded the merge without the colleague's changes, and
  pulling again did not bring them back. The commit panel now says how to finish or undo the
  operation (`git merge --abort`).
- A rebase that stops at a merge commit is shown as a rebase, not as a merge.

## 2.1.1

- Windows: a page that opens many connections at once could have some refused
  (`ERR_CONNECTION_REFUSED`) because the server's listen backlog was only 5; it is now 128.
- The server reads the body of a write request it refuses (wrong origin, not JSON) before
  answering, so Windows no longer resets the connection before the client reads the answer
  (seen as a flaky test on Windows CI).

## 2.1.0

- **Faster start**: a new gitgraph window is handed straight to the browser that already
  runs (no second browser start, ~0.3-0.5 s saved). On Windows and Linux that browser also
  stays running without windows for 20 minutes after the last gitgraph ends
  (`GITGRAPH_KEEP_BROWSER`), so opening gitgraph again skips its cold start (on macOS Chrome
  stays running by itself). The page asks for its data while it is still loading, the server
  runs its first git calls side by side, and Python loads the server while git looks for the
  repository. See TESTING.md for the numbers on each OS.
- **Pull**: the Fetch button has a menu that turns it into a Pull button (`git pull` into the
  current branch, as your git settings say); the choice is remembered.
- The commit details and the commit panel can be dragged wider or narrower (remembered) and
  widened over the whole window.
- The Checkout button sits at the top of the commit details, with a label, and a new checkout
  icon (an arrow from one branch over to another).
- A second gitgraph that joins the open window as a tab brings that window to the front.

## 2.0.0

- **Commit & Push panel** (`Shift+C`): every kind of change listed as a folder tree, all
  selected by default; one message box (first paragraph = title); Commit & Push, Commit &
  Publish (`push -u` for a branch without upstream), Push N, Publish, Commit, Stash, Discard.
- **Diffs**: click a file (commit details or commit panel) for its diff, inline or side by
  side; open a file in its editor or default app.
- **Checkout** from the branch/tag picker (now searchable, with All / Branches / Tags), from a
  label menu in the graph, or from the commit details; git's reason is shown when it refuses.
- **Fetch** button with the time of the last fetch.
- **Tabs**: a second gitgraph joins the open window as a tab; a killed gitgraph closes its tab,
  and the window with its last tab. Settings (theme, diff mode, graph width) are shared.
- Labels: tags are never hidden behind "+N"; several branches on a commit form one stacked
  label with a count and a hover list.
- Fixes: the window opens maximized on Windows and Linux; clicking a commit no longer shifts
  the graph sideways; a killed server no longer leaves a dead window.
- Faster: on Windows git/git is fully loaded in 1.5 s instead of 3.1 s, the page in 0.5 s
  instead of 2.1 s, commit details in 0.43 s instead of 0.87 s; on macOS a 5000-commit history
  loads in 0.2 s instead of 0.46 s. Idle git processes drop from 117-160 to about 39 per
  minute, and to none while every window is hidden (see TESTING.md).
- Safer: programs are never started from the folder gitgraph runs in (Windows), and
  `python -m gitgraph` / `--detach` never import Python files from it.
- `--screenshot FILE` (with `--size`, `--theme`) saves a PNG without a display.
- Requires git 2.24 or newer for the new git operations (unchanged minimum).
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
