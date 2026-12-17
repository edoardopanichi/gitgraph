"""Standard large-repository check: git/git (~86k commits, ~280 lanes, ~1000 tags).

Opt-in, because it clones about 100 MB:

    pytest -m large -v -s                      # clones git/git into a temp dir, deletes it after
    GITGRAPH_LARGE_REPO=/path/to/git pytest -m large -v -s   # reuse a clone you keep

Drives the real UI in headless Chrome through every feature on a big, wide history,
records timings (printed with -s) and runs the layout audit after each step. Keep
screenshots with GITGRAPH_SHOTS=<dir>. CI runs it on tags (see .github/workflows/ci.yml).
"""

import os
import shutil
import subprocess
import tempfile
import threading

import pytest

from gitgraph.server import GitGraphServer
from test_ui import CHROME, LOADED, NODE, audit, check_audits, run_plan, shot

pytestmark = [
    pytest.mark.large,
    pytest.mark.skipif(not (NODE and CHROME), reason="needs Node.js >= 20 and a Chromium browser"),
]

GIT_URL = "https://github.com/git/git.git"


@pytest.fixture(scope="module")
def big_repo():
    path = os.environ.get("GITGRAPH_LARGE_REPO")
    if path:
        yield path
        return
    tmp = tempfile.mkdtemp(prefix="gitgraph-large-")
    path = os.path.join(tmp, "git")
    try:
        subprocess.run(["git", "clone", "-q", "--filter=blob:none", "--no-checkout", GIT_URL, path],
                       check=True, timeout=900)
        # what `git gc` does for most users; makes the first screen appear sooner
        subprocess.run(["git", "-C", path, "commit-graph", "write", "--reachable"], check=True, timeout=300)
        yield path
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


@pytest.fixture(scope="module")
def big_server(big_repo):
    srv = GitGraphServer(big_repo, auto_exit=False, avatars=False)
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    yield srv
    srv.shutdown()
    t.join(5)


def expected_count(repo):
    out = subprocess.run(["git", "-C", repo, "rev-list", "--branches", "--remotes", "--tags", "HEAD", "--count"],
                         stdout=subprocess.PIPE, check=True)
    return int(out.stdout)


DONE = "window.__gitgraph && !__gitgraph.state.loading && document.querySelectorAll('.rows .row').length > 0"
FIRST_ROWS = "window.__gitgraph && document.querySelectorAll('.rows .row').length > 0"


