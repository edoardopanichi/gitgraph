"""The app window's browser: kept warm between launches, and brought to the front.

@file appwindow.py
@author Claude Code - Opus 5.5 - medium
@date 2026/12/17
@brief Keep gitgraph's browser running without windows for a while; raise its window.

A cold Chromium start is most of a gitgraph launch (about 0.7 s of 1.1 s). On
Windows and Linux the browser quits with its last window, so the next launch
pays for it again. To avoid that, the app browser is started with
``--keep-alive-for-test``, which keeps it running without windows when the user
closes the last one (asking a running browser to stay up with a second
``--no-startup-window`` start does not survive a window closed by the user on
Windows, and ``--disable-extensions`` would undo it), and a small "reaper" process quits it once no gitgraph has been running
for ``GITGRAPH_KEEP_BROWSER`` minutes (default 20; 0 turns this off). On macOS
Chromium already stays running without windows, as Mac apps do, so nothing is
needed there.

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
    # cwd: a long-lived process must not hold on to the folder gitgraph was started in
    # (usually the repository: Windows could not delete or rename it meanwhile)
    if os.name == "nt":
        return {"creationflags": 0x08000000 | 0x00000200,  # CREATE_NO_WINDOW | NEW_PROCESS_GROUP
                "cwd": neutral_cwd()}
    return {"start_new_session": True, "cwd": neutral_cwd()}


def neutral_cwd() -> str:
    """A working folder for processes that outlive gitgraph: the cache folder."""
    folder = cache_dir()
    try:
        os.makedirs(folder, exist_ok=True)
    except OSError:
        return os.path.expanduser("~")
    return folder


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


def process_started(pid: int) -> Optional[float]:
    """When process ``pid`` started (seconds; comparable with time.time()), or None if
    unknown. Tells a live process from a later one that got the same number."""
    try:
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.OpenProcess.restype = wintypes.HANDLE
            handle = kernel32.OpenProcess(0x1000, False, pid)
            if not handle:
                return None
            try:
                times = [wintypes.FILETIME() for _ in range(4)]
                if not kernel32.GetProcessTimes(handle, *[ctypes.byref(t) for t in times]):
                    return None
                ticks = (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
                return ticks / 1e7 - 11644473600.0  # FILETIME epoch is 1601
            finally:
                kernel32.CloseHandle(handle)
        if os.path.isdir("/proc"):
            with open("/proc/%d/stat" % pid, "rb") as fh:
                fields = fh.read().rsplit(b")", 1)[1].split()
            with open("/proc/stat", "rb") as fh:
                boot = next(float(line.split()[1]) for line in fh if line.startswith(b"btime"))
            return boot + int(fields[19]) / os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, IndexError, StopIteration, AttributeError):
        return None
    return None


def is_main_browser(command: str, flag: str) -> bool:
    """Whether ``command`` (arguments joined by spaces) is a browser main process with ``flag``.

    Joined, because Chromium on Linux rewrites its /proc cmdline as one space-separated
    string; the flag must still be a whole argument (not the start of a longer path).
    """
    text = " " + command.strip() + " "
    return (" " + flag + " ") in text and " --type=" not in text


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
                    raw = fh.read()
            except OSError:
                continue
            if is_main_browser(raw.replace(b"\0", b" ").decode("utf-8", "replace"), flag):
                out.append(int(name))
        return out
    try:
        res = subprocess.run(["ps", "-ax", "-o", "pid=,command="], stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return []
    for line in res.stdout.decode("utf-8", "replace").splitlines():
        pid, _, cmd = line.strip().partition(" ")
        if pid.isdigit() and is_main_browser(cmd, flag):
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


def singleton_folder(profile: str) -> Optional[str]:
    """The temporary folder the profile's SingletonSocket links to (Linux, macOS), if any."""
    try:
        target = os.readlink(os.path.join(profile, "SingletonSocket"))
    except (OSError, AttributeError, NotImplementedError):
        return None
    return os.path.dirname(os.path.join(profile, target))


