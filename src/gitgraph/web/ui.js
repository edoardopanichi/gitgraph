/* gitgraph UI building blocks shared by app.js: icons, one popover at a time,
 * a confirm dialog, the folder tree of changed files with per-file diffs, and
 * the panel that commits, pushes, stashes and discards working-tree changes. */
(function (root) {
  'use strict';

  var Tree = root.GitGraphTree;
  var Diff = root.GitGraphDiff;
  var esc = Tree.esc;

  function svg(d) { return '<svg viewBox="0 0 24 24" aria-hidden="true">' + d + '</svg>'; }
  var ICON = {
    // two branches, an arrow from one over to the other: "switch to this branch"
    checkout: svg('<path d="M6 8v8"/><path d="M18 16v-6a4 4 0 0 0-4-4h-3.5"/><path d="m13.5 3-3 3 3 3"/>' +
      '<circle cx="6" cy="5.5" r="2.5" fill="currentColor" stroke="none"/><circle cx="6" cy="18.5" r="2.5" fill="currentColor" stroke="none"/>' +
      '<circle cx="18" cy="18.5" r="2.5" fill="currentColor" stroke="none"/>'),
    fullscreen: svg('<path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5"/>'),
    restore: svg('<path d="M9 4v5H4M15 4v5h5M9 20v-5H4M15 20v-5h5"/>'),
    pull: svg('<path d="M12 3v12m0 0 4-4m-4 4-4-4"/><path d="M5 15v4a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-4"/>'),
    chevron: svg('<path d="m6 9 6 6 6-6"/>'),
    copy: svg('<rect x="8" y="8" width="12" height="12" rx="2"/><path d="M16 8V5a1 1 0 0 0-1-1H5a1 1 0 0 0-1 1v10a1 1 0 0 0 1 1h3"/>'),
    filter: svg('<path d="M4 6h16M7 12h10M10 18h4"/>'),
    open: svg('<path d="M14 4h6v6M20 4l-9 9"/><path d="M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5"/>'),
    fetch: svg('<path d="M12 4v11m0 0 4-4m-4 4-4-4M5 20h14"/>'),
    commit: svg('<circle cx="12" cy="12" r="3.2"/><path d="M3 12h5.8M15.2 12H21"/>'),
    push: svg('<path d="M12 20V9m0 0-4 4m4-4 4 4M5 4h14"/>'),
    stash: svg('<path d="M4 7h16v4H4z"/><path d="M6 11v7a1 1 0 0 0 1 1h10a1 1 0 0 0 1-1v-7M10 15h4"/>'),
    discard: svg('<path d="M9 14 4 9l5-5"/><path d="M4 9h10.5a5.5 5.5 0 0 1 0 11H11"/>'),
    refresh: svg('<path d="M20 11a8 8 0 1 0-2.3 5.7"/><path d="M20 4v7h-7"/>'),
    expand: svg('<path d="m7 15 5 5 5-5M7 9l5-5 5 5"/>'),
    collapse: svg('<path d="m7 20 5-5 5 5M7 4l5 5 5-5"/>'),
    close: svg('<path d="M6 6l12 12M18 6 6 18"/>'),
  };

  function plural(n, word) { return n + ' ' + word + (n === 1 ? '' : 's'); }

  // ------------------------------------------------------------ popover
  // One floating panel at a time, placed under (or above) its anchor.
  // hover: closes when the pointer has left both the anchor and the panel.
  var current = null;
  function popover(anchor, html, opts) {
    opts = opts || {};
    closePopover();
    var el = document.createElement('div');
    el.className = 'pop' + (opts.cls ? ' ' + opts.cls : '');
    el.setAttribute('role', opts.role || 'menu');
    el.innerHTML = html;
    document.body.appendChild(el);
    var state = { el: el, anchor: anchor, hover: !!opts.hover, onClose: opts.onClose, timer: 0 };
    current = state;
    place(el, anchor.getBoundingClientRect(), opts.align);
    if (state.hover) {
      var leave = function () { clearTimeout(state.timer); state.timer = setTimeout(function () { if (current === state) closePopover(); }, 220); };
      var enter = function () { clearTimeout(state.timer); };
      anchor.addEventListener('mouseleave', leave);
      anchor.addEventListener('mouseenter', enter);
      el.addEventListener('mouseleave', leave);
      el.addEventListener('mouseenter', enter);
      state.unhook = function () {
        anchor.removeEventListener('mouseleave', leave);
        anchor.removeEventListener('mouseenter', enter);
      };
    }
    return state;
  }
  function place(el, r, align) {
    var w = el.offsetWidth, h = el.offsetHeight, vw = window.innerWidth, vh = window.innerHeight;
    var x = align === 'right' ? r.right - w : r.left;
    x = Math.max(8, Math.min(vw - w - 8, x));
    var y = r.bottom + 4;
    if (y + h > vh - 8 && r.top - h - 4 > 8) y = r.top - h - 4;
    el.style.left = Math.round(x) + 'px';
    el.style.top = Math.round(Math.max(8, Math.min(y, vh - h - 8))) + 'px';
  }
  function closePopover() {
    var s = current;
    if (!s) return;
    current = null;
    clearTimeout(s.timer);
    if (s.unhook) s.unhook();
    s.el.remove();
    if (s.onClose) s.onClose();
  }
  function popoverOpen() { return current; }
  // a click anywhere else, Escape, scrolling or resizing closes it
  document.addEventListener('pointerdown', function (e) {
    if (current && !current.el.contains(e.target) && !current.anchor.contains(e.target)) closePopover();
  }, true);
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' && current) { closePopover(); e.stopPropagation(); e.preventDefault(); }
  }, true);
  window.addEventListener('resize', closePopover);
  document.addEventListener('wheel', function (e) { if (current && !current.el.contains(e.target)) closePopover(); }, { passive: true, capture: true });

  // ------------------------------------------------------------ dialog
  // resolves to true (confirmed) or false
  function confirmDialog(o) {
    return new Promise(function (resolve) {
      var back = document.createElement('div');
      back.className = 'overlay';
      back.innerHTML = '<div class="dialog" role="alertdialog" aria-modal="true" aria-labelledby="dlg-title">' +
        '<h2 id="dlg-title">' + esc(o.title) + '</h2><div class="dialog-body">' + o.html + '</div>' +
        '<div class="dialog-actions">' + (o.cancel === false ? '' : '<button type="button" class="btn" data-act="no">' + esc(o.cancel || 'Cancel') + '</button>') +
        '<button type="button" class="btn ' + (o.danger ? 'danger' : 'pri') + '" data-act="yes">' + esc(o.ok || 'OK') + '</button></div></div>';
      document.body.appendChild(back);
      var prev = document.activeElement;
      // the safe choice has the focus
      var first = back.querySelector('[data-act="no"]') || back.querySelector('[data-act="yes"]');
      first.focus();
      function done(v) {
        back.remove();
        document.removeEventListener('keydown', key, true);
        if (prev && prev.focus) prev.focus({ preventScroll: true });
        resolve(v);
      }
      function key(e) {
        if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); done(false); }
        else if (e.key === 'Tab') { // keep the focus inside
          var bs = back.querySelectorAll('button');
          var i = Array.prototype.indexOf.call(bs, document.activeElement);
          e.preventDefault();
          bs[(i + (e.shiftKey ? bs.length - 1 : 1)) % bs.length].focus();
        } else e.stopPropagation();
      }
      document.addEventListener('keydown', key, true);
      back.addEventListener('click', function (e) {
        var b = e.target.closest('[data-act]');
        if (b) done(b.dataset.act === 'yes');
        else if (e.target === back) done(false);
      });
    });
  }
  function alertDialog(title, message) {
    return confirmDialog({ title: title, html: '<pre class="dialog-msg">' + esc(message) + '</pre>', ok: 'OK', cancel: false });
  }

  // ------------------------------------------------------------ file tree
  /* A folder tree of files with an optional checkbox per file and folder and
   * the diff of one file shown under it.
   * o: { checkable, checkNew, getDiff(file) -> Promise, diffMode() , setDiffMode(m),
   *      openFile(file), onCheck(), canOpen(file) } */
  function FileTree(el, o) {
    this.el = el;
    this.o = o;
    this.files = [];
    this.root = Tree.build([]);
    this.expanded = new Set();
    this.checked = new Set(); // paths
    this.known = new Set();
    this.openPath = null;
    this.diffs = new Map();
    this.locked = false; // every file is part of the operation (merge in progress)
    var self = this;
    el.setAttribute('role', 'tree');
    el.addEventListener('click', function (e) { self.click(e); });
    el.addEventListener('keydown', function (e) {
      var row = e.target.closest && e.target.closest('.trow');
      if (!row || e.target !== row) return;
      if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); row.click(); }
      else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        e.preventDefault();
        var rows = Array.prototype.slice.call(el.querySelectorAll('.trow'));
        var next = rows[rows.indexOf(row) + (e.key === 'ArrowDown' ? 1 : -1)];
        if (next) next.focus();
      } else if ((e.key === 'ArrowRight' || e.key === 'ArrowLeft') && row.dataset.dir !== undefined) {
        e.preventDefault();
        var open = self.expanded.has(row.dataset.dir);
        if ((e.key === 'ArrowRight') !== open) self.toggleDir(row.dataset.dir, true);
      }
    });
  }
  FileTree.prototype.setFiles = function (files) {
    var self = this;
    var paths = new Set(files.map(function (f) { return f.path; }));
    if (this.o.checkable) {
      files.forEach(function (f) {
        if (!self.known.has(f.path) && self.o.checkNew) self.checked.add(f.path);
      });
      this.checked.forEach(function (p) { if (!paths.has(p)) self.checked.delete(p); });
    }
    this.known = paths;
    if (this.openPath !== null && !paths.has(this.openPath)) this.openPath = null;
    this.files = files;
    this.root = Tree.build(files);
    // a list with one folder: show what is inside it straight away
    if (this.root.dirs.length === 1 && !this.root.files.length && this.expanded.size === 0 && files.length <= 30) {
      this.expanded.add(this.root.dirs[0].path);
    }
    this.render();
  };
  FileTree.prototype.reset = function () {
    this.expanded = new Set(); this.checked = new Set(); this.known = new Set(); this.openPath = null; this.diffs = new Map();
  };
  FileTree.prototype.indexChecked = function () {
    var out = new Set(), self = this;
    this.files.forEach(function (f, i) { if (self.checked.has(f.path)) out.add(i); });
    return out;
  };
  FileTree.prototype.render = function () {
    var self = this;
    var openI = -1;
    this.files.forEach(function (f, i) { if (f.path === self.openPath) openI = i; });
    var scroll = this.el.scrollTop;
    this.el.innerHTML = Tree.render(this.root, {
      expanded: this.expanded,
      checked: this.o.checkable ? this.indexChecked() : null,
      open: openI,
      fileExtra: function (f) {
        if (self.o.canOpen && !self.o.canOpen(f)) return '';
        return '<button type="button" class="icon-btn tiny topen" data-open="1" title="Open in your editor or default app" aria-label="Open file">' + ICON.open + '</button>';
      },
      after: function (f) {
        var mode = self.o.diffMode();
        return '<div class="tdiff"><div class="tdiff-bar"><div class="segmented small" role="group" aria-label="Diff layout">' +
          '<button type="button" data-mode="inline" aria-pressed="' + (mode === 'inline') + '">Inline</button>' +
          '<button type="button" data-mode="split" aria-pressed="' + (mode === 'split') + '">Split</button></div>' +
          '<span class="tdiff-path" title="' + esc(f.path) + '"><bdi>' + esc(f.path) + '</bdi></span></div>' +
          '<div class="tdiff-body"><div class="dmsg">Loading…</div></div></div>';
      },
    });
    this.el.querySelectorAll('[data-mixed]').forEach(function (c) { c.indeterminate = true; });
    if (this.locked) this.el.querySelectorAll('.tchk').forEach(function (c) { c.disabled = true; });
    this.el.scrollTop = scroll;
    if (openI >= 0) this.loadDiff(this.files[openI]);
  };
  FileTree.prototype.loadDiff = function (f) {
    var self = this, key = f.path;
    var p = this.diffs.get(key);
    if (!p) {
      p = this.o.getDiff(f);
      this.diffs.set(key, p);
      p.catch(function () { self.diffs.delete(key); });
    }
    p.then(function (res) { fill(Diff.render(res, self.o.diffMode())); },
      function (err) { fill('<div class="dmsg">' + esc(err.message) + '</div>'); });
    function fill(html) {
      if (self.openPath !== key) return;
      var body = self.el.querySelector('.tdiff-body');
      if (body) body.innerHTML = html;
    }
  };
  FileTree.prototype.toggleDir = function (path, focus) {
    if (this.expanded.has(path)) this.expanded.delete(path); else this.expanded.add(path);
    this.render();
    if (focus) {
      var row = this.el.querySelector('.tdir[data-dir="' + cssEsc(path) + '"]');
      if (row) row.focus();
    }
  };
  FileTree.prototype.expandAll = function (on) {
    this.expanded = on ? new Set(Tree.dirPaths(this.root)) : new Set();
    this.render();
  };
  FileTree.prototype.setChecked = function (paths, on) {
    var self = this;
    paths.forEach(function (p) { if (on) self.checked.add(p); else self.checked.delete(p); });
    this.render();
    if (this.o.onCheck) this.o.onCheck();
  };
  FileTree.prototype.selectedPaths = function () {
    var self = this;
    return this.files.filter(function (f) { return self.checked.has(f.path); }).map(function (f) { return f.path; });
  };
  FileTree.prototype.click = function (e) {
    var self = this, t = e.target;
    var mode = t.closest('[data-mode]');
    if (mode) {
      this.o.setDiffMode(mode.dataset.mode);
      this.render();
      return;
    }
    if (t.closest('.tdiff')) return;
    var row = t.closest('.trow');
    if (!row) return;
    if (t.classList.contains('tchk')) {
      if (row.dataset.dir !== undefined) {
        var d = Tree.find(this.root, row.dataset.dir);
        var under = d ? Tree.filesUnder(d).map(function (i) { return self.files[i].path; }) : [];
        this.setChecked(under, t.checked);
      } else {
        this.setChecked([this.files[+row.dataset.i].path], t.checked);
      }
      return;
    }
    if (t.closest('[data-open]')) { this.o.openFile(this.files[+row.dataset.i]); return; }
    if (row.dataset.dir !== undefined) { this.toggleDir(row.dataset.dir, true); return; }
    var f = this.files[+row.dataset.i];
    this.openPath = this.openPath === f.path ? null : f.path;
    this.render();
    var again = this.el.querySelector('.tfile[data-i="' + row.dataset.i + '"]');
    if (again) again.focus({ preventScroll: true });
  };

  function cssEsc(s) { return window.CSS && CSS.escape ? CSS.escape(s) : String(s).replace(/["\\]/g, '\\$&'); }

  // ------------------------------------------------------------ changes panel
  /* deps: { el, getJSON(url), post(op, body), toast(msg, ms), diffMode(), setDiffMode(m),
   *         openFile(path), onChanged(), onClose(), onCount(n, status) } */
  function ChangesPanel(deps) {
    var self = this;
    this.d = deps;
    this.st = null;
    this.sig = '';
    this.busy = null;
    this.timer = 0;
    var el = deps.el;
    el.innerHTML =
      '<div class="details-head"><span class="details-title">Changes</span>' +
      '<span class="ch-branch"></span>' +
      '<span class="spacer-flex"></span>' +
      '<button type="button" class="icon-btn" data-act="refresh" title="Refresh the list" aria-label="Refresh">' + ICON.refresh + '</button>' +
      '<button type="button" class="icon-btn" data-wide title="Full width" aria-label="Full width" aria-pressed="false"></button>' +
      '<button type="button" class="icon-btn" data-act="close" title="Close (Esc)" aria-label="Close changes">' + ICON.close + '</button></div>' +
      '<div class="ch-scroll">' +
      '<div class="ch-alert" role="alert" hidden></div>' +
      '<div class="ch-note" hidden></div>' +
      '<div class="files-head ch-head"><label class="ch-all"><input type="checkbox" aria-label="Select all changes"><span>Changes</span></label>' +
      '<span class="ch-count"></span>' +
      '<button type="button" class="icon-btn tiny" data-act="expand" title="Expand all folders" aria-label="Expand all">' + ICON.expand + '</button>' +
      '<button type="button" class="icon-btn tiny" data-act="collapse" title="Collapse all folders" aria-label="Collapse all">' + ICON.collapse + '</button></div>' +
      '<div class="tree ch-tree"></div>' +
      '<div class="ch-empty" hidden>Nothing to commit: the working tree is clean.</div>' +
      '</div>' +
      '<div class="ch-compose">' +
      '<div class="ch-msgwrap"><textarea class="ch-msg" rows="5" spellcheck="true" aria-label="Commit message" placeholder="Title of the change&#10;&#10;Body (optional): why, after a blank line"></textarea>' +
      '<span class="ch-counter" title="Length of the title (the first paragraph); keep it under 72"></span></div>' +
      '<div class="ch-actions">' +
      '<button type="button" class="btn" data-act="stash" title="Put the selected changes away (git stash)">' + ICON.stash + 'Stash</button>' +
      '<button type="button" class="btn danger-ghost" data-act="discard" title="Throw the selected changes away">' + ICON.discard + 'Discard…</button>' +
      '<span class="spacer-flex"></span>' +
      '<button type="button" class="btn" data-act="commit" title="Commit the selected files (Ctrl+Enter)">' + ICON.commit + 'Commit</button>' +
      '<button type="button" class="btn pri" data-act="primary"></button>' +
      '</div></div>';
    this.q = function (s) { return el.querySelector(s); };
    this.msg = this.q('.ch-msg');
    this.tree = new FileTree(this.q('.ch-tree'), {
      checkable: true, checkNew: true,
      getDiff: function (f) {
        try { return deps.getJSON('api/wdiff?path=' + encodeURIComponent(f.path)); }
        catch (e) { return Promise.reject(new Error('This file name is not valid text; use git in a terminal.')); }
      },
      diffMode: deps.diffMode, setDiffMode: deps.setDiffMode,
      canOpen: function (f) { return f.status !== 'D' && !f.dir; },
      openFile: function (f) { deps.openFile(f.path); },
      onCheck: function () { self.sync(); },
    });
    if (/Mac/.test(navigator.platform || '')) this.q('[data-act="commit"]').title = 'Commit the selected files (⌘Enter)';
    el.addEventListener('click', function (e) {
      var b = e.target.closest('[data-act]');
      if (!b || b.disabled) return;
      var act = b.dataset.act;
      if (act === 'close') deps.onClose();
      else if (act === 'refresh') self.refresh(true);
      else if (act === 'expand') self.tree.expandAll(true);
      else if (act === 'collapse') self.tree.expandAll(false);
      else if (act === 'commit') self.commit(false);
      else if (act === 'primary') self.primary();
      else if (act === 'stash') self.stash();
      else if (act === 'discard') self.discard();
    });
    this.q('.ch-all input').addEventListener('change', function (e) {
      self.tree.setChecked(self.tree.files.map(function (f) { return f.path; }), e.target.checked);
    });
    this.msg.addEventListener('input', function () { self.sync(); });
    this.msg.addEventListener('keydown', function (e) {
      if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); self.commit(false); }
    });
  }

  ChangesPanel.prototype.open = function () {
    this.d.el.hidden = false;
    this.refresh(true);
    var self = this;
    clearInterval(this.timer);
    // the working tree has no change notifications: look again while the panel is open
    this.timer = setInterval(function () {
      // one request at a time, and none while this page is not on screen
      if (!document.hidden && !self.busy && !self.pending && !(self.d.isHidden && self.d.isHidden())) self.refresh(false);
    }, 3000);
    setTimeout(function () { if (!self.msg.value) self.msg.focus({ preventScroll: true }); }, 0);
  };
  ChangesPanel.prototype.close = function () {
    clearInterval(this.timer);
    this.d.el.hidden = true;
  };
  ChangesPanel.prototype.isOpen = function () { return !this.d.el.hidden; };

  // returns the status (or null); updates the panel only when something changed
  ChangesPanel.prototype.refresh = function (force) {
    var self = this;
    var my = (this.gen = (this.gen || 0) + 1);
    this.pending = true;
    var done = function () { if (my === self.gen) self.pending = false; };
    return this.d.getJSON('api/status').then(function (st) {
      done();
      if (my !== self.gen) return st;
      self.st = st;
      var changes = st.files.length;
      self.d.onCount(changes, st);
      if (!self.isOpen()) return st;
      var sig = JSON.stringify(st.files) + '|' + JSON.stringify(st.branch) + st.inProgress + st.remotes.join();
      if (force || sig !== self.sig) {
        self.sig = sig;
        self.tree.diffs = new Map(); // contents may have changed
        self.tree.locked = !st.partialAllowed;
        if (self.tree.locked) st.files.forEach(function (f) { self.tree.checked.add(f.path); });
        self.tree.setFiles(st.files);
        self.sync();
      }
      return st;
    }, function (err) {
      done();
      if (my !== self.gen) return null;
      self.d.onCount(0, null, err);
      if (self.isOpen()) self.alert(err.message);
      return null;
    });
  };

  ChangesPanel.prototype.alert = function (msg, kind) {
    var a = this.q('.ch-alert');
    a.hidden = !msg;
    a.className = 'ch-alert' + (kind ? ' ' + kind : '');
    a.textContent = msg || '';
  };

  function titleOf(msg) {
    var para = String(msg).replace(/^\s+/, '').split(/\n[ \t]*\n/)[0] || '';
    return para.replace(/\s*\n\s*/g, ' ').trim();
  }

  // enable and label the buttons for the current state
  ChangesPanel.prototype.sync = function () {
    var st = this.st;
    if (!st) return;
    var br = st.branch, q = this.q;
    var n = this.tree.files.length, sel = this.tree.selectedPaths().length;
    var title = titleOf(this.msg.value);
    var counter = q('.ch-counter');
    counter.textContent = title.length ? title.length + '/72' : '';
    counter.classList.toggle('warn', title.length > 72);

    var all = q('.ch-all input');
    all.checked = n > 0 && sel === n;
    all.indeterminate = sel > 0 && sel < n;
    all.disabled = !n || this.tree.locked;
    q('.ch-count').textContent = n ? (sel === n ? 'all ' + n + ' selected' : sel + ' of ' + n + ' selected') : '';
    q('.ch-head').hidden = !n;
    q('.ch-empty').hidden = !!n;

    var bits = [];
    if (br.head) bits.push('<span class="mono">⎇ ' + esc(br.head) + '</span>');
    else bits.push('<span class="mono">detached HEAD</span>');
    if (br.upstream) {
      if (br.ahead) bits.push('<span title="Commits not pushed yet">' + br.ahead + ' ahead</span>');
      if (br.behind) bits.push('<span class="warn-text" title="Commits on ' + esc(br.upstream) + ' that you do not have: fetch and merge before pushing">' + br.behind + ' behind</span>');
    } else if (br.head && st.remotes.length) bits.push('<span class="warn-text">not on a remote yet</span>');
    q('.ch-branch').innerHTML = bits.join(' · ');

    var note = '';
    if (st.inProgress === 'rebase') note = 'A rebase is in progress: finish or undo it in a terminal (git rebase --continue or --abort).';
    else if (st.inProgress) note = 'A ' + st.inProgress + ' is in progress: commit all files to conclude it, or undo it in a terminal (git ' + st.inProgress + ' --abort).';
    else if (!st.partialAllowed) note = 'There are conflicts: resolve them, then commit all files.';
    if (st.foldedUntracked) note += (note ? ' ' : '') + 'Many new files: untracked folders are listed as one entry.';
    q('.ch-note').hidden = !note;
    q('.ch-note').textContent = note;

    var canPush = !!br.head && !!br.oid && st.remotes.length > 0;
    var publish = canPush && !br.upstream;
    var busy = !!this.busy;
    var hasMsg = title.length > 0;
    var primary = q('[data-act="primary"]'), commit = q('[data-act="commit"]');
    var commitOk = sel > 0 && hasMsg && !busy;
    if (sel > 0 || !canPush || !(publish || br.ahead)) {
      // committing comes first; pushing is folded into the main button
      commit.hidden = !canPush;
      commit.disabled = !commitOk;
      primary.innerHTML = canPush ? ICON.push + (publish ? 'Commit &amp; Publish' : 'Commit &amp; Push') : ICON.commit + 'Commit';
      primary.dataset.mode = canPush ? 'commit-push' : 'commit';
      primary.disabled = !commitOk;
      primary.title = !sel ? 'Select the files to commit' : !hasMsg ? 'Write a commit message first'
        : publish ? 'Commit, then publish ' + br.head + ' to ' + (st.remotes.indexOf('origin') >= 0 ? 'origin' : st.remotes[0])
          : canPush ? 'Commit, then push to ' + br.upstream : 'Commit the selected files (Ctrl+Enter)';
    } else {
      commit.hidden = true;
      primary.innerHTML = ICON.push + (publish ? 'Publish ' + esc(br.head) : 'Push ' + br.ahead);
      primary.dataset.mode = 'push';
      primary.disabled = busy;
      primary.title = publish ? 'Create ' + br.head + ' on the remote and track it (git push -u)' : 'Push ' + plural(br.ahead, 'commit') + ' to ' + br.upstream;
    }
    var stash = q('[data-act="stash"]'), discard = q('[data-act="discard"]');
    stash.disabled = busy || !sel || !br.oid || !!st.inProgress;
    discard.disabled = busy || !sel || !br.oid || !!st.inProgress;
    this.msg.disabled = busy;
    if (busy) {
      var b = q('[data-act="' + this.busy + '"]');
      if (b) b.classList.add('busy');
    } else {
      this.d.el.querySelectorAll('.busy').forEach(function (x) { x.classList.remove('busy'); });
    }
  };

  ChangesPanel.prototype.run = function (button, op, body) {
    var self = this;
    this.busy = button;
    this.alert('');
    this.sync();
    return this.d.post(op, body || {}).then(function (res) {
      self.busy = null;
      return res;
    }, function (err) {
      self.busy = null;
      self.alert(err.message);
      self.refresh(true);
      throw err;
    });
  };

  ChangesPanel.prototype.selection = function () {
    return { selected: this.tree.selectedPaths(), seen: this.tree.files.map(function (f) { return f.path; }) };
  };

  ChangesPanel.prototype.commit = function (push) {
    var self = this;
    if (this.busy || !this.st) return Promise.resolve();
    var sel = this.selection();
    if (!sel.selected.length) { this.alert('Select the files to commit.'); return Promise.resolve(); }
    if (!titleOf(this.msg.value)) { this.alert('Write a commit message first.'); this.msg.focus(); return Promise.resolve(); }
    var body = { selected: sel.selected, seen: sel.seen, message: this.msg.value };
    var picked = new Set(sel.selected);
    var conflicted = this.tree.files.filter(function (f) { return f.conflict && picked.has(f.path); });
    var ask = !conflicted.length ? Promise.resolve(true) : confirmDialog({
      title: 'Commit ' + plural(conflicted.length, 'file') + ' that had conflicts?',
      html: '<p>Make sure the conflicts are resolved (no <code>&lt;&lt;&lt;&lt;&lt;&lt;&lt;</code> markers left) in:</p><ul class="dialog-list">' +
        conflicted.slice(0, 8).map(function (f) { return '<li><bdi>' + esc(f.path) + '</bdi></li>'; }).join('') + '</ul>',
      ok: 'Commit'
    });
    return ask.then(function (yes) {
      if (!yes) return;
      return self.doCommit(push, body);
    });
  };
  ChangesPanel.prototype.doCommit = function (push, body) {
    var self = this;
    return this.run(push ? 'primary' : 'commit', 'commit', body).then(function (res) {
      self.msg.value = '';
      self.d.toast(res.message);
      self.d.onChanged();
      if (!push) return self.refresh(true);
      return self.push(true);
    }, function () {});
  };

  ChangesPanel.prototype.push = function (afterCommit) {
    var self = this;
    return this.run('primary', 'push').then(function (res) {
      self.d.toast(res.message, 3000);
      self.d.onChanged();
      return self.refresh(true);
    }, function (err) {
      if (afterCommit) self.alert('Committed, but the push failed: ' + err.message);
    });
  };

  ChangesPanel.prototype.primary = function () {
    var mode = this.q('[data-act="primary"]').dataset.mode;
    if (mode === 'push') return this.push(false);
    return this.commit(mode === 'commit-push');
  };

  ChangesPanel.prototype.stash = function () {
    var self = this;
    var sel = this.selection();
    if (!sel.selected.length || this.busy) return Promise.resolve();
    return this.run('stash', 'stash', { selected: sel.selected, seen: sel.seen }).then(function (res) {
      self.d.toast(res.message + ' (git stash pop brings them back)', 4000);
      self.d.onChanged();
      return self.refresh(true);
    }, function () {});
  };

  ChangesPanel.prototype.discard = function () {
    var self = this;
    var sel = this.selection();
    if (!sel.selected.length || this.busy) return Promise.resolve();
    var byPath = new Map(this.tree.files.map(function (f) { return [f.path, f]; }));
    var chosen = sel.selected.map(function (p) { return byPath.get(p); });
    var fresh = chosen.filter(function (f) { return f.untracked || (f.status === 'A' && !f.conflict && !f.alsoUntracked); }).length;
    var list = chosen.slice(0, 8).map(function (f) { return '<li><bdi>' + esc(f.path) + '</bdi></li>'; }).join('') +
      (chosen.length > 8 ? '<li class="muted">… and ' + (chosen.length - 8) + ' more</li>' : '');
    return confirmDialog({
      title: 'Discard ' + plural(chosen.length, 'change') + '?',
      html: '<p>The selected files go back to how they are in the last commit. This cannot be undone.' +
        (fresh ? ' <b>' + plural(fresh, 'new file') + ' will be deleted.</b>' : '') + '</p><ul class="dialog-list">' + list + '</ul>',
      ok: 'Discard ' + plural(chosen.length, 'file'), danger: true,
    }).then(function (yes) {
      if (!yes) return;
      return self.run('discard', 'discard', { selected: sel.selected, seen: sel.seen }).then(function (res) {
        self.d.toast(res.message);
        self.d.onChanged();
        return self.refresh(true);
      }, function () {});
    });
  };

  root.GitGraphUI = {
    ICON: ICON, popover: popover, closePopover: closePopover, popoverOpen: popoverOpen,
    confirm: confirmDialog, alert: alertDialog, FileTree: FileTree, ChangesPanel: ChangesPanel, titleOf: titleOf,
  };
}(window));