@pytest.mark.parametrize("theme", ["dark", "light"])
def test_large_history_every_feature(big_server, big_repo, theme):
    plan = {"width": 1440, "height": 900, "dark": theme == "dark", "steps": [
        {"until": FIRST_ROWS, "timeout": 60000, "name": "ms:first-rows"},
        {"until": DONE, "timeout": 120000, "name": "ms:fully-loaded"},
        {"eval": "__gitgraph.data().n", "name": "n"},
        {"eval": "__gitgraph.data().layout.maxCol + 1", "name": "lanes"},
        {"eval": "document.querySelectorAll('.ref-label').length", "name": "labelsOnScreen"},
        audit("load"), shot("large-%s-1-top" % theme),
        # hover the newest merge: tooltip with the full message
        {"moveEval": "JSON.stringify(__gitgraph.dot(__gitgraph.data().parents.findIndex(function (p) { return p.length > 1; })))"},
        {"until": "!document.getElementById('tooltip').hidden", "timeout": 5000},
        {"wait": 400},
        audit("tooltip"), shot("large-%s-2-tooltip" % theme),
        # jump deep into history and open the details panel there
        {"eval": "__gitgraph.select(45000, {center: true, open: true}); 1"},
        {"until": "!document.getElementById('details').hidden && document.querySelector('.files').dataset.filesReady",
         "timeout": 60000},
        {"wait": 300},
        {"eval": "__gitgraph.state.first <= 45000 && 45000 <= __gitgraph.state.first + 40", "name": "deepVisible"},
        {"eval": "(function () { var d = __gitgraph.dot(45000), r = document.getElementById('graphbody').getBoundingClientRect();"
                 " return d[0] >= r.left && d[0] <= r.right; })()", "name": "deepDotInView"},
        {"eval": "document.querySelectorAll('.files .trow').length", "name": "files"},
        audit("deep-details"), shot("large-%s-3-deep-details" % theme),
        {"key": "Escape"}, {"wait": 200},
        # keyboard: next commit, first parent
        {"key": "j"}, {"wait": 200}, {"key": "p"}, {"wait": 300},
        {"eval": "__gitgraph.state.selected", "name": "afterKeys"},
        # search over 86k subjects
        {"eval": "document.getElementById('search').focus(); 1"},
        {"type": "rebase"}, {"wait": 800}, {"key": "Enter"}, {"wait": 400},
        {"eval": "document.getElementById('search-count').textContent", "name": "search"},
        audit("search"), shot("large-%s-4-search" % theme),
        {"key": "Escape"}, {"wait": 200},
        # one tag only: the branch picker with ~1000 entries, searched
        {"eval": "__gitgraph.openPicker(); 1"}, {"wait": 200},
        audit("picker"), shot("large-%s-5-picker" % theme),
        {"type": "v2.40.0"}, {"wait": 300},
        {"eval": "Array.prototype.some.call(document.querySelectorAll('.pk-list .ref-row .ref-name'),"
                 " function (x) { return x.textContent === 'v2.40.0'; })", "name": "tagScope"},
        {"clickEval": "(function () { var it = Array.prototype.find.call(document.querySelectorAll('.pk-list .ref-row'),"
                      " function (x) { return x.querySelector('.ref-name').textContent === 'v2.40.0'; });"
                      " var r = (it || document.body).getBoundingClientRect();"
                      " return JSON.stringify(it ? [r.left + 20, r.top + r.height / 2] : [5, 5]); })()"},
        {"wait": 400},
        {"eval": "document.getElementById('picker-label').textContent", "name": "tagLabel"},
        {"until": DONE, "timeout": 60000},
        {"eval": "__gitgraph.data().n", "name": "tagN"},
        audit("tag-scope"), shot("large-%s-5-tag-scope" % theme),
    ]}
    res = run_plan(big_server, plan)
    total = expected_count(big_repo)
    print("\n[%s] %d commits, %d lanes: first rows %d ms, fully loaded %d ms; search %s" % (
        theme, res["n"], res["lanes"], res["ms:first-rows"], res["ms:fully-loaded"], res["search"]))
    assert res["n"] == total
    assert res["lanes"] > 50
    assert res["labelsOnScreen"] > 0
    assert res["ms:first-rows"] < 15000  # generous: CI machines are slow; ~1 s on a laptop
    assert res["ms:fully-loaded"] < 60000  # ~2.5 s on a laptop
    assert res["deepVisible"] is True and res["deepDotInView"] is True
    assert res["files"] > 0  # blobless clone: names without counts, never a network fetch
    assert res["afterKeys"] > 45000
    found, _, rest = res["search"].partition("/")
    assert int(rest.split()[0].replace(",", "").replace(".", "")) > 100, res["search"]
    if res["tagScope"]:
        assert res["tagLabel"] == "v2.40.0"
        assert 50000 < res["tagN"] < total
    check_audits(res)


def test_large_history_lazy_loading_and_scaled_scroll(big_server, big_repo):
    """The code paths for histories above 200k (lazy loading) and 536k (scaled scrollbar)
    commits, forced on git/git with smaller thresholds."""
    plan = {"width": 1280, "height": 800, "steps": [
        {"until": "window.__gitgraph && __gitgraph.state.paused", "timeout": 60000},
        {"eval": "__gitgraph.data().n", "name": "pausedAt"},
        {"key": "End"}, {"wait": 2000},
        {"eval": "__gitgraph.data().n", "name": "afterEnd"},
        {"wheel": [700, 400, 0, 280]}, {"wait": 200},
        {"eval": "document.getElementById('viewport').scrollHeight", "name": "scrollHeight"},
        audit("lazy"),
    ]}
    res = run_plan(big_server, plan, query="?eager=5000&prefetch=3000&maxscroll=100000")
    assert 5000 <= res["pausedAt"] < 20000
    assert res["afterEnd"] > res["pausedAt"]  # scrolling to the end loads more
    assert res["scrollHeight"] <= 100000 + 100  # scaled (plus the header): never the full ~2.4M px
    check_audits(res)
