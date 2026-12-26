"""Working-tree status, diffs and the operations that change a repository.

Everything here runs only when the user presses a button (commit, push, fetch, pull,
stash, discard, checkout, open a file). Inputs are validated: refs must come
from ``git for-each-ref``, commit ids must be hex, and paths must appear in a
fresh ``git status`` (or in the commit's own file list), so nothing from the
page reaches a git command line unchecked. Pathspecs are always literal
(``GIT_LITERAL_PATHSPECS=1``) and never used as options (they follow ``--``).

Works with git 2.24 (Apple's git): no ``--pathspec-from-file``; long path
lists are split into several calls where that is safe, and refused otherwise.
"""

from __future__ import annotations

import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
from typing import Dict, List, Optional, Sequence, Set, Tuple

from . import gitdata

#: Above this many untracked files, folders are listed instead of every file inside.
MAX_UNTRACKED = 5000
#: Largest diff sent to the page; bigger ones are reported as "too large".
MAX_DIFF_BYTES = 1500000
MAX_DIFF_LINES = 12000
#: Command-line budget for paths (Windows limits a command line to 32k characters).
ARGV_BUDGET = 28000 if os.name == "nt" else 200000

# rebase first: one that stops at a merge commit has a MERGE_HEAD too
_IN_PROGRESS = (
    ("rebase-merge", "rebase"),
    ("rebase-apply", "rebase"),
    ("MERGE_HEAD", "merge"),
    ("CHERRY_PICK_HEAD", "cherry-pick"),
    ("REVERT_HEAD", "revert"),
)


