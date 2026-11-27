"""End-to-end UI checks in a real headless Chromium.

Every feature is exercised (load, hover tooltip, details panel, search,
help, theme switch, keyboard, ref filter) at several window sizes and in
both themes, and after each step a layout audit (tests/e2e/audit.js) looks
for text that is cut off or spills out of its box, overlapping toolbar
controls, misaligned rows and popups outside the window. Any console error
fails the test.

Skipped when no Chromium-family browser or no Node.js with WebSocket
support (>= 20) is available. Set GITGRAPH_SHOTS=<dir> to keep screenshots.
"""

import json
import os
import re
import shutil
import subprocess
import tempfile
import threading

import pytest

from gitgraph.browser import find_chromium
from gitgraph.server import GitGraphServer

HERE = os.path.dirname(os.path.abspath(__file__))
E2E = os.path.join(HERE, "e2e")


def _node_cmd():
    node = shutil.which("node")
    if not node:
        return None
    try:
        out = subprocess.run([node, "--version"], stdout=subprocess.PIPE, timeout=20).stdout.decode()
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.match(r"v(\d+)", out.strip())
    major = int(m.group(1)) if m else 0
    if major >= 22:
        return [node]
    if major >= 20:
        return [node, "--experimental-websocket", "--no-warnings"]
    return None


def _chrome():
    exe = os.environ.get("GITGRAPH_TEST_CHROME") or find_chromium()
    return exe if exe and os.path.exists(exe) else None


NODE = _node_cmd()
CHROME = _chrome()
pytestmark = pytest.mark.skipif(not (NODE and CHROME), reason="needs Node.js >= 20 and a Chromium browser")

with open(os.path.join(E2E, "audit.js"), encoding="utf-8") as _fh:
    AUDIT = _fh.read()


@pytest.fixture(scope="module")
def demo_repo(tmp_path_factory):
    """Gitflow history like a typical project, plus every awkward case."""
    from conftest import _init

    r = _init(tmp_path_factory.mktemp("ui"), "demo")
    r.commit("initial commit", {"README.md": "# demo\n"})
    r.commit("Update README.md", {"README.md": "# demo\n\nmore\n"})
    r.git("tag", "t1.3.0")
    r.git("checkout", "-q", "-b", "development")
    for i, name in enumerate(["port-sides", "routed-links", "a-really-long-feature-branch-name-for-layout-tests"]):
        r.git("checkout", "-q", "-b", "feature/" + name, "development")
        r.commit("wip on " + name, {"src/%s.js" % name: "// %d\n" % i})
        r.commit("XGraph 1.%d.0: %s with a subject long enough to need an ellipsis in narrow windows" % (7 + i, name),
                 {"src/%s.js" % name: "// %d\n// done\n" % i}, author=("Gabriel Lopes", "gabriel@example.com"))
        r.git("tag", "v1.%d.0" % (7 + i))
        r.git("checkout", "-q", "development")
        r.merge("feature/" + name, msg="Merge feature/%s into development (v1.%d.0)" % (name, 7 + i))
    r.git("checkout", "-q", "main")
    r.merge("development", msg="Merge development into main")
    for t in ("release-2026-11", "stable", "lts", "v2.0.0-rc.1"):
        r.git("tag", t)  # many refs on one commit -> "+N" pill
    r.git("checkout", "-q", "-b", "octo-a", "main")
    r.commit("octopus part a", {"a.txt": "a\n"})
    r.git("checkout", "-q", "-b", "octo-b", "main")
    r.commit("octopus part b", {"b.txt": "b\n"})
    r.git("checkout", "-q", "main")
    r.merge("octo-a", "octo-b", msg="Octopus merge of a and b")
    r.commit("Ünïcödé ✓ subject — with emoji 🚀 and <html> & \"quotes\"", {"u.txt": "ü\n"},
             author=("Zoë Ångström-Øvergård", "zoe@example.com"))
    r.git("update-ref", "refs/remotes/origin/main", r.git("rev-parse", "HEAD~1"))
    r.git("update-ref", "refs/remotes/origin/a-very-long-remote-branch-name-that-keeps-going",
          r.git("rev-parse", "HEAD~2"))
    return r


@pytest.fixture(scope="module")
def ui_server(demo_repo):
    srv = GitGraphServer(str(demo_repo.path), auto_exit=False)
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    yield srv
    srv.shutdown()
    t.join(5)


