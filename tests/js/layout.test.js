// node --test tests/js
'use strict';
const test = require('node:test');
const assert = require('node:assert');
const path = require('node:path');
const { Layout } = require(path.join(__dirname, '..', '..', 'src', 'gitgraph', 'web', 'layout.js'));

function build(commits, opts) {
  const L = new Layout(opts);
  for (const [sha, parents] of commits) L.add(sha, parents);
  return L;
}

// Deterministic PRNG so failures are reproducible.
function rng(seed) {
  let s = seed >>> 0;
  return () => { s = (s * 1664525 + 1013904223) >>> 0; return s / 4294967296; };
}

// Random history with branches, merges, octopus merges and extra roots.
// Returns commits in "children before parents" order.
function randomHistory(seed, size) {
  const rand = rng(seed);
  const commits = []; // creation order: [sha, parents]
  const heads = [];
  let id = 0;
  const mk = (parents) => { const sha = 'c' + (id++); commits.push([sha, parents]); return sha; };
  heads.push(mk([]));
  while (commits.length < size) {
    const x = rand();
    const b = Math.floor(rand() * heads.length);
    if (x < 0.55) {
      heads[b] = mk([heads[b]]);
    } else if (x < 0.72) {
      const from = commits[Math.floor(rand() * commits.length)][0];
      heads.push(mk([from]));
    } else if (x < 0.92 && heads.length > 1) {
      let o = Math.floor(rand() * heads.length);
      if (o === b) o = (o + 1) % heads.length;
      heads[b] = mk([heads[b], heads[o]]);
      if (rand() < 0.5) heads.splice(o, 1);
    } else if (x < 0.95 && heads.length > 2) {
      heads[b] = mk([heads[b], heads[(b + 1) % heads.length], heads[(b + 2) % heads.length]]);
    } else if (x < 0.97) {
      heads.push(mk([]));
    } else {
      heads[b] = mk([heads[b]]);
    }
  }
  return commits;
}

function dateOrder(commits) { return commits.slice().reverse(); }

// Random topological order (children first) to mimic --topo-order variety.
function randomTopo(commits, seed) {
  const rand = rng(seed);
  const children = new Map();
  for (const [sha, ps] of commits) for (const p of ps) children.set(p, (children.get(p) || 0) + 1);
  const byId = new Map(commits);
  const ready = commits.filter(([sha]) => !children.get(sha)).map(([sha]) => sha);
  const out = [];
  while (ready.length) {
    const i = Math.floor(rand() * ready.length);
    const sha = ready.splice(i, 1)[0];
    out.push([sha, byId.get(sha)]);
    for (const p of byId.get(sha)) {
      const left = children.get(p) - 1;
      children.set(p, left);
      if (left === 0) ready.push(p);
    }
  }
  return out;
}

function checkInvariants(L, commits) {
  const n = L.n;
  const shaOf = commits.map((c) => c[0]);
  const target = [];
  let prevRow = -1, k = 0;
  for (let e = 0; e < L.ne; e++) {
    const { r1, c1, lane, r2, c2 } = L.edge(e);
    const child = commits[r1];
    // edges of one row are added in parent order
    k = r1 === prevRow ? k + 1 : 0;
    prevRow = r1;
    const parent = child[1][k];
    target.push(parent);
    assert.ok(r1 >= 0 && r1 < n);
    assert.strictEqual(c1, L.col[r1], 'edge starts at its child');
    if (r2 >= 0) {
      assert.ok(r2 > r1, 'parent below child');
      assert.strictEqual(c2, L.col[r2], 'edge ends at its parent');
      assert.strictEqual(shaOf[r2], parent, 'edge ends at its parent commit');
    } else {
      assert.ok(!L.index.has(parent), 'unresolved edge only for a parent that is not loaded');
    }
    // no line runs through somebody else's dot
    const end = r2 >= 0 ? r2 : n;
    for (let r = r1 + 1; r < end; r++) {
      assert.notStrictEqual(L.col[r], lane, `edge ${e} (${r1}->${r2} lane ${lane}) crosses dot at row ${r}`);
    }
  }
  // every parent link has exactly one edge
  let links = 0;
  for (const [, ps] of commits) links += ps.length;
  assert.strictEqual(L.ne, links);
  // lanes are exclusive: overlapping vertical runs in one lane share the target
  const runs = [];
  for (let e = 0; e < L.ne; e++) {
    const { r1, c1, lane, r2, c2 } = L.edge(e);
    if (r2 === r1 + 1) continue;
    const s = c1 !== lane ? r1 + 1 : r1;
    const t = r2 < 0 ? n + 1 : (c2 !== lane ? r2 - 1 : r2);
    runs.push({ e, lane, s, t });
  }
  runs.sort((a, b) => a.lane - b.lane || a.s - b.s);
  for (let i = 0; i < runs.length; i++) {
    for (let j = i + 1; j < runs.length && runs[j].lane === runs[i].lane && runs[j].s < runs[i].t; j++) {
      const a = runs[i], b = runs[j];
      if (Math.min(a.t, b.t) - Math.max(a.s, b.s) > 0 && target[a.e] !== target[b.e]) {
        assert.fail(`edges ${a.e} and ${b.e} share lane ${a.lane} over rows ${b.s}-${Math.min(a.t, b.t)}`);
      }
    }
  }
}

