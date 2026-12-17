/*
 * @file launch_bench.mjs
 * @author Claude Code - Opus 5.5 - medium
 * @date 2026/12/17
 * @brief Time a real gitgraph launch: command start -> window shown -> graph loaded.
 *
 * usage: node tests/e2e/launch_bench.mjs <chromium> <repo> [--runs N] [--cmd "<gitgraph command>"]
 *        [--extra "<browser flags>"] [--warm | --natural] [--json]
 *
 * --extra adds flags to every browser start; --warm keeps a windowless browser running
 * with gitgraph's profile (only the window is closed after each run); --natural closes only
 * the window, 4 s after loading, like a user would, so gitgraph's own warm browser
 * (GITGRAPH_KEEP_BROWSER) applies from the second run on.
 *
 * Starts the gitgraph command (default: the current Python with -m gitgraph) the way
 * a user does, with GITGRAPH_BROWSER pointing at a small wrapper that adds a remote
 * debugging port to the real browser. Each run uses a cold browser (the previous one
 * is closed) but the same profile, like a user opening gitgraph again. Medians of
 * the runs after a first warm-up run. Needs Node.js >= 22 (or 20 with
 * --experimental-websocket). Not collected by any test runner.
 */
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const argv = process.argv.slice(2);
const opt = (name, dflt) => {
  const i = argv.indexOf(name);
  if (i < 0) return dflt;
  const v = argv[i + 1];
  argv.splice(i, 2);
  return v;
};
const RUNS = +opt('--runs', '5');
const CMD = opt('--cmd', '');
const EXTRA = opt('--extra', '');
const JSON_OUT = argv.includes('--json');
const NATURAL = argv.includes('--natural');
const WARM = argv.includes('--warm') || NATURAL; // both close only the window
const [chrome, repo] = argv.filter((a) => !['--json', '--warm', '--natural'].includes(a));
if (!chrome || !repo) {
  console.error('usage: node launch_bench.mjs <chromium> <repo> [--runs N] [--cmd "..."] [--json]');
  process.exit(2);
}
const PORT = 9300 + Math.floor(Math.random() * 500);
const work = fs.mkdtempSync(path.join(os.tmpdir(), 'gg-launch-'));
const cache = path.join(work, 'cache');
let wrapper;
if (process.platform === 'win32') {
  wrapper = path.join(work, 'browser.cmd');
  fs.writeFileSync(wrapper, `@"${chrome}" %* --remote-debugging-port=${PORT} ${EXTRA}\r\n`);
} else {
  wrapper = path.join(work, 'browser.sh');
  fs.writeFileSync(wrapper, `#!/bin/sh\nexec "${chrome}" "$@" --remote-debugging-port=${PORT} ${EXTRA}\n`);
  fs.chmodSync(wrapper, 0o755);
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const now = () => performance.now();

async function json(url) {
  try {
    const r = await fetch(url);
    return await r.json();
  } catch {
    return null;
  }
}

function cdp(wsUrl) {
  const ws = new WebSocket(wsUrl);
  let id = 0;
  const waiting = new Map();
  ws.onmessage = (ev) => {
    const m = JSON.parse(ev.data);
    if (m.id && waiting.has(m.id)) { waiting.get(m.id)(m); waiting.delete(m.id); }
  };
  const ready = new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej; });
  return {
    ready,
    send(method, params = {}) {
      return new Promise((res) => { const i = ++id; waiting.set(i, res); ws.send(JSON.stringify({ id: i, method, params })); });
    },
    close() { try { ws.close(); } catch { /* gone */ } },
  };
}

// state of the gitgraph page inside the window shell (or the page itself, in a tab)
const PROBE = `(function () {
  var f = document.querySelector('iframe'), w = f ? f.contentWindow : window;
  try {
    var d = w.document, g = w.__gitgraph;
    return JSON.stringify({ shell: !!f, page: !!g, rows: d.querySelectorAll('.rows .row').length,
      loaded: !!(g && !g.state.loading && d.querySelectorAll('.rows .row').length > 0) });
  } catch (e) { return JSON.stringify({ shell: !!f }); }
})()`;

