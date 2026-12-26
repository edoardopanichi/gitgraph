"""End-to-end checks of the v2 features in a real headless Chromium: the
commit panel (commit, publish, stash, discard), file trees and diffs,
checkout from labels / the picker / the details panel, stacked labels, the
graph not moving when a commit is clicked, and the window shell with one tab
per gitgraph process. Same requirements as test_ui.py (Node >= 20, Chromium).
"""

import json
import os
import subprocess
import threading
import time

import pytest

from conftest import _init
from gitgraph.server import GitGraphServer
from test_ui import AUDIT, CHROME, LOADED, NODE, run_plan

pytestmark = pytest.mark.skipif(not (NODE and CHROME), reason="needs Node.js >= 20 and a Chromium browser")


@pytest.fixture(autouse=True)
def _no_saved_prefs(fresh_prefs):
    yield


def check_audit(results):
    import json
    problems = {k: json.loads(v) for k, v in results.items() if k.startswith("audit:")}
    assert all(v == [] for v in problems.values()), {k: v for k, v in problems.items() if v}


def audit(name):
    return {"eval": AUDIT, "name": "audit:" + name}


def shot(name):
    return {"shot": name, "settle": 300}


def write(repo, name, text):
    p = repo.path / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


@pytest.fixture
def project(tmp_path):
    """A repository with an origin, several branches on one commit, tags, and local changes."""
    origin = _init(tmp_path, "origin.git", bare=True)
    r = _init(tmp_path, "project")
    r.git("config", "user.name", "Alice Example")
    r.git("config", "user.email", "alice@example.com")
    r.commit("Initial layout", {"src/app/main.py": "print('hi')\n", "src/app/util.py": "x = 1\n",
                                "docs/guide/intro.md": "# Intro\n", "README.md": "# project\n"})
    r.commit("Add the parser\n\nWith a body.", {"src/app/parser.py": "def parse(s):\n    return s.split()\n"})
    r.git("tag", "v1.0.0")
    r.git("tag", "release-candidate-with-a-long-name")
    r.git("tag", "stable")
    r.git("remote", "add", "origin", str(origin.path))
    r.git("push", "-q", "-u", "origin", "main")
    for b in ("feature/one", "feature/two", "bugfix/three"):
        r.git("branch", b)
    r.git("checkout", "-q", "-b", "feature/new-panel")
    r.commit("Long file names " + "x" * 30, {"src/" + "very_long_folder_name_" * 2 + "/" + "file_with_a_long_name_" * 2 + ".txt": "1\n"})
    # local changes of every kind
    write(r, "src/app/main.py", "print('hello')\nprint('again')\n")
    write(r, "src/app/util.py", "x = 2\n")
    r.git("add", "src/app/util.py")
    os.remove(str(r.path / "docs" / "guide" / "intro.md"))
    write(r, "notes/todo.txt", "write tests\n")
    write(r, "scratch.tmp", "throw away\n")
    r.origin = origin
    return r


@pytest.fixture
def served(project):
    srv = GitGraphServer(str(project.path), auto_exit=False, watch_interval_s=0.3)
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    yield srv
    srv.shutdown()
    t.join(5)


def js_click(selector):
    return "(function(){var e=document.querySelector(%r); if(!e) return 'missing'; e.click(); return 'ok';})()" % selector


