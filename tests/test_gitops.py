"""Working-tree status and the operations behind the buttons (commit, push,
fetch, stash, discard, checkout, open), on real repositories. Only git
features of git 2.24 (Apple's git) are used, so this also runs there."""

import os
import subprocess
import sys

import pytest

from conftest import _init
from gitgraph import gitops


@pytest.fixture
def work(tmp_path):
    """main with two commits, a bare "origin" it tracks, and a feature branch."""
    origin = _init(tmp_path, "origin.git", bare=True)
    r = _init(tmp_path, "work")
    r.git("config", "user.name", "Alice Example")
    r.git("config", "user.email", "alice@example.com")
    r.commit("first", {"a.txt": "one\n", "src/app/main.c": "int main;\n", "docs/readme.md": "# r\n"})
    r.commit("second", {"a.txt": "one\ntwo\n"})
    r.git("remote", "add", "origin", str(origin.path))
    r.git("push", "-q", "-u", "origin", "main")
    r.origin = origin
    return r


def files(st):
    return {f["path"]: f for f in st["files"]}


def all_paths(repo):
    return [f["path"] for f in gitops.status(str(repo.path))["files"]]


def write(repo, name, text):
    p = repo.path / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


# ------------------------------------------------------------------ status
def test_status_lists_every_kind_of_change(work):
    write(work, "a.txt", "one\ntwo\nthree\n")         # modified, unstaged
    write(work, "src/app/main.c", "int main(void);\n")
    work.git("add", "src/app/main.c")                 # modified, staged
    os.remove(str(work.path / "docs" / "readme.md"))  # deleted
    write(work, "new dir/ünï cödé.txt", "x\n")        # untracked, in a new folder
    st = gitops.status(str(work.path))
    f = files(st)
    assert set(f) == {"a.txt", "src/app/main.c", "docs/readme.md", "new dir/ünï cödé.txt"}
    assert f["a.txt"]["status"] == "M" and not f["a.txt"]["staged"] and f["a.txt"]["added"] == 1
    assert f["src/app/main.c"]["staged"] is True
    assert f["docs/readme.md"]["status"] == "D" and f["docs/readme.md"]["deleted"] == 1
    assert f["new dir/ünï cödé.txt"]["untracked"] is True
    assert st["branch"]["head"] == "main" and st["branch"]["upstream"] == "origin/main"
    assert st["branch"]["ahead"] == 0 and st["remotes"] == ["origin"]
    assert st["partialAllowed"] is True and st["inProgress"] is None


def test_parse_status_v2_branch_and_entries():
    data = (b"# branch.oid (initial)\0# branch.head (detached)\0"
            b"1 .M N... 100644 100644 100644 aaa bbb x y.txt\0"
            b"u UU N... 100644 100644 100644 100644 a b c conflict.txt\0? new/\0")
    st = gitops.parse_status_v2(data)
    assert st["branch"]["oid"] is None and st["branch"]["head"] is None
    by = files(st)
    assert by["x y.txt"]["status"] == "M"
    assert by["conflict.txt"]["conflict"] is True
    assert by["new/"]["dir"] is True and by["new/"]["untracked"] is True


def test_status_of_an_unborn_branch(make_repo):
    r = make_repo("fresh")
    write(r, "first.txt", "hello\n")
    st = gitops.status(str(r.path))
    assert st["branch"]["oid"] is None and [f["path"] for f in st["files"]] == ["first.txt"]


# ------------------------------------------------------------------ commit
def test_commit_everything_with_title_and_body(work):
    write(work, "a.txt", "changed\n")
    write(work, "brand new.txt", "n\n")
    seen = all_paths(work)
    res = gitops.commit(str(work.path), seen, seen, "Title line\n\n- first point\n- second point\n")
    assert res["ok"] and res["message"] == "Committed 2 files"
    assert work.git("log", "-1", "--format=%s") == "Title line"
    assert work.git("log", "-1", "--format=%b").strip() == "- first point\n- second point"
    assert gitops.status(str(work.path))["files"] == []


