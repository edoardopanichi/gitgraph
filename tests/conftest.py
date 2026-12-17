"""Fixtures: small throwaway repositories with every shape the UI must handle."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

GIT_ENV = {
    "GIT_AUTHOR_NAME": "Alice Example",
    "GIT_AUTHOR_EMAIL": "alice@example.com",
    "GIT_COMMITTER_NAME": "Alice Example",
    "GIT_COMMITTER_EMAIL": "alice@example.com",
    "GIT_CONFIG_NOSYSTEM": "1",
    "HOME": "",  # replaced per test so the user's ~/.gitconfig is ignored
}


class Repo:
    def __init__(self, path: Path, home: Path):
        self.path = path
        self.env = dict(os.environ)
        self.env.update(GIT_ENV)
        self.env["HOME"] = str(home)
        self.tick = 1_700_000_000

    def git(self, *args: str, env=None) -> str:
        e = dict(self.env)
        if env:
            e.update(env)
        out = subprocess.run(["git", "-C", str(self.path), *args], check=True, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, env=e)
        return out.stdout.decode("utf-8").strip()

    def commit(self, msg: str, files=None, author=None) -> str:
        self.tick += 60
        for name, content in (files or {"f.txt": msg}).items():
            p = self.path / name
            p.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(content, bytes):
                p.write_bytes(content)
            else:
                p.write_text(content, encoding="utf-8")
        self.git("add", "-A")
        env = {"GIT_AUTHOR_DATE": "%d +0000" % self.tick, "GIT_COMMITTER_DATE": "%d +0000" % self.tick}
        if author:
            env["GIT_AUTHOR_NAME"], env["GIT_AUTHOR_EMAIL"] = author
        self.git("commit", "-q", "--allow-empty", "-m", msg, env=env)
        return self.git("rev-parse", "HEAD")

    def merge(self, *branches: str, msg: str = "merge") -> str:
        self.tick += 60
        env = {"GIT_AUTHOR_DATE": "%d +0000" % self.tick, "GIT_COMMITTER_DATE": "%d +0000" % self.tick}
        self.git("merge", "-q", "--no-ff", "-m", msg, *branches, env=env)
        return self.git("rev-parse", "HEAD")


def _init(tmp_path: Path, name: str, bare: bool = False) -> Repo:
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    path = tmp_path / name
    path.mkdir()
    repo = Repo(path, home)
    repo.git("init", "-q", *(["--bare"] if bare else []))
    if not bare:
        repo.git("checkout", "-q", "-b", "main")
        repo.git("config", "commit.gpgsign", "false")
        repo.git("config", "log.showSignature", "true")  # must not leak into output
    return repo


def make_program(folder: Path, name: str, python_code: str) -> Path:
    """An executable that runs ``python_code`` with this interpreter, on any OS
    (a .cmd wrapper on Windows, a shell wrapper elsewhere)."""
    script = folder / (name + ".py")
    script.write_text(python_code, encoding="utf-8")
    if os.name == "nt":
        exe = folder / (name + ".cmd")
        exe.write_text('@"%s" "%s" %%*\r\n' % (sys.executable, script), encoding="utf-8")
    else:
        exe = folder / name
        exe.write_text('#!/bin/sh\nexec "%s" "%s" "$@"\n' % (sys.executable, script), encoding="utf-8")
        exe.chmod(0o755)
    return exe


@pytest.fixture(scope="session", autouse=True)
def _private_cache(tmp_path_factory):
    """Settings, window files and launch files go to a throwaway folder, never the user's."""
    old = os.environ.get("GITGRAPH_CACHE_DIR")
    os.environ["GITGRAPH_CACHE_DIR"] = str(tmp_path_factory.mktemp("gitgraph-cache"))
    keep = os.environ.get("GITGRAPH_KEEP_BROWSER")
    os.environ["GITGRAPH_KEEP_BROWSER"] = "0"  # no test leaves a browser or reaper running
    yield
    if keep is None:
        os.environ.pop("GITGRAPH_KEEP_BROWSER", None)
    else:
        os.environ["GITGRAPH_KEEP_BROWSER"] = keep
    if old is None:
        os.environ.pop("GITGRAPH_CACHE_DIR", None)
    else:
        os.environ["GITGRAPH_CACHE_DIR"] = old


@pytest.fixture
def fresh_prefs():
    """No saved settings (theme, diff layout, graph width) for this test."""
    path = os.path.join(os.environ["GITGRAPH_CACHE_DIR"], "prefs.json")
    if os.path.exists(path):
        os.remove(path)
    yield path
    if os.path.exists(path):
        os.remove(path)


@pytest.fixture
def repo(tmp_path: Path) -> Repo:
    """main with a merged feature branch, an open branch, tags and a fake remote."""
    r = _init(tmp_path, "work")
    r.shas = {}
    r.shas["root"] = r.commit("root commit", {"a.txt": "one\n"})
    r.shas["m1"] = r.commit("second on main\n\nA longer body.\nWith two lines.", {"a.txt": "one\ntwo\n"})
    r.git("checkout", "-q", "-b", "feature/x")
    r.shas["f1"] = r.commit("feature work 1", {"b.txt": "b\n"}, author=("Bob Écrivain", "bob@example.org"))
    r.shas["f2"] = r.commit("feature work 2 ✓ ünïcode", {"b.txt": "b\nc\n"})
    r.git("checkout", "-q", "main")
    r.shas["m2"] = r.commit("main moves on", {"c.txt": "c\n"})
    r.shas["merge"] = r.merge("feature/x", msg="Merge branch 'feature/x'")
    r.git("tag", "v1.0")
    r.git("tag", "-a", "v1.1", "-m", "annotated")
    r.git("checkout", "-q", "-b", "wip")
    r.shas["w1"] = r.commit("wip", {"d.txt": "d\n"})
    r.git("checkout", "-q", "main")
    r.git("update-ref", "refs/remotes/origin/main", r.shas["m2"])
    r.git("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
    r.git("update-ref", "refs/notes/commits", r.shas["root"])  # must be ignored
    return r


@pytest.fixture
def empty_repo(tmp_path: Path) -> Repo:
    return _init(tmp_path, "empty")


@pytest.fixture
def make_repo(tmp_path: Path):
    def factory(name: str = "r", bare: bool = False) -> Repo:
        return _init(tmp_path, name, bare=bare)
    return factory