def test_commit_panel_commit_and_publish(served, project):
    res = run_plan(served, {"width": 1440, "height": 900, "steps": [
        {"until": LOADED},
        {"until": "!document.getElementById('changes').hidden && document.getElementById('changes-count').textContent === '5'"},
        {"eval": js_click("#changes"), "name": "open"},
        {"until": "document.querySelectorAll('#changes-panel .trow').length > 0"},
        shot("v2-commit-1-panel"),
        audit("panel"),
        {"eval": "Array.from(document.querySelectorAll('#changes-panel .trow .tname')).map(function(r){return r.textContent;}).join('|')",
         "name": "rows"},
        {"eval": js_click('#changes-panel [data-act="expand"]')},
        {"until": "document.querySelector('#changes-panel .tfile[title=\"src/app/main.py\"]')"},
        # one file out of the commit
        {"eval": "document.querySelector('#changes-panel .tfile[title=\"scratch.tmp\"] .tchk').click(); 1"},
        {"eval": "document.querySelector('#changes-panel .ch-count').textContent", "name": "count"},
        {"eval": "document.querySelector('#changes-panel [data-act=\"primary\"]').textContent", "name": "primaryLabel"},
        {"eval": "document.querySelector('#changes-panel [data-act=\"primary\"]').disabled", "name": "disabledWithoutMessage"},
        # diff of one file, inline then split
        {"eval": "document.querySelector('#changes-panel .tfile[title=\"src/app/main.py\"]').click(); 1"},
        {"until": "document.querySelector('#changes-panel table.diff.inline')"},
        shot("v2-commit-2-diff-inline"),
        {"eval": js_click('#changes-panel [data-mode="split"]')},
        {"until": "document.querySelector('#changes-panel table.diff.split')"},
        shot("v2-commit-3-diff-split"),
        {"eval": "document.querySelector('#changes-panel .ch-msg').focus(); 1"},
        {"type": "Add the commit panel\n\n- folders, checkboxes\n- publish"},
        {"eval": "document.querySelector('#changes-panel .ch-counter').textContent", "name": "counter"},
        shot("v2-commit-4-message"),
        {"eval": js_click('#changes-panel [data-act="primary"]')},
        {"until": "!document.querySelector('#changes-panel .busy') && document.querySelector('#changes-panel .ch-branch').textContent.indexOf('not on a remote') < 0 && document.querySelectorAll('#changes-panel .tfile').length === 1",
         "timeout": 60000},
        {"eval": "document.querySelector('#changes-panel .ch-count').textContent", "name": "countAfter"},
        {"eval": "document.getElementById('toast').textContent", "name": "toast"},
        {"eval": "document.querySelector('#changes-panel .ch-alert').hidden", "name": "noAlert"},
        shot("v2-commit-5-after"),
    ]})
    assert res["rows"].split("|")[:3] == ["docs/guide", "notes", "src/app"], res["rows"]
    assert res["count"] == "4 of 5 selected"
    assert res["primaryLabel"].strip() == "Commit & Publish"
    assert res["disabledWithoutMessage"] is True
    assert res["counter"] == "20/72"
    assert res["noAlert"] is True, res
    assert res["countAfter"] == "0 of 1 selected"  # the file left out stays left out
    assert project.git("log", "-1", "--format=%s") == "Add the commit panel"
    assert project.git("log", "-1", "--format=%b").strip() == "- folders, checkboxes\n- publish"
    assert sorted(project.git("show", "--name-only", "--format=", "HEAD").split("\n")) == [
        "docs/guide/intro.md", "notes/todo.txt", "src/app/main.py", "src/app/util.py"]
    assert project.origin.git("rev-parse", "feature/new-panel") == project.git("rev-parse", "HEAD")
    assert project.git("status", "--porcelain") == "?? scratch.tmp"
    check_audit(res)


def test_discard_and_stash_ask_and_work(served, project):
    res = run_plan(served, {"width": 1280, "height": 800, "steps": [
        {"until": LOADED},
        {"until": "!document.getElementById('changes').hidden"},
        {"key": "C"},
        {"until": "document.querySelectorAll('#changes-panel .trow').length > 0"},
        # only scratch.tmp: untick all, tick it
        {"eval": "document.querySelector('#changes-panel .ch-all input').click(); 1"},
        {"eval": "document.querySelector('#changes-panel .tfile[title=\"scratch.tmp\"] .tchk').click(); 1"},
        {"eval": js_click('#changes-panel [data-act="discard"]')},
        {"until": "document.querySelector('.dialog')"},
        shot("v2-discard-confirm"),
        audit("confirm"),
        {"eval": "document.querySelector('.dialog').textContent", "name": "dialog"},
        {"eval": "document.activeElement.dataset.act", "name": "focus"},
        {"eval": js_click('.dialog [data-act="yes"]')},
        {"until": "!document.querySelector('#changes-panel .tfile[title=\"scratch.tmp\"]')", "timeout": 20000},
        # stash the rest
        {"eval": "document.querySelector('#changes-panel .ch-all input').checked || document.querySelector('#changes-panel .ch-all input').click(); 1"},
        {"eval": js_click('#changes-panel [data-act="stash"]')},
        {"until": "!document.querySelector('#changes-panel .ch-empty').hidden", "timeout": 20000},
        shot("v2-stash-clean"),
        {"eval": "document.getElementById('changes-count').hidden", "name": "badgeHidden"},
    ]})
    assert "Discard 1 change?" in res["dialog"] and "1 new file will be deleted" in res["dialog"]
    assert res["focus"] == "no"  # the safe button has the focus
    assert not (project.path / "scratch.tmp").exists()
    assert project.git("status", "--porcelain") == ""
    assert "WIP" in project.git("stash", "list") or "On feature/new-panel" in project.git("stash", "list")
    assert res["badgeHidden"] is True
    check_audit(res)


