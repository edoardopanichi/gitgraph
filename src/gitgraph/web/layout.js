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
 * To find the edges crossing an arbitrary window of rows quickly, a snapshot
 * of the unresolved (still running) edges is kept every K rows.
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
    this.checkpoints = []; // checkpoints[k]: Int32Array of edges running at row k*K
  };

  Layout.prototype._nextColor = function () {
    var c = this.colorCounter % this.paletteSize;
    this.colorCounter++;
    return c;
  };

  Layout.prototype._freeLane = function () {
    var lanes = this.laneSha;
    for (var j = 0; j < lanes.length; j++) {
      if (lanes[j] === '') return j;
    }
    lanes.push('');
    this.laneColor.push(0);
    this.laneEdges.push(null);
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
    return e;
  };

  Layout.prototype._snapshot = function () {
    var ids = [];
    var edges = this.laneEdges;
    for (var j = 0; j < edges.length; j++) {
      var list = edges[j];
      if (list) for (var k = 0; k < list.length; k++) ids.push(list[k]);
    }
    this.checkpoints.push(Int32Array.from(ids));
  };

  /**
   * Add the next commit (newest first). `parents` is an array of shas.
   * Returns the row. A commit seen twice is ignored (returns its old row).
   */
  Layout.prototype.add = function (sha, parents) {
    if (this.index.has(sha)) return this.index.get(sha);
    var row = this.n;
    if (row % this.K === 0) this._snapshot();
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
        lanes[j] = RESERVED;
        this.laneEdges[j] = null;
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
        lanes[lane] = p;
        this.laneColor[lane] = lcolor;
        this.laneEdges[lane] = [];
        var w = this.waiting.get(p);
        if (w) w.push(lane); else this.waiting.set(p, [lane]);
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
          lanes[lane] = p;
          this.laneColor[lane] = lcolor;
          this.laneEdges[lane] = [];
          this.waiting.set(p, [lane]);
          if (lane > this.maxCol) this.maxCol = lane;
        }
      }
      this.laneEdges[lane].push(this._addEdge(row, c, lane, lcolor));
    }

    // Release the lanes this row consumed (they become reusable next row).
    if (lanes[c] === RESERVED) lanes[c] = '';
    if (freed) {
      for (k = 0; k < freed.length; k++) {
        if (lanes[freed[k]] === RESERVED) lanes[freed[k]] = '';
      }
    }
    return row;
  };

  /** Number of lanes currently running (unresolved edges' lanes). */
  Layout.prototype.activeLanes = function () {
    var count = 0;
    for (var j = 0; j < this.laneSha.length; j++) if (this.laneSha[j] !== '') count++;
    return count;
  };

  /**
   * Call fn(edgeId) for every edge that touches rows [a, b].
   * An unresolved edge extends to the last loaded row and beyond.
   */
  Layout.prototype.forEdgesInRows = function (a, b, fn) {
    if (this.n === 0 || b < a) return;
    if (a < 0) a = 0;
    var cp = Math.min(Math.floor(a / this.K), this.checkpoints.length - 1);
    var start = cp * this.K;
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
