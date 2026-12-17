"""Command line entry point: ``gitgraph [PATH]`` / ``git graph [PATH]``."""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import threading
import time
from typing import Dict, List, Optional

from . import __version__, gitdata

_READY = "GITGRAPH_READY "


def _port(value: str) -> int:
    try:
        port = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("not a number: %r" % value) from None
    if not 0 <= port <= 65535:
        raise argparse.ArgumentTypeError("must be between 0 and 65535")
    return port


def build_parser(prog: str = "gitgraph") -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog=prog,
        description="gitgraph %s - interactive, GitLab-style commit graph of a git repository." % __version__,
        epilog="gitgraph stays in this terminal while its window is open: closing the window or "
               "pressing Ctrl+C ends it. With --detach it runs in the background instead and exits "
               "when the last window closes.",
    )
    p.add_argument("path", nargs="?", default=".", help="repository (or any folder inside it); default: .")
    p.add_argument("-v", "--version", action="version", version="gitgraph %s" % __version__)
    p.add_argument("-o", "--order", choices=gitdata.ORDERS, default="date",
                   help="commit order: date (like GitLab, default) or topo")
    p.add_argument("-s", "--scope", choices=("all", "local", "head"), default="all",
                   help="refs to show: all (default), local branches, or HEAD only")
    p.add_argument("--no-remotes", action="store_true", help="hide remote-tracking branches")
    p.add_argument("--no-tags", action="store_true", help="hide tags")
    p.add_argument("-n", "--max-count", type=int, default=0, metavar="N", help="show at most N commits")
    p.add_argument("--tab", action="store_true", help="open a normal browser tab instead of an app window")
    p.add_argument("--no-open", action="store_true", help="do not open anything, just print the URL and serve")
    p.add_argument("-d", "--detach", action="store_true",
                   help="run in the background and give the terminal back right away")
    p.add_argument("-f", "--foreground", action="store_true", help=argparse.SUPPRESS)  # the default now
    p.add_argument("-p", "--port", type=_port, default=0, help="port to listen on (default: random)")
    p.add_argument("--no-avatars", action="store_true",
                   help="don't show GitHub/GitLab profile pictures (initials only, no network)")
    p.add_argument("--screenshot", metavar="FILE",
                   help="save a PNG of the graph with a headless browser and exit (no window, no display needed)")
    p.add_argument("--size", default="1600x1000", metavar="WxH", help="window size for --screenshot (default 1600x1000)")
    p.add_argument("--theme", choices=("light", "dark"), help="theme for --screenshot")
    p.add_argument("--verbose", action="store_true", help="log HTTP requests")
    p.add_argument("--child", action="store_true", help=argparse.SUPPRESS)
    return p


_CHILD_BOOT = ("import sys; sys.path[:] = [p for p in sys.path if p not in ('', '.')]; "
               "from gitgraph.cli import main; sys.exit(main())")


def _child_argv(args: argparse.Namespace, repo: str) -> List[str]:
    # not "-m gitgraph": that puts the current folder (often the repository) first on
    # sys.path, so a json.py or secrets.py there would be imported instead
    argv = [sys.executable, "-c", _CHILD_BOOT, repo, "--child", "--foreground",
            "--order", args.order, "--scope", args.scope, "--max-count", str(args.max_count),
            "--port", str(args.port)]
    for flag in ("no_remotes", "no_tags", "tab", "verbose", "no_avatars"):
        if getattr(args, flag):
            argv.append("--" + flag.replace("_", "-"))
    return argv


def _spawn_detached(args: argparse.Namespace, repo: str) -> int:
    """Start the server in a background process and return once it is up."""
    kwargs = {}
    if os.name == "nt":
        # CREATE_NO_WINDOW: the background python gets a console nobody sees, and the
        # git processes it starts share it (DETACHED_PROCESS would let each console
        # program pop up a window of its own). NEW_PROCESS_GROUP: Ctrl+C in the
        # launching terminal does not reach it.
        kwargs["creationflags"] = 0x08000000 | 0x00000200
    else:
        kwargs["start_new_session"] = True
    proc = subprocess.Popen(
        _child_argv(args, repo),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        **kwargs,
    )
    assert proc.stdout is not None
    output: List[str] = []
    for raw in proc.stdout:
        line = raw.decode("utf-8", "replace").rstrip("\n")
        if line.startswith(_READY):
            print("gitgraph: %s -> %s" % (repo, line[len(_READY):]))
            proc.stdout.close()
            return 0
        output.append(line)
    proc.wait()
    sys.stderr.write("\n".join(output) + "\n" if output else "gitgraph: server failed to start\n")
    return proc.returncode or 1


