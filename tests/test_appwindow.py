"""
@file test_appwindow.py
@author Claude Code - Opus 5.5 - medium
@date 2026/12/17
@brief Tests for the warm app browser (leases, reaper) and its settings.
"""

import os
import subprocess
import sys

import pytest

from gitgraph import appwindow


def test_keep_setting(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("GITGRAPH_KEEP_BROWSER", "5")
    assert appwindow.keep_s() == 300
    monkeypatch.setenv("GITGRAPH_KEEP_BROWSER", "0")
    assert appwindow.keep_s() == 0
    monkeypatch.setenv("GITGRAPH_KEEP_BROWSER", "nonsense")
    assert appwindow.keep_s() == 20 * 60
    monkeypatch.setenv("GITGRAPH_KEEP_BROWSER", "-3")
    assert appwindow.keep_s() == 0
    monkeypatch.delenv("GITGRAPH_KEEP_BROWSER")
    assert appwindow.keep_s() == 20 * 60
    monkeypatch.setattr(sys, "platform", "darwin")  # Chromium stays up by itself there
    assert appwindow.keep_s() == 0


def test_pid_alive():
    assert appwindow.pid_alive(os.getpid())
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    assert not appwindow.pid_alive(proc.pid)
    assert not appwindow.pid_alive(0)


def test_leases_count_live_processes_only(tmp_path, monkeypatch):
    monkeypatch.setenv("GITGRAPH_CACHE_DIR", str(tmp_path))
    assert appwindow.live_leases() == 0
    lease = appwindow.take_lease()
    assert lease and appwindow.live_leases() == 1
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    stale = os.path.join(str(tmp_path), "leases", str(proc.pid))
    with open(stale, "w") as fh:
        fh.write("x")
    assert appwindow.live_leases() == 1 and not os.path.exists(stale)  # a dead one is swept
    appwindow.drop_lease(lease)
    assert appwindow.live_leases() == 0


class FakeTime:
    def __init__(self):
        self.now = 0.0

    def sleep(self, s):
        self.now += s

    def clock(self):
        return self.now


def test_reaper_quits_the_browser_after_the_idle_time(tmp_path, monkeypatch):
    monkeypatch.setenv("GITGRAPH_CACHE_DIR", str(tmp_path))
    quit_pids = []
    monkeypatch.setattr(appwindow, "browser_pids", lambda profile: [4242] if profile == "P" else [])
    monkeypatch.setattr(appwindow, "_quit_browser", quit_pids.append)
    monkeypatch.setattr(appwindow, "has_windows", lambda pid: False)
    leases = iter([1, 1, 0, 0, 0, 0, 0, 0])
    monkeypatch.setattr(appwindow, "live_leases", lambda: next(leases))
    t = FakeTime()
    appwindow.reap("P", 30, check_every_s=15, sleep=t.sleep, clock=t.clock)
    assert quit_pids == [4242]
    assert t.now >= 30 + 2 * 15  # counted from when the last gitgraph ended
    assert not os.path.exists(os.path.join(str(tmp_path), "reaper.pid"))


def test_reaper_waits_while_gitgraph_runs_and_yields_to_a_newer_one(tmp_path, monkeypatch):
    monkeypatch.setenv("GITGRAPH_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(appwindow, "_quit_browser", lambda pid: pytest.fail("must not quit"))
    monkeypatch.setattr(appwindow, "browser_pids", lambda profile: [1])
    pidfile = os.path.join(str(tmp_path), "reaper.pid")
    t = FakeTime()
    calls = []

    def leases():
        calls.append(1)
        if len(calls) == 5:  # meanwhile another reaper started
            with open(pidfile, "w") as fh:
                fh.write("999999")
        return 1 if len(calls) < 4 else 0

    monkeypatch.setattr(appwindow, "live_leases", leases)
    appwindow.reap("P", 10_000, check_every_s=15, sleep=t.sleep, clock=t.clock)
    with open(pidfile) as fh:
        assert fh.read() == "999999"  # the newer reaper's file is left alone


def test_reaper_checks_again_right_before_quitting(tmp_path, monkeypatch):
    """A gitgraph that starts while the reaper looks for the browser keeps it."""
    monkeypatch.setenv("GITGRAPH_CACHE_DIR", str(tmp_path))
    quit_pids = []
    monkeypatch.setattr(appwindow, "_quit_browser", quit_pids.append)
    monkeypatch.setattr(appwindow, "has_windows", lambda pid: pid == 2)
    found = []
    monkeypatch.setattr(appwindow, "browser_pids", lambda profile: found.append(1) or [1, 2, 3])
    # idle at first; a gitgraph starts during the first search; later idle again
    leases = iter([0, 0, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0])
    monkeypatch.setattr(appwindow, "live_leases", lambda: next(leases))
    t = FakeTime()
    appwindow.reap("P", 15, check_every_s=15, sleep=t.sleep, clock=t.clock)
    assert len(found) == 2  # the first attempt was dropped
    assert quit_pids == [1, 3]  # never the one showing a window


def test_lease_of_a_reused_process_number_is_stale(tmp_path, monkeypatch):
    monkeypatch.setenv("GITGRAPH_CACHE_DIR", str(tmp_path))
    lease = appwindow.take_lease()
    started = appwindow.process_started(os.getpid())
    if started is None:
        pytest.skip("process start times are not read on this OS")
    assert appwindow.live_leases() == 1
    with open(lease, "w") as fh:  # the number now belongs to a process started earlier
        fh.write("%.3f" % (started - 3600))
    assert appwindow.live_leases() == 0 and not os.path.exists(lease)


def test_unreadable_lease_folder_counts_as_busy(tmp_path, monkeypatch):
    monkeypatch.setenv("GITGRAPH_CACHE_DIR", str(tmp_path))
    assert appwindow.live_leases() == 0  # no folder: nothing runs
    (tmp_path / "leases").write_text("not a folder")
    assert appwindow.live_leases() == 1


def test_keep_warm_is_off_in_tests_and_when_a_reaper_runs(tmp_path, monkeypatch):
    monkeypatch.setenv("GITGRAPH_CACHE_DIR", str(tmp_path))
    started = []
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: started.append(a[0]))
    assert appwindow.keep_browser_warm() is False  # GITGRAPH_KEEP_BROWSER=0 (conftest)
    assert appwindow.browser_flags() == []
    monkeypatch.setenv("GITGRAPH_KEEP_BROWSER", "1")
    monkeypatch.setattr(sys, "platform", "linux")
    assert appwindow.browser_flags() == ["--keep-alive-for-test"]
    from gitgraph import browser
    assert "--keep-alive-for-test" in browser.app_window_argv("chrome", "http://x/")
    with open(os.path.join(str(tmp_path), "reaper.pid"), "w") as fh:
        fh.write(str(os.getpid()))  # a live reaper: no second one
    assert appwindow.keep_browser_warm() is False and not started
    os.remove(os.path.join(str(tmp_path), "reaper.pid"))
    assert appwindow.keep_browser_warm() is True
    assert started[0][0] == sys.executable and started[0][-1] == "60.0"


def test_browser_pids_finds_the_main_process(tmp_path):
    profile = str(tmp_path / "prof")
    main = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)", "--user-data-dir=" + profile])
    helper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)", "--type=renderer",
                               "--user-data-dir=" + profile])
    try:
        import time
        time.sleep(0.3)
        pids = appwindow.browser_pids(profile)
        # (a venv's python.exe on Windows is a launcher with a child of the same command line)
        assert main.pid in pids and helper.pid not in pids
    finally:
        main.kill()
        helper.kill()


