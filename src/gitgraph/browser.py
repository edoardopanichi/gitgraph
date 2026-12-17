"""Open the UI: a chromeless app window when a Chromium browser exists, else a tab."""

from __future__ import annotations

import hashlib
import hmac
import html
import json
import os
import pathlib
import secrets
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from typing import Callable, Dict, List, Optional, Tuple

_MAC_APPS = (
    ("Google Chrome", "Google Chrome"),
    ("Chromium", "Chromium"),
    ("Microsoft Edge", "Microsoft Edge"),
    ("Brave Browser", "Brave Browser"),
    ("Vivaldi", "Vivaldi"),
    ("Google Chrome Canary", "Google Chrome Canary"),
)
_LINUX_BINS = (
    "google-chrome", "google-chrome-stable", "chromium", "chromium-browser",
    "microsoft-edge", "microsoft-edge-stable", "brave-browser", "vivaldi",
)
_WIN_PATHS = (
    r"Google\Chrome\Application\chrome.exe",
    r"Microsoft\Edge\Application\msedge.exe",
    r"BraveSoftware\Brave-Browser\Application\brave.exe",
    r"Chromium\Application\chrome.exe",
)


def cache_dir() -> str:
    override = os.environ.get("GITGRAPH_CACHE_DIR")
    if override:
        return override
    if sys.platform == "darwin":
        base = os.path.expanduser("~/Library/Caches")
    elif os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~\\AppData\\Local")
    else:
        base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    return os.path.join(base, "gitgraph")


