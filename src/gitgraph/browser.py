"""Open the UI in the user's default browser: a chromeless app window when that
browser is Chromium-based, else a tab."""

from __future__ import annotations

import hashlib
import hmac
import functools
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
from typing import Callable, Dict, List, NamedTuple, Optional, Tuple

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
    r"Vivaldi\Application\vivaldi.exe",
)
# macOS bundle id of the default browser -> app in _MAC_APPS
_MAC_BUNDLES = {
    "com.google.chrome": "Google Chrome",
    "org.chromium.chromium": "Chromium",
    "com.microsoft.edgemac": "Microsoft Edge",
    "com.brave.browser": "Brave Browser",
    "com.vivaldi.vivaldi": "Vivaldi",
    "com.google.chrome.canary": "Google Chrome Canary",
}
# Linux desktop id of the default browser (without .desktop) -> binaries to look for
_LINUX_DESKTOPS = {
    "google-chrome": ("google-chrome", "google-chrome-stable"),
    "google-chrome-stable": ("google-chrome-stable", "google-chrome"),
    "com.google.Chrome": ("google-chrome-stable", "google-chrome"),  # alias the .deb also installs
    "chromium": ("chromium", "chromium-browser"),
    "chromium-browser": ("chromium-browser", "chromium"),
    "chromium_chromium": ("chromium", "chromium-browser"),  # snap
    "microsoft-edge": ("microsoft-edge", "microsoft-edge-stable"),
    "microsoft-edge-stable": ("microsoft-edge-stable", "microsoft-edge"),
    "brave-browser": ("brave-browser",),
    "vivaldi-stable": ("vivaldi", "vivaldi-stable"),
}
# Windows: executables that accept --app
_WIN_CHROMIUM_EXES = ("chrome.exe", "msedge.exe", "brave.exe", "vivaldi.exe")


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


class DefaultBrowser(NamedTuple):
    name: str  # for messages, e.g. "Safari" or "com.apple.safari"
    chromium: Optional[str]  # its executable when it can open an app window, else None


@functools.lru_cache(maxsize=1)  # asked twice per launch; cannot change meanwhile
def default_browser() -> Optional[DefaultBrowser]:
    """The system's default web browser, or None when it cannot be told."""
    try:
        if sys.platform == "darwin":
            return _mac_default()
        if os.name == "nt":
            return _windows_default()
        return _linux_default()
    except Exception:  # an unexpected settings format must never stop the launch
        return None


def _mac_app_path(app: str) -> Optional[str]:
    for root in ("/Applications", os.path.expanduser("~/Applications")):
        path = os.path.join(root, app + ".app", "Contents", "MacOS", app)
        if os.path.exists(path):
            return path
    return None


def _mac_default() -> Optional[DefaultBrowser]:
    import plistlib

    plist = os.path.expanduser(
        "~/Library/Preferences/com.apple.LaunchServices/com.apple.launchservices.secure.plist")
    bundle = "com.apple.safari"  # what macOS uses when no other browser was chosen
    try:
        with open(plist, "rb") as fh:
            handlers = plistlib.load(fh).get("LSHandlers", [])
    except FileNotFoundError:
        handlers = []
    for scheme in ("https", "http"):
        found = [h.get("LSHandlerRoleAll") for h in handlers if h.get("LSHandlerURLScheme") == scheme]
        if found and found[0]:
            bundle = str(found[0]).lower()
            break
    if bundle == "com.apple.safari":
        return DefaultBrowser("Safari", None)
    app = _MAC_BUNDLES.get(bundle)
    return DefaultBrowser(app or bundle, _mac_app_path(app) if app else None)


def _windows_default() -> Optional[DefaultBrowser]:
    import shlex
    import winreg  # type: ignore[import-not-found]

    prog_id = None
    for scheme in ("https", "http"):
        key = r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\%s\UserChoice" % scheme
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
                prog_id = winreg.QueryValueEx(k, "ProgId")[0]
                break
        except OSError:
            continue
    if not prog_id:
        return None
    try:
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, prog_id + r"\shell\open\command") as k:
            command = winreg.QueryValueEx(k, "")[0]
    except OSError:
        return DefaultBrowser(prog_id, None)
    parts = shlex.split(command, posix=False)
    exe = parts[0].strip('"') if parts else ""
    if os.path.basename(exe).lower() in _WIN_CHROMIUM_EXES and os.path.exists(exe):
        return DefaultBrowser(os.path.basename(exe), exe)
    return DefaultBrowser(os.path.basename(exe) or prog_id, None)


