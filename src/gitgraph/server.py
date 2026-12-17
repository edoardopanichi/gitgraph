"""Local HTTP server: serves the web UI and a small JSON/streaming API.

Security model: the server binds to 127.0.0.1 only, every URL carries a
random per-run token, and the Host header must be the loopback address
(which blocks DNS-rebinding pages from talking to it).
"""

from __future__ import annotations

import hmac
import json
import os
import queue
import re
import secrets
import select
import socket
import socketserver
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Dict, FrozenSet, List, Optional, Set, Tuple
from urllib.parse import parse_qs, urlsplit

from . import __version__, gitdata, gitops

WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
STATIC = {
    "": ("index.html", "text/html; charset=utf-8"),
    "index.html": ("index.html", "text/html; charset=utf-8"),
    "app.js": ("app.js", "text/javascript; charset=utf-8"),
    "layout.js": ("layout.js", "text/javascript; charset=utf-8"),
    "style.css": ("style.css", "text/css; charset=utf-8"),
    "favicon.svg": ("favicon.svg", "image/svg+xml"),
    "shell.html": ("shell.html", "text/html; charset=utf-8"),
    "shell.js": ("shell.js", "text/javascript; charset=utf-8"),
    "tree.js": ("tree.js", "text/javascript; charset=utf-8"),
    "diff.js": ("diff.js", "text/javascript; charset=utf-8"),
    "ui.js": ("ui.js", "text/javascript; charset=utf-8"),
    "boot.js": ("boot.js", "text/javascript; charset=utf-8"),
}
# Pages may be shown inside the window shell of another gitgraph (another port),
# and the shell embeds them: frames are allowed between loopback origins only.
CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; connect-src 'self'; base-uri 'none'; form-action 'none'; "
    "frame-src http://127.0.0.1:*; frame-ancestors http://127.0.0.1:*"
)
JOIN_URL_RE = re.compile(r"^http://127\.0\.0\.1:\d{1,5}/open/[A-Za-z0-9_-]{8,64}\?tab=1$")
MAX_BODY = 1 << 20


class Lifetime:
    """Decides when the server should exit: after the last window closes.

    Each open page holds one ``/api/events`` connection and, when it really
    goes away (window closed, reload), sends a ``bye`` beacon. Once no page
    is connected the server stops after ``grace_s`` (long enough for a
    reload) if the last page said bye, or after ``idle_s`` if the connection
    just dropped (a browser that discarded a background tab, or crashed).
    If no page ever connects within ``startup_timeout_s`` it stops too.
    ``auto_exit=False`` disables all of this (serve until Ctrl+C).
    """

    def __init__(self, auto_exit: bool = True, startup_timeout_s: float = 60.0, grace_s: float = 1.0,
                 idle_s: float = 20.0):
        self.auto_exit = auto_exit
        self.startup_timeout_s = startup_timeout_s
        self.grace_s = grace_s
        self.idle_s = idle_s
        self._lock = threading.Lock()
        self.clients = 0
        self.ever_connected = False
        self._since = time.monotonic()
        self._byes: Set[str] = set()  # pages that announced they are leaving
        self._last_page: Optional[str] = None
        self._last_announced = False
        self._pages: Dict[str, int] = {}  # connected page id -> open event streams

    def connect(self, page: str = "") -> None:
        with self._lock:
            self.clients += 1
            self.ever_connected = True
            self._pages[page] = self._pages.get(page, 0) + 1

    def connected_pages(self) -> Set[str]:
        with self._lock:
            return set(self._pages)

    def disconnect(self, page: str = "") -> None:
        with self._lock:
            self.clients -= 1
            self._since = time.monotonic()
            left = self._pages.get(page, 0) - 1
            if left > 0:  # the page still has another stream (a reconnect overlapping)
                self._pages[page] = left
                return
            self._pages.pop(page, None)
            self._last_page = page
            self._last_announced = page in self._byes
            self._byes.discard(page)

    def touch(self) -> None:
        """Any authenticated request while no page is connected restarts the
        countdown, so a reload whose first requests are slow is not cut off."""
        with self._lock:
            if self.clients <= 0:
                self._since = time.monotonic()

    def bye(self, page: str = "") -> None:
        """A page is going away; the beacon may arrive before or after its disconnect."""
        with self._lock:
            if self.clients == 0 and page == self._last_page:
                self._last_announced = True
            elif len(self._byes) < 1000:
                self._byes.add(page)

    def should_exit(self, now: Optional[float] = None) -> bool:
        if not self.auto_exit:
            return False
        now = time.monotonic() if now is None else now
        with self._lock:
            if self.clients > 0:
                return False
            if not self.ever_connected:
                limit = self.startup_timeout_s
            elif self._last_announced:  # the last page said goodbye
                limit = self.grace_s
            else:
                limit = self.idle_s
            return now - self._since >= limit


