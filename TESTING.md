# Testing gitgraph

Notes for whoever tests gitgraph next, especially on **Windows** and **Linux**. Everything so
far was developed and hands-on tested on macOS (Chrome, Python 3.8 and 3.15, git 2.24). CI runs
the automated suite on all three systems, but CI cannot see windows, consoles or real browsers.
The sections below list what worked well for finding bugs, and what is most likely to break on
the other systems.

## 1. Automated suite

```sh
python -m venv .venv
.venv/bin/pip install -e ".[dev]"           # Windows: .venv\Scripts\pip install -e ".[dev]"
.venv/bin/python -m pytest -v -rs           # everything (~90 s)
node --test tests/js/*.test.js              # layout invariants only
GITGRAPH_SHOTS=/tmp/shots .venv/bin/python -m pytest tests/test_ui.py   # keep UI screenshots
```

| File | Covers |
| --- | --- |
| `tests/test_gitdata.py` | git access: refs (tags of tags, U+2028 names), shallow clones, partial-clone fallback, paths |
| `tests/test_gitops.py` | status, commit (all / subset / renames / odd file names), push and publish to a local bare remote, fetch, stash, discard (refused during a merge, cherry-pick, revert or rebase), checkout and its refusals, diffs, open file; runs on git 2.24 too |
| `tests/test_server.py` | API, token/Host checks, launch link, SSE, lifetime (bye beacon), both pipe readers, write checks (Origin, JSON, stale selection), prefs, joining a window as a tab, hidden pages pause the watcher |
| `tests/test_cli.py` | parser, `--detach` launch, `--tab` launch link, browser fallback |
| `tests/test_avatars.py` | remote parsing, GitHub/GitLab lookups through a fake web, cache limits |
| `tests/js/layout.test.js` | lane layout invariants on hundreds of random histories, query correctness, speed |
| `tests/test_ui.py` | real headless Chrome: every feature at 5 window sizes and both themes + layout audit |
| `tests/test_ui_v2.py` | real headless Chrome: commit and publish, discard and stash (off during a merge), labels / stacked label / label menu / picker checkout, refused checkout, details tree and diff (and no sideways jump), the tabbed window with a second gitgraph killed |
| `tests/js/tree.test.js`, `diff.test.js` | file tree grouping and the diff parser / inline and split rendering |
| `tests/test_large_repo.py` | **standard large-repo check** (opt-in, `pytest -m large`): clones git/git and drives every feature on 86k commits, with timings and the audit |
| `tests/bench.py` | not a test: times every phase and counts git processes, to compare two checkouts (see section 6) |

Run the large-repository check before every release and after any change to loading, layout,
drawing or labels (CI runs it on tags):

```sh
pytest -m large -v -s                                   # clones git/git to a temp dir (~40 s), deletes it
GITGRAPH_LARGE_REPO=/path/to/git pytest -m large -v -s  # reuse a clone you keep
```

It prints the timings (reference on a 2024 laptop: first rows ~0.4 s, fully loaded ~1.5 s for
86,479 commits / 282 lanes) - compare them on each OS.

`test_ui.py` needs Node.js >= 20 and a Chromium browser (`GITGRAPH_TEST_CHROME=<path>` to choose
one). It is skipped otherwise; check the `-rs` summary so a skip is not mistaken for a pass.
Without `GITGRAPH_TEST_CHROME` it takes the browser gitgraph itself would use, so a
`GITGRAPH_BROWSER` exported in your shell (for example a fake one, to keep windows from opening)
makes every UI test fail with "chrome did not start": unset it, the tests set their own.

## 2. Techniques that found real bugs (reuse them)

1. **Headless Chrome over the DevTools protocol** (`tests/e2e/cdp.mjs`): load the page, hover
   (`moveEval`), click (`clickEval`), type, press keys, screenshot, collect console errors. The
   page exposes `window.__gitgraph` (`state`, `data()`, `dot(row)`, `select(row)`) so coordinates
   don't have to be guessed. Found: hidden ref labels, stale labels in hidden DOM, 404 console
   noise, header misalignment.
2. **Layout audit** (`tests/e2e/audit.js`, evaluated after each UI step): text cut off without an
   ellipsis, controls overlapping, rows/labels not centred, header not above its column, popups
   outside the window. Found ~10 layout bugs at 820/700/540 px widths and with the details panel
   open. **Always also look at the screenshots yourself**: the audit misses things a human sees
   immediately (an icon-only pill, an unusable 90 px list).
