"""The app window's browser: kept warm between launches, and brought to the front.

@file appwindow.py
@author Claude Code - Opus 5.5 - medium
@date 2026/12/17
@brief Keep gitgraph's browser running without windows for a while; raise its window.

A cold Chromium start is most of a gitgraph launch (about 0.7 s of 1.1 s). On
Windows and Linux the browser quits with its last window, so the next launch
pays for it again. To avoid that, gitgraph asks the running browser to stay up
without windows (a second start with ``--no-startup-window``, which Chromium
hands to the running instance), and a small "reaper" process quits it once no
gitgraph has been running for ``GITGRAPH_KEEP_BROWSER`` minutes (default 20;
0 turns this off). On macOS Chromium already stays running without windows, as
Mac apps do, so nothing is needed there.

Every gitgraph whose page lives in the app browser holds a lease file
(``<cache>/leases/<pid>``) while it runs; the reaper only counts live leases.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from typing import List, Optional

from .browser import cache_dir

_REAPER_BOOT = ("import sys; sys.path[:] = [p for p in sys.path if p not in ('', '.')]; "
                "from gitgraph.appwindow import reap; reap(sys.argv[1], float(sys.argv[2]))")
_CHECK_EVERY_S = 15.0


def keep_s() -> float:
    """How long the browser stays warm after the last gitgraph ends (0: not at all)."""
    if sys.platform == "darwin":
        return 0.0
    try:
        minutes = float(os.environ.get("GITGRAPH_KEEP_BROWSER", "20"))
    except ValueError:
        minutes = 20.0
    return max(0.0, min(minutes, 24 * 60)) * 60.0


def profile_dir() -> str:
    return os.path.join(cache_dir(), "browser-profile")


def _detached() -> dict:
    if os.name == "nt":
        return {"creationflags": 0x08000000 | 0x00000200}  # CREATE_NO_WINDOW | NEW_PROCESS_GROUP
    return {"start_new_session": True}


# ---------------------------------------------------------------- processes
def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = wintypes.DWORD()
            ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
            return bool(ok) and code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def browser_pids(profile: str) -> List[int]:
    """Main processes of the browser running with ``profile`` (helpers have ``--type=``)."""
    flag = "--user-data-dir=" + profile
    out: List[int] = []
    if os.name == "nt":
        script = ("Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -and "
                  "$_.CommandLine.Contains($env:GG_PROFILE_FLAG) -and -not $_.CommandLine.Contains('--type=') } | "
                  "ForEach-Object { $_.ProcessId }")
        env = dict(os.environ, GG_PROFILE_FLAG=flag)
        try:
            res = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                 env=env, timeout=60, creationflags=0x08000000)
        except (OSError, subprocess.SubprocessError):
            return []
        for line in res.stdout.decode("ascii", "replace").split():
            if line.isdigit():
                out.append(int(line))
        return out
    if os.path.isdir("/proc"):
        for name in os.listdir("/proc"):
            if not name.isdigit():
                continue
            try:
                with open("/proc/%s/cmdline" % name, "rb") as fh:
                    args = fh.read().split(b"\0")
            except OSError:
                continue
            argv = [a.decode("utf-8", "replace") for a in args]
            if flag in argv and not any(a.startswith("--type=") for a in argv):
                out.append(int(name))
        return out
    try:
        res = subprocess.run(["ps", "-ax", "-o", "pid=,command="], stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return []
    for line in res.stdout.decode("utf-8", "replace").splitlines():
        pid, _, cmd = line.strip().partition(" ")
        if pid.isdigit() and flag in cmd and "--type=" not in cmd:
            out.append(int(pid))
    return out


def _quit_browser(pid: int) -> None:
    if os.name == "nt":
        # it has no windows to close: end it (the app window never restores tabs)
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=0x08000000)
    else:
        import signal
        try:
            os.kill(pid, signal.SIGTERM)  # Chromium shuts down cleanly on SIGTERM
        except OSError:
            pass


# ---------------------------------------------------------------- leases
def _lease_dir() -> str:
    return os.path.join(cache_dir(), "leases")


def take_lease() -> Optional[str]:
    """Mark this process as using the app browser (removed by :func:`drop_lease`)."""
    folder = _lease_dir()
    path = os.path.join(folder, str(os.getpid()))
    try:
        os.makedirs(folder, exist_ok=True)
        with open(path, "w", encoding="ascii") as fh:
            fh.write(str(os.getpid()))
    except OSError:
        return None
    return path


def drop_lease(path: Optional[str]) -> None:
    if path:
        try:
            os.remove(path)
        except OSError:
            pass


def live_leases() -> int:
    """gitgraph processes using the app browser now (stale lease files are removed)."""
    folder = _lease_dir()
    try:
        names = os.listdir(folder)
    except OSError:
        return 0
    live = 0
    for name in names:
        if name.isdigit() and pid_alive(int(name)):
            live += 1
        else:
            drop_lease(os.path.join(folder, name))
    return live


# ---------------------------------------------------------------- warm browser
def _reaper_file() -> str:
    return os.path.join(cache_dir(), "reaper.pid")


def _reaper_running() -> bool:
    try:
        with open(_reaper_file(), encoding="ascii") as fh:
            return pid_alive(int(fh.read().strip() or "0"))
    except (OSError, ValueError):
        return False


def keep_browser_warm(exe: str) -> bool:
    """Ask the running app browser to stay up without windows, and start the reaper
    that quits it later. Does nothing when a reaper already looks after it."""
    seconds = keep_s()
    if not seconds or _reaper_running():
        return False
    from .gitdata import child_env

    try:
        subprocess.Popen([exe, "--user-data-dir=" + profile_dir(), "--no-startup-window"],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         env=child_env(), **_detached())
        subprocess.Popen([sys.executable, "-c", _REAPER_BOOT, profile_dir(), str(seconds)],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         **_detached())
    except OSError:
        return False
    return True


def reap(profile: str, seconds: float, check_every_s: float = _CHECK_EVERY_S,
         sleep=time.sleep, clock=time.monotonic) -> None:
    """The reaper: quit the browser once no gitgraph has run for ``seconds``."""
    me = str(os.getpid())
    path = _reaper_file()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="ascii") as fh:
            fh.write(me)
    except OSError:
        return
    idle_since: Optional[float] = None
    try:
        while True:
            sleep(check_every_s)
            try:
                with open(path, encoding="ascii") as fh:
                    if fh.read().strip() != me:
                        return  # another reaper took over
            except OSError:
                return
            if live_leases():
                idle_since = None
                continue
            now = clock()
            if idle_since is None:
                idle_since = now
            if now - idle_since >= seconds:
                if not live_leases():
                    for pid in browser_pids(profile):
                        _quit_browser(pid)
                return
    finally:
        try:
            with open(path, encoding="ascii") as fh:
                mine = fh.read().strip() == me
            if mine:
                os.remove(path)
        except OSError:
            pass


# ---------------------------------------------------------------- bring to front
def raise_window(title: str, timeout_s: float = 3.0) -> bool:
    """Bring the gitgraph window showing ``title`` (or, failing that, any gitgraph
    window) to the front. Called by the gitgraph that just joined that window as a
    tab: it was started from the user's terminal, so the system lets it do that."""
    try:
        if os.name == "nt":
            return _raise_windows(title, timeout_s)
        if sys.platform == "darwin":
            return _raise_mac()
        return _raise_linux(title, timeout_s)
    except Exception:  # noqa: BLE001 - raising the window is a nicety, never an error
        return False