def remove_singleton_folder(folder: str, pids: List[int], sleep=time.sleep, wait_s: float = 10.0) -> bool:
    """Remove the browser's temporary singleton folder once ``pids`` have exited.

    Chromium leaves it behind when it is ended with SIGTERM. Only a folder that holds
    nothing but Chromium's Singleton* entries is removed.
    """
    import shutil

    waited = 0.0
    while any(pid_alive(pid) for pid in pids):
        if waited >= wait_s:
            return False
        sleep(0.25)
        waited += 0.25
    try:
        names = os.listdir(folder)
    except OSError:
        return False
    if not names or not all(n.startswith("Singleton") for n in names):
        return False
    shutil.rmtree(folder, ignore_errors=True)
    return not os.path.exists(folder)


# ---------------------------------------------------------------- leases
def _lease_dir() -> str:
    return os.path.join(cache_dir(), "leases")


def take_lease() -> Optional[str]:
    """Mark this process as using the app browser (removed by :func:`drop_lease`).
    The file holds the process's start time, so a later process with the same
    number (Windows reuses them quickly) is not mistaken for it."""
    folder = _lease_dir()
    path = os.path.join(folder, str(os.getpid()))
    started = process_started(os.getpid())
    try:
        os.makedirs(folder, exist_ok=True)
        with open(path, "w", encoding="ascii") as fh:
            fh.write("%.3f" % started if started is not None else "")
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
    """gitgraph processes using the app browser now (stale lease files are removed).
    A folder that cannot be read counts as busy: never quit a browser in doubt."""
    folder = _lease_dir()
    try:
        names = os.listdir(folder)
    except FileNotFoundError:
        return 0
    except OSError:
        return 1
    live = 0
    for name in names:
        path = os.path.join(folder, name)
        if name.isdigit() and _lease_live(int(name), path):
            live += 1
        else:
            drop_lease(path)
    return live


def _lease_live(pid: int, path: str) -> bool:
    if not pid_alive(pid):
        return False
    try:
        with open(path, encoding="ascii") as fh:
            recorded = fh.read().strip()
    except OSError:
        return True  # being written right now
    started = process_started(pid)
    if not recorded or started is None:
        return True
    try:
        return abs(float(recorded) - started) < 2.0
    except ValueError:
        return True


# ---------------------------------------------------------------- warm browser
def _reaper_file() -> str:
    return os.path.join(cache_dir(), "reaper.pid")


def _reaper_running() -> bool:
    try:
        with open(_reaper_file(), encoding="ascii") as fh:
            return pid_alive(int(fh.read().strip() or "0"))
    except (OSError, ValueError):
        return False


KEEP_ALIVE_FLAG = "--keep-alive-for-test"


def browser_flags() -> List[str]:
    """Extra flags for starting the app browser: stay up after the last window."""
    return [KEEP_ALIVE_FLAG] if keep_s() else []


def keep_browser_warm() -> bool:
    """Start the reaper that quits the warm browser later, unless one runs already."""
    seconds = keep_s()
    if not seconds or _reaper_running():
        return False
    try:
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
                pids = browser_pids(profile)  # slow on Windows: a gitgraph may start meanwhile
                leftover = singleton_folder(profile)
                for pid in pids:
                    if live_leases():
                        idle_since = None
                        break
                    if has_windows(pid):
                        continue  # e.g. an older gitgraph's window: never close what is on screen
                    _quit_browser(pid)
                else:
                    if pids and leftover:
                        remove_singleton_folder(leftover, pids, sleep=sleep)
                    return
    finally:
        try:
            with open(path, encoding="ascii") as fh:
                mine = fh.read().strip() == me
            if mine:
                os.remove(path)
        except OSError:
            pass


def has_windows(pid: int) -> bool:
    """Whether ``pid`` shows a window (Windows only; elsewhere: unknown, so False)."""
    if os.name != "nt":
        return False
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    found = []
    proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def visit(hwnd, _lparam):
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid and user32.IsWindowVisible(hwnd):
            found.append(hwnd)
            return False
        return True

    user32.EnumWindows(proc_type(visit), 0)
    return bool(found)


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

    # Refused: the user has moved on to another program meanwhile. Don't take the
    # keyboard away from it; flash the taskbar button instead.
    class FLASHWINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.UINT), ("hwnd", wintypes.HWND), ("dwFlags", wintypes.DWORD),
                    ("uCount", wintypes.UINT), ("dwTimeout", wintypes.DWORD)]

    info = FLASHWINFO(ctypes.sizeof(FLASHWINFO), target, 0x3 | 0xC, 0, 0)  # FLASHW_ALL | FLASHW_TIMERNOFG
    user32.FlashWindowEx(ctypes.byref(info))
    return False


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


