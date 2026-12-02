"""Everything that talks to git.

All git calls go through :func:`git_cmd` so that the same safety options
(no pager, no signature output, UTF-8 output, no optional locks) apply
everywhere. Inputs that reach the git command line are validated here:
commit ids must be hex, ref names must come from ``git for-each-ref``.
"""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

#: One commit per line, fields separated by the ASCII unit separator.
#: Fields: sha, parent shas, committer time, author time, author, email, subject.
LOG_FIELDS = ("%H", "%P", "%ct", "%at", "%aN", "%aE", "%s")
LOG_FORMAT = "%x1f".join(LOG_FIELDS)

SHA_RE = re.compile(r"^[0-9a-fA-F]{4,64}$")
ORDERS = ("date", "topo")
MAX_FILES = 3000

_GIT_ENV = {
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_OPTIONAL_LOCKS": "0",
    "GIT_PAGER": "cat",
    "LC_ALL": "C",
    # partial clones: never fetch missing objects over the network (git >= 2.44)
    "GIT_NO_LAZY_FETCH": "1",
    # git flushes stdout after every commit when it is a pipe: ~80,000 tiny writes for
    # git/git, which the page then receives as ~30,000 network reads (twice the load time).
    # Every caller reads to EOF, so full stdio blocks change nothing else.
    "GIT_FLUSH": "0",
}
# Config overrides that would otherwise change the machine-readable output.
_GIT_CONFIG = (
    "-c", "log.showSignature=false",
    "-c", "color.ui=never",
    "-c", "core.quotePath=false",
)


class GitError(RuntimeError):
    """A git command failed; the message is git's stderr."""


# Windows: the server runs detached (no console); without this flag every git
# call would flash a console window.
_POPEN_FLAGS = {"creationflags": 0x08000000} if os.name == "nt" else {}  # CREATE_NO_WINDOW


def _env() -> Dict[str, str]:
    env = dict(os.environ)
    env.update(_GIT_ENV)
    return env


def git_cmd(repo: str, args: Sequence[str]) -> List[str]:
    """Return the argv for running ``git args`` inside ``repo``."""
    return ["git", "-C", repo, *_GIT_CONFIG, *args]


def run_git(repo: str, args: Sequence[str], timeout_s: float = 30.0, stdin: Optional[bytes] = None) -> bytes:
    """Run git and return stdout; raise :class:`GitError` on failure."""
    try:
        proc = subprocess.run(
            git_cmd(repo, args),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            input=stdin if stdin is not None else b"",
            env=_env(),
            timeout=timeout_s,
            **_POPEN_FLAGS,
        )
    except FileNotFoundError as exc:
        raise GitError("git executable not found on PATH") from exc
    except subprocess.TimeoutExpired as exc:
        raise GitError("git %s timed out" % args[0]) from exc
    if proc.returncode != 0:
        msg = proc.stderr.decode("utf-8", "replace").strip()
        raise GitError(msg or "git %s failed" % args[0])
    return proc.stdout


def find_repo(path: str) -> str:
    """Return the work tree root (or the git dir of a bare repo) for ``path``."""
    if not os.path.isdir(path):
        raise GitError("not a directory: %s" % path)
    # One git call in the usual cases. git 2.24 prints only two lines for a bare repo or
    # from inside .git; newer git fails on --show-toplevel there: then the two-call path.
    try:
        out = run_git(path, ["rev-parse", "--is-bare-repository", "--absolute-git-dir", "--show-toplevel"])
    except GitError:
        out = None
    if out is not None:
        lines = out.decode("utf-8", "replace").split("\n")  # paths may end in spaces: no strip()
        if lines and lines[-1] == "":
            lines.pop()
        bare = lines[0].strip() if lines else ""
        git_dir = os.path.normpath(lines[1].rstrip("\r")) if len(lines) >= 2 and lines[1] else ""
        if git_dir and len(lines) == 3 and bare == "false" and lines[2].rstrip("\r"):
            return os.path.normpath(lines[2].rstrip("\r"))  # git prints C:/x/y on Windows
        if git_dir and len(lines) == 2 and bare in ("true", "false"):
            return git_dir  # a bare repo, or run from inside the .git directory of a work tree
    return _find_repo_slow(path)


def _find_repo_slow(path: str) -> str:
    out = run_git(path, ["rev-parse", "--is-bare-repository", "--absolute-git-dir"])
    # git ends each value with "\n"; paths may legitimately end in spaces
    lines = out.decode("utf-8", "replace").split("\n")
    git_dir = os.path.normpath(lines[1].rstrip("\r")) if len(lines) >= 2 and lines[1] else ""
    if lines and lines[0].strip() == "true" and git_dir:
        return git_dir
    try:
        top = run_git(path, ["rev-parse", "--show-toplevel"]).decode("utf-8", "replace").rstrip("\r\n")
    except GitError:
        top = ""
    if not top and git_dir:
        # run from inside the .git directory of a work tree: read it directly
        return git_dir
    if not top:
        raise GitError("cannot find the repository root of %s" % path)
    # git prints C:/x/y on Windows; use the platform's separators
    return os.path.normpath(top)