def run_plan(srv, plan, query=""):
    shots = os.environ.get("GITGRAPH_SHOTS")
    if shots:
        os.makedirs(shots, exist_ok=True)
    fd, path = tempfile.mkstemp(suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(plan, fh)
    try:
        out = subprocess.run(
            NODE + [os.path.join(E2E, "cdp.mjs"), CHROME, srv.url + query, path] + ([shots] if shots else []),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=180,
        )
    finally:
        os.remove(path)
    assert out.stdout, out.stderr.decode("utf-8", "replace")[-2000:]
    data = json.loads(out.stdout.decode("utf-8"))
    assert "error" not in data, data
    assert data["logs"] == [], data["logs"]
    return data["results"]


LOADED = "window.__gitgraph && !__gitgraph.state.loading && document.querySelectorAll('.row').length > 0"
MERGE_ROW = "__gitgraph.data().parents.findIndex(function (p) { return p.length > 1; })"


def audit(name):
    return {"eval": AUDIT, "name": "audit:" + name}


def shot(name):
    return {"shot": name, "settle": 250}


def check_audits(results):
    problems = {k: json.loads(v) for k, v in results.items() if k.startswith("audit:")}
    assert problems and all(v == [] for v in problems.values()), {k: v for k, v in problems.items() if v}


@pytest.mark.parametrize("width,height,theme", [(1440, 900, "light"), (1100, 760, "dark"), (820, 640, "light")])
def test_every_feature_renders_cleanly(ui_server, demo_repo, width, height, theme):
    tag = "%dx%d-%s" % (width, height, theme)
    plan = {"width": width, "height": height, "dark": theme == "dark", "steps": [
        {"until": LOADED, "timeout": 60000},
        {"eval": "__gitgraph.data().n", "name": "n"},
        {"eval": "document.documentElement.getAttribute('data-theme')", "name": "theme"},
        audit("load"), shot(tag + "-1-load"),
        # hover a merge dot: tooltip with the full message
        {"moveEval": "JSON.stringify(__gitgraph.dot(%s))" % MERGE_ROW},
        {"until": "!document.getElementById('tooltip').hidden", "timeout": 5000},
        {"wait": 300},
        {"eval": "document.getElementById('tooltip').textContent", "name": "tooltip"},
        audit("tooltip"), shot(tag + "-2-tooltip"),
        # click a commit: details panel with files
        {"clickEval": "JSON.stringify(__gitgraph.dot(%s + 1))" % MERGE_ROW},
        {"until": "!document.getElementById('details').hidden && !/Loading/.test(document.querySelector('.files').textContent)",
         "timeout": 10000},
        {"wait": 200},
        {"eval": "document.querySelector('.files').textContent", "name": "files"},
        audit("details"), shot(tag + "-3-details"),
        {"key": "j"}, {"wait": 400},
        {"eval": "__gitgraph.state.selected", "name": "selectedAfterJ"},
        {"key": "Escape"}, {"wait": 200},
        # search
        {"eval": "document.getElementById('search').focus(); 1"},
        {"type": "feature"}, {"wait": 400}, {"key": "Enter"}, {"wait": 300},
        {"eval": "document.getElementById('search-count').textContent", "name": "searchCount"},
        audit("search"), shot(tag + "-4-search"),
        {"key": "Escape"}, {"wait": 200},
        {"eval": "document.getElementById('viewport').focus(); 1"},
        # help overlay
        {"key": "?"}, {"wait": 200},
        {"eval": "!document.getElementById('overlay').hidden", "name": "helpShown"},
        audit("help"), shot(tag + "-5-help"),
        {"key": "Escape"}, {"wait": 200},
        # theme switch
        {"eval": "document.getElementById('theme').click(); document.documentElement.getAttribute('data-theme')",
         "name": "themeAfterToggle"},
        {"wait": 300},
        audit("toggled-theme"), shot(tag + "-6-other-theme"),
    ]}
    res = run_plan(ui_server, plan)
    total = int(demo_repo.git("rev-list", "--branches", "--remotes", "--tags", "HEAD", "--count"))
    assert res["n"] == total
    assert res["theme"] == theme
    assert "Merge" in res["tooltip"] or "merge" in res["tooltip"]
    assert res["files"] and "Loading" not in res["files"]
    assert res["selectedAfterJ"] >= 0
    assert re.match(r"\d+/\d+", res["searchCount"]), res["searchCount"]
    assert res["helpShown"] is True
    assert res["themeAfterToggle"] == ("dark" if theme == "light" else "light")
    check_audits(res)


def test_single_branch_filter_and_order(ui_server, demo_repo):
    plan = {"width": 1280, "height": 800, "steps": [
        {"until": LOADED, "timeout": 60000},
        {"eval": "var s = document.getElementById('scope'); s.value = 'ref:refs/heads/feature/port-sides';"
                 " s.dispatchEvent(new Event('change')); 1"},
        {"wait": 300},
        {"until": LOADED, "timeout": 30000},
        {"eval": "__gitgraph.data().n", "name": "n"},
        audit("branch-filter"), shot("filter-single-branch"),
        {"eval": "document.querySelector('[data-order=topo]').click(); 1"},
        {"wait": 300},
        {"until": LOADED, "timeout": 30000},
        {"eval": "document.querySelector('[data-order=topo]').getAttribute('aria-pressed')", "name": "topo"},
        audit("topo"),
    ]}
    res = run_plan(ui_server, plan)
    assert res["n"] == int(demo_repo.git("rev-list", "--count", "feature/port-sides"))
    assert res["topo"] == "true"
    check_audits(res)
