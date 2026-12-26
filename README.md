# gitgraph

[![CI](https://github.com/edoardopanichi/gitgraph/actions/workflows/ci.yml/badge.svg)](https://github.com/edoardopanichi/gitgraph/actions/workflows/ci.yml)

An interactive, GitLab-style commit graph for **any** git repository, one command away.

```sh
cd any/repo
gitgraph          # or: git graph
```

A window opens with the whole history: colored branch lanes, merge curves, branch and tag
labels, a date column, and the full commit message when you hover a commit dot. From the same
window you can look at every file's diff, check out a branch, tag or commit, and commit, push,
fetch, pull, stash or discard your changes. It works the same for GitHub, GitLab or purely local
repositories. gitgraph talks to a remote only when you press **Fetch**, **Pull**, **Push** or
**Publish** (with your usual git credentials); browsing never does (in partial clones it lists
changed files without line counts rather than downloading file contents; with git older than
2.44 git itself may still fetch them). The only other network access is for author pictures,
see below.

![gitgraph demo: from the terminal to the graph](docs/demo.gif)

▶ [Watch the demo with sound (MP4, 1080p)](docs/demo.mp4)

![gitgraph, dark theme, hovering a merge commit](docs/screenshot-dark.png)

![gitgraph, light theme, commit details panel](docs/screenshot-light.png)

## Features

- **GitLab network-graph look, modernized**: one row per commit, colored lanes that keep
  their color, smooth merge curves, a month/day column, a header naming every column, avatars.
- **Branch and tag labels next to the graph**, like GitLab: right-aligned in their own column
  with an arrow to their commit, in the branch's color (local and remote alike), so they stay
  visible however long the commit message is. A local branch and its remote copy on the same
  commit (`main` + `origin/main`) are one label with a cloud mark; when they differ, each sits
  on its own commit. Tags are never hidden; several branches on one commit form a stacked label
  with a count (hover for the list).
- **Hover a dot** for author, date, full SHA, refs and the complete commit message.
- **Click a commit** for a details panel: full message, author and committer, parents and
  children (clickable), and the changed files as a folder tree (collapsed by default) with
  `+/-` counts. Click a file for its diff, inline or side by side (one button switches, and the
  choice is remembered); another button opens the file: text files in your editor, documents,
  images and media in their default app, anything else (programs, scripts) is only shown in
  its folder.
- **Commit & Push** (`Shift+C`): every change (staged, unstaged, new, deleted, renamed,
  conflicted) is listed as a folder tree and selected by default; untick what you don't want.
  One message box: the first paragraph is the title, the rest the body. The main button reads
  *Commit & Push*, *Commit & Publish* (a branch without upstream is pushed with `-u`), *Push N*
  or *Publish*; *Commit* alone, *Stash* and *Discard…* (with confirmation) sit next to it.
  While a merge, cherry-pick, revert or rebase is in progress, Stash and Discard are off: the
  panel says how to finish or undo it (for example `git merge --abort` in a terminal).
- **Checkout** from the branch/tag picker, from a label in the graph (click it for a small
  menu) or with the *Checkout* button at the top of the commit details. If git refuses (for
  example because of local changes), nothing changes and gitgraph shows git's reason.
- **Fetch** button (`Shift+F`) with the time of the last fetch. Its arrow menu turns it into a
  **Pull** button (`git pull` into the current branch, as your git settings say: merge, rebase
  or fast-forward only); the choice is remembered. `Shift+F` always fetches.
- The commit details and the commit panel can be **dragged wider or narrower** at their left
  edge (double-click: default width), and widened over the whole window with the button next
  to the close button.
- **Several repositories in one window**: a second `gitgraph` while a window is open adds a
  tab to it (`Ctrl+Tab`, `Ctrl+1..9`, `Ctrl+W`) and brings the window to the front. Ending a
  gitgraph process closes its tab; the window closes with its last tab.
- **Quick to open again**: on Windows and Linux the app window's browser stays running, without
  windows, for 20 minutes after the last gitgraph ends (`GITGRAPH_KEEP_BROWSER`), so the next
  launch skips the browser's cold start. macOS keeps it running by itself.
- **Fast on big histories**: `git log` is streamed into the page, the layout is incremental and
  only the visible rows are drawn. git/git (86k commits, 282 lanes) shows its first screen
  right away and is fully laid out in about 1.4 s, most of it spent inside `git log` itself.
  Beyond 200k commits the rest loads as you scroll.
- **Live**: commit, fetch or switch branches in a terminal and the graph refreshes by itself,
  keeping your position.
- **Filters**: all branches and tags, local branches only, the current branch, or any single
  branch, remote branch or tag, picked from a searchable list (`b`) with an All / Branches /
  Tags switch. `main`, `master`, `development` and `dev`, when the repository has them, sit on
  top as "Show in graph" buttons. Toggle remotes and tags. Date order (like GitLab) or topological
  order (fewer crossings).
- **Search** commit subjects, authors, e-mails, SHA prefixes and ref names; `Enter` /
  `Shift+Enter` to jump between matches.
- **Keyboard**: `↑ ↓` / `j k` move, `Enter` details, `p` / `c` parent / child, `h` HEAD,
  `y` copy SHA, `/` search, `b` branches and tags, `Shift+C` commit, `Shift+F` fetch,
  `← →` scroll the graph sideways, `?` all shortcuts.
- Light and dark theme (follows the system, toggle in the toolbar).
- **Author pictures** from the repository's GitHub or GitLab host, with no setup (see below);
  coloured initials otherwise.
- **No dependencies**: just Python ≥ 3.8 and git. Opens a chromeless app window in Chrome,
  Edge, Brave, Chromium or Vivaldi (your default browser if it is one of them); on macOS a
  default browser such as Safari or Firefox gets a normal tab instead.

## Platforms

Windows, Linux and macOS, with Python 3.8+ and git 2.24+. CI runs the whole test suite on all
three (oldest available Python, 3.9 or 3.10, and 3.13) on every push and pull request, including
a UI suite that drives headless Chrome through every feature, and each release is checked on a
large real history (git/git). Linux and Windows were also verified by hand (see
[TESTING.md](TESTING.md)).

When the default browser can open an app window (below), that browser is used. Otherwise, on
Windows and Linux the first other one installed opens the app window, which gets gitgraph's own
taskbar icon; on macOS the default browser (Safari, Firefox, ...) gets a tab, which opens at once
in the running browser (an app window there would still show the browser's Dock icon).

| | App window | Notes |
| --- | --- | --- |
| macOS | Chrome, Edge, Brave, Chromium, Vivaldi | Safari and others: a tab |
| Windows | Edge (always present), Chrome, Brave | git calls run without console windows |
| Linux | google-chrome, chromium, microsoft-edge, brave, vivaldi | snap browsers get the one-time link instead of the private launch file |

## Install

You need **git** and **Python 3.8 or newer** (`python3 --version`). gitgraph has no other
dependencies. Install it with [pipx](https://pipx.pypa.io), which puts command line tools in
their own environment and on your `PATH`:

```sh
pipx install git+https://github.com/edoardopanichi/gitgraph.git
gitgraph --version
```

No pipx yet?

| System | Install pipx |
| --- | --- |
| macOS | `brew install pipx && pipx ensurepath` |
| Ubuntu / Debian | `sudo apt install pipx && pipx ensurepath` |
| Fedora | `sudo dnf install pipx && pipx ensurepath` |
| Windows | `py -m pip install --user pipx` then `py -m pipx ensurepath` |

Open a new terminal after `pipx ensurepath`. (Plain `pip install git+https://...` works too,
but recent Linux distributions and Homebrew refuse to install into the system Python.)

This installs two commands, `gitgraph` and `git-graph`; git picks up the second one, so
`git graph` works too.

### Update

```sh
pipx upgrade gitgraph
```

This installs the newest release from `main`; it does nothing until a new version is out (see
[CHANGELOG.md](CHANGELOG.md)). A specific release, a branch or a local clone:

```sh
pipx install --force git+https://github.com/edoardopanichi/gitgraph.git@v2.1.2
pipx install --force git+https://github.com/edoardopanichi/gitgraph.git@<branch>
pipx install --force /path/to/your/clone
```

### Uninstall

```sh
pipx uninstall gitgraph
```

gitgraph also keeps a cache (author pictures and the app window's browser profile) that you can
delete: `~/Library/Caches/gitgraph` (macOS), `~/.cache/gitgraph` (Linux),
`%LOCALAPPDATA%\gitgraph` (Windows).

## Usage

```text
gitgraph [PATH] [options]

PATH                     repository or any folder inside it (default: .)
-o, --order {date,topo}  commit order (default: date, like GitLab)
-s, --scope {all,local,head}
                         refs to draw: all (default), local branches, or HEAD only
--no-remotes             hide remote-tracking branches
--no-tags                hide tags
-n, --max-count N        show at most N commits
--tab                    open a normal browser tab instead of an app window
--no-avatars             initials only: never contact GitHub/GitLab for pictures
--no-open                only print the URL and serve until Ctrl+C
-d, --detach             run in the background and give the terminal back
-p, --port PORT          port to listen on (default: random)
--screenshot FILE        save a PNG with a headless browser and exit (no display needed)
--size WxH               window size for --screenshot (default 1600x1000)
--theme {light,dark}     theme for --screenshot
--verbose                log HTTP requests (not with --detach)
-v, --version            print the version
```

`gitgraph` stays in the terminal you start it from while its window is open: closing the window
or pressing Ctrl+C there ends it. With `--detach` it runs in the background instead (on Windows
without any console window) and exits about a second after the last window closes. In `--tab`
mode a tab whose connection drops without closing (for example one the browser put to sleep, or
a browser that was quit) keeps the server around for 20 seconds; a tab that wakes up later shows
"gitgraph server stopped" and you run gitgraph again.
On Linux without a display (an SSH session, a headless server) it opens nothing: it prints the
URL and serves until Ctrl+C, as with `--no-open` (forward the port with `ssh -L` and `-p`).

Environment variables:

| Variable | Effect |
| --- | --- |
| `GITGRAPH_BROWSER` | Browser executable (name or path) to use for the app window, instead of the default browser. |
| `GITGRAPH_STARTUP_TIMEOUT` | Seconds the background server waits for a window to connect (default 60). |
| `GITGRAPH_NO_AVATARS` | Any value: same as `--no-avatars`. |
| `GITGRAPH_DEBUG` | Any value: print why author pictures could not be found. |
| `GITGRAPH_EDITOR` | Editor command for opening text files, e.g. `code --wait` (default: VS Code when installed, otherwise Notepad, TextEdit or the Linux default app). |
| `GITGRAPH_NO_JOIN` | Any value: always open a new window instead of a tab in the open one. |
| `GITGRAPH_CACHE_DIR` | Cache folder to use instead of the default one. |
| `GITGRAPH_KEEP_BROWSER` | Minutes the app window's browser stays running without windows after the last gitgraph ends (Windows and Linux; default 20, `0`: quit with the last window). |

### Author pictures

When the `origin` remote is on GitHub or GitLab (gitlab.com or self-hosted), commits show their
authors' profile pictures. Nothing to configure:

- GitHub: `…@users.noreply.github.com` emails map directly to a picture. Other emails are looked
  up once through GitHub's public API (60 lookups/hour without a token; if `GITHUB_TOKEN`,
  `GH_TOKEN` or a logged-in `gh` CLI is already there, it is used, which also covers private
  repositories).
- GitLab: GitLab is asked who wrote each author's commit, so the commit email is matched
  against all of the user's verified emails, like on GitLab's own pages. The commit asked about
  is the author's newest *pushed* commit (GitLab can't know local-only commits); your own
  picture comes straight from your GitLab profile (any verified email). Public projects need
  nothing. **Private projects need a token** (an SSH key is not enough: it only works for git,
  not for GitLab's API): `GITLAB_TOKEN` with the `read_api` scope, or a `glab auth login` for
  that server, are used when already there (`GITLAB_TOKEN` only when `GITLAB_HOST` is unset or
  names the repository's server). Without one, GitLab's public lookup is used, which only
  finds authors whose *public email* in their GitLab profile is the one they commit with.
  Pictures that GitLab would take from Gravatar are ignored; only pictures uploaded to the
  GitLab instance are shown.
- Other hosts, no picture, offline, rate limits: the coloured initials (when the host could not
  be reached, the page asks again a couple of minutes later). No other service is
  ever contacted, and the page itself never talks to the internet (pictures go through the
  local server).
- Pictures are cached for 7 days ("no picture" for 1 day, but asked again at once after you
  log in with `gh`/`glab` or set a token) in the cache folder
  (`~/Library/Caches/gitgraph`, `~/.cache/gitgraph`, `%LOCALAPPDATA%\gitgraph`). The cache is
  capped at 20 MB (least recently used pictures go first), each picture at 512 KB, and one run
  makes at most 300 lookups, so a repository with thousands of contributors can't download much.
- Lookups send commit ids and authors' email addresses to the repository's own host, and a
  token only to that host. Use `--no-avatars` to turn the feature off.

## Troubleshooting

- **`gitgraph: command not found`** (or `git: 'graph' is not a git command`): pipx's folder is not
  on your `PATH` yet. Run `pipx ensurepath` and open a new terminal.
- **It opens a browser tab instead of a window**: on macOS your default browser (e.g. Safari or
  Firefox) has no app-window mode, or gitgraph found no Chrome, Edge, Brave, Chromium or Vivaldi. For a
  window anyway, point it at one: `GITGRAPH_BROWSER="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"`
  (or `google-chrome`, `msedge`, ...), or keep the tab.
- **Over SSH or on a server without a display**: gitgraph prints the URL and keeps serving. Pick
  a port and forward it: `gitgraph -p 8765` there, `ssh -L 8765:127.0.0.1:8765 host` here, then
  open the printed URL locally.
- **Initials instead of author pictures**: run `GITGRAPH_DEBUG=1 gitgraph` (PowerShell:
  `$env:GITGRAPH_DEBUG=1; gitgraph`) to see why each lookup failed. Common reasons: the email is
  not linked to a GitHub/GitLab account, a private repository without a token, or the GitHub
  rate limit for anonymous lookups. See [Author pictures](#author-pictures).
- **Changed files listed without `+/-` counts**: the repository is a partial (blobless) clone and
  the file contents are not on your machine; gitgraph never downloads them.
- **Slow first screen on a very large repository**: `git commit-graph write --reachable` (or a
  recent `git gc`) makes it appear much sooner.
- **Something else**: [open an issue](https://github.com/edoardopanichi/gitgraph/issues) with
  `gitgraph --version`, `git --version`, your OS and what happened.

## Build and test

```sh
python -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/pytest            # everything below
node --test tests/js/*.test.js   # JavaScript layout tests only
```

- `tests/test_gitdata.py`, `test_gitops.py`, `test_server.py`, `test_cli.py`: git access,
  commit/push/stash/discard/checkout on real repositories, HTTP API, security checks, server
  lifetime, detached launch, joining a window as a tab.
- `tests/test_ui_v2.py`: end-to-end tests of the commit panel, diffs, checkout, labels and the
  tabbed window in headless Chrome.
- `tests/js/`: layout invariants on hundreds of randomized histories, the file tree and the
  diff parser (needs Node.js).
- `tests/test_large_repo.py`: the standard large-repository check, opt-in with
  `pytest -m large` (clones git/git, ~86k commits, and drives every feature with timings).
- `tests/test_ui.py`: drives headless Chrome (needs Node.js >= 20 and a Chromium browser)
  through load, hover, details, search, help, theme, keyboard and filters at three window sizes,
  and runs a layout audit (`tests/e2e/audit.js`) after each step: text cut off without an
  ellipsis, controls overlapping, rows not centred, popups outside the window. Set
  `GITGRAPH_SHOTS=<dir>` to keep the screenshots; CI uploads them as artifacts.
- `tests/bench.py`: times every phase (start, api/meta, api/log, watcher poll, page load,
  scroll, search, reload) and counts git processes, for before/after comparisons.

See [TESTING.md](TESTING.md) for how gitgraph is tested and what to check on each OS.

## Architecture

```mermaid
flowchart LR
    CLI["gitgraph CLI<br/>cli.py"] -->|"spawns, detached"| SRV["local HTTP server<br/>server.py (127.0.0.1, random token)"]
    CLI -->|"opens"| WIN["app window / tab<br/>(Chromium --app or default browser)"]
    SRV -->|"git log, for-each-ref, show, diff-tree"| GIT[("git repository")]
    WIN -->|"GET api/log (streamed)"| SRV
    WIN -->|"GET api/meta, api/commit, api/files"| SRV
    SRV -->|"SSE api/events: repo changed"| WIN
    WIN --- LAY["layout.js<br/>incremental lane layout"]
    WIN --- APP["app.js<br/>canvas graph + virtual rows"]
```

- `src/gitgraph/gitdata.py`: every git call; validates SHAs and ref names before they reach
  git, and pins output-affecting config (`log.showSignature`, colors, encoding).
- `src/gitgraph/server.py`: stdlib `ThreadingHTTPServer`. Binds to `127.0.0.1` only, every URL
  carries a random token, the `Host` header must be loopback (blocks DNS rebinding), strict CSP.
  The app window is started with the `file://` URL of a private (0600) page that forwards to a
  one-time `/open/<code>` link, which redirects to the token URL; the page is deleted once used.
  So neither the token nor the code shows up in a process listing. Browser tabs (`--tab`, or no
  Chromium-family browser) and snap-packaged browsers on Linux get the one-time link directly,
  where it is briefly visible to other local users: one who redeems it before your browser does
  gets read access to the repository's history, messages and file names for as long as the
  server runs (your window then shows "link already used", so this cannot go unnoticed). On a
  shared machine, prefer the default app-window mode with a non-snap browser. A hostile local
  user can also tie up the server with idle connections (denial of service only); gitgraph does
  not defend against that.
  Each open page holds one `api/events` connection and sends an `api/bye` beacon when it closes.
  A watcher polls the refs (and the shallow-clone state) every 1.5 s while a visible page is
  open and pushes `refs` events; it pauses while every page is hidden.
  Requests that change the repository (`POST api/git`, `api/prefs`) must come from the page
  itself (exact `Origin`, JSON body) and name the exact file list the page showed, so a stale
  page cannot commit or discard something you have not seen. Opening a file never runs
  executables or scripts.
- `src/gitgraph/gitops.py`: working-tree status, commit, push, fetch, pull, stash, discard,
  checkout, diffs and "open file"; one git write at a time per repository.
- `src/gitgraph/appwindow.py`: keeps the app browser warm between launches (it is started with
  `--keep-alive-for-test`, which keeps it running without windows; a small reaper
  process quits it once no gitgraph has run for `GITGRAPH_KEEP_BROWSER` minutes, counting the
  lease files of running gitgraphs), and brings the window to the front when a tab joins it.
  A new window goes straight to the running browser, with the same message a second browser
  start would send (`WM_COPYDATA` to its `Chrome_MessageWindow` on Windows, its profile's
  `SingletonSocket` on Linux and macOS); that skips loading the browser executable again (~0.5 s on
  Windows). It is not a public interface, so gitgraph still starts the browser the usual way
  when the page does not connect within 10 s.
- `src/gitgraph/web/boot.js`: loaded first, it asks for the settings, the metadata and the
  default history while the rest of the page is still loading.
- Window tabs: the app window loads `shell.html`, which holds one frame per repository. Each
  server writes a private (0600) window file with a secret; a second launch proves it knows the
  secret (HMAC challenge both ways) and asks the window's server to add its one-time link as a
  tab, falling back to its own window after 8 s.
- `src/gitgraph/web/layout.js`: assigns each commit a row and a column and each parent link an
  edge `(child row/col, lane, parent row/col)`. Lanes never move sideways, so streaming more
  commits never reshuffles what is on screen. A snapshot of running edges every 64 rows makes
  "which edges cross rows a..b" a cheap query.
- `src/gitgraph/web/app.js`: draws the graph and date column on a canvas and recycles a small
  pool of DOM rows, so the cost of a frame does not depend on the size of the history.

### API

All routes live under `/<token>/`.

| Route | Returns |
| --- | --- |
| `api/meta` | repository name and path, HEAD, refs, defaults from the command line |
| `api/log?order=&scope=&ref=&remotes=&tags=&max=` | streamed `git log`: one commit per line, fields separated by `\x1f` (sha, parents, commit time, author time, author, e-mail, subject), ended by `\x1eEND\t<exit code>` |
| `api/commit?sha=` | full message, author, committer and dates of one commit |
| `api/files?sha=` | files changed against the first parent (`--numstat`, renames detected) |
| `api/events` | server-sent events: `hello`, then `refs` whenever the refs change |
| `api/status` | working-tree changes, branch, upstream, ahead/behind, last fetch |
| `api/diff?sha=&path=` | one file's diff in a commit; `api/wdiff?path=` the same for a working-tree change |
| `api/prefs` | GET / POST theme, diff mode, graph and panel widths, Fetch/Pull choice, shared by all windows |
| `POST api/git` | `{op: commit, push, fetch, pull, stash, discard, checkout, open, ...}` |
| `POST api/visibility` | the page was hidden or shown (pauses the watcher) |
| `POST api/bye` | the page is closing (lets the server exit right away) |

## Contributing

Bug reports and pull requests are welcome: see [CONTRIBUTING.md](CONTRIBUTING.md). Please report
security problems privately ([SECURITY.md](SECURITY.md)).

## License

[MIT](LICENSE) © Edoardo Panichi
