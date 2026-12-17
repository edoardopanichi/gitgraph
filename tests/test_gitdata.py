import os
import stat
import subprocess

import pytest

from gitgraph import gitdata


def read_log(repo_path, **kw):
    args = gitdata.log_args(**kw)
    proc = gitdata.start_log(str(repo_path), args)
    out, _ = proc.communicate()
    assert proc.returncode == 0
    rows = []
    for line in out.decode("utf-8").splitlines():
        f = line.split("\x1f")
        assert len(f) == len(gitdata.LOG_FIELDS), line
        rows.append(f)
    return rows


def test_find_repo_from_subdir(repo):
    sub = repo.path / "deep" / "er"
    sub.mkdir(parents=True)
    assert gitdata.find_repo(str(sub)) == str(repo.path.resolve())


def test_find_repo_from_git_dir(repo):
    found = gitdata.find_repo(str(repo.path / ".git"))
    assert found.endswith(".git")
    assert len(read_log(found)) == len(repo.shas)


def test_find_repo_errors(tmp_path):
    with pytest.raises(gitdata.GitError):
        gitdata.find_repo(str(tmp_path / "missing"))
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(gitdata.GitError):
        gitdata.find_repo(str(plain))


def test_find_repo_bare(make_repo, repo):
    bare = make_repo("bare.git", bare=True)
    repo.git("push", "-q", str(bare.path), "main")
    found = gitdata.find_repo(str(bare.path))
    assert found.rstrip("/").endswith("bare.git")
    # HEAD of a fresh bare repo may be unborn (git < 2.28 defaults to master)
    has_head = gitdata.head_info(found)["sha"] is not None
    rows = read_log(found, has_head=has_head)
    assert len(rows) == 6  # everything reachable from main


def test_list_refs(repo):
    refs = {r.full: r for r in gitdata.list_refs(str(repo.path))}
    assert refs["refs/heads/main"].kind == "head"
    assert refs["refs/heads/feature/x"].name == "feature/x"
    assert refs["refs/remotes/origin/main"].kind == "remote"
    assert "refs/remotes/origin/HEAD" not in refs  # symbolic refs are skipped
    assert "refs/notes/commits" not in refs
    # both tags resolve to the merge commit; the annotated one is peeled
    assert refs["refs/tags/v1.0"].sha == repo.shas["merge"]
    assert refs["refs/tags/v1.1"].sha == repo.shas["merge"]
    assert refs["refs/tags/v1.1"].kind == "tag"


def test_tag_on_tree_is_skipped(repo):
    tree = repo.git("rev-parse", "HEAD^{tree}")
    repo.git("tag", "tree-tag", tree)
    names = [r.name for r in gitdata.list_refs(str(repo.path))]
    assert "tree-tag" not in names


def test_head_info(repo, empty_repo):
    info = gitdata.head_info(str(repo.path))
    assert info == {"sha": repo.shas["merge"], "ref": "refs/heads/main"}
    repo.git("checkout", "-q", "--detach", repo.shas["m1"])
    assert gitdata.head_info(str(repo.path)) == {"sha": repo.shas["m1"], "ref": None}
    assert gitdata.head_info(str(empty_repo.path)) == {"sha": None, "ref": "refs/heads/main"}


def test_log_all_scope(repo):
    rows = read_log(repo.path)
    shas = [r[0] for r in rows]
    assert set(shas) == set(repo.shas.values())
    assert shas.index(repo.shas["merge"]) < shas.index(repo.shas["f2"]) < shas.index(repo.shas["root"])
    merge = rows[shas.index(repo.shas["merge"])]
    assert merge[1].split() == [repo.shas["m2"], repo.shas["f2"]]
    by_sha = {r[0]: r for r in rows}
    assert by_sha[repo.shas["f1"]][4] == "Bob Écrivain"
    assert by_sha[repo.shas["f2"]][6] == "feature work 2 ✓ ünïcode"
    assert by_sha[repo.shas["m1"]][6] == "second on main"  # subject only