def test_commit_a_subset_keeps_the_rest(work):
    write(work, "a.txt", "changed\n")
    write(work, "src/app/main.c", "int x;\n")
    work.git("add", "src/app/main.c")  # staged but not chosen: stays staged
    write(work, "extra.txt", "e\n")
    seen = all_paths(work)
    gitops.commit(str(work.path), ["a.txt", "extra.txt"], seen, "Only two")
    assert sorted(work.git("show", "--name-only", "--format=", "HEAD").split("\n")) == ["a.txt", "extra.txt"]
    left = files(gitops.status(str(work.path)))
    assert list(left) == ["src/app/main.c"] and left["src/app/main.c"]["staged"] is True


def test_commit_a_deleted_file_only(work):
    os.remove(str(work.path / "docs" / "readme.md"))
    write(work, "a.txt", "keep me out\n")
    seen = all_paths(work)
    gitops.commit(str(work.path), ["docs/readme.md"], seen, "Remove the readme")
    assert work.git("show", "--name-status", "--format=", "HEAD") == "D\tdocs/readme.md"


def test_commit_refuses_unseen_or_stale_files(work):
    write(work, "a.txt", "changed\n")
    seen = all_paths(work)
    write(work, "surprise.txt", "appeared after the list was shown\n")
    with pytest.raises(gitops.OpError) as e:
        gitops.commit(str(work.path), seen, seen, "msg")
    assert e.value.status == 409 and "surprise.txt" in str(e.value)
    with pytest.raises(gitops.OpError) as e:
        gitops.commit(str(work.path), ["not-changed.txt"], all_paths(work), "msg")
    assert e.value.status == 409
    with pytest.raises(gitops.OpError):
        gitops.commit(str(work.path), [], all_paths(work), "msg")
    with pytest.raises(gitops.OpError):
        gitops.commit(str(work.path), all_paths(work), all_paths(work), "   \n ")
    with pytest.raises(gitops.OpError):
        gitops.commit(str(work.path), "a.txt", all_paths(work), "msg")  # not a list


def test_paths_are_literal_never_patterns_or_options(work):
    write(work, "[ab].txt", "a glob pattern on its own\n")
    write(work, "b.txt", "matched by the pattern\n")
    write(work, "-n", "dash\n")
    write(work, "a.txt", "changed\n")
    seen = all_paths(work)
    gitops.commit(str(work.path), ["[ab].txt", "-n"], seen, "odd names")
    assert sorted(work.git("show", "--name-only", "--format=", "HEAD").split("\n")) == ["-n", "[ab].txt"]
    assert sorted(files(gitops.status(str(work.path)))) == ["a.txt", "b.txt"]
    seen = all_paths(work)
    gitops.stash(str(work.path), ["b.txt"], seen)  # stash takes the same care
    assert sorted(files(gitops.status(str(work.path)))) == ["a.txt"]
    write(work, "[ab].txt", "changed again\n")
    seen = all_paths(work)
    gitops.discard(str(work.path), ["[ab].txt"], seen)
    assert sorted(files(gitops.status(str(work.path)))) == ["a.txt"]


