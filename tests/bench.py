"""gitgraph phase benchmark (before/after comparison).

usage: python tests/bench.py <gitgraph checkout> <repo> [<repo> ...] [--runs N] [--out file.json] [--no-ui]

The checkout is the gitgraph source tree to measure (for a before/after comparison run the
script twice: once with an export of main, once with this checkout). The page measurements
need Node.js >= 20 and Chromium, like tests/test_ui.py. Not collected by pytest.

Measures, per repository (medians of N runs):
  server:  cli_ready_ms (process start -> URL printed), meta_first_ms, meta_ms,
           log_ttfb_ms / log_total_ms (api/log, scope=all), log_refs_total_ms (one branch),
           sig_ms (one watcher poll), git processes per meta (with and without a page open),
           log / watcher poll
  client:  first_rows_ms, loaded_ms (page-reported), scroll_render_ms, jump_render_ms,
           search_ms, theme_ms, heap_mb, reload_rows_ms / reload_loaded_ms (second load, warm server)
"""

import json
import os
import statistics
import subprocess
import sys
import threading
import time
import urllib.request

args = sys.argv[1:]
RUNS = 5
OUT = None
UI = True
if "--runs" in args:
    i = args.index("--runs"); RUNS = int(args[i + 1]); del args[i:i + 2]
if "--out" in args:
    i = args.index("--out"); OUT = args[i + 1]; del args[i:i + 2]
if "--no-ui" in args:
    args.remove("--no-ui"); UI = False
CHECKOUT = os.path.abspath(args[0])
REPOS = [os.path.abspath(a) for a in args[1:]]
sys.path[:0] = [os.path.join(CHECKOUT, "src"), os.path.join(CHECKOUT, "tests")]

from gitgraph import gitdata  # noqa: E402
from gitgraph.server import GitGraphServer  # noqa: E402

med = statistics.median


def http_get(url):
    t0 = time.perf_counter()
    with urllib.request.urlopen(url) as r:
        first = r.read(1)
        ttfb = time.perf_counter() - t0
        rest = r.read()
    return (first + rest), ttfb * 1000, (time.perf_counter() - t0) * 1000


class SpawnCounter:
    def __init__(self):
        self.n = 0
        self._popen = subprocess.Popen

    def __enter__(self):
        outer = self

        class P(outer._popen):  # subprocess.run goes through Popen too: count here only
            def __init__(self, *a, **k):
                outer.n += 1
                super().__init__(*a, **k)

        subprocess.Popen = P
        return self

    def __exit__(self, *exc):
        subprocess.Popen = self._popen


def cli_ready(repo):
    env = dict(os.environ, PYTHONPATH=os.path.join(CHECKOUT, "src"), GITGRAPH_NO_AVATARS="1")
    t0 = time.perf_counter()
    p = subprocess.Popen([sys.executable, "-m", "gitgraph", repo, "--no-open", "-p", "0"],
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env)
    url = None
    for raw in p.stdout:
        line = raw.decode().strip()
        if line.startswith("http"):
            url = line.split()[0]
            break
    ready = (time.perf_counter() - t0) * 1000
    t1 = time.perf_counter()
    http_get(url + "api/meta")
    meta_first = (time.perf_counter() - t1) * 1000
    p.terminate()
    p.wait()
    return ready, meta_first


def server_bench(repo):
    res = {}
    cr = [cli_ready(repo) for _ in range(RUNS)]
    res["cli_ready_ms"] = med(c[0] for c in cr)
    res["meta_first_ms"] = med(c[1] for c in cr)
    srv = GitGraphServer(repo, auto_exit=False, avatars=False)
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    time.sleep(0.3)
    try:
        res["meta_ms"] = med(http_get(srv.url + "api/meta")[2] for _ in range(RUNS * 2))
        logs = [http_get(srv.url + "api/log?order=date&scope=all&remotes=1&tags=1") for _ in range(RUNS)]
        res["log_bytes"] = len(logs[0][0])
        res["log_ttfb_ms"] = med(x[1] for x in logs)
        res["log_total_ms"] = med(x[2] for x in logs)
        refs = gitdata.list_refs(repo)
        head = [r for r in refs if r.kind == "head"][0].full
        res["log_refs_total_ms"] = med(http_get(srv.url + "api/log?order=date&scope=refs&ref=" + head)[2]
                                       for _ in range(RUNS))
        # raw git log for reference (the floor)
        args = gitdata.log_args(scope="all")
        raw = []
        for _ in range(RUNS):
            t0 = time.perf_counter()
            subprocess.run(gitdata.git_cmd(repo, args), stdout=subprocess.DEVNULL, env=gitdata._env())
            raw.append((time.perf_counter() - t0) * 1000)
        res["git_log_raw_ms"] = med(raw)
        sig = []
        for _ in range(RUNS * 3):
            t0 = time.perf_counter()
            if hasattr(srv.watcher, "poll_signature"):
                srv.watcher.poll_signature()
            else:
                gitdata.repo_signature(repo)
            sig.append((time.perf_counter() - t0) * 1000)
        res["sig_ms"] = med(sig)
        with SpawnCounter() as c:
            srv.meta()
        res["spawns_meta"] = c.n
        # the same with a page open (an api/events stream connected), the normal case
        ev = urllib.request.urlopen(srv.url + "api/events")
        time.sleep(2.0)  # let the watcher take its first snapshot
        with SpawnCounter() as c:
            srv.meta()
        res["spawns_meta_page_open"] = c.n
        ev.close()
        with SpawnCounter() as c:
            if hasattr(srv.watcher, "poll_signature"):
                srv.watcher.poll_signature()
            else:
                gitdata.repo_signature(repo)
        res["spawns_poll"] = c.n
        with SpawnCounter() as c:
            http_get(srv.url + "api/log?order=date&scope=all&remotes=1&tags=1")
        res["spawns_log"] = c.n
        with SpawnCounter() as c:
            http_get(srv.url + "api/log?order=date&scope=refs&ref=" + head)
        res["spawns_log_refs"] = c.n
    finally:
        srv.shutdown()
        t.join(5)
    return res, srv