def test_discard_is_off_during_a_merge(served, project):
    project.git("add", "-A")
    project.git("commit", "-q", "-m", "local work")
    project.git("checkout", "-q", "-b", "other")
    project.commit("theirs", {"README.md": "# theirs\n", "theirs.txt": "new\n"})
    project.git("checkout", "-q", "feature/new-panel")
    project.commit("ours", {"README.md": "# ours\n"})
    with pytest.raises(subprocess.CalledProcessError):
        project.git("merge", "other")
    panel = "#changes-panel "
    res = run_plan(served, {"width": 1280, "height": 800, "steps": [
        {"until": LOADED},
        {"until": "!document.getElementById('changes').hidden"},
        {"key": "C"},
        {"until": "document.querySelectorAll('#changes-panel .trow').length > 0"},
        {"eval": "document.querySelector('%s[data-act=\"discard\"]').disabled" % panel, "name": "discardOff"},
        {"eval": "document.querySelector('%s[data-act=\"stash\"]').disabled" % panel, "name": "stashOff"},
        {"eval": "document.querySelector('%s.ch-note').textContent" % panel, "name": "note"},
        shot("v2-merge-in-progress"),
        audit("merge"),
    ]})
    assert res["discardOff"] is True and res["stashOff"] is True
    assert "merge is in progress" in res["note"] and "git merge --abort" in res["note"]
    assert (project.path / "theirs.txt").exists()
    check_audit(res)


def test_labels_stack_menu_and_checkout(served, project):
    project.git("stash", "-u", "-q")  # a clean tree, so checkouts are allowed
    res = run_plan(served, {"width": 1440, "height": 900, "steps": [
        {"until": LOADED},
        {"eval": "document.querySelectorAll('.ref-label .pill.stack').length", "name": "stacks"},
        {"eval": "Array.from(document.querySelectorAll('.ref-label .pill.tag')).map(function(p){return p.textContent;}).join('|')",
         "name": "tags"},
        audit("labels"),
        shot("v2-labels"),
        {"moveEval": "var r=document.querySelector('.ref-label .pill.stack[data-stack=\"b\"]').getBoundingClientRect(); JSON.stringify([r.left+r.width/2, r.top+r.height/2])"},
        {"until": "document.querySelector('.pop.reflist')"},
        shot("v2-labels-stack-hover"),
        {"eval": "Array.from(document.querySelectorAll('.pop.reflist .ref-name')).map(function(e){return e.textContent;}).join('|')", "name": "stackList"},
        {"move": [700, 600]},
        {"until": "!document.querySelector('.pop.reflist')"},
        # a plain branch label: click -> menu -> checkout
        {"clickEval": "var p=Array.from(document.querySelectorAll('.ref-label .pill.head')).find(function(e){return e.textContent==='feature/new-panel';}) || document.querySelector('.ref-label .pill.remote'); var r=p.getBoundingClientRect(); JSON.stringify([r.left+r.width/2, r.top+r.height/2])"},
        {"until": "document.querySelector('.pop.menu')"},
        shot("v2-labels-menu"),
        {"eval": "document.querySelector('.pop.menu').textContent", "name": "menu"},
        {"key": "Escape"},
        # picker: filter tags, check one out with the icon
        {"key": "b"},
        {"until": "document.querySelector('.picker-pop .pk-filter') === document.activeElement"},
        shot("v2-picker"),
        audit("picker"),
        {"eval": js_click('.picker-pop [data-kind="tags"]')},
        {"type": "stab"},
        {"eval": "Array.from(document.querySelectorAll('.picker-pop .ref-row')).map(function(e){return e.dataset.ref;}).join('|')", "name": "filtered"},
        {"eval": "document.querySelector('.picker-pop [data-checkout]').title", "name": "coTitle"},
        {"eval": js_click('.picker-pop [data-checkout="refs/tags/stable"]')},
        {"until": "__gitgraph.state.meta && !__gitgraph.state.meta.head.ref", "timeout": 20000},
        # back to a branch from the picker
        {"key": "b"},
        {"until": "document.querySelector('.picker-pop')"},
        {"eval": "document.querySelector('.picker-pop [data-kind=\"tags\"]').getAttribute('aria-pressed')", "name": "kindKept"},
        {"eval": js_click('.picker-pop [data-kind="branches"]')},
        {"type": "feature/one"},
        {"eval": js_click('.picker-pop [data-checkout="refs/heads/feature/one"]')},
        {"until": "__gitgraph.state.meta && __gitgraph.state.meta.head.ref === 'refs/heads/feature/one'", "timeout": 20000},
        shot("v2-after-checkout"),
    ]})
    assert res["stacks"] >= 1
    assert res["tags"].startswith("v1.0.0"), res["tags"]  # versions first, a name always visible
    assert res["stackList"].split("|") == ["bugfix/three", "feature/one", "feature/two", "main"] or \
        set(res["stackList"].split("|")) >= {"bugfix/three", "feature/one", "feature/two"}, res["stackList"]
    # the checked-out branch: its menu says so instead of offering a checkout
    assert res["menu"].startswith("Checked out: feature/new-panel") and "Copy name" in res["menu"]
    assert "Show only this branch" in res["menu"]
    assert res["filtered"] == "refs/tags/stable"
    assert res["coTitle"] == "Checkout"
    assert res["kindKept"] == "true"  # the picker remembers All / Branches / Tags
    assert project.git("rev-parse", "--abbrev-ref", "HEAD") == "feature/one"
    check_audit(res)


