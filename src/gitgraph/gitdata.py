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
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple, Union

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


def which(name: str) -> Optional[str]:
    """``shutil.which`` that never returns a program from the current folder.

    On Windows a bare name is looked up in the current folder first (Python before
    3.12 always does it), so ``cd repo && gitgraph`` could run a git.exe or code.cmd
    that the repository ships. Only the PATH folders count here.
    """
    import shutil
    if os.name != "nt" or os.path.dirname(name):
        return shutil.which(name)
    here = os.path.normcase(os.path.abspath(os.getcwd()))
    exts = [""] if os.path.splitext(name)[1] else \
        [e for e in os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").split(";") if e]
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        folder = folder.strip('"')
        if not folder or os.path.normcase(os.path.abspath(folder)) == here:
            continue
        for ext in exts:
            path = os.path.join(folder, name + ext)
            if os.path.isfile(path):
                return path
    return None


def child_env() -> Dict[str, str]:
    """Environment for programs gitgraph starts for the user (editor, browser): without
    the setting gitgraph only needs for itself."""
    env = dict(os.environ)
    env.pop("NoDefaultCurrentDirectoryInExePath", None)
    return env


_GIT_EXE: List[str] = []


def git_exe() -> str:
    """git's full path on Windows (see ``which``); plain "git" elsewhere."""
    if not _GIT_EXE:
        # git.exe itself: a git.cmd earlier on PATH would pass every argument through cmd.exe
        _GIT_EXE.append((which("git.exe") or "git") if os.name == "nt" else "git")
    return _GIT_EXE[0]


def git_cmd(repo: str, args: Sequence[str]) -> List[str]:
    """Return the argv for running ``git args`` inside ``repo``."""
    return [git_exe(), "-C", repo, *_GIT_CONFIG, *args]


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
        top = run_git(path, ["rev-parse", "--show-toplevel"])
    except GitError:
        top = b""  # bare repo or invoked inside .git
    if not top.strip():
        top = run_git(path, ["rev-parse", "--absolute-git-dir"])
    # Git uses forward slashes even on Windows. Spaces can be part of the name.
    return os.path.normpath(top.decode("utf-8", "replace").rstrip("\r\n"))


def is_sha(value: str) -> bool:
    return bool(SHA_RE.fullmatch(value or ""))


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
    return _read_refs(repo)[0]


def _read_refs(repo: str) -> Tuple[List[Ref], Optional[Ref]]:
    fmt = "%(objectname)%00%(*objectname)%00%(*objecttype)%00%(objecttype)%00%(refname)%00%(symref)%00%(HEAD)"
    current = None
    out = run_git(repo, ["for-each-ref", "--format=" + fmt, "refs/heads", "refs/remotes", "refs/tags"])
    refs: List[Ref] = []
    nested: List[str] = []  # tags of tags: %(*objectname) peels only one level
    entries = []
    for line in out.decode("utf-8", "replace").split("\n"):  # not splitlines(): U+2028 is valid in ref names
        parts = line.split("\0")
        if len(parts) != 7:
            continue
        obj, peeled, peeled_type, obj_type, full, symref, marker = parts
        if symref:  # e.g. refs/remotes/origin/HEAD
            continue
        sha, typ = (peeled, peeled_type) if peeled else (obj, obj_type)
        if typ == "tag":
            nested.append(full)
        entries.append((full, sha, typ, marker))
    resolved = _peel_to_commits(repo, nested) if nested else {}
    for full, sha, typ, marker in entries:
        if typ == "tag":
            sha, typ = resolved.get(full, ""), "commit" if full in resolved else typ
        if typ != "commit":
            continue
        for prefix, kind in _KIND_PREFIX:
            if full.startswith(prefix):
                refs.append(Ref(full[len(prefix):], full, kind, sha))
                if marker == "*":
                    current = refs[-1]
                break
    return refs, current


def refs_and_head(repo: str) -> Tuple[List[Ref], Dict[str, Optional[str]]]:
    """The usual attached HEAD is already present in for-each-ref."""
    refs, current = _read_refs(repo)
    if current is None:
        return refs, head_info(repo, unmarked=True)
    return refs, {"sha": current.sha, "ref": current.full}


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


def head_info(repo: str, *, unmarked: bool = False) -> Dict[str, Optional[str]]:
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
    return _head_info_slow(repo, unmarked)


def _head_info_slow(repo: str, unmarked: bool = False) -> Dict[str, Optional[str]]:
    sha: Optional[str]
    try:
        sha = run_git(repo, ["rev-parse", "--verify", "-q", "HEAD^{commit}"]).decode().strip() or None
    except GitError:
        sha = None
    if unmarked and sha:
        return {"sha": sha, "ref": None}
    try:
        ref = run_git(repo, ["symbolic-ref", "-q", "HEAD"]).decode("utf-8", "replace").strip() or None
    except GitError:
        ref = None  # detached
    return {"sha": sha, "ref": ref}


def shallow_file(repo: str) -> str:
    """Let git locate the shared shallow boundary, including in linked worktrees."""
    raw = run_git(repo, ["rev-parse", "--git-path", "shallow"], timeout_s=10)
    return os.path.join(repo, raw.decode("utf-8", "replace").rstrip("\r\n"))


def repo_signature(repo: str, shallow_path: Union[None, str, Callable[[], Optional[str]]] = None) -> str:
    """Fingerprint drawn refs, HEAD and shallow history, regardless of ref storage.

    ``shallow_path`` may be a function, asked only when the path is needed (None: ask git).
    """
    h = hashlib.sha1()
    try:
        refs = run_git(repo, ["for-each-ref", "--format=%(HEAD)%(objectname) %(refname)",
                              "refs/heads", "refs/remotes", "refs/tags"], timeout_s=10)
        h.update(refs)
        if not refs.startswith(b"*") and b"\n*" not in refs:
            # Detached HEAD can move without any ref changing. Two unborn
            # branches also differ even though neither has a commit yet.
            info = head_info(repo, unmarked=True)
            h.update(("%s %s" % (info["sha"], info["ref"])).encode())
        try:
            if callable(shallow_path):
                shallow_path = shallow_path()
            with open(shallow_path or shallow_file(repo), "rb") as fh:
                h.update(b"shallow:" + fh.read())
        except FileNotFoundError:
            pass  # full clone
    except (GitError, OSError) as exc:  # keep the watcher alive on transient errors
        h.update(str(exc).encode())
    return h.hexdigest()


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
            # An unborn HEAD must not suppress the other selected branches.
            revs.extend(["--ignore-missing", "HEAD"])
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
        env=dict(_env(), GIT_FLUSH="0"),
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


def _parse_raw_numstat_z(data: bytes) -> List[Dict[str, object]]:
    """Parse ``diff-tree -z --raw --numstat``: every raw record first, then every numstat record.

    Each file gets its status letter (A, M, D, R, C, T) from the raw part and its
    line counts from the numstat part (same order).
    """
    toks = data.split(b"\0")
    statuses: List[str] = []
    i = 0
    while i < len(toks) and toks[i].startswith(b":"):
        cols = toks[i].split(b" ")
        letter = cols[4][:1].decode("ascii", "replace") if len(cols) >= 5 else "M"
        statuses.append(letter)
        i += 3 if letter in ("R", "C") else 2
    files = _parse_numstat_z(b"\0".join(toks[i:]))
    for f, letter in zip(files, statuses):
        f["status"] = letter
    return files


def commit_files(repo: str, sha: str) -> Dict[str, object]:
    """Files changed by ``sha`` compared to its first parent (or the empty tree)."""
    if not is_sha(sha):
        raise ValueError("bad commit id")
    # -m with --first-parent works on git 2.24 too. Request the parents
    # alongside the diff so a click doesn't need a separate revision lookup.
    args = ["log", "-1", "--format=%P", "--root", "-m", "--first-parent", "--no-notes", "-z"]
    partial = is_partial_clone(repo)
    # --raw gives each file's status letter (A, M, D, R...), --numstat its line counts
    options = ["--raw", "--no-abbrev", "--no-renames"] if partial else ["--raw", "--numstat", "-M"]
    try:
        out = run_git(repo, args + options + [sha, "--"], timeout_s=60)
    except GitError:
        if partial:
            raise
        # A regular clone can also have missing blobs.
        out = run_git(repo, args + ["--raw", "--no-abbrev", "--no-renames", sha, "--"], timeout_s=60)
        partial = True
    header, separator, diff = out.partition(b"\0")
    if not separator:
        raise GitError("unexpected git log diff output")
    parents = header.decode().split()
    diff = diff.lstrip(b"\n")
    limited = False
    if partial:
        # A missing blob can cost seconds of scanning promisor packs. Probe
        # once and reuse the raw paths/statuses when line counts are unavailable.
        files, blobs = _parse_raw_z(diff)
        limited = bool(files)
        if files and (not blobs or _blobs_present(repo, blobs)):
            pair = [parents[0], sha] if parents else ["--root", sha]
            try:
                diff = run_git(repo, ["diff-tree", "-r", "-z", "--raw", "--numstat", "-M",
                                      "--no-commit-id"] + pair, timeout_s=60)
                limited = False
            except GitError:
                pass  # keep the raw file names
    if not limited:
        files = _parse_raw_numstat_z(diff)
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


def _parse_raw_z(data: bytes) -> Tuple[List[Dict[str, object]], Set[bytes]]:
    """Parse --raw -z --no-renames, including filenames containing tabs or newlines."""
    tokens = data.split(b"\0")
    blobs = set()
    files = []
    for i in range(0, len(tokens) - 1, 2):
        old_mode, new_mode, old, new, status = tokens[i].split()
        for mode, obj in ((old_mode[1:], old), (new_mode, new)):
            if mode != b"160000" and obj.strip(b"0"):  # neither gitlink nor null id
                blobs.add(obj)
        files.append({"added": None, "deleted": None, "path": tokens[i + 1].decode("utf-8", "replace"),
                      "status": status.decode("ascii", "replace")})
    return files, blobs


def _blobs_present(repo: str, blobs: Set[bytes]) -> bool:
    out = run_git(repo, ["cat-file", "--batch-check=%(objectname)"], stdin=b"\n".join(blobs) + b"\n")
    return b"missing" not in out
