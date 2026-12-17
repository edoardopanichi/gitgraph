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
  // framed: a tab of the window shell (shell.js); shot: a headless screenshot
  var FRAMED = params.get('framed') === '1' && window.parent !== window;
  var SHOT = params.get('shot') === '1';
  var UI = window.GitGraphUI;
  var ICON_UI = UI.ICON;
  var BOOT = window.GitGraphBoot || { logUrl: function () { throw new Error('boot.js missing'); } };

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
  var mainEl = $('main');
  var detailsBody = $('details-body');
  var coSlot = details.querySelector('.co-slot');
  var searchInput = $('search');
  var searchCount = $('search-count');
  var scopeSel = $('scope');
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
    if (!S.meta || !S.meta.avatars || !email || SHOT) return null;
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

  // url may also be a request boot.js already started
  function fetchJSON(url, init) {
    return (typeof url === 'string' ? fetch(url, init) : url).then(function (r) {
      if (r.status === 204) return null;
      return r.json().then(function (body) {
        if (!r.ok) {
          var err = new Error(body && body.error || ('HTTP ' + r.status));
          err.status = r.status;
          throw err;
        }
        return body;
      }, function () {
        var err = new Error('HTTP ' + r.status);
        err.status = r.status;
        throw err;
      });
    });
  }
  function postJSON(url, body) {
    return fetchJSON(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  }
  function gitOp(op, body) {
    var b = { op: op };
    Object.keys(body || {}).forEach(function (k) { b[k] = body[k]; });
    return postJSON('api/git', b);
  }

  // resolves true when the text reached the clipboard; quiet: no toast of its own
  function copyText(text, quiet) {
    function fallback() {
      var ta = document.createElement('textarea');
      ta.value = text;
      document.body.appendChild(ta);
      ta.select();
      var ok = false;
      try { ok = document.execCommand('copy'); } catch (e) { /* refused */ }
      ta.remove();
      if (!quiet) toast(ok ? 'Copied ' + text.slice(0, 12) : 'Could not copy to the clipboard');
      return ok;
    }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      return navigator.clipboard.writeText(text).then(function () {
        if (!quiet) toast('Copied ' + text.slice(0, 12));
        return true;
      }, fallback);
    }
    return Promise.resolve(fallback());
  }

  // ---------------------------------------------------------------- theme
  var canvasStyle;
  function applyTheme(theme) {
    if (theme === S.theme && document.documentElement.getAttribute('data-theme') === theme) return;
    S.theme = theme;
    document.documentElement.setAttribute('data-theme', theme);
    S.palette = PALETTE[theme];
    var cs = getComputedStyle(document.documentElement);
    var family = getComputedStyle(document.body).fontFamily;
    canvasStyle = {
      bg: cs.getPropertyValue('--bg').trim(),
      selected: cs.getPropertyValue('--bg-select').trim(),
      hover: cs.getPropertyValue('--bg-hover').trim(),
      match: cs.getPropertyValue('--bg-match').trim(),
      gutter: cs.getPropertyValue('--gutter-bg').trim(),
      day: cs.getPropertyValue('--gutter-fg').trim(),
      month: cs.getPropertyValue('--gutter-month').trim(),
      dayFont: '11.5px ' + family,
      monthFont: '600 11.5px ' + family,
    };
    invalidateRows();
    schedule();
  }
  // Settings live on the server (one file for every gitgraph window and tab:
  // each tab is its own origin, so localStorage is not shared and not kept).
  var prefs = { theme: null, diffMode: 'inline', graphW: null, detailsW: null, changesW: null, syncMode: 'fetch' };
  var mq = window.matchMedia ? window.matchMedia('(prefers-color-scheme: dark)') : null;
  function systemTheme() { return mq && mq.matches ? 'dark' : 'light'; }
  var forcedTheme = params.get('theme'); // --screenshot --theme
  if (forcedTheme !== 'light' && forcedTheme !== 'dark') forcedTheme = null;
  applyTheme(forcedTheme || storageGet('gitgraph.theme') || systemTheme());
  function applyPrefs(p) {
    prefs.theme = p.theme === 'light' || p.theme === 'dark' ? p.theme : null;
    if (p.diffMode === 'inline' || p.diffMode === 'split') prefs.diffMode = p.diffMode;
    prefs.graphW = p.graphW > 0 ? p.graphW : null;
    ['detailsW', 'changesW'].forEach(function (k) {
      if (panelDrag !== k) { prefs[k] = p[k] > 0 ? p[k] : null; applyPanelWidth(k); }
    });
    prefs.syncMode = p.syncMode === 'pull' ? 'pull' : 'fetch';
    syncFetchButton();
    applyTheme(forcedTheme || prefs.theme || systemTheme());
    storageSet('gitgraph.theme', S.theme); // avoids a flash of the wrong theme on reload
    if (!dragging) S.userGraphW = prefs.graphW;
    schedule();
  }
  function savePrefs(update) {
    Object.keys(update).forEach(function (k) { prefs[k] = update[k]; });
    if (SHOT) return;
    postJSON('api/prefs', update).catch(function () { /* kept for this page only */ });
    if (FRAMED) window.parent.postMessage({ gitgraph: 'prefs', prefs: prefs }, '*');
  }
  if (mq && mq.addEventListener) {
    mq.addEventListener('change', function () { if (!prefs.theme && !forcedTheme) applyTheme(systemTheme()); });
  }
  $('theme').addEventListener('click', function () {
    var next = S.theme === 'dark' ? 'light' : 'dark';
    applyTheme(next);
    savePrefs({ theme: next });
  });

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

  function logUrl() { return BOOT.logUrl(S.opts, S.meta, gen === 1); }

  // Decode only the individual fields. Slicing a decoded chunk can pin
  // tens of kilobytes for one string, often as UTF-16 for a single accent.
  var fieldDecoder = new TextDecoder('utf-8', { ignoreBOM: true });
  function field(bytes, start, end) {
    return fieldDecoder.decode(bytes.subarray(start, end));
  }

  function intern(people, value) {
    var known = people.get(value);
    if (known !== undefined) return known;
    people.set(value, value);
    return value;
  }

  var fieldEnds = new Uint32Array(6);
  function ingestLine(d, bytes, start, end, people) {
    if (bytes[start] === 0x1e) { // trailer "\x1eEND\t<rc>"
      var rc = parseInt(field(bytes, start, end).split('\t')[1], 10);
      d.ended = true;
      if (rc) d.error = 'git log exited with code ' + rc;
      return;
    }
    var line = bytes.subarray(start, end);
    var ends = fieldEnds, pos = -1;
    for (var i = 0; i < ends.length; i++) {
      pos = line.indexOf(0x1f, pos + 1);
      if (pos < 0) return;
      ends[i] = pos;
    }
    var sha = d.layout.canonicalSha(field(line, 0, ends[0]));
    var parent = field(line, ends[0] + 1, ends[1]);
    var parents = !parent ? [] : parent.indexOf(' ') < 0 ? [parent] : parent.split(' ');
    var row = d.layout.add(sha, parents);
    if (row !== d.n) return; // duplicate
    d.shas.push(sha);
    d.parents.push(parents);
    d.ct.push(+field(line, ends[1] + 1, ends[2]));
    d.at.push(+field(line, ends[2] + 1, ends[3]));
    d.author.push(intern(people, field(line, ends[3] + 1, ends[4])));
    d.email.push(intern(people, field(line, ends[4] + 1, ends[5])));
    d.subj.push(field(line, ends[5] + 1, line.length)); // subject may contain more separators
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

    var url = logUrl(), started;
    if (myGen === 1 && BOOT.log && BOOT.logUrlStarted === url) { // boot.js asked for it already
      started = BOOT.log;
      controller = BOOT.logController;
    } else {
      if (myGen === 1) { // not (yet) asked for, or for other options: boot.js must not ask now
        BOOT.cancelled = true;
        if (BOOT.logController) BOOT.logController.abort();
      }
      started = fetch(url, controller ? { signal: controller.signal } : {});
    }
    started.then(function (res) {
      if (!res.ok) return res.json().then(function (b) { throw new Error(b.error || ('HTTP ' + res.status)); });
      var reader = res.body.getReader();
      var people = new Map(), tail = new Uint8Array(512), tailLength = 0;
      // Preserve split UTF-8 characters and avoid recopying a very long
      // subject on every read. Complete lines are decoded in place.
      function appendTail(part) {
        var size = tailLength + part.length;
        if (size > tail.length) {
          var next = new Uint8Array(Math.max(size, tail.length * 2));
          next.set(tail);
          tail = next;
        }
        tail.set(part, tailLength);
        tailLength = size;
      }
      var lastPaint = -Infinity;
      function finish() {
        if (myGen !== gen) return;
        if (tailLength) ingestLine(nd, tail, 0, tailLength, people);
        people.clear();
        tail = null;
        S.loading = false;
        nd.done = true;
        nd.loadMs = performance.now() - S.loadStart;
        if (!nd.ended && !nd.error) nd.error = 'the history stream was cut off (server stopped?)';
        if (!swapped && keepOld()) return;
        if (!swapped) swap();
        loadingEl.hidden = true;
        afterChunk();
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
          var bytes = r.value;
          var start = 0, nl;
          if (tailLength) {
            nl = bytes.indexOf(10);
            if (nl < 0) { appendTail(bytes); pump(); return; }
            appendTail(bytes.subarray(0, nl));
            ingestLine(nd, tail, 0, tailLength, people);
            tailLength = 0;
            start = nl + 1;
          }
          while ((nl = bytes.indexOf(10, start)) !== -1) {
            if (nl > start) ingestLine(nd, bytes, start, nl, people);
            start = nl + 1;
          }
          if (start < bytes.length) appendTail(bytes.subarray(start));
          if (!swapped && ready()) swap();
          var now = performance.now();
          if (swapped && nd.n && now - lastPaint > 60) { lastPaint = now; afterChunk(); }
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
    var cap = Math.max(110, Math.min(300, Math.round(mainEl.clientWidth * 0.26)));
    // never so narrow that a tag name or a short branch name gets cut
    var least = Math.min(S.labelLeast || 0, Math.round(mainEl.clientWidth * 0.45));
    S.refsW = Math.max(90, least, Math.min(cap, S.labelNatural));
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
    var cs = canvasStyle;
    var bg = cs.bg;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.fillStyle = bg;
    ctx.fillRect(0, 0, w, h);
    ctx.fillStyle = cs.gutter;
    ctx.fillRect(0, 0, GUTTER_W, h);
    if (!D.n) return;

    var first = S.first, last = lastVisibleRow();
    // row backgrounds inside the graph area (they continue the DOM rows)
    var selBg = cs.selected, hovBg = cs.hover, matchBg = cs.match;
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

  var edgePaths = [];
  function drawEdges(first, last, h) {
    var L = D.layout;
    var paths = edgePaths;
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
      if (r2 === r1 + 1 && (lane !== c1 || lane !== c2)) { curve(p, x1, y1, X(c2), Y(r2)); return; }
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
      paths[c] = null;
    }
  }

  function drawDots(first, last, bg) {
    var L = D.layout, pal = S.palette;
    for (var r = first; r <= last; r++) {
      var x = X(L.col[r]), y = Y(r);
      if (x + 10 < graphLeft() || x - 10 > graphLeft() + S.paneW) continue;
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
    if (maxX <= 0) return;
    var left = graphLeft(), right = left + S.paneW;
    if (canvasStyle.left !== left || canvasStyle.right !== right) {
      canvasStyle.left = left;
      canvasStyle.right = right;
      canvasStyle.leftFade = fade(left, left + w);
      canvasStyle.rightFade = fade(right, right - w);
    }
    if (S.graphX > 0) {
      ctx.fillStyle = canvasStyle.leftFade;
      ctx.fillRect(left, 0, w, h);
    }
    if (S.graphX < maxX - 1) {
      ctx.fillStyle = canvasStyle.rightFade;
      ctx.fillRect(right - w, 0, w, h);
    }
    function fade(from, to) {
      var g = ctx.createLinearGradient(from, 0, to, 0);
      g.addColorStop(0, bg);
      g.addColorStop(1, transparentOf(bg));
      return g;
    }
  }

  // a thin line with an arrow from each label to its commit dot
  function drawConnectors(first, last) {
    if (!S.refsW) return;
    var x0 = graphLeft();
    ctx.lineWidth = 1.5;
    ctx.globalAlpha = 0.75;
    for (var r = first; r <= last; r++) {
      if (!S.labelWidths.has(D.shas[r])) continue;
      var x1 = X(D.layout.col[r]) - 8, y = Y(r);
      if (x1 <= x0 + 2) continue;
      var color = S.palette[D.layout.color[r] % S.palette.length];
      ctx.strokeStyle = color;
      ctx.fillStyle = color;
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
    }
    ctx.globalAlpha = 1;
  }

  var gutterDate = new Date(0);
  function drawGutter(first, last, cs) {
    var d = gutterDate;
    ctx.textBaseline = 'middle';
    var prevKey = -1, prevMonth = -1;
    if (first > 0) {
      d.setTime(D.ct[first - 1] * 1000);
      prevKey = d.getFullYear() * 10000 + d.getMonth() * 100 + d.getDate();
    }
    for (var r = first; r <= last; r++) {
      d.setTime(D.ct[r] * 1000);
      var y = Y(r);
      var key = d.getFullYear() * 10000 + d.getMonth() * 100 + d.getDate();
      var month = d.getFullYear() * 100 + d.getMonth();
      if (month !== prevMonth || r === first) {
        ctx.font = cs.monthFont;
        ctx.fillStyle = cs.month;
        ctx.textAlign = 'left';
        var label = MONTHS[d.getMonth()] + (d.getFullYear() !== thisYear ? " '" + String(d.getFullYear()).slice(2) : '');
        ctx.fillText(label, 10, Math.max(y, ROW_H / 2));
      }
      if (key !== prevKey) {
        ctx.font = cs.dayFont;
        ctx.fillStyle = cs.day;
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
    if (head && head.sha === sha && !head.ref) items.push({ type: 'detached', name: 'HEAD', title: 'Detached HEAD', sha: sha });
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
        type: 'head', name: ref.name, full: ref.full, current: current, synced: synced.length > 0,
        title: 'Branch ' + ref.name + (current ? ' (checked out)' : '') +
          (synced.length ? '\nSame commit on ' + synced.map(function (r) { return r.name; }).join(', ') : '\nNot on any remote at this commit'),
      });
    });
    refs.forEach(function (ref) {
      if (ref.kind === 'remote' && !used[ref.full]) items.push({ type: 'remote', name: ref.name, full: ref.full, title: 'Remote branch ' + ref.name });
    });
    refs.forEach(function (ref) {
      if (ref.kind === 'tag') items.push({ type: 'tag', name: ref.name, full: ref.full, title: 'Tag ' + ref.name });
    });
    return items;
  }

  // branches (and a detached HEAD) form one group, tags the other. The branch
  // a stacked pill shows: the checked-out one, then main/master/develop, then the shortest.
  var MAIN_NAMES = { main: 1, master: 1, trunk: 1, develop: 2, development: 2 };
  function branchRank(i) {
    if (i.type === 'detached' || i.current) return 0;
    var bare = i.type === 'remote' ? i.name.slice(i.name.indexOf('/') + 1) : i.name;
    return (MAIN_NAMES[bare] || 3) * 1000 + (i.type === 'remote' ? 500 : 0) + Math.min(499, i.name.length);
  }
  function labelGroups(items) {
    var branches = items.filter(function (i) { return i.type !== 'tag'; });
    if (branches.length > 1) {
      var best = 0;
      for (var k = 1; k < branches.length; k++) if (branchRank(branches[k]) < branchRank(branches[best])) best = k;
      if (best) branches = [branches[best]].concat(branches.slice(0, best), branches.slice(best + 1));
    }
    var tags = items.filter(function (i) { return i.type === 'tag'; });
    if (tags.length > 1) tags.sort(tagOrder);
    return { branches: branches, tags: tags };
  }
  // versions first (newest first), then the shorter names: they say the most in little space
  var VERSION = /^v?\d+(\.\d+)*/i;
  function tagOrder(a, b) {
    var va = VERSION.test(a.name), vb = VERSION.test(b.name);
    if (va !== vb) return va ? -1 : 1;
    if (va) return b.name.localeCompare(a.name, undefined, { numeric: true });
    return a.name.length - b.name.length || (a.name < b.name ? -1 : 1);
  }

  function iconFor(type) {
    return type === 'head' ? ICON.branch : type === 'remote' ? ICON.cloud : type === 'tag' ? ICON.tag : '';
  }

  // stack: the number of refs folded into this pill (it shows the first one)
  function pillHtml(item, color, stack, kind) {
    var cls = 'pill ' + item.type + (item.current ? ' current' : '') + (stack ? ' stack' : '');
    var style = item.type === 'head' || item.type === 'remote' ? ' style="--c:' + color + '"' : '';
    var sync = item.synced ? '<svg class="sync" viewBox="0 0 24 24" aria-label="in sync with the remote">' +
      '<path d="M7 18a4.5 4.5 0 0 1-.6-9A6 6 0 0 1 18 9.5a4 4 0 0 1-.5 8.5z"/></svg>' : '';
    var data = stack ? ' data-stack="' + kind + '"' : item.full ? ' data-ref="' + esc(item.full) + '"' : '';
    var title = stack ? stack + (kind === 't' ? ' tags' : ' branches') + ' on this commit — hover to see them all' : item.title;
    return '<span class="' + cls + '"' + style + data + ' title="' + esc(title) + '">' + iconFor(item.type) +
      '<span>' + esc(item.name) + '</span>' + sync + (stack ? '<b class="cnt">' + (kind === 't' ? '+' + (stack - 1) : stack) + '</b>' : '') + '</span>';
  }

  // all labels of a commit (tooltip, details panel): every one, clickable
  function refPills(sha, color) {
    return labelItems(sha).map(function (i) { return pillHtml(i, color); }).join('');
  }

  // width estimates for the label column (same font as .pill)
  var measureCtx = document.createElement('canvas').getContext('2d');
  var PILL_MAX = 150, PILL_GAP = 4, STACK_W = 30, LABEL_PAD = 10, BRANCH_MIN = 140;
  function itemWidth(item) {
    measureCtx.font = '600 11px ' + getComputedStyle(document.body).fontFamily;
    var text = Math.ceil(measureCtx.measureText(item.name).width);
    var w = 14 + 2 + (item.type === 'detached' ? 0 : 15) + (item.synced ? 15 : 0) + (item.current ? 7 : 0);
    return Math.min(PILL_MAX, w + text);
  }
  // {branchW, tagWs}: what one commit's labels need
  function labelSizes(items) {
    var g = labelGroups(items);
    var branchW = g.branches.length ? itemWidth(g.branches[0]) + (g.branches.length > 1 ? STACK_W : 0) : 0;
    return { branchW: branchW, tagWs: g.tags.map(itemWidth) };
  }
  // the least a commit's labels need: its first tag (folding the others) and a narrowed branch pill
  var BRANCH_TIGHT = 80, STACK_MIN = 80, STACK_MARGIN = 4, SLACK = 4;
  // a stacked pill: the name plus its count, at least .pill.stack's min-width, plus its margin
  function stackWidth(w) { return Math.max(STACK_MIN, w + STACK_W) + STACK_MARGIN; }
  function minLabelWidth(sz, nBranches) {
    var tag = sz.tagWs.length ? (sz.tagWs.length > 1 ? stackWidth(sz.tagWs[0]) : sz.tagWs[0]) : 0;
    var br = sz.branchW ? Math.min(sz.branchW, BRANCH_TIGHT + (nBranches > 1 ? STACK_W : 0)) : 0;
    return tag + br + (tag && br ? PILL_GAP : 0) + LABEL_PAD + 6 + SLACK;
  }
  function measureLabels() {
    var sizes = new Map(), widest = 0, least = 0;
    S.refsBySha.forEach(function (_, sha) {
      var items = labelItems(sha);
      if (!items.length) return;
      var sz = labelSizes(items);
      sizes.set(sha, sz);
      var parts = sz.tagWs.slice();
      if (sz.branchW) parts.push(sz.branchW);
      var total = parts.reduce(function (a, b) { return a + b; }, 0) + PILL_GAP * (parts.length - 1) + LABEL_PAD + 6;
      if (total > widest) widest = total;
      var need = minLabelWidth(sz, labelGroups(items).branches.length);
      if (need > least) least = need;
    });
    var head = S.meta && S.meta.head;
    if (head && head.sha && !head.ref && !sizes.has(head.sha)) { sizes.set(head.sha, { branchW: 50, tagWs: [] }); widest = Math.max(widest, 66); }
    S.labelWidths = sizes;
    S.labelNatural = widest;
    S.labelLeast = Math.min(widest, least);
  }
  // Tags first, then the branches (next to the dot). Several branches are one
  // stacked pill; tags show one by one while they fit, and the last one that
  // fits folds the rest ("+N"), so a tag name is always visible.
  function fittedLabels(sha, color) {
    var g = labelGroups(labelItems(sha));
    var sz = S.labelWidths.get(sha) || labelSizes(g.branches.concat(g.tags));
    var avail = S.refsW - LABEL_PAD - 6;
    var html = '';
    if (g.tags.length) {
      // the branch pill can shrink (ellipsis) to make room; tag names cannot
      var branchMin = sz.branchW ? Math.min(sz.branchW, BRANCH_MIN) : 0;
      var room = avail - (branchMin ? branchMin + PILL_GAP : 0) - SLACK;
      // n tags visible: n - 1 plain pills, then the n-th one, stacked unless it is the last tag
      var used = 0, n = 1;
      for (; n < g.tags.length; n++) {
        used += sz.tagWs[n - 1] + (n > 1 ? PILL_GAP : 0);
        var last = n + 1 === g.tags.length;
        var next = PILL_GAP + (last ? sz.tagWs[n] : stackWidth(sz.tagWs[n]));
        if (used + next > room) break;
      }
      if (n >= g.tags.length) html += g.tags.map(function (t) { return pillHtml(t, color); }).join('');
      else {
        html += g.tags.slice(0, n - 1).map(function (t) { return pillHtml(t, color); }).join('');
        html += pillHtml(g.tags[n - 1], color, g.tags.length - n + 1, 't');
      }
    }
    if (g.branches.length > 1) html += pillHtml(g.branches[0], color, g.branches.length, 'b');
    else if (g.branches.length) html += pillHtml(g.branches[0], color);
    return html;
  }

  // ------------------------------------------------------ ref menus, checkout
  function refByFull(full) {
    var list = S.meta ? S.meta.refs : [];
    for (var i = 0; i < list.length; i++) if (list[i].full === full) return list[i];
    return null;
  }
  function isCurrent(ref) { return !!(S.meta && S.meta.head.ref && S.meta.head.ref === ref.full); }
  function kindWord(ref) { return ref.kind === 'tag' ? 'tag' : 'branch'; }

  // one row per ref: name (click: show only it), then Checkout / Copy icons
  function refRowHtml(ref, opts) {
    opts = opts || {};
    var cur = isCurrent(ref);
    var color = opts.color ? ' style="color:' + opts.color + '"' : '';
    return '<div class="it ref-row' + (opts.active ? ' active' : '') + (opts.selected ? ' selected' : '') +
      '" role="option" data-ref="' + esc(ref.full) + '" aria-selected="' + !!opts.selected + '">' +
      '<span class="ref-ico"' + color + '>' + iconFor(ref.kind) + '</span>' +
      '<span class="ref-name" title="' + esc(ref.full) + '">' + (opts.q ? highlight(ref.name, opts.q) : esc(ref.name)) + '</span>' +
      (cur ? '<span class="ref-cur">current</span>' : '') +
      '<span class="ref-acts">' +
      (cur ? '' : '<button type="button" class="icon-btn tiny" data-checkout="' + esc(ref.full) + '" title="Checkout" aria-label="Checkout ' + esc(ref.name) + '">' + ICON_UI.checkout + '</button>') +
      '<button type="button" class="icon-btn tiny" data-copyname="' + esc(ref.name) + '" title="Copy name" aria-label="Copy ' + esc(ref.name) + '">' + ICON_UI.copy + '</button>' +
      '</span></div>';
  }

  // a click on a label: a small menu (Checkout first)
  function openRefMenu(anchor, full) {
    var ref = refByFull(full);
    if (!ref) return;
    var cur = isCurrent(ref);
    var pop = UI.popover(anchor,
      '<div class="it" data-act="checkout"' + (cur ? ' aria-disabled="true"' : '') + '>' + ICON_UI.checkout +
      '<span>' + (cur ? 'Checked out: ' : 'Checkout ') + '<b>' + esc(ref.name) + '</b></span></div>' +
      '<div class="it" data-act="copy">' + ICON_UI.copy + '<span>Copy name</span></div>' +
      '<div class="it" data-act="only">' + ICON_UI.filter + '<span>Show only this ' + kindWord(ref) + '</span></div>',
      { cls: 'menu' });
    pop.el.addEventListener('click', function (e) {
      var it = e.target.closest('[data-act]');
      if (!it || it.getAttribute('aria-disabled')) return;
      UI.closePopover();
      if (it.dataset.act === 'checkout') checkout({ ref: ref.full }, ref.name);
      else if (it.dataset.act === 'copy') copyText(ref.name);
      else showOnly(ref.full);
    });
  }

  // the refs folded into a stacked pill, as a list (hover: until the pointer leaves)
  function openStackList(anchor, sha, kind, pinned) {
    var g = labelGroups(labelItems(sha));
    var items = kind === 't' ? g.tags : g.branches;
    var r = D.layout.index.get(sha);
    var color = r !== undefined ? S.palette[D.layout.color[r] % S.palette.length] : null;
    var rows = items.map(function (it) {
      if (!it.full) return '<div class="it ref-row"><span class="ref-name">Detached HEAD</span></div>';
      return refRowHtml(refByFull(it.full) || { full: it.full, name: it.name, kind: it.type }, { color: it.type === 'tag' ? null : color });
    }).join('');
    var pop = UI.popover(anchor, '<div class="pop-cap">' + items.length + (kind === 't' ? ' tags' : ' branches') + ' on this commit</div>' + rows,
      { cls: 'menu reflist', hover: !pinned, role: 'listbox' });
    pop.el.addEventListener('click', function (e) { refListClick(e); });
    return pop;
  }

  function refListClick(e) {
    var b = e.target.closest('[data-checkout],[data-copyname]');
    if (b && b.dataset.checkout) { UI.closePopover(); checkout({ ref: b.dataset.checkout }, refName(b.dataset.checkout)); return true; }
    if (b) { copyText(b.dataset.copyname); return true; }
    var row = e.target.closest('.ref-row[data-ref]');
    if (row) { UI.closePopover(); showOnly(row.dataset.ref); return true; }
    return false;
  }
  function refName(full) { var r = refByFull(full); return r ? r.name : full.replace(/^refs\/(heads|tags|remotes)\//, ''); }

  function showOnly(full) {
    S.opts.scope = 'ref:' + full;
    syncControls();
    load(false);
    viewport.focus({ preventScroll: true });
  }

  // target: {ref: full name} or {sha}; git refuses rather than overwrite changes
  var checkingOut = false;
  function checkout(target, label) {
    if (checkingOut) return;
    checkingOut = true;
    toast('Checking out ' + label + '…', 20000);
    gitOp('checkout', target).then(function (res) {
      toast(res.message, 2500);
      reloadAll(true);
      refreshStatus();
    }, function (err) {
      toastEl.hidden = true;
      UI.alert('Could not check out ' + label, err.message);
    }).then(function () { checkingOut = false; });
  }

  // labels in the graph: hover a stack to see it, click any label for its menu
  labelsEl.addEventListener('click', function (e) {
    var pill = e.target.closest('.pill');
    if (!pill) return;
    e.stopPropagation();
    hideTooltip();
    var row = pill.closest('.ref-label');
    var sha = row && row.dataset.sha;
    if (pill.dataset.stack && sha) openStackList(pill, sha, pill.dataset.stack, true);
    else if (pill.dataset.ref) openRefMenu(pill, pill.dataset.ref);
  });
  labelsEl.addEventListener('mouseover', function (e) {
    var pill = e.target.closest && e.target.closest('.pill[data-stack]');
    if (!pill) return;
    var open = UI.popoverOpen();
    if (open && open.anchor === pill) return;
    if (open && !open.hover) return; // a pinned menu stays
    var row = pill.closest('.ref-label');
    hideTooltip();
    openStackList(pill, row.dataset.sha, pill.dataset.stack, false);
  });

  var labelPool = [];
  var labelKey = [];
  function drawLabels() {
    labelsEl.style.left = GUTTER_W + 'px';
    labelsEl.style.width = S.refsW + 'px';
    labelsEl.hidden = !S.refsW;
    var k = 0;
    if (S.refsW && D.n) {
      var last = lastVisibleRow();
      var styleKey = S.theme + '|' + S.refsW + '|' + S.opts.remotes + S.opts.tags + '|' + S.metaGen;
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
          el.dataset.sha = sha;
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
    var refsText = S.refsW < 140 ? 'Refs' : 'Branches & tags';
    if (refs.textContent !== refsText) refs.textContent = refsText;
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

  // the local branch at a commit, if any: checking out a commit means that branch
  function branchAt(sha) {
    var refs = S.refsBySha.get(sha) || [];
    for (var i = 0; i < refs.length; i++) if (refs[i].kind === 'head') return refs[i];
    return null;
  }
  function checkoutButton(sha) {
    var b = branchAt(sha);
    var head = S.meta && S.meta.head;
    if (b && isCurrent(b)) return '<span class="co-cur" title="' + esc(b.name) + ' is checked out">' + ICON_UI.checkout + 'Checked out</span>';
    if (!b && head && !head.ref && head.sha === sha) return '<span class="co-cur" title="HEAD is detached at this commit">' + ICON_UI.checkout + 'Checked out</span>';
    var title = b ? 'Checkout ' + b.name : 'Checkout this commit (detached HEAD)';
    return '<button type="button" class="btn small co-btn" data-co="' + esc(sha) + '" title="' + esc(title) + '" aria-label="' + esc(title) + '">' + ICON_UI.checkout + 'Checkout</button>';
  }

  var diffCache = new Map(); // a commit's diffs never change
  function commitDiff(sha, f) {
    var key = sha + '\0' + f.path + '\0' + (f.from || '');
    var p = diffCache.get(key);
    if (p) return p;
    try {
      p = fetchJSON('api/diff?sha=' + sha + '&path=' + encodeURIComponent(f.path) + (f.from ? '&from=' + encodeURIComponent(f.from) : ''));
    } catch (e) { // a file name that is not valid text (lone surrogates)
      return Promise.reject(new Error('This file name is not valid text; use git in a terminal.'));
    }
    diffCache.set(key, p);
    p.catch(function () { diffCache.delete(key); });
    if (diffCache.size > 300) diffCache.delete(diffCache.keys().next().value);
    return p;
  }

  function openFile(path) {
    gitOp('open', { path: path }).then(function (res) { toast(res.message); }, function (err) {
      if (err.status === 403) copyText(path, true).then(function (ok) { toast(err.message + (ok ? ' Its path was copied.' : ''), 6000); });
      else toast(err.message, 5000);
    });
  }

  var detailTree = null;
  function showDetails(r) {
    var sha = D.shas[r];
    if (changes && changes.isOpen()) changes.close();
    details.hidden = false;
    details.dataset.sha = sha;
    coSlot.innerHTML = checkoutButton(sha);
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
      '<div class="files-head"><span>Changed files</span><span class="files-sum"></span>' +
      '<button type="button" class="icon-btn tiny" data-tree="expand" title="Expand all folders" aria-label="Expand all">' + ICON_UI.expand + '</button>' +
      '<button type="button" class="icon-btn tiny" data-tree="collapse" title="Collapse all folders" aria-label="Collapse all">' + ICON_UI.collapse + '</button></div>' +
      '<div class="tree files"><div class="muted">Loading…</div></div><div class="files-note"></div>';
    detailTree = new UI.FileTree(detailsBody.querySelector('.files'), {
      getDiff: function (f) { return commitDiff(sha, f); },
      diffMode: function () { return prefs.diffMode; },
      setDiffMode: function (m) { savePrefs({ diffMode: m }); },
      canOpen: function (f) { return f.status !== 'D'; },
      openFile: function (f) { openFile(f.path); },
    });
    // Holding j/ArrowDown must not fire a git request per row: wait until the
    // selection settles (cached commits show at once).
    clearTimeout(detailsTimer);
    var now = performance.now();
    var repeat = now - lastSelection < 100;
    lastSelection = now;
    var fast = !repeat || (S.detailCache.has(sha) && filesCache.has(sha));
    detailsTimer = setTimeout(function () { if (details.dataset.sha === sha) loadDetails(r, sha); }, fast ? 0 : 80);
  }

  var detailsTimer = 0, lastSelection = -Infinity;
  // refs and children depend on the loaded history: update them in place
  // (keeps the panel's scroll position) after a refresh
  function refreshDetailsMeta(r) {
    var sha = D.shas[r];
    if (details.hidden || details.dataset.sha !== sha) return;
    var color = S.palette[D.layout.color[r] % S.palette.length];
    var refsLine = detailsBody.querySelector('.refs-line');
    if (refsLine) refsLine.innerHTML = refPills(sha, color);
    coSlot.innerHTML = checkoutButton(sha);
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
      var el = detailsBody.querySelector('.files');
      el.innerHTML = '<div class="muted">' + esc(err.message) + '</div>';
      el.dataset.filesReady = 'error';
    });
  }

  function renderFiles(res, isMerge) {
    var adds = 0, dels = 0;
    res.files.forEach(function (f) { adds += f.added || 0; dels += f.deleted || 0; });
    var el = detailsBody.querySelector('.files');
    var notes = [];
    if (!res.files.length) notes.push('No changes' + (isMerge ? ' against the first parent' : ''));
    if (res.truncated) notes.push('… and ' + (res.total - res.files.length) + ' more files');
    if (res.limited) notes.push('Line counts unavailable: the file contents are not in this (partial) clone, and gitgraph never downloads them.');
    if (res.files.length) detailTree.setFiles(res.files); else el.innerHTML = '';
    detailsBody.querySelector('.files-note').innerHTML = notes.map(function (n) { return '<div class="muted">' + esc(n) + '</div>'; }).join('');
    detailsBody.querySelector('.files-sum').innerHTML = res.total + (res.total === 1 ? ' file' : ' files') +
      ' · <span style="color:var(--add)">+' + adds + '</span> <span style="color:var(--del)">−' + dels + '</span>' +
      (isMerge ? ' <span class="muted">(vs first parent)</span>' : '');
    el.dataset.filesReady = '1';
  }

  function closeDetails() {
    details.hidden = true;
    details.dataset.sha = '';
    schedule();
  }

  details.addEventListener('click', function (e) {
    var t = e.target.closest('[data-goto],[data-copy],[data-co],[data-tree],.refs-line .pill[data-ref]');
    if (!t) return;
    if (t.dataset.goto) selectSha(t.dataset.goto);
    else if (t.dataset.copy) copyText(t.dataset.copy);
    else if (t.dataset.co) {
      var b = branchAt(t.dataset.co);
      if (b) checkout({ ref: b.full }, b.name); else checkout({ sha: t.dataset.co }, t.dataset.co.slice(0, 10));
    } else if (t.dataset.tree) detailTree.expandAll(t.dataset.tree === 'expand');
    else openRefMenu(t, t.dataset.ref);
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
    savePrefs({ graphW: S.userGraphW });
  }
  splitter.addEventListener('pointerup', endDrag);
  splitter.addEventListener('pointercancel', endDrag);
  splitter.addEventListener('dblclick', function () {
    S.userGraphW = null;
    savePrefs({ graphW: null });
    schedule();
  });

  window.addEventListener('resize', schedule);
  // the list also changes width when a side panel opens or its content loads
  if (window.ResizeObserver) new ResizeObserver(function () { schedule(); }).observe(viewport);

  // keyboard
  document.addEventListener('keydown', function (e) {
    if (e.defaultPrevented) return; // handled where it happened (the branch picker)
    var tag = (e.target && e.target.tagName) || '';
    var typing = tag === 'INPUT' || tag === 'SELECT' || tag === 'TEXTAREA';
    if (typing && e.key === 'Escape' && changes.isOpen() && changesEl.contains(e.target)) { closeChanges(); return; }
    if (document.querySelector('.dialog')) return; // a confirm dialog handles its own keys
    if ((e.metaKey || e.ctrlKey) && (e.key === 'f' || e.key === 'F')) {
      e.preventDefault(); searchInput.focus(); searchInput.select(); return;
    }
    if (FRAMED && (e.key === 'F5' || ((e.metaKey || e.ctrlKey) && (e.key === 'r' || e.key === 'R')))) {
      e.preventDefault(); reloadAll(true); refreshStatus(); return;
    }
    if (FRAMED && (e.ctrlKey || e.metaKey) && /^(w|t|Tab|PageUp|PageDown|[1-9])$/.test(e.key)) {
      // tab shortcuts belong to the window shell
      e.preventDefault();
      window.parent.postMessage({ gitgraph: 'key', key: e.key, shift: e.shiftKey }, '*');
      return;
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
      case 'b': openPicker(); break;
      case 'C': if (!changesBtn.hidden) { if (changes.isOpen()) closeChanges(); else openChanges(); } break;
      case 'F': doFetch('fetch'); break; // only ever fetches: a stray key must not merge
      case 'Escape':
        if (changes.isOpen()) closeChanges();
        else if (!details.hidden) closeDetails();
        else if (S.query) { searchInput.value = ''; runSearchNow(); }
        else { S.selected = -1; S.pendingSelSha = null; schedule(); }
        break;
      case 'p': if (S.selected >= 0 && D.parents[S.selected].length) selectSha(D.parents[S.selected][0]); break;
      case 'c': if (S.selected >= 0) { var kids = childrenOf(S.selected); if (kids.length) select(kids[0], { center: true }); } break;
      case 'h': if (D.headRow >= 0) select(D.headRow, { center: true }); break;
      case 'y': if (S.selected >= 0) copyText(D.shas[S.selected]); break;
      case '/': searchInput.focus(); searchInput.select(); break;
      case 'r': reloadAll(true); refreshStatus(); break;
      case 'n': stepMatch(1); break;
      case 'N': stepMatch(-1); break;
      case '?': openHelp(); break;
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
    if (scopeSel.value !== S.opts.scope) scopeSel.value = S.opts.scope;
    syncPicker();
  }

  function fillScope() {
    var refs = S.meta.refs;
    var groups = { head: [], remote: [], tag: [] };
    refs.forEach(function (r) { groups[r.kind].push(r); });
    var headName = S.meta.head.ref ? S.meta.head.ref.replace(/^refs\/heads\//, '') : 'detached HEAD';
    var html = '<option value="all">All branches' + (refs.length ? ' &amp; tags' : '') + '</option>' +
      '<option value="local">Local branches</option>' +
      '<option value="head">Current branch (' + esc(headName) + ')</option>';
    [['head', 'Branches'], ['remote', 'Remote branches'], ['tag', 'Tags']].forEach(function (g) {
      var list = groups[g[0]];
      if (!list.length) return;
      if (g[0] === 'tag') list = list.slice().reverse();
      html += '<optgroup label="' + g[1] + '">' + list.map(function (r) {
        return '<option value="ref:' + esc(r.full) + '">' + esc(r.name) + '</option>';
      }).join('') + '</optgroup>';
    });
    scopeSel.innerHTML = html;
    if (S.opts.scope.indexOf('ref:') === 0 && !refs.some(function (r) { return 'ref:' + r.full === S.opts.scope; })) {
      S.opts.scope = 'all';
    }
    scopeSel.value = S.opts.scope;
  }
  scopeSel.addEventListener('change', function () { S.opts.scope = scopeSel.value; syncControls(); load(false); viewport.focus(); });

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

  // ------------------------------------------------- branch and tag picker
  // A popover over the hidden <select>: filter box, All / Branches / Tags, the
  // views (all, local, current) and every ref with a Checkout icon.
  var picker = $('picker');
  var pickerLabel = $('picker-label');
  var PICK_MAX = 200;
  var pick = { kind: 'all', q: '', active: 0 };
  function scopeLabel() {
    var o = scopeSel.options[scopeSel.selectedIndex];
    return o ? o.textContent : 'All branches';
  }
  function syncPicker() {
    pickerLabel.textContent = scopeLabel();
    var ref = S.opts.scope.indexOf('ref:') === 0 ? refByFull(S.opts.scope.slice(4)) : null;
    picker.classList.toggle('narrowed', S.opts.scope !== 'all');
    picker.innerHTML = (ref ? iconFor(ref.kind) : '') + '<span id="picker-label">' + esc(scopeLabel()) + '</span>' +
      '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m6 9 6 6 6-6"/></svg>';
    pickerLabel = $('picker-label');
  }
  function pickerRows() {
    var q = pick.q.toLowerCase();
    var groups = [['head', 'Local branches'], ['remote', 'Remote branches'], ['tag', 'Tags']].filter(function (g) {
      return pick.kind === 'all' || (pick.kind === 'branches' ? g[0] !== 'tag' : g[0] === 'tag');
    });
    var html = '', shown = 0, hidden = 0, idx = 0;
    if (!q && pick.kind === 'all') {
      [['all', 'All branches & tags'], ['local', 'Local branches only'], ['head', 'Current branch only']].forEach(function (v) {
        html += '<div class="it view-row' + (S.opts.scope === v[0] ? ' selected' : '') + (idx === pick.active ? ' active' : '') +
          '" role="option" data-scope="' + v[0] + '" data-idx="' + (idx++) + '">' + ICON_UI.filter + '<span>' + esc(v[1]) + '</span></div>';
      });
    }
    groups.forEach(function (g) {
      var list = S.meta.refs.filter(function (r) { return r.kind === g[0] && (!q || r.name.toLowerCase().indexOf(q) !== -1); });
      if (g[0] === 'tag') list = list.slice().reverse(); // newest-looking names first
      if (!list.length) return;
      html += '<div class="pop-cap">' + g[1] + ' <span>' + list.length + '</span></div>';
      list.forEach(function (r) {
        if (shown >= PICK_MAX) { hidden++; return; }
        shown++;
        html += refRowHtml(r, { q: pick.q, active: idx === pick.active, selected: S.opts.scope === 'ref:' + r.full }).replace('class="it ref-row', 'data-idx="' + (idx++) + '" class="it ref-row');
      });
    });
    if (hidden) html += '<div class="pop-more">' + hidden.toLocaleString() + ' more — type to narrow the list</div>';
    if (!idx) html += '<div class="pop-more">Nothing matches “' + esc(pick.q) + '”</div>';
    pick.count = idx;
    return html;
  }
  // main, master, development, dev: the local branch, else a remote copy (origin first)
  var QUICK_NAMES = ['main', 'master', 'development', 'dev'];
  function quickHtml() {
    if (pick.q || pick.kind === 'tags') return '';
    var refs = S.meta.refs, out = [];
    QUICK_NAMES.forEach(function (name) {
      var local = null, remote = null;
      refs.forEach(function (r) {
        if (r.kind === 'head' && r.name === name) local = r;
        if (r.kind === 'remote' && r.name.slice(r.name.indexOf('/') + 1) === name &&
            (!remote || (r.name.indexOf('origin/') === 0 && remote.name.indexOf('origin/') !== 0))) remote = r;
      });
      var r = local || remote;
      if (!r) return;
      var value = 'ref:' + r.full;
      out.push('<button type="button" class="pick-pill ' + r.kind + '" data-scope="' + esc(value) + '" aria-pressed="' +
        (S.opts.scope === value) + '" title="Draw only ' + esc(r.name) + ' and its history (nothing is checked out)">' +
        iconFor(r.kind) + '<span>' + esc(r.name) + '</span></button>');
    });
    return out.length ? '<span class="pick-quick-label">Show in graph</span>' + out.join('') : '';
  }
  function openPicker() {
    if (!S.meta) return;
    if (UI.popoverOpen() && UI.popoverOpen().anchor === picker) { UI.closePopover(); return; }
    pick.q = '';
    pick.active = -1;
    var kinds = [['all', 'All'], ['branches', 'Branches'], ['tags', 'Tags']];
    var pop = UI.popover(picker,
      '<div class="pk-top"><input type="search" class="pk-filter" placeholder="Filter branches and tags" aria-label="Filter branches and tags" autocomplete="off" spellcheck="false">' +
      '<div class="segmented small" role="group" aria-label="Kind">' + kinds.map(function (k) {
        return '<button type="button" data-kind="' + k[0] + '" aria-pressed="' + (pick.kind === k[0]) + '">' + k[1] + '</button>';
      }).join('') + '</div></div><div class="picker-quick" role="group" aria-label="Show in graph"></div>' +
      '<div class="pk-list" role="listbox">' + pickerRows() + '</div>',
      { cls: 'picker-pop', role: 'dialog', onClose: function () { picker.setAttribute('aria-expanded', 'false'); } });
    picker.setAttribute('aria-expanded', 'true');
    var input = pop.el.querySelector('.pk-filter');
    var listEl = pop.el.querySelector('.pk-list');
    var quickEl = pop.el.querySelector('.picker-quick');
    function redraw() {
      quickEl.innerHTML = quickHtml();
      quickEl.hidden = !quickEl.innerHTML;
      listEl.innerHTML = pickerRows();
      var a = listEl.querySelector('.active');
      if (a) a.scrollIntoView({ block: 'nearest' });
    }
    quickEl.innerHTML = quickHtml();
    quickEl.hidden = !quickEl.innerHTML;
    input.focus();
    input.addEventListener('input', function () { pick.q = input.value.trim(); pick.active = pick.q ? 0 : -1; redraw(); });
    input.addEventListener('keydown', function (e) {
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        e.preventDefault();
        pick.active = Math.max(0, Math.min(pick.count - 1, pick.active + (e.key === 'ArrowDown' ? 1 : -1)));
        redraw();
      } else if (e.key === 'Enter') {
        e.preventDefault();
        var a = listEl.querySelector('.active') || listEl.querySelector('[data-idx]');
        if (!a) return;
        if (e.ctrlKey || e.metaKey) { var co = a.querySelector('[data-checkout]'); if (co) co.click(); }
        else a.click();
      }
    });
    pop.el.addEventListener('click', function (e) {
      var k = e.target.closest('[data-kind]');
      if (k) {
        pick.kind = k.dataset.kind;
        pop.el.querySelectorAll('[data-kind]').forEach(function (b) { b.setAttribute('aria-pressed', String(b === k)); });
        pick.active = pick.q ? 0 : -1;
        redraw();
        input.focus();
        return;
      }
      var v = e.target.closest('[data-scope]');
      if (v) {
        UI.closePopover();
        S.opts.scope = v.dataset.scope;
        syncControls();
        load(false);
        viewport.focus({ preventScroll: true });
        return;
      }
      refListClick(e);
    });
  }
  picker.addEventListener('click', openPicker);

  function applyMeta(meta) {
    S.meta = meta;
    S.metaGen = (S.metaGen || 0) + 1;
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
    if (FRAMED) window.parent.postMessage({ gitgraph: 'title', title: meta.repo, path: meta.path, head: head, theme: S.theme }, '*');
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

  // ------------------------------------------------ fetch, commit, push
  var fetchBtn = $('fetch'), fetchAge = $('fetch-age'), syncEl = $('sync'), fetchMenuBtn = $('fetch-menu');
  var changesBtn = $('changes'), changesCount = $('changes-count');
  var changesEl = $('changes-panel');
  var fetchedAt = null;
  var tabHidden = false; // the shell shows another tab

  function ageText(t) {
    if (!t) return 'never';
    var s = Date.now() / 1000 - t;
    return s < 60 ? 'just now' : relTime(t);
  }
  var SYNC_TITLE = {
    fetch: 'Download new commits from every remote (git fetch --all)',
    pull: 'Download the upstream branch and bring it into the current branch (git pull)',
  };
  function syncFetchAge() {
    fetchAge.textContent = ageText(fetchedAt);
    fetchBtn.title = SYNC_TITLE[prefs.syncMode] + '\nLast fetched: ' + (fetchedAt ? absTime(fetchedAt) : 'never');
  }
  // the button does what was last chosen in its menu
  function syncFetchButton() {
    $('fetch-icon').innerHTML = prefs.syncMode === 'pull' ? ICON_UI.pull : ICON_UI.fetch;
    $('fetch-text').textContent = prefs.syncMode === 'pull' ? 'Pull' : 'Fetch';
    syncFetchAge();
  }
  setInterval(function () { if (!syncEl.hidden) syncFetchAge(); }, 30000);

  var changes = new UI.ChangesPanel({
    el: changesEl,
    isHidden: function () { return tabHidden; },
    getJSON: fetchJSON,
    post: gitOp,
    toast: toast,
    diffMode: function () { return prefs.diffMode; },
    setDiffMode: function (m) { savePrefs({ diffMode: m }); },
    openFile: openFile,
    onChanged: function () { reloadAll(true); },
    onClose: function () { closeChanges(); },
    onCount: function (n, st, err) {
      if (err) { // e.g. a bare repository: there is nothing to commit
        if (err.status === 400) { changesBtn.hidden = true; syncEl.hidden = true; }
        return;
      }
      changesBtn.hidden = false;
      changesCount.hidden = !n;
      changesCount.textContent = n > 999 ? '999+' : String(n);
      changesBtn.title = n ? plural(n, 'changed file') + ': commit, push, stash or discard them' :
        (st.branch.ahead ? plural(st.branch.ahead, 'commit') + ' to push' : 'Nothing to commit');
      changesBtn.classList.toggle('quiet', !n && !st.branch.ahead && !!st.branch.upstream);
      syncEl.hidden = !st.remotes.length;
      fetchedAt = st.fetchedAt;
      syncFetchAge();
    },
  });
  function refreshStatus() {
    if (tabHidden) return Promise.resolve(null);
    return changes.refresh(false);
  }
  function openChanges() {
    if (!details.hidden) closeDetails();
    changes.open();
    schedule();
  }
  function closeChanges() {
    changes.close();
    viewport.focus({ preventScroll: true });
    schedule();
  }
  changesBtn.addEventListener('click', function () { if (changes.isOpen()) closeChanges(); else openChanges(); });

  // ------------------------------------------- panel width and full width
  // Both side panels can be dragged wider or narrower (kept in the settings) and
  // widened over the whole window (for this page only: a quick look at a long diff).
  var PANEL_MIN = 280;
  var panelOf = { detailsW: details, changesW: changesEl };
  var panelDrag = null; // the setting being dragged
  function applyPanelWidth(key) {
    var w = prefs[key];
    panelOf[key].style.flexBasis = w ? w + 'px' : '';
  }
  function setWide(panel, on) {
    panel.classList.toggle('wide', on);
    var b = panel.querySelector('[data-wide]');
    b.innerHTML = on ? ICON_UI.restore : ICON_UI.fullscreen;
    b.title = on ? 'Back to the side' : 'Full width';
    b.setAttribute('aria-label', b.title);
    b.setAttribute('aria-pressed', String(on));
    schedule();
  }
  Object.keys(panelOf).forEach(function (key) {
    var panel = panelOf[key];
    var grip = document.createElement('div');
    grip.className = 'panel-grip';
    grip.title = 'Drag to resize; double-click for the default width';
    panel.insertBefore(grip, panel.firstChild);
    setWide(panel, false);
    panel.querySelector('[data-wide]').addEventListener('click', function () { setWide(panel, !panel.classList.contains('wide')); });
    grip.addEventListener('pointerdown', function (e) {
      panelDrag = key;
      grip.classList.add('dragging');
      grip.setPointerCapture(e.pointerId);
      e.preventDefault();
    });
    grip.addEventListener('pointermove', function (e) {
      if (panelDrag !== key) return;
      var right = mainEl.getBoundingClientRect().right;
      prefs[key] = Math.round(Math.max(PANEL_MIN, Math.min(mainEl.clientWidth - 300, right - e.clientX)));
      applyPanelWidth(key);
      schedule();
    });
    function end() {
      if (panelDrag !== key) return;
      panelDrag = null;
      grip.classList.remove('dragging');
      var u = {}; u[key] = prefs[key]; savePrefs(u);
    }
    grip.addEventListener('pointerup', end);
    grip.addEventListener('pointercancel', end);
    grip.addEventListener('dblclick', function () {
      prefs[key] = null;
      applyPanelWidth(key);
      var u = {}; u[key] = null; savePrefs(u);
      schedule();
    });
  });

  var fetching = false;
  function doFetch(mode) {
    mode = mode === 'pull' || mode === 'fetch' ? mode : prefs.syncMode;
    if (fetching || syncEl.hidden) return;
    fetching = true;
    fetchBtn.classList.add('busy');
    fetchBtn.disabled = fetchMenuBtn.disabled = true;
    gitOp(mode).then(function (res) {
      fetchedAt = res.fetchedAt || Date.now() / 1000;
      syncFetchAge();
      toast(mode === 'pull' ? res.message : 'Fetched from ' + plural((changes.st && changes.st.remotes.length) || 1, 'remote'));
      reloadAll(true);
      refreshStatus();
    }, function (err) {
      UI.alert(mode === 'pull' ? 'Pull failed' : 'Fetch failed', err.message);
      if (mode === 'pull') refreshStatus(); // a pull may stop half-way (conflicts)
    }).then(function () {
      fetching = false;
      fetchBtn.classList.remove('busy');
      fetchBtn.disabled = fetchMenuBtn.disabled = false;
    });
  }
  fetchBtn.addEventListener('click', function () { doFetch(); });
  fetchMenuBtn.addEventListener('click', function () {
    if (UI.popoverOpen() && UI.popoverOpen().anchor === fetchMenuBtn) { UI.closePopover(); return; }
    var br = changes.st && changes.st.branch;
    var into = br && br.head ? 'into <b>' + esc(br.head) + '</b>' : 'into the current branch';
    var pop = UI.popover(fetchMenuBtn,
      '<div class="it" data-mode="fetch" tabindex="0" role="menuitemradio" aria-checked="' + (prefs.syncMode === 'fetch') + '">' + ICON_UI.fetch +
      '<span>Fetch<small>Download new commits from every remote</small></span></div>' +
      '<div class="it" data-mode="pull" tabindex="0" role="menuitemradio" aria-checked="' + (prefs.syncMode === 'pull') + '">' + ICON_UI.pull +
      '<span>Pull<small>Fetch the upstream and bring it ' + into + '</small></span></div>',
      { cls: 'menu sync-pop' });
    pop.el.addEventListener('click', function (e) {
      var it = e.target.closest('[data-mode]');
      if (!it) return;
      UI.closePopover();
      if (prefs.syncMode !== it.dataset.mode) {
        savePrefs({ syncMode: it.dataset.mode });
        syncFetchButton();
      }
      doFetch(it.dataset.mode);
    });
    // keyboard: arrows move, Enter or Space chooses (Escape closes, as every popover)
    var items = pop.el.querySelectorAll('[data-mode]');
    pop.el.addEventListener('keydown', function (e) {
      var i = Array.prototype.indexOf.call(items, document.activeElement);
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        e.preventDefault();
        items[(i + (e.key === 'ArrowDown' ? 1 : items.length - 1)) % items.length].focus();
      } else if ((e.key === 'Enter' || e.key === ' ') && i >= 0) {
        e.preventDefault();
        items[i].click();
      }
    });
    (pop.el.querySelector('[aria-checked="true"]') || items[0]).focus();
  });
  syncFetchButton();
  // the working tree has no change events: look when the user comes back
  window.addEventListener('focus', function () { refreshStatus(); });
  document.addEventListener('visibilitychange', function () {
    reportVisibility();
    if (!document.hidden) refreshStatus();
  });
  // a page nobody sees (another tab of the window, a minimized window) lets the
  // server stop polling the repository; it catches up as soon as it is shown
  var reportedVisible = true, visibilitySeq = 0;
  function reportVisibility() {
    var visible = !tabHidden && !document.hidden;
    if (visible === reportedVisible || SHOT) return;
    reportedVisible = visible;
    // numbered: after a quick hide/show the server keeps the newest, whatever arrives last
    postJSON('api/visibility', { page: PAGE_ID, visible: visible, seq: ++visibilitySeq }).catch(function () {
      if (visible) reportedVisible = false; // try again on the next change
    });
  }

  // -------------------------------------------------------- live updates
  var PAGE_ID = Math.random().toString(36).slice(2, 12) + Date.now().toString(36);
  var lostTimer = 0;
  var lostShown = false;
  function connectEvents() {
    if (!window.EventSource) return;
    var es = new EventSource('api/events?page=' + PAGE_ID + (FRAMED ? '&framed=1' : ''));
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
          refreshStatus();
        } else if (result === 'failed') {
          retryTimer = setTimeout(function () { changed({ data: sig }); }, 3000);
        }
      });
    }
    es.addEventListener('hello', changed);
    es.addEventListener('refs', changed);
    // another gitgraph joined this window: the shell opens it as a tab
    es.addEventListener('addtab', function (ev) {
      try { window.parent.postMessage({ gitgraph: 'addtab', url: JSON.parse(ev.data).url }, '*'); } catch (e) { /* ignore */ }
    });
    es.addEventListener('open', function () {
      // a new stream starts out "visible" on the server: say again if this page is hidden
      if (!reportedVisible) { reportedVisible = true; reportVisibility(); }
      clearTimeout(lostTimer);
      lostTimer = 0;
      if (lostShown) { lostShown = false; toastEl.hidden = true; }
    });
    es.addEventListener('error', function () {
      if (lostTimer) return; // EventSource retries every second; keep the first timer
      lostTimer = setTimeout(function () {
        lostTimer = 0;
        if (es.readyState === 1) return;
        // really gone? (a sleeping laptop or a busy server only looks like it)
        fetch('favicon.svg', { cache: 'no-store' }).then(function () { /* alive: EventSource reconnects */ }, function () {
          es.close();
          serverGone();
        });
      }, 4000);
    });
    // Tell the server this page is really going away (closed or reloaded), so
    // it can exit quickly; a dropped connection without it (discarded tab) does not.
    window.addEventListener('pagehide', function () {
      try { navigator.sendBeacon('api/bye?page=' + PAGE_ID, ''); } catch (e) { /* ignore */ }
    });
  }

  // The gitgraph process ended (its terminal was closed or Ctrl+C): its tab
  // goes away, and so does a window that only showed this repository.
  function serverGone() {
    if (FRAMED) { window.parent.postMessage({ gitgraph: 'gone' }, '*'); return; }
    try { window.close(); } catch (e) { /* not a window we may close */ }
    setTimeout(function () { // still here: a normal browser tab
      lostShown = true;
      toast('gitgraph server stopped — rerun gitgraph to reconnect', 600000);
    }, 300);
  }

  // messages from the window shell (shell.js)
  if (FRAMED) {
    window.addEventListener('message', function (e) {
      if (e.source !== window.parent || !e.data || typeof e.data !== 'object') return;
      var m = e.data;
      if (m.gitgraph === 'prefs' && m.prefs) applyPrefs(m.prefs);
      else if (m.gitgraph === 'visible') {
        tabHidden = !m.visible;
        reportVisibility();
        if (!tabHidden) { refreshStatus(); schedule(); viewport.focus({ preventScroll: true }); }
      } else if (m.gitgraph === 'focus') viewport.focus({ preventScroll: true });
    });
  }

  // ---------------------------------------------------------------- boot
  var prefsReady = fetchJSON(BOOT.prefs || 'api/prefs').then(applyPrefs, function () { /* defaults */ });
  fetchJSON(BOOT.meta || 'api/meta').then(function (meta) {
    var d = meta.defaults;
    S.opts = { order: d.order, scope: d.scope, remotes: d.remotes, tags: d.tags };
    applyMeta(meta);
    return prefsReady.then(function () {
      load(false);
      if (!SHOT) connectEvents();
      refreshStatus();
      viewport.focus({ preventScroll: true });
    });
  }).catch(function (err) {
    loadingEl.hidden = true;
    emptyEl.hidden = false;
    emptyEl.textContent = 'Could not reach the gitgraph server: ' + err.message;
  });

  // test/debug hook (used by the automated UI checks)
  window.__gitgraph = {
    state: S, select: select, selectSha: selectSha, showTooltip: showTooltip, X: X, Y: Y, render: render,
    changes: changes, openChanges: openChanges, openPicker: openPicker, prefs: prefs, refreshStatus: refreshStatus, reload: reloadAll,
    data: function () { return D; },
    dot: function (r) { // client coordinates of a commit dot
      var rect = bodyEl.getBoundingClientRect();
      return [rect.left + X(D.layout.col[r]), rect.top + Y(r)];
    },
  };
})();