def test_log_scopes(repo):
    head = [r[0] for r in read_log(repo.path, scope="head")]
    assert repo.shas["w1"] not in head and repo.shas["merge"] in head
    local = [r[0] for r in read_log(repo.path, scope="local")]
    assert repo.shas["w1"] in local
    only = [r[0] for r in read_log(repo.path, scope="refs", refs=["refs/heads/feature/x"])]
    assert only == [repo.shas["f2"], repo.shas["f1"], repo.shas["m1"], repo.shas["root"]]
    capped = read_log(repo.path, max_count=2)
    assert len(capped) == 2
    topo = read_log(repo.path, order="topo")
    assert len(topo) == len(repo.shas)


def test_log_args_validation():
    with pytest.raises(ValueError):
        gitdata.log_args(order="random")
    with pytest.raises(ValueError):
        gitdata.log_args(scope="everything")
    with pytest.raises(ValueError):
        gitdata.log_args(scope="refs", refs=["--output=/tmp/x"])
    assert gitdata.log_args(scope="head", has_head=False) == []
    args = gitdata.log_args(scope="all", remotes=False, tags=False)
    assert "--remotes" not in args and "--tags" not in args and args[-1] == "--"


def test_log_empty_repo(empty_repo):
    assert gitdata.log_args(has_head=False, scope="head") == []
    args = gitdata.log_args(has_head=False)
    proc = gitdata.start_log(str(empty_repo.path), args)
    out, _ = proc.communicate()
    assert out == b""


def test_commit_details(repo):
    d = gitdata.commit_details(str(repo.path), repo.shas["m1"])
    assert d["message"] == "second on main\n\nA longer body.\nWith two lines."
    assert d["parents"] == [repo.shas["root"]]
    assert d["author"] == "Alice Example"
    assert d["authorTime"] > 0
    with pytest.raises(ValueError):
        gitdata.commit_details(str(repo.path), "HEAD; rm -rf /")
    with pytest.raises(gitdata.GitError):
        gitdata.commit_details(str(repo.path), "deadbeef" * 5)


def test_commit_files(repo):
    root = gitdata.commit_files(str(repo.path), repo.shas["root"])
    assert root["files"] == [{"added": 1, "deleted": 0, "path": "a.txt", "status": "A"}]
    merge = gitdata.commit_files(str(repo.path), repo.shas["merge"])
    assert merge["merge"] is True
    assert {f["path"] for f in merge["files"]} == {"b.txt"}  # vs first parent


def test_commit_files_rename_and_binary(repo):
    repo.git("mv", "a.txt", "renamed.txt")
    sha = repo.commit("rename + binary", {"img.bin": b"\x00\x01\x02" * 50})
    files = {f["path"]: f for f in gitdata.commit_files(str(repo.path), sha)["files"]}
    assert files["renamed.txt"]["from"] == "a.txt"
    assert files["renamed.txt"]["status"] == "R"
    assert files["img.bin"]["added"] is None
    assert files["img.bin"]["status"] == "A"


def test_commit_files_status_letters(repo):
    repo.commit("base", {"keep.txt": "1\n", "gone.txt": "x\n"})
    repo.git("rm", "-q", "gone.txt")
    sha = repo.commit("modify, delete, add", {"keep.txt": "2\n", "new.txt": "n\n"})
    files = {f["path"]: f["status"] for f in gitdata.commit_files(str(repo.path), sha)["files"]}
    assert files == {"keep.txt": "M", "gone.txt": "D", "new.txt": "A"}


def test_parse_numstat_z():
    data = b"1\t2\tsrc/x.py\x003\t0\t\x00old name.txt\x00new\tname.txt\x00-\t-\tbin\x00"
    assert gitdata._parse_numstat_z(data) == [
        {"added": 1, "deleted": 2, "path": "src/x.py"},
        {"added": 3, "deleted": 0, "path": "new\tname.txt", "from": "old name.txt"},
        {"added": None, "deleted": None, "path": "bin"},
    ]


def test_is_sha():
    assert gitdata.is_sha("abcd")
    assert gitdata.is_sha("A" * 40)
    assert not gitdata.is_sha("abc")
    assert not gitdata.is_sha("-abc")
    assert not gitdata.is_sha("")
    assert not gitdata.is_sha("g" * 40)