def test_checkout_refused_shows_the_reason(served, project):
    project.git("stash", "-u", "-q")
    project.git("checkout", "-q", "main")
    project.commit("main edits main.py", {"src/app/main.py": "print('main')\n"})
    project.git("checkout", "-q", "feature/new-panel")
    write(project, "src/app/main.py", "local edit\n")
    res = run_plan(served, {"steps": [
        {"until": LOADED},
        {"key": "b"},
        {"until": "document.querySelector('.picker-pop')"},
        {"type": "main"},
        {"eval": js_click('.picker-pop [data-checkout="refs/heads/main"]')},
        {"until": "document.querySelector('.dialog')", "timeout": 20000},
        shot("v2-checkout-refused"),
        {"eval": "document.querySelector('.dialog').textContent", "name": "dialog"},
        {"key": "Escape"},
    ]}, allow_logs=r"status of 409")
    assert "Could not check out main" in res["dialog"] and "main.py" in res["dialog"]
    assert project.git("rev-parse", "--abbrev-ref", "HEAD") == "feature/new-panel"
    assert (project.path / "src" / "app" / "main.py").read_text() == "local edit\n"


def test_details_tree_diff_and_no_sideways_jump(served, project):
    res = run_plan(served, {"width": 1440, "height": 900, "steps": [
        {"until": LOADED},
        {"eval": "__gitgraph.dot(0)[0]", "name": "x0"},
        {"clickEval": "var r=document.querySelector('.rows .row .subject').getBoundingClientRect(); JSON.stringify([r.left+20, r.top+r.height/2])"},
        {"until": "document.querySelector('.details .files[data-files-ready]')"},
        {"wait": 300},
        {"eval": "__gitgraph.dot(0)[0]", "name": "x1"},
        {"eval": "document.querySelector('.details').getBoundingClientRect().width", "name": "panelW"},
        shot("v2-details-tree"),
        audit("details"),
        {"eval": js_click('.details [data-tree="expand"]')},
        {"eval": "document.querySelector('.details .tfile').click(); 1"},
        {"until": "document.querySelector('.details table.diff')"},
        shot("v2-details-diff"),
        {"eval": js_click('.details [data-mode="split"]')},
        {"until": "document.querySelector('.details table.diff.split')"},
        {"wait": 300},
        {"eval": "__gitgraph.prefs.diffMode", "name": "mode"},
        {"eval": "__gitgraph.dot(0)[0]", "name": "x2"},
        {"eval": "document.querySelector('.details .co-slot').textContent", "name": "coSlot"},
    ]})
    assert res["x0"] == res["x1"] == res["x2"], res  # opening the panel never moves the graph
    assert res["panelW"] <= 0.5 * 1440 + 1
    assert res["mode"] == "split"
    assert "checked out" in res["coSlot"].lower()
    check_audit(res)