def _detach_stdio() -> None:
    """After reporting readiness the child must not write to the parent's pipe."""
    sys.stdout.flush()
    devnull = os.open(os.devnull, os.O_WRONLY)
    os.dup2(devnull, 1)
    os.dup2(devnull, 2)
    os.close(devnull)


def no_display() -> bool:
    """Linux/BSD without a graphical session (e.g. over SSH): a browser cannot open a
    window here, or would open it on someone else's screen. A browser named in
    ``$GITGRAPH_BROWSER`` or ``$BROWSER`` (e.g. a text browser) is still used."""
    if os.name == "nt" or sys.platform == "darwin":
        return False
    if os.environ.get("GITGRAPH_BROWSER") or os.environ.get("BROWSER"):
        return False
    return not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


def _post_json(port: int, path: str, body: Dict[str, object], timeout_s: float = 2.0):
    import http.client
    import json
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout_s)
    try:
        data = json.dumps(body).encode("utf-8")
        conn.request("POST", path, body=data, headers={"Content-Type": "application/json",
                                                       "Host": "127.0.0.1:%d" % port})
        res = conn.getresponse()
        raw = res.read()
        return res.status, (json.loads(raw.decode("utf-8")) if raw and res.status == 200 else None)
    finally:
        conn.close()


def try_join(url: str) -> bool:
    """Ask an open gitgraph window to show ``url`` as a new tab.

    The other server must first prove it knows the secret from its window file
    (a program that took over a stale port gets nothing), then we answer its
    challenge the same way. Stale window files are removed.
    """
    import hmac
    import secrets as _secrets
    from . import __version__
    from .browser import join_mac, window_entries

    for path, entry in window_entries():
        port, secret = entry.get("port"), entry.get("secret")
        if entry.get("version") != __version__ or not isinstance(port, int) or not isinstance(secret, str):
            continue
        nonce = _secrets.token_urlsafe(18)
        try:
            status, hello = _post_json(port, "/join/hello", {"nonce": nonce})
        except (OSError, ValueError):
            try:
                os.remove(path)  # nobody listens there any more
            except OSError:
                pass
            continue
        if status != 200 or not isinstance(hello, dict):
            continue
        proof = join_mac(secret, "hello", nonce)
        if not hmac.compare_digest(proof.encode(), str(hello.get("proof", "")).encode()):
            continue
        challenge = str(hello.get("challenge", ""))
        auth = join_mac(secret, "tab", challenge, url)
        try:
            status, _ = _post_json(port, "/join/tab", {"challenge": challenge, "auth": auth, "url": url})
        except (OSError, ValueError):
            continue
        if status == 204:
            return True
    return False


def screenshot(args: argparse.Namespace, repo: str) -> int:
    """``--screenshot FILE``: render the page in a headless browser and save a PNG."""
    import shutil
    import tempfile
    from .browser import file_url, find_chromium, write_launch_file
    from .server import GitGraphServer

    m = re.match(r"^(\d{2,5})x(\d{2,5})$", args.size or "")
    if not m:
        print("gitgraph: --size must look like 1600x1000", file=sys.stderr)
        return 2
    exe = find_chromium()
    if not exe:
        print("gitgraph: --screenshot needs Chrome, Edge, Chromium, Brave or Vivaldi", file=sys.stderr)
        return 1
    out = os.path.abspath(args.screenshot)
    server = GitGraphServer(repo, port=args.port, auto_exit=False, default_order=args.order,
                            default_scope=args.scope, remotes=not args.no_remotes, tags=not args.no_tags,
                            max_count=max(0, args.max_count), avatars=False)
    threading.Thread(target=server.run, name="gitgraph-serve", daemon=True).start()
    query = "shot=1" + ("&theme=" + args.theme if args.theme else "")
    profile = tempfile.mkdtemp(prefix="gitgraph-shot-")
    try:
        launch = write_launch_file(server.launch_url + "?" + query, server.meta_name)
        server.launch_file = launch
        argv = [exe, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--no-first-run",
                "--no-default-browser-check", "--user-data-dir=" + profile,
                "--window-size=%s,%s" % (m.group(1), m.group(2)),
                "--virtual-time-budget=%d" % int(_env_float("GITGRAPH_SHOT_BUDGET_MS", 8000)),
                "--screenshot=" + out, file_url(launch)]
        if os.path.exists(out):
            os.remove(out)
        subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=180)
    except (OSError, subprocess.SubprocessError) as exc:
        print("gitgraph: the headless browser failed: %s" % exc, file=sys.stderr)
        return 1
    finally:
        server.shutdown()
        shutil.rmtree(profile, ignore_errors=True)
    if not os.path.exists(out):
        print("gitgraph: no screenshot was written", file=sys.stderr)
        return 1
    print("gitgraph: saved %s" % out)
    return 0