UI_STEPS = [
    {"until": "window.__gitgraph && document.querySelectorAll('.rows .row').length > 0", "timeout": 60000,
     "name": "first_rows_ms"},
    {"until": "window.__gitgraph && !__gitgraph.state.loading && __gitgraph.data().done", "timeout": 120000},
    {"eval": "__gitgraph.data().loadMs", "name": "loaded_ms"},
    {"eval": "__gitgraph.data().n", "name": "n"},
    {"wait": 300},
    # sequential scrolling: 300 frames, 45 px each
    {"eval": "(function(){var g=__gitgraph,v=document.getElementById('viewport');var top=Math.min(20000,v.scrollHeight/3);"
             "g.render();var t=performance.now();for(var i=0;i<300;i++){v.scrollTop=top+i*45;g.render();}"
             "return (performance.now()-t)/300;})()", "name": "scroll_render_ms"},
    # random jumps across the history
    {"eval": "(function(){var g=__gitgraph,v=document.getElementById('viewport');var s=1;function rnd(){s=(s*16807)%2147483647;return s/2147483647;}"
             "var t=performance.now();for(var i=0;i<100;i++){v.scrollTop=rnd()*(v.scrollHeight-v.clientHeight);g.render();}"
             "return (performance.now()-t)/100;})()", "name": "jump_render_ms"},
    {"eval": "document.getElementById('viewport').scrollTop=0; __gitgraph.render(); 1"},
    # search: Enter in the box runs it synchronously
    {"eval": "(function(){var s=document.getElementById('search');var qs=['rebase','merge','fix','doc','test','zz9q'];var tot=0;"
             "qs.forEach(function(q){s.value=q;var t=performance.now();s.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true}));"
             "__gitgraph.render();tot+=performance.now()-t;});"
             "s.value='';s.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}));return tot/qs.length;})()",
     "name": "search_ms"},
    {"eval": "(function(){var b=document.getElementById('theme');var tot=0;for(var i=0;i<4;i++){var t=performance.now();b.click();"
             "__gitgraph.render();document.body.offsetHeight;tot+=performance.now()-t;}return tot/4;})()", "name": "theme_ms"},
    {"eval": "performance.memory ? Math.round(performance.memory.usedJSHeapSize/1048576*10)/10 : -1", "name": "heap_mb"},
    # reload with the server already warm (a second tab, F5): navigation start -> rows / fully loaded
    {"eval": "window.__old = 1; setTimeout(function () { location.reload(); }, 0); 1"},
    {"until": "!window.__old && window.__gitgraph && document.querySelectorAll('.rows .row').length > 0", "timeout": 60000},
    {"eval": "Math.round(performance.now())", "name": "reload_rows_ms"},
    {"until": "!window.__old && window.__gitgraph && !__gitgraph.state.loading && __gitgraph.data().done", "timeout": 120000},
    {"eval": "Math.round(performance.now())", "name": "reload_loaded_ms"},
]


def ui_bench(repo):
    import test_ui  # needs NODE and CHROME
    if not (test_ui.NODE and test_ui.CHROME):
        return {}
    runs = []
    for _ in range(RUNS):  # a fresh server each run: nothing cached from the previous page
        srv = GitGraphServer(repo, auto_exit=False, avatars=False)
        t = threading.Thread(target=srv.run, daemon=True)
        t.start()
        try:
            runs.append(test_ui.run_plan(srv, {"width": 1440, "height": 900, "steps": UI_STEPS}))
        finally:
            srv.shutdown()
            t.join(5)
    keys = [k for k in runs[0] if k.isidentifier() and isinstance(runs[0][k], (int, float))]  # named steps only
    return {k: med(r[k] for r in runs) for k in keys}


report = {}
for repo in REPOS:
    name = os.path.basename(repo)
    s, _ = server_bench(repo)
    u = ui_bench(repo) if UI else {}
    report[name] = dict(s, **u)
    print(name, json.dumps(report[name], indent=1), flush=True)
if OUT:
    with open(OUT, "w") as fh:
        json.dump(report, fh, indent=1)
