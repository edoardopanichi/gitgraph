import http.client
import os
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request

import pytest

from conftest import make_program
from gitgraph import __version__, browser, cli


def test_parser_defaults():
    args = cli.build_parser().parse_args([])
    assert args.path == "." and args.order == "date" and args.scope == "all"
    assert not args.detach and not args.no_open


def test_version(capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main(["--version"])
    assert exc.value.code == 0
    assert capsys.readouterr().out.strip() == "gitgraph %s" % __version__


def test_help_mentions_version(capsys):
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    assert "gitgraph %s" % __version__ in capsys.readouterr().out


def test_port_is_validated(capsys):
    for bad in ("70000", "-1", "http"):
        with pytest.raises(SystemExit) as exc:
            cli.build_parser().parse_args(["--port", bad])
        assert exc.value.code == 2
    assert cli.build_parser().parse_args(["--port", "8080"]).port == 8080


def test_fallback_can_use_a_fresh_link(monkeypatch, tmp_path):
    failing = make_program(tmp_path, "broken-browser", "import sys\nsys.exit(1)\n")
    opened = []
    monkeypatch.setenv("GITGRAPH_BROWSER", str(failing))
    monkeypatch.setattr(browser.webbrowser, "open", lambda url: opened.append(url) or True)
    browser.open_ui("http://old/", "app", on_fallback=lambda: "http://fresh/")
    deadline = time.time() + 5
    while not opened and time.time() < deadline:
        time.sleep(0.05)
    assert opened == ["http://fresh/"]


def test_not_a_repo(tmp_path, capsys):
    assert cli.main([str(tmp_path)]) == 2
    assert "gitgraph:" in capsys.readouterr().err


def test_child_argv_roundtrip(repo):
    args = cli.build_parser().parse_args([str(repo.path), "--order", "topo", "--no-tags", "-n", "50", "--tab",
                                          "--no-avatars"])
    argv = cli._child_argv(args, str(repo.path))
    assert argv[:3] == [sys.executable, "-c", cli._CHILD_BOOT]
    again = cli.build_parser().parse_args(argv[3:])
    assert again.child and again.foreground and again.order == "topo"
    assert again.no_tags and not again.no_remotes and again.max_count == 50 and again.tab
    assert again.no_avatars


def _env(**extra):
    env = dict(os.environ)
    env.update(extra)
    return env


def test_detached_launch_returns_and_child_exits(repo, tmp_path):
    """`gitgraph --detach` returns immediately; the background server stops on its own."""
    log = tmp_path / "browser.log"
    fake_browser = make_program(
        tmp_path, "fake-browser",
        "import sys\nopen(%r, 'w').write(' '.join(sys.argv[1:]))\n" % str(log),
    )
    t0 = time.monotonic()
    out = subprocess.run(
        [sys.executable, "-m", "gitgraph", str(repo.path), "--detach"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30,
        env=_env(GITGRAPH_BROWSER=str(fake_browser), GITGRAPH_STARTUP_TIMEOUT="1.5"),
    )
    assert out.returncode == 0, out.stderr
    assert time.monotonic() - t0 < 10
    url = re.search(r"http://127\.0\.0\.1:(\d+)/[\w-]+/", out.stdout.decode()).group(0)
    port = int(url.split(":")[2].split("/")[0])
    # the server is up and serving
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request("GET", url.split(str(port))[1] + "api/meta")
    assert conn.getresponse().status == 200
    conn.close()
    # the fake browser was asked to open an app window on that URL
    deadline = time.time() + 5
    while not log.exists() and time.time() < deadline:
        time.sleep(0.05)
    launched = log.read_text()
    # neither the token nor the one-time code appears on the command line:
    # the browser gets a private file that forwards to the launch link
    assert "/open/" not in launched and url not in launched
    launch_url = re.search(r"--app=(file:\S+\.html)", launched).group(1)
    launch_path = urllib.request.url2pathname(urllib.parse.urlsplit(launch_url).path)
    if os.name != "nt":  # POSIX permissions; on Windows the file lives in the user's profile
        assert os.stat(launch_path).st_mode & 0o777 == 0o600
    assert "http://127.0.0.1:%d/open/" % port in open(launch_path).read()
    # nobody connects to /api/events, so the server exits after the startup timeout
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            socket_conn = http.client.HTTPConnection("127.0.0.1", port, timeout=1)
            socket_conn.request("GET", "/")
            socket_conn.getresponse().read()
            socket_conn.close()
            time.sleep(0.2)
        except OSError:
            break
    else:
        pytest.fail("background server did not exit")
    assert not os.path.exists(launch_path)  # cleaned up on exit


def test_foreground_no_open_prints_url(repo):
    proc = subprocess.Popen(
        [sys.executable, "-m", "gitgraph", str(repo.path), "--no-open"],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    try:
        lines = [proc.stdout.readline().decode() for _ in range(2)]
        assert lines[0].startswith("gitgraph: ")
        assert re.search(r"http://127\.0\.0\.1:\d+/", lines[1])
    finally:
        proc.terminate()
        proc.wait(10)


def test_launch_file_is_private(monkeypatch, tmp_path):
    monkeypatch.setattr(browser, "cache_dir", lambda: str(tmp_path))
    path = browser.write_launch_file("http://127.0.0.1:1/open/abc?x=<b>")
    if os.name != "nt":
        assert os.stat(path).st_mode & 0o777 == 0o600
    text = open(path, encoding="utf-8").read()
    assert "http://127.0.0.1:1/open/abc?x=&lt;b&gt;" in text and "<b>" not in text
    assert browser.file_url(path).startswith("file://")


def test_launch_page_shows_the_repo_and_forwards_at_once(monkeypatch, tmp_path):
    monkeypatch.setattr(browser, "cache_dir", lambda: str(tmp_path))
    url = "http://127.0.0.1:1/open/abc"
    text = open(browser.write_launch_file(url, "<my repo>"), encoding="utf-8").read()
    assert "&lt;my repo&gt;" in text and "<my repo>" not in text
    assert 'location.replace("%s")' % url in text  # no wait for the meta refresh
    assert '<meta http-equiv="refresh" content="0;url=%s">' % url in text  # without scripts
    evil = browser.write_launch_file("http://127.0.0.1:1/open/</script><script>alert(1)//")
    assert "</script><script>" not in open(evil, encoding="utf-8").read()


def test_snap_detection(tmp_path, monkeypatch):
    wrapper = tmp_path / "chromium-browser"
    wrapper.write_text("#!/bin/sh\nexec /snap/bin/chromium \"$@\"\n")
    assert browser._is_snap(str(wrapper))
    plain = tmp_path / "chrome"
    plain.write_bytes(b"\x7fELF" + b"\0" * 20000)
    assert not browser._is_snap(str(plain))
    monkeypatch.setattr(browser.sys, "platform", "linux")
    monkeypatch.setattr(browser, "find_app_browser", lambda: str(wrapper))
    assert not browser.can_use_launch_file("app")
    assert not browser.can_use_launch_file("tab")
    monkeypatch.setattr(browser, "find_app_browser", lambda: str(plain))
    assert browser.can_use_launch_file("app")


def test_app_window_argv():
    argv = browser.app_window_argv("/bin/chrome", "http://127.0.0.1:1/t/")
    assert argv[0] == "/bin/chrome"
    assert {"--disable-extensions", "--disable-background-networking", "--disable-component-update",
            "--disable-default-apps"}.issubset(argv)
    assert "--app=http://127.0.0.1:1/t/" in argv
    assert any(a.startswith("--user-data-dir=") and "gitgraph" in a for a in argv)
    assert ("--disable-gpu-vsync" in argv) == sys.platform.startswith("linux")


def test_app_window_argv_with_the_warm_browser(monkeypatch):
    monkeypatch.setenv("GITGRAPH_KEEP_BROWSER", "20")
    monkeypatch.setattr(sys, "platform", "win32")
    argv = browser.app_window_argv("chrome", "http://127.0.0.1:1/t/")
    # --disable-extensions would make the browser quit with its last window anyway
    assert "--keep-alive-for-test" in argv and "--disable-extensions" not in argv


def test_find_chromium_override(monkeypatch, tmp_path):
    exe = tmp_path / "mybrowser"
    exe.write_text("")
    monkeypatch.setenv("GITGRAPH_BROWSER", str(exe))
    assert browser.find_chromium() == str(exe)
    monkeypatch.setenv("GITGRAPH_BROWSER", "definitely-not-a-browser-xyz")
    assert browser.find_chromium() is None


def _default(monkeypatch, value):
    monkeypatch.delenv("GITGRAPH_BROWSER", raising=False)
    monkeypatch.setattr(browser, "default_browser", lambda: value)


def test_app_browser_follows_the_default(monkeypatch, tmp_path):
    monkeypatch.setattr(browser, "find_chromium", lambda: "/any/chrome")
    # a Chromium default opens its own app window, not the first Chromium found
    _default(monkeypatch, browser.DefaultBrowser("Brave Browser", "/apps/brave"))
    assert browser.find_app_browser() == "/apps/brave"
    # Safari, Firefox, ...: on macOS a tab in that browser, even with Chrome installed
    monkeypatch.setattr(browser.sys, "platform", "darwin")
    _default(monkeypatch, browser.DefaultBrowser("Safari", None))
    assert browser.find_app_browser() is None
    assert not browser.can_use_launch_file("app")
    _default(monkeypatch, browser.DefaultBrowser("org.mozilla.firefox", None))
    assert browser.find_app_browser() is None
    # ... elsewhere an installed Chromium still opens the app window (own taskbar icon)
    for platform in ("linux", "win32"):
        monkeypatch.setattr(browser.sys, "platform", platform)
        _default(monkeypatch, browser.DefaultBrowser("firefox", None))
        assert browser.find_app_browser() == "/any/chrome"
    monkeypatch.setattr(browser.sys, "platform", "darwin")
    # a Chromium default not found where we look, or no idea: any Chromium
    _default(monkeypatch, browser.DefaultBrowser("Google Chrome", None))
    assert browser.find_app_browser() == "/any/chrome"
    _default(monkeypatch, None)
    assert browser.find_app_browser() == "/any/chrome"
    # $GITGRAPH_BROWSER beats the default
    exe = tmp_path / "mybrowser"
    exe.write_text("")
    monkeypatch.setenv("GITGRAPH_BROWSER", str(exe))
    monkeypatch.setattr(browser, "find_chromium", lambda: str(exe))
    assert browser.find_app_browser() == str(exe)


def test_mac_default_browser(monkeypatch, tmp_path):
    import plistlib

    monkeypatch.setattr(browser.os.path, "expanduser", lambda p: str(tmp_path / p.lstrip("~/")))
    assert browser._mac_default() == ("Safari", None)  # no settings file: Safari
    plist = tmp_path / "Library/Preferences/com.apple.LaunchServices/com.apple.launchservices.secure.plist"
    plist.parent.mkdir(parents=True)

    def choose(bundle):
        handlers = [{"LSHandlerURLScheme": "mailto", "LSHandlerRoleAll": "com.apple.mail"},
                    {"LSHandlerURLScheme": "https", "LSHandlerRoleAll": bundle}]
        plist.write_bytes(plistlib.dumps({"LSHandlers": handlers}, fmt=plistlib.FMT_BINARY))

    choose("org.mozilla.firefox")
    assert browser._mac_default() == ("org.mozilla.firefox", None)
    choose("com.apple.Safari")
    assert browser._mac_default() == ("Safari", None)
    monkeypatch.setattr(browser, "_mac_app_path", lambda app: "/A/%s" % app)
    choose("com.microsoft.edgemac")
    assert browser._mac_default() == ("Microsoft Edge", "/A/Microsoft Edge")


def test_linux_default_browser(monkeypatch):
    class Done:
        def __init__(self, out):
            self.stdout = out

    monkeypatch.setattr(browser.shutil, "which", lambda name: "/usr/bin/" + name if name == "chromium" else None)
    monkeypatch.setattr(browser.subprocess, "run", lambda *a, **k: Done(b"chromium_chromium.desktop\n"))
    assert browser._linux_default() == ("chromium_chromium", "/usr/bin/chromium")
    monkeypatch.setattr(browser.subprocess, "run", lambda *a, **k: Done(b"firefox_firefox.desktop\n"))
    assert browser._linux_default() == ("firefox_firefox", None)
    monkeypatch.setattr(browser.subprocess, "run", lambda *a, **k: Done(b""))
    assert browser._linux_default() is None


def test_open_ui_falls_back_to_tab(monkeypatch):
    opened = []
    monkeypatch.setattr(browser, "find_app_browser", lambda: None)
    monkeypatch.setattr(browser.webbrowser, "open", lambda url: opened.append(url) or True)
    assert browser.open_ui("http://x/", "app") == ("tab", "browser tab")
    assert opened == ["http://x/"]
    monkeypatch.setattr(browser.webbrowser, "open", lambda url: False)
    assert browser.open_ui("http://x/", "tab")[0] == "none"


def test_failed_app_window_falls_back(monkeypatch, tmp_path):
    failing = make_program(tmp_path, "broken-browser", "import sys\nsys.exit(3)\n")
    opened = []
    monkeypatch.setenv("GITGRAPH_BROWSER", str(failing))
    monkeypatch.setattr(browser.webbrowser, "open", lambda url: opened.append(url) or True)
    kind, label = browser.open_ui("http://x/", "app")
    assert kind == "app" and label.startswith("app window")
    deadline = time.time() + 5
    while not opened and time.time() < deadline:
        time.sleep(0.05)
    assert opened == ["http://x/"]


def test_tab_mode_link_works(repo, tmp_path):
    """--tab hands the one-time link to the system browser; it must still be valid."""
    status_file = tmp_path / "status.txt"
    # Like a real browser, the opener returns at once and the page loads a
    # moment later (that is when a replaced link would already be dead).
    fetcher = make_program(tmp_path, "fetch-browser", (
        "import subprocess, sys, time, urllib.request\n"
        "if sys.argv[1] != '--later':\n"
        "    subprocess.Popen([sys.executable, __file__, '--later', sys.argv[-1]])\n"
        "    sys.exit(0)\n"
        "time.sleep(0.5)\n"
        "try:\n"
        "    with urllib.request.urlopen(sys.argv[-1], timeout=10) as r:\n"
        "        body = r.read().decode('utf-8', 'replace')\n"
        "        result = '%%d %%s' %% (r.status, 'gitgraph' in body)\n"
        "except Exception as exc:\n"
        "    result = 'error %%s' %% exc\n"
        "open(%r, 'w').write(result)\n" % str(status_file)
    ))
    proc = subprocess.Popen(
        [sys.executable, "-m", "gitgraph", str(repo.path), "--tab"],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        env=_env(BROWSER=str(fetcher), GITGRAPH_STARTUP_TIMEOUT="20"),
    )
    try:
        deadline = time.time() + 20
        while not status_file.exists() and time.time() < deadline:
            time.sleep(0.1)
        time.sleep(0.2)
        assert status_file.read_text() == "200 True"  # followed the redirect to the page
    finally:
        proc.terminate()
        proc.wait(10)


def test_no_display_serves_and_prints_the_url(repo, monkeypatch):
    """Linux over SSH: no browser is started (it would fail, or open on another screen),
    the URL is printed and the server keeps running like --no-open."""
    real_platform = sys.platform  # cli.sys is sys: the patch below changes sys.platform too
    monkeypatch.setattr(cli.sys, "platform", "linux")
    for name in ("DISPLAY", "WAYLAND_DISPLAY", "BROWSER", "GITGRAPH_BROWSER"):
        monkeypatch.delenv(name, raising=False)
    if os.name != "nt":
        assert cli.no_display() is True
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    assert cli.no_display() is False
    monkeypatch.delenv("WAYLAND_DISPLAY")
    monkeypatch.setenv("BROWSER", "w3m")  # a browser named by the user is still used
    assert cli.no_display() is False
    if os.name == "nt":
        return
    env = {k: v for k, v in os.environ.items() if k not in ("DISPLAY", "WAYLAND_DISPLAY", "BROWSER", "GITGRAPH_BROWSER")}
    if real_platform == "darwin":
        return  # macOS always has its own display
    proc = subprocess.Popen([sys.executable, "-m", "gitgraph", str(repo.path), "--detach"], env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        assert re.search(r"http://127\.0\.0\.1:\d+/", proc.stdout.readline().decode() + proc.stdout.readline().decode())
        assert proc.poll() is None  # still serving, in the foreground
    finally:
        proc.terminate()
        _, err = proc.communicate(timeout=10)
    assert b"no display" in err


def test_failed_app_window_and_no_tab_says_so(monkeypatch, tmp_path, capsys):
    failing = make_program(tmp_path, "broken-browser", "import sys\nsys.exit(3)\n")
    monkeypatch.setenv("GITGRAPH_BROWSER", str(failing))
    monkeypatch.setattr(browser.webbrowser, "open", lambda url: False)
    browser.open_ui("http://x/", "app")
    deadline = time.time() + 5
    while "open http://x/ yourself" not in capsys.readouterr().err and time.time() < deadline:
        time.sleep(0.05)
    assert time.time() < deadline


def test_modules_in_the_current_folder_are_never_imported(repo, tmp_path):
    # a repository with a secrets.py (or json.py) must not run it: -m puts "." on sys.path
    (repo.path / "secrets.py").write_text("import sys; print('REPO CODE RAN'); sys.exit(7)\n", encoding="utf-8")
    out = subprocess.run([sys.executable, "-m", "gitgraph", "--version"], cwd=str(repo.path),
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60)
    assert b"REPO CODE RAN" not in out.stdout and out.returncode == 0
    boot = subprocess.run([sys.executable, "-c", cli._CHILD_BOOT, "--version"], cwd=str(repo.path),
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60)
    assert b"REPO CODE RAN" not in boot.stdout and boot.returncode == 0


def test_open_ui_hands_the_window_to_a_running_browser(monkeypatch, tmp_path):
    marker = tmp_path / "started"
    program = make_program(tmp_path, "browser", "import pathlib, sys\npathlib.Path(%r).write_text('x')\n" % str(marker))
    monkeypatch.setenv("GITGRAPH_BROWSER", str(program))
    monkeypatch.setattr(browser, "HAND_OVER_WAIT_S", 0.3)
    sent = []
    from gitgraph import appwindow
    monkeypatch.setattr(appwindow, "hand_over", lambda argv, profile, cwd: sent.append(argv) or True)

    # the page connects: the browser executable is never started
    kind, _ = browser.open_ui("http://x/", "app", app_url="file:///launch.html", connected=lambda: True)
    assert kind == "app" and "--app=file:///launch.html" in sent[0]
    time.sleep(0.6)
    assert not marker.exists()

    # no page connects in time: the browser is started the usual way
    browser.open_ui("http://x/", "app", connected=lambda: False)
    deadline = time.time() + 5
    while not marker.exists() and time.time() < deadline:
        time.sleep(0.05)
    assert marker.exists()

    # callers that cannot tell whether the page connected never hand over
    sent.clear()
    browser.open_ui("http://x/", "app")
    assert sent == []