def test_repo_signature_changes(repo):
    before = gitdata.repo_signature(str(repo.path))
    assert before == gitdata.repo_signature(str(repo.path))
    repo.commit("another")
    after = gitdata.repo_signature(str(repo.path))
    assert after != before
    repo.git("checkout", "-q", "wip")
    switched = gitdata.repo_signature(str(repo.path))
    assert switched != after  # branch switch counts
    repo.git("update-ref", "refs/notes/other", repo.shas["root"])
    assert gitdata.repo_signature(str(repo.path)) == switched  # refs we do not draw are ignored


def test_signature_config_does_not_leak(repo):
    # log.showSignature=true is set in the fixture; output must stay parseable
    rows = read_log(repo.path)
    assert all(len(r[0]) == 40 for r in rows)


def test_git_missing(monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError()))
    with pytest.raises(gitdata.GitError, match="not found"):
        gitdata.run_git(".", ["status"])


@pytest.mark.skipif(os.name == "nt", reason="Windows cannot have folder names ending in a space")
def test_find_repo_folder_ending_in_space(make_repo):
    r = make_repo("trailing space ")
    r.commit("one")
    assert gitdata.find_repo(str(r.path)) == os.path.normpath(str(r.path.resolve()))


def test_unusual_refs_are_listed(repo):
    # U+2028 is not a line break for git; tags of tags must be peeled fully
    repo.git("branch", "odd name")
    repo.git("tag", "-a", "inner", "-m", "inner", repo.shas["m1"])
    repo.git("tag", "-a", "outer", "-m", "outer", "inner")
    refs = {r.name: r for r in gitdata.list_refs(str(repo.path))}
    assert refs["odd name"].sha == repo.shas["merge"]
    assert refs["outer"].sha == repo.shas["m1"]
    assert refs["inner"].sha == repo.shas["m1"]


def test_signature_notices_unshallow(repo, make_repo):
    clone = make_repo("shallow")
    clone.git("fetch", "-q", "--depth", "1", str(repo.path), "main")
    clone.git("checkout", "-q", "-B", "main", "FETCH_HEAD")
    before = gitdata.repo_signature(str(clone.path))
    clone.git("fetch", "-q", "--unshallow", str(repo.path), "main")
    assert gitdata.repo_signature(str(clone.path)) != before  # same refs, more history
    # the shallow file's path may come from a function (asked while git lists the refs)
    path = gitdata.shallow_file(str(clone.path))
    assert gitdata.repo_signature(str(clone.path), lambda: path) == gitdata.repo_signature(str(clone.path), path)
    assert gitdata.repo_signature(str(clone.path), lambda: None) == gitdata.repo_signature(str(clone.path))


def test_commit_files_without_file_contents(repo):
    """Partial clones: no line counts, but the changed paths are still listed."""
    sha = repo.commit("unique content", {"only-here.txt": "a unique blob 7f3c\n"})
    blob = repo.git("rev-parse", sha + ":only-here.txt")
    obj = os.path.join(str(repo.path), ".git", "objects", blob[:2], blob[2:])
    os.chmod(obj, stat.S_IWRITE)  # git's object files are read-only (Windows refuses to delete them)
    os.remove(obj)  # loose object
    os.remove(os.path.join(str(repo.path), "only-here.txt"))  # git would otherwise reuse the work tree copy
    res = gitdata.commit_files(str(repo.path), sha)
    assert res["limited"] is True
    assert res["files"] == [{"added": None, "deleted": None, "path": "only-here.txt", "status": "A"}]


def _git_version():
    out = subprocess.run(["git", "--version"], stdout=subprocess.PIPE).stdout.decode()
    return tuple(int(x) for x in out.split()[2].split(".")[:2])