def _linux_default() -> Optional[DefaultBrowser]:
    try:
        out = subprocess.run(
            ["xdg-settings", "get", "default-web-browser"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=3, check=False,
        ).stdout.decode("utf-8", "replace").strip()
    except (OSError, subprocess.SubprocessError):
        return None
    if not out.endswith(".desktop"):
        return None
    desktop = out[: -len(".desktop")]
    for name in _LINUX_DESKTOPS.get(desktop, ()):
        path = shutil.which(name)
        if path:
            return DefaultBrowser(desktop, path)
    return DefaultBrowser(desktop, None)


def find_app_browser() -> Optional[str]:
    """Browser for the app window, or None for a tab in the default browser.

    ``$GITGRAPH_BROWSER`` wins, and a Chromium-based default browser is used
    rather than another installed Chromium. When the default is another browser
    (Safari, Firefox, ...): on macOS it gets a tab, because there an app window
    shows the browser's Dock icon anyway and starts a second, slower browser
    instance; on Windows and Linux an installed Chromium still opens the app
    window, which gets gitgraph's own taskbar icon.
    """
    if os.environ.get("GITGRAPH_BROWSER"):
        return find_chromium()
    default = default_browser()
    if default is not None and default.chromium:
        return default.chromium
    if default is not None and sys.platform == "darwin" and default.name not in _MAC_BUNDLES.values():
        return None  # Safari or another non-Chromium default: a tab in it
    return find_chromium()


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
    exe = find_app_browser()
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
    from .appwindow import browser_flags  # late: appwindow imports this module

    keep = browser_flags()
    # --disable-extensions only saves a little start-up time, and it stops the browser
    # from staying up without windows: not with the warm browser
    extensions = [] if keep else ["--disable-extensions"]
    # Linux (seen on GNOME): the first frames wait for vsync, and the window stays blank
    # for ~3 s after it opens
    vsync = ["--disable-gpu-vsync"] if sys.platform.startswith("linux") else []
    return [
        exe,
        "--app=" + url,
        "--user-data-dir=" + profile,
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-sync",
    ] + extensions + [
        "--disable-background-networking",
        "--disable-component-update",
        "--disable-default-apps",
        "--disable-features=Translate,MediaRouter",
    ] + size + vsync + keep


# ---------------------------------------------------------------- preferences
# graphW: the graph column width the user dragged (None: automatic); detailsW, changesW:
# the widths of the commit and changes panels; syncMode: what the Fetch button does
_PANEL_WIDTHS = (None,) + tuple(range(240, 4001))
_PREF_VALUES = {"theme": ("light", "dark", None), "diffMode": ("inline", "split"),
                "graphW": (None,) + tuple(range(40, 4001)), "detailsW": _PANEL_WIDTHS,
                "changesW": _PANEL_WIDTHS, "syncMode": ("fetch", "pull")}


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


# how long a page handed straight to the running browser may take to connect
HAND_OVER_WAIT_S = 10.0


def _start_app(argv: List[str], url: str, on_fallback: Optional[Callable[[], Optional[str]]]) -> bool:
    """Start the app browser with ``argv``; a tab opens later if it fails at once."""
    kwargs: Dict[str, object] = {}
    if os.name == "nt":
        kwargs["creationflags"] = 0x00000008 | 0x00000200  # DETACHED_PROCESS | NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    try:
        # the browser may outlive gitgraph (kept warm): not in the repository's folder
        os.makedirs(cache_dir(), exist_ok=True)
        kwargs["cwd"] = cache_dir()
    except OSError:
        pass
    try:
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, env=_child_env(), **kwargs)  # type: ignore[call-overload]
    except OSError:
        return False
    threading.Thread(target=_fallback_if_it_fails, args=(proc, url, on_fallback), daemon=True).start()
    return True


def _start_unless_connected(argv: List[str], url: str, on_fallback: Optional[Callable[[], Optional[str]]],
                            connected: Callable[[], bool]) -> None:
    """After a direct hand-over: start the browser the usual way if no page connects."""
    deadline = time.monotonic() + HAND_OVER_WAIT_S
    while time.monotonic() < deadline:
        if connected():
            return
        time.sleep(0.1)
    if not _start_app(argv, url, on_fallback):
        url = (on_fallback() if on_fallback is not None else None) or url
        webbrowser.open(url)


def open_ui(url: str, mode: str = "app", on_fallback: Optional[Callable[[], Optional[str]]] = None,
            app_url: Optional[str] = None, connected: Optional[Callable[[], bool]] = None) -> Tuple[str, str]:
    """Open ``url``; ``mode`` is ``app`` or ``tab``.

    Returns ``(kind, label)``: kind is ``app``, ``tab`` or ``none``. If the app
    window fails to start, a tab is opened later and ``on_fallback`` is called.
    ``app_url`` (e.g. the private launch file) is used only for the Chromium app
    window; tabs always get ``url``, because handing a file:// URL to the
    system opener may start whatever program owns ``.html`` files.
    ``connected`` tells whether the page has connected: given, the window may be
    handed straight to an app browser that already runs (appwindow.hand_over), and
    the browser is started anyway if the page does not connect in time.
    """
    if mode == "app":
        exe = find_app_browser()
        if exe:
            argv = app_window_argv(exe, app_url or url)
            label = "app window (%s)" % os.path.basename(exe)
            if connected is not None:
                from . import appwindow

                if appwindow.hand_over(argv, appwindow.profile_dir(), appwindow.neutral_cwd()):
                    threading.Thread(target=_start_unless_connected, args=(argv, url, on_fallback, connected),
                                     daemon=True).start()
                    return "app", label
            if _start_app(argv, url, on_fallback):
                return "app", label
    if webbrowser.open(url):
        return "tab", "browser tab"
    return "none", "no browser found - open the URL yourself"


def join_mac(secret: str, label: str, *parts: str) -> str:
    """HMAC for the window-join handshake; the label keeps each step's MACs apart."""
    msg = "\n".join((label,) + parts).encode("utf-8", "replace")
    return hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()
