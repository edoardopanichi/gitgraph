"""Open the UI: a chromeless app window when a Chromium browser exists, else a tab."""

from __future__ import annotations

import html
import os
import pathlib
import secrets
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from typing import Callable, List, Optional, Tuple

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
        return override if os.path.exists(override) else shutil.which(override)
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


def write_launch_file(url: str) -> str:
    """Write a private (0600) page that forwards the browser to ``url``.

    Browsers are started with this file's path instead of the URL, so the
    one-time launch code never appears on a command line that other local
    users can read with ``ps``. Returns the file path.
    """
    folder = os.path.join(cache_dir(), "launch")
    os.makedirs(folder, mode=0o700, exist_ok=True)
    _sweep_old_launch_files(folder)
    path = os.path.join(folder, "open-%s.html" % secrets.token_hex(8))
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    safe = html.escape(url, quote=True)
    page = (
        '<!doctype html><meta charset="utf-8"><title>gitgraph</title>'
        '<meta http-equiv="refresh" content="0;url=%s"><a href="%s">Open gitgraph</a>' % (safe, safe)
    )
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
    return [
        exe,
        "--app=" + url,
        "--user-data-dir=" + profile,
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-sync",
        "--disable-features=Translate,MediaRouter",
        "--window-size=1440,900",
    ]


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
        webbrowser.open(url)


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
