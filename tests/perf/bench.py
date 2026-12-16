"""Measure gitgraph load time, resources and interaction latency (any version, no dependencies).

Usage:
    python tests/perf/bench.py --src <dir containing gitgraph/> --repo <repo> [--runs 3] [--idle-s 30] [--out file.json]
    python tests/perf/bench.py --make-repo <dir> [--commits 5000]     # deterministic synthetic history

Metrics (median over runs, plus the first run):
    server_ready_ms   python start -> URL printed (--no-open)
    first_rows_ms     page navigation -> first commit rows on screen
    loaded_ms         page navigation -> whole history laid out (page's own loadMs too)
    click_details_ms  select a commit -> changed files rendered (median of 5 commits)
    hover_tooltip_ms  mousemove over a dot -> tooltip filled (sync part)
    scroll_frame_ms   render() + forced layout per scroll step, p50 / p95 over 300 steps
    idle_cpu_pct      server process CPU % while the page sits idle (idle-s seconds)
    idle_git_per_min  git processes started per minute while idle (GIT_TRACE2_EVENT)
    server_rss_mb     server process resident memory after loading
    js_heap_mb, dom_nodes   from the DevTools Performance domain after loading
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))


def find_chrome() -> str:
    for c in (os.environ.get("GITGRAPH_TEST_CHROME"),
              r"C:\Program Files\Google\Chrome\Application\chrome.exe",
              r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
              "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
              "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
              "/Applications/Chromium.app/Contents/MacOS/Chromium"):
        if c and os.path.exists(c):
            return c
    for n in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge"):
        p = shutil.which(n)
        if p:
            return p
    sys.exit("no Chromium browser found (set GITGRAPH_TEST_CHROME)")


# ---------------------------------------------------------------- process stats
def proc_stats(pid: int):
    """(cpu seconds user+sys, rss bytes) of one process, or None."""
    try:
        if sys.platform.startswith("linux"):
            with open("/proc/%d/stat" % pid) as fh:
                f = fh.read().rsplit(")", 1)[1].split()
            tck = os.sysconf("SC_CLK_TCK")
            cpu = (int(f[11]) + int(f[12])) / tck
            rss = int(f[21]) * os.sysconf("SC_PAGE_SIZE")
            return cpu, rss
        if sys.platform == "darwin":
            out = subprocess.run(["ps", "-o", "time=,rss=", "-p", str(pid)], stdout=subprocess.PIPE,
                                 text=True).stdout.split()
            if len(out) < 2:
                return None
            parts = [float(x) for x in re.split("[:]", out[0].replace("-", ":"))]
            sec = 0.0
            for p in parts:
                sec = sec * 60 + p
            return sec, int(out[1]) * 1024
        if os.name == "nt":
            k32 = ctypes.windll.kernel32
            h = k32.OpenProcess(0x1000 | 0x0010, False, pid)  # QUERY_LIMITED_INFORMATION | VM_READ
            if not h:
                return None
            try:
                ft = [ctypes.c_ulonglong() for _ in range(4)]
                k32.GetProcessTimes(h, *[ctypes.byref(x) for x in ft])
                cpu = (ft[2].value + ft[3].value) / 1e7

                class PMC(ctypes.Structure):
                    _fields_ = [("cb", ctypes.c_ulong), ("PageFaultCount", ctypes.c_ulong)] + \
                               [(n, ctypes.c_size_t) for n in ("PeakWorkingSetSize", "WorkingSetSize",
                                "QuotaPeakPagedPoolUsage", "QuotaPagedPoolUsage", "QuotaPeakNonPagedPoolUsage",
                                "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage")]
                pmc = PMC()
                pmc.cb = ctypes.sizeof(PMC)
                ctypes.windll.psapi.GetProcessMemoryInfo(h, ctypes.byref(pmc), pmc.cb)
                return cpu, pmc.WorkingSetSize
            finally:
                k32.CloseHandle(h)
    except (OSError, ValueError, IndexError):
        return None
    return None


# ---------------------------------------------------------------- synthetic repo
def make_repo(path: str, commits: int = 5000) -> None:
    """Deterministic history: a main line, 12 feature branches merged back, tags every 50 commits."""
    os.makedirs(path, exist_ok=True)
    subprocess.run(["git", "init", "-q", path], check=True)  # no -b: Apple git is 2.24
    subprocess.run(["git", "-C", path, "symbolic-ref", "HEAD", "refs/heads/main"], check=True)
    lines = []
    mark = 0
    t = 1_700_000_000
    branch_tip = {}
    main_tip = None
    def commit(ref, parents, msg, fname, n):
        nonlocal mark, t
        mark += 1
        t += 600
        data = ("line %d\n" % n) * (1 + n % 7)
        msg_b = msg.encode()
        lines.append("commit %s\nmark :%d\nauthor Dev %d <dev%d@example.com> %d +0000\n"
                     "committer Dev %d <dev%d@example.com> %d +0000\ndata %d\n%s\n"
                     % (ref, mark, n % 9, n % 9, t, n % 9, n % 9, t, len(msg_b), msg))
        if parents:
            lines.append("from :%d\n" % parents[0])
            for p in parents[1:]:
                lines.append("merge :%d\n" % p)
        lines.append("M 100644 inline src/dir%d/file%d.txt\ndata %d\n%s\n" % (n % 23, n % 97, len(data), data))
        return mark
    n = 0
    main_tip = commit("refs/heads/main", [], "initial commit", "a", n)
    while n < commits:
        n += 1
        b = n % 12
        name = "refs/heads/feature/f%02d" % b
        if n % 9 == 0 and name in branch_tip:
            main_tip = commit("refs/heads/main", [main_tip, branch_tip.pop(name)], "Merge feature f%02d" % b, "m", n)
        elif n % 3 == 0:
            base = branch_tip.get(name, main_tip)
            branch_tip[name] = commit(name, [base], "feature f%02d step %d" % (b, n), "f", n)
        else:
            main_tip = commit("refs/heads/main", [main_tip], "main work item %d with a moderately long subject" % n, "w", n)
        if n % 50 == 0:
            lines.append("reset refs/tags/v0.%d\nfrom :%d\n\n" % (n // 50, main_tip))
    for name, tip in branch_tip.items():
        lines.append("reset %s\nfrom :%d\n\n" % (name, tip))
    stream = "".join(lines).encode()
    subprocess.run(["git", "-C", path, "fast-import", "--quiet"], input=stream, check=True)
    subprocess.run(["git", "-C", path, "checkout", "-q", "-f", "main"], check=True)
    subprocess.run(["git", "-C", path, "update-ref", "refs/remotes/origin/main", "main~3"], check=True)


# ---------------------------------------------------------------- one run
JS_SCROLL = r"""(function(){var g=__gitgraph,v=document.getElementById('viewport');var t=[];
var max=Math.max(1,v.scrollHeight-v.clientHeight);for(var i=0;i<300;i++){v.scrollTop=(i*7919)%max;
var a=performance.now();g.render();void document.body.offsetHeight;t.push(performance.now()-a);}
t.sort(function(a,b){return a-b});return JSON.stringify({p50:t[150],p95:t[285]});})()"""

JS_CLICK = r"""(async function(){var g=__gitgraph,n=g.data().n,out=[];
function ready(){var d=document.getElementById('details');if(!d||d.hidden)return false;
if(d.querySelector('[data-files-ready]'))return true;var f=d.querySelector('.files');
return !!(f&&f.children.length&&!f.querySelector('li.muted'));}
for(var k=0;k<5;k++){var r=Math.min(n-1,10+k*37);var t0=performance.now();g.select(r,{open:true});
await new Promise(function(res){(function p(){if(ready()&&document.getElementById('details').dataset.sha===g.data().shas[r])res();else setTimeout(p,1)})();});
out.push(performance.now()-t0);}
out.sort(function(a,b){return a-b});return out[2];})()"""

JS_HOVER = r"""(function(){var g=__gitgraph,st=document.getElementById('stage');var t=[];
for(var k=0;k<20;k++){var r=5+k;var xy=g.dot(r);var a=performance.now();
st.dispatchEvent(new MouseEvent('mousemove',{clientX:xy[0],clientY:xy[1],bubbles:true}));
t.push(performance.now()-a);st.dispatchEvent(new MouseEvent('mouseleave',{bubbles:false}));}
t.sort(function(a,b){return a-b});return t[10];})()"""


def run_once(src: str, repo: str, chrome: str, idle_s: float, node: list) -> dict:
    trace = tempfile.mktemp(suffix=".trace2")
    env = dict(os.environ, PYTHONPATH=src, GITGRAPH_NO_AVATARS="1", GIT_TRACE2_EVENT=trace,
               PYTHONUNBUFFERED="1")
    t0 = time.perf_counter()
    proc = subprocess.Popen([sys.executable, "-m", "gitgraph", repo, "--no-open"], env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    url = None
    for line in proc.stdout:
        m = re.search(r"(http://127\.0\.0\.1:\d+/[^/\s]+/)", line)
        if m:
            url = m.group(1)
            break
    ready_ms = (time.perf_counter() - t0) * 1000
    if not url:
        proc.kill()
        raise RuntimeError("server did not print a URL")
    threading.Thread(target=lambda: [None for _ in proc.stdout], daemon=True).start()
    samples = []
    stop = threading.Event()

    def sampler():
        while not stop.is_set():
            s = proc_stats(proc.pid)
            if s:
                samples.append((time.time(), s[0], s[1]))
            stop.wait(0.5)
    threading.Thread(target=sampler, daemon=True).start()
    plan = {"width": 1600, "height": 1000, "steps": [
        {"until": "document.querySelectorAll('.rows .row').length > 0", "timeout": 120000, "name": "first_rows_ms"},
        {"until": "window.__gitgraph && !__gitgraph.state.loading && __gitgraph.data().done", "timeout": 300000,
         "name": "loaded_ms"},
        {"eval": "__gitgraph.data().loadMs", "name": "page_load_ms"},
        {"eval": "__gitgraph.data().n", "name": "commits"},
        {"wait": 300},
        {"cdp": "Performance.getMetrics", "name": "perf_loaded"},
        {"eval": JS_SCROLL, "name": "scroll"},
        {"eval": JS_HOVER, "name": "hover_tooltip_ms"},
        {"eval": JS_CLICK, "name": "click_details_ms"},
        {"eval": "document.getElementById('details-close') && document.getElementById('details-close').click(), 1", "name": "_c"},
        {"wait": 1500},
        {"eval": "Date.now()/1000", "name": "idle_start"},
        {"wait": int(idle_s * 1000)},
        {"eval": "Date.now()/1000", "name": "idle_end"},
        {"cdp": "Performance.getMetrics", "name": "perf_idle"},
    ]}
    fd, plan_path = tempfile.mkstemp(suffix=".json")
    with os.fdopen(fd, "w") as fh:
        json.dump(plan, fh)
    try:
        out = subprocess.run(node + [os.path.join(HERE, os.pardir, "e2e", "cdp.mjs"), chrome, url, plan_path],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=900)
    finally:
        os.remove(plan_path)
        stop.set()
    data = json.loads(out.stdout or b"{}")
    proc.terminate()
    try:
        proc.wait(5)
    except subprocess.TimeoutExpired:
        proc.kill()
    if "error" in data or "results" not in data:
        raise RuntimeError("cdp run failed: %s %s" % (data, out.stderr[-500:]))
    r = data["results"]
    a, b = r["idle_start"], r["idle_end"]
    win = [s for s in samples if a <= s[0] <= b]
    idle_cpu = ((win[-1][1] - win[0][1]) / (win[-1][0] - win[0][0]) * 100) if len(win) > 2 else None
    rss_loaded = max((s[2] for s in samples if s[0] <= a), default=None)
    git_idle = 0
    try:
        with open(trace, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if '"event":"start"' not in line:
                    continue
                ev = json.loads(line)
                ts = ev.get("time", "")
                # 2026-12-17T10:00:00.123456Z
                st = time.mktime(time.strptime(ts[:19], "%Y-%m-%dT%H:%M:%S")) - time.timezone + float("0" + ts[19:-1])
                if a <= st <= b:
                    git_idle += 1
        os.remove(trace)
    except OSError:
        pass
    pm = {m["name"]: m["value"] for m in r["perf_loaded"]["metrics"]}
    scroll = json.loads(r["scroll"])
    return {
        "commits": r["commits"],
        "server_ready_ms": round(ready_ms, 1),
        "first_rows_ms": r["first_rows_ms"],
        "loaded_ms": r["loaded_ms"],
        "page_load_ms": round(r["page_load_ms"], 1),
        "click_details_ms": round(r["click_details_ms"], 1),
        "hover_tooltip_ms": round(r["hover_tooltip_ms"], 2),
        "scroll_p50_ms": round(scroll["p50"], 2),
        "scroll_p95_ms": round(scroll["p95"], 2),
        "idle_cpu_pct": None if idle_cpu is None else round(idle_cpu, 2),
        "idle_git_per_min": round(git_idle / max(1e-9, b - a) * 60, 1),
        "server_rss_mb": None if rss_loaded is None else round(rss_loaded / 2**20, 1),
        "js_heap_mb": round(pm.get("JSHeapUsedSize", 0) / 2**20, 2),
        "dom_nodes": int(pm.get("Nodes", 0)),
    }


def node_cmd() -> list:
    node = shutil.which("node")
    if not node:
        sys.exit("needs Node.js >= 20")
    major = int(re.match(r"v(\d+)", subprocess.run([node, "--version"], stdout=subprocess.PIPE, text=True).stdout).group(1))
    return [node] if major >= 22 else [node, "--experimental-websocket", "--no-warnings"]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src")
    ap.add_argument("--repo")
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--idle-s", type=float, default=30.0)
    ap.add_argument("--out")
    ap.add_argument("--label", default="")
    ap.add_argument("--make-repo")
    ap.add_argument("--commits", type=int, default=5000)
    a = ap.parse_args()
    if a.make_repo:
        make_repo(a.make_repo, a.commits)
        print("made", a.make_repo)
        return 0
    chrome, node = find_chrome(), node_cmd()
    runs = []
    for i in range(a.runs):
        res = run_once(os.path.abspath(a.src), os.path.abspath(a.repo), chrome, a.idle_s, node)
        print(json.dumps(res), flush=True)
        runs.append(res)
    med = {}
    for k in runs[0]:
        vals = [r[k] for r in runs if isinstance(r.get(k), (int, float))]
        med[k] = round(statistics.median(vals), 2) if vals else None
    report = {"label": a.label, "platform": sys.platform, "repo": os.path.basename(os.path.abspath(a.repo)),
              "first": runs[0], "median": med, "runs": runs}
    print(json.dumps({"median": med}, indent=1))
    if a.out:
        with open(a.out, "w") as fh:
            json.dump(report, fh, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