function checkWindowQuery(L, seed) {
  const rand = rng(seed);
  for (let k = 0; k < 60; k++) {
    const a = Math.floor(rand() * L.n);
    const b = Math.min(L.n + 5, a + Math.floor(rand() * 80));
    const got = new Set();
    L.forEdgesInRows(a, b, (e) => got.add(e));
    const want = new Set();
    for (let e = 0; e < L.ne; e++) {
      const r1 = L.eR1[e], r2 = L.eR2[e];
      if (r1 <= b && (r2 === -1 || r2 >= a)) want.add(e);
    }
    assert.deepStrictEqual([...got].sort((x, y) => x - y), [...want].sort((x, y) => x - y), `window ${a}-${b}`);
  }
}

test('linear history stays in one column', () => {
  const L = build([['c', ['b']], ['b', ['a']], ['a', []]]);
  assert.deepStrictEqual(Array.from(L.col.slice(0, 3)), [0, 0, 0]);
  assert.strictEqual(L.maxCol, 0);
  assert.deepStrictEqual(L.edge(0), { r1: 0, c1: 0, lane: 0, r2: 1, c2: 0, color: L.color[0] });
});

test('branch and merge', () => {
  //  M = merge(m2, f1); m2 -> m1; f1 -> m1; m1 -> root
  const L = build([['M', ['m2', 'f1']], ['m2', ['m1']], ['f1', ['m1']], ['m1', ['r']], ['r', []]]);
  assert.strictEqual(L.col[0], 0);
  assert.strictEqual(L.col[1], 0); // first parent keeps the column
  assert.strictEqual(L.col[2], 1); // merged branch opens a lane
  assert.strictEqual(L.col[3], 0); // fork point joins back to the left
  const merge = L.edge(1);
  assert.deepStrictEqual([merge.r1, merge.c1, merge.lane, merge.r2, merge.c2], [0, 0, 1, 2, 1]);
  const back = L.edge(3); // f1 -> m1 bends from lane 1 into column 0
  assert.deepStrictEqual([back.r1, back.lane, back.r2, back.c2], [2, 1, 3, 0]);
  assert.notStrictEqual(L.color[2], L.color[0]);
  checkInvariants(L, [['M', ['m2', 'f1']], ['m2', ['m1']], ['f1', ['m1']], ['m1', ['r']], ['r', []]]);
});

test('two tips and unrelated roots', () => {
  const commits = [['a2', ['a1']], ['b2', ['b1']], ['a1', []], ['b1', []]];
  const L = build(commits);
  assert.deepStrictEqual(Array.from(L.col.slice(0, 4)), [0, 1, 0, 1]);
  checkInvariants(L, commits);
});

test('duplicates are ignored and missing parents stay open', () => {
  const L = build([['b', ['a']], ['b', ['a']], ['a', ['gone']]]);
  assert.strictEqual(L.n, 2);
  assert.strictEqual(L.edge(1).r2, -1);
  let count = 0;
  L.forEdgesInRows(0, 10, () => count++);
  assert.strictEqual(count, 2);
});

test('a freed lane is not reused in the same row', () => {
  // X has two children in different lanes; X's merge parent must not take lane 1 in the same row
  const commits = [['p', ['x']], ['q', ['x']], ['x', ['y', 'z']], ['y', []], ['z', []]];
  const L = build(commits);
  assert.strictEqual(L.col[2], 0);
  const mergeEdge = L.edge(3);
  assert.notStrictEqual(mergeEdge.lane, 1);
  checkInvariants(L, commits);
});

test('random histories keep all invariants (date order)', () => {
  for (let seed = 1; seed <= 40; seed++) {
    const commits = dateOrder(randomHistory(seed, 400));
    const L = build(commits, { checkpointEvery: 16 });
    checkInvariants(L, commits);
    checkWindowQuery(L, seed * 7);
  }
});

test('random histories keep all invariants (topological order)', () => {
  for (let seed = 1; seed <= 40; seed++) {
    const commits = randomTopo(randomHistory(seed + 100, 300), seed);
    const L = build(commits, { checkpointEvery: 8 });
    checkInvariants(L, commits);
    checkWindowQuery(L, seed * 13);
  }
});

test('truncated history (max-count) keeps invariants', () => {
  for (let seed = 1; seed <= 20; seed++) {
    const commits = dateOrder(randomHistory(seed + 300, 300)).slice(0, 150);
    const L = build(commits, { checkpointEvery: 16 });
    checkInvariants(L, commits);
    checkWindowQuery(L, seed);
  }
});

test('large history is fast', () => {
  const commits = dateOrder(randomHistory(99, 200000));
  const t0 = process.hrtime.bigint();
  const L = build(commits);
  const ms = Number(process.hrtime.bigint() - t0) / 1e6;
  assert.strictEqual(L.n, 200000);
  assert.ok(ms < 3000, `layout took ${ms} ms`);
  const t1 = process.hrtime.bigint();
  for (let i = 0; i < 2000; i++) L.forEdgesInRows(i * 90, i * 90 + 40, () => {});
  const qms = Number(process.hrtime.bigint() - t1) / 1e6 / 2000;
  assert.ok(qms < 5, `window query took ${qms} ms`);
});