async function once() {
  const env = { ...process.env, GITGRAPH_BROWSER: wrapper, GITGRAPH_CACHE_DIR: cache, GITGRAPH_NO_JOIN: '1' };
  const t0 = now();
  const parts = CMD ? CMD.split(' ') : [process.env.PYTHON || 'python', '-m', 'gitgraph'];
  const child = spawn(parts[0], [...parts.slice(1), repo], { env, stdio: ['ignore', 'pipe', 'pipe'], windowsHide: true });
  let printed = null;
  child.stdout.on('data', () => { if (printed === null) printed = now() - t0; });
  const out = { printed_ms: null, window_ms: null, shell_ms: null, rows_ms: null, loaded_ms: null };
  let target = null;
  while (now() - t0 < 30000 && !target) {
    const list = await json(`http://127.0.0.1:${PORT}/json/list`);
    target = list && list.find((t) => t.type === 'page' && /^http:\/\/127\.0\.0\.1/.test(t.url));
    if (!target) await sleep(10);
  }
  if (!target) throw new Error('no gitgraph window appeared');
  out.window_ms = now() - t0;
  const c = cdp(target.webSocketDebuggerUrl);
  await c.ready;
  while (now() - t0 < 60000 && out.loaded_ms === null) {
    const r = await c.send('Runtime.evaluate', { expression: PROBE, returnByValue: true });
    const v = r.result && r.result.result && r.result.result.value ? JSON.parse(r.result.result.value) : {};
    const t = now() - t0;
    if (v.shell && out.shell_ms === null) out.shell_ms = t;
    if (v.rows > 0 && out.rows_ms === null) out.rows_ms = t;
    if (v.loaded) out.loaded_ms = t;
    else await sleep(5);
  }
  out.printed_ms = printed;
  c.close();
  if (NATURAL) await sleep(4000);
  const ver = WARM ? null : await json(`http://127.0.0.1:${PORT}/json/version`);
  if (WARM) await json(`http://127.0.0.1:${PORT}/json/close/${target.id}`);
  if (ver) {
    const b = cdp(ver.webSocketDebuggerUrl);
    await b.ready;
    b.send('Browser.close');
    await sleep(100);
    b.close();
  }
  await new Promise((res) => { if (child.exitCode !== null) res(); else child.on('exit', res); setTimeout(res, 8000); });
  if (child.exitCode === null) child.kill();
  await sleep(500); // let the browser release its profile
  return out;
}

const median = (a) => { const s = a.filter((x) => x !== null).sort((x, y) => x - y); return s.length ? s[Math.floor(s.length / 2)] : null; };
const runs = [];
if (WARM && !NATURAL) {
  // the profile path gitgraph uses (browser.app_window_argv)
  spawn(wrapper, ['--user-data-dir=' + path.join(cache, 'browser-profile'), '--no-startup-window', '--no-first-run'],
        { stdio: 'ignore', detached: true, shell: process.platform === 'win32' }).unref();
  await sleep(3000);
}
await once(); // warm-up: disk caches, first-run profile setup
for (let i = 0; i < RUNS; i++) runs.push(await once());
const keys = Object.keys(runs[0]);
const summary = Object.fromEntries(keys.map((k) => [k, Math.round(median(runs.map((r) => r[k])))]));
if (JSON_OUT) console.log(JSON.stringify({ summary, runs }));
else {
  for (const r of runs) console.log(keys.map((k) => `${k}=${r[k] === null ? '-' : Math.round(r[k])}`).join(' '));
  console.log('median ' + keys.map((k) => `${k}=${summary[k]}`).join(' '));
}
if (WARM) {
  const ver = await json(`http://127.0.0.1:${PORT}/json/version`);
  if (ver) { const b = cdp(ver.webSocketDebuggerUrl); await b.ready; b.send('Browser.close'); await sleep(500); b.close(); }
}
try { // gitgraph's reaper would otherwise wait out GITGRAPH_KEEP_BROWSER for nothing
  process.kill(+fs.readFileSync(path.join(cache, 'reaper.pid'), 'utf8'));
  await sleep(500);
} catch { /* none */ }
try {
  fs.rmSync(work, { recursive: true, force: true });
} catch (e) {
  console.error('could not remove ' + work + ': ' + e.code);
}
