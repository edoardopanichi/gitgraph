/*
 * gitgraph - incremental lane layout.
 *
 * Commits arrive newest first (children before parents, as git log
 * --date-order/--topo-order guarantees). Each commit gets a row (its index)
 * and a column. Every parent link becomes one edge:
 *
 *   (r1, c1)  child row / column
 *   L         the lane (column) the edge travels down in
 *   (r2, c2)  parent row / column, r2 = -1 while the parent is not loaded
 *
 * An edge is drawn as: bend from c1 into L over one row, straight down in L,
 * bend from L into c2 over the last row. Lanes never move sideways, so the
 * picture is stable while more commits stream in.
 *
 * To find the edges crossing an arbitrary window of rows quickly, snapshots of
 * the unresolved (still running) edges are kept. They are taken every K rows,
 * or less often while many edges run at once, so their total size stays below
 * about 4 ids per commit even for histories with thousands of open branches.
 *
 * Every step is O(1) amortized (O(log lanes) to find a free lane), so the
 * cost does not grow with the number of simultaneously open branches.
 *
 * Works in the browser (window.GitGraphLayout) and in Node (module.exports).
 */
(function (root) {
  'use strict';

  var RESERVED = -2; // lane freed in the current row; not reusable until next row

  function grow(arr, need) {
    if (need <= arr.length) return arr;
    var size = arr.length * 2;
    while (size < need) size *= 2;
    var next = new arr.constructor(size);
    next.set(arr);
    return next;
  }

  function Layout(opts) {
    opts = opts || {};
    this.K = opts.checkpointEvery || 64;
    this.paletteSize = opts.paletteSize || 10;
    this.reset();
  }

  Layout.prototype.reset = function () {
    this.n = 0;
    this.index = new Map(); // sha -> row
    this.col = new Int32Array(1024);
    this.color = new Int32Array(1024);
    this.maxCol = 0;
    // edges (struct of arrays)
    this.ne = 0;
    this.eR1 = new Int32Array(1024);
    this.eC1 = new Int32Array(1024);
    this.eL = new Int32Array(1024);
    this.eR2 = new Int32Array(1024);
    this.eC2 = new Int32Array(1024);
    this.eColor = new Int32Array(1024);
    // lanes: laneSha[j] is the commit lane j waits for ('' = free)
    this.laneSha = [];
    this.laneColor = [];
    this.laneEdges = []; // lane -> array of edge ids ending at laneSha
    this.waiting = new Map(); // sha -> array of lanes waiting for it
    this.colorCounter = 0;
    this.freeHeap = []; // min-heap of free lane indices (may hold stale entries)
    this.activeSet = new Set(); // lanes waiting for a commit
    this.activeEdges = 0; // unresolved edges
    this.cpRows = []; // row of each snapshot (increasing)
    this.checkpoints = []; // checkpoints[i]: Int32Array of edges running at row cpRows[i]
  };

  function heapPush(h, v) {
    var i = h.length;
    h.push(v);
    while (i > 0) {
      var parent = (i - 1) >> 1;
      if (h[parent] <= v) break;
      h[i] = h[parent];
      i = parent;
    }
    h[i] = v;
  }

  function heapPop(h) {
    var top = h[0], last = h.pop();
    if (h.length) {
      var i = 0, n = h.length;
      for (;;) {
        var l = 2 * i + 1, r = l + 1, m = i;
        var mv = last;
        if (l < n && h[l] < mv) { m = l; mv = h[l]; }
        if (r < n && h[r] < mv) { m = r; mv = h[r]; }
        if (m === i) break;
        h[i] = h[m];
        i = m;
      }
      h[i] = last;
    }
    return top;
  }

  // Reuse the parent string already held by a child when its commit arrives.
  Layout.prototype.canonicalSha = function (sha) {
    var lanes = this.waiting.get(sha);
    return lanes ? this.laneSha[lanes[0]] : sha;
  };

  Layout.prototype._release = function (j) { // lane j becomes free
    this.laneSha[j] = '';
    this.activeSet.delete(j);
    heapPush(this.freeHeap, j);
  };

  Layout.prototype._occupy = function (j, sha) {
    this.laneSha[j] = sha;
    this.activeSet.add(j);
  };

  Layout.prototype._nextColor = function () {
    var c = this.colorCounter % this.paletteSize;
    this.colorCounter++;
    return c;
  };

  // lowest free lane (lanes reserved in the current row are not free)
  Layout.prototype._freeLane = function () {
    var lanes = this.laneSha, h = this.freeHeap;
    while (h.length) {
      var j = heapPop(h);
      if (lanes[j] === '') return j; // else a stale entry: the lane was taken since
    }
    lanes.push('');
    this.laneColor.push(0);
    this.laneEdges.push([]);
    return lanes.length - 1;
  };

  Layout.prototype._addEdge = function (r1, c1, lane, color) {
    var e = this.ne++;
    if (e >= this.eR1.length) {
      var need = e + 1;
      this.eR1 = grow(this.eR1, need);
      this.eC1 = grow(this.eC1, need);
      this.eL = grow(this.eL, need);
      this.eR2 = grow(this.eR2, need);
      this.eC2 = grow(this.eC2, need);
      this.eColor = grow(this.eColor, need);
    }
    this.eR1[e] = r1;
    this.eC1[e] = c1;
    this.eL[e] = lane;
    this.eR2[e] = -1;
    this.eC2[e] = lane;
    this.eColor[e] = color;
    this.activeEdges++;
    return e;
  };

  Layout.prototype._snapshot = function (row) {
    var ids = new Int32Array(this.activeEdges), n = 0;
    var edges = this.laneEdges;
    this.activeSet.forEach(function (j) {
      var list = edges[j];
      if (list) for (var k = 0; k < list.length; k++) ids[n++] = list[k];
    });
    this.cpRows.push(row);
    this.checkpoints.push(n === ids.length ? ids : ids.subarray(0, n));
  };

  /**
   * Add the next commit (newest first). `parents` is an array of shas.
   * Returns the row. A commit seen twice is ignored (returns its old row).
   */
  Layout.prototype.add = function (sha, parents) {
    var previous = this.index.get(sha);
    if (previous !== undefined) return previous;
    var row = this.n;
    var lastCp = this.cpRows.length ? this.cpRows[this.cpRows.length - 1] : -Infinity;
    if (row - lastCp >= Math.max(this.K, this.activeEdges >> 2)) this._snapshot(row);
    this.n++;
    if (row >= this.col.length) {
      this.col = grow(this.col, row + 1);
      this.color = grow(this.color, row + 1);
    }
    this.index.set(sha, row);

    var lanes = this.laneSha;
    var waiting = this.waiting.get(sha);
    var c, color, j, k;
    var freed = null;
    if (waiting && waiting.length) {
      c = waiting[0];
      for (k = 1; k < waiting.length; k++) if (waiting[k] < c) c = waiting[k];
      color = this.laneColor[c];
      freed = waiting;
      for (k = 0; k < waiting.length; k++) {
        j = waiting[k];
        var ids = this.laneEdges[j];
        for (var m = 0; m < ids.length; m++) {
          this.eR2[ids[m]] = row;
          this.eC2[ids[m]] = c;
        }
        this.activeEdges -= ids.length;
        lanes[j] = RESERVED;
        ids.length = 0; // keep the edge list for the next occupant of this lane
      }
      this.waiting.delete(sha);
    } else {
      c = this._freeLane();
      color = this._nextColor();
    }
    this.col[row] = c;
    this.color[row] = color;
    if (c > this.maxCol) this.maxCol = c;
    lanes[c] = RESERVED;

    for (k = 0; k < parents.length; k++) {
      var p = parents[k];
      var lane, lcolor;
      if (k === 0) {
        // First parent continues straight down in this commit's column.
        lane = c;
        lcolor = color;
        this._occupy(lane, p);
        this.laneColor[lane] = lcolor;
        var w = this.waiting.get(p);
        // Most commits simply continue one lane. Reuse its waiting list
        // and keep it active instead of deleting and reinserting it.
        if (w) w.push(lane);
        else this.waiting.set(p, freed && freed.length === 1 ? freed : [lane]);
      } else {
        var existing = this.waiting.get(p);
        if (existing && existing.length) {
          // Join the lane already heading to this parent (nearest one).
          lane = existing[0];
          for (var q = 1; q < existing.length; q++) {
            if (Math.abs(existing[q] - c) < Math.abs(lane - c)) lane = existing[q];
          }
          lcolor = this.laneColor[lane];
        } else {
          lane = this._freeLane();
          lcolor = this._nextColor();
          this._occupy(lane, p);
          this.laneColor[lane] = lcolor;
          this.waiting.set(p, [lane]);
          if (lane > this.maxCol) this.maxCol = lane;
        }
      }
      this.laneEdges[lane].push(this._addEdge(row, c, lane, lcolor));
    }

    // Release the lanes this row consumed (they become reusable next row).
    if (lanes[c] === RESERVED) this._release(c);
    if (freed) {
      for (k = 0; k < freed.length; k++) {
        if (lanes[freed[k]] === RESERVED) this._release(freed[k]);
      }
    }
    return row;
  };

  /** Number of lanes currently running (unresolved edges' lanes). */
  Layout.prototype.activeLanes = function () {
    return this.activeSet.size;
  };

  /**
   * Call fn(edgeId) for every edge that touches rows [a, b].
   * An unresolved edge extends to the last loaded row and beyond.
   */
  Layout.prototype.forEdgesInRows = function (a, b, fn) {
    if (this.n === 0 || b < a) return;
    if (a < 0) a = 0;
    // last snapshot taken at or before row a
    var rows = this.cpRows, lo0 = 0, hi0 = rows.length - 1;
    while (lo0 < hi0) {
      var m0 = (lo0 + hi0 + 1) >>> 1;
      if (rows[m0] <= a) lo0 = m0; else hi0 = m0 - 1;
    }
    var cp = lo0;
    var start = rows[cp];
    var eR1 = this.eR1, eR2 = this.eR2;
    var snap = this.checkpoints[cp];
    var i, e, r2;
    for (i = 0; i < snap.length; i++) {
      e = snap[i];
      r2 = eR2[e];
      if (r2 === -1 || r2 >= a) fn(e);
    }
    // edges are appended in order of r1: binary search the first r1 >= start
    var lo = 0, hi = this.ne;
    while (lo < hi) {
      var mid = (lo + hi) >>> 1;
      if (eR1[mid] < start) lo = mid + 1; else hi = mid;
    }
    for (e = lo; e < this.ne && eR1[e] <= b; e++) {
      r2 = eR2[e];
      if (r2 === -1 || r2 >= a) fn(e);
    }
  };

  /** Plain-object view of an edge (handy for tests). */
  Layout.prototype.edge = function (e) {
    return {
      r1: this.eR1[e], c1: this.eC1[e], lane: this.eL[e],
      r2: this.eR2[e], c2: this.eC2[e], color: this.eColor[e],
    };
  };

  var api = { Layout: Layout };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.GitGraphLayout = api;
})(typeof self !== 'undefined' ? self : this);
