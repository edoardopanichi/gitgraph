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
    assert appwindow.keep_browser_warm("chrome") is False  # GITGRAPH_KEEP_BROWSER=0 (conftest)
    monkeypatch.setenv("GITGRAPH_KEEP_BROWSER", "1")
    monkeypatch.setattr(sys, "platform", "linux")
    with open(os.path.join(str(tmp_path), "reaper.pid"), "w") as fh:
        fh.write(str(os.getpid()))  # a live reaper: the browser is still asked, no second reaper
    assert appwindow.keep_browser_warm("chrome") is True
    assert started == [["chrome", "--user-data-dir=" + appwindow.profile_dir(), "--no-startup-window"]]
    os.remove(os.path.join(str(tmp_path), "reaper.pid"))
    assert appwindow.keep_browser_warm("chrome") is True
    assert started[2][0] == sys.executable and started[2][-1] == "60.0"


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
