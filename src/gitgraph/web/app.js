/* gitgraph web UI: streams `git log` from the local server, lays it out
 * incrementally (layout.js) and draws only the visible rows (canvas for the
 * graph and date gutter, a small pool of DOM rows for the text). */
(function () {
  'use strict';

  var ROW_H = 28;
  var LANE_W = 16;
  var GUTTER_W = 86;
  var HEAD_H = 26; // column header (CSS --head-h)
  var GRAPH_PAD = 14;
  var params = new URLSearchParams(location.search); // overrides used by the automated UI checks
  function numParam(name, def) { var v = parseInt(params.get(name) || '', 10); return v > 0 ? v : def; }
  var MAX_SCROLL_PX = numParam('maxscroll', 15000000); // browsers cap element heights; beyond this we scale
  var EAGER_ROWS = numParam('eager', 200000); // stream eagerly up to here, then only when scrolled near the end
  var PREFETCH_ROWS = numParam('prefetch', 20000);
  // how many ref pills fit next to a subject, by width of the rows column

  var PALETTE = {
    light: ['#e5484d', '#12a594', '#d6409f', '#3e63dd', '#f76b15', '#8e4ec6', '#30a46c', '#0090ff', '#c2881b', '#ab4aba'],
    dark: ['#ff6369', '#0bd8b6', '#f665b4', '#7a9cff', '#ff8b3e', '#b58aff', '#3dd68c', '#52a9ff', '#f1c21b', '#e07be0'],
  };

  // ------------------------------------------------------------------ dom
  var $ = function (id) { return document.getElementById(id); };
  var viewport = $('viewport');
  var stage = $('stage');
  var spacer = $('spacer');
  var canvas = $('canvas');
  var bodyEl = $('graphbody'); // everything below the column header
  var labelsEl = $('labels');
  var colhead = $('colhead');
  var ctx = canvas.getContext('2d');
  var rowsEl = $('rows');
  var splitter = $('splitter');
  var tooltip = $('tooltip');
  var details = $('details');
  var detailsBody = $('details-body');
  var searchInput = $('search');
  var searchCount = $('search-count');
  var picker = $('picker');
  var scopeBtn = $('scope');
  var scopeLabel = $('scope-label');
  var scopePop = $('scope-pop');
  var scopeFind = $('scope-find');
  var scopeQuick = $('scope-quick');
  var scopeList = $('scope-list');
  var statsEl = $('stats');
  var loadingEl = $('loading');
  var emptyEl = $('empty');
  var toastEl = $('toast');
  var overlay = $('overlay');

  // Shortcut labels: Cmd on macOS, Ctrl elsewhere.
  var isMac = /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent);
  document.querySelectorAll('.mod-f').forEach(function (el) { el.textContent = isMac ? '⌘F' : 'Ctrl+F'; });

  // Put the sticky stage before the spacer so it stays in view while scrolling.
  viewport.insertBefore(stage, spacer);
  stage.classList.add('sticky');

  // ---------------------------------------------------------------- state
  var S = {
    meta: null,
    opts: { order: 'date', scope: 'all', remotes: true, tags: true },
    refsBySha: new Map(),
    loading: false, paused: false,
    loadStart: 0,
    selected: -1, hoverRow: -1, hoverDot: -1, revealRow: -1,
    refsW: 0, labelNatural: 0, labelWidths: new Map(),
    userGraphW: null, graphX: 0, paneW: 120,
    query: '', matchPos: -1,
    theme: 'light', palette: PALETTE.light,
    top: 0, first: 0, vh: 0, vw: 0,
    detailCache: new Map(),
  };
  var gen = 0;
  var controller = null;
  var pumpFn = null;

  // ---------------------------------------------------------------- utils
  function storageGet(k) { try { return localStorage.getItem(k); } catch (e) { return null; } }
  function storageSet(k, v) { try { localStorage.setItem(k, v); } catch (e) { /* private mode */ } }

  function esc(s) {
    return String(s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  var hlCache = { q: null, re: null };
  function highlight(text, q) {
    if (!q) return esc(text);
    if (hlCache.q !== q) {
      hlCache.q = q;
      hlCache.re = new RegExp(q.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'gi');
    }
    var re = hlCache.re, out = '', i = 0, m;
    re.lastIndex = 0;
    while ((m = re.exec(text)) !== null) {
      if (!m[0].length) { re.lastIndex++; continue; }
      out += esc(text.slice(i, m.index)) + '<mark>' + esc(m[0]) + '</mark>';
      i = m.index + m[0].length;
    }
    return out + esc(text.slice(i));
  }

  function hashStr(s) {
    var h = 2166136261;
    for (var i = 0; i < s.length; i++) { h ^= s.charCodeAt(i); h = Math.imul(h, 16777619); }
    return h >>> 0;
  }

  function initials(name) {
    var parts = String(name || '').replace(/[<>()[\]"]/g, ' ').split(/[\s._-]+/).filter(Boolean);
    if (!parts.length) return '?';
    var a = Array.from(parts[0])[0] || '';
    var b = parts.length > 1 ? (Array.from(parts[parts.length - 1])[0] || '') : '';
    return (a + b).toUpperCase();
  }

  // Profile pictures from the repository's GitHub/GitLab host, fetched in the
  // background (2 at a time, newest request first) and kept as blob URLs.
  // Until one arrives, or if there is none, the coloured initials show.
  var avatarCache = new Map(); // lower-case email -> blob URL | null | 'pending'
  var avatarQueue = [];
  var avatarActive = 0;
  var avatarTries = new Map(); // lower-case email -> lookups that the host could not answer
  function avatarFor(email, sha) {
    if (!S.meta || !S.meta.avatars || !email) return null;
    var key = email.toLowerCase();
    var v = avatarCache.get(key);
    if (v === undefined) {
      avatarCache.set(key, 'pending');
      avatarQueue.push([email, sha]);
      pumpAvatars();
      return null;
    }
    return v === 'pending' ? null : v;
  }
  function pumpAvatars() {
    while (avatarActive < 2 && avatarQueue.length) {
      var job = avatarQueue.pop();
      avatarActive++;
      fetchAvatar(job[0], job[1]);
    }
  }
  function fetchAvatar(email, sha) {
    var key = email.toLowerCase();
    fetch('api/avatar?email=' + encodeURIComponent(email) + (sha ? '&sha=' + sha : '')).then(function (res) {
      if (res.status === 503) { // host not reachable right now: ask again later (a few times)
        var tries = (avatarTries.get(key) || 0) + 1;
        avatarTries.set(key, tries);
        if (tries < 4) {
          var wait_s = Math.min(600, Math.max(5, parseInt(res.headers.get('Retry-After'), 10) || 120));
          setTimeout(function () { avatarCache.delete(key); invalidateRows(); schedule(); }, wait_s * 1000);
        }
        return null;
      }
      return res.status === 200 ? res.blob() : null; // 204: no picture
    }).then(function (blob) {
      avatarCache.set(key, blob ? URL.createObjectURL(blob) : null);
      if (blob) { invalidateRows(); schedule(); }
    }, function () {
      avatarCache.set(key, null);
    }).then(function () {
      avatarActive--;
      pumpAvatars();
    });
  }

  function avatarHtml(name, email, cls, sha) {
    var hue = hashStr((email || name || '').toLowerCase()) % 360;
    var light = S.theme === 'dark' ? 42 : 48;
    var url = avatarFor(email, sha);
    return '<span class="avatar' + (cls ? ' ' + cls : '') + (url ? ' has-img' : '') +
      '" style="background:hsl(' + hue + ' 52% ' + light + '%)">' +
      (url ? '<img src="' + esc(url) + '" alt="" decoding="async">' : esc(initials(name))) + '</span>';
  }

  function relTime(t) {
    var s = Date.now() / 1000 - t;
    if (s < 45) return 'just now';
    var m = s / 60, h = m / 60, d = h / 24;
    if (m < 60) return Math.round(m) + ' min ago';
    if (h < 24) return Math.round(h) + ' h ago';
    if (d < 2) return 'yesterday';
    if (d < 30) return Math.round(d) + ' days ago';
    if (d < 365) { var mo = Math.round(d / 30.4); return mo + (mo === 1 ? ' month ago' : ' months ago'); }
    var y = d / 365.25;
    return (y < 10 ? y.toFixed(1).replace(/\.0$/, '') : Math.round(y)) + ' years ago';
  }

  function absTime(t) {
    return new Date(t * 1000).toLocaleString(undefined, {
      year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', timeZoneName: 'short',
    });
  }

  var MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  var thisYear = new Date().getFullYear();

  function toast(msg, ms) {
    toastEl.textContent = msg;
    toastEl.hidden = false;
    clearTimeout(toast.t);
    toast.t = setTimeout(function () { toastEl.hidden = true; }, ms || 1800);
  }

  function fetchJSON(url) {
    return fetch(url).then(function (r) {
      return r.json().then(function (body) {
        if (!r.ok) throw new Error(body && body.error || ('HTTP ' + r.status));
        return body;
      });
    });
  }

  function copyText(text) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      return navigator.clipboard.writeText(text).then(function () { toast('Copied ' + text.slice(0, 12)); });
    }
    var ta = document.createElement('textarea');
    ta.value = text;
    document.body.appendChild(ta);
    ta.select();
    try { document.execCommand('copy'); toast('Copied ' + text.slice(0, 12)); } catch (e) { /* ignore */ }
    ta.remove();
    return Promise.resolve();
  }

  // ---------------------------------------------------------------- theme
  function applyTheme(theme) {
    S.theme = theme;
    document.documentElement.setAttribute('data-theme', theme);
    S.palette = PALETTE[theme];
    invalidateRows();
    schedule();
  }
  var savedTheme = storageGet('gitgraph.theme');
  var mq = window.matchMedia ? window.matchMedia('(prefers-color-scheme: dark)') : null;
  applyTheme(savedTheme || (mq && mq.matches ? 'dark' : 'light'));
  if (mq && mq.addEventListener) {
    mq.addEventListener('change', function (e) { if (!storageGet('gitgraph.theme')) applyTheme(e.matches ? 'dark' : 'light'); });
  }
  $('theme').addEventListener('click', function () {
    var next = S.theme === 'dark' ? 'light' : 'dark';
    storageSet('gitgraph.theme', next);
    applyTheme(next);
  });
  var savedW = parseInt(storageGet('gitgraph.graphW') || '', 10);
  if (savedW > 0) S.userGraphW = savedW;

  // ------------------------------------------------------------- loading
  // D is the dataset on screen. A reload builds a new one in the background
  // and swaps it in once it covers the viewport, so refreshes never flicker.
  function newData() {
    return {
      layout: new window.GitGraphLayout.Layout({ paletteSize: 10 }),
      n: 0,
      shas: [], parents: [], subj: [], author: [], email: [], ct: [], at: [],
      headRow: -1,
      matches: [], matchFlag: new Uint8Array(1024), matchQuery: '',
      hay: [], // per row: lower-cased subject, author and e-mail, made by the first search
      done: false, ended: false, error: null, loadMs: 0,
    };
  }
  var D = newData();

  function logUrl() {
    var o = S.opts;
    var p = ['order=' + o.order];
    if (o.scope.indexOf('ref:') === 0) {
      p.push('scope=refs', 'ref=' + encodeURIComponent(o.scope.slice(4)));
    } else {
      p.push('scope=' + o.scope);
    }
    p.push('remotes=' + (o.remotes ? 1 : 0), 'tags=' + (o.tags ? 1 : 0));
    if (S.meta && S.meta.defaults.maxCount) p.push('max=' + S.meta.defaults.maxCount);
    return 'api/log?' + p.join('&');
  }

  function ingestLine(d, line) {
    if (line.charCodeAt(0) === 0x1e) { // trailer "\x1eEND\t<rc>"
      var rc = parseInt(line.split('\t')[1], 10);
      d.ended = true;
      if (rc) d.error = 'git log exited with code ' + rc;
      return;
    }
    var f = line.split('\x1f');
    if (f.length < 7) return;
    var sha = f[0];
    var parents = f[1] ? f[1].split(' ') : [];
    var row = d.layout.add(sha, parents);
    if (row !== d.n) return; // duplicate
    d.shas.push(sha);
    d.parents.push(parents);
    d.ct.push(+f[2]);
    d.at.push(+f[3]);
    d.author.push(f[4]);
    d.email.push(f[5]);
    d.subj.push(f.length > 7 ? f.slice(6).join('\x1f') : f[6]);
    d.n++;
    if (S.meta && sha === S.meta.head.sha) d.headRow = row;
    if (S.query && d.matchQuery === S.query) testMatch(d, row);
    else if (d.matchQuery !== S.query) d.matchQuery = null; // rows skipped: recompute on swap
  }

  // keep: preserve the view position; soft: a background refresh (on failure
  // the old graph stays instead of an error screen)
  function load(keep, soft) {
    var myGen = ++gen;
    if (controller) controller.abort();
    controller = window.AbortController ? new AbortController() : null;
    var nd = newData();
    nd.matchQuery = S.query;
    // what to keep in place across the swap
    // Keep the view in place across the swap: anchor on the selected row when
    // it is on screen, otherwise on the first visible row.
    // When the view is at the very top it stays there, so new commits show up.
    var anchor = null;
    // (a selection still waiting from a previous reload is kept as it is)
    if (S.selected >= 0 && S.selected < D.n) S.pendingSelSha = D.shas[S.selected];
    if (keep && D.n && S.top > 0) {
      var vis = S.selected >= S.first && S.selected <= lastVisibleRow();
      var ar = vis ? S.selected : Math.min(S.first, D.n - 1);
      anchor = { sha: D.shas[ar], row: ar, screen: ar * ROW_H - S.top, top: S.top };
    }
    if (!keep) S.pendingSelSha = null;
    var swapped = false;
    function swap() {
      swapped = true;
      // the user may have selected something while the new history was loading
      if (keep && S.selected >= 0 && S.selected < D.n) S.pendingSelSha = D.shas[S.selected];
      D = nd;
      S.selected = -1; S.hoverRow = -1; S.hoverDot = -1; S.matchPos = -1;
      invalidateRows();
      hideTooltip();
      if (nd.matchQuery !== S.query) recomputeMatches();
      if (anchor) {
        var row = nd.layout.index.get(anchor.sha);
        setTopPx(row !== undefined ? row * ROW_H - anchor.screen : anchor.top);
      } else {
        if (!keep) S.graphX = 0;
        setTopPx(0);
      }
      resolvePendingSelection(false);
      if (keep && !details.hidden && S.selected >= 0) refreshDetailsMeta(S.selected);
    }
    function ready() { // enough of the new history to replace the old one?
      var need = visibleRows() + 2;
      if (!anchor) return nd.n > need || false;
      var row = nd.layout.index.get(anchor.sha);
      if (row !== undefined) return nd.n > row + need;
      // the anchor commit is gone (amend, rebase, filter): keep the same offset
      return nd.n > anchor.row + need + 500;
    }
    // a refresh that produced nothing but an error must not wipe a good graph
    function keepOld() {
      if (!(soft && keep && nd.n === 0 && nd.error && D.n)) return false;
      loadingEl.hidden = true;
      invalidateRows(); // ref pills come from the new meta
      if (!D.done) { // this reload aborted the old stream: say the view is partial
        D.done = true;
        D.error = D.error || 'loading stopped by a failed refresh';
        S.paused = false;
        pumpFn = null;
      }
      S.pendingSelSha = null;
      toast('Could not refresh: ' + nd.error, 6000);
      updateStats();
      return true;
    }
    if (!keep) {
      swap();
      if (!details.hidden) closeDetails();
    }
    S.loading = true;
    S.paused = false;
    S.loadAll = false;
    S.loadStart = performance.now();
    loadingEl.hidden = false;
    emptyEl.hidden = true;
    pumpFn = null;
    schedule();

    fetch(logUrl(), controller ? { signal: controller.signal } : {}).then(function (res) {
      if (!res.ok) return res.json().then(function (b) { throw new Error(b.error || ('HTTP ' + res.status)); });
      var reader = res.body.getReader();
      var decoder = new TextDecoder('utf-8');
      var buf = '';
      var lastPaint = 0;
      function finish() {
        if (myGen !== gen) return;
        buf += decoder.decode();
        if (buf) ingestLine(nd, buf);
        buf = '';
        S.loading = false;
        nd.done = true;
        nd.loadMs = performance.now() - S.loadStart;
        if (!nd.ended && !nd.error) nd.error = 'the history stream was cut off (server stopped?)';
        if (!swapped && keepOld()) return;
        if (!swapped) swap();
        loadingEl.hidden = true;
        afterChunk();
      }
      // Lines of plain ASCII are decoded together, every other line on its own. A string
      // with one non-ASCII character takes two bytes per character, and the fields kept
      // from a line keep the whole decoded string alive: decoding each read (64 KiB) at
      // once would hold the history at two bytes per character (+13 MB on git/git).
      function feed(bytes) {
        var n = bytes.length, start = 0, p = 0;
        while (p < n) {
          var e = bytes.indexOf(10, p);
          if (e < 0) e = n;
          var alone = p === 0 && buf !== ''; // the rest of a line begun in the previous read
          for (var i = p; !alone && i < e; i++) if (bytes[i] > 127) alone = true;
          if (alone) {
            if (p > start) feedText(bytes.subarray(start, p));
            start = Math.min(e + 1, n);
            feedText(bytes.subarray(p, start));
          }
          p = e + 1;
        }
        if (start < n) feedText(bytes.subarray(start, n));
      }
      function feedText(part) {
        buf += decoder.decode(part, { stream: true });
        var nl = buf.lastIndexOf('\n');
        if (nl < 0) return;
        var lines = buf.slice(0, nl).split('\n');
        buf = buf.slice(nl + 1);
        for (var i = 0; i < lines.length; i++) if (lines[i]) ingestLine(nd, lines[i]);
      }
      function pump() {
        if (myGen !== gen) return;
        if (swapped && !S.loadAll && nd.n >= EAGER_ROWS && nd.n - lastVisibleRow() > PREFETCH_ROWS) {
          S.paused = true;
          pumpFn = pump;
          loadingEl.hidden = true;
          updateStats();
          return;
        }
        S.paused = false;
        reader.read().then(function (r) {
          if (myGen !== gen) { reader.cancel().catch(function () {}); return; }
          if (r.done) { finish(); return; }
          feed(r.value);
          if (!swapped && ready()) swap();
          var now = performance.now();
          if (swapped && (now - lastPaint > 60 || nd.n < 400)) { lastPaint = now; afterChunk(); }
          pump();
        }, fail);
      }
      pump();
    }).catch(fail);

    function fail(err) {
      if (myGen !== gen || (err && err.name === 'AbortError')) return;
      S.loading = false;
      nd.error = String(err && err.message || err);
      if (!swapped && keepOld()) return;
      if (!swapped) swap();
      loadingEl.hidden = true;
      afterChunk();
    }
  }

  // After a refresh the selected commit may only show up in a later chunk.
  function resolvePendingSelection(final) {
    var sha = S.pendingSelSha;
    if (!sha) return;
    var row = D.layout.index.get(sha);
    if (row !== undefined) {
      S.pendingSelSha = null;
      S.selected = row;
      if (!details.hidden) {
        if (details.dataset.sha === sha) refreshDetailsMeta(row); else showDetails(row);
      }
      schedule();
    } else if (final) {
      S.pendingSelSha = null;
      if (!details.hidden) closeDetails();
    }
  }

  function afterChunk() {
    resolvePendingSelection(!S.loading);
    if (S.query) updateSearchCount();
    updateStats();
    updateEmpty();
    schedule();
  }

  function resumeIfNeeded() {
    if (pumpFn && (S.loadAll || D.n - lastVisibleRow() <= PREFETCH_ROWS)) {
      var f = pumpFn;
      pumpFn = null;
      loadingEl.hidden = false;
      f();
    }
  }

  function plural(n, word) { return n.toLocaleString() + ' ' + word + (n === 1 ? '' : 's'); }
  function updateStats() {
    var lanes = D.n ? D.layout.maxCol + 1 : 0;
    if (S.loading && !S.paused) statsEl.textContent = 'Loading… ' + plural(D.n, 'commit');
    else if (S.paused) statsEl.textContent = D.n.toLocaleString() + '+ commits (more on scroll)';
    else if (D.error) statsEl.textContent = plural(D.n, 'commit') + ' (incomplete)';
    else statsEl.textContent = plural(D.n, 'commit') + ' · ' + plural(lanes, 'lane') + ' · ' + (D.loadMs / 1000).toFixed(2) + ' s';
  }

  var shownError = null;
  function updateEmpty() {
    if (D.error && D.n > 0) { // keep what was loaded; report the problem without covering it
      emptyEl.hidden = true;
      if (shownError !== D) { shownError = D; toast('Incomplete history: ' + D.error, 8000); }
    } else if (D.error) {
      emptyEl.hidden = false;
      emptyEl.textContent = 'Could not load history: ' + D.error;
    } else if (!S.loading && D.n === 0) {
      emptyEl.hidden = false;
      emptyEl.textContent = S.meta && !S.meta.head.sha && !S.meta.refs.length
        ? 'This repository has no commits yet.' : 'No commits for this selection.';
    } else {
      emptyEl.hidden = true;
    }
  }

  // ---------------------------------------------------------- geometry
  function contentH() { return D.n * ROW_H + ROW_H * 2; }
  function scrollScale() {
    var h = contentH();
    if (h <= MAX_SCROLL_PX) return 1;
    return Math.max(1, (h - S.vh) / Math.max(1, MAX_SCROLL_PX - S.vh));
  }
  // virtualTop is the authoritative offset in content pixels. With huge
  // histories the native scrollbar is scaled down and scrollTop is rounded,
  // so it is only read back when somebody else (scrollbar drag) moved it.
  var virtualTop = 0;
  var lastScrollTop = -1;
  function setTopPx(px) {
    var maxTop = Math.max(0, contentH() - S.vh);
    px = Math.max(0, Math.min(maxTop, px));
    syncSpacer();
    virtualTop = px;
    viewport.scrollTop = px / scrollScale();
    lastScrollTop = viewport.scrollTop;
    readScroll();
    schedule();
  }
  function readScroll() {
    var scale = scrollScale();
    var st = viewport.scrollTop;
    if (scale === 1) virtualTop = st;
    else if (st !== lastScrollTop) virtualTop = st * scale;
    lastScrollTop = st;
    S.top = Math.max(0, Math.min(virtualTop, Math.max(0, contentH() - S.vh)));
    S.first = Math.max(0, Math.floor(S.top / ROW_H));
  }
  function visibleRows() { return Math.ceil(S.vh / ROW_H) + 1; }
  function lastVisibleRow() { return Math.min(D.n - 1, S.first + visibleRows()); }
  function syncSpacer() {
    var h = Math.min(contentH(), MAX_SCROLL_PX);
    spacer.style.height = Math.max(0, h - S.vh) + 'px';
  }
  function graphContentW() { return GRAPH_PAD * 2 + ((D.layout ? D.layout.maxCol : 0) + 1) * LANE_W - LANE_W + 2; }
  // x where the lanes start: date column, then the branch/tag label column
  function graphLeft() { return GUTTER_W + S.refsW; }
  function computeRefsW() {
    if (!S.labelNatural) { S.refsW = 0; return; }
    var cap = Math.max(110, Math.min(300, Math.round(S.vw * 0.26)));
    S.refsW = Math.max(90, Math.min(cap, S.labelNatural));
  }
  function computePane() {
    computeRefsW();
    var maxPane = Math.max(80, S.vw - graphLeft() - 260);
    var auto = Math.min(graphContentW(), Math.max(120, Math.round(S.vw * 0.3)));
    S.paneW = Math.max(40, Math.min(maxPane, S.userGraphW || auto));
    var maxX = Math.max(0, graphContentW() - S.paneW);
    if (S.graphX > maxX) S.graphX = maxX;
    if (S.graphX < 0) S.graphX = 0;
  }
  function X(col) { return graphLeft() + GRAPH_PAD + col * LANE_W - S.graphX; }
  function Y(row) { return row * ROW_H + ROW_H / 2 - S.top; }

  // ------------------------------------------------------------ render
  var rafPending = false;
  function schedule() {
    if (!rafPending) { rafPending = true; requestAnimationFrame(render); }
  }

  var rowPool = [];
  var rowContentKey = []; // what each pooled element currently shows
  function invalidateRows() { rowContentKey = []; }

  function render() {
    rafPending = false;
    S.vh = Math.max(0, viewport.clientHeight - HEAD_H); // the rows area, below the header
    S.vw = viewport.clientWidth;
    stage.style.height = viewport.clientHeight + 'px';
    syncSpacer();
    readScroll();
    computePane();
    if (S.revealRow >= 0) { revealDot(S.revealRow); S.revealRow = -1; }
    var scale = scrollScale();
    if (scale > 1) { // the thumb moves when more history loads into the scaled range
      var want = virtualTop / scale;
      if (Math.abs(viewport.scrollTop - want) > 1) { viewport.scrollTop = want; lastScrollTop = viewport.scrollTop; }
    }
    drawCanvas();
    drawLabels();
    drawRows();
    drawHeader();
    resumeIfNeeded();
  }

  function drawCanvas() {
    var dpr = window.devicePixelRatio || 1;
    var w = graphLeft() + S.paneW;
    var h = S.vh;
    if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
      canvas.width = Math.round(w * dpr);
      canvas.height = Math.round(h * dpr);
      canvas.style.width = w + 'px';
      canvas.style.height = h + 'px';
    }
    var cs = getComputedStyle(document.documentElement);
    var bg = cs.getPropertyValue('--bg').trim();
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.fillStyle = bg;
    ctx.fillRect(0, 0, w, h);
    ctx.fillStyle = cs.getPropertyValue('--gutter-bg').trim();
    ctx.fillRect(0, 0, GUTTER_W, h);
    if (!D.n) return;

    var first = S.first, last = lastVisibleRow();
    // row backgrounds inside the graph area (they continue the DOM rows)
    var selBg = cs.getPropertyValue('--bg-select').trim();
    var hovBg = cs.getPropertyValue('--bg-hover').trim();
    var matchBg = cs.getPropertyValue('--bg-match').trim();
    for (var r = first; r <= last; r++) {
      var fill = r === S.selected ? selBg : (D.matchFlag[r] ? matchBg : (r === S.hoverRow ? hovBg : null));
      if (fill) { ctx.fillStyle = fill; ctx.fillRect(GUTTER_W, r * ROW_H - S.top, S.refsW + S.paneW, ROW_H); }
    }

    ctx.save();
    ctx.beginPath();
    ctx.rect(graphLeft(), 0, S.paneW, h);
    ctx.clip();
    drawEdges(first, last, h);
    drawConnectors(first, last);
    drawDots(first, last, bg);
    ctx.restore();
    drawOverflowFades(bg, h);
    drawGutter(first, last, cs);
  }

  function drawEdges(first, last, h) {
    var L = D.layout;
    var paths = [];
    var pal = S.palette;
    var bend = ROW_H * 0.6;
    var lo = -ROW_H * 2, hi = h + ROW_H * 2;
    var lastRow = D.n - 1;
    var openEnd = D.done ? Y(lastRow + 1) : h + ROW_H;
    function clampY(y) { return y < lo ? lo : (y > hi ? hi : y); }
    function curve(p, x1, y1, x2, y2) {
      if (y2 < lo || y1 > hi) return;
      p.moveTo(x1, y1);
      p.bezierCurveTo(x1, y1 + bend, x2, y2 - bend, x2, y2);
    }
    function line(p, x, y1, y2) {
      if (y2 <= y1 || y2 < lo || y1 > hi) return;
      p.moveTo(x, clampY(y1));
      p.lineTo(x, clampY(y2));
    }
    // lanes scrolled out of the graph pane are skipped (wide histories can
    // have thousands of branches running through every row)
    var minCol = Math.floor((S.graphX - GRAPH_PAD) / LANE_W) - 1;
    var maxCol = Math.ceil((S.graphX + S.paneW - GRAPH_PAD) / LANE_W) + 1;
    L.forEdgesInRows(first - 1, last + 1, function (e) {
      var r1 = L.eR1[e], c1 = L.eC1[e], lane = L.eL[e], r2 = L.eR2[e], c2 = L.eC2[e];
      if ((lane < minCol && c1 < minCol && c2 < minCol) || (lane > maxCol && c1 > maxCol && c2 > maxCol)) return;
      var color = L.eColor[e];
      var p = paths[color] || (paths[color] = new Path2D());
      var x1 = X(c1), y1 = Y(r1), xl = X(lane);
      if (r2 >= 0 && r2 === r1 + 1) { curve(p, x1, y1, X(c2), Y(r2)); return; }
      var vs = y1;
      if (c1 !== lane) { curve(p, x1, y1, xl, Y(r1 + 1)); vs = Y(r1 + 1); }
      if (r2 < 0) { line(p, xl, vs, openEnd); return; }
      if (c2 !== lane) {
        line(p, xl, vs, Y(r2 - 1));
        curve(p, xl, Y(r2 - 1), X(c2), Y(r2));
      } else {
        line(p, xl, vs, Y(r2));
      }
    });
    ctx.lineWidth = 2;
    ctx.lineCap = 'round';
    for (var c = 0; c < paths.length; c++) {
      if (!paths[c]) continue;
      ctx.strokeStyle = pal[c % pal.length];
      ctx.stroke(paths[c]);
    }
  }

  function drawDots(first, last, bg) {
    var L = D.layout, pal = S.palette;
    for (var r = first; r <= last; r++) {
      var x = X(L.col[r]), y = Y(r);
      var color = pal[L.color[r] % pal.length];
      var merge = D.parents[r].length > 1;
      var big = r === S.hoverDot || r === S.selected;
      if (r === S.selected) {
        ctx.beginPath();
        ctx.arc(x, y, 9.5, 0, Math.PI * 2);
        ctx.fillStyle = color;
        ctx.globalAlpha = 0.22;
        ctx.fill();
        ctx.globalAlpha = 1;
      }
      ctx.beginPath();
      ctx.arc(x, y, merge ? (big ? 5.5 : 4.5) : (big ? 6 : 5), 0, Math.PI * 2);
      if (merge) {
        ctx.fillStyle = bg;
        ctx.fill();
        ctx.lineWidth = 2.2;
        ctx.strokeStyle = color;
        ctx.stroke();
      } else {
        ctx.fillStyle = color;
        ctx.fill();
        ctx.lineWidth = 2;
        ctx.strokeStyle = bg;
        ctx.stroke();
      }
      if (r === D.headRow) {
        ctx.beginPath();
        ctx.arc(x, y, 8.5, 0, Math.PI * 2);
        ctx.lineWidth = 1.6;
        ctx.strokeStyle = color;
        ctx.stroke();
      }
    }
  }

  function transparentOf(hex) {
    var m = /^#([0-9a-f]{6})$/i.exec(hex);
    if (!m) return 'rgba(0,0,0,0)';
    var v = parseInt(m[1], 16);
    return 'rgba(' + (v >> 16) + ',' + ((v >> 8) & 255) + ',' + (v & 255) + ',0)';
  }

  // soft edges hint that the graph continues sideways (scroll with Shift+wheel or arrows)
  function drawOverflowFades(bg, h) {
    var maxX = graphContentW() - S.paneW;
    var w = 18;
    if (S.graphX > 0) fade(graphLeft(), graphLeft() + w);
    if (S.graphX < maxX - 1) fade(graphLeft() + S.paneW, graphLeft() + S.paneW - w);
    function fade(from, to) {
      var g = ctx.createLinearGradient(from, 0, to, 0);
      g.addColorStop(0, bg);
      g.addColorStop(1, transparentOf(bg));
      ctx.fillStyle = g;
      ctx.fillRect(Math.min(from, to), 0, w, h);
    }
  }

  // a thin line with an arrow from each label to its commit dot
  function drawConnectors(first, last) {
    if (!S.refsW) return;
    var x0 = graphLeft();
    ctx.lineWidth = 1.5;
    for (var r = first; r <= last; r++) {
      if (!S.labelWidths.has(D.shas[r])) continue;
      var x1 = X(D.layout.col[r]) - 8, y = Y(r);
      if (x1 <= x0 + 2) continue;
      var color = S.palette[D.layout.color[r] % S.palette.length];
      ctx.strokeStyle = color;
      ctx.fillStyle = color;
      ctx.globalAlpha = 0.75;
      ctx.beginPath();
      ctx.moveTo(x0, y);
      ctx.lineTo(x1 - 4, y);
      ctx.stroke();
      ctx.beginPath();
      ctx.moveTo(x1, y);
      ctx.lineTo(x1 - 5, y - 3.5);
      ctx.lineTo(x1 - 5, y + 3.5);
      ctx.closePath();
      ctx.fill();
      ctx.globalAlpha = 1;
    }
  }

  function drawGutter(first, last, cs) {
    var fg = cs.getPropertyValue('--gutter-fg').trim();
    var monthFg = cs.getPropertyValue('--gutter-month').trim();
    ctx.textBaseline = 'middle';
    var prevKey = -1, prevMonth = -1;
    if (first > 0) {
      var pd = new Date(D.ct[first - 1] * 1000);
      prevKey = pd.getFullYear() * 10000 + pd.getMonth() * 100 + pd.getDate();
      prevMonth = pd.getFullYear() * 100 + pd.getMonth();
    }
    for (var r = first; r <= last; r++) {
      var d = new Date(D.ct[r] * 1000);
      var y = Y(r);
      var key = d.getFullYear() * 10000 + d.getMonth() * 100 + d.getDate();
      var month = d.getFullYear() * 100 + d.getMonth();
      if (month !== prevMonth || r === first) {
        ctx.font = '600 11.5px ' + getComputedStyle(document.body).fontFamily;
        ctx.fillStyle = monthFg;
        ctx.textAlign = 'left';
        var label = MONTHS[d.getMonth()] + (d.getFullYear() !== thisYear ? " '" + String(d.getFullYear()).slice(2) : '');
        ctx.fillText(label, 10, Math.max(y, ROW_H / 2));
      }
      if (key !== prevKey) {
        ctx.font = '11.5px ' + getComputedStyle(document.body).fontFamily;
        ctx.fillStyle = fg;
        ctx.textAlign = 'right';
        ctx.fillText(String(d.getDate()), GUTTER_W - 10, y);
      }
      prevKey = key;
      prevMonth = month;
    }
  }

  // labels follow the Remotes / Tags toggles (in every scope)
  function labelRefs(sha) {
    var refs = S.refsBySha.get(sha);
    if (!refs || (S.opts.remotes && S.opts.tags)) return refs;
    return refs.filter(function (r) {
      return (r.kind !== 'remote' || S.opts.remotes) && (r.kind !== 'tag' || S.opts.tags);
    });
  }

  var ICON = {
    branch: '<svg viewBox="0 0 24 24"><circle cx="6" cy="6" r="2.5"/><circle cx="6" cy="18" r="2.5"/><circle cx="18" cy="8" r="2.5"/><path d="M6 8.5v7M18 10.5c0 4-6 3-11 6"/></svg>',
    cloud: '<svg viewBox="0 0 24 24"><path d="M7 18a4.5 4.5 0 0 1-.6-9A6 6 0 0 1 18 9.5a4 4 0 0 1-.5 8.5z"/></svg>',
    tag: '<svg viewBox="0 0 24 24"><path d="M3 12V4h8l10 10-8 8z"/><circle cx="7.5" cy="8.5" r="1.2"/></svg>',
  };

  // What to show for a commit's refs: a local branch and its remote copies on
  // the same commit (main + origin/main) are one label, marked as synced.
  function labelItems(sha) {
    var refs = labelRefs(sha);
    var head = S.meta && S.meta.head;
    var items = [];
    if (head && head.sha === sha && !head.ref) items.push({ type: 'detached', name: 'HEAD', title: 'Detached HEAD' });
    if (!refs || !refs.length) return items;
    var used = {};
    refs.forEach(function (ref) {
      if (ref.kind !== 'head') return;
      var synced = refs.filter(function (r) {
        return r.kind === 'remote' && r.name.slice(r.name.indexOf('/') + 1) === ref.name;
      });
      synced.forEach(function (r) { used[r.full] = true; });
      var current = head && head.ref === ref.full;
      items.push({
        type: 'head', name: ref.name, current: current, synced: synced.length > 0,
        title: 'Branch ' + ref.name + (current ? ' (checked out)' : '') +
          (synced.length ? '\nSame commit on ' + synced.map(function (r) { return r.name; }).join(', ') : '\nNot on any remote at this commit'),
      });
    });
    refs.forEach(function (ref) {
      if (ref.kind === 'remote' && !used[ref.full]) items.push({ type: 'remote', name: ref.name, title: 'Remote branch ' + ref.name });
    });
    refs.forEach(function (ref) {
      if (ref.kind === 'tag') items.push({ type: 'tag', name: ref.name, title: 'Tag ' + ref.name });
    });
    return items;
  }

  function pillHtml(item, color) {
    var cls = 'pill ' + item.type + (item.current ? ' current' : '');
    var style = item.type === 'head' || item.type === 'remote' ? ' style="--c:' + color + '"' : '';
    var icon = item.type === 'head' ? ICON.branch : item.type === 'remote' ? ICON.cloud : item.type === 'tag' ? ICON.tag : '';
    var sync = item.synced ? '<svg class="sync" viewBox="0 0 24 24" aria-label="in sync with the remote">' +
      '<path d="M7 18a4.5 4.5 0 0 1-.6-9A6 6 0 0 1 18 9.5a4 4 0 0 1-.5 8.5z"/></svg>' : '';
    return '<span class="' + cls + '"' + style + ' title="' + esc(item.title) + '">' + icon +
      '<span>' + esc(item.name) + '</span>' + sync + '</span>';
  }

  function morePill(rest) {
    return '<span class="pill more" title="' + esc(rest.map(function (i) { return i.name; }).join('\n')) + '">+' + rest.length + '</span>';
  }

  // all labels of a commit (tooltip, details panel)
  function refPills(sha, color) {
    return labelItems(sha).map(function (i) { return pillHtml(i, color); }).join('');
  }

  // width estimates for the label column (same font as .pill)
  var measureCtx = document.createElement('canvas').getContext('2d');
  var PILL_MAX = 150, PILL_GAP = 4, MORE_W = 30, LABEL_PAD = 10;
  function itemWidth(item) {
    measureCtx.font = '600 11px ' + getComputedStyle(document.body).fontFamily;
    var text = Math.ceil(measureCtx.measureText(item.name).width);
    var w = 14 + 2 + (item.type === 'detached' ? 0 : 15) + (item.synced ? 15 : 0) + (item.current ? 7 : 0);
    return Math.min(PILL_MAX, w + text);
  }
  function measureLabels() {
    var widths = new Map(), widest = 0;
    S.refsBySha.forEach(function (_, sha) {
      var items = labelItems(sha);
      if (!items.length) return;
      var ws = items.map(itemWidth);
      widths.set(sha, ws);
      var total = ws.reduce(function (a, b) { return a + b; }, 0) + PILL_GAP * (ws.length - 1) + LABEL_PAD + 6;
      if (total > widest) widest = total;
    });
    var head = S.meta && S.meta.head;
    if (head && head.sha && !head.ref && !widths.has(head.sha)) { widths.set(head.sha, [50]); widest = Math.max(widest, 66); }
    S.labelWidths = widths;
    S.labelNatural = widest;
  }
  // as many labels as fit in the column, the rest behind "+N"
  function fittedLabels(sha, color) {
    var items = labelItems(sha);
    var ws = S.labelWidths.get(sha) || items.map(itemWidth);
    var avail = S.refsW - LABEL_PAD - 6;
    var used = 0, n = 0;
    for (; n < items.length; n++) {
      var need = ws[n] + (n ? PILL_GAP : 0);
      var reserve = n < items.length - 1 ? MORE_W + PILL_GAP : 0;
      if (n > 0 && used + need + reserve > avail) break;
      used += need;
    }
    var html = items.slice(0, n).map(function (i) { return pillHtml(i, color); }).join('');
    return n < items.length ? html + morePill(items.slice(n)) : html;
  }

  var labelPool = [];
  var labelKey = [];
  function drawLabels() {
    labelsEl.style.left = GUTTER_W + 'px';
    labelsEl.style.width = S.refsW + 'px';
    labelsEl.hidden = !S.refsW;
    var k = 0;
    if (S.refsW && D.n) {
      var last = lastVisibleRow();
      var styleKey = S.theme + '|' + S.refsW + '|' + S.opts.remotes + S.opts.tags;
      for (var r = S.first; r <= last; r++) {
        var sha = D.shas[r];
        if (!S.labelWidths.has(sha)) continue;
        var el = labelPool[k];
        if (!el) {
          el = document.createElement('div');
          el.className = 'ref-label';
          labelsEl.appendChild(el);
          labelPool.push(el);
        }
        var key = sha + '|' + styleKey + '|' + D.layout.color[r];
        if (labelKey[k] !== key) {
          labelKey[k] = key;
          el.innerHTML = fittedLabels(sha, S.palette[D.layout.color[r] % S.palette.length]);
        }
        el.style.transform = 'translateY(' + (r * ROW_H - S.top) + 'px)';
        if (el.style.display === 'none') el.style.display = '';
        k++;
      }
    }
    for (; k < labelPool.length; k++) {
      if (labelPool[k].style.display === 'none') continue;
      labelPool[k].style.display = 'none';
      labelPool[k].innerHTML = '';
      labelKey[k] = null;
    }
  }

  function drawHeader() {
    var refs = colhead.querySelector('.ch-refs'), graph = colhead.querySelector('.ch-graph');
    var rows = colhead.querySelector('.ch-rows');
    refs.style.left = GUTTER_W + 'px';
    refs.style.width = Math.max(0, S.refsW - 10) + 'px';
    refs.hidden = !S.refsW;
    graph.style.left = graphLeft() + 'px';
    graph.style.width = S.paneW + 'px';
    rows.style.left = (graphLeft() + S.paneW) + 'px';
  }

  function rowHtml(r) {
    var sha = D.shas[r];
    var color = S.palette[D.layout.color[r] % S.palette.length];
    var q = S.query;
    return avatarHtml(D.author[r], D.email[r], '', D.shas[r]) +
      '<span class="subject">' + highlight(D.subj[r], q) + '</span>' +
      '<span class="author">' + highlight(D.author[r], q) + '</span>' +
      '<span class="date" title="' + esc(absTime(D.at[r])) + '">' + esc(relTime(D.at[r])) + '</span>' +
      '<span class="sha">' + esc(sha.slice(0, 7)) + '</span>';
  }

  function drawRows() {
    var left = graphLeft() + S.paneW;
    rowsEl.style.left = left + 'px';
    splitter.style.left = left + 'px';
    var count = D.n ? Math.min(visibleRows() + 1, D.n - S.first) : 0;
    while (count && rowPool.length < visibleRows() + 1) { // made on the first rows to show
      var el = document.createElement('div');
      el.className = 'row';
      el.style.display = 'none';
      rowsEl.appendChild(el);
      rowPool.push(el);
    }
    // Each row always uses the same pooled element (row mod pool size), so a
    // scroll rebuilds only the rows that came into view, not every visible one.
    var size = rowPool.length;
    var styleKey = S.query + '|' + S.theme;
    var last = S.first + count - 1;
    for (var k = 0; k < size; k++) {
      var el2 = rowPool[k];
      var r = S.first + ((k - S.first % size) + size) % size; // the row slot k shows, if any
      if (r > last) { if (el2.style.display !== 'none') el2.style.display = 'none'; continue; }
      if (el2.style.display === 'none') el2.style.display = '';
      el2.style.transform = 'translateY(' + (r * ROW_H - S.top) + 'px)';
      var key = r + '|' + styleKey + '|' + D.shas[r];
      if (rowContentKey[k] !== key) {
        rowContentKey[k] = key;
        el2.innerHTML = rowHtml(r);
      }
      if (el2.dataset.row !== String(r)) el2.dataset.row = r;
      var cls = 'row' + (D.parents[r].length > 1 ? ' merge' : '') + (r === S.selected ? ' selected' : '') +
        (D.matchFlag[r] ? ' match' : '') + (r === S.hoverRow ? ' hover' : '');
      if (el2.className !== cls) el2.className = cls;
    }
  }

  // ------------------------------------------------------------ selection
  function ensureVisible(r, center) {
    var y = r * ROW_H;
    if (center) { setTopPx(y - S.vh / 2 + ROW_H / 2); }
    else if (y < S.top) setTopPx(y);
    else if (y + ROW_H > S.top + S.vh) setTopPx(y + ROW_H - S.vh);
    S.revealRow = r; // horizontal reveal happens in render, once the pane width is known
  }

  // keep a commit's dot horizontally inside the graph pane
  function revealDot(r) {
    if (r < 0 || r >= D.n) return;
    var x = GRAPH_PAD + D.layout.col[r] * LANE_W;
    if (x - S.graphX < GRAPH_PAD) S.graphX = Math.max(0, x - GRAPH_PAD * 2);
    else if (x - S.graphX > S.paneW - GRAPH_PAD) S.graphX = x - S.paneW + GRAPH_PAD * 2;
    computePane(); // clamps graphX
  }

  function select(r, opts) {
    opts = opts || {};
    if (r < 0 || r >= D.n) return;
    S.pendingSelSha = null; // the user's choice wins over a selection restored by a refresh
    S.selected = r;
    announce(r);
    ensureVisible(r, opts.center);
    if (opts.open || !details.hidden) showDetails(r);
    schedule();
  }

  // screen readers: say which commit the keyboard selection landed on
  var liveEl = $('live');
  var announceTimer = 0;
  function announce(r) {
    clearTimeout(announceTimer);
    announceTimer = setTimeout(function () {
      if (r >= D.n) return;
      var refs = labelRefs(D.shas[r]);
      liveEl.textContent = D.subj[r] + ', by ' + D.author[r] + ', ' + relTime(D.at[r]) +
        (refs && refs.length ? ', ' + refs.map(function (x) { return x.name; }).join(', ') : '') +
        '. Commit ' + D.shas[r].slice(0, 7) + ', ' + (r + 1) + ' of ' + D.n + '.';
    }, 250);
  }

  function selectSha(sha, center) {
    var r = D.layout.index.get(sha);
    if (r === undefined) { toast('Commit ' + sha.slice(0, 8) + ' is not loaded in this view'); return; }
    select(r, { center: center !== false });
  }

  function childrenOf(r) {
    var sha = D.shas[r], out = [];
    for (var i = r - 1; i >= 0; i--) {
      var ps = D.parents[i];
      for (var k = 0; k < ps.length; k++) if (ps[k] === sha) { out.push(i); break; }
    }
    return out;
  }

  // -------------------------------------------------------------- details
  function getDetails(sha) {
    var cached = S.detailCache.get(sha);
    if (cached) return cached;
    var p = fetchJSON('api/commit?sha=' + sha);
    S.detailCache.set(sha, p);
    p.catch(function () { S.detailCache.delete(sha); });
    if (S.detailCache.size > 400) S.detailCache.delete(S.detailCache.keys().next().value);
    return p;
  }

  var filesCache = new Map();
  function getFiles(sha) {
    var cached = filesCache.get(sha);
    if (cached) return cached;
    var p = fetchJSON('api/files?sha=' + sha);
    filesCache.set(sha, p);
    p.catch(function () { filesCache.delete(sha); });
    if (filesCache.size > 200) filesCache.delete(filesCache.keys().next().value);
    return p;
  }

  // sha: only for the author (GitHub resolves a commit's author, not its committer)
  function personHtml(name, email, t, sha) {
    return '<div class="person">' + avatarHtml(name, email, '', sha) + '<div><div>' + esc(name) +
      '</div><small>' + esc(email) + '</small><small>' + esc(absTime(t)) + ' · ' + esc(relTime(t)) + '</small></div></div>';
  }

  function shaLinks(list) {
    if (!list.length) return '<span class="muted">none</span>';
    return list.map(function (s) {
      return '<button type="button" class="linkish" data-goto="' + esc(s) + '">' + esc(s.slice(0, 10)) + '</button>';
    }).join(' ');
  }

  function showDetails(r) {
    var sha = D.shas[r];
    details.hidden = false;
    details.dataset.sha = sha;
    var color = S.palette[D.layout.color[r] % S.palette.length];
    detailsBody.innerHTML =
      '<h2>' + esc(D.subj[r]) + '</h2>' +
      '<div class="refs-line">' + refPills(sha, color) + '</div>' +
      '<pre class="message muted">Loading…</pre>' +
      '<dl class="meta">' +
      '<dt>Commit</dt><dd><div class="shabox">' + esc(sha) + ' <button type="button" class="copy" data-copy="' + esc(sha) + '">Copy</button></div></dd>' +
      '<dt>Author</dt><dd>' + personHtml(D.author[r], D.email[r], D.at[r], D.shas[r]) + '</dd>' +
      '<dt class="committer-row" hidden>Committer</dt><dd class="committer-row" hidden></dd>' +
      '<dt>Parents</dt><dd>' + shaLinks(D.parents[r]) + '</dd>' +
      '<dt>Children</dt><dd class="children"><span class="muted">…</span></dd>' +
      '</dl>' +
      '<div class="files-head"><span>Changed files</span><span class="files-sum"></span></div>' +
      '<ul class="files"><li class="muted">Loading…</li></ul>';
    // Holding j/ArrowDown must not fire a git request per row: wait until the
    // selection settles (cached commits show at once).
    clearTimeout(detailsTimer);
    var fast = S.detailCache.has(sha) && filesCache.has(sha);
    detailsTimer = setTimeout(function () { if (details.dataset.sha === sha) loadDetails(r, sha); }, fast ? 0 : 140);
  }

  var detailsTimer = 0;
  // refs and children depend on the loaded history: update them in place
  // (keeps the panel's scroll position) after a refresh
  function refreshDetailsMeta(r) {
    var sha = D.shas[r];
    if (details.hidden || details.dataset.sha !== sha) return;
    var color = S.palette[D.layout.color[r] % S.palette.length];
    var refsLine = detailsBody.querySelector('.refs-line');
    if (refsLine) refsLine.innerHTML = refPills(sha, color);
    var kids = detailsBody.querySelector('.children');
    if (kids) kids.innerHTML = shaLinks(childrenOf(r).map(function (i) { return D.shas[i]; }));
  }

  function loadDetails(r, sha) {
    var row = D.layout.index.get(sha); // the dataset may have been swapped during the debounce
    if (row !== undefined) refreshDetailsMeta(row);
    getDetails(sha).then(function (d) {
      if (details.dataset.sha !== sha) return;
      var lines = d.message.split('\n');
      var body = lines.slice(1).join('\n').replace(/^\n+/, '');
      var msgEl = detailsBody.querySelector('.message');
      msgEl.classList.toggle('muted', false);
      msgEl.textContent = body;
      msgEl.hidden = !body;
      detailsBody.querySelector('h2').textContent = lines[0];
      if (d.committer !== d.author || d.commitTime !== d.authorTime || d.committerEmail !== d.email) {
        detailsBody.querySelectorAll('.committer-row').forEach(function (el) { el.hidden = false; });
        detailsBody.querySelector('dd.committer-row').innerHTML = personHtml(d.committer, d.committerEmail, d.commitTime);
      }
    }).catch(function (err) {
      if (details.dataset.sha !== sha) return;
      detailsBody.querySelector('.message').textContent = 'Could not load message: ' + err.message;
    });
    getFiles(sha).then(function (res) {
      if (details.dataset.sha !== sha) return;
      renderFiles(res, res.merge);
    }).catch(function (err) {
      if (details.dataset.sha !== sha) return;
      detailsBody.querySelector('.files').innerHTML = '<li class="muted">' + esc(err.message) + '</li>';
    });
  }

  function renderFiles(res, isMerge) {
    var adds = 0, dels = 0;
    var html = res.files.map(function (f) {
      var a = f.added, d = f.deleted;
      adds += a || 0; dels += d || 0;
      var tot = (a || 0) + (d || 0);
      var blocks = 5, na = tot ? Math.round(blocks * (a || 0) / tot) : 0, nd = tot ? Math.min(blocks - na, Math.round(blocks * (d || 0) / tot)) : 0;
      var bar = '';
      for (var i = 0; i < blocks; i++) bar += '<i class="' + (i < na ? 'a' : i < na + nd ? 'd' : '') + '"></i>';
      var num = f.status ? '<span class="muted">' + esc({ A: 'added', D: 'deleted', M: 'modified', T: 'type changed' }[f.status[0]] || f.status) + '</span>'
        : a === null ? '<span class="muted">binary</span>' : '<span class="a">+' + a + '</span><span class="d">−' + d + '</span>';
      var path = f.from ? f.from + ' → ' + f.path : f.path;
      return '<li title="' + esc(path) + '"><span class="path"><bdi>' + esc(path) + '</bdi></span><span class="num">' + num + '</span><span class="bar">' + bar + '</span></li>';
    }).join('');
    if (!res.files.length) html = '<li class="muted">No changes' + (isMerge ? ' against the first parent' : '') + '</li>';
    if (res.truncated) html += '<li class="muted">… and ' + (res.total - res.files.length) + ' more files</li>';
    if (res.limited) html += '<li class="muted">Line counts unavailable: the file contents are not in this (partial) clone, and gitgraph never downloads them.</li>';
    detailsBody.querySelector('.files').innerHTML = html;
    detailsBody.querySelector('.files-sum').innerHTML = res.total + (res.total === 1 ? ' file' : ' files') +
      ' · <span style="color:var(--add)">+' + adds + '</span> <span style="color:var(--del)">−' + dels + '</span>' +
      (isMerge ? ' <span class="muted">(vs first parent)</span>' : '');
  }

  function closeDetails() {
    details.hidden = true;
    details.dataset.sha = '';
    schedule();
  }

  detailsBody.addEventListener('click', function (e) {
    var t = e.target.closest('[data-goto],[data-copy]');
    if (!t) return;
    if (t.dataset.goto) selectSha(t.dataset.goto);
    else copyText(t.dataset.copy);
  });
  $('details-close').addEventListener('click', closeDetails);

  // -------------------------------------------------------------- tooltip
  var tipRow = -1;
  var tipTimer = 0;

  function showTooltip(r, anchorX, anchorY) {
    if (tipRow === r && !tooltip.hidden) return;
    tipRow = r;
    var sha = D.shas[r];
    var color = S.palette[D.layout.color[r] % S.palette.length];
    var pills = refPills(sha, color);
    tooltip.innerHTML =
      '<div class="tt-head">' + avatarHtml(D.author[r], D.email[r], '', D.shas[r]) +
      '<div><div class="tt-name">' + esc(D.author[r]) + '</div>' +
      '<div class="tt-sub">' + esc(absTime(D.at[r])) + '</div></div></div>' +
      '<div class="tt-sub">' + esc(sha) + '</div>' +
      (pills ? '<div class="tt-refs">' + pills + '</div>' : '') +
      '<div class="tt-msg"><span class="first">' + esc(D.subj[r]) + '</span><span class="rest"></span></div>' +
      '<div class="tt-more" hidden>Message continues — click the commit to read all of it</div>';
    tooltip.hidden = false;
    placeTooltip(anchorX, anchorY);
    getDetails(sha).then(function (d) {
      if (tipRow !== r || tooltip.hidden) return;
      var lines = d.message.split('\n');
      tooltip.querySelector('.first').textContent = lines[0];
      var rest = lines.slice(1).join('\n').replace(/^\n+/, '');
      tooltip.querySelector('.rest').textContent = rest ? '\n\n' + rest : '';
      var msg = tooltip.querySelector('.tt-msg');
      var clipped = msg.scrollHeight > msg.clientHeight + 2;
      msg.classList.toggle('clipped', clipped);
      tooltip.querySelector('.tt-more').hidden = !clipped;
      placeTooltip(anchorX, anchorY);
    }).catch(function () { /* keep the subject */ });
  }

  function placeTooltip(ax, ay) {
    var tw = tooltip.offsetWidth, th = tooltip.offsetHeight;
    var x = ax + 18, y = ay + 14;
    if (x + tw > window.innerWidth - 8) x = Math.max(8, ax - tw - 18);
    if (y + th > window.innerHeight - 8) y = Math.max(8, ay - th - 14);
    tooltip.style.left = x + 'px';
    tooltip.style.top = y + 'px';
  }

  function hideTooltip() {
    clearTimeout(tipTimer);
    tipRow = -1;
    tooltip.hidden = true;
  }

  // ---------------------------------------------------------------- input
  function rowAt(clientY) {
    var rect = bodyEl.getBoundingClientRect();
    var r = Math.floor((clientY - rect.top + S.top) / ROW_H);
    return r >= 0 && r < D.n ? r : -1;
  }

  function dotAt(clientX, clientY) {
    var rect = bodyEl.getBoundingClientRect();
    var x = clientX - rect.left, y = clientY - rect.top;
    if (x < graphLeft() || x > graphLeft() + S.paneW) return -1;
    var r = rowAt(clientY);
    if (r < 0) return -1;
    var dx = x - X(D.layout.col[r]), dy = y - Y(r);
    return dx * dx + dy * dy <= 100 ? r : -1;
  }

  stage.addEventListener('mousemove', function (e) {
    if (dragging) return;
    var r = rowAt(e.clientY);
    var dot = dotAt(e.clientX, e.clientY);
    if (r !== S.hoverRow || dot !== S.hoverDot) {
      S.hoverRow = r;
      S.hoverDot = dot;
      schedule();
    }
    canvas.style.cursor = dot >= 0 ? 'pointer' : '';
    if (dot >= 0) {
      clearTimeout(tipTimer);
      var rect = bodyEl.getBoundingClientRect();
      showTooltip(dot, rect.left + X(D.layout.col[dot]), rect.top + Y(dot));
      return;
    }
    var over = e.target.closest && e.target.closest('.subject,.avatar,.refs');
    if (over && r >= 0) {
      if (tipRow !== r) {
        hideTooltip();
        var cx = e.clientX, cy = e.clientY;
        tipTimer = setTimeout(function () { showTooltip(r, cx, cy); }, 450);
      }
    } else {
      hideTooltip();
    }
  });
  stage.addEventListener('mouseleave', function () {
    S.hoverRow = -1; S.hoverDot = -1; hideTooltip(); schedule();
  });
  stage.addEventListener('click', function (e) {
    if (e.target === splitter) return;
    var r = dotAt(e.clientX, e.clientY);
    if (r < 0) r = rowAt(e.clientY);
    if (r < 0) return;
    hideTooltip();
    if (e.target.closest && e.target.closest('.sha')) { copyText(D.shas[r]); return; }
    select(r, { open: true });
    viewport.focus({ preventScroll: true });
  });

  viewport.addEventListener('scroll', function () {
    hideTooltip();
    schedule();
  }, { passive: true });

  viewport.addEventListener('wheel', function (e) {
    var unit = e.deltaMode === 1 ? ROW_H : (e.deltaMode === 2 ? S.vh : 1);
    var dx = e.deltaX * unit, dy = e.deltaY * unit;
    if (e.shiftKey && !dx) { dx = dy; dy = 0; }
    var horizontal = Math.abs(dx) > Math.abs(dy);
    if (horizontal) {
      var maxX = Math.max(0, graphContentW() - S.paneW);
      if (maxX > 0) {
        e.preventDefault();
        S.graphX = Math.max(0, Math.min(maxX, S.graphX + dx));
        schedule();
      }
      return;
    }
    var scale = scrollScale();
    if (scale > 1) { // huge history: scroll by real pixels, not scaled ones
      e.preventDefault();
      setTopPx(S.top + dy);
    }
  }, { passive: false });

  // splitter
  var dragging = false;
  splitter.addEventListener('pointerdown', function (e) {
    dragging = true;
    splitter.classList.add('dragging');
    splitter.setPointerCapture(e.pointerId);
    e.preventDefault();
  });
  splitter.addEventListener('pointermove', function (e) {
    if (!dragging) return;
    var rect = bodyEl.getBoundingClientRect();
    S.userGraphW = Math.max(40, Math.round(e.clientX - rect.left - graphLeft()));
    schedule();
  });
  function endDrag() {
    if (!dragging) return;
    dragging = false;
    splitter.classList.remove('dragging');
    storageSet('gitgraph.graphW', String(S.userGraphW));
  }
  splitter.addEventListener('pointerup', endDrag);
  splitter.addEventListener('pointercancel', endDrag);
  splitter.addEventListener('dblclick', function () {
    S.userGraphW = null;
    try { localStorage.removeItem('gitgraph.graphW'); } catch (e) { /* ignore */ }
    schedule();
  });

  window.addEventListener('resize', schedule);

  // keyboard
  document.addEventListener('keydown', function (e) {
    if (e.defaultPrevented) return; // handled where it happened (the branch picker)
    var tag = (e.target && e.target.tagName) || '';
    var typing = tag === 'INPUT' || tag === 'SELECT' || tag === 'TEXTAREA';
    if ((e.metaKey || e.ctrlKey) && (e.key === 'f' || e.key === 'F')) {
      e.preventDefault(); searchInput.focus(); searchInput.select(); return;
    }
    if (!scopePop.hidden) { // the branch picker is open: it has its own keys
      if (picker.contains(e.target)) return;
      closePicker(false); // the focus went elsewhere without closing it
      if (e.key === 'Escape') { e.preventDefault(); return; }
    }
    if (!overlay.hidden) {
      if (e.key === 'Escape' || e.key === '?') { closeHelp(); e.preventDefault(); }
      else if (e.key === 'Tab') e.preventDefault(); // keep focus inside the dialog
      return;
    }
    // let focused buttons and links handle their own activation keys
    if ((tag === 'BUTTON' || tag === 'A') && (e.key === 'Enter' || e.key === ' ')) return;
    if (typing) {
      if (e.target === searchInput) {
        if (e.key === 'Enter') { e.preventDefault(); runSearchNow(); stepMatch(e.shiftKey ? -1 : 1); }
        else if (e.key === 'Escape') { searchInput.value = ''; runSearchNow(); viewport.focus(); }
      }
      return;
    }
    if (e.metaKey || e.ctrlKey || e.altKey) return;
    var page = Math.max(1, Math.floor(S.vh / ROW_H) - 1);
    var none = S.selected < 0 || S.selected >= D.n;
    var cur = none ? S.first : S.selected;
    switch (e.key) {
      case 'ArrowDown': case 'j': select(none ? cur : Math.min(D.n - 1, cur + 1)); break;
      case 'ArrowUp': case 'k': select(none ? cur : Math.max(0, cur - 1)); break;
      case 'PageDown': case ' ': select(Math.min(D.n - 1, cur + page)); break;
      case 'PageUp': select(Math.max(0, cur - page)); break;
      case 'Home': case 'g': select(0); break;
      case 'End': case 'G': select(D.n - 1); break;
      case 'ArrowLeft': S.graphX = Math.max(0, S.graphX - LANE_W * 3); schedule(); break;
      case 'ArrowRight': S.graphX = Math.min(Math.max(0, graphContentW() - S.paneW), S.graphX + LANE_W * 3); schedule(); break;
      case 'Enter': if (S.selected >= 0) { if (details.hidden) showDetails(S.selected); else closeDetails(); } break;
      case 'Escape':
        if (!details.hidden) closeDetails();
        else if (S.query) { searchInput.value = ''; runSearchNow(); }
        else { S.selected = -1; S.pendingSelSha = null; schedule(); }
        break;
      case 'p': if (S.selected >= 0 && D.parents[S.selected].length) selectSha(D.parents[S.selected][0]); break;
      case 'c': if (S.selected >= 0) { var kids = childrenOf(S.selected); if (kids.length) select(kids[0], { center: true }); } break;
      case 'h': if (D.headRow >= 0) select(D.headRow, { center: true }); break;
      case 'y': if (S.selected >= 0) copyText(D.shas[S.selected]); break;
      case '/': searchInput.focus(); searchInput.select(); break;
      case 'r': reloadAll(true); break;
      case 'n': stepMatch(1); break;
      case 'N': stepMatch(-1); break;
      case '?': openHelp(); break;
      case 'b': openPicker(); break;
      default: return;
    }
    e.preventDefault();
  });
  function openHelp() {
    overlay.hidden = false;
    overlay.querySelector('.help-card').focus();
  }
  function closeHelp() {
    overlay.hidden = true;
    viewport.focus({ preventScroll: true });
  }
  $('help').addEventListener('click', openHelp);
  overlay.addEventListener('click', function (e) { if (e.target === overlay) closeHelp(); });

  // --------------------------------------------------------------- search
  var searchTimer = 0;
  function testMatch(d, r) {
    var q = S.query;
    var hay = d.hay[r];
    if (hay === undefined) hay = d.hay[r] = (d.subj[r] + '\n' + d.author[r] + '\n' + d.email[r]).toLowerCase();
    var hit = hay.indexOf(q) !== -1 || (q.length >= 4 && d.shas[r].indexOf(q) === 0);
    if (!hit) {
      var refs = labelRefs(d.shas[r]);
      if (refs) for (var i = 0; i < refs.length; i++) if (refs[i].name.toLowerCase().indexOf(q) !== -1) { hit = true; break; }
    }
    if (hit) {
      if (r >= d.matchFlag.length) {
        var next = new Uint8Array(Math.max(r + 1, d.matchFlag.length * 2));
        next.set(d.matchFlag);
        d.matchFlag = next;
      }
      d.matchFlag[r] = 1;
      d.matches.push(r);
    }
  }
  function recomputeMatches() {
    D.matches = [];
    D.matchFlag = new Uint8Array(Math.max(1024, D.n));
    D.matchQuery = S.query;
    S.matchPos = -1;
    if (S.query) for (var r = 0; r < D.n; r++) testMatch(D, r);
    updateSearchCount();
    invalidateRows();
    schedule();
  }
  function runSearchNow() {
    clearTimeout(searchTimer);
    var q = searchInput.value.trim().toLowerCase();
    if (q === S.query) return;
    S.query = q;
    recomputeMatches();
  }
  function updateSearchCount() {
    if (!S.query) { searchCount.textContent = ''; searchCount.title = ''; return; }
    var total = D.matches.length;
    var partial = S.paused || (S.loading && !D.done);
    searchCount.textContent = (total ? ((S.matchPos >= 0 ? S.matchPos + 1 : 0) + '/' + total.toLocaleString()) : 'no matches') +
      (S.paused ? ' so far' : '');
    searchCount.title = partial ? 'Only the history loaded so far is searched. Press Enter at the last match to load and search the rest.' : '';
  }

  // search the whole history: stop pausing the stream (huge repositories)
  function loadEverything() {
    if (S.loadAll || !S.paused) return false;
    S.loadAll = true;
    toast('Loading the rest of the history to search it…', 2500);
    resumeIfNeeded();
    return true;
  }
  function stepMatch(dir) {
    var cur = S.selected;
    var m = D.matches, pos = -1;
    if (dir > 0 && S.paused && (!m.length || m[m.length - 1] <= cur)) { loadEverything(); return; }
    if (!m.length) return;
    if (dir > 0) {
      for (var i = 0; i < m.length; i++) if (m[i] > cur) { pos = i; break; }
      if (pos < 0) pos = 0;
    } else {
      for (var j = m.length - 1; j >= 0; j--) if (m[j] < cur) { pos = j; break; }
      if (pos < 0) pos = m.length - 1;
    }
    S.matchPos = pos;
    select(m[pos], { center: true });
    updateSearchCount();
  }
  searchInput.addEventListener('input', function () {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(runSearchNow, D.n > 50000 ? 220 : 120);
  });
  $('search-next').addEventListener('click', function () { runSearchNow(); stepMatch(1); });
  $('search-prev').addEventListener('click', function () { runSearchNow(); stepMatch(-1); });

  // ------------------------------------------------------------ controls
  function syncControls() {
    measureLabels(); // labels depend on the refs and the Remotes/Tags toggles
    document.querySelectorAll('.segmented button').forEach(function (b) {
      b.setAttribute('aria-pressed', String(b.dataset.order === S.opts.order));
    });
    var all = S.opts.scope === 'all';
    var rem = $('toggle-remotes'), tags = $('toggle-tags');
    rem.setAttribute('aria-pressed', String(S.opts.remotes));
    tags.setAttribute('aria-pressed', String(S.opts.tags));
    // outside "all branches" they only filter the labels
    rem.title = all ? 'Show remote-tracking branches' : 'Show remote branch labels';
    tags.title = all ? 'Show tags' : 'Show tag labels';
    scopeLabel.textContent = scopeTitle(S.opts.scope);
    scopeBtn.title = 'Which refs to draw: ' + scopeTitle(S.opts.scope) + ' (b)';
  }

  // ------------------------------------------------------ branch picker
  // A searchable list of what to draw: all / local / current, then every
  // branch, remote branch and tag, with quick buttons for the usual main lines.
  var QUICK_NAMES = ['main', 'master', 'development', 'dev'];
  var PICK_CAP = 250; // entries shown per group (thousands of tags would slow typing down)
  var pick = { groups: [], quick: [], items: [], active: -1 };

  function headName() {
    return S.meta && S.meta.head.ref ? S.meta.head.ref.replace(/^refs\/heads\//, '') : 'detached HEAD';
  }
  function scopeTitle(scope) {
    if (scope === 'all') return 'All branches' + (S.meta && S.meta.refs.length ? ' & tags' : '');
    if (scope === 'local') return 'Local branches';
    if (scope === 'head') return 'Current branch (' + headName() + ')';
    var full = scope.slice(4);
    var refs = S.meta ? S.meta.refs : [];
    for (var i = 0; i < refs.length; i++) if (refs[i].full === full) return refs[i].name;
    return full.replace(/^refs\/(heads|remotes|tags)\//, '');
  }

  // After every api/meta: the ref lists, the quick buttons, and a scope whose ref is gone.
  function fillScope() {
    var refs = S.meta.refs;
    var groups = { head: [], remote: [], tag: [] };
    refs.forEach(function (r) {
      groups[r.kind].push({ value: 'ref:' + r.full, name: r.name, kind: r.kind, low: r.name.toLowerCase() });
    });
    groups.tag.reverse();
    pick.groups = [['head', 'Branches'], ['remote', 'Remote branches'], ['tag', 'Tags']].map(function (g) {
      return { title: g[1], items: groups[g[0]] };
    });
    // main, master, development, dev: the local branch, else a remote copy (origin first)
    pick.quick = [];
    QUICK_NAMES.forEach(function (name) {
      var local = null, remote = null;
      groups.head.forEach(function (r) { if (r.name === name) local = r; });
      groups.remote.forEach(function (r) {
        if (r.name.slice(r.name.indexOf('/') + 1) !== name) return;
        if (!remote || (r.name.indexOf('origin/') === 0 && remote.name.indexOf('origin/') !== 0)) remote = r;
      });
      if (local || remote) pick.quick.push(local || remote);
    });
    if (S.opts.scope.indexOf('ref:') === 0 && !refs.some(function (r) { return 'ref:' + r.full === S.opts.scope; })) {
      S.opts.scope = 'all';
    }
    if (!scopePop.hidden) { // a live refresh: keep the item the user is on, and the scroll position
      var onValue = pick.items[pick.active], top = scopeList.scrollTop;
      renderPicker();
      scopeList.scrollTop = top;
      if (pick.items.indexOf(onValue) >= 0) setActive(pick.items.indexOf(onValue), 'stay');
    }
  }

  var PICK_ICON = { head: ICON.branch, remote: ICON.cloud, tag: ICON.tag };
  function renderPicker() {
    var q = scopeFind.value.trim().toLowerCase();
    var cur = S.opts.scope;
    var html = '';
    pick.items = [];
    function item(value, label, kind) {
      var i = pick.items.length;
      pick.items.push(value);
      return '<div class="pick-item" role="option" id="pick-' + i + '" data-i="' + i + '" aria-selected="' + (value === cur) + '">' +
        (kind ? '<span class="pick-icon">' + PICK_ICON[kind] + '</span>' : '') +
        '<span class="pick-name">' + highlight(label, q) + '</span>' +
        (value === cur ? '<span class="pick-check" aria-hidden="true">✓</span>' : '') + '</div>';
    }
    [['all', scopeTitle('all')], ['local', scopeTitle('local')], ['head', scopeTitle('head')]].forEach(function (o) {
      if (!q || o[1].toLowerCase().indexOf(q) !== -1) html += item(o[0], o[1], '');
    });
    pick.groups.forEach(function (g) {
      var found = q ? g.items.filter(function (r) { return r.low.indexOf(q) !== -1; }) : g.items;
      if (!found.length) return;
      html += '<div class="pick-group" role="presentation"><span>' + esc(g.title) + '</span>' +
        (q ? '<span>' + found.length.toLocaleString() + ' of ' + g.items.length.toLocaleString() + '</span>' : '') + '</div>';
      for (var k = 0; k < found.length && k < PICK_CAP; k++) html += item(found[k].value, found[k].name, found[k].kind);
      if (found.length > PICK_CAP) {
        html += '<div class="pick-more">' + (found.length - PICK_CAP).toLocaleString() + ' more: type to narrow the list</div>';
      }
    });
    if (!pick.items.length) html = '<div class="pick-more">No branch or tag matches “' + esc(q) + '”</div>';
    scopeList.innerHTML = html;
    scopeQuick.hidden = !!q || !pick.quick.length;
    scopeQuick.innerHTML = scopeQuick.hidden ? '' : '<span class="pick-quick-label">Show in graph</span>' +
      pick.quick.map(function (r) {
        return '<button type="button" class="pick-pill ' + r.kind + '" data-value="' + esc(r.value) + '" aria-pressed="' +
          (r.value === cur) + '" title="Draw only ' + esc(r.name) + ' and its history">' + PICK_ICON[r.kind] +
          '<span>' + esc(r.name) + '</span></button>';
      }).join('');
    var sel = pick.items.indexOf(cur);
    setActive(q || sel < 0 ? 0 : sel, q ? '' : 'center');
  }
  // scroll: 'center' (on open), 'stay' (hover, refresh: the entry under the pointer must
  // not move away) or '' (keys: scroll just enough to show it)
  function setActive(i, scroll) {
    var prev = scopeList.querySelector('.pick-item.active');
    if (prev) prev.classList.remove('active');
    pick.active = pick.items.length ? Math.max(0, Math.min(pick.items.length - 1, i)) : -1;
    var el = pick.active >= 0 ? $('pick-' + pick.active) : null;
    if (!el) { scopeFind.removeAttribute('aria-activedescendant'); return; }
    el.classList.add('active');
    scopeFind.setAttribute('aria-activedescendant', el.id);
    var top = el.offsetTop, bottom = top + el.offsetHeight;
    if (scroll === 'stay') return;
    if (scroll === 'center') scopeList.scrollTop = top - scopeList.clientHeight / 2;
    else if (top < scopeList.scrollTop + 28) scopeList.scrollTop = top - 28; // keep a group title in view
    else if (bottom > scopeList.scrollTop + scopeList.clientHeight) scopeList.scrollTop = bottom - scopeList.clientHeight;
  }
  function openPicker() {
    if (!S.meta || !scopePop.hidden) return;
    hideTooltip();
    scopeFind.value = '';
    scopePop.hidden = false;
    scopeBtn.setAttribute('aria-expanded', 'true');
    scopeFind.setAttribute('aria-expanded', 'true');
    // stay inside the window (the button can be far right in a narrow window)
    scopePop.style.left = '0px';
    var box = scopePop.getBoundingClientRect();
    var over = box.right - (window.innerWidth - 8);
    if (over > 0) scopePop.style.left = -Math.min(over, Math.max(0, box.left - 8)) + 'px';
    renderPicker();
    scopeFind.focus();
  }
  function closePicker(focusBack) {
    if (scopePop.hidden) return;
    scopePop.hidden = true;
    scopeBtn.setAttribute('aria-expanded', 'false');
    scopeFind.setAttribute('aria-expanded', 'false');
    scopeList.innerHTML = ''; // thousands of entries: built again on the next open
    scopeQuick.innerHTML = '';
    if (focusBack) scopeBtn.focus();
  }
  function choose(value) {
    closePicker(false);
    if (value && value !== S.opts.scope) {
      S.opts.scope = value;
      syncControls();
      load(false);
    }
    viewport.focus({ preventScroll: true });
  }
  scopeBtn.addEventListener('click', function () { if (scopePop.hidden) openPicker(); else closePicker(true); });
  scopeBtn.addEventListener('keydown', function (e) {
    if (e.key === 'ArrowDown') { e.preventDefault(); openPicker(); }
    else if (e.key === 'Escape' && !scopePop.hidden) { e.preventDefault(); closePicker(true); }
  });
  scopeFind.addEventListener('input', renderPicker);
  scopeFind.addEventListener('keydown', function (e) {
    var page = Math.max(1, Math.floor(scopeList.clientHeight / 30) - 1);
    switch (e.key) {
      case 'ArrowDown': setActive(pick.active + 1); break;
      case 'ArrowUp': setActive(pick.active - 1); break;
      case 'PageDown': setActive(pick.active + page); break;
      case 'PageUp': setActive(pick.active - page); break;
      case 'Enter': if (pick.active >= 0) choose(pick.items[pick.active]); break;
      case 'Escape':
        if (scopeFind.value) { scopeFind.value = ''; renderPicker(); } else closePicker(true);
        break;
      default: return;
    }
    e.preventDefault();
  });
  scopePop.addEventListener('mousedown', function (e) { // keep the focus in the search box
    if (e.target !== scopeFind) e.preventDefault();
  });
  // Escape anywhere in the popup (a quick button reached with Tab, say) closes it
  scopePop.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' && e.target !== scopeFind) { e.preventDefault(); closePicker(true); }
  });
  scopeList.addEventListener('click', function (e) {
    var it = e.target.closest('.pick-item');
    if (it) choose(pick.items[+it.dataset.i]);
  });
  scopeList.addEventListener('mousemove', function (e) {
    var it = e.target.closest('.pick-item');
    if (it && +it.dataset.i !== pick.active) setActive(+it.dataset.i, 'stay');
  });
  scopeQuick.addEventListener('click', function (e) {
    var b = e.target.closest('.pick-pill');
    if (b) choose(b.dataset.value);
  });
  // close when a click or the focus goes elsewhere
  document.addEventListener('mousedown', function (e) {
    if (!scopePop.hidden && !picker.contains(e.target)) closePicker(false);
  });
  picker.addEventListener('focusout', function (e) {
    if (!scopePop.hidden && e.relatedTarget && !picker.contains(e.relatedTarget)) closePicker(false);
  });

  document.querySelectorAll('.segmented button').forEach(function (b) {
    b.addEventListener('click', function () {
      if (S.opts.order === b.dataset.order) return;
      S.opts.order = b.dataset.order;
      syncControls();
      load(true);
    });
  });
  $('toggle-remotes').addEventListener('click', function () { S.opts.remotes = !S.opts.remotes; syncControls(); load(true); });
  $('toggle-tags').addEventListener('click', function () { S.opts.tags = !S.opts.tags; syncControls(); load(true); });

  function applyMeta(meta) {
    S.meta = meta;
    var map = new Map();
    var order = { head: 0, remote: 1, tag: 2 };
    meta.refs.slice().sort(function (a, b) {
      var ca = a.full === meta.head.ref ? -1 : order[a.kind];
      var cb = b.full === meta.head.ref ? -1 : order[b.kind];
      return ca - cb || (a.name < b.name ? -1 : a.name > b.name ? 1 : 0);
    }).forEach(function (r) {
      var list = map.get(r.sha);
      if (list) list.push(r); else map.set(r.sha, [r]);
    });
    S.refsBySha = map;
    $('repo-name').textContent = meta.repo;
    $('repo-name').title = meta.path;
    var head = meta.head.ref ? meta.head.ref.replace(/^refs\/heads\//, '') : (meta.head.sha ? 'detached @ ' + meta.head.sha.slice(0, 7) : 'no commits');
    $('repo-head').textContent = '⎇ ' + head;
    document.title = meta.repo + ' · gitgraph';
    fillScope();
    syncControls();
  }

  var metaGen = 0;
  // resolves to 'applied', 'stale' (a newer reload took over) or 'failed'
  function reloadAll(keep) {
    var my = ++metaGen;
    return fetchJSON('api/meta').then(function (meta) {
      if (my !== metaGen) return 'stale';
      applyMeta(meta);
      load(keep, true);
      return 'applied';
    }).catch(function (err) {
      if (my !== metaGen) return 'stale';
      if (D.n) toast('Could not refresh: ' + err.message, 6000);
      else { D.error = err.message; updateEmpty(); }
      loadingEl.hidden = true;
      return 'failed';
    });
  }

  // -------------------------------------------------------- live updates
  var PAGE_ID = Math.random().toString(36).slice(2, 12) + Date.now().toString(36);
  var lostTimer = 0;
  var lostShown = false;
  function connectEvents() {
    if (!window.EventSource) return;
    var es = new EventSource('api/events?page=' + PAGE_ID);
    // baseline: the refs the page was built from; 'hello' on (re)connect only
    // matters if something changed in between
    var lastSig = S.meta && S.meta.signature || null;
    var retryTimer = 0;
    function changed(ev) {
      var sig = ev.data;
      if (lastSig === null) { lastSig = sig; return; }
      if (sig === lastSig) return;
      clearTimeout(retryTimer);
      reloadAll(true).then(function (result) {
        if (result === 'applied') {
          lastSig = sig; // only now: a failed refresh is retried below
          toast('Repository changed — graph updated');
        } else if (result === 'failed') {
          retryTimer = setTimeout(function () { changed({ data: sig }); }, 3000);
        }
      });
    }
    es.addEventListener('hello', changed);
    es.addEventListener('refs', changed);
    es.addEventListener('open', function () {
      clearTimeout(lostTimer);
      lostTimer = 0;
      if (lostShown) { lostShown = false; toastEl.hidden = true; }
    });
    es.addEventListener('error', function () {
      if (lostTimer) return; // EventSource retries every second; keep the first timer
      lostTimer = setTimeout(function () {
        lostTimer = 0;
        if (es.readyState !== 1) { lostShown = true; toast('gitgraph server stopped — rerun gitgraph to reconnect', 600000); }
      }, 4000);
    });
    // Tell the server this page is really going away (closed or reloaded), so
    // it can exit quickly; a dropped connection without it (discarded tab) does not.
    window.addEventListener('pagehide', function () {
      try { navigator.sendBeacon('api/bye?page=' + PAGE_ID, ''); } catch (e) { /* ignore */ }
    });
  }

  // ---------------------------------------------------------------- boot
  fetchJSON('api/meta').then(function (meta) {
    var d = meta.defaults;
    S.opts = { order: d.order, scope: d.scope, remotes: d.remotes, tags: d.tags };
    S.meta = meta; // enough for load(): start the history request before the ref bookkeeping
    load(false);
    applyMeta(meta);
    connectEvents();
    viewport.focus({ preventScroll: true });
  }).catch(function (err) {
    loadingEl.hidden = true;
    emptyEl.hidden = false;
    emptyEl.textContent = 'Could not reach the gitgraph server: ' + err.message;
  });

  // test/debug hook (used by the automated UI checks)
  window.__gitgraph = {
    state: S, select: select, selectSha: selectSha, openPicker: openPicker, reload: reloadAll, showTooltip: showTooltip, X: X, Y: Y, render: render,
    data: function () { return D; },
    dot: function (r) { // client coordinates of a commit dot
      var rect = bodyEl.getBoundingClientRect();
      return [rect.left + X(D.layout.col[r]), rect.top + Y(r)];
    },
  };
})();