def test_hand_over_needs_a_running_browser(tmp_path):
    argv = ["chromium", "--app=http://x/"]
    assert appwindow.hand_over(argv, str(tmp_path / "profile"), str(tmp_path)) is False


@pytest.mark.skipif(os.name == "nt", reason="Chromium's singleton socket is used on Linux and macOS")
def test_hand_over_speaks_the_singleton_socket(tmp_path):
    import shutil
    import socket
    import tempfile
    import threading

    # the profile path may be longer than a socket address allows (104 bytes on macOS): like
    # Chromium, the socket sits in a short folder, linked from the profile
    profile = tmp_path / ("p" * 120) / "profile"
    profile.mkdir(parents=True)
    short = tempfile.mkdtemp(dir="/tmp")
    try:
        os.symlink(os.path.join(short, "s"), str(profile / "SingletonSocket"))
        for reply, close_first, accepted in ((b"ACK", False, True), (b"ACK", True, True),
                                             (b"SHUTDOWN", False, False)):
            got = []
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
                server.bind(os.path.join(short, "s"))
                server.listen(1)

                def answer():
                    conn, _ = server.accept()
                    with conn:
                        data = b""
                        if close_first:  # Chromium answers and closes as soon as it has the message
                            data = conn.recv(4096)
                        else:
                            while True:
                                part = conn.recv(4096)
                                if not part:
                                    break
                                data += part
                        got.append(data)
                        conn.sendall(reply)

                thread = threading.Thread(target=answer)
                thread.start()
                assert appwindow.hand_over(["chromium", "--app=http://x/"], str(profile), "/work") is accepted
                thread.join(5)
            os.unlink(os.path.join(short, "s"))
            assert got == [b"START\0/work\0chromium\0--app=http://x/"]
    finally:
        shutil.rmtree(short, ignore_errors=True)