3. **Run against every repository on the machine** and compare the commit count with
   `git rev-list --branches --remotes --tags HEAD --count`; check for console errors.
4. **A big real history**: `git clone --filter=blob:none --no-checkout https://github.com/git/git`
   (86k commits, 282 lanes; delete it afterwards). Measure time to first rows and full load,
   then test deep scrolling, search, details. The debug URL parameters
   `?eager=5000&prefetch=3000` and `?maxscroll=100000` force the lazy-loading and scaled-scroll
   code paths without needing a million commits.
5. **Synthetic worst cases** for the layout (`randomHistory` in `tests/js/layout.test.js`,
   50k branch tips on one commit): found an O(commits x lanes) slowdown and unbounded memory.
6. **Real launch with a real browser**, then quit it (`kill -TERM` on the Chrome process using
   the `gitgraph/browser-profile` folder): checks the window opens, holds one connection, and
   the server exits ~4 s later. Found: Python 3.8 `getfqdn` 35 s startup hang, tab-mode link
   already spent, `$BROWSER` blocking before the server ran.
7. **Re-inject a fixed bug and confirm the test fails.** One regression test passed with the bug
   present until the fake browser behaved like a real one (returning at once).
8. **Independent reviews** (different models, given the code, not the author's conclusions):
   found launch-link, refresh, partial-clone and accessibility bugs.

### Rules learned the hard way

- Never let tests open the user's real browser: set `GITGRAPH_BROWSER` (app window) **and**
  `BROWSER` (tab mode, Python's `webbrowser`) to a fake program (`tests/conftest.py:make_program`).
- Don't `git stash` in this repo while testing (it emptied the index once; `git reset` fixed it).
  Tests of commit/stash/discard run on throwaway repositories made by `tests/conftest.py`.
- Tests use a temporary `GITGRAPH_CACHE_DIR`, so they never touch your prefs or window files.
- `git stash push` with `GIT_LITERAL_PATHSPECS=1` leaves untracked files behind: gitgraph
  stashes with `:(literal)` pathspecs instead (covered by `test_gitops.py`).
- No fixed sleeps for readiness: poll for a condition (`"until"` steps in `cdp.mjs`).
- Resize the window inside a plan with a `{"resize": [w, h]}` step (`cdp.mjs`): layout bugs that
  only show after a resize (row pool, picker position) need it.
- Speed work: count git processes, not just milliseconds (`test_server.py::test_git_process_counts`);
  each one costs ~15 ms on macOS and Linux and ~60 ms on Windows.

## 3. Manual checklist (do these by hand on each OS)

- [ ] `pipx install .` (or `pip install .`) in a fresh environment; `gitgraph --version`,
      `git graph --version` (git must find `git-graph` on PATH).
- [ ] `gitgraph` in a repo from a terminal: an app window opens, the terminal stays attached,
      **Ctrl+C in that terminal** ends it, **closing the window** ends it (prompt comes back).
- [ ] `gitgraph --detach`: the prompt returns at once, **no console window appears**, closing the
      window ends the background process (check the process list).
- [ ] `gitgraph --tab`: opens in the default browser; works; closing the tab ends it after ~1 s.
- [ ] No other browser installed (rename Chrome/Edge temporarily or `GITGRAPH_BROWSER=none-x`):
      falls back to a tab.
- [ ] Default browser: set it to Edge or Brave with Chrome installed: the app window is that
      browser, not Chrome. Set it to Firefox (or Safari) with Chrome installed: macOS opens a tab
      in the default browser; Windows and Linux still open the Chrome app window.
- [ ] `--tab`: quit the whole browser: gitgraph exits ~20 s later.
- [ ] Reload the app window and a tab (Ctrl+R / F5), also on a large repository: the page comes
      back; gitgraph must not exit during the reload (1 s grace).
- [ ] Hover a dot (tooltip with the full message), click (details with files), search, `?` help,
      theme toggle, Date/Topo, Remotes/Tags, the branch picker (`b`, type, Enter; the "Show in
      graph" buttons), resize the window to ~540 px.
- [ ] Commit / switch branch in another terminal while the window is open: it refreshes by itself.
- [ ] The window opens maximized (Windows, Linux) or at 1440x900 (macOS).
- [ ] A second `gitgraph` in another repo adds a tab to the open window; killing that process
      (`kill -9` / Task Manager) removes the tab; killing the last one closes the window.
- [ ] Commit panel (`Shift+C`): commit a subset, Commit & Publish on a new branch, Stash,
      Discard; checkout from a label menu and from the picker; a refused checkout shows git's
      reason; Fetch. Open a file from the details panel (an editor or the default app opens).
- [ ] `gitgraph --screenshot shot.png` works without a display.
- [ ] Author pictures on a GitHub repo and, if available, a GitLab one (see section 5).
- [ ] The secret token is not in any process command line (section 4 has the commands).

## 3b. Verified for 2.0.0 (2026/12/17), on all three systems

Run through T3 on three machines: Windows 11 (git 2.54, Python 3.13, Chrome/Edge), macOS
(Apple git 2.24.1, Python 3.15, Chrome 159) and Ubuntu (git 2.53, Python 3.14, Chrome 158,
headless). Each fix of four independent review cycles was re-run on all three.

| | Windows | macOS (git 2.24) | Ubuntu |
| --- | --- | --- | --- |
| `pytest -rs` | 172 passed, 3 platform skips | 168+ passed, git-version and Windows-only skips | 169+ passed, Windows/case-insensitive skips |
| `node --test` | 23 passed | 23 passed | 23 passed |
| `pytest -m large` (git/git, 86,702 commits) | 3 passed, loaded 1.4-2.2 s | 3 passed, loaded 1.2-1.5 s | 3 passed, loaded 0.7-0.9 s |
| App window | opens maximized | fills the screen (1440x817 of 1440x817) | headless only |
| Second launch joins as a tab | yes | yes (checked over the DevTools endpoint) | - |
| Killing a gitgraph closes its tab, the last one the window | yes | yes (page target gone; Chrome itself stays, as usual on macOS) | - |
| Two launches at the same moment | - | two windows, no dead tab | - |

Screenshots of every v2 screen, from each system, were kept on throwaway branches
(`feature/v2-shots-mac`, `feature/v2-shots-linux`) and in the UI test artifacts.

Benchmark (`tests/perf/bench.py`, medians of 3 runs, v1.1.5 -> 2.0.0):

| | Windows synth5k | Windows git/git | macOS synth5k | Ubuntu synth5k |
| --- | --- | --- | --- | --- |
| Fully loaded (ms) | 1451 -> 938 | 3063 -> 1498 | 458 -> 205 | 132 -> 137 |
| Page load (ms) | 484 -> 48 | 2100 -> 523 | - | 48 -> 36 |
| Click to details (ms) | 540 -> 205 | 872 -> 428 | 202 -> 2 | 167 -> 1 |
| Idle git processes / min | 117 -> 36 | - | - -> 39 | 160 -> 39 |
| Idle CPU (%) | 0.94 -> 0.73 | 1.30 -> 0.20 | - -> 0.36 | 0.30 -> 0.15 |
| Server memory (MB) | about the same | - | 22.3 -> 23.0 | 24 -> 24.7 |

Memory and scrolling did not improve much: they were already small.

## 3c. Startup, verified for 2.1.0 (2026/12/17)

`tests/e2e/launch_bench.mjs`: time from the `gitgraph` command to the window, the first rows
and the fully loaded graph, with the real browser (medians of 5 runs after a warm-up).
*Cold*: the browser is quit after each run. *Natural*: only the window is closed, 4 s after
loading, as a user does; from the second run on the browser is still running (macOS: by
itself; Windows and Linux: kept by gitgraph). Fully loaded ms, v2.0.0 -> 2.1.0:

| | Windows | macOS | Ubuntu (XWayland, see below) |
| --- | --- | --- | --- |
| small repo, natural | 1050 -> 598 | 712 -> 512 | 526 -> 203 |
| small repo, cold | 1207 -> 995 | 1154 -> 1119 | 524 -> 524 |
| git/git, natural (first rows) | 1952 -> 1766 (654) | 1699 -> 1580 (570) | 1211 -> 1188 (754) |
| git/git, cold | 2137 -> 1973 | 1909 -> 1960 | 1203 -> 1229 |

What made the difference:
- The browser kept running between launches (`--keep-alive-for-test`; `--disable-extensions`
  would undo it). Closing the window by hand does not end it on Windows or Linux; the reaper
  quits it after `GITGRAPH_KEEP_BROWSER` minutes (checked on Windows and Ubuntu, 20-60 s with
  0.3 min).
- The direct hand-over (`appwindow.hand_over`): starting the browser executable only to pass
  the window on costs ~0.45 s on Windows and ~0.3 s on macOS. Checked: Windows; macOS 62/62
  launches handed over, no new browser process, no extra window, also with a profile path over
  the 104-byte socket limit; Ubuntu 10/10 plus a 116-byte path.
- `api/meta` on Windows: four git calls of ~50 ms in a row became two (797 -> 550 ms into a
  launch).

Bugs the cross-system runs found (fixed): on Linux Chromium rewrites `/proc/<pid>/cmdline` as
one space-joined string, so the reaper never found the browser; on macOS the browser can
close the hand-over socket before gitgraph's `shutdown()`, which raised ENOTCONN and started a
second browser with a stray window; the socket path must be the link's target, not the
profile's link.

Open: on Ubuntu with Chrome on native Wayland, the first window of a freshly started browser
drew nothing for ~3-4 s (rows at 3.2-4.2 s, data in at ~0.5 s), in v2.0.0 as well; windows
handed to a running browser and XWayland (`--ozone-platform=x11`) did not stall, and
`--disable-gpu-vsync` did not help. That machine's lid was closed and its session locked,
which may be the cause; check with the screen on.

The test suite's own Chrome instances leave `com.google.Chrome.*` folders in the temporary
folder (they are killed, not closed).

## 4. Windows: what to look at first

### Verified on Windows (2026/11/27)

Windows 11 (10.0.26300), Python 3.13, git 2.54 (Git for Windows), Node 24, Chrome 158, display
at 125 %. Automated suite: 85 passed, 2 skipped (the POSIX-only and trailing-space cases);
`test_ui.py` ran (not skipped) and `node --test` passed. Checked by hand or by script:

- `gitgraph.exe` / `git graph --version`; Chrome found under `Program Files`.
- `--detach`: returns in ~1 s, **no console window**, not even a transient one (windowed
  processes polled every 100 ms for 8 s); closing the window ends the server ~4 s later; no
  `git.exe` left; the launch file is deleted; no token in any process command line.
- Foreground: a real console **Ctrl+C** ends it at once (exit 0); closing the window ends it ~4 s
  later. To send Ctrl+C from a script, start the target in its own console and call
  `AttachConsole` + `GenerateConsoleCtrlEvent(CTRL_C_EVENT, 0)` from a helper process. The
  target must not inherit "ignore Ctrl+C" (`SetConsoleCtrlHandler(NULL, TRUE)`): agent and CI
  shells often have it set, so launch through a wrapper that calls
  `SetConsoleCtrlHandler(NULL, FALSE)` first, or every target (even `time.sleep`) ignores it.
- Repository paths: spaces + non-ASCII (`with space é ü 日本`), a junction, a UNC path
  (`\\localhost\C$\...`), an 8.3 short path, a subfolder, the `.git` folder.
- Output to a cp1252 pipe with a non-ASCII repo path: no crash.
- Two `gitgraph -p 8765`: the second fails with `WinError 10048`.
- 60k-commit synthetic repo (41 branches): full `/api/log` (7 MB) in 0.58 s; 20 log streams
  aborted mid-way leave no `git.exe log` behind; a commit from another terminal reaches the page
  (`event: refs`) within ~1 s.
- Author pictures on this GitHub repo: fetched (~1 s), then served from
  `%LOCALAPPDATA%\gitgraph\avatars`; the `gh auth token` lookup opens no window.
- `test_ui.py`'s feature plan at 125 % and 150 % device scale: audit clean, canvas sharp; the
  17 px classic scrollbar keeps the header aligned.

Not done yet on Windows: `--tab` and the no-Chromium fallback by hand (covered only by
`test_cli.py` with fake browsers), Brave-only/Edge-only machines, another drive and a real
network share, `core.autocrlf`/`core.longpaths` in the details panel, the git/git clone.

Originally reported by a user on Windows (fixed on macOS, verified above):

1. **A black console window opened with the app and stayed open.** The default is now to stay in
   the launching terminal (no new process); `--detach` uses `CREATE_NO_WINDOW` instead of
   `DETACHED_PROCESS` (`cli.py:_spawn_detached`). Verify: no extra window in either mode, and no
   console flashes every 1.5 s (the ref watcher runs git; `gitdata._POPEN_FLAGS` adds
   `CREATE_NO_WINDOW` to every git call). If a window still appears, check which process owns
   it (Task Manager > Details, or Process Explorer) - it could be `gitgraph.exe`'s launcher,
   `python.exe`, `git.exe`, `gh.exe` or `glab.exe` (avatar token lookups in
   `avatars._github_token` / `_gitlab_token`).
2. **Ctrl+C should stop it from the launching terminal.** `serve_forever` polls every 0.25 s so
   Python can handle the signal; verify in cmd.exe, PowerShell and Windows Terminal.
3. **Author pictures "don't work properly".** Run with `set GITGRAPH_DEBUG=1` (PowerShell:
   `$env:GITGRAPH_DEBUG=1`) and `gitgraph`: every failed lookup is printed with its reason.
   Likely causes, most likely first: the author email is not linked to a GitHub account (expected:
   initials); the remote URL is not recognised (`python -c "from gitgraph.avatars import
   detect_host; print(detect_host('.'))"`); a private repo without `GITHUB_TOKEN`/`gh` login;
   rate limit (60/h without a token); TLS/proxy errors (`CERTIFICATE_VERIFY_FAILED` on corporate
   networks); the cache folder `%LOCALAPPDATA%\gitgraph\avatars` not writable. Also check that
   `blob:` images render (CSP in `server.py`).

   **GitLab (found 2026/11/27, fixed):** GitLab's `/api/v4/avatar` matches only the *public
   email* of a profile, which most people leave empty, so nearly every GitLab author showed
   initials. gitgraph now asks GitLab's GraphQL API who wrote the commit
   (`project.repository.tree(ref: sha).lastCommit.author.avatarUrl`), which matches any verified
   email, and falls back to the email lookup when the project is not visible. Private projects
   need `GITLAB_TOKEN` (`read_api`) or a `glab auth login` for that server; an SSH key does not
   help. Verified live on a public gitlab.com project without a token (an author with no public
   email now gets their picture). To verify on a private server: `glab auth login --hostname
   <server>`, then `GITGRAPH_DEBUG=1 gitgraph`; "project ... not visible" means no usable token.
   Verified on a private self-hosted server with a `glab` login whose token is in the Windows
   keyring (`glab config get token` returns it): ~0.8 s once for the token, then ~0.7 s per
   author. Two traps met on the way: an older pipx install (check `gitgraph --version` and which
   `gitgraph` runs first on PATH), and "no picture" answers cached by an older version or
   before the login; those are now asked again (`avatars.LOOKUP_VERSION`, `auth` in the cache
   metadata).

   **Still initials with 1.1.1 (2026/11/27, fixed in 1.1.2):** the page asks once per author,
   with the author's *newest* commit in the graph. That is often a local-only commit or merge
   GitLab does not know, so GitLab answered nothing and only the public-email lookup was left.
   A slow GraphQL answer (> 6 s; a cold first lookup measured 5 s) or a 5xx/429 was treated as
   "offline": nothing cached, and the page never asked again. Now: the commit asked about is the
   author's newest pushed non-merge commit (`git log --remotes --no-merges --author=<email>`,
   ~70 ms), then the shown one; GraphQL gets 15 s and any failure falls back to the email
   lookup; network trouble answers `503` + `Retry-After` and the page asks again (3 tries).
   `LOOKUP_VERSION` 3 re-asks the misses cached by 1.1.1.

   **Only my own picture missing with 1.1.2 (2026/11/27, fixed in 1.1.3):** everyone else showed,
   the token owner did not; a "no picture" was cached for their email (with a token). GitLab
   itself answered correctly for 6 of their pushed commits, so the commit chosen locally was not
   one GitLab could name (own work is the most likely to be unpushed), and the public-email
   fallback finds nothing without a public email. Now the token owner's verified emails and
   picture come from `/api/v4/user` + `/api/v4/user/emails` (once per run), no commit needed.
   Verified live with an unknown commit id: picture in 1.6 s. `LOOKUP_VERSION` 4.

   **Launch page (2026/11/27):** a cold Chromium start takes ~2-3 s on Windows, during which the
   private launch page is visible; it used to be a bare "Open gitgraph" link. It now shows the
   logo and "Opening <repo>…" in the app's colours and forwards with `location.replace` (meta
   refresh as fallback); the link appears only after 4 s. The first `api/meta` (~10 git calls,
   ~0.7 s on Windows) is now prepared while the browser starts (`GitGraphServer.warm_up`), and the
   watcher's first signature no longer delays the browser launch: graph data requested ~2.2 s
   after `gitgraph` instead of ~4.3 s on the same machine.

Other Windows risks:

- Paths: `git rev-parse` prints `C:/x/y`; `find_repo` normalizes. Test repos on another drive,
  UNC paths (`\\server\share\repo`), paths with spaces and non-ASCII names, a repo opened through
  a junction.
- Console encodings: run in a cp1252/cp437 console on a repo path with non-ASCII characters
  (`cli._safe_console` should prevent crashes).
- Browser discovery: Edge is always present (`browser._WIN_PATHS`); check Chrome-only and
  Brave-only machines, per-user installs under `%LOCALAPPDATA%`, and Chrome's
  `--user-data-dir` profile in `%LOCALAPPDATA%\gitgraph\browser-profile`.
- `.cmd`/`.bat` as `GITGRAPH_BROWSER` (used by the tests) - argument quoting.
- Launch file: `%LOCALAPPDATA%\gitgraph\launch\open-*.html` must be deleted after use; Windows may
  refuse to delete a file the browser still has open (`server.forget_launch_file`).
- Process command lines must not contain the token:
  `Get-CimInstance Win32_Process | ? CommandLine -match 'gitgraph|chrome' | select CommandLine`.
- Port reuse: `allow_reuse_address` is off on Windows; two `gitgraph -p 8000` must not both work.
- Pipe reading: Windows uses the threaded `_PipeReader`; switch filters quickly on a big repo and
  check that no `git.exe log` processes are left behind.
- Line endings (`core.autocrlf=true`) and long paths (`core.longpaths`) in the details panel.
- High-DPI (125 %/150 % scaling): canvas sharpness, dot/row alignment, 1 px header alignment.
- The 17 px classic scrollbar: header columns must still line up with the rows.

## 5. Linux: what to look at first

### Verified on Linux (2026/11/28)

Ubuntu 26.04 (Wayland session), Python 3.14 (system) in a venv and through `pipx install .`,
git 2.53, Node 26, Google Chrome (.deb) and snap Firefox. Automated suite: 108 passed, none
skipped (`test_ui.py` ran); `node --test` passed; `pytest -m large` passed: git/git 86,451
commits / 282 lanes, first rows ~0.4 s, fully loaded ~1.6 s.

Found and fixed:

1. **Blobless clones: commit details failed (500) and every file list took ~4.7 s.** git 2.53
   still computes a merge's diff under `git show -s`; for a merge that brings in a rename it
   needs file contents, which a blobless clone does not have. And every request for a missing
   blob costs git ~4.7 s (on git/git) of scanning the promisor packs before it fails. Now
   `git log -1` reads commits (never diffs), and in a partial clone the blobs are checked with
   `cat-file --batch-check` (~5 ms) before `--numstat`: details ~2 ms, files ~10 ms.
2. **No display (SSH, headless server): nothing opened, the output said "app window", and the
   server quit after 60 s.** Without `DISPLAY`/`WAYLAND_DISPLAY` (and no `$BROWSER` /
   `$GITGRAPH_BROWSER`) gitgraph now serves like `--no-open` and says so. If an app window fails
   and no tab can be opened either, it prints the URL instead of staying silent.

Checked by hand or by script:

- `gitgraph --version` and `git graph --version` from the pipx install.
- Every repository on the test machine (13, 1 to 11k commits) in headless Chrome:
  commit count equal to `git rev-list --branches --remotes --tags HEAD --count`, hover, details,
  search, keys, Topo order, layout audit clean, no console errors; first rows 0.15-0.6 s.
- Foreground, app window (Wayland): window process after 0.2 s, graph requested within 1 s;
  closing the window ends it 4.4 s later (exit 0); Ctrl+C (SIGINT to the process group) ends it
  at once; the launch file is deleted; no token on any command line; no git left running.
- `--detach`: prompt back in 0.16 s; survives a hang-up of the launching terminal's session
  (own session); exits 4.7 s after the window closes.
- `--tab` through `BROWSER="google-chrome --user-data-dir=... %s"`: the page is served while
  the `$BROWSER` command blocks; closing the tab ends gitgraph 4.4 s later (bye beacon).
  Quitting the whole browser sends no bye: the server stayed 30 min, as designed for tabs then
  (now 20 s).
- Snap Firefox (`BROWSER=firefox`, not running): cold start, graph requested after 2.9 s.
- Default browser (2026/11/30, Chrome 158 .deb, snap Firefox 159): with the default simulated
  through `XDG_CONFIG_HOME`/`mimeapps.list`, both `google-chrome.desktop` and
  `firefox_firefox.desktop` open the Chrome app window; it exits 4.3 s after the window closes.
- `--tab` lifetime: closing the tab ends gitgraph after 4.6 s; killing Chrome or Firefox after
  20.6-20.7 s. A tab in the background (Chrome, snap Firefox) or a minimized Chrome window kept
  its connection for 5.5 min: no "server stopped" when coming back.
- Live refresh on an 11k-commit / 5.5k-ref repository: commit, branch, checkout, tag reach the
  page in 1.0-1.5 s; the idle watcher uses ~1.5 % of one core (~1.2 % on git/git).
- Smoothness in headless Chrome on git/git and llama.cpp: scrolling, sideways scrolling and
  hovering at 60 fps (p95 <= 20 ms; a random jump across 86k rows costs one frame of up to
  ~80 ms); search input to frame ~11 ms; theme toggle < 50 ms; Date/Topo or Remotes on git/git
  ~1.3 s (git log), ~0.3 s on llama.cpp.
- Screenshots (fonts, emoji, `Ctrl`/`⇧` labels, 540 px) look right with Ubuntu's fonts.

Not done yet on Linux: X11 session, snap Chromium app window, Flatpak browsers, Python 3.8 /
git 2.25 (old LTS; CI covers the oldest available Python), read-only or NFS home.

- Snap browsers (Ubuntu's Chromium and Firefox) cannot read `~/.cache`: the private launch file is
  skipped for them (`browser._is_snap`); verify a snap Chromium app window and a snap Firefox tab.
- `xdg-open` vs `$BROWSER` (a `$BROWSER` command makes Python wait until the browser exits; the
  page is served from a thread meanwhile - verify with `BROWSER=firefox` and Firefox closed).
- Wayland vs X11 app windows; headless servers without a display (`gitgraph` should fall back to
  printing the URL; `--no-open` over SSH with port forwarding).
- Chromium found as `chromium`, `chromium-browser`, `google-chrome-stable`, Flatpak installs
  (`flatpak run com.google.Chrome` is not on PATH: currently not detected).
- `XDG_CACHE_HOME` respected for the cache; read-only home (`HOME` on NFS) must not crash.
- Detached mode survives closing the terminal (`start_new_session`), and Ctrl+C in foreground.
- Fonts: the UI uses system fonts; check Ubuntu, Fedora and a minimal distro for missing glyphs
  (the emoji test subject) and the `⌘`/`Ctrl` shortcut labels.
- Python versions shipped by distros (3.8 on old LTS) and git versions (2.25 on Ubuntu 20.04).

## 6. Performance references (macOS, M-series)

| Case | Result |
| --- | --- |
| git/git, 86k commits, 282 lanes | first rows ~0.3 s, full load ~1.4 s (git log alone ~1.0 s) |
| Layout of 200k synthetic commits with 21k open branches | ~0.43 s |
| 50k branch tips on one commit | 0.7 MiB of checkpoints, 0.1 s |
| `gitgraph` command until the window is requested | ~0.3 s |

Compare against these on the other systems; a large gap points at the platform (process
spawning on Windows is much slower, for instance).

To compare two versions phase by phase (start, api/meta, api/log, refresh poll, page load,
scroll, search, reload, git process counts), run the same script against both trees:

```sh
git worktree add /tmp/gg-main main
python tests/bench.py /tmp/gg-main /path/to/git . --runs 5 --out before.json
python tests/bench.py .            /path/to/git . --runs 5 --out after.json
```