def _raise_windows(title: str, timeout_s: float) -> bool:
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    want = title + " · gitgraph"
    found: List[int] = []
    any_gitgraph: List[int] = []
    proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def visit(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        cls = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(hwnd, cls, 64)
        if not cls.value.startswith("Chrome_WidgetWin"):
            return True
        n = user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        if buf.value == want:
            found.append(hwnd)
        elif buf.value.endswith(" · gitgraph"):
            any_gitgraph.append(hwnd)
        return True

    callback = proc_type(visit)
    deadline = time.monotonic() + timeout_s
    while True:
        del found[:], any_gitgraph[:]
        user32.EnumWindows(callback, 0)
        if found or time.monotonic() >= deadline:
            break
        time.sleep(0.05)
    target = (found or any_gitgraph or [None])[0]
    if not target:
        return False
    if user32.IsIconic(target):
        user32.ShowWindow(target, 9)  # SW_RESTORE
    if user32.SetForegroundWindow(target):
        return True
    # Refused (the terminal that started us is no longer in front): a tapped Alt key
    # counts as user input, after which Windows lets this process hand over the foreground.
    user32.keybd_event(0x12, 0, 0, 0)
    user32.keybd_event(0x12, 0, 2, 0)  # KEYEVENTF_KEYUP
    return bool(user32.SetForegroundWindow(target))


def _raise_mac() -> bool:
    pids = browser_pids(profile_dir())
    if not pids:
        return False
    script = ("ObjC.import('AppKit');"
              "var a = $.NSRunningApplication.runningApplicationWithProcessIdentifier(%d);"
              "a.isNil() ? false : a.activateWithOptions($.NSApplicationActivateIgnoringOtherApps)" % pids[0])
    res = subprocess.run(["osascript", "-l", "JavaScript", "-e", script], stdin=subprocess.DEVNULL,
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10)
    return res.returncode == 0 and b"true" in res.stdout


def _raise_linux(title: str, timeout_s: float) -> bool:
    import shutil

    want = title + " · gitgraph"
    tool = shutil.which("wmctrl")
    if tool:
        deadline = time.monotonic() + timeout_s
        while True:
            if subprocess.run([tool, "-F", "-a", want], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=5).returncode == 0:
                return True
            if time.monotonic() >= deadline:
                break
            time.sleep(0.1)
    tool = shutil.which("xdotool")
    if tool:
        res = subprocess.run([tool, "search", "--name", " · gitgraph$", "windowactivate"], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
        return res.returncode == 0
    return False