# ------------------------------------------------------------- direct hand-over
# Starting the browser executable only to have it pass its command line to the browser
# that already runs with the same profile costs about 0.5 s on Windows (chrome.exe and
# chrome.dll load first). Chromium's own hand-over is a single message to the running
# browser: a WM_COPYDATA message to its "Chrome_MessageWindow" on Windows, a line on its
# profile's SingletonSocket on Linux and macOS. gitgraph sends that message itself. It is not a
# public interface, so open_ui still starts the executable when the window does not
# connect soon after.

def hand_over(argv: List[str], profile: str, cwd: str) -> bool:
    """Ask the browser already running with ``profile`` to act on ``argv``.

    ``argv`` is the full command line, executable first. True when a running browser
    accepted the message; False when none runs (or anything fails): start ``argv`` then.
    """
    try:
        if os.name == "nt":
            return _hand_over_windows(argv, profile, cwd)
        if sys.platform.startswith("linux") or sys.platform == "darwin":
            return _hand_over_posix(argv, profile, cwd)
    except (OSError, ValueError, AttributeError):
        pass
    return False


def _hand_over_windows(argv: List[str], profile: str, cwd: str) -> bool:
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.FindWindowExW.restype = wintypes.HWND
    user32.FindWindowExW.argtypes = [wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR]
    user32.SendMessageTimeoutW.restype = ctypes.c_ssize_t
    user32.SendMessageTimeoutW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, ctypes.c_void_p,
                                          wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)]
    message_only = wintypes.HWND(-3)  # HWND_MESSAGE
    # the window's title is the browser's profile folder
    hwnd = user32.FindWindowExW(message_only, None, "Chrome_MessageWindow", os.path.normpath(os.path.abspath(profile)))
    if not hwnd:
        return False
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if pid.value:
        user32.AllowSetForegroundWindow(pid.value)  # the new window may take the focus, as from chrome.exe

    class CopyData(ctypes.Structure):
        _fields_ = [("dwData", ctypes.c_size_t), ("cbData", wintypes.DWORD), ("lpData", ctypes.c_void_p)]

    text = "START\0" + cwd + "\0" + subprocess.list2cmdline(argv) + "\0"
    buf = ctypes.create_unicode_buffer(text, len(text))
    data = CopyData(os.getpid(), ctypes.sizeof(buf), ctypes.cast(buf, ctypes.c_void_p))
    result = ctypes.c_size_t(0)
    sent = user32.SendMessageTimeoutW(hwnd, 0x004A, 0, ctypes.byref(data),  # WM_COPYDATA
                                      0x0002, 5000, ctypes.byref(result))  # SMTO_ABORTIFHUNG, 5 s
    return bool(sent) and result.value == 1


def _hand_over_posix(argv: List[str], profile: str, cwd: str) -> bool:
    import socket

    path = os.path.join(profile, "SingletonSocket")
    if not os.path.exists(path):  # follows the link to the socket: gone when the browser is
        return False
    # Chromium links the profile's entry to a socket in a short temporary folder: connect
    # there, since the profile path may be longer than a socket address allows (104 bytes
    # on macOS)
    if os.path.islink(path):
        path = os.path.join(os.path.dirname(path), os.readlink(path))
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(5.0)
        sock.connect(path)
        sock.sendall(b"\0".join([b"START", os.fsencode(cwd)] + [os.fsencode(a) for a in argv]))
        # From here on the browser may already have opened the window: starting it again
        # would add a second one, so only a clear refusal counts as failure (open_ui still
        # starts the browser if no page connects).
        reply = b""
        try:
            sock.shutdown(socket.SHUT_WR)  # the browser may have answered and closed already
        except OSError:
            pass
        try:
            while len(reply) < 16:
                part = sock.recv(16)
                if not part:
                    break
                reply += part
        except OSError:
            pass
    return not reply or reply.startswith(b"ACK")