def find_chromium() -> Optional[str]:
    """Path of a Chromium-family browser, honouring ``$GITGRAPH_BROWSER``."""
    override = os.environ.get("GITGRAPH_BROWSER")
    if override:
        from .gitdata import which
        return override if os.path.exists(override) else which(override)
    if sys.platform == "darwin":
        for root in ("/Applications", os.path.expanduser("~/Applications")):
            for app, exe in _MAC_APPS:
                path = os.path.join(root, app + ".app", "Contents", "MacOS", exe)
                if os.path.exists(path):
                    return path
        return None
    if os.name == "nt":
        roots = [os.environ.get(k) for k in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
        for root in filter(None, roots):
            for rel in _WIN_PATHS:
                path = os.path.join(root, rel)
                if os.path.exists(path):
                    return path
        return None
    for name in _LINUX_BINS:
        path = shutil.which(name)
        if path:
            return path
    return None


# Shown while the browser goes on to the server (a moment, or ~2-3 s while a cold
# Chromium starts): the app's colours and logo instead of a bare link. The link only
# appears if forwarding seems stuck.
_LAUNCH_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="color-scheme" content="light dark">
<title>%(title)s</title>
<meta http-equiv="refresh" content="0;url=%(url)s">
<style>
:root { --bg: #ffffff; --fg: #4b5563; --muted: #8a93a3; --accent: #3e63dd; }
@media (prefers-color-scheme: dark) {
  :root { --bg: #111418; --fg: #b4bcc8; --muted: #6f7988; --accent: #6e8efb; }
}
html, body { height: 100%%; margin: 0; background: var(--bg); }
body { display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 16px;
  font: 14px/1.4 -apple-system, BlinkMacSystemFont, "Segoe UI", system-ui, Roboto, Arial, sans-serif;
  color: var(--fg); }
svg { width: 56px; height: 56px; animation: pulse 1.4s ease-in-out infinite; }
@keyframes pulse { 50%% { opacity: .55; transform: scale(.94); } }
.name { font-weight: 600; }
a { color: var(--accent); font-size: 13px; visibility: hidden; animation: show 0s 4s forwards; }
@keyframes show { to { visibility: visible; } }
@media (prefers-reduced-motion: reduce) { svg { animation: none; } }
</style></head>
<body>
<svg viewBox="0 0 32 32" aria-hidden="true"><rect width="32" height="32" rx="8" fill="#1f2937"/><g fill="none"
 stroke-width="2.4" stroke-linecap="round"><path d="M10 10v12" stroke="#f472b6"/><path d="M22 13c0 5-6 6-11 9"
 stroke="#34d399"/></g><circle cx="10" cy="8" r="3" fill="#f472b6"/><circle cx="10" cy="24" r="3"
 fill="#f472b6"/><circle cx="22" cy="11" r="3" fill="#34d399"/></svg>
<div>Opening <span class="name">%(name)s</span>&hellip;</div>
<a href="%(url)s">Not opening? Click here</a>
<script>location.replace(%(url_js)s);</script>
</body></html>
"""


def write_launch_file(url: str, name: str = "gitgraph") -> str:
    """Write a private (0600) page that forwards the browser to ``url``.

    Browsers are started with this file's path instead of the URL, so the
    one-time launch code never appears on a command line that other local
    users can read with ``ps``. ``name`` (the repository) is shown while the
    page forwards. Returns the file path.
    """
    folder = os.path.join(cache_dir(), "launch")
    os.makedirs(folder, mode=0o700, exist_ok=True)
    _sweep_old_launch_files(folder)
    path = os.path.join(folder, "open-%s.html" % secrets.token_hex(8))
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    # in a <script>: JSON, with "<", ">" and "&" escaped so it cannot end the element
    url_js = json.dumps(url).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    page = _LAUNCH_PAGE % {
        "url": html.escape(url, quote=True),
        "url_js": url_js,
        "name": html.escape(name),
        "title": html.escape(name + " - gitgraph" if name != "gitgraph" else "gitgraph"),
    }
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(page)
    return path


def _is_snap(exe: str) -> bool:
    real = os.path.realpath(exe)
    if "/snap/" in real:
        return True
    try:  # e.g. /usr/bin/chromium-browser is a small wrapper script around the snap
        if os.path.getsize(real) < 16384:
            with open(real, "rb") as fh:
                return b"snap" in fh.read()
    except OSError:
        pass
    return False


def can_use_launch_file(mode: str) -> bool:
    """Whether the private launch file can be used: only for a Chromium app
    window (tabs go through the system opener), and not with snap-packaged
    browsers, which cannot read hidden folders in the home directory."""
    if mode != "app":
        return False
    exe = find_chromium()
    if not exe:
        return False
    return not (sys.platform.startswith("linux") and _is_snap(exe))


def _sweep_old_launch_files(folder: str, max_age_s: float = 3600.0) -> None:
    """Remove launch files left behind by servers that were killed."""
    now = time.time()
    try:
        names = os.listdir(folder)
    except OSError:
        return
    for name in names:
        if name.startswith("open-") and name.endswith(".html"):
            path = os.path.join(folder, name)
            try:
                if now - os.path.getmtime(path) > max_age_s:
                    os.remove(path)
            except OSError:
                pass


def file_url(path: str) -> str:
    return pathlib.Path(path).resolve().as_uri()


def app_window_argv(exe: str, url: str) -> List[str]:
    profile = os.path.join(cache_dir(), "browser-profile")
    # The window opens maximized (macOS ignores --start-maximized: there the size is
    # given, and the shell page enlarges the window to the screen).
    size = ["--window-size=1440,900"] if sys.platform == "darwin" else ["--start-maximized"]
    return [
        exe,
        "--app=" + url,
        "--user-data-dir=" + profile,
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-sync",
        "--disable-extensions",
        "--disable-background-networking",
        "--disable-component-update",
        "--disable-default-apps",
        "--disable-features=Translate,MediaRouter",
    ] + size


# ---------------------------------------------------------------- preferences
# graphW: the graph column width the user dragged (None: automatic)
_PREF_VALUES = {"theme": ("light", "dark", None), "diffMode": ("inline", "split"),
                "graphW": (None,) + tuple(range(40, 4001))}


def _pref_ok(key: object, value: object) -> bool:
    # bool is an int: True must not pass as a width
    return key in _PREF_VALUES and not isinstance(value, bool) and value in _PREF_VALUES[key]  # type: ignore[index]


def load_prefs() -> Dict[str, object]:
    """Settings shared by every gitgraph window and tab (theme, diff layout)."""
    try:
        with open(os.path.join(cache_dir(), "prefs.json"), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: v for k, v in data.items() if _pref_ok(k, v)}


def save_prefs(update: Dict[str, object]) -> Dict[str, object]:
    """Merge ``update`` into the saved settings (atomically: several servers may write)."""
    prefs = load_prefs()
    for k, v in update.items():
        if not _pref_ok(k, v):
            raise ValueError("bad preference: %s" % k)
        prefs[k] = v
    folder = cache_dir()
    os.makedirs(folder, exist_ok=True)
    tmp = os.path.join(folder, "prefs.%s.tmp" % secrets.token_hex(4))
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(prefs, fh)
    os.replace(tmp, os.path.join(folder, "prefs.json"))
    return prefs


# ---------------------------------------------------------------- shared window
def window_dir() -> str:
    return os.path.join(cache_dir(), "window")


def write_window_file(port: int, secret: str, version: str) -> str:
    """Announce that this server's page lives in an app window that accepts more tabs (0600)."""
    folder = window_dir()
    os.makedirs(folder, mode=0o700, exist_ok=True)
    path = os.path.join(folder, "%d-%d.json" % (os.getpid(), port))
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump({"pid": os.getpid(), "port": port, "secret": secret, "version": version}, fh)
    return path


def window_entries() -> List[Tuple[str, Dict[str, object]]]:
    """Window files of other gitgraph processes, newest first."""
    folder = window_dir()
    try:
        names = os.listdir(folder)
    except OSError:
        return []
    out = []
    for name in names:
        path = os.path.join(folder, name)
        if not name.endswith(".json") or name.startswith("%d-" % os.getpid()):
            continue
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
            out.append((os.path.getmtime(path), path, data))
        except (OSError, ValueError):
            continue
    out.sort(key=lambda e: -e[0])
    return [(p, d) for _, p, d in out if isinstance(d, dict)]


def _fallback_if_it_fails(proc: "subprocess.Popen[bytes]", url: str,
                          on_fallback: Optional[Callable[[], Optional[str]]] = None, wait_s: float = 3.0) -> None:
    """If the browser dies with an error right away, open a normal tab instead.

    ``on_fallback`` may return a different URL to open (e.g. a fresh launch link).
    """
    try:
        rc = proc.wait(wait_s)
    except subprocess.TimeoutExpired:
        return  # still running: the window is up
    if rc != 0:  # 0 = handed over to an already running instance
        if on_fallback is not None:
            url = on_fallback() or url
        if not webbrowser.open(url):
            sys.stderr.write("gitgraph: the browser failed to start; open %s yourself\n" % url)


def _child_env() -> Dict[str, str]:
    from .gitdata import child_env
    return child_env()


def open_ui(url: str, mode: str = "app", on_fallback: Optional[Callable[[], Optional[str]]] = None,
            app_url: Optional[str] = None) -> Tuple[str, str]:
    """Open ``url``; ``mode`` is ``app`` or ``tab``.

    Returns ``(kind, label)``: kind is ``app``, ``tab`` or ``none``. If the app
    window fails to start, a tab is opened later and ``on_fallback`` is called.
    ``app_url`` (e.g. the private launch file) is used only for the Chromium app
    window; tabs always get ``url``, because handing a file:// URL to the
    system opener may start whatever program owns ``.html`` files.
    """
    if mode == "app":
        exe = find_chromium()
        if exe:
            kwargs = {}
            if os.name == "nt":
                kwargs["creationflags"] = 0x00000008 | 0x00000200  # DETACHED_PROCESS | NEW_PROCESS_GROUP
            else:
                kwargs["start_new_session"] = True
            try:
                proc = subprocess.Popen(
                    app_window_argv(exe, app_url or url),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    env=_child_env(),
                    **kwargs,
                )
            except OSError:
                proc = None
            if proc is not None:
                threading.Thread(target=_fallback_if_it_fails, args=(proc, url, on_fallback), daemon=True).start()
                return "app", "app window (%s)" % os.path.basename(exe)
    if webbrowser.open(url):
        return "tab", "browser tab"
    return "none", "no browser found - open the URL yourself"


def join_mac(secret: str, label: str, *parts: str) -> str:
    """HMAC for the window-join handshake; the label keeps each step's MACs apart."""
    msg = "\n".join((label,) + parts).encode("utf-8", "replace")
    return hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()
