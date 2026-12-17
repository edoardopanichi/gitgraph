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
        r.commit("Release 1.%d.0: %s with a subject long enough to need an ellipsis in narrow windows" % (7 + i, name),
                 {"src/%s.js" % name: "// %d\n// done\n" % i}, author=("Bob Example", "bob@example.com"))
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
    body = "\n".join("line %d of a very long commit message body" % i for i in range(60))
    r.commit("Long message\n\n" + body, {"long.txt": "x\n"})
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


def run_plan(srv, plan, query="", query_path=None, allow_logs=None):
    """Run ``plan`` on the page (srv.url + query), or on another path of the server.

    allow_logs: a regular expression for console messages the check expects
    (an HTTP error the page shows to the user, say)."""
    shots = os.environ.get("GITGRAPH_SHOTS")
    if shots:
        os.makedirs(shots, exist_ok=True)
    fd, path = tempfile.mkstemp(suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(plan, fh)
    try:
        out = subprocess.run(
            NODE + [os.path.join(E2E, "cdp.mjs"), CHROME,
                    ("http://127.0.0.1:%d%s" % (srv.port, query_path)) if query_path else srv.url + query, path] + ([shots] if shots else []),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=180,
        )
    finally:
        os.remove(path)
    assert out.stdout, out.stderr.decode("utf-8", "replace")[-2000:]
    data = json.loads(out.stdout.decode("utf-8"))
    assert "error" not in data, data
    logs = [line for line in data["logs"] if not (allow_logs and re.search(allow_logs, line))]
    assert logs == [], data["logs"]
    return data["results"]


@pytest.fixture(autouse=True)
def _no_saved_prefs(fresh_prefs):
    """Every check starts from the default settings (the theme toggle saves one)."""
    yield


LOADED = "window.__gitgraph && !__gitgraph.state.loading && document.querySelectorAll('.rows .row').length > 0"
MERGE_ROW = "__gitgraph.data().parents.findIndex(function (p) { return p.length > 1; })"


def audit(name):
    return {"eval": AUDIT, "name": "audit:" + name}


def shot(name):
    return {"shot": name, "settle": 250}


def check_audits(results):
    problems = {k: json.loads(v) for k, v in results.items() if k.startswith("audit:")}
    assert problems and all(v == [] for v in problems.values()), {k: v for k, v in problems.items() if v}


@pytest.mark.parametrize("width,height,theme", [
    (1440, 900, "light"), (1100, 760, "dark"), (820, 640, "light"), (700, 600, "dark"), (540, 640, "light"),
])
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
        {"key": "j"}, {"wait": 600},
        {"eval": "__gitgraph.state.selected", "name": "selectedAfterJ"},
        {"eval": "document.getElementById('live').textContent", "name": "announced"},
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
        {"eval": "document.activeElement && document.activeElement.className", "name": "helpFocus"},
        audit("help"), shot(tag + "-5-help"),
        {"key": "Escape"}, {"wait": 200},
        # branch picker: "b" opens it with the cursor in its search box
        {"key": "b"}, {"wait": 200},
        {"eval": "!!document.querySelector('.picker-pop') && document.activeElement.className", "name": "pickerFocus"},
        {"eval": "Array.prototype.map.call(document.querySelectorAll('.pick-pill'), function (b) { return b.textContent; }).join(',')",
         "name": "quick"},
        audit("picker"), shot(tag + "-6-picker"),
        {"type": "port"}, {"wait": 200},
        {"eval": "Array.prototype.map.call(document.querySelectorAll('.pk-list .ref-name'), function (b) { return b.textContent; }).join(',')",
         "name": "pickerFound"},
        audit("picker-search"), shot(tag + "-7-picker-search"),
        {"key": "Escape"}, {"wait": 100},
        {"eval": "!document.querySelector('.picker-pop')", "name": "afterEsc"},
        # the graph's keys work again once the picker is closed
        {"key": "/"}, {"wait": 100},
        {"eval": "document.activeElement.id", "name": "afterPickerSlash"},
        {"key": "Escape"}, {"wait": 100},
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
    assert "of %d" % total in res["announced"]  # screen-reader announcement
    assert re.match(r"\d+/\d+", res["searchCount"]), res["searchCount"]
    assert res["helpShown"] is True
    assert res["helpFocus"] == "help-card"
    assert res["themeAfterToggle"] == ("dark" if theme == "light" else "light")
    assert res["pickerFocus"] == "pk-filter"
    assert res["quick"] == "main,development"  # only the common names that exist
    assert res["pickerFound"] == "feature/port-sides"
    assert res["afterEsc"] is True  # Escape closes the list
    assert res["afterPickerSlash"] == "search"
    check_audits(res)


def test_single_branch_filter_and_order(ui_server, demo_repo):
    plan = {"width": 1280, "height": 800, "steps": [
        {"until": LOADED, "timeout": 60000},
        {"eval": "document.getElementById('picker').click(); 1"}, {"wait": 100},
        {"type": "port-sides"}, {"wait": 100}, {"key": "Enter"},
        {"wait": 300},
        {"eval": "document.getElementById('picker-label').textContent", "name": "label"},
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
    assert res["label"] == "feature/port-sides"
    assert res["topo"] == "true"
    check_audits(res)


SNAPSHOT = ("(function () { var d = __gitgraph.data(); return JSON.stringify([d.n].concat("
            "[d.shas, d.author, d.email, d.subj].map(function (a) { return a.slice(0, d.n); }))); })()")
# api/log answers re-cut into reads of the given sizes: lines and UTF-8 characters split across reads
SPLIT_READS = """(function (sizes) {
  var f = window.__fetch = window.__fetch || window.fetch;
  window.fetch = function (u, o) {
    return f(u, o).then(function (res) {
      if (String(u).indexOf('api/log') < 0 || !res.ok) return res;
      var rd = res.body.getReader(), k = 0;
      return new Response(new ReadableStream({ pull: function (c) {
        return rd.read().then(function (r) {
          if (r.done) { c.close(); return; }
          for (var p = 0; p < r.value.length;) { var s = sizes[k++ % sizes.length]; c.enqueue(r.value.subarray(p, p + s)); p += s; }
        });
      } }), { status: res.status, headers: res.headers });
    });
  };
  return 1;
})(SIZES)"""


def test_history_split_into_tiny_reads_decodes_the_same(ui_server):
    """Non-ASCII lines are decoded apart from ASCII ones; any read boundary must give the same data."""
    steps = [{"until": LOADED, "timeout": 60000}, {"eval": SNAPSHOT, "name": "whole"}]
    for name, sizes in (("bytes", [1]), ("mixed", [1, 2, 3, 5, 7, 64])):  # 1: every character split
        steps += [
            {"eval": SPLIT_READS.replace("SIZES", json.dumps(sizes))},
            {"eval": "document.querySelector('[data-order=topo]').click(); 1"}, {"wait": 300},
            {"until": LOADED + " && __gitgraph.data().done", "timeout": 30000},
            {"eval": "document.querySelector('[data-order=date]').click(); 1"}, {"wait": 300},
            {"until": LOADED + " && __gitgraph.data().done", "timeout": 30000},
            {"eval": SNAPSHOT, "name": name},
            {"eval": "String(__gitgraph.data().error || '')", "name": name + "Error"},
        ]
    res = run_plan(ui_server, {"width": 1100, "height": 760, "steps": steps})
    whole = json.loads(res["whole"])
    assert whole[0] > 10
    assert any(ord(ch) > 0xFFFF for s in whole[4] for ch in s)  # the emoji subject: 4 UTF-8 bytes
    assert any(ord(ch) > 127 for s in whole[2] for ch in s)  # Zoë Ångström-Øvergård
    for name in ("bytes", "mixed"):
        assert res[name] == res["whole"], name
        assert res[name + "Error"] == "", name


def test_launch_link_long_message_and_label_filters(ui_server, demo_repo):
    """The CLI's one-time link opens the graph; long messages say they continue;
    the Tags toggle hides tag labels and their search hits."""
    launch = ui_server.fresh_launch_url()
    plan = {"width": 1280, "height": 800, "steps": [
        {"until": LOADED, "timeout": 60000},
        {"eval": "location.pathname.indexOf('/open/') === -1", "name": "redirected"},
        {"moveEval": "JSON.stringify(__gitgraph.dot(__gitgraph.data().subj.indexOf('Long message')))"},
        {"until": "!document.getElementById('tooltip').hidden && /line 5 /.test(document.getElementById('tooltip').textContent)",
         "timeout": 5000},
        {"eval": "!document.querySelector('.tt-more').hidden", "name": "continues"},
        audit("long-tooltip"), shot("long-message-tooltip"),
        {"eval": "document.querySelectorAll('.ref-label .pill.tag').length", "name": "tagPills"},
        {"eval": "document.getElementById('toggle-tags').click(); 1"},
        {"wait": 300},
        {"until": LOADED, "timeout": 30000},
        {"eval": "document.querySelectorAll('.ref-label .pill.tag').length", "name": "tagPillsOff"},
        {"eval": "document.getElementById('search').focus(); 1"},
        {"type": "lts"}, {"wait": 400},
        {"eval": "document.getElementById('search-count').textContent", "name": "ltsSearch"},
        audit("tags-off"),
    ]}
    shots = os.environ.get("GITGRAPH_SHOTS")
    fd, path = tempfile.mkstemp(suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(plan, fh)
    try:
        out = subprocess.run(NODE + [os.path.join(E2E, "cdp.mjs"), CHROME, launch, path] + ([shots] if shots else []),
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=180)
    finally:
        os.remove(path)
    data = json.loads(out.stdout.decode("utf-8"))
    assert "error" not in data and data["logs"] == [], data
    res = data["results"]
    assert res["redirected"] is True
    assert res["continues"] is True
    assert res["tagPills"] > 0 and res["tagPillsOff"] == 0
    assert res["ltsSearch"] == "no matches"
    check_audits(res)


def test_profile_pictures_replace_initials(demo_repo):
    """With a GitHub/GitLab host, authors' pictures replace the initials (stubbed host)."""
    from test_avatars import StubService

    srv = GitGraphServer(str(demo_repo.path), auto_exit=False, avatar_service=StubService())
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    try:
        res = run_plan(srv, {"width": 1280, "height": 800, "steps": [
            {"until": LOADED, "timeout": 60000},
            {"until": "document.querySelectorAll('.rows .row .avatar.has-img img').length > 0", "timeout": 10000},
            {"wait": 300},
            {"eval": "document.querySelectorAll('.rows .row .avatar.has-img').length", "name": "pictures"},
            {"eval": "document.querySelectorAll('.rows .row .avatar:not(.has-img)').length", "name": "initials"},
            {"eval": "Array.prototype.every.call(document.querySelectorAll('.rows .row .avatar.has-img img'),"
                     " function (i) { return i.complete && i.naturalWidth > 0; })", "name": "loaded"},
            audit("avatars"), shot("avatars"),
        ]})
    finally:
        srv.shutdown()
        t.join(5)
    assert res["pictures"] > 0 and res["initials"] > 0  # alice has a picture, the others keep initials
    assert res["loaded"] is True
    check_audits(res)


def test_history_split_inside_utf8_and_trailer(ui_server):
    """Feed the browser exact byte boundaries independently of HTTP buffering."""
    split_stream = r"""
    (function () {
      var real = window.fetch;
      window.fetch = function (url, opts) {
        if (!url.startsWith('api/log?')) return real(url, opts);
        var text = ['a'.repeat(40), '', '1', '2', 'Zoë', 'a@example.com',
                    'x'.repeat(2048) + '🚀\x1fmore'].join('\x1f') + '\n\x1eEND\t0\n';
        var bytes = new TextEncoder().encode(text);
        return Promise.resolve(new Response(new ReadableStream({
          start: function (out) {
            for (var i = 0; i < bytes.length; i += 3) out.enqueue(bytes.slice(i, i + 3));
            out.close();
          }
        })));
      };
      document.getElementById('toggle-tags').click();
    })()
    """
    res = run_plan(ui_server, {"steps": [
        {"until": LOADED, "timeout": 30000},
        {"eval": split_stream, "name": "stream"},
        {"until": "!__gitgraph.state.loading && __gitgraph.data().n === 1", "timeout": 5000},
        {"eval": "__gitgraph.data().subj[0]", "name": "subject"},
        {"eval": "__gitgraph.data().author[0]", "name": "author"},
        {"eval": "__gitgraph.data().ended && !__gitgraph.data().error", "name": "ok"},
    ]})
    assert res["ok"] and res["author"] == "Zoë"
    assert res["subject"] == "x" * 2048 + "🚀\x1fmore"


@pytest.fixture(scope="module")
def long_server(tmp_path_factory):
    """600 commits on two branches (made with fast-import: one git call)."""
    from conftest import _init

    r = _init(tmp_path_factory.mktemp("long"), "long")
    lines = []
    for i in range(600):  # main: 597 commits in a row; side: 3 commits off the 6th
        branch, parent = ("side", 6 if i == 597 else i) if i >= 597 else ("main", i)
        lines += ["commit refs/heads/%s" % branch, "mark :%d" % (i + 1),
                  "committer A <a@example.com> %d +0000" % (1700000000 + i * 60),
                  "data %d" % len("commit %d" % i), "commit %d" % i]
        if i:
            lines.append("from :%d" % parent)
        lines.append("")
    subprocess.run(["git", "-C", str(r.path), "fast-import", "--quiet"], input="\n".join(lines).encode(),
                   check=True, env=r.env)
    r.git("checkout", "-q", "-f", "main")
    srv = GitGraphServer(str(r.path), auto_exit=False, avatars=False)
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    yield srv
    srv.shutdown()
    t.join(5)


# every shown row: right commit, right place; returns the problems
ROWS_OK = """(function () {
  var g = __gitgraph, D = g.data(), S = g.state, bad = [];
  document.querySelectorAll('.rows .row').forEach(function (el) {
    if (el.style.display === 'none') return;
    var r = +el.dataset.row;
    if (el.querySelector('.sha').textContent !== D.shas[r].slice(0, 7)) bad.push('sha ' + r);
    var want = 'translateY(' + (r * 28 - S.top) + 'px)';
    if (el.style.transform !== want) bad.push('pos ' + r + ' ' + el.style.transform + ' != ' + want);
  });
  var shown = Array.prototype.filter.call(document.querySelectorAll('.rows .row'), function (el) { return el.style.display !== 'none'; })
    .map(function (el) { return +el.dataset.row; }).sort(function (a, b) { return a - b; });
  for (var i = 1; i < shown.length; i++) if (shown[i] !== shown[i - 1] + 1) bad.push('gap at ' + shown[i]);
  if (shown[0] !== S.first) bad.push('first ' + shown[0] + ' != ' + S.first);
  return JSON.stringify(bad);
})()"""

# rows whose content is rebuilt by a one-row scroll
REBUILT = """(function () {
  var g = __gitgraph, v = document.getElementById('viewport'), changed = new Set();
  g.render();
  var mo = new MutationObserver(function (ms) { ms.forEach(function (m) {
    var el = m.target.closest ? m.target.closest('.row') : null; if (el && m.type === 'childList') changed.add(el); }); });
  mo.observe(document.getElementById('rows'), { childList: true, subtree: true });
  v.scrollTop += 28; g.render();
  return new Promise(function (res) { setTimeout(function () { mo.disconnect(); res(changed.size); }, 0); });
})()"""



def test_rows_are_reused_while_scrolling(long_server):
    """Scrolling rebuilds only the rows that come into view, and every row stays correct."""
    scroll = "(function (px) { var v = document.getElementById('viewport'); v.scrollTop += px; __gitgraph.render(); return 1; })"
    plan = {"width": 1100, "height": 600, "steps": [
        {"until": LOADED, "timeout": 60000},
        {"eval": "__gitgraph.data().n", "name": "n"},
        {"eval": REBUILT, "name": "rebuiltOneRow"},
        {"eval": scroll + "(45)"}, {"eval": ROWS_OK, "name": "ok:45"},
        {"eval": scroll + "(1000)"}, {"eval": ROWS_OK, "name": "ok:1000"},
        {"eval": scroll + "(-333)"}, {"eval": ROWS_OK, "name": "ok:-333"},
        {"eval": scroll + "(7)"}, {"eval": ROWS_OK, "name": "ok:7"},
        {"eval": "__gitgraph.select(500, {center: true}); __gitgraph.render(); 1"}, {"eval": ROWS_OK, "name": "ok:jump"},
        {"resize": [700, 900]}, {"wait": 300}, {"eval": ROWS_OK, "name": "ok:resize"},
        {"eval": scroll + "(-28)"}, {"eval": ROWS_OK, "name": "ok:after-resize"},
        {"eval": REBUILT, "name": "rebuiltAfterResize"},
        # a scope with fewer commits than the window shows: the other rows are hidden
        {"eval": "__gitgraph.openPicker(); var f = document.querySelector('.pk-filter'); f.value = 'side';"
                 " f.dispatchEvent(new Event('input')); 1"},
        {"key": "Enter"}, {"wait": 300}, {"until": LOADED, "timeout": 30000},
        {"eval": "__gitgraph.data().n", "name": "sideN"},
        {"eval": ROWS_OK, "name": "ok:short-scope"},
        audit("short-scope"),
    ]}
    res = run_plan(long_server, plan)
    assert res["n"] == 600
    assert res["rebuiltOneRow"] <= 2 and res["rebuiltAfterResize"] <= 2, res
    assert res["sideN"] == 9  # 3 own commits + the 6 they branch from
    for k, v in res.items():
        if k.startswith("ok:"):
            assert json.loads(v) == [], (k, v)
    check_audits(res)
