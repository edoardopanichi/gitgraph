// Drive a headless Chromium over the DevTools protocol (no dependencies).
//   node tests/e2e/cdp.mjs <chrome> <url> <steps.json> [screenshot-dir]
// Prints {"results": {...}, "logs": [...]} as JSON. Steps (all optional keys):
//   {"until": "js", "timeout": ms, "name": "key"}  wait until truthy; results[key] = ms since navigation
//   {"eval": "js", "name": "key"}   evaluate, store the value in results[name]
//   {"wait": ms}
//   {"move": [x, y]} / {"click": [x, y]} / {"moveEval": "js -> [x,y] JSON"} / {"clickEval": ...}
//   {"key": "ArrowDown"} / {"type": "text"} / {"wheel": [x, y, dx, dy]} / {"resize": [w, h]}
//   {"shot": "name", "settle": ms}  save <screenshot-dir>/<name>.png
// Top-level keys: width, height, dpr, dark.
import { spawn } from 'node:child_process';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const [, , chrome, url, stepsFile, shotDir] = process.argv;
const plan = JSON.parse(readFileSync(stepsFile, 'utf8'));
const W = plan.width || 1440, H = plan.height || 900;
const port = 9300 + Math.floor(Math.random() * 600);
const profile = mkdtempSync(join(tmpdir(), 'gitgraph-e2e-'));
const proc = spawn(chrome, ['--headless=new', `--remote-debugging-port=${port}`, `--user-data-dir=${profile}`,
  `--window-size=${W},${H}`, '--no-first-run', '--no-default-browser-check', '--force-color-profile=srgb',
  '--disable-gpu', '--no-sandbox', '--lang=en-US', 'about:blank'], { stdio: 'ignore' });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function finish(code, payload) {
  try { proc.kill(); } catch (e) { /* gone */ }
  setTimeout(() => { try { rmSync(profile, { recursive: true, force: true }); } catch (e) { /* busy */ } }, 300);
  if (payload) process.stdout.write(JSON.stringify(payload));
  setTimeout(() => process.exit(code), 600);
}

let target;
for (let i = 0; i < 150 && !target; i++) {
  await sleep(100);
  try {
    const list = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
    target = list.find((t) => t.type === 'page');
  } catch (e) { /* not up yet */ }
}
if (!target) finish(2, { error: 'chrome did not start' });

const ws = new WebSocket(target.webSocketDebuggerUrl);
await new Promise((r) => ws.addEventListener('open', r));
let id = 0;
const pending = new Map();
const logs = [];
ws.addEventListener('message', (ev) => {
  const msg = JSON.parse(typeof ev.data === 'string' ? ev.data : ev.data.toString());
  if (msg.id && pending.has(msg.id)) { pending.get(msg.id)(msg); pending.delete(msg.id); return; }
  if (msg.method === 'Runtime.consoleAPICalled' && (msg.params.type === 'error' || msg.params.type === 'warning')) {
    logs.push('console.' + msg.params.type + ': ' + msg.params.args.map((a) => a.value ?? a.description).join(' '));
  }
  if (msg.method === 'Runtime.exceptionThrown') {
    const d = msg.params.exceptionDetails;
    logs.push('exception: ' + (d.exception?.description || d.text));
  }
  if (msg.method === 'Log.entryAdded' && msg.params.entry.level === 'error') logs.push('log: ' + msg.params.entry.text);
});
const send = (method, params = {}) => new Promise((resolve) => {
  const mid = ++id;
  pending.set(mid, resolve);
  ws.send(JSON.stringify({ id: mid, method, params }));
});
const evaluate = async (expression) => {
  const r = await send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true });
  if (r.result?.exceptionDetails) throw new Error(r.result.exceptionDetails.exception?.description || 'eval failed');
  return r.result?.result?.value;
};
const KEYS = { ArrowDown: 40, ArrowUp: 38, ArrowLeft: 37, ArrowRight: 39, Enter: 13, Escape: 27, End: 35, Home: 36, PageDown: 34, PageUp: 33 };

await send('Page.enable');
await send('Runtime.enable');
await send('Log.enable');
await send('Performance.enable');
await send('Emulation.setDeviceMetricsOverride', { width: W, height: H, deviceScaleFactor: plan.dpr || 1, mobile: false });
await send('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-color-scheme', value: plan.dark ? 'dark' : 'light' }] });
const t0 = Date.now();
await send('Page.navigate', { url });

const results = {};
try {
  for (const s of plan.steps) {
    if (s.wait) await sleep(s.wait);
    if (s.until) {
      const deadline = Date.now() + (s.timeout || 30000);
      let ok = false;
      while (Date.now() < deadline) {
        try { if (await evaluate(s.until)) { ok = true; break; } } catch (e) { /* page not ready */ }
        await sleep(25);
      }
      if (!ok) throw new Error('timed out waiting for: ' + s.until);
      if (s.name && !s.eval) results[s.name] = Date.now() - t0;
    }
    if (s.eval) results[s.name || s.eval.slice(0, 40)] = await evaluate(s.eval);
    if (s.cdp) { const r = await send(s.cdp, s.params || {}); results[s.name || s.cdp] = r.result; }
    for (const kind of ['moveEval', 'clickEval']) {
      if (!s[kind]) continue;
      const xy = JSON.parse(await evaluate(s[kind]));
      if (kind === 'moveEval') s.move = xy; else s.click = xy;
    }
    if (s.resize) await send('Emulation.setDeviceMetricsOverride', { width: s.resize[0], height: s.resize[1], deviceScaleFactor: plan.dpr || 1, mobile: false });
    if (s.move) await send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: s.move[0], y: s.move[1] });
    if (s.click) {
      await send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: s.click[0], y: s.click[1] });
      await send('Input.dispatchMouseEvent', { type: 'mousePressed', x: s.click[0], y: s.click[1], button: 'left', clickCount: 1 });
      await send('Input.dispatchMouseEvent', { type: 'mouseReleased', x: s.click[0], y: s.click[1], button: 'left', clickCount: 1 });
    }
    if (s.wheel) await send('Input.dispatchMouseEvent', { type: 'mouseWheel', x: s.wheel[0], y: s.wheel[1], deltaX: s.wheel[2], deltaY: s.wheel[3] });
    if (s.key) {
      const k = s.key;
      const vk = KEYS[k] || k.toUpperCase().charCodeAt(0);
      await send('Input.dispatchKeyEvent', { type: 'rawKeyDown', key: k, code: k, windowsVirtualKeyCode: vk });
      if (k.length === 1) await send('Input.dispatchKeyEvent', { type: 'char', text: k, key: k });
      await send('Input.dispatchKeyEvent', { type: 'keyUp', key: k, code: k, windowsVirtualKeyCode: vk });
    }
    if (s.type) await send('Input.insertText', { text: s.type });
    if (s.shot && shotDir) {
      await sleep(s.settle ?? 150);
      const r = await send('Page.captureScreenshot', { format: 'png' });
      writeFileSync(join(shotDir, s.shot + '.png'), Buffer.from(r.result.data, 'base64'));
    }
  }
  finish(0, { results, logs });
} catch (err) {
  finish(1, { results, logs, error: String(err && err.message || err) });
}