PANEL = "(function(){var p=document.querySelector('.details'),g=p.querySelector('.panel-grip').getBoundingClientRect();" \
        "return JSON.stringify([Math.round(p.getBoundingClientRect().width), Math.round(g.left+g.width/2)]);})()"


def mouse(kind, x, y, buttons=1):
    return {"cdp": "Input.dispatchMouseEvent", "params": {"type": kind, "x": x, "y": y, "button": "left",
                                                          "buttons": buttons, "clickCount": 1}}


def test_panel_resize_full_width_checkout_and_pull_menu(served, project):
    res = run_plan(served, {"width": 1280, "height": 800, "steps": [
        {"until": LOADED},
        {"eval": "__gitgraph.dot(0)[0]", "name": "x0"},
        {"clickEval": "var r=document.querySelector('.rows .row .subject').getBoundingClientRect(); JSON.stringify([r.left+20, r.top+r.height/2])"},
        {"until": "document.querySelector('.details .files[data-files-ready]')"},
        {"eval": PANEL, "name": "before"},
        {"eval": "document.querySelector('.details-head .co-slot').textContent", "name": "coSlot"},
        # drag the left edge 200 px to the left (default width 486 px: the edge is at 794)
        mouse("mouseMoved", 794, 400, 0), mouse("mousePressed", 794, 400), mouse("mouseMoved", 700, 400),
        mouse("mouseMoved", 594, 400), mouse("mouseReleased", 594, 400, 0), {"wait": 300},
        {"eval": PANEL, "name": "after"},
        {"eval": "__gitgraph.prefs.detailsW", "name": "saved"},
        {"eval": "__gitgraph.dot(0)[0]", "name": "x1"},
        shot("v2-details-wider"),
        # full width hides the graph; back to the side shows it where it was
        {"eval": js_click('.details [data-wide]')}, {"wait": 200},
        {"eval": "[Math.round(document.querySelector('.details').getBoundingClientRect().width), getComputedStyle(document.getElementById('viewport')).display].join()", "name": "wide"},
        shot("v2-details-full"),
        {"eval": js_click('.details [data-wide]')}, {"wait": 200},
        {"eval": "getComputedStyle(document.getElementById('viewport')).display", "name": "back"},
        {"eval": "__gitgraph.dot(0)[0]", "name": "x2"},
        # the Fetch button's menu switches it to Pull (this branch has no upstream: git's reason shows)
        {"until": "!document.getElementById('sync').hidden"},
        {"eval": js_click('#fetch-menu')}, {"wait": 100},
        {"eval": "document.querySelectorAll('.sync-pop [data-mode]').length", "name": "items"},
        shot("v2-sync-menu"),
        {"eval": js_click('.sync-pop [data-mode=pull]')},
        {"until": "document.querySelector('.dialog-msg')", "timeout": 30000},
        {"eval": "document.querySelector('.dialog-msg').textContent", "name": "pullMsg"},
        {"eval": "document.getElementById('fetch-text').textContent", "name": "label"},
        {"eval": "__gitgraph.prefs.syncMode", "name": "mode"},
        audit("panel"),
    ]}, allow_logs=r"status of 400")  # the refused pull
    before, after = json.loads(res["before"]), json.loads(res["after"])
    assert before[0] == 486 and abs(before[1] - 794) <= 2, before
    assert abs(after[0] - 686) <= 2 and res["saved"] == after[0]
    assert res["x0"] == res["x1"] == res["x2"]  # resizing never moves the graph sideways
    assert res["wide"] == "1280,none" and res["back"] == "block"
    assert "checked out" in res["coSlot"].lower()
    assert res["items"] == 2
    assert "no upstream" in res["pullMsg"]
    assert res["label"] == "Pull" and res["mode"] == "pull"
    with open(os.path.join(os.environ["GITGRAPH_CACHE_DIR"], "prefs.json"), encoding="utf-8") as fh:
        saved = json.load(fh)
    assert saved["syncMode"] == "pull" and saved["detailsW"] == res["saved"]
    check_audit(res)