def test_main_browser_is_found_in_a_rewritten_command_line():
    flag = "--user-data-dir=/c/browser-profile"
    # Chromium on Linux rewrites /proc/<pid>/cmdline as one space-joined string
    assert appwindow.is_main_browser("/opt/chrome --app=x --user-data-dir=/c/browser-profile --no-first-run", flag)
    assert appwindow.is_main_browser("/opt/chrome --app=x --user-data-dir=/c/browser-profile", flag)
    assert not appwindow.is_main_browser("/opt/chrome --type=renderer --user-data-dir=/c/browser-profile", flag)
    assert not appwindow.is_main_browser("/opt/chrome --user-data-dir=/c/browser-profile2", flag)
    assert not appwindow.is_main_browser("/opt/chrome --user-data-dir=/c", flag)


def test_singleton_folder_is_removed_once_the_browser_is_gone(tmp_path):
    folder = tmp_path / "com.google.Chrome.abc"
    folder.mkdir()
    (folder / "SingletonSocket").write_text("")
    (folder / "SingletonCookie").write_text("")
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    assert appwindow.remove_singleton_folder(str(folder), [proc.pid], sleep=lambda s: None)
    assert not folder.exists()

    # never a folder with anything else in it, and never while the browser still runs
    other = tmp_path / "other"
    other.mkdir()
    (other / "SingletonSocket").write_text("")
    (other / "notes.txt").write_text("")
    assert not appwindow.remove_singleton_folder(str(other), [proc.pid], sleep=lambda s: None)
    assert (other / "notes.txt").exists()
    assert not appwindow.remove_singleton_folder(str(other), [os.getpid()], sleep=lambda s: None, wait_s=0.5)


@pytest.mark.skipif(os.name == "nt", reason="Chromium links the singleton socket on Linux and macOS")
def test_singleton_folder_follows_the_profile_link(tmp_path):
    profile = tmp_path / "profile"
    profile.mkdir()
    os.symlink("/tmp/com.google.Chrome.xyz/SingletonSocket", str(profile / "SingletonSocket"))
    assert appwindow.singleton_folder(str(profile)) == "/tmp/com.google.Chrome.xyz"
    assert appwindow.singleton_folder(str(tmp_path / "none")) is None
