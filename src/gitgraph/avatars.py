"""Author pictures from the repository's own host (GitHub or GitLab), no setup.

* GitHub: ``…@users.noreply.github.com`` emails map straight to an avatar
  URL. Other emails are resolved through the public REST API (one request
  per author, cached); a token is used only if one is already around
  (``GITHUB_TOKEN`` / ``GH_TOKEN`` or a logged-in ``gh`` CLI).
* GitLab (gitlab.com or self-hosted): GitLab is asked who wrote the commit
  (GraphQL), which matches the commit email against all of a user's verified
  emails, like GitLab's own pages. Private projects need a token the user
  already has (``GITLAB_TOKEN`` or a ``glab auth login`` for that server).
  The token's owner (you) is recognised by any of their verified emails and
  gets their own profile picture, even for commits not pushed yet.
  For others, the commit asked about is the author's newest pushed non-merge commit
  (GitLab cannot know local-only commits). If GitLab cannot answer, the
  ``/api/v4/avatar`` lookup is used, which only knows public profile emails. Gravatar answers are ignored: only
  pictures people uploaded to the host.

Nothing else is ever contacted: other hosts and failures (offline, private
instance, rate limit) simply keep the initials. Results, including misses,
are cached on disk so each author costs at most one lookup per week. The
cache is capped at CACHE_MAX_BYTES and one run makes at most
SESSION_MAX_LOOKUPS lookups, so a repository with thousands of contributors
cannot fill the disk or download a lot.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Dict, Optional, Tuple

from . import __version__, gitdata

HIT_TTL_S = 7 * 24 * 3600
MISS_TTL_S = 24 * 3600
# Bumped when lookups find more pictures than before: "no picture" answers of older
# versions are then asked again instead of being trusted for MISS_TTL_S.
LOOKUP_VERSION = 4
MAX_BYTES = 512 * 1024  # one picture
CACHE_MAX_BYTES = 20 * 1024 * 1024  # whole avatar cache on disk (least recently used go first)
SESSION_MAX_LOOKUPS = 300  # network lookups per gitgraph run, however many authors a repo has
TIMEOUT_S = 6.0
GRAPHQL_TIMEOUT_S = 15.0  # GitLab resolves the commit through Gitaly: slower on big repositories
RETRY_S = 120.0  # after network trouble, ask again this much later (not remembered on disk)
IMAGE_TYPES = {"image/png", "image/jpeg", "image/gif", "image/webp"}  # no SVG
_USER_AGENT = "gitgraph/%s (+https://github.com/edoardopanichi/gitgraph)" % __version__
_NOREPLY = re.compile(r"^(?:(\d+)\+)?([A-Za-z0-9-]+)@users\.noreply\.github\.com$", re.I)
_GRAVATAR = re.compile(r"(^|\.)gravatar\.com$", re.I)


def _debug(msg: str) -> None:
    """GITGRAPH_DEBUG=1 explains why an author shows initials instead of a picture."""
    if os.environ.get("GITGRAPH_DEBUG"):
        sys.stderr.write("gitgraph avatars: %s\n" % msg)


class _NoAnswer(Exception):
    """The host could not be asked (rate limit, nothing to ask about): don't cache a miss."""


def parse_remote(url: str) -> Optional[Dict[str, str]]:
    """Recognise GitHub / GitLab remotes: ``{kind, base, path}`` or None."""
    url = url.strip()
    m = re.match(r"^(?:ssh://)?[^@/]+@([^:/]+)(?::\d+)?[:/](.+?)(?:\.git)?/?$", url)  # git@host:path, ssh://git@host:port/path
    if not m:
        m = re.match(r"^https?://(?:[^@/]+@)?([^/:]+)(?::\d+)?/(.+?)(?:\.git)?/?$", url)
    if not m:
        return None
    host, path = m.group(1).lower(), m.group(2).strip("/")
    # github.com, plus ~/.ssh/config aliases such as github.com-work (several accounts)
    if host in ("www.github.com", "ssh.github.com") or host == "github.com" or host.startswith("github.com-"):
        parts = path.split("/")
        if len(parts) != 2:
            return None
        return {"kind": "github", "base": "https://api.github.com", "path": path}
    if any("gitlab" in label for label in host.split(".")):  # gitlab.com, gitlab.example.org, x.gitlab.host
        return {"kind": "gitlab", "base": "https://" + host, "path": path}
    return None