def is_sha(value: str) -> bool:
    return bool(SHA_RE.match(value or ""))


@dataclass
class Ref:
    name: str  # display name, e.g. "main", "origin/main", "v1.0"
    full: str  # refs/heads/main
    kind: str  # "head" | "remote" | "tag"
    sha: str  # commit the ref points to (tags are peeled)

    def to_json(self) -> Dict[str, str]:
        return {"name": self.name, "full": self.full, "kind": self.kind, "sha": self.sha}


_KIND_PREFIX = (
    ("refs/heads/", "head"),
    ("refs/remotes/", "remote"),
    ("refs/tags/", "tag"),
)


def list_refs(repo: str) -> List[Ref]:
    """Branches, remote branches and tags that point (after peeling) at commits."""
    fmt = "%(objectname)%00%(*objectname)%00%(*objecttype)%00%(objecttype)%00%(refname)%00%(symref)"
    out = run_git(repo, ["for-each-ref", "--format=" + fmt, "refs/heads", "refs/remotes", "refs/tags"])
    refs: List[Ref] = []
    nested: List[str] = []  # tags of tags: %(*objectname) peels only one level
    entries = []
    for line in out.decode("utf-8", "replace").split("\n"):  # not splitlines(): U+2028 is valid in ref names
        parts = line.split("\0")
        if len(parts) != 6:
            continue
        obj, peeled, peeled_type, obj_type, full, symref = parts
        if symref:  # e.g. refs/remotes/origin/HEAD
            continue
        sha, typ = (peeled, peeled_type) if peeled else (obj, obj_type)
        if typ == "tag":
            nested.append(full)
        entries.append((full, sha, typ))
    resolved = _peel_to_commits(repo, nested) if nested else {}
    for full, sha, typ in entries:
        if typ == "tag":
            sha, typ = resolved.get(full, ""), "commit" if full in resolved else typ
        if typ != "commit":
            continue
        for prefix, kind in _KIND_PREFIX:
            if full.startswith(prefix):
                refs.append(Ref(full[len(prefix):], full, kind, sha))
                break
    return refs


def _peel_to_commits(repo: str, refnames: List[str]) -> Dict[str, str]:
    """Fully peel tag refs to commits in one git call (refs that don't end at a commit are left out)."""
    query = "".join("%s^{commit}\n" % r for r in refnames).encode("utf-8")
    out = run_git(repo, ["cat-file", "--batch-check=%(objectname) %(objecttype)"], stdin=query)
    result: Dict[str, str] = {}
    for ref, line in zip(refnames, out.decode("utf-8", "replace").split("\n")):
        parts = line.split(" ")
        if len(parts) == 2 and parts[1] == "commit" and is_sha(parts[0]):
            result[ref] = parts[0]
    return result


def head_info(repo: str) -> Dict[str, Optional[str]]:
    """Return ``{"sha": ..., "ref": "refs/heads/x" | None}``; sha is None when unborn."""
    # One call for a branch or a detached HEAD: "<sha>\nrefs/heads/x\n" or "<sha>\nHEAD\n".
    try:
        out = run_git(repo, ["rev-parse", "HEAD^{commit}", "--symbolic-full-name", "HEAD"])
    except GitError:
        out = None  # unborn (or something unusual): ask the two questions separately
    if out is not None:
        lines = out.decode("utf-8", "replace").replace("\r", "").split("\n")
        if len(lines) == 3 and lines[2] == "" and SHA_RE.match(lines[0]) and len(lines[0]) >= 40:
            if lines[1] == "HEAD":
                return {"sha": lines[0], "ref": None}
            if lines[1].startswith("refs/"):
                return {"sha": lines[0], "ref": lines[1]}
    return _head_info_slow(repo)


def _head_info_slow(repo: str) -> Dict[str, Optional[str]]:
    sha: Optional[str]
    try:
        sha = run_git(repo, ["rev-parse", "--verify", "-q", "HEAD^{commit}"]).decode().strip() or None
    except GitError:
        sha = None
    try:
        ref = run_git(repo, ["symbolic-ref", "-q", "HEAD"]).decode("utf-8", "replace").strip() or None
    except GitError:
        ref = None  # detached
    return {"sha": sha, "ref": ref}


_SHALLOW_PATH: Dict[str, str] = {}