def _join_timeout_s() -> float:
    """How long a launch waits for an open window to take it as a tab (GITGRAPH_JOIN_TIMEOUT)."""
    try:
        return max(0.5, float(os.environ.get("GITGRAPH_JOIN_TIMEOUT", "8")))
    except ValueError:
        return 8.0


class Broadcaster:
    """Fan-out of server-sent events to every open page."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subs: List["queue.Queue[str]"] = []
        self._framed: List["queue.Queue[str]"] = []
        # for pages inside the window shell, until one connects: (time, message)
        self._pending: List[Tuple[float, str]] = []
        # a joining gitgraph gives up after its join timeout and spends its link:
        # an older request would only add a dead tab
        self.pending_ttl_s = _join_timeout_s()

    def subscribe(self, framed: bool = False) -> "queue.Queue[str]":
        q: "queue.Queue[str]" = queue.Queue()
        with self._lock:
            self._subs.append(q)
            if framed:
                self._framed.append(q)
                now = time.monotonic()
                for t, msg in self._pending:
                    if now - t < self.pending_ttl_s:
                        q.put(msg)
                self._pending = []
        return q

    def unsubscribe(self, q: "queue.Queue[str]") -> None:
        with self._lock:
            if q in self._subs:
                self._subs.remove(q)
            if q in self._framed:
                self._framed.remove(q)

    def publish_to_shell(self, event: str, data: str) -> None:
        """Send to one page inside the window shell, or keep it until such a page connects."""
        msg = "event: %s\ndata: %s\n\n" % (event, data)
        with self._lock:
            if self._framed:
                self._framed[-1].put(msg)
            elif len(self._pending) < 20:
                self._pending.append((time.monotonic(), msg))

    def publish(self, event: str, data: str) -> None:
        msg = "event: %s\ndata: %s\n\n" % (event, data)
        with self._lock:
            for q in self._subs:
                q.put(msg)


class RepoWatcher(threading.Thread):
    """Polls the refs while a page is open and announces changes."""

    def __init__(self, repo: str, lifetime: Lifetime, events: Broadcaster, interval_s: float = 1.5):
        super().__init__(name="gitgraph-watcher", daemon=True)
        self.repo = repo
        self.lifetime = lifetime
        self.events = events
        self.interval_s = interval_s
        # computed on first use (by the start-up warm-up), not here: on Windows
        # each git call costs ~60 ms and the browser should start right away
        self.signature: Optional[str] = None
        self._shallow_path: Optional[str] = None
        self._poll_lock = threading.Lock()
        self._stop_event = threading.Event()
        # pages that are not on screen (another tab of the window, a minimized
        # window): when every open page is hidden, nobody needs the polling
        self.hidden_pages: Set[str] = set()
        self._visibility_seq: Dict[str, int] = {}
        self._hidden_lock = threading.Lock()

    def set_visible(self, page: str, visible: bool, seq: Optional[int] = None) -> None:
        with self._hidden_lock:
            if seq is not None:  # reports can arrive out of order: keep the newest
                if seq <= self._visibility_seq.get(page, -1):
                    return
                if len(self._visibility_seq) > 256:
                    self._visibility_seq.clear()
                self._visibility_seq[page] = seq
            if visible:
                self.hidden_pages.discard(page)
            elif len(self.hidden_pages) < 64 and page in self.lifetime.connected_pages():
                # a page that already disconnected must not count as hidden for ever
                self.hidden_pages.add(page)

    def idle(self) -> bool:
        if self.lifetime.clients <= 0:
            return True
        connected = self.lifetime.connected_pages()
        with self._hidden_lock:
            self.hidden_pages &= connected
            return bool(connected) and connected <= self.hidden_pages

    def stop(self) -> None:
        self._stop_event.set()

    def _poll(self) -> str:
        if self._shallow_path is not None:
            return gitdata.repo_signature(self.repo, self._shallow_path)
        # first time: ask git where the shallow file is while it lists the refs
        finder = threading.Thread(target=self._find_shallow, name="gitgraph-shallow", daemon=True)
        finder.start()

        def found() -> Optional[str]:
            finder.join(15.0)
            return self._shallow_path

        return gitdata.repo_signature(self.repo, found)

    def _find_shallow(self) -> None:
        try:
            self._shallow_path = gitdata.shallow_file(self.repo)
        except gitdata.GitError:
            # A transient failure must not permanently disable shallow checks.
            pass

    def current(self) -> str:
        """Signature matching the repository right now.

        With no page connected the poller is idle and its value may be old;
        refreshing it then cannot hide a change from anybody.
        """
        with self._poll_lock:
            if self.signature is None or self.lifetime.clients <= 0:
                self.signature = self._poll()
            return self.signature

    def run(self) -> None:
        while not self._stop_event.wait(self.interval_s):
            if self.idle():
                continue
            with self._poll_lock:
                previous = self.signature
                self.signature = self._poll()
                if previous is not None and self.signature != previous:
                    self.events.publish("refs", self.signature)


class GitGraphServer(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows SO_REUSEADDR lets another process bind the same port.
    allow_reuse_address = os.name != "nt"
    # A page opens many connections at once (scripts, settings, metadata, history, events,
    # pictures). Windows refuses connections beyond the listen backlog outright (the page
    # sees ERR_CONNECTION_REFUSED) instead of letting them retry: the default of 5 is too few.
    request_queue_size = 128

    def __init__(self, repo: str, port: int = 0, auto_exit: bool = True, verbose: bool = False,
                 default_order: str = "date", default_scope: str = "all",
                 remotes: bool = True, tags: bool = True, max_count: int = 0,
                 startup_timeout_s: float = 60.0, watch_interval_s: float = 1.5,
                 avatars: bool = True, avatar_service=None):
        super().__init__(("127.0.0.1", port), Handler)
        self.repo = repo
        self.verbose = verbose
        self.token = secrets.token_urlsafe(18)
        # The browser is started with a one-time launch link instead of the
        # token URL, because command lines are visible to other local users.
        self.launch_code: Optional[str] = secrets.token_urlsafe(18)
        self.port = self.server_address[1]
        self.allowed_hosts = {"127.0.0.1:%d" % self.port, "localhost:%d" % self.port}
        self.lifetime = Lifetime(auto_exit=auto_exit, startup_timeout_s=startup_timeout_s)
        self.events = Broadcaster()
        self.watcher = RepoWatcher(repo, self.lifetime, self.events, interval_s=watch_interval_s)
        self.defaults = {
            "order": default_order,
            "scope": default_scope,
            "remotes": remotes,
            "tags": tags,
            "maxCount": max_count,
        }
        self._static_cache: Dict[str, bytes] = {}
        self._avatars_enabled = avatars
        self._avatar_service = avatar_service
        self._avatar_lock = threading.Lock()
        self._avatar_ready = avatar_service is not None or not avatars
        self._launch_lock = threading.Lock()
        self.launch_file: Optional[str] = None  # private redirect page handed to the browser
        self._first_meta: Optional[Tuple[float, Dict[str, object]]] = None
        self._known_refs: FrozenSet[str] = frozenset()  # full ref names from the last list_refs
        self._first_meta_done = threading.Event()
        self._warming = False
        # Window sharing: a later gitgraph adds its page as a tab to this server's
        # window after proving it read our window file (see cli.try_join).
        self.app_mode = False
        self.window_file: Optional[str] = None
        self.join_secret = secrets.token_urlsafe(24)
        # set while this gitgraph itself asks another window to take it as a tab: two
        # launches at the same moment must not wait on each other
        self.joining = False
        self._challenges: Dict[str, float] = {}
        self._join_lock = threading.Lock()
        # Signal before locking so read-ahead stops even for a slow history.
        # The second event lets the worker dispose of an unclaimed stream.
        self._first_log = None
        self._log_lock = threading.Lock()
        self._log_requested = threading.Event()
        self._log_decided = threading.Event()

    def server_bind(self) -> None:
        # HTTPServer.server_bind calls socket.getfqdn(), a reverse DNS lookup
        # that can block for ~30 s on some machines. We only serve 127.0.0.1.
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = str(host)
        self.server_port = int(port)

    def avatar_service(self):
        """The author-picture service for this repo's host, or None (lazy: one git call)."""
        if not self._avatar_ready:
            with self._avatar_lock:
                if not self._avatar_ready:
                    from . import avatars
                    from .browser import cache_dir
                    host = avatars.detect_host(self.repo)
                    self._avatar_service = avatars.AvatarService(host, cache_dir(), repo=self.repo) if host else None
                    self._avatar_ready = True
        return self._avatar_service

    def _quietly_find_avatars(self) -> None:
        try:
            self.avatar_service()
        except Exception:  # noqa: BLE001 - api/meta asks again and reports the error
            pass

    def meta(self, signature: Optional[str] = None) -> Dict[str, object]:
        """What ``api/meta`` returns. The signature is taken first: a change after
        it is then announced to the page, never missed."""
        signature = signature or self.watcher.current()
        refs, head = gitdata.refs_and_head(self.repo)
        self._known_refs = frozenset(r.full for r in refs)  # for api/log?ref= checks
        return {
            "version": __version__,
            "repo": _repo_name(self.repo),
            "path": self.repo,
            "head": head,
            "refs": [r.to_json() for r in refs],
            "defaults": self.defaults,
            "signature": signature,
            "avatars": self.avatar_service() is not None,
        }

    def list_refs(self) -> List[gitdata.Ref]:
        """``gitdata.list_refs``, remembering the names for validating ``api/log?ref=``."""
        refs = gitdata.list_refs(self.repo)
        self._known_refs = frozenset(r.full for r in refs)
        return refs

    def known_refs(self, wanted: List[str]) -> bool:
        """Whether every name in ``wanted`` is a drawn ref (asks git again on a miss)."""
        if all(r in self._known_refs for r in wanted):
            return True
        self.list_refs()
        return all(r in self._known_refs for r in wanted)

    def warm_up(self) -> None:
        """Start the default walk after taking the watcher baseline, before metadata."""
        started = time.monotonic()
        # the author-picture host takes its own git calls: alongside the rest
        threading.Thread(target=self._quietly_find_avatars, name="gitgraph-avatars", daemon=True).start()
        try:
            signature = self.watcher.current()
            opts = self.defaults
            if opts["scope"] != "head":
                args = gitdata.log_args(order=opts["order"], scope=opts["scope"], remotes=opts["remotes"],
                                        tags=opts["tags"], max_count=opts["maxCount"])
                threading.Thread(target=self._warm_log, args=(signature, args), daemon=True).start()
            self._first_meta = (started, self.meta(signature))
        except Exception:  # noqa: BLE001 - the request computes it again and reports the error
            self._first_meta = None
        finally:
            self._first_meta_done.set()

    def _warm_log(self, signature: str, args: List[str]) -> None:
        """Read ahead while the browser opens. A private, auto-deleted file caps
        memory use. Stop at 16 MiB and let the pipe apply back-pressure as usual.
        Only the first page with the corresponding metadata may claim this walk.
        """
        deadline = time.monotonic() + 10
        proc = reader = prefix = None
        published = False
        try:
            with self._log_lock:
                if self._log_requested.is_set():
                    return
                prefix = tempfile.TemporaryFile()
                proc = gitdata.start_log(self.repo, args)
                reader = _PipeReader(proc.stdout.fileno())
                eof = False
                while (not self._log_requested.is_set() and time.monotonic() < deadline
                       and prefix.tell() < (16 << 20)):
                    chunk = reader.read(0.05)
                    if chunk is None:
                        continue
                    if not chunk:
                        eof = True
                        break
                    prefix.write(chunk)
                prefix.seek(0)
                self._first_log = (signature, args, proc, reader, prefix, eof)
                published = True
            self._log_decided.wait(max(0, deadline - time.monotonic()))
        except OSError:
            pass  # temporary storage or git unavailable: the request starts a fresh walk
        finally:
            with self._log_lock:
                claimed = published and self._first_log is None
                self._first_log = None
            if not claimed:
                if proc is not None:
                    _close_log(proc, reader)
                if prefix is not None:
                    prefix.close()

    def take_first_log(self, signature: str, args: List[str]):
        self._log_requested.set()
        with self._log_lock:
            self._log_decided.set()
            prepared = self._first_log
            if prepared is None or prepared[:2] != (signature, args):
                return None
            self._first_log = None
            return prepared[2:]

    def take_first_meta(self, max_age_s: float = 10.0) -> Optional[Dict[str, object]]:
        """The warmed-up meta, once, if still fresh (else None: compute it now)."""
        if not self._warming or not self._first_meta_done.wait(15.0):
            return None
        with self._launch_lock:
            prepared, self._first_meta = self._first_meta, None
        if prepared is None or time.monotonic() - prepared[0] > max_age_s:
            return None
        return prepared[1]

    @property
    def meta_name(self) -> str:
        """The repository's display name (as in ``api/meta``)."""
        return _repo_name(self.repo)

    @property
    def url(self) -> str:
        return "http://127.0.0.1:%d/%s/" % (self.port, self.token)

    @property
    def launch_url(self) -> str:
        return "http://127.0.0.1:%d/open/%s" % (self.port, self.launch_code)

    def fresh_launch_url(self) -> str:
        """A new one-time link (the previous one may have been used already)."""
        with self._launch_lock:
            self.launch_code = secrets.token_urlsafe(18)
        return self.launch_url

    def redeem_launch_code(self, code: str) -> bool:
        with self._launch_lock:
            if self.launch_code is None or not hmac.compare_digest(
                    code.encode("utf-8", "surrogateescape"), self.launch_code.encode("ascii")):
                return False
            self.launch_code = None
        self.forget_launch_file()
        return True

    def forget_launch_file(self) -> None:
        path, self.launch_file = self.launch_file, None
        if path:
            try:
                os.remove(path)
            except OSError:
                pass

    def static(self, name: str) -> bytes:
        data = self._static_cache.get(name)
        if data is None:
            with open(os.path.join(WEB_DIR, name), "rb") as fh:
                data = fh.read()
            self._static_cache[name] = data
        return data

    def run(self) -> None:
        """Serve until the lifetime policy (or Ctrl+C) says stop."""
        if not self._warming:
            self._warming = True
            threading.Thread(target=self.warm_up, name="gitgraph-warm-up", daemon=True).start()
        self.watcher.start()

        def watchdog() -> None:
            while True:
                time.sleep(0.25)
                if self.lifetime.should_exit():
                    self.shutdown()
                    return

        threading.Thread(target=watchdog, name="gitgraph-watchdog", daemon=True).start()
        try:
            self.serve_forever(poll_interval=0.25)
        finally:
            self._log_requested.set()
            self._log_decided.set()
            self.watcher.stop()
            self.forget_launch_file()
            self.forget_window_file()
            self.server_close()

    def forget_window_file(self) -> None:
        path, self.window_file = self.window_file, None
        if path:
            try:
                os.remove(path)
            except OSError:
                pass

    def join_hello(self, nonce: str) -> Dict[str, str]:
        """First join step: prove we know the secret, hand out a one-time challenge."""
        from .browser import join_mac
        proof = join_mac(self.join_secret, "hello", nonce)
        challenge = secrets.token_urlsafe(18)
        now = time.monotonic()
        with self._join_lock:
            self._challenges = {c: t for c, t in self._challenges.items() if now - t < 30}
            if len(self._challenges) < 50:
                self._challenges[challenge] = now
        return {"proof": proof, "challenge": challenge, "version": __version__}

    def join_tab(self, challenge: str, auth: str, url: str) -> bool:
        """Second join step: the caller answers the challenge; its page is added as a tab."""
        with self._join_lock:
            issued = self._challenges.pop(challenge, None)
        if self.joining:
            return False
        if issued is None or time.monotonic() - issued > 30:
            return False
        from .browser import join_mac
        # a different label than hello's proof, and bound to the url: hello cannot be
        # used to sign a tab request
        want = join_mac(self.join_secret, "tab", challenge, url)
        if not hmac.compare_digest(want.encode(), auth.encode("utf-8", "replace")):
            return False
        if not JOIN_URL_RE.fullmatch(url):
            return False
        self.events.publish_to_shell("addtab", json.dumps({"url": url}))
        return True