def serve(args: argparse.Namespace, repo: str) -> int:
    from .server import GitGraphServer
    from . import __version__

    try:
        server = GitGraphServer(
            repo,
            port=args.port,
            auto_exit=not args.no_open,
            verbose=args.verbose,
            default_order=args.order,
            default_scope=args.scope,
            remotes=not args.no_remotes,
            tags=not args.no_tags,
            max_count=max(0, args.max_count),
            avatars=not (args.no_avatars or os.environ.get("GITGRAPH_NO_AVATARS")),
            startup_timeout_s=_env_float("GITGRAPH_STARTUP_TIMEOUT", 60.0),
        )
    except OSError as exc:
        print("gitgraph: cannot listen on port %d: %s" % (args.port, exc), file=sys.stderr)
        return 1
    ready_fd = -1
    if args.child:
        # Browsers started below must not inherit the pipe to the parent
        # process (it exits right after reading the READY line).
        sys.stdout.flush()
        ready_fd = os.dup(1)
        _detach_stdio()
    launched: Dict[str, str] = {}
    lease: Optional[str] = None
    opened = threading.Event()
    if args.no_open:
        opened.set()
    else:
        from .browser import (can_use_launch_file, file_url, find_app_browser, open_ui, write_launch_file,
                              write_window_file)

        from . import appwindow

        tab_idle_s = server.lifetime.idle_s

        def as_tab() -> None:
            server.lifetime.idle_s = tab_idle_s
            # a normal browser tab is no window shell: it serves the page itself, takes no tabs
            server.app_mode = False
            server.forget_window_file()

        def fallback_to_tab() -> str:
            # the app window failed after (maybe) using the first link
            as_tab()
            return server.fresh_launch_url()

        # App windows are never discarded like background tabs, so a dropped
        # connection means the window is gone even without a goodbye (e.g. the
        # browser was quit). Set before opening: the fallback may run at once.
        if not args.tab:
            server.lifetime.idle_s = server.lifetime.grace_s
        mode = "tab" if args.tab else "app"
        app_url = None
        app_exe = find_app_browser() if mode == "app" else None
        if app_exe:
            # while this runs, the app browser is in use (see appwindow: kept warm, then quit)
            lease = appwindow.take_lease()
            # this window takes later gitgraphs as tabs (written before the browser starts,
            # so two launches at the same moment find each other)
            server.app_mode = True
            try:
                server.window_file = write_window_file(server.port, server.join_secret, __version__)
            except OSError:
                pass
        if can_use_launch_file(mode):
            try:
                server.launch_file = write_launch_file(server.launch_url, server.meta_name)
                app_url = file_url(server.launch_file)
            except OSError:
                pass  # fall back to passing the one-time link directly

        def joined() -> bool:
            """Show this repository as a tab of a gitgraph window that is already open."""
            nonlocal app_url
            if mode != "app" or os.environ.get("GITGRAPH_NO_JOIN"):
                return False
            # until this is settled, refuse to take others as tabs: this server has no window
            server.joining = True
            try:
                if not try_join(server.launch_url + "?tab=1"):
                    return False
                deadline = time.monotonic() + _env_float("GITGRAPH_JOIN_TIMEOUT", 8.0)
                while time.monotonic() < deadline:
                    if server.lifetime.ever_connected:
                        return True
                    time.sleep(0.05)
            finally:
                server.joining = False
            # The other window did not take it in time: open our own, and make sure a
            # late delivery of the old link cannot add a second copy anywhere.
            server.fresh_launch_url()
            server.forget_launch_file()
            app_url = None
            if can_use_launch_file(mode):
                try:
                    server.launch_file = write_launch_file(server.launch_url, server.meta_name)
                    app_url = file_url(server.launch_file)
                except OSError:
                    pass
            return False

        def launch() -> None:
            # In a thread: some openers (a $BROWSER command) only return when the
            # browser exits, and the page must be served meanwhile.
            try:
                if joined():
                    launched["how"] = "added as a tab to the open gitgraph window"
                    opened.set()
                    appwindow.raise_window(_repo_title(repo))
                    return
                kind, how = open_ui(server.launch_url, mode, on_fallback=fallback_to_tab, app_url=app_url,
                                    connected=lambda: server.lifetime.ever_connected)
                if kind != "app":
                    as_tab()  # the browser got server.launch_url: keep that link valid
                launched["how"] = how
                opened.set()
                if kind == "app" and app_exe and lease:
                    time.sleep(3.0)  # after the window is up: nothing competes with the first paint
                    appwindow.keep_browser_warm()
            finally:
                opened.set()

        threading.Thread(target=launch, name="gitgraph-open", daemon=True).start()

    def report() -> None:
        opened.wait(5.0)
        how = launched.get("how", "" if args.no_open else "opening the browser")
        suffix = (" (%s)" % how) if how else ""
        if args.child:
            try:
                os.write(ready_fd, (_READY + server.url + suffix + "\n").encode("utf-8"))
            finally:
                os.close(ready_fd)
        else:
            print("gitgraph: %s" % repo)
            print("  %s%s" % (server.url, "  " + suffix.strip() if suffix else ""))
            print("  Ctrl+C to stop" + ("" if args.no_open else "; closes with its window"), flush=True)

    threading.Thread(target=report, name="gitgraph-report", daemon=True).start()
    try:
        server.run()
    except KeyboardInterrupt:
        pass
    finally:
        if lease:
            from .appwindow import drop_lease, keep_browser_warm
            drop_lease(lease)
            keep_browser_warm()  # the browser stays up without windows: someone must quit it later
    return 0