@pytest.mark.skipif(_git_version() < (2, 44), reason="git < 2.44 fetches missing objects (no GIT_NO_LAZY_FETCH)")
def test_blobless_clone_details_and_files(repo, tmp_path, monkeypatch):
    """A blobless clone: details of a merge work (git 2.53 computed the merge diff under
    `show -s` and failed), and missing blobs are detected before `--numstat` asks for them
    (git spends seconds scanning the promisor packs before it fails)."""
    repo.git("config", "uploadpack.allowFilter", "true")
    repo.git("checkout", "-q", "-b", "move")
    repo.git("mv", "a.txt", "moved.txt")
    repo.commit("rename", {"moved.txt": "one\ntwo\nthree\n"})
    repo.git("checkout", "-q", "main")
    rename_merge = repo.merge("move", msg="Merge a rename")
    path = str(tmp_path / "blobless")
    url = "file://" + ("/" if os.name == "nt" else "") + str(repo.path).replace("\\", "/")
    repo.git("clone", "-q", "--filter=blob:none", "--no-checkout", url, path)
    assert gitdata.is_partial_clone(path) is True
    assert gitdata.is_partial_clone(str(repo.path)) is False

    d = gitdata.commit_details(path, repo.shas["merge"])
    assert d["parents"] == [repo.shas["m2"], repo.shas["f2"]]
    assert gitdata.commit_details(path, rename_merge)["message"] == "Merge a rename"
    assert {f["path"] for f in gitdata.commit_files(path, rename_merge)["files"]} == {"a.txt", "moved.txt"}

    calls = []
    real = gitdata.run_git
    monkeypatch.setattr(gitdata, "run_git", lambda r, args, **kw: calls.append(list(args)) or real(r, args, **kw))
    res = gitdata.commit_files(path, repo.shas["merge"])
    assert res["limited"] is True and res["merge"] is True
    assert res["files"] == [{"added": None, "deleted": None, "path": "b.txt", "status": "A"}]
    assert not any("--numstat" in a for a in calls)

    repo.git("-C", path, "checkout", "-q", "main")  # fetches the blobs of main's tree from the local "server"
    res = gitdata.commit_files(path, repo.shas["m2"])
    assert res["limited"] is False
    assert res["files"] == [{"added": 1, "deleted": 0, "path": "c.txt", "status": "A"}]


def test_watcher_polls_once_and_tracks_ref_and_head_changes(repo, monkeypatch):
    from gitgraph.server import Broadcaster, Lifetime, RepoWatcher

    repo.git("branch", "same")
    repo.git("pack-refs", "--all")
    watcher = RepoWatcher(str(repo.path), Lifetime(), Broadcaster())
    initial = watcher.current()
    calls = []
    real = gitdata.run_git
    monkeypatch.setattr(gitdata, "run_git", lambda r, args, **kw: calls.append(args[0]) or real(r, args, **kw))
    assert watcher.current() == initial
    assert calls == ["for-each-ref"]
    repo.git("checkout", "-q", "same")
    switched = watcher.current()
    assert switched != initial
    repo.git("checkout", "-q", "--detach")
    detached = watcher.current()
    assert detached != switched
    repo.git("checkout", "-q", "--detach", repo.shas["m1"])
    moved = watcher.current()
    assert moved != detached
    repo.git("tag", "added")
    tagged = watcher.current()
    assert tagged != moved
    repo.git("fetch", "-q", ".", "refs/heads/main:refs/remotes/origin/fetched")
    assert watcher.current() != tagged


def test_unborn_head_with_other_branches(repo):
    repo.git("symbolic-ref", "HEAD", "refs/heads/unborn")
    path = str(repo.path)
    assert gitdata.refs_and_head(path)[1] == {"sha": None, "ref": "refs/heads/unborn"}
    assert len(read_log(path)) == len(repo.shas)
    sig = gitdata.repo_signature(path)
    repo.git("symbolic-ref", "HEAD", "refs/heads/another")
    assert gitdata.repo_signature(path) != sig


def test_worktree_head_and_shared_shallow_path(repo, tmp_path):
    other = str(tmp_path / "linked")
    repo.git("worktree", "add", "-q", other, "wip")
    path = str(repo.path)
    assert gitdata.refs_and_head(other)[1] == {"sha": repo.shas["w1"], "ref": "refs/heads/wip"}
    assert gitdata.repo_signature(path) != gitdata.repo_signature(other)
    assert os.path.normpath(gitdata.shallow_file(other)) == os.path.normpath(gitdata.shallow_file(path))


def test_default_log_on_empty_repo(empty_repo):
    assert read_log(empty_repo.path) == []