_PAGE_RE = re.compile(r"^[A-Za-z0-9]{1,32}$")


def _page_id(q: Dict[str, List[str]]) -> str:
    value = (q.get("page") or [""])[-1]
    return value if _PAGE_RE.fullmatch(value) else ""


def _client_gone(sock: socket.socket) -> bool:
    """True when the peer closed the connection (it never sends anything more)."""
    try:
        readable, _, _ = select.select([sock], [], [], 0)
        return bool(readable) and not sock.recv(4096)
    except OSError:
        return True


class _PipeReader:
    """``read(timeout) -> bytes | None``: a chunk, b"" at EOF, None on timeout.

    POSIX can select() on the pipe. Windows can't, so there a thread does the
    blocking reads into a small queue (keeping git's back-pressure); close()
    lets that thread finish even if nobody reads any more.
    """

    def __init__(self, fd: int, threaded: Optional[bool] = None) -> None:
        self.fd = fd
        self._closed = threading.Event()
        self._chunks: "Optional[queue.Queue[bytes]]" = None
        if os.name == "nt" if threaded is None else threaded:
            self._chunks = queue.Queue(maxsize=4)
            threading.Thread(target=self._pump, name="gitgraph-log-reader", daemon=True).start()

    def _pump(self) -> None:
        assert self._chunks is not None
        while not self._closed.is_set():
            try:
                chunk = os.read(self.fd, 1 << 16)
            except OSError:
                chunk = b""
            while not self._closed.is_set():
                try:
                    self._chunks.put(chunk, timeout=0.5)
                    break
                except queue.Full:
                    continue
            if not chunk:
                return

    def read(self, timeout: float) -> Optional[bytes]:
        if self._chunks is None:
            ready, _, _ = select.select([self.fd], [], [], timeout)
            return os.read(self.fd, 1 << 16) if ready else None
        try:
            return self._chunks.get(timeout=timeout)
        except queue.Empty:
            return None

    def close(self) -> None:
        self._closed.set()