def test_first_load_asks_for_the_history_once_and_menu_keys(served, project):
    res = run_plan(served, {"width": 1280, "height": 800, "steps": [
        {"until": LOADED},
        {"eval": "JSON.stringify(performance.getEntriesByType('resource').map(function (e) { return e.name; })"
                 ".filter(function (n) { return /api\\/(log|meta|prefs)/.test(n); }))", "name": "requests"},
        {"until": "!document.getElementById('sync').hidden"},
        {"eval": js_click('#fetch-menu')}, {"wait": 100},
        {"eval": "document.activeElement.dataset.mode", "name": "focus0"},
        {"key": "ArrowDown"}, {"eval": "document.activeElement.dataset.mode", "name": "focus1"},
        {"key": "Escape"}, {"wait": 100},
        {"eval": "!document.querySelector('.sync-pop')", "name": "closed"},
    ]})
    requests = json.loads(res["requests"])
    logs = [r for r in requests if "/api/log?" in r]
    assert len(logs) == 1 and "initial=" in logs[0], requests  # boot.js asked, app.js reused it
    assert sum("/api/meta" in r for r in requests) == 1 and sum("/api/prefs" in r for r in requests) == 1
    assert (res["focus0"], res["focus1"], res["closed"]) == ("fetch", "pull", True)


SECOND = """
import sys, threading, time
sys.path.insert(0, sys.argv[1])
from gitgraph.server import GitGraphServer
srv = GitGraphServer(sys.argv[2], auto_exit=False)
print(srv.launch_url, flush=True)
def tell():
    while not srv.lifetime.ever_connected:
        time.sleep(0.05)
    print("CONNECTED", flush=True)
threading.Thread(target=tell, daemon=True).start()
srv.run()
"""


def test_window_shell_tabs_and_closing(project, tmp_path, fresh_prefs):
    """The first server shows the shell; a second gitgraph joins as a tab, and its
    tab goes away when that process ends (killed, like a closed terminal)."""
    import subprocess
    import sys

    from gitgraph import __version__, browser, cli

    other = _init(tmp_path, "second-repo")
    other.git("config", "user.name", "B")
    other.git("config", "user.email", "b@example.com")
    other.commit("only commit", {"x.txt": "x\n"})
    src = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
    proc = subprocess.Popen([sys.executable, "-c", SECOND, src, str(other.path)], stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL)
    first = GitGraphServer(str(project.path), auto_exit=False)
    thread = threading.Thread(target=first.run, daemon=True)
    thread.start()
    first.app_mode = True
    path = browser.write_window_file(first.port, first.join_secret, __version__)
    other_path = path.replace(os.sep + "%d-" % os.getpid(), os.sep + "%d-" % (os.getpid() + 1))
    os.replace(path, other_path)  # as another process would have written it
    first.window_file = other_path
    out = {}
    try:
        second_url = proc.stdout.readline().decode().strip()
        assert cli.try_join(second_url + "?tab=1")  # queued until the first tab connects

        def kill_second_once_its_tab_is_open():
            out["line"] = proc.stdout.readline().decode().strip()
            # the page must see both tabs (with the second one's title) before this; slow
            # runners need more than a second or two, and the next step waits for the kill
            time.sleep(6.0)
            proc.kill()

        killer = threading.Thread(target=kill_second_once_its_tab_is_open, daemon=True)
        killer.start()
        res = run_plan(first, {"width": 1440, "height": 900, "steps": [
            {"until": "document.querySelectorAll('.tab').length === 2 && document.querySelector('.tab.on .tab-title').textContent === 'second-repo'",
             "timeout": 30000},
            {"eval": "document.getElementById('tabs').hidden", "name": "barHidden"},
            {"eval": "Array.from(document.querySelectorAll('.tab-title')).map(function(e){return e.textContent;}).join('|')", "name": "titles"},
            shot("v2-shell-two-tabs"),
            {"until": "document.querySelectorAll('.tab').length === 1", "timeout": 30000},
            {"eval": "document.getElementById('tabs').hidden", "name": "barHiddenAfter"},
            {"eval": "document.title", "name": "title"},
            shot("v2-shell-one-tab"),
        ]}, query_path="/open/" + first.launch_code, allow_logs=r"ERR_CONNECTION_REFUSED|Failed to load resource")
        killer.join(5)
    finally:
        proc.kill()
        proc.wait(10)
        first.shutdown()
        thread.join(5)
    assert out.get("line") == "CONNECTED"
    assert res["barHidden"] is False and res["titles"] == "project|second-repo"
    assert res["barHiddenAfter"] is True and res["title"] == "project · gitgraph"
