"""Command line entry point: ``gitgraph [PATH]`` / ``git graph [PATH]``."""

from __future__ import annotations

import argparse
import os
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
    p.add_argument("--verbose", action="store_true", help="log HTTP requests")
    p.add_argument("--child", action="store_true", help=argparse.SUPPRESS)
    return p


def _child_argv(args: argparse.Namespace, repo: str) -> List[str]:
    argv = [sys.executable, "-m", "gitgraph", repo, "--child", "--foreground",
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


def serve(args: argparse.Namespace, repo: str) -> int:
    from .server import GitGraphServer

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
    opened = threading.Event()
    if args.no_open:
        opened.set()
    else:
        from .browser import can_use_launch_file, file_url, open_ui, write_launch_file

        tab_idle_s = server.lifetime.idle_s

        def as_tab() -> None:
            server.lifetime.idle_s = tab_idle_s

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
        if can_use_launch_file(mode):
            try:
                server.launch_file = write_launch_file(server.launch_url, server.meta_name)
                app_url = file_url(server.launch_file)
            except OSError:
                pass  # fall back to passing the one-time link directly

        def launch() -> None:
            # In a thread: some openers (a $BROWSER command) only return when the
            # browser exits, and the page must be served meanwhile.
            try:
                kind, how = open_ui(server.launch_url, mode, on_fallback=fallback_to_tab, app_url=app_url)
                if kind != "app":
                    as_tab()  # the browser got server.launch_url: keep that link valid
                launched["how"] = how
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
    return 0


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
    prog = os.path.basename(sys.argv[0]) if sys.argv and sys.argv[0] else "gitgraph"
    prog = os.path.splitext(prog)[0]  # gitgraph.exe on Windows
    if prog not in ("gitgraph", "git-graph"):
        prog = "gitgraph"
    args = build_parser(prog).parse_args(argv)
    t0 = time.monotonic()
    try:
        repo = gitdata.find_repo(os.path.abspath(args.path))
    except gitdata.GitError as exc:
        print("gitgraph: %s" % exc, file=sys.stderr)
        return 2
    if args.verbose:
        print("gitgraph: repo resolved in %.0f ms" % ((time.monotonic() - t0) * 1000))
    if not args.no_open and no_display():
        print("gitgraph: no display (DISPLAY/WAYLAND_DISPLAY not set): serving only, open the URL below "
              "in a browser; over SSH: ssh -L PORT:127.0.0.1:PORT, with -p PORT here", file=sys.stderr)
        args.no_open = True
    if args.detach and not args.no_open:
        return _spawn_detached(args, repo)
    return serve(args, repo)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