def _shallow_path(repo: str) -> str:
    """Where ``repo`` keeps its shallow file (constant per repository; cached)."""
    path = _SHALLOW_PATH.get(repo)
    if path is None:
        out = run_git(repo, ["rev-parse", "--git-path", "shallow"], timeout_s=10).decode("utf-8", "replace")
        path = out.rstrip("\r\n")
        if not os.path.isabs(path):
            path = os.path.join(repo, path)
        _SHALLOW_PATH[repo] = path  # only successful lookups are kept
    return path


def repo_state(repo: str) -> Tuple[str, Optional[Dict[str, Optional[str]]]]:
    """``(signature, head)``: a cheap fingerprint of the drawn refs and HEAD, used to detect
    repository changes, and the :func:`head_info` it was taken from (None after an error)."""
    h = hashlib.sha1()
    head: Optional[Dict[str, Optional[str]]] = None
    try:
        # only the refs the graph draws: stash, notes etc. must not trigger reloads
        h.update(run_git(repo, ["for-each-ref", "--format=%(objectname) %(refname)",
                                "refs/heads", "refs/remotes", "refs/tags"], timeout_s=10))
        head = head_info(repo)
        h.update(("%s %s" % (head["sha"], head["ref"])).encode())
        # `fetch --unshallow` / `--deepen` change the history without moving refs
        shallow_path = _shallow_path(repo)
        if os.path.exists(shallow_path):
            with open(shallow_path, "rb") as fh:
                h.update(b"shallow:" + fh.read())
    except (GitError, OSError) as exc:  # keep the watcher alive on transient errors
        h.update(str(exc).encode())
        head = None
    return h.hexdigest(), head


def repo_signature(repo: str) -> str:
    """A cheap fingerprint of the drawn refs and HEAD, used to detect repository changes."""
    return repo_state(repo)[0]


def log_args(
    order: str = "date",
    scope: str = "all",
    refs: Iterable[str] = (),
    remotes: bool = True,
    tags: bool = True,
    has_head: bool = True,
    max_count: int = 0,
) -> List[str]:
    """Build ``git log`` arguments.

    ``scope`` is ``all`` (branches + optional remotes/tags + HEAD), ``local``
    (local branches + HEAD), ``head`` (HEAD only) or ``refs`` (the given full
    ref names, which the caller must have validated). ``has_head=False`` leaves HEAD out
    (a repository without commits); the server does not need it: all/local/head pass
    ``--ignore-missing``, which lets git skip a HEAD that does not exist yet.
    """
    if order not in ORDERS:
        raise ValueError("bad order: %r" % order)
    args = ["log", "--encoding=UTF-8", "--format=" + LOG_FORMAT, "--%s-order" % order]
    if max_count > 0:
        args.append("--max-count=%d" % max_count)
    revs: List[str] = []
    if scope in ("all", "local"):
        revs.append("--branches")
        if scope == "all" and remotes:
            revs.append("--remotes")
        if scope == "all" and tags:
            revs.append("--tags")
        if has_head:
            revs.append("HEAD")
    elif scope == "head":
        if has_head:
            revs.append("HEAD")
    elif scope == "refs":
        for r in refs:
            if not r.startswith("refs/"):
                raise ValueError("bad ref: %r" % r)
            revs.append(r)
    else:
        raise ValueError("bad scope: %r" % scope)
    if not revs:
        return []
    if scope != "refs":
        # HEAD may not exist (no commits yet): skip it instead of failing, so the caller
        # need not ask git first. Not for named refs: a vanished ref must still fail.
        args.append("--ignore-missing")
    return args + revs + ["--"]


def start_log(repo: str, args: Sequence[str]) -> "subprocess.Popen[bytes]":
    """Start ``git log`` with stdout as a pipe (caller streams and reaps it)."""
    return subprocess.Popen(
        git_cmd(repo, args),
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
        env=_env(),
        bufsize=0,
        **_POPEN_FLAGS,
    )


_DETAIL_FIELDS = ("%H", "%P", "%aN", "%aE", "%at", "%cN", "%cE", "%ct", "%B")


def commit_details(repo: str, sha: str) -> Dict[str, object]:
    """Full metadata and message of one commit."""
    if not is_sha(sha):
        raise ValueError("bad commit id")
    fmt = "%x00".join(_DETAIL_FIELDS)
    # `log -1`, not `show -s`: git 2.53 still computes a merge's diff under `show -s`,
    # which is slow on big merges and fails in a blobless clone.
    out = run_git(repo, ["log", "-1", "--encoding=UTF-8", "--format=" + fmt, sha, "--"], timeout_s=15)
    parts = out.decode("utf-8", "replace").split("\0")
    if len(parts) != len(_DETAIL_FIELDS):
        raise GitError("unexpected git show output")
    full, parents, an, ae, at, cn, ce, ct, body = parts
    return {
        "sha": full,
        "parents": parents.split(),
        "author": an,
        "email": ae,
        "authorTime": int(at or 0),
        "committer": cn,
        "committerEmail": ce,
        "commitTime": int(ct or 0),
        "message": body.rstrip("\n"),
    }