def test_files_single_call_and_no_change_merge(repo, monkeypatch):
    path = str(repo.path)
    assert not gitdata.is_partial_clone(path)
    calls = []
    real = gitdata.run_git
    monkeypatch.setattr(gitdata, "run_git", lambda r, args, **kw: calls.append(args[0]) or real(r, args, **kw))
    assert gitdata.commit_files(path, repo.shas["m2"])["total"] == 1
    assert calls == ["log"]
    repo.git("merge", "-q", "-s", "ours", "--no-ff", "-m", "unchanged", "wip")
    result = gitdata.commit_files(path, repo.git("rev-parse", "HEAD"))
    assert result["merge"] and result["files"] == [] and not result["limited"]


def test_raw_paths_keep_control_characters():
    raw = b":000000 100644 0000000 abcd123 A\0path\twith\nnewline\0:160000 160000 1111111 2222222 M\0sub\0"
    files, blobs = gitdata._parse_raw_z(raw)
    assert blobs == {b"abcd123"}
    assert files[0] == {"added": None, "deleted": None, "path": "path\twith\nnewline", "status": "A"}
    assert files[1]["path"] == "sub"


@pytest.mark.skipif(_git_version() < (2, 45), reason="git init --ref-format needs git 2.45")
def test_reftable_signature_and_head(tmp_path):
    from conftest import Repo

    path = tmp_path / "reftable"
    path.mkdir()
    r = Repo(path, tmp_path)
    r.git("init", "-q", "--ref-format=reftable")
    r.git("symbolic-ref", "HEAD", "refs/heads/main")
    sha = r.commit("initial")
    r.git("branch", "alias")
    before = gitdata.repo_signature(str(path))
    r.git("checkout", "-q", "alias")
    assert gitdata.repo_signature(str(path)) != before
    assert gitdata.refs_and_head(str(path))[1] == {"sha": sha, "ref": "refs/heads/alias"}


def test_head_info_matches_the_two_call_answer(repo, make_repo, empty_repo):
    """The one-call head_info gives the same answer as asking separately, for every HEAD shape."""
    def same(path):
        assert gitdata.head_info(str(path)) == gitdata._head_info_slow(str(path))
        return gitdata.head_info(str(path))

    assert same(repo.path) == {"sha": repo.shas["merge"], "ref": "refs/heads/main"}
    assert same(empty_repo.path) == {"sha": None, "ref": "refs/heads/main"}  # unborn
    wt = repo.path.parent / "linked"
    repo.git("worktree", "add", "-q", str(wt), "wip")
    assert same(wt) == {"sha": repo.shas["w1"], "ref": "refs/heads/wip"}  # linked worktree
    bare = make_repo("bare", bare=True)
    bare.git("fetch", "-q", str(repo.path), "main:main")
    bare.git("symbolic-ref", "HEAD", "refs/heads/main")
    assert same(bare.path) == {"sha": repo.shas["merge"], "ref": "refs/heads/main"}
    repo.git("checkout", "-q", "--orphan", "fresh")  # orphan: unborn, other branches exist
    assert same(repo.path) == {"sha": None, "ref": "refs/heads/fresh"}
    repo.git("checkout", "-q", "-f", "--detach", "main")
    assert same(repo.path) == {"sha": repo.shas["merge"], "ref": None}


def test_find_repo_worktree_and_git_dir_of_worktree(repo):
    wt = repo.path.parent / "linked wt"
    repo.git("worktree", "add", "-q", str(wt), "wip")
    assert gitdata.find_repo(str(wt / ".")) == os.path.normpath(str(wt.resolve()))
    assert gitdata.find_repo(str(repo.path / ".git" / "refs")) == os.path.normpath(str((repo.path / ".git").resolve()))


def test_log_scopes_naming_head_work_without_commits(empty_repo, repo):
    for scope in ("all", "local", "head"):
        args = gitdata.log_args(scope=scope)
        assert "--ignore-missing" in args
        out = subprocess.run(gitdata.git_cmd(str(empty_repo.path), args), stdout=subprocess.PIPE)
        assert out.returncode == 0 and out.stdout == b""
    # a named ref that vanished must still fail
    args = gitdata.log_args(scope="refs", refs=["refs/heads/gone"])
    assert "--ignore-missing" not in args
    assert subprocess.run(gitdata.git_cmd(str(repo.path), args), stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE).returncode != 0


def test_git_runs_with_block_buffered_output():
    assert gitdata._env()["GIT_FLUSH"] == "0"