def test_merge_in_progress_needs_all_files(work):
    work.git("checkout", "-q", "-b", "other")
    work.commit("other side", {"a.txt": "other\n"})
    work.git("checkout", "-q", "main")
    work.commit("main side", {"a.txt": "main\n"})
    subprocess.run(["git", "-C", str(work.path), "merge", "-q", "other"], env=work.env,
                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    st = gitops.status(str(work.path))
    assert st["inProgress"] == "merge" and st["partialAllowed"] is False
    assert files(st)["a.txt"]["conflict"] is True
    write(work, "a.txt", "resolved\n")
    write(work, "b.txt", "unrelated\n")
    seen = all_paths(work)
    with pytest.raises(gitops.OpError) as e:
        gitops.commit(str(work.path), ["b.txt"], seen, "partial")
    assert e.value.status == 409
    gitops.commit(str(work.path), seen, seen, "Merge other")
    assert len(work.git("log", "-1", "--format=%P").split()) == 2


# ------------------------------------------------------------------ push / fetch
def test_push_and_publish_a_new_branch(work):
    write(work, "a.txt", "pushed\n")
    seen = all_paths(work)
    gitops.commit(str(work.path), seen, seen, "To push")
    assert gitops.status(str(work.path))["branch"]["ahead"] == 1
    res = gitops.push(str(work.path))
    assert res["message"] == "Pushed main"
    assert work.origin.git("rev-parse", "main") == work.git("rev-parse", "HEAD")

    work.git("checkout", "-q", "-b", "feature/new")
    assert gitops.status(str(work.path))["branch"]["upstream"] is None
    res = gitops.push(str(work.path))
    assert res["message"] == "Published feature/new"
    assert gitops.status(str(work.path))["branch"]["upstream"] == "origin/feature/new"
    assert work.origin.git("rev-parse", "feature/new") == work.git("rev-parse", "HEAD")


def test_push_refusals(work, make_repo):
    work.git("checkout", "-q", "--detach")
    with pytest.raises(gitops.OpError, match="detached"):
        gitops.push(str(work.path))
    lonely = make_repo("lonely")
    lonely.git("config", "user.name", "A")
    lonely.git("config", "user.email", "a@example.com")
    lonely.commit("only", {"x": "1"})
    with pytest.raises(gitops.OpError, match="no remote"):
        gitops.push(str(lonely.path))
    with pytest.raises(gitops.OpError, match="no remote"):
        gitops.fetch(str(lonely.path))


def test_fetch_records_when(work, tmp_path):
    other = _init(tmp_path, "other")
    other.git("config", "user.name", "B")
    other.git("config", "user.email", "b@example.com")
    other.git("remote", "add", "origin", str(work.origin.path))
    other.git("fetch", "-q", "origin")
    other.git("checkout", "-q", "-b", "side", "origin/main")
    other.commit("from elsewhere", {"z.txt": "z\n"})
    other.git("push", "-q", "origin", "side")
    res = gitops.fetch(str(work.path))
    assert res["ok"] and res["fetchedAt"] > 0
    assert work.git("rev-parse", "origin/side") == other.git("rev-parse", "HEAD")


def _other_clone(work, tmp_path):
    other = _init(tmp_path, "other")
    other.git("config", "user.name", "B")
    other.git("config", "user.email", "b@example.com")
    other.git("remote", "add", "origin", str(work.origin.path))
    other.git("fetch", "-q", "origin")
    other.git("checkout", "-q", "-b", "main", "origin/main")
    return other


def test_pull_fast_forward_merge_and_up_to_date(work, tmp_path):
    other = _other_clone(work, tmp_path)
    other.commit("upstream work", {"up.txt": "up\n"})
    other.git("push", "-q", "origin", "main")
    res = gitops.pull(str(work.path))
    assert res["message"] == "Pulled into main" and res["fetchedAt"] > 0
    assert work.git("rev-parse", "HEAD") == other.git("rev-parse", "HEAD")
    assert gitops.pull(str(work.path))["message"] == "main is already up to date"
    # diverged: a merge commit with git's own message, no editor
    other.commit("more upstream", {"up2.txt": "u\n"})
    other.git("push", "-q", "origin", "main")
    work.git("config", "pull.rebase", "false")
    work.commit("local", {"local.txt": "l\n"})
    res = gitops.pull(str(work.path))
    assert res["message"] == "Pulled into main"
    assert work.git("log", "-1", "--format=%P").count(" ") == 1
    assert work.git("log", "-1", "--format=%s").startswith("Merge branch")


def test_pull_refusals(work, tmp_path):
    work.git("checkout", "-q", "-b", "lonely")
    with pytest.raises(gitops.OpError, match="no upstream"):
        gitops.pull(str(work.path))
    work.git("checkout", "-q", "--detach")
    with pytest.raises(gitops.OpError, match="detached"):
        gitops.pull(str(work.path))
    # a conflict: git's reason is shown and the merge is left for the user
    work.git("checkout", "-q", "main")
    other = _other_clone(work, tmp_path)
    other.commit("theirs", {"a.txt": "theirs\n"})
    other.git("push", "-q", "origin", "main")
    work.git("config", "pull.rebase", "false")
    work.commit("ours", {"a.txt": "ours\n"})
    with pytest.raises(gitops.OpError, match="(?i)conflict"):
        gitops.pull(str(work.path))
    with pytest.raises(gitops.OpError, match="merge is in progress|in progress"):
        gitops.pull(str(work.path))


# ------------------------------------------------------------------ stash / discard
def test_stash_selected_files(work):
    write(work, "a.txt", "stash me\n")
    write(work, "keep.txt", "stays\n")
    seen = all_paths(work)
    res = gitops.stash(str(work.path), ["a.txt"], seen, "Some work")
    assert res["message"] == "Stashed 1 file"
    assert list(files(gitops.status(str(work.path)))) == ["keep.txt"]
    assert "Some work" in work.git("stash", "list")
    seen = all_paths(work)
    gitops.stash(str(work.path), seen, seen)
    assert gitops.status(str(work.path))["files"] == []
    assert not (work.path / "keep.txt").exists()  # untracked files are stashed too


def test_discard_restores_and_deletes_new_files(work):
    write(work, "a.txt", "oops\n")
    write(work, "src/app/main.c", "staged oops\n")
    work.git("add", "src/app/main.c")
    write(work, "junk.txt", "junk\n")
    write(work, "staged-new.txt", "new\n")
    work.git("add", "staged-new.txt")
    write(work, "keep.txt", "not selected\n")
    seen = all_paths(work)
    chosen = ["a.txt", "src/app/main.c", "junk.txt", "staged-new.txt"]
    res = gitops.discard(str(work.path), chosen, seen)
    assert res["message"] == "Discarded 4 files"
    assert (work.path / "a.txt").read_text() == "one\ntwo\n"
    assert (work.path / "src" / "app" / "main.c").read_text() == "int main;\n"
    assert not (work.path / "junk.txt").exists() and not (work.path / "staged-new.txt").exists()
    assert list(files(gitops.status(str(work.path)))) == ["keep.txt"]


def _conflicted_pull(work, tmp_path):
    """A colleague's push changes a.txt (conflict), main.c (clean) and adds new.txt; pull stops."""
    other = _other_clone(work, tmp_path)
    other.commit("theirs", {"a.txt": "theirs\n", "src/app/main.c": "int theirs;\n", "new.txt": "theirs\n"})
    other.git("push", "-q", "origin", "main")
    work.git("config", "pull.rebase", "false")
    work.commit("ours", {"a.txt": "ours\n"})
    with pytest.raises(gitops.OpError, match="(?i)conflict"):
        gitops.pull(str(work.path))
    return other


@pytest.mark.parametrize("chosen", [None, ["a.txt"], ["src/app/main.c", "new.txt"]],
                         ids=["all", "conflicted", "clean"])
def test_discard_is_refused_during_a_merge(work, tmp_path, chosen):
    # it used to leave the merge open: the next commit then dropped the colleague's
    # changes, and git, which considers them merged, never brought them back
    _conflicted_pull(work, tmp_path)
    seen = all_paths(work)
    assert sorted(seen) == ["a.txt", "new.txt", "src/app/main.c"]
    before = work.git("status", "--porcelain")
    with pytest.raises(gitops.OpError, match="merge is in progress.*git merge --abort") as e:
        gitops.discard(str(work.path), chosen or seen, seen)
    assert e.value.status == 409
    assert work.git("status", "--porcelain") == before  # nothing was touched
    assert (work.path / "new.txt").read_text(encoding="utf-8") == "theirs\n"


def test_a_merge_can_be_finished_or_undone_after_a_refused_discard(work, tmp_path):
    _conflicted_pull(work, tmp_path)
    seen = all_paths(work)
    with pytest.raises(gitops.OpError):
        gitops.discard(str(work.path), seen, seen)
    # the way out the message names; pulling again then brings the changes back
    work.git("merge", "--abort")
    assert gitops.status(str(work.path))["files"] == [] and gitops.in_progress(str(work.path)) is None
    with pytest.raises(gitops.OpError, match="(?i)conflict"):
        gitops.pull(str(work.path))
    write(work, "a.txt", "resolved\n")
    seen = all_paths(work)
    gitops.commit(str(work.path), seen, seen, "Merge theirs")
    gitops.push(str(work.path))
    assert len(work.origin.git("log", "-1", "--format=%P", "main").split()) == 2
    assert work.origin.git("show", "main:src/app/main.c") == "int theirs;"
    assert work.origin.git("show", "main:new.txt") == "theirs"
    write(work, "a.txt", "later edit\n")  # nothing in progress any more: discard works again
    gitops.discard(str(work.path), ["a.txt"], ["a.txt"])
    assert (work.path / "a.txt").read_text(encoding="utf-8") == "resolved\n"


@pytest.mark.parametrize("operation", ["cherry-pick", "revert", "rebase"])
def test_discard_is_refused_during_other_operations(work, operation):
    work.git("checkout", "-q", "-b", "other")
    work.commit("other side", {"a.txt": "other\n", "new.txt": "other\n"})
    work.git("checkout", "-q", "main")
    work.commit("main side", {"a.txt": "main\n", "own.txt": "own\n"})
    work.commit("main again", {"a.txt": "main again\n"})
    args = {"cherry-pick": ["cherry-pick", "other"], "revert": ["revert", "--no-edit", "HEAD~1"],
            "rebase": ["rebase", "other"]}[operation]
    subprocess.run(["git", "-C", str(work.path)] + args, env=work.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert gitops.in_progress(str(work.path)) == operation
    seen, before = all_paths(work), work.git("status", "--porcelain")
    with pytest.raises(gitops.OpError, match="%s is in progress.*git %s --abort" % (operation, operation)) as e:
        gitops.discard(str(work.path), seen, seen)
    assert e.value.status == 409 and work.git("status", "--porcelain") == before
    work.git(operation, "--abort")
    assert gitops.in_progress(str(work.path)) is None
    assert (work.path / "a.txt").read_text(encoding="utf-8") == "main again\n"


def test_a_rebase_stopped_at_a_merge_commit_is_a_rebase(work):
    # MERGE_HEAD exists too: "git merge --abort" would drop the merge and leave the rebase open
    base = work.git("rev-parse", "HEAD")
    work.git("checkout", "-q", "-b", "side")
    work.commit("side", {"a.txt": "side\n"})
    work.git("checkout", "-q", "main")
    work.commit("main", {"a.txt": "main\n"})
    subprocess.run(["git", "-C", str(work.path), "merge", "-q", "side"], env=work.env,
                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    work.commit("merge side", {"a.txt": "both\n"})
    work.git("checkout", "-q", "-b", "onto", base)
    work.commit("onto", {"onto.txt": "x\n"})
    work.git("checkout", "-q", "main")
    subprocess.run(["git", "-C", str(work.path), "rebase", "--rebase-merges", "onto"], env=work.env,
                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert (work.path / ".git" / "MERGE_HEAD").exists()
    assert gitops.in_progress(str(work.path)) == "rebase"


# ------------------------------------------------------------------ checkout
def test_checkout_branch_remote_tag_and_commit(work):
    work.git("branch", "dev")
    work.git("tag", "v1")
    first = work.git("rev-parse", "HEAD~1")
    assert gitops.checkout(str(work.path), ref="refs/heads/dev")["message"] == "Switched to dev"
    work.git("push", "-q", "origin", "dev:remote-only")
    work.git("fetch", "-q", "origin")
    res = gitops.checkout(str(work.path), ref="refs/remotes/origin/remote-only")
    assert res["message"] == "Created remote-only tracking origin/remote-only"
    assert work.git("rev-parse", "--abbrev-ref", "@{u}") == "origin/remote-only"
    assert gitops.checkout(str(work.path), ref="refs/remotes/origin/main")["message"] == "Switched to main"
    res = gitops.checkout(str(work.path), ref="refs/tags/v1")
    assert "detached" in res["message"] and work.git("rev-parse", "HEAD") == work.git("rev-parse", "v1")
    gitops.checkout(str(work.path), sha=first)
    assert work.git("rev-parse", "HEAD") == first
    with pytest.raises(gitops.OpError):
        gitops.checkout(str(work.path), ref="refs/heads/nope")
    with pytest.raises(gitops.OpError):
        gitops.checkout(str(work.path), sha="--orphan")


def test_checkout_refused_by_local_changes_changes_nothing(work):
    work.git("checkout", "-q", "-b", "other")
    work.commit("other a", {"a.txt": "other\n"})
    work.git("checkout", "-q", "main")
    write(work, "a.txt", "my unsaved work\n")
    with pytest.raises(gitops.OpError) as e:
        gitops.checkout(str(work.path), ref="refs/heads/other")
    assert e.value.status == 409 and "a.txt" in str(e.value)
    assert work.git("rev-parse", "--abbrev-ref", "HEAD") == "main"
    assert (work.path / "a.txt").read_text() == "my unsaved work\n"


# ------------------------------------------------------------------ diffs
def test_commit_diff_and_worktree_diff(work):
    sha = work.git("rev-parse", "HEAD")
    d = gitops.commit_diff(str(work.path), sha, "a.txt")
    assert "+two" in d["text"] and not d["binary"]
    with pytest.raises(gitops.OpError):
        gitops.commit_diff(str(work.path), sha, "src/app/main.c")  # not in that commit
    with pytest.raises(gitops.OpError):
        gitops.commit_diff(str(work.path), "HEAD", "a.txt")  # not a commit id
    write(work, "a.txt", "one\nTWO\n")
    assert "+TWO" in gitops.worktree_diff(str(work.path), "a.txt")["text"]
    write(work, "fresh.txt", "l1\nl2\n")
    assert gitops.worktree_diff(str(work.path), "fresh.txt")["text"].endswith("+l1\n+l2\n")
    (work.path / "blob.bin").write_bytes(b"\x00\x01" * 100)
    assert gitops.worktree_diff(str(work.path), "blob.bin")["binary"] is True
    with pytest.raises(gitops.OpError) as e:
        gitops.worktree_diff(str(work.path), "docs/readme.md")  # unchanged
    assert e.value.status == 404


# ------------------------------------------------------------------ open
def test_open_file_rules(work, monkeypatch):
    calls = []
    monkeypatch.setenv("GITGRAPH_EDITOR", "myeditor --wait")
    res = gitops.open_file(str(work.path), "a.txt", launcher=calls.append)
    assert res["ok"] and calls[-1][:2] == ["myeditor", "--wait"] and calls[-1][-1].endswith("a.txt")
    with pytest.raises(gitops.OpError, match="outside"):
        gitops.open_file(str(work.path), "../outside.txt", launcher=calls.append)
    with pytest.raises(gitops.OpError, match="folder"):
        gitops.open_file(str(work.path), "src", launcher=calls.append)
    with pytest.raises(gitops.OpError) as e:
        gitops.open_file(str(work.path), "missing.txt", launcher=calls.append)
    assert e.value.status == 404
    script = "run.bat" if os.name == "nt" else "run.sh"
    (work.path / script).write_bytes(b"\x00not text\x00" * 10)
    if os.name != "nt":
        os.chmod(str(work.path / script), 0o755)
    n = len(calls)
    with pytest.raises(gitops.OpError) as e:
        gitops.open_file(str(work.path), script, launcher=calls.append)
    assert e.value.status == 403 and len(calls) == n  # never started
    (work.path / "pic.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00" * 10)
    gitops.open_file(str(work.path), "pic.png", launcher=calls.append)
    assert calls[-1] == (("startfile", os.path.realpath(str(work.path / "pic.png"))) if os.name == "nt" else
                         (["open", os.path.realpath(str(work.path / "pic.png"))] if sys.platform == "darwin"
                          else ["xdg-open", os.path.realpath(str(work.path / "pic.png"))]))


def test_open_file_never_feeds_odd_names_to_a_batch_file(work, monkeypatch):
    # cmd.exe would run "&calc&" from a file name passed unquoted to code.cmd
    calls = []
    monkeypatch.setenv("GITGRAPH_EDITOR", "C:/tools/edit.cmd" if os.name == "nt" else "/usr/bin/edit.cmd")
    write(work, "x&ver&.txt", "text\n")
    gitops.open_file(str(work.path), "x&ver&.txt", launcher=calls.append)
    if os.name == "nt":
        assert calls[-1][0] == "notepad.exe"
    else:
        assert calls[-1][0].endswith("edit.cmd")  # no cmd.exe outside Windows
    write(work, "plain-name.txt", "text\n")
    gitops.open_file(str(work.path), "plain-name.txt", launcher=calls.append)
    assert calls[-1][0].endswith("edit.cmd")


def test_open_file_shows_unknown_binaries_in_their_folder(work):
    calls = []
    (work.path / "thing.pif").write_bytes(b"MZ\x00\x00" * 10)
    res = gitops.open_file(str(work.path), "thing.pif", launcher=calls.append)
    cmd = calls[-1]
    assert "folder" in res["message"]
    assert cmd.startswith("explorer.exe /select,") if isinstance(cmd, str) else cmd[0] in ("open", "xdg-open")
    assert calls[-1] != ("startfile", os.path.realpath(str(work.path / "thing.pif")))


def test_editor_command_with_a_quoted_path(monkeypatch):
    monkeypatch.setenv("GITGRAPH_EDITOR", '"C:\\Program Files\\Ed\\ed.exe" --wait' if os.name == "nt"
                       else "'/opt/my ed/ed' --wait")
    ed = gitops._editor()
    assert ed[0] in ("C:\\Program Files\\Ed\\ed.exe", "/opt/my ed/ed") and ed[1] == "--wait"


def test_discard_after_rm_cached_restores_the_file(work):
    # `git rm --cached a.txt`, file kept: one row, and discard brings HEAD's version back
    write(work, "a.txt", "local edit\n")
    work.git("rm", "-q", "--cached", "a.txt")
    st = gitops.status(str(work.path))
    rows = [f for f in st["files"] if f["path"] == "a.txt"]
    assert len(rows) == 1 and rows[0]["alsoUntracked"] is True
    gitops.discard(str(work.path), ["a.txt"], all_paths(work))
    assert (work.path / "a.txt").read_text(encoding="utf-8") == "one\ntwo\n"
    assert all_paths(work) == []


def test_discard_of_an_add_add_conflict_goes_back_to_head(work):
    work.git("switch", "-q", "-c", "other")
    work.commit("other both", {"both.txt": "theirs\n"})
    work.git("switch", "-q", "main")
    work.commit("main both", {"both.txt": "ours\n"})
    # --squash: conflicts without a merge in progress (during one, discard is refused)
    subprocess.run(["git", "-C", str(work.path), "merge", "-q", "--squash", "other"], env=work.env,
                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    st = gitops.status(str(work.path))
    assert files(st)["both.txt"]["conflict"] is True and st["inProgress"] is None
    gitops.discard(str(work.path), ["both.txt"], all_paths(work))
    assert (work.path / "both.txt").read_text(encoding="utf-8") == "ours\n"
    assert "both.txt" not in all_paths(work)


def test_checkout_refuses_ref_names_that_look_like_options(work):
    work.git("update-ref", "refs/heads/--orphan=evil", "HEAD")
    with pytest.raises(gitops.OpError, match="starts with"):
        gitops.checkout(str(work.path), ref="refs/heads/--orphan=evil")
    assert (work.path / "a.txt").exists()


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_new_symlink_diff_shows_the_link_not_the_target(work, tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("do not show\n", encoding="utf-8")
    os.symlink(str(secret), str(work.path / "link"))
    res = gitops.worktree_diff(str(work.path), "link")
    assert "do not show" not in res["text"] and str(secret) in res["text"]


def test_discard_a_new_file_edited_after_staging(work):
    write(work, "new.txt", "one\n")
    work.git("add", "new.txt")
    write(work, "new.txt", "two\n")  # AM
    assert files(gitops.status(str(work.path)))["new.txt"]["status"] == "A"
    gitops.discard(str(work.path), ["new.txt"], all_paths(work))
    assert not (work.path / "new.txt").exists() and all_paths(work) == []


def test_discard_refuses_to_delete_a_folder_that_replaced_a_file(work):
    os.remove(str(work.path / "a.txt"))
    write(work, "a.txt/precious.txt", "keep me\n")
    seen = all_paths(work)
    with pytest.raises(gitops.OpError, match="now a folder"):
        gitops.discard(str(work.path), ["a.txt"], seen)
    assert (work.path / "a.txt" / "precious.txt").exists()


def test_discard_refuses_to_delete_a_file_that_replaced_a_folder(work):
    import shutil
    shutil.rmtree(str(work.path / "docs"))
    write(work, "docs", "a file now\n")
    seen = all_paths(work)
    with pytest.raises(gitops.OpError, match="now a file"):
        gitops.discard(str(work.path), ["docs/readme.md"], seen)
    assert (work.path / "docs").read_text(encoding="utf-8") == "a file now\n"


def test_commit_all_keeps_a_git_rm_cached_removal(work):
    work.git("rm", "-q", "--cached", "a.txt")
    write(work, "b.txt", "other\n")
    seen = all_paths(work)
    with pytest.raises(gitops.OpError, match="kept on disk"):
        gitops.commit(str(work.path), ["a.txt"], seen, "partial")
    gitops.commit(str(work.path), seen, seen, "Stop tracking a.txt")
    assert "a.txt" not in work.git("ls-files").split()
    assert (work.path / "a.txt").exists()


def test_commit_error_shows_the_reason_from_stdout():
    with pytest.raises(gitops.OpError, match="nothing to commit"):
        gitops._check((1, b"nothing to commit, working tree clean\n", b"warning: LF will be replaced\n"), "x")


def test_reveal_quotes_paths_with_spaces_on_windows():
    cmd = gitops._reveal(os.path.join(os.sep, "some dir", "a b,c.bin"))
    if os.name == "nt":
        assert cmd == 'explorer.exe /select,"%s"' % os.path.join(os.sep, "some dir", "a b,c.bin")
    else:
        assert isinstance(cmd, list)


@pytest.mark.skipif(os.name != "nt", reason="CreateProcess needs the full name of a command only on Windows")
def test_editor_command_is_resolved_on_windows(monkeypatch):
    monkeypatch.setenv("GITGRAPH_EDITOR", "git --version")
    ed = gitops._editor()
    assert os.path.isabs(ed[0]) and ed[1] == "--version"


def test_rm_cached_of_an_ignored_file_is_never_committed_with_its_local_content(work):
    work.git("rm", "-q", "--cached", "a.txt")
    write(work, ".gitignore", "a.txt\n")
    write(work, "a.txt", "local secret\n")
    write(work, "b.txt", "other\n")
    st = gitops.status(str(work.path))
    assert files(st)["a.txt"].get("alsoUntracked") is True
    seen = all_paths(work)
    with pytest.raises(gitops.OpError, match="kept on disk"):
        gitops.commit(str(work.path), ["a.txt", ".gitignore"], seen, "partial")
    with pytest.raises(gitops.OpError, match="kept on disk"):
        gitops.stash(str(work.path), seen, seen)
    gitops.commit(str(work.path), seen, seen, "Ignore a.txt")
    assert "a.txt" not in work.git("ls-files").split()


@pytest.mark.skipif(not (os.name == "nt" or sys.platform == "darwin"), reason="case-insensitive file systems")
def test_discard_swap_check_ignores_case(work):
    import shutil
    shutil.rmtree(str(work.path / "docs"))
    write(work, "DOCS", "a file now\n")
    seen = all_paths(work)
    with pytest.raises(gitops.OpError, match="now a file"):
        gitops.discard(str(work.path), ["docs/readme.md"], seen)
    assert (work.path / "DOCS").exists()


def test_discard_keeps_ignored_files_in_a_folder_that_replaced_a_file(work):
    os.remove(str(work.path / "a.txt"))
    write(work, ".gitignore", "*.env\n")
    write(work, "a.txt/prod.env", "keep\n")
    seen = all_paths(work)
    with pytest.raises(gitops.OpError, match="now a folder"):
        gitops.discard(str(work.path), ["a.txt"], seen)
    assert (work.path / "a.txt" / "prod.env").exists()


@pytest.mark.skipif(os.name != "nt", reason="only Windows looks in the current folder")
def test_programs_are_never_taken_from_the_current_folder(tmp_path, monkeypatch):
    from gitgraph import gitdata
    (tmp_path / "code.cmd").write_text("@echo off\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ.get("PATH", ""))
    found = gitdata.which("code")
    assert found is None or os.path.dirname(os.path.abspath(found)) != str(tmp_path)


def test_a_file_moved_into_a_folder_of_its_name_commits_normally(work):
    work.git("mv", "a.txt", "tmp-a")
    (work.path / "a.txt").mkdir()
    work.git("mv", "tmp-a", "a.txt/a.txt")
    st = gitops.status(str(work.path))
    assert not files(st)["a.txt"].get("alsoUntracked")
    seen = all_paths(work)
    gitops.commit(str(work.path), seen, seen, "Move a.txt into a folder")
    assert "a.txt/a.txt" in work.git("ls-files").split()


@pytest.mark.skipif(not (os.name == "nt" or sys.platform == "darwin"), reason="case-insensitive file systems")
def test_case_only_rename_is_not_kept_on_disk_and_discards_cleanly(work):
    work.git("mv", "a.txt", "A.txt")
    st = gitops.status(str(work.path))
    assert not any(f.get("alsoUntracked") for f in st["files"])
    seen = all_paths(work)
    gitops.discard(str(work.path), seen, seen)
    assert os.listdir(str(work.path)).count("a.txt") == 1 and all_paths(work) == []