def _repo_title(repo: str) -> str:
    """The name the window shows for ``repo`` (server._repo_name, without importing it here)."""
    trimmed = repo.rstrip("/\\")
    name = os.path.basename(trimmed)
    if name == ".git":
        name = os.path.basename(os.path.dirname(trimmed))
    return name or repo


def _preload() -> None:
    try:
        from . import browser, server  # noqa: F401
    except Exception:  # noqa: BLE001 - imported again (and reported) where it is used
        pass


def _safe_console() -> None:
    """Never crash on printing a path the console encoding can't show
    (e.g. a Windows console with a legacy code page)."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")  # type: ignore[union-attr]
        except (AttributeError, ValueError):
            pass


def main(argv: Optional[List[str]] = None) -> int:
    _safe_console()
    if os.name == "nt":
        # programs started by name must never come from the current folder (a repository)
        os.environ.setdefault("NoDefaultCurrentDirectoryInExePath", "1")
    prog = os.path.basename(sys.argv[0]) if sys.argv and sys.argv[0] else "gitgraph"
    prog = os.path.splitext(prog)[0]  # gitgraph.exe on Windows
    if prog not in ("gitgraph", "git-graph"):
        prog = "gitgraph"
    args = build_parser(prog).parse_args(argv)
    t0 = time.monotonic()
    # import the server while git looks for the repository (it waits on a process)
    threading.Thread(target=_preload, name="gitgraph-preload", daemon=True).start()
    try:
        repo = gitdata.find_repo(os.path.abspath(args.path))
    except gitdata.GitError as exc:
        print("gitgraph: %s" % exc, file=sys.stderr)
        return 2
    if args.verbose:
        print("gitgraph: repo resolved in %.0f ms" % ((time.monotonic() - t0) * 1000))
    if args.screenshot:
        return screenshot(args, repo)
    if not args.no_open and no_display():
        print("gitgraph: no display (DISPLAY/WAYLAND_DISPLAY not set): serving only, open the URL below "
              "in a browser; over SSH: ssh -L PORT:127.0.0.1:PORT, with -p PORT here", file=sys.stderr)
        args.no_open = True
    if args.detach and not args.no_open:
        return _spawn_detached(args, repo)
    return serve(args, repo)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