class OpError(Exception):
    """A refused or failed operation; ``status`` is the HTTP status to answer with."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _env(extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    env = gitdata._env()
    env["GIT_LITERAL_PATHSPECS"] = "1"
    env.pop("GIT_NO_LAZY_FETCH", None) if extra and extra.get("_network") else None
    if extra:
        env.update({k: v for k, v in extra.items() if not k.startswith("_")})
    return env


def run(repo: str, args: Sequence[str], timeout_s: float = 60.0, stdin: Optional[bytes] = None,
        network: bool = False, env: Optional[Dict[str, str]] = None) -> Tuple[int, bytes, bytes]:
    """Run git and return ``(returncode, stdout, stderr)``.

    The command runs in its own process group (session on POSIX), so a timeout
    kills git together with anything it started (ssh, hooks, credential
    helpers); stdin is closed so nothing can wait for typed input.
    """
    extra = dict(env or {})
    if network:
        extra["_network"] = "1"
        if (os.name == "nt" and not os.environ.get("GIT_SSH_COMMAND") and not os.environ.get("GIT_SSH")
                and not _has_ssh_command(repo)):
            # a hidden console could otherwise wait forever for a passphrase
            extra["GIT_SSH_COMMAND"] = "ssh -o BatchMode=yes"
    kwargs: Dict[str, object] = {}
    if os.name == "nt":
        kwargs["creationflags"] = 0x08000000 | 0x00000200  # CREATE_NO_WINDOW | NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    try:
        proc = subprocess.Popen(gitdata.git_cmd(repo, args), stdin=subprocess.PIPE if stdin is not None
                                else subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                env=_env(extra), **kwargs)  # type: ignore[arg-type]
    except FileNotFoundError as exc:
        raise OpError("git executable not found on PATH", 500) from exc
    try:
        out, err = proc.communicate(stdin, timeout=timeout_s)
    except subprocess.TimeoutExpired:
        _kill_tree(proc)
        try:
            proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            # a helper outside the process group still holds the pipes: let it go
            for pipe in (proc.stdout, proc.stderr):
                if pipe:
                    pipe.close()
        msg = "git %s took longer than %d s and was stopped" % (args[0], timeout_s)
        try:
            if os.path.exists(os.path.join(git_dir(repo), "index.lock")):
                msg += "; if git now says index.lock exists, delete .git/index.lock"
        except gitdata.GitError:
            pass
        raise OpError(msg, 504)
    return proc.returncode, out, err


def _kill_tree(proc: "subprocess.Popen[bytes]") -> None:
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, creationflags=0x08000000, timeout=15)
        else:
            # SIGTERM first: git removes its lock files (index.lock) on the way out
            os.killpg(proc.pid, signal.SIGTERM)
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                pass
            try:  # whatever is left of the group (a hook that ignored SIGTERM)
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
    except (OSError, subprocess.SubprocessError):
        proc.kill()


def _has_ssh_command(repo: str) -> bool:
    try:
        return bool(gitdata.run_git(repo, ["config", "--get", "core.sshCommand"]).strip())
    except gitdata.GitError:
        return False


def _check(result: Tuple[int, bytes, bytes], what: str) -> bytes:
    rc, out, err = result
    if rc != 0:
        # the reason can be on either stream (commit prints "nothing to commit" on stdout)
        msg = b"\n".join(x.strip() for x in (err, out) if x.strip()).decode("utf-8", "replace")
        raise OpError(msg or "%s failed" % what, 409)
    return out


def _decode(raw: bytes) -> str:
    """Paths keep undecodable bytes (surrogateescape), so they round-trip to git exactly."""
    return raw.decode("utf-8", "surrogateescape")


# ------------------------------------------------------------------ repository state
_GIT_DIRS: Dict[str, str] = {}


def git_dir(repo: str) -> str:
    if repo not in _GIT_DIRS:
        out = gitdata.run_git(repo, ["rev-parse", "--absolute-git-dir"])
        _GIT_DIRS[repo] = os.path.normpath(out.decode("utf-8", "replace").rstrip("\r\n"))
    return _GIT_DIRS[repo]


def _git_path(repo: str, name: str) -> str:
    """``git rev-parse --git-path`` (per-worktree state such as MERGE_HEAD lives elsewhere in linked worktrees)."""
    out = gitdata.run_git(repo, ["rev-parse", "--git-path", name]).decode("utf-8", "replace").rstrip("\r\n")
    return out if os.path.isabs(out) else os.path.join(repo, out)


def in_progress(repo: str) -> Optional[str]:
    """The name of an unfinished merge / cherry-pick / revert / rebase, or None."""
    names = [n for n, _ in _IN_PROGRESS]
    out = gitdata.run_git(repo, ["rev-parse", "--git-path"] + names[:1]).decode("utf-8", "replace")
    base = os.path.dirname(out.rstrip("\r\n"))
    if not os.path.isabs(base):
        base = os.path.join(repo, base)
    for name, label in _IN_PROGRESS:
        if os.path.exists(os.path.join(base, name)):
            return label
    return None


def is_bare(repo: str) -> bool:
    try:
        return gitdata.run_git(repo, ["rev-parse", "--is-bare-repository"]).strip() == b"true"
    except gitdata.GitError:
        return True


def remotes(repo: str) -> List[str]:
    try:
        return [r for r in gitdata.run_git(repo, ["remote"]).decode("utf-8", "replace").split() if r]
    except gitdata.GitError:
        return []


def fetched_at(repo: str) -> Optional[float]:
    """When the repository was last fetched (FETCH_HEAD's mtime), or None."""
    try:
        return os.path.getmtime(os.path.join(git_dir(repo), "FETCH_HEAD"))
    except (OSError, gitdata.GitError):
        return None


def parse_status_v2(data: bytes) -> Dict[str, object]:
    """Parse ``git status --porcelain=v2 -z --branch`` (run with ``--no-renames``)."""
    branch: Dict[str, object] = {"oid": None, "head": None, "upstream": None, "ahead": 0, "behind": 0}
    files: List[Dict[str, object]] = []
    toks = data.split(b"\0")
    i = 0
    while i < len(toks):
        tok = toks[i]
        i += 1
        if not tok:
            continue
        kind = tok[:1]
        if kind == b"#":
            parts = tok.decode("utf-8", "replace").split(" ")
            key = parts[1] if len(parts) > 1 else ""
            if key == "branch.oid":
                branch["oid"] = None if parts[2] == "(initial)" else parts[2]
            elif key == "branch.head":
                branch["head"] = None if parts[2] == "(detached)" else " ".join(parts[2:])
            elif key == "branch.upstream":
                branch["upstream"] = " ".join(parts[2:])
            elif key == "branch.ab" and len(parts) >= 4:
                branch["ahead"] = abs(int(parts[2]))
                branch["behind"] = abs(int(parts[3]))
        elif kind == b"1":
            f = tok.split(b" ", 8)
            if len(f) == 9:
                files.append(_entry(f[8], f[1].decode("ascii", "replace"), f[2]))
        elif kind == b"2":  # renames only appear without --no-renames: keep the new path
            f = tok.split(b" ", 9)
            if len(f) == 10:
                files.append(_entry(f[9], f[1].decode("ascii", "replace"), f[2]))
            i += 1  # the original path
        elif kind == b"u":
            f = tok.split(b" ", 10)
            if len(f) == 11:
                e = _entry(f[10], f[1].decode("ascii", "replace"), f[2])
                e["conflict"] = True
                files.append(e)
        elif kind == b"?":
            path = tok[2:]
            files.append({"path": _decode(path), "xy": "??", "status": "A", "untracked": True,
                          "dir": path.endswith(b"/"), "staged": False, "conflict": False,
                          "added": None, "deleted": None})
    # `git rm --cached f` (file kept) lists f twice: staged deletion and untracked.
    # One row per path: the tracked entry, marked as also present on disk.
    tracked = {f["path"]: f for f in files if not f["untracked"]}
    merged = []
    for f in files:
        key = str(f["path"]).rstrip("/")  # a nested repository is listed as "sub/"
        if f["untracked"] and key in tracked:
            tracked[key]["alsoUntracked"] = True
        else:
            merged.append(f)
    return {"branch": branch, "files": merged}


def _entry(path: bytes, xy: str, sub: bytes) -> Dict[str, object]:
    x, y = xy[0], xy[1]
    # what the change is, as one letter: the worktree side wins when both changed
    letter = "A" if x == "A" else (y if y != "." else x)
    status = {"M": "M", "T": "M", "A": "A", "D": "D", "R": "M", "C": "A", "U": "U"}.get(letter, "M")
    return {"path": _decode(path), "xy": xy, "status": status, "untracked": False, "dir": False,
            "staged": x != ".", "conflict": False, "submodule": sub[:1] == b"S", "added": None, "deleted": None}


def status(repo: str) -> Dict[str, object]:
    """Working-tree changes (staged, unstaged and untracked) and the branch state."""
    if is_bare(repo):
        raise OpError("a bare repository has no working tree", 400)
    base = ["status", "--porcelain=v2", "-z", "--branch", "--no-renames", "--ignore-submodules=dirty"]
    out = _check(run(repo, base + ["--untracked-files=all"], timeout_s=60), "git status")
    parsed = parse_status_v2(out)
    files = parsed["files"]
    untracked = sum(1 for f in files if f["untracked"])  # type: ignore[index]
    folded = False
    if untracked > MAX_UNTRACKED:
        parsed = parse_status_v2(_check(run(repo, base + ["--untracked-files=normal"], timeout_s=60), "git status"))
        folded = True
    branch = parsed["branch"]
    files = parsed["files"]
    for f in files:  # type: ignore[union-attr]
        # removed from the index (git rm --cached) but still on disk, ignored or not
        if not f["untracked"] and not f["conflict"] and str(f["xy"])[0] == "D" and _kept_on_disk(repo, str(f["path"])):
            f["alsoUntracked"] = True
    if branch["oid"] and files:  # type: ignore[index]
        rc, num, _ = run(repo, ["diff", "--numstat", "-z", "--no-renames", "--no-ext-diff", "HEAD", "--"],
                         timeout_s=60)
        if rc == 0:
            counts = {e["path"]: e for e in gitdata._parse_numstat_z(num)}
            for f in files:  # type: ignore[union-attr]
                c = counts.get(f["path"])
                if c:
                    f["added"], f["deleted"] = c["added"], c["deleted"]
    state = in_progress(repo)
    return {
        "branch": branch,
        "files": files,
        "foldedUntracked": folded,
        "inProgress": state,
        "partialAllowed": state is None and not any(f["conflict"] for f in files),  # type: ignore[union-attr]
        "remotes": remotes(repo),
        "fetchedAt": fetched_at(repo),
    }


def _kept_on_disk(repo: str, path: str) -> bool:
    """The very entry git removed is still there: same name (letter case too), and not
    a folder that took its place (unless that folder is a nested repository)."""
    full = os.path.join(repo, path)
    try:
        info = os.lstat(full)
        if stat.S_ISDIR(info.st_mode) and not os.path.exists(os.path.join(full, ".git")):
            return False
        return os.path.basename(full) in os.listdir(os.path.dirname(full))
    except OSError:
        return False


# ------------------------------------------------------------------ selections
def _resolve_selection(repo: str, selected: Sequence[str], seen: Sequence[str]) -> Tuple[Dict[str, object], List[Dict[str, object]], bool]:
    """Check the page's selection against a fresh status.

    Returns ``(status, chosen entries, everything)``. Raises 409 when the
    working tree changed since the page listed it: a new file must never be
    committed, stashed or discarded without the user having seen it.
    """
    if not isinstance(selected, list) or not isinstance(seen, list) or not all(
            isinstance(p, str) for p in list(selected) + list(seen)):
        raise OpError("bad selection")
    st = status(repo)
    by_path = {f["path"]: f for f in st["files"]}  # type: ignore[union-attr]
    unknown = [p for p in selected if p not in by_path]
    if unknown:
        raise OpError("%s is no longer changed; the list was refreshed" % unknown[0], 409)
    seen_set = set(seen)
    unseen = [p for p in by_path if p not in seen_set]
    if unseen:
        raise OpError("the working tree changed (%s); review the list again" % unseen[0], 409)
    if not selected:
        raise OpError("no files selected")
    chosen = [by_path[p] for p in dict.fromkeys(selected)]
    everything = len(chosen) == len(by_path)
    return st, chosen, everything


def _chunks(paths: Sequence[str], budget: int = ARGV_BUDGET) -> List[List[str]]:
    out: List[List[str]] = []
    cur: List[str] = []
    size = 0
    for p in paths:
        n = len(p) + 3
        if cur and size + n > budget:
            out.append(cur)
            cur, size = [], 0
        cur.append(p)
        size += n
    if cur:
        out.append(cur)
    return out


def _fits(paths: Sequence[str]) -> bool:
    return sum(len(p) + 3 for p in paths) <= ARGV_BUDGET


def _message_file(repo: str, message: str) -> str:
    fd, path = tempfile.mkstemp(prefix="gitgraph-msg-", suffix=".txt", dir=git_dir(repo))
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(message)
    return path


# ------------------------------------------------------------------ operations
def commit(repo: str, selected: Sequence[str], seen: Sequence[str], message: str) -> Dict[str, object]:
    """Commit the selected files with ``message`` (first paragraph = title)."""
    if not isinstance(message, str) or not message.strip():
        raise OpError("write a commit message first")
    st, chosen, everything = _resolve_selection(repo, selected, seen)
    paths = [f["path"] for f in chosen]
    msg = _message_file(repo, message.replace("\r\n", "\n"))
    try:
        base = ["commit", "--cleanup=whitespace", "-F", msg]
        removed = [str(f["path"]) for f in chosen if f.get("alsoUntracked")]
        if everything:
            _check(run(repo, ["add", "-A"], timeout_s=120), "git add")
            # `git rm --cached` files that stay on disk: add -A would track them again
            for part in _chunks(removed):
                _check(run(repo, ["rm", "-q", "--cached", "--ignore-unmatch", "--"] + part, timeout_s=120),
                       "git rm")
            _check(run(repo, base, timeout_s=300), "git commit")
        else:
            if not st["partialAllowed"]:
                raise OpError("a %s is in progress or there are conflicts: commit all files to conclude it"
                              % (st["inProgress"] or "merge"), 409)
            if not _fits(paths):
                raise OpError("too many files selected for one commit on this system; select all of them, "
                              "or fewer", 400)
            if removed:
                raise OpError("%s was removed from git but kept on disk: commit it together with all "
                              "files" % removed[0], 409)
            new = [f["path"] for f in chosen if f["untracked"]]
            for part in _chunks(new):
                _check(run(repo, ["add", "--"] + part, timeout_s=120), "git add")
            _check(run(repo, base + ["--only", "--"] + paths, timeout_s=300), "git commit")
    finally:
        try:
            os.remove(msg)
        except OSError:
            pass
    sha = gitdata.run_git(repo, ["rev-parse", "HEAD"]).decode().strip()
    return {"ok": True, "sha": sha, "message": "Committed %d file%s" % (len(paths), "" if len(paths) == 1 else "s")}


def push(repo: str) -> Dict[str, object]:
    """Push the current branch; a branch without upstream is published with ``-u``."""
    st = status(repo)
    br = st["branch"]
    if not br["head"]:  # type: ignore[index]
        raise OpError("HEAD is detached: check out a branch to push it")
    if not br["oid"]:  # type: ignore[index]
        raise OpError("nothing committed yet")
    if br["upstream"]:  # type: ignore[index]
        args = ["push", "--porcelain"]
    else:
        rems = st["remotes"]
        remote = "origin" if "origin" in rems else (rems[0] if len(rems) == 1 else None)  # type: ignore[operator]
        if not remote:
            raise OpError("no remote to publish to" if not rems else "several remotes and none is called origin")
        args = ["push", "--porcelain", "-u", remote, "HEAD:refs/heads/%s" % br["head"]]  # type: ignore[index]
    out = _check(run(repo, args, timeout_s=300, network=True), "git push")
    published = not br["upstream"]  # type: ignore[index]
    return {"ok": True, "message": ("Published %s" if published else "Pushed %s") % br["head"],  # type: ignore[index]
            "detail": out.decode("utf-8", "replace")[-2000:]}


def fetch(repo: str) -> Dict[str, object]:
    if not remotes(repo):
        raise OpError("this repository has no remote")
    _check(run(repo, ["fetch", "--all", "--quiet"], timeout_s=300, network=True), "git fetch")
    return {"ok": True, "message": "Fetched", "fetchedAt": fetched_at(repo)}


def pull(repo: str) -> Dict[str, object]:
    """``git pull`` into the current branch, as the user's settings say (merge, rebase or
    fast-forward only). Without a terminal git opens no editor: merge commits keep
    git's own message."""
    st = status(repo)
    br = st["branch"]
    if not br["head"]:  # type: ignore[index]
        raise OpError("HEAD is detached: check out a branch to pull into it")
    if not br["upstream"]:  # type: ignore[index]
        raise OpError("%s has no upstream branch: publish it with Push first" % br["head"])  # type: ignore[index]
    busy = in_progress(repo)
    if busy:
        raise OpError("a %s is in progress: finish or abort it first" % busy)
    before = br["oid"]  # type: ignore[index]
    out = _check(run(repo, ["pull", "--no-edit", "--no-stat"], timeout_s=300, network=True,
                     env={"GIT_MERGE_AUTOEDIT": "no", "GIT_EDITOR": ":", "GIT_SEQUENCE_EDITOR": ":"}),
                 "git pull")
    after = gitdata.run_git(repo, ["rev-parse", "--verify", "-q", "HEAD"]).decode("ascii", "replace").strip()
    message = ("%s is already up to date" if after == before else "Pulled into %s") % br["head"]  # type: ignore[index]
    return {"ok": True, "message": message, "fetchedAt": fetched_at(repo),
            "detail": out.decode("utf-8", "replace")[-2000:]}


def stash(repo: str, selected: Sequence[str], seen: Sequence[str], message: str = "") -> Dict[str, object]:
    st, chosen, everything = _resolve_selection(repo, selected, seen)
    if not st["branch"]["oid"]:  # type: ignore[index]
        raise OpError("nothing committed yet: there is nothing to stash against")
    args = ["stash", "push", "--include-untracked"]
    title = (message or "").strip().split("\n", 1)[0][:200]
    if title:
        args += ["-m", title]
    kept = [f["path"] for f in st["files"] if f.get("alsoUntracked")]  # type: ignore[union-attr]
    if kept:  # its stash would not apply again (the file is in the way)
        raise OpError("%s was removed from git but kept on disk: commit that first, then stash" % kept[0], 409)
    if not everything:
        paths = [f["path"] for f in chosen]
        if not _fits(paths):
            raise OpError("too many files selected to stash at once on this system; select all, or fewer")
        args += ["--"] + [":(literal)" + p for p in paths]
    # git stash mishandles untracked files under GIT_LITERAL_PATHSPECS (it stashes
    # them but leaves them in place): turn it off here, the paths say literal themselves
    _check(run(repo, args, timeout_s=300, env={"GIT_LITERAL_PATHSPECS": "0"}), "git stash")
    return {"ok": True, "message": "Stashed %d file%s" % (len(chosen), "" if len(chosen) == 1 else "s")}


def discard(repo: str, selected: Sequence[str], seen: Sequence[str]) -> Dict[str, object]:
    """Throw away the selected changes: tracked files go back to HEAD, new files are deleted.

    Folders (an untracked directory, a nested repository) are never deleted.
    Refused during a merge, cherry-pick, revert or rebase: the files would go back
    to HEAD with the operation still open, so the next commit would record a merge
    without the incoming changes, and git would never offer them again.
    """
    st, chosen, _ = _resolve_selection(repo, selected, seen)
    busy = st["inProgress"]
    if busy:
        finish = "run \"git rebase --continue\"" if busy == "rebase" else "commit all files"
        raise OpError("a %s is in progress, and discarding files now could lose changes for good. Resolve the "
                      "conflicts and %s to finish it, or run \"git %s --abort\" in a terminal to undo it"
                      % (busy, finish, busy), 409)
    if not st["branch"]["oid"]:  # type: ignore[index]
        raise OpError("nothing committed yet: discard is not available")
    tracked = [str(f["path"]) for f in chosen if not f["untracked"]]
    new = [f for f in chosen if f["untracked"]]
    # Tracked paths in HEAD go back to HEAD (conflicts included); the others were
    # added since (staged new files, added-by-them conflicts): unstage, then delete.
    in_head = _in_head(repo, tracked)
    added = [p for p in tracked if p not in in_head]
    restore = [p for p in tracked if p in in_head]
    _refuse_swapped(repo, restore, st, {str(f["path"]) for f in chosen})
    for part in _chunks(added):
        # -f: a staged new file that was edited again (AM) is still only unstaged here
        _check(run(repo, ["rm", "-f", "-q", "--cached", "--ignore-unmatch", "--"] + part, timeout_s=120),
               "git rm")
    for part in _chunks(restore):
        _check(run(repo, ["restore", "--source=HEAD", "--staged", "--worktree", "--"] + part, timeout_s=120),
               "git restore")
    skipped = []
    # a case-only rename: the "new" name is the restored file itself on Windows and macOS
    restored = {_name_key(p) for p in restore}
    for f in new + [{"path": p, "dir": False} for p in added]:
        if _name_key(str(f["path"])) in restored:
            continue
        path = os.path.join(repo, str(f["path"]))
        if f.get("dir") or os.path.isdir(path):
            skipped.append(f["path"])
            continue
        try:
            os.remove(path)
        except (FileNotFoundError, NotADirectoryError):
            pass  # already gone with the folder git restored over it
        except OSError as exc:
            raise OpError("could not delete %s: %s" % (f["path"], exc.strerror), 409)
    msg = "Discarded %d file%s" % (len(chosen) - len(skipped), "" if len(chosen) - len(skipped) == 1 else "s")
    if skipped:
        msg += " (folders left alone: %s)" % ", ".join(str(s) for s in skipped[:3])
    return {"ok": True, "message": msg}


def _name_key(path: str) -> str:
    # Windows and macOS file systems ignore case: "Dir" and "dir" are the same entry
    return path.casefold() if os.name == "nt" or sys.platform == "darwin" else path


def _refuse_swapped(repo: str, paths: Sequence[str], st: Dict[str, object], chosen: Set[str]) -> None:
    """Restoring a file where a folder now is (or under a path that is now a file)
    would delete what is there: refuse unless all of it is selected too. Decided
    from the disk, so ignored files count as well."""
    picked = {_name_key(c) for c in chosen}
    for p in paths:
        full = os.path.join(repo, p)
        if os.path.isdir(full) and not os.path.islink(full):
            seen = 0
            for top, dirs, names in os.walk(full):
                for name in names + [d for d in dirs if os.path.islink(os.path.join(top, d))]:
                    seen += 1
                    rel = os.path.relpath(os.path.join(top, name), repo).replace(os.sep, "/")
                    if seen > 10000 or _name_key(rel) not in picked:
                        raise OpError("%s is now a folder holding other files (%s): select those too, or "
                                      "leave %s" % (p, rel, p), 409)
        parts = p.split("/")
        for k in range(1, len(parts)):
            anc = "/".join(parts[:k])
            ap = os.path.join(repo, anc)
            if os.path.islink(ap) or (os.path.lexists(ap) and not os.path.isdir(ap)):
                if _name_key(anc) not in picked:
                    raise OpError("%s is now a file or link: select it too, or leave %s" % (anc, p), 409)
                break


def _in_head(repo: str, paths: Sequence[str]) -> Set[str]:
    """Which of ``paths`` exist in HEAD (one ls-tree per chunk of paths)."""
    found: Set[str] = set()
    for part in _chunks(paths):
        out = _check(run(repo, ["ls-tree", "-r", "-z", "--name-only", "--full-tree", "HEAD", "--"] + part,
                         timeout_s=60), "git ls-tree")
        found.update(_decode(p) for p in out.split(b"\0") if p)
    return found


def checkout(repo: str, ref: Optional[str] = None, sha: Optional[str] = None) -> Dict[str, object]:
    """Check out a branch (local or remote, creating a tracking branch), a tag or a commit.

    Never forced: if git refuses (local changes would be overwritten), its message is returned.
    """
    if ref:
        refs = {r.full: r for r in gitdata.list_refs(repo)}
        r = refs.get(ref)
        if r is None:
            raise OpError("unknown ref: %s" % ref)
        if r.name.startswith("-") or r.name.split("/")[-1].startswith("-"):
            raise OpError("gitgraph does not check out a ref whose name starts with '-': %s" % r.name)
        if r.kind == "head":
            _check(run(repo, ["switch", "--no-guess", r.name], timeout_s=120), "git switch")
            return {"ok": True, "message": "Switched to %s" % r.name}
        if r.kind == "remote":
            local = _local_name_for_remote(repo, r.full)
            if local and ("refs/heads/" + local) in refs:
                _check(run(repo, ["switch", "--no-guess", local], timeout_s=120), "git switch")
                return {"ok": True, "message": "Switched to %s" % local}
            if local:
                _check(run(repo, ["switch", "-c", local, "--track", r.full], timeout_s=120), "git switch")
                return {"ok": True, "message": "Created %s tracking %s" % (local, r.name)}
        sha = r.sha
    if not sha or not gitdata.is_sha(sha):
        raise OpError("bad commit id")
    _check(run(repo, ["switch", "--detach", sha], timeout_s=120), "git switch")
    return {"ok": True, "message": "Checked out %s (detached HEAD)" % sha[:10]}


def _local_name_for_remote(repo: str, full: str) -> Optional[str]:
    rest = full[len("refs/remotes/"):]
    for remote in sorted(remotes(repo), key=len, reverse=True):
        if rest.startswith(remote + "/"):
            return rest[len(remote) + 1:] or None
    return rest.split("/", 1)[1] if "/" in rest else None


# ------------------------------------------------------------------ diffs
def _limit(out: bytes) -> Dict[str, object]:
    if b"\0" in out[:8000] and b"\n@@" not in out[:8000]:
        return {"binary": True, "text": ""}
    too_big = len(out) > MAX_DIFF_BYTES or out.count(b"\n") > MAX_DIFF_LINES
    if too_big:
        return {"tooLarge": True, "text": "", "bytes": len(out)}
    text = out.decode("utf-8", "replace")
    binary = "\nBinary files " in text or text.startswith("Binary files ")
    return {"text": "" if binary else text, "binary": binary}


def commit_diff(repo: str, sha: str, path: str, from_path: Optional[str] = None) -> Dict[str, object]:
    """Unified diff of one file of a commit against its first parent."""
    if not gitdata.is_sha(sha):
        raise OpError("bad commit id")
    listed = gitdata.commit_files(repo, sha)
    names = {f["path"] for f in listed["files"]} | {f.get("from") for f in listed["files"] if f.get("from")}
    if path not in names or (from_path and from_path not in names):
        raise OpError("that file is not part of this commit")
    parents = gitdata.run_git(repo, ["log", "-1", "--format=%P", sha, "--"]).decode().split()
    pair = [parents[0], sha] if parents else ["--root", sha]
    paths = [path] + ([from_path] if from_path and from_path != path else [])
    rc, out, err = run(repo, ["diff-tree", "-p", "-M", "--no-color", "--no-ext-diff", "--no-commit-id"] + pair
                       + ["--"] + paths, timeout_s=60)
    if rc != 0:
        msg = err.decode("utf-8", "replace").strip()
        if gitdata.is_partial_clone(repo):
            msg = "the file contents are not in this partial clone (gitgraph never downloads them)"
        raise OpError(msg or "git diff failed", 409)
    return _limit(out)


def worktree_diff(repo: str, path: str) -> Dict[str, object]:
    """Diff of one changed working-tree file against HEAD (new files: their whole content)."""
    st = status(repo)
    entry = next((f for f in st["files"] if f["path"] == path), None)  # type: ignore[union-attr]
    if entry is None:
        raise OpError("that file has no changes", 404)
    if entry["dir"]:
        return {"text": "", "folder": True}
    if entry["untracked"] or not st["branch"]["oid"] or str(entry["xy"])[0] == "A":  # type: ignore[index]
        return _new_file_diff(repo, path)
    rc, out, err = run(repo, ["diff", "--no-color", "--no-ext-diff", "--no-renames", "HEAD", "--", path],
                       timeout_s=60)
    if rc != 0:
        raise OpError(err.decode("utf-8", "replace").strip() or "git diff failed", 409)
    return _limit(out)


def _new_file_diff(repo: str, path: str) -> Dict[str, object]:
    full = os.path.join(repo, path)
    try:
        info = os.lstat(full)
        if stat.S_ISLNK(info.st_mode):  # git stores the link's target, not what it points to
            data = os.fsencode(os.readlink(full))
            size = len(data)
        elif not stat.S_ISREG(info.st_mode):
            return {"text": "", "error": "not a regular file"}
        else:
            size = info.st_size
            if size > MAX_DIFF_BYTES:
                return {"tooLarge": True, "text": "", "bytes": size}
            with open(full, "rb") as fh:
                data = fh.read(MAX_DIFF_BYTES + 1)
            if len(data) > MAX_DIFF_BYTES:
                return {"tooLarge": True, "text": "", "bytes": len(data)}
    except OSError as exc:
        return {"text": "", "error": exc.strerror}
    if b"\0" in data[:8000]:
        return {"binary": True, "text": ""}
    lines = data.decode("utf-8", "replace").splitlines()
    if len(lines) > MAX_DIFF_LINES:
        return {"tooLarge": True, "text": "", "bytes": size}
    head = "--- /dev/null\n+++ b/%s\n@@ -0,0 +1,%d @@\n" % (path, len(lines))
    return {"text": head + "".join("+" + ln + "\n" for ln in lines), "binary": False}


# ------------------------------------------------------------------ open a file
_EXEC_EXT = {".exe", ".bat", ".cmd", ".com", ".ps1", ".psm1", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh",
             ".msi", ".msp", ".lnk", ".scr", ".hta", ".cpl", ".reg", ".jar", ".py", ".pyw", ".rb", ".pl",
             ".php", ".sh", ".command", ".app", ".desktop", ".appimage", ".run", ".url", ".scf", ".inf"}


def _is_text(path: str) -> bool:
    try:
        with open(path, "rb") as fh:
            head = fh.read(8000)
    except OSError:
        return False
    if b"\0" in head:
        return False
    try:
        head.decode("utf-8")
        return True
    except UnicodeDecodeError as exc:
        return exc.start > len(head) - 4  # cut in the middle of a character


def _blocked(path: str) -> bool:
    ext = os.path.splitext(path)[1].lower()
    exts = set(_EXEC_EXT)
    if os.name == "nt":
        exts |= {e.lower() for e in os.environ.get("PATHEXT", "").split(";") if e}
    if ext in exts:
        return True
    return os.name != "nt" and os.access(path, os.X_OK)


def _editor() -> Optional[List[str]]:
    custom = os.environ.get("GITGRAPH_EDITOR")
    if custom:
        import shlex
        if os.name != "nt":
            return shlex.split(custom)
        # Windows: keep backslashes, drop the quotes around a path with spaces
        cmd = [t[1:-1] if len(t) > 1 and t[0] == t[-1] == '"' else t for t in shlex.split(custom, posix=False)]
        if cmd:
            # CreateProcess finds neither code.cmd from "code" nor anything without its extension
            cmd[0] = _vscode_exe(gitdata.which(cmd[0]) or cmd[0])
        return cmd
    code = gitdata.which("code")
    return [_vscode_exe(code)] if code else None


def _vscode_exe(path: str) -> str:
    """VS Code's code.cmd runs through cmd.exe; start Code.exe itself instead."""
    if os.name == "nt" and os.path.basename(path).lower() == "code.cmd":
        exe = os.path.normpath(os.path.join(os.path.dirname(path), "..", "Code.exe"))
        if os.path.isfile(exe):
            return exe
    return path


# What may reach a batch file's command line: cmd.exe treats & | < > ^ % ! ( ) " and line breaks specially
_BATCH_SAFE = re.compile(r'[^&|<>^%!()"\r\n]+')


def _batch_unsafe(cmd: Sequence[str], path: str) -> bool:
    return (os.name == "nt" and os.path.splitext(cmd[0])[1].lower() in (".cmd", ".bat")
            and not _BATCH_SAFE.fullmatch(path))


# Files of these types open in their default app; anything else is shown in the file manager
_DOC_EXT = {
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".tif", ".tiff", ".ico", ".heic", ".avif", ".psd",
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".odt", ".ods", ".odp", ".rtf", ".epub",
    ".mp3", ".wav", ".flac", ".ogg", ".m4a", ".aac", ".mp4", ".mov", ".avi", ".mkv", ".webm",
    ".ttf", ".otf", ".woff", ".woff2", ".zip", ".7z", ".gz", ".tar", ".tgz", ".xz", ".bz2",
}


def _reveal(full: str):
    if os.name == "nt":
        # one string: explorer parses /select,"path" itself (a Windows path has no quotes)
        return 'explorer.exe /select,"%s"' % full
    if sys.platform == "darwin":
        return ["open", "-R", full]
    return ["xdg-open", os.path.dirname(full)]


def open_file(repo: str, path: str, launcher=None) -> Dict[str, object]:
    """Open a working-tree file: text files in an editor, other files with their default app.

    Programs and scripts are never started: those are only reported.
    ``launcher`` (tests) receives the argv / startfile call instead of running it.
    """
    if not isinstance(path, str) or not path or "\0" in path:
        raise OpError("bad path")
    root = os.path.realpath(repo)
    full = os.path.realpath(os.path.join(repo, path))
    if os.path.commonpath([root, full]) != root or full == root:
        raise OpError("that path is outside the repository")
    if os.path.isdir(full):
        raise OpError("that is a folder")
    if not os.path.isfile(full):
        raise OpError("%s does not exist in the working tree (deleted or not checked out)" % path, 404)
    run_it = launcher or _launch
    name = os.path.basename(full)
    if _is_text(full):
        editor = _editor()
        if editor and not _batch_unsafe(editor, full):
            run_it(editor + [full])
        elif os.name == "nt":
            run_it(["notepad.exe", full])
        elif sys.platform == "darwin":
            run_it(["open", "-t", full])  # always a text editor, never runs the file
        elif _blocked(full) or os.path.splitext(full)[1].lower() in (".html", ".htm", ".svg"):
            # xdg-open could run a script or a .desktop file: show it in the folder instead
            run_it(_reveal(full))
            return {"ok": True, "message": "Showed %s in its folder (set GITGRAPH_EDITOR to open it)" % name}
        else:
            run_it(["xdg-open", full])
        return {"ok": True, "message": "Opened %s" % name}
    if _blocked(full):
        raise OpError("%s is a program or script; gitgraph does not run it." % path, 403)
    if os.path.splitext(full)[1].lower() not in _DOC_EXT:
        run_it(_reveal(full))
        return {"ok": True, "message": "Showed %s in its folder" % name}
    if os.name == "nt":
        run_it(("startfile", full))
    elif sys.platform == "darwin":
        run_it(["open", full])
    else:
        run_it(["xdg-open", full])
    return {"ok": True, "message": "Opened %s" % name}


def _launch(cmd) -> None:
    # cmd: an argv list, a ("startfile", path) pair, or a command-line string (Windows only)
    if isinstance(cmd, tuple) and cmd[0] == "startfile":
        os.startfile(cmd[1])  # type: ignore[attr-defined]  # Windows only
        return
    kwargs: Dict[str, object] = {}
    if os.name == "nt":
        kwargs["creationflags"] = 0x00000008 | 0x00000200  # DETACHED_PROCESS | NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    try:
        subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         env=gitdata.child_env(),
                         **kwargs)  # type: ignore[arg-type]
    except OSError as exc:
        name = cmd.split(" ", 1)[0] if isinstance(cmd, str) else os.path.basename(cmd[0])
        raise OpError("could not start %s: %s" % (name, exc.strerror), 500)


# ------------------------------------------------------------------ one lock per repository
_LOCKS: Dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()


def repo_lock(repo: str) -> threading.Lock:
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(repo, threading.Lock())