def detect_host(repo: str) -> Optional[Dict[str, str]]:
    """The GitHub/GitLab host of ``origin`` (or of the first remote)."""
    try:
        names = gitdata.run_git(repo, ["remote"], timeout_s=5).decode("utf-8", "replace").split()
    except gitdata.GitError:
        return None
    for name in (["origin"] if "origin" in names else []) + [n for n in names if n != "origin"]:
        try:
            url = gitdata.run_git(repo, ["remote", "get-url", name], timeout_s=5).decode("utf-8", "replace")
        except gitdata.GitError:
            continue
        info = parse_remote(url)
        if info:
            return info
    return None


def _github_token() -> Optional[str]:
    """A token the user already has; never asks for one."""
    for var in ("GITHUB_TOKEN", "GH_TOKEN"):
        if os.environ.get(var):
            return os.environ[var]
    gh = shutil.which("gh")
    if not gh:
        return None
    try:
        out = subprocess.run([gh, "auth", "token"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             stdin=subprocess.DEVNULL, timeout=3, **gitdata._POPEN_FLAGS)
    except (OSError, subprocess.SubprocessError):
        return None
    token = out.stdout.decode("ascii", "ignore").strip()
    return token if out.returncode == 0 and token else None


_GITLAB_TOKEN_VARS = ("GITLAB_TOKEN", "GITLAB_ACCESS_TOKEN", "OAUTH_TOKEN")  # the ones glab reads


def _gitlab_token(api_host: str) -> Optional[str]:
    """A token the user already has for this GitLab server; never asks for one.

    ``$GITLAB_TOKEN`` (or glab's other variables) is used only when ``$GITLAB_HOST``
    is unset or names this server, so a token is never sent to another server.
    Otherwise the token of a ``glab auth login`` for this server, if any.
    """
    api_host = api_host.lower()
    wanted = os.environ.get("GITLAB_HOST") or os.environ.get("GL_HOST") or ""
    wanted = urllib.parse.urlsplit(wanted if "//" in wanted else "//" + wanted).hostname or ""
    if not wanted or wanted.lower() == api_host:
        for var in _GITLAB_TOKEN_VARS:
            if os.environ.get(var):
                return os.environ[var]
    glab = shutil.which("glab")
    if not glab:
        return None
    # without the variables, glab would report them for any --host
    env = {k: v for k, v in os.environ.items() if k not in _GITLAB_TOKEN_VARS}
    try:
        out = subprocess.run([glab, "config", "get", "token", "--host", api_host], stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, timeout=3, env=env,
                             **gitdata._POPEN_FLAGS)
    except (OSError, subprocess.SubprocessError):
        return None
    token = out.stdout.decode("ascii", "ignore").strip()
    return token if out.returncode == 0 and token else None


_COMMIT_AUTHOR_QUERY = (
    "query($project: ID!, $sha: String!) { project(fullPath: $project) { repository {"
    " tree(ref: $sha) { lastCommit { sha authorEmail author { avatarUrl } } } } } }"
)


class AvatarService:
    """Looks up and caches author pictures. Thread-safe; ``get`` may block on the network."""

    def __init__(self, host: Dict[str, str], cache_dir: str, token: Optional[str] = None,
                 opener=None, repo: Optional[str] = None) -> None:
        """``token``: None finds one the user already has (env, gh/glab login) on first use;
        "" means no token. ``repo``: the local repository, used to pick a pushed commit
        of the author for GitLab."""
        self.host = host
        self.repo = repo
        self.cache_dir = os.path.join(cache_dir, "avatars")
        self._token = token
        self._token_checked = token is not None
        self._open = opener or urllib.request.urlopen
        self._lock = threading.Lock()
        self._inflight: Dict[str, threading.Event] = {}
        self._api_blocked_until = 0.0
        self._session_miss: Dict[str, float] = {}  # network trouble: retry in a while, don't persist
        self._lookups = 0
        self._since_prune = -1  # bytes written since the last size check (-1: never checked)
        self.max_cache_bytes = CACHE_MAX_BYTES
        self.max_lookups = SESSION_MAX_LOOKUPS
        self._net = threading.Semaphore(3)  # be polite to the host
        self._me: Optional[Tuple[frozenset, Optional[str]]] = None  # token owner: (emails, avatar URL)
        self._me_lock = threading.Lock()

    # ---- cache ---------------------------------------------------------
    def _key(self, email: str) -> str:
        raw = "%s|%s|%s" % (self.host["kind"], self.host["base"], email.lower())
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def _paths(self, key: str) -> Tuple[str, str]:
        return os.path.join(self.cache_dir, key + ".img"), os.path.join(self.cache_dir, key + ".json")

    def _cached(self, key: str) -> Optional[Tuple[Optional[bytes], str]]:
        img, meta = self._paths(key)
        try:
            with open(meta, "r", encoding="utf-8") as fh:
                info = json.load(fh)
        except (OSError, ValueError):
            return None
        age = time.time() - float(info.get("t", 0))
        if info.get("type"):
            if age > HIT_TTL_S:
                return None
            try:
                with open(img, "rb") as fh:
                    data = fh.read()
                os.utime(img)  # recently used: kept longest when the cache is pruned
                return data, info["type"]
            except OSError:
                return None
        if age > MISS_TTL_S or info.get("m") != LOOKUP_VERSION:
            return None
        if not info.get("auth") and self._host_token():
            return None  # answered without a token; one is there now (e.g. after glab auth login)
        return None, ""

    def _store(self, key: str, data: Optional[bytes], ctype: str) -> None:
        try:
            os.makedirs(self.cache_dir, exist_ok=True)
            img, meta = self._paths(key)
            if data is not None:
                tmp = img + ".tmp%d" % threading.get_ident()
                with open(tmp, "wb") as fh:
                    fh.write(data)
                os.replace(tmp, img)
            tmp = meta + ".tmp%d" % threading.get_ident()
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({"t": time.time(), "type": ctype if data is not None else "",
                           "m": LOOKUP_VERSION, "auth": bool(self._token)}, fh)
            os.replace(tmp, meta)
        except OSError:
            return  # a read-only cache only costs repeated lookups
        with self._lock:
            if self._since_prune >= 0:
                self._since_prune += len(data or b"") + 64
            due = self._since_prune < 0 or self._since_prune > self.max_cache_bytes // 20
            if due:
                self._since_prune = 0
        if due:
            self.prune()

    def prune(self) -> None:
        """Keep the cache under max_cache_bytes by dropping the least recently used entries
        (an entry is a picture and its metadata, or just the metadata of a "no picture")."""
        try:
            names = os.listdir(self.cache_dir)
        except OSError:
            return
        entries: Dict[str, list] = {}  # key -> [mtime, size, paths]
        total = 0
        for name in names:
            path = os.path.join(self.cache_dir, name)
            try:
                st = os.stat(path)
            except OSError:
                continue
            total += st.st_size
            e = entries.setdefault(name.split(".", 1)[0], [0.0, 0, []])
            e[0] = max(e[0], st.st_mtime)
            e[1] += st.st_size
            e[2].append(path)
        if total <= self.max_cache_bytes:
            return
        target = int(self.max_cache_bytes * 0.8)
        for mtime, size, paths in sorted(entries.values(), key=lambda e: e[0]):
            if total <= target:
                break
            for path in paths:
                try:
                    os.remove(path)
                except OSError:
                    pass
            total -= size

    # ---- network -------------------------------------------------------
    def _request(self, url: str, headers: Optional[Dict[str, str]] = None, max_bytes: int = MAX_BYTES,
                 body: Optional[bytes] = None, timeout_s: float = TIMEOUT_S):
        req = urllib.request.Request(url, data=body, headers=dict({"User-Agent": _USER_AGENT}, **(headers or {})))
        with self._net:
            with self._open(req, timeout=timeout_s) as res:
                data = res.read(max_bytes + 1)
                if len(data) > max_bytes:
                    raise ValueError("response too large")
                ctype = (res.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                return data, ctype, res.headers

    def _host_token(self) -> Optional[str]:
        if not self._token_checked:
            if self.host["kind"] == "github":
                self._token = _github_token()
            else:
                self._token = _gitlab_token(urllib.parse.urlsplit(self.host["base"]).hostname or "")
            self._token_checked = True
        return self._token or None

    def _auth(self, url: str) -> Dict[str, str]:
        """The token header, only for requests to the host's own server."""
        token = self._host_token()
        same = urllib.parse.urlsplit(url).netloc.lower() == urllib.parse.urlsplit(self.host["base"]).netloc.lower()
        return {"Authorization": "Bearer " + token} if token and same else {}

    def _download_image(self, url: str) -> Optional[Tuple[bytes, str]]:
        parts = urllib.parse.urlsplit(url)
        if parts.scheme != "https" or _GRAVATAR.search(parts.hostname or ""):
            return None
        # a private GitLab server may serve pictures only to signed-in users
        data, ctype, _ = self._request(url, self._auth(url) if self.host["kind"] == "gitlab" else None)
        if ctype not in IMAGE_TYPES or not data:
            return None
        return data, ctype

    def _github_avatar_url(self, email: str, sha: Optional[str]) -> Optional[str]:
        m = _NOREPLY.match(email)
        if m:
            uid, login = m.group(1), m.group(2)
            if uid:
                return "https://avatars.githubusercontent.com/u/%s?s=80&v=4" % uid
            return "https://github.com/%s.png?size=80" % urllib.parse.quote(login)
        if not sha or time.time() < self._api_blocked_until:
            raise _NoAnswer()
        url = "%s/repos/%s/commits/%s" % (self.host["base"], self.host["path"], sha)
        headers = dict({"Accept": "application/vnd.github+json"}, **self._auth(url))
        try:
            data, _, _ = self._request(url, headers, max_bytes=4 * 1024 * 1024)
        except urllib.error.HTTPError as exc:
            if exc.code in (403, 429):  # rate limited: stop asking until it resets
                reset = exc.headers.get("X-RateLimit-Reset") if exc.headers else None
                try:
                    self._api_blocked_until = float(reset) if reset else time.time() + 900
                except ValueError:
                    self._api_blocked_until = time.time() + 900
            raise
        author = (json.loads(data.decode("utf-8")) or {}).get("author") or {}
        avatar = author.get("avatar_url")
        return avatar + ("&" if "?" in avatar else "?") + "s=80" if avatar else None

    def _gitlab_commit_author(self, email: str, sha: str) -> Tuple[bool, Optional[str]]:
        """Ask GitLab who wrote ``sha``: it matches the commit email against all of a
        user's verified emails, like its own web pages do. ``(answered, avatar URL)``;
        not answered (project not visible, old server, ...) means: try the email lookup."""
        url = self.host["base"] + "/api/graphql"
        body = json.dumps({"query": _COMMIT_AUTHOR_QUERY,
                           "variables": {"project": self.host["path"], "sha": sha}}).encode("utf-8")
        headers = dict({"Content-Type": "application/json", "Accept": "application/json"}, **self._auth(url))
        try:
            data, _, _ = self._request(url, headers, max_bytes=64 * 1024, body=body, timeout_s=GRAPHQL_TIMEOUT_S)
            answer = json.loads(data.decode("utf-8")) or {}
        except urllib.error.HTTPError as exc:
            if exc.code == 401 and "Authorization" in headers:
                _debug("the GitLab token was rejected (expired?): continuing without it")
                self._token = ""
            else:  # GraphQL off, blocked, overloaded...: the email lookup may still work
                _debug("%s: GitLab GraphQL unavailable (HTTP %s)" % (email, exc.code))
            return False, None
        except (urllib.error.URLError, OSError, ValueError) as exc:  # e.g. a slow server timing out
            _debug("%s: GitLab GraphQL failed (%s: %s)" % (email, type(exc).__name__, exc))
            return False, None
        if not isinstance(answer, dict):
            return False, None
        project = (answer.get("data") or {}).get("project")
        if not project:
            _debug("%s: project %s not visible%s" % (
                email, self.host["path"], "" if self._token else " (private? set GITLAB_TOKEN or run glab auth login)"))
            return False, None
        commit = ((project.get("repository") or {}).get("tree") or {}).get("lastCommit") or {}
        same = commit.get("sha") == sha or (commit.get("authorEmail") or "").lower() == email.lower()
        if not same:  # unknown to GitLab (not pushed), or an empty commit: GitLab names another
            _debug("%s: GitLab does not know commit %s" % (email, sha[:12]))
            return False, None
        avatar = (commit.get("author") or {}).get("avatarUrl")
        if not avatar:
            return True, None  # GitLab knows no user with this email
        return True, urllib.parse.urljoin(self.host["base"] + "/", avatar)

    def _pushed_commit(self, email: str) -> Optional[str]:
        """The author's newest non-merge commit on a remote-tracking branch: one GitLab
        knows (the commit shown may be local only) and that GitLab attributes to them."""
        if not self.repo:
            return None
        try:
            out = gitdata.run_git(self.repo, ["log", "--remotes", "--no-merges", "-1", "--format=%H",
                                              "--fixed-strings", "--regexp-ignore-case",
                                              "--author=<%s>" % email], timeout_s=10)
        except (gitdata.GitError, OSError, subprocess.SubprocessError):
            return None
        sha = out.decode("ascii", "ignore").strip()
        return sha if gitdata.is_sha(sha) else None

    def _gitlab_me(self) -> Tuple[frozenset, Optional[str]]:
        """The token owner's verified emails and avatar URL (asked once per run)."""
        with self._me_lock:
            if self._me is not None:
                return self._me
            emails: set = set()
            avatar = None
            if self._host_token():
                try:
                    url = self.host["base"] + "/api/v4/user"
                    data, _, _ = self._request(url, dict({"Accept": "application/json"}, **self._auth(url)),
                                               max_bytes=64 * 1024)
                    user = json.loads(data.decode("utf-8")) or {}
                    # email: the primary email, verified by GitLab; the others may be blank
                    emails.update(user.get(k) or "" for k in ("email", "commit_email", "public_email"))
                    avatar = user.get("avatar_url") or None
                    url = self.host["base"] + "/api/v4/user/emails"
                    data, _, _ = self._request(url, dict({"Accept": "application/json"}, **self._auth(url)),
                                               max_bytes=64 * 1024)
                    extra = json.loads(data.decode("utf-8")) or []
                    if isinstance(extra, list):
                        emails.update(e.get("email") or "" for e in extra
                                      if isinstance(e, dict) and e.get("confirmed_at"))
                except urllib.error.HTTPError as exc:
                    if exc.code == 401:
                        _debug("the GitLab token was rejected (expired?): continuing without it")
                        self._token = ""
                    else:
                        _debug("could not ask GitLab who the token belongs to (HTTP %s)" % exc.code)
                except (urllib.error.URLError, OSError, ValueError, AttributeError) as exc:
                    _debug("could not ask GitLab who the token belongs to (%s)" % type(exc).__name__)
            self._me = (frozenset(e.strip().lower() for e in emails if e and "@" in e), avatar)
            return self._me

    def _gitlab_avatar_url(self, email: str, sha: Optional[str] = None) -> Optional[str]:
        my_emails, my_avatar = self._gitlab_me()
        if email.lower() in my_emails:  # you: no need to find a commit GitLab knows
            return urllib.parse.urljoin(self.host["base"] + "/", my_avatar) if my_avatar else None
        shas = []
        for candidate in (self._pushed_commit(email), sha):
            if candidate and candidate not in shas:
                shas.append(candidate)
        for candidate in shas:
            answered, avatar = self._gitlab_commit_author(email, candidate)
            if answered:
                return avatar
        # only matches a user's public profile email
        url = "%s/api/v4/avatar?%s" % (self.host["base"], urllib.parse.urlencode({"email": email, "size": 80}))
        data, ctype, _ = self._request(url, dict({"Accept": "application/json"}, **self._auth(url)),
                                       max_bytes=64 * 1024)
        avatar = (json.loads(data.decode("utf-8")) or {}).get("avatar_url")
        if not avatar:
            return None
        return urllib.parse.urljoin(self.host["base"] + "/", avatar)

    def _lookup(self, email: str, sha: Optional[str]) -> Optional[Tuple[bytes, str]]:
        if self.host["kind"] == "github":
            url = self._github_avatar_url(email, sha)
        else:
            url = self._gitlab_avatar_url(email, sha)
        return self._download_image(url) if url else None

    # ---- public --------------------------------------------------------
    def retry_after(self, email: str) -> float:
        """Seconds until ``email`` may be looked up again after network trouble (0: it was
        a real answer, the picture or "no picture")."""
        until = self._session_miss.get(self._key((email or "").strip()), 0.0)
        return max(0.0, until - time.time())

    def get(self, email: str, sha: Optional[str] = None) -> Optional[Tuple[bytes, str]]:
        """``(image bytes, content type)`` for the author, or None (show initials)."""
        email = (email or "").strip()
        if not email or len(email) > 254 or "@" not in email:
            return None
        key = self._key(email)
        while True:
            cached = self._cached(key)
            if cached is not None:
                data, ctype = cached
                return (data, ctype) if data is not None else None
            with self._lock:
                waiter = self._inflight.get(key)
                if waiter is None:
                    self._inflight[key] = threading.Event()
                    break
            waiter.wait(TIMEOUT_S * 3)  # someone else is fetching this author
        try:
            if time.time() < self._session_miss.get(key, 0):
                return None
            with self._lock:
                if self._lookups >= self.max_lookups:
                    return None  # this run's budget is spent: initials (not remembered)
                self._lookups += 1
            try:
                result = self._lookup(email, sha)
            except urllib.error.HTTPError as exc:
                _debug("%s: HTTP %s from %s" % (email, exc.code, exc.geturl() if hasattr(exc, "geturl") else "?"))
                if exc.code == 404 and self.host["kind"] == "gitlab":
                    result = None  # GitLab: no such user, a real answer
                else:  # rate limits, private instance...: not an answer
                    self._session_miss[key] = time.time() + RETRY_S
                    return None
            except _NoAnswer:
                _debug("%s: not asked (no commit to look up, or rate limited)" % email)
                return None
            except (urllib.error.URLError, OSError, ValueError) as exc:
                _debug("%s: %s: %s" % (email, type(exc).__name__, exc))
                self._session_miss[key] = time.time() + RETRY_S  # offline or similar
                return None
            if not result:
                _debug("%s: the host has no picture for this author" % email)
            self._store(key, result[0] if result else None, result[1] if result else "")
            return result
        finally:
            with self._lock:
                event = self._inflight.pop(key, None)
            if event is not None:
                event.set()