def _parse_numstat_z(data: bytes) -> List[Dict[str, object]]:
    """Parse ``--numstat -z`` output (renames use the 3-token form)."""
    toks = data.split(b"\0")
    files: List[Dict[str, object]] = []
    i = 0
    while i < len(toks):
        tok = toks[i]
        i += 1
        if not tok:
            continue
        cols = tok.split(b"\t", 2)
        if len(cols) != 3:
            continue
        added, deleted, path = cols
        entry: Dict[str, object] = {
            "added": None if added == b"-" else int(added),
            "deleted": None if deleted == b"-" else int(deleted),
        }
        if path == b"":  # rename/copy: "A\tD\t\0src\0dst\0"
            src = toks[i] if i < len(toks) else b""
            dst = toks[i + 1] if i + 1 < len(toks) else b""
            i += 2
            entry["path"] = dst.decode("utf-8", "replace")
            entry["from"] = src.decode("utf-8", "replace")
        else:
            entry["path"] = path.decode("utf-8", "replace")
        files.append(entry)
    return files


def commit_files(repo: str, sha: str) -> Dict[str, object]:
    """Files changed by ``sha`` compared to its first parent (or the empty tree)."""
    if not is_sha(sha):
        raise ValueError("bad commit id")
    parents = run_git(repo, ["log", "-1", "--format=%P", sha, "--"], timeout_s=15).decode().split()
    pair = [parents[0], sha] if parents else ["--root", sha]
    # Line counts need file contents. In a partial (e.g. blobless) clone they may be
    # missing and are never fetched (GIT_NO_LAZY_FETCH). Asking git for a missing blob
    # costs seconds before it fails (it scans the promisor packs), so check first.
    files = None
    if not is_partial_clone(repo) or _blobs_present(repo, pair):
        try:
            files = _parse_numstat_z(run_git(repo, ["diff-tree", "-r", "-z", "--numstat", "-M",
                                                    "--no-commit-id"] + pair, timeout_s=60))
        except GitError:
            pass  # a blob missing outside a partial clone: list the names instead
    limited = files is None
    if files is None:
        names = ["diff-tree", "-r", "-z", "--name-status", "--no-renames", "--no-commit-id"] + pair
        files = _parse_name_status_z(run_git(repo, names, timeout_s=60))
    truncated = len(files) > MAX_FILES
    return {
        "files": files[:MAX_FILES],
        "total": len(files),
        "truncated": truncated,
        "merge": len(parents) > 1,
        "limited": limited,
    }


_PARTIAL: Dict[str, bool] = {}


def is_partial_clone(repo: str) -> bool:
    """True when ``repo`` is a partial clone (objects may be missing); cached per repo."""
    if repo not in _PARTIAL:
        try:
            out = run_git(repo, ["config", "--get-regexp", r"^(extensions\.partialclone|remote\..*\.promisor)$"])
            _PARTIAL[repo] = any(line.split(" ", 1)[-1].strip().lower() not in ("", "false")
                                 for line in out.decode("utf-8", "replace").splitlines())
        except GitError:  # exit 1: no such keys
            _PARTIAL[repo] = False
    return _PARTIAL[repo]


def _blobs_present(repo: str, pair: List[str]) -> bool:
    """Whether every file blob compared by ``diff-tree pair`` is in the local object store."""
    raw = run_git(repo, ["diff-tree", "-r", "--raw", "--no-renames", "--no-commit-id", "--no-abbrev"] + pair,
                  timeout_s=60)
    blobs = set()
    for line in raw.decode("utf-8", "replace").splitlines():
        cols = line.split(None, 5)  # ":mode mode sha sha status\tpath"
        if len(cols) < 5 or not line.startswith(":"):
            continue
        for mode, obj in ((cols[0][1:], cols[2]), (cols[1], cols[3])):
            if mode != "160000" and obj.strip("0"):  # not a submodule, not the null id
                blobs.add(obj)
    if not blobs:
        return True
    out = run_git(repo, ["cat-file", "--batch-check=%(objectname)"], stdin="".join(b + "\n" for b in blobs).encode())
    return "missing" not in out.decode("utf-8", "replace")


def _parse_name_status_z(data: bytes) -> List[Dict[str, object]]:
    toks = [t for t in data.split(b"\0")]
    files: List[Dict[str, object]] = []
    for i in range(0, len(toks) - 1, 2):
        status, path = toks[i], toks[i + 1]
        if not status:
            continue
        files.append({"added": None, "deleted": None, "path": path.decode("utf-8", "replace"),
                      "status": status.decode("ascii", "replace")})
    return files