def _close_log(proc, reader: Optional[_PipeReader]) -> None:
    if reader is not None:
        reader.close()
    if proc.poll() is None:
        proc.kill()
    proc.wait()
    proc.stdout.close()


def _repo_name(path: str) -> str:
    trimmed = path.rstrip("/\\")
    name = os.path.basename(trimmed)
    if name == ".git":  # started from inside a work tree's .git directory
        name = os.path.basename(os.path.dirname(trimmed))
    return name or path


def _arg(q: Dict[str, List[str]], key: str) -> str:
    return (q.get(key) or [""])[-1]


def _flag(q: Dict[str, List[str]], key: str, default: bool) -> bool:
    vals = q.get(key)
    if not vals:
        return default
    return vals[-1] not in ("0", "false", "no", "")


class Handler(BaseHTTPRequestHandler):
    server: GitGraphServer
    server_version = "gitgraph/" + __version__
    protocol_version = "HTTP/1.0"
    timeout = 15  # for reading the request; idle connections must not pin threads

    def parse_request(self) -> bool:
        ok = super().parse_request()
        # Responses may legitimately block for long (event stream, a paused
        # history stream), so the read timeout ends with the request.
        self.connection.settimeout(None)
        return ok

    def log_message(self, fmt: str, *args: object) -> None:  # noqa: D401 - stdlib signature
        if self.server.verbose:
            super().log_message(fmt, *args)

    # ---- helpers -------------------------------------------------------
    def _headers(self, status: int, ctype: str, length: Optional[int] = None,
                 extra: Optional[Dict[str, str]] = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        for name, value in (extra or {}).items():
            self.send_header(name, value)
        if length is not None:
            self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", CSP)
        self.end_headers()

    def _send(self, status: int, body: bytes, ctype: str, extra: Optional[Dict[str, str]] = None) -> None:
        self._headers(status, ctype, len(body), extra)
        try:
            self.wfile.write(body)
        except ConnectionError:  # broken pipe / reset / aborted (Windows)
            pass

    def _json(self, obj: object, status: int = 200) -> None:
        self._send(status, json.dumps(obj, separators=(",", ":")).encode("utf-8"), "application/json")

    def _error(self, status: int, message: str) -> None:
        self._json({"error": message}, status)

    def _refuse(self, status: int, message: str) -> None:
        """Refuse a request with a body, after reading the body (at most MAX_BODY).

        Closing a socket with unread data makes Windows reset the connection, and
        the client may then lose the answer.
        """
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if 0 < length <= MAX_BODY:
            try:
                self.rfile.read(length)
            except OSError:
                pass
        self._error(status, message)

    # ---- routing -------------------------------------------------------
    def do_GET(self) -> None:  # noqa: N802 - stdlib name
        srv = self.server
        if self.headers.get("Host", "") not in srv.allowed_hosts:
            self._error(403, "forbidden host")
            return
        parts = urlsplit(self.path)
        if parts.path.startswith("/open/"):
            if srv.redeem_launch_code(parts.path[len("/open/"):]):
                self.send_response(302)
                tab = "tab=1" in parts.query.split("&")
                # an app window shows the tab shell; a tab of the shell shows the graph
                if tab:
                    target = "?framed=1"
                elif srv.app_mode:
                    target = "shell.html"
                else:  # e.g. --screenshot passes its page options along
                    target = ("?" + parts.query) if parts.query else ""
                self.send_header("Location", "/%s/%s" % (srv.token, target))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Referrer-Policy", "no-referrer")
                self.end_headers()
            else:
                self._error(404, "this launch link was already used; run gitgraph again")
            return
        prefix = "/%s/" % srv.token
        if not parts.path.startswith(prefix):
            self._error(404, "not found")
            return
        srv.lifetime.touch()
        route = parts.path[len(prefix):]
        q = parse_qs(parts.query)
        try:
            if route in STATIC:
                fname, ctype = STATIC[route]
                self._send(200, srv.static(fname), ctype)
            elif route == "api/meta":
                self._meta()
            elif route == "api/log":
                self._log(q)
            elif route == "api/commit":
                self._commit(q)
            elif route == "api/files":
                self._files(q)
            elif route == "api/avatar":
                self._avatar(q)
            elif route == "api/events":
                self._events()
            elif route == "api/status":
                self._json(gitops.status(srv.repo))
            elif route == "api/diff":
                self._json(gitops.commit_diff(srv.repo, _arg(q, "sha"), _arg(q, "path"), _arg(q, "from") or None))
            elif route == "api/wdiff":
                self._json(gitops.worktree_diff(srv.repo, _arg(q, "path")))
            elif route == "api/prefs":
                from .browser import load_prefs
                self._json(load_prefs())
            else:
                self._error(404, "not found")
        except ValueError as exc:
            self._error(400, str(exc))
        except gitops.OpError as exc:
            self._error(exc.status, str(exc))
        except gitdata.GitError as exc:
            self._error(500, str(exc))
        except ConnectionError:  # broken pipe / reset / aborted (Windows)
            pass

    def do_POST(self) -> None:  # noqa: N802 - stdlib name
        srv = self.server
        if self.headers.get("Host", "") not in srv.allowed_hosts:
            self._refuse(403, "forbidden host")
            return
        parts = urlsplit(self.path)
        if parts.path in ("/join/hello", "/join/tab"):
            self._join(parts.path)
            return
        prefix = "/%s/" % srv.token
        if not parts.path.startswith(prefix):
            self._refuse(404, "not found")
            return
        route = parts.path[len(prefix):]
        if route == "api/bye":  # a beacon: plain text, no body
            srv.lifetime.bye(_page_id(parse_qs(parts.query)))
            self._send(204, b"", "text/plain")
            return
        if route not in ("api/git", "api/prefs", "api/visibility"):
            self._refuse(404, "not found")
            return
        # Writes: only from our own page (exact Origin) and only as JSON, which
        # a cross-site form or a no-cors fetch cannot send.
        origin = self.headers.get("Origin", "")
        if origin not in ("http://%s" % h for h in srv.allowed_hosts):
            self._refuse(403, "forbidden origin")
            return
        if not self.headers.get("Content-Type", "").startswith("application/json"):
            self._refuse(415, "expected JSON")
            return
        srv.lifetime.touch()
        try:
            body = self._read_json()
            if route == "api/prefs":
                from .browser import save_prefs
                self._json(save_prefs(body))
            elif route == "api/visibility":
                page = str(body.get("page") or "")
                if not _PAGE_RE.fullmatch(page):
                    raise ValueError("bad page id")
                seq = body.get("seq")
                srv.watcher.set_visible(page, bool(body.get("visible")),
                                        seq if isinstance(seq, int) and not isinstance(seq, bool) else None)
                self._send(204, b"", "text/plain")
            else:
                self._git(body)
        except ValueError as exc:
            self._error(400, str(exc))
        except gitops.OpError as exc:
            self._error(exc.status, str(exc))
        except gitdata.GitError as exc:
            self._error(500, str(exc))
        except ConnectionError:
            pass

    def _read_json(self) -> Dict[str, object]:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise ValueError("bad length") from None
        if length <= 0 or length > MAX_BODY:
            raise ValueError("bad length")
        try:
            body = json.loads(self.rfile.read(length).decode("utf-8", "surrogatepass"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ValueError("bad JSON") from None
        if not isinstance(body, dict):
            raise ValueError("bad JSON")
        return body

    def _git(self, body: Dict[str, object]) -> None:
        srv = self.server
        op = body.get("op")
        sel = body.get("selected") or []
        seen = body.get("seen") or []
        if op == "open":
            self._json(gitops.open_file(srv.repo, str(body.get("path") or "")))
            return
        lock = gitops.repo_lock(srv.repo)
        if not lock.acquire(blocking=False):
            raise gitops.OpError("another git operation is still running", 409)
        try:
            if op == "commit":
                result = gitops.commit(srv.repo, sel, seen, str(body.get("message") or ""))  # type: ignore[arg-type]
            elif op == "push":
                result = gitops.push(srv.repo)
            elif op == "fetch":
                result = gitops.fetch(srv.repo)
            elif op == "pull":
                result = gitops.pull(srv.repo)
            elif op == "stash":
                result = gitops.stash(srv.repo, sel, seen, str(body.get("message") or ""))  # type: ignore[arg-type]
            elif op == "discard":
                result = gitops.discard(srv.repo, sel, seen)  # type: ignore[arg-type]
            elif op == "checkout":
                ref = body.get("ref")
                sha = body.get("sha")
                result = gitops.checkout(srv.repo, ref if isinstance(ref, str) else None,
                                         sha if isinstance(sha, str) else None)
            else:
                raise ValueError("unknown operation")
        finally:
            lock.release()
        self._json(result)

    def _join(self, path: str) -> None:
        srv = self.server
        # only another gitgraph process calls this, never a page
        if self.headers.get("Origin") or not srv.app_mode:
            self._error(403, "forbidden")
            return
        try:
            body = self._read_json()
        except ValueError as exc:
            self._error(400, str(exc))
            return
        if path == "/join/hello":
            self._json(srv.join_hello(str(body.get("nonce") or "")[:200]))
        elif srv.join_tab(str(body.get("challenge") or ""), str(body.get("auth") or ""), str(body.get("url") or "")):
            self._send(204, b"", "text/plain")
        else:
            self._error(403, "join refused")

    def _meta(self) -> None:
        srv = self.server
        self._json(srv.take_first_meta() or srv.meta())

    def _log(self, q: Dict[str, List[str]]) -> None:
        srv = self.server
        order = (q.get("order") or [srv.defaults["order"]])[-1]
        scope = (q.get("scope") or [srv.defaults["scope"]])[-1]
        wanted = q.get("ref") or []
        if scope == "refs":
            # names the page got from api/meta: checked against git's own list (cached)
            if not wanted or not srv.known_refs(wanted):
                bad = [r for r in wanted if r not in srv._known_refs]
                raise ValueError("unknown ref: %s" % (bad or wanted or ["(none)"])[0])
        try:
            max_count = int((q.get("max") or [str(srv.defaults["maxCount"])])[-1])
        except ValueError:
            raise ValueError("bad max") from None
        # no need to ask whether HEAD exists: log_args passes --ignore-missing
        args = gitdata.log_args(
            order=order,
            scope=scope,
            refs=wanted,
            remotes=_flag(q, "remotes", bool(srv.defaults["remotes"])),
            tags=_flag(q, "tags", bool(srv.defaults["tags"])),
            max_count=max(0, max_count),
        )
        if not args:
            self._headers(200, "text/plain; charset=utf-8")
            self.wfile.write(b"\x1eEND\t0\n")
            return
        signature = (q.get("initial") or [""])[-1]
        prepared = srv.take_first_log(signature, args) if signature else None
        if prepared:
            proc, reader, prefix, eof = prepared
        else:
            try:
                proc = gitdata.start_log(srv.repo, args)
            except OSError as exc:
                raise gitdata.GitError("cannot run git: %s" % exc) from exc
            reader = prefix = None
            eof = False
        sock = self.connection
        try:
            self._headers(200, "text/plain; charset=utf-8")
            if prefix is not None:
                while True:
                    data = prefix.read(1 << 16)
                    if not data:
                        break
                    self.wfile.write(data)
            # Notice a client that went away even while git is still walking
            # history and has not written anything yet (then git is killed).
            if reader is None:
                reader = _PipeReader(proc.stdout.fileno())
            while not eof:
                chunk = reader.read(1.0)
                if chunk is None:  # nothing from git yet
                    if _client_gone(sock):
                        return
                    continue
                if not chunk:
                    break
                self.wfile.write(chunk)
            rc = proc.wait()
            self.wfile.write(b"\x1eEND\t%d\n" % rc)
        finally:
            _close_log(proc, reader)
            if prefix is not None:
                prefix.close()

    def _commit(self, q: Dict[str, List[str]]) -> None:
        sha = (q.get("sha") or [""])[-1]
        self._json(gitdata.commit_details(self.server.repo, sha))

    def _avatar(self, q: Dict[str, List[str]]) -> None:
        service = self.server.avatar_service()
        email = (q.get("email") or [""])[-1]
        sha = (q.get("sha") or [""])[-1] or None
        if sha is not None and not gitdata.is_sha(sha):
            raise ValueError("bad commit id")
        found = service.get(email, sha) if service is not None else None
        if not found:
            retry_s = service.retry_after(email) if service is not None else 0.0
            if retry_s > 0:  # the host could not be asked right now: the page asks again later
                self._send(503, b"", "text/plain", {"Retry-After": str(int(retry_s) + 1)})
                return
            self._send(204, b"", "text/plain")  # "no picture" is a normal answer, not an error
            return
        data, ctype = found
        self._send(200, data, ctype)

    def _files(self, q: Dict[str, List[str]]) -> None:
        sha = (q.get("sha") or [""])[-1]
        self._json(gitdata.commit_files(self.server.repo, sha))

    def _events(self) -> None:
        srv = self.server
        self._headers(200, "text/event-stream")
        qs = parse_qs(urlsplit(self.path).query)
        sub = srv.events.subscribe(framed=_flag(qs, "framed", False))
        page = _page_id(qs)
        srv.lifetime.connect(page)
        sock: socket.socket = self.connection
        last_ping = time.monotonic()
        try:
            self.wfile.write(b"retry: 1000\nevent: hello\ndata: %s\n\n" % srv.watcher.current().encode())
            while True:
                # The page never sends anything after the request, so the socket
                # becoming readable means EOF: the window was closed.
                readable, _, _ = select.select([sock], [], [], 0.5)
                if readable:
                    try:
                        if not sock.recv(4096):  # stray bytes are discarded
                            return
                    except OSError:
                        return
                try:
                    msg = sub.get_nowait()
                except queue.Empty:
                    msg = None
                if msg is not None:
                    self.wfile.write(msg.encode("utf-8"))
                elif time.monotonic() - last_ping > 15:
                    self.wfile.write(b": ping\n\n")
                    last_ping = time.monotonic()
        except OSError:
            return
        finally:
            srv.events.unsubscribe(sub)
            srv.watcher.set_visible(page, True)
            srv.lifetime.disconnect(page)
