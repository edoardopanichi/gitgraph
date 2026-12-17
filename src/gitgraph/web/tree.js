/* gitgraph: changed files as a folder tree (commit details and the commit
 * panel). Folders start collapsed; a chain of folders with a single child
 * folder and no files is shown as one line ("src/main/java"). Pure functions
 * that return HTML, so they can be tested with node. */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.GitGraphTree = factory();
}(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  function esc(s) {
    return String(s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  function newDir(name, path) {
    return { name: name, path: path, dirs: [], files: [], count: 0, added: 0, deleted: 0, binary: 0, index: Object.create(null) };
  }

  // files: [{path, added, deleted, ...}] -> root folder node
  function build(files) {
    var root = newDir('', '');
    files.forEach(function (f, i) {
      var parts = String(f.path).replace(/\/+$/, '').split('/');
      var dir = root;
      var chain = [root];
      for (var k = 0; k < parts.length - 1; k++) {
        var p = (dir.path ? dir.path + '/' : '') + parts[k];
        var next = dir.index[parts[k]];
        if (!next) { next = newDir(parts[k], p); dir.index[parts[k]] = next; dir.dirs.push(next); }
        dir = next;
        chain.push(dir);
      }
      dir.files.push({ name: parts[parts.length - 1] + (f.dir ? '/' : ''), file: f, i: i });
      chain.forEach(function (d) {
        d.count++;
        d.added += f.added || 0;
        d.deleted += f.deleted || 0;
        if (f.added === null && !f.untracked) d.binary++;
      });
    });
    compact(root);
    return root;
  }

  function byName(a, b) {
    var x = a.name.toLowerCase(), y = b.name.toLowerCase();
    return x < y ? -1 : x > y ? 1 : (a.name < b.name ? -1 : a.name > b.name ? 1 : 0);
  }

  function compact(dir) {
    dir.dirs.forEach(function (d) {
      while (d.dirs.length === 1 && !d.files.length) {
        var only = d.dirs[0];
        d.name += '/' + only.name;
        d.path = only.path;
        d.dirs = only.dirs;
        d.files = only.files;
      }
      compact(d);
    });
    delete dir.index;
    dir.dirs.sort(byName);
    dir.files.sort(byName);
  }

  // every folder path, e.g. to expand all
  function dirPaths(dir, out) {
    out = out || [];
    dir.dirs.forEach(function (d) { out.push(d.path); dirPaths(d, out); });
    return out;
  }

  // indices (into the original list) of the files under a folder
  function filesUnder(dir, out) {
    out = out || [];
    dir.files.forEach(function (f) { out.push(f.i); });
    dir.dirs.forEach(function (d) { filesUnder(d, out); });
    return out;
  }

  function find(dir, path) {
    if (dir.path === path) return dir;
    for (var i = 0; i < dir.dirs.length; i++) {
      var d = dir.dirs[i];
      if (path === d.path || path.indexOf(d.path + '/') === 0) return find(d, path);
    }
    return null;
  }

  var STATUS = { A: 'added', D: 'deleted', M: 'modified', R: 'renamed', C: 'copied', T: 'type changed', U: 'conflict' };
  var CHEVRON = '<svg class="chev" viewBox="0 0 24 24" aria-hidden="true"><path d="m9 6 6 6-6 6"/></svg>';
  var FOLDER = '<svg class="fold" viewBox="0 0 24 24" aria-hidden="true"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/></svg>';

  function counts(a, d) {
    return (a ? '<span class="a">+' + a + '</span>' : '') + (d ? '<span class="d">−' + d + '</span>' : '');
  }

  function bar(a, d) {
    var tot = (a || 0) + (d || 0), blocks = 5;
    var na = tot ? Math.round(blocks * (a || 0) / tot) : 0;
    var nd = tot ? Math.min(blocks - na, Math.round(blocks * (d || 0) / tot)) : 0;
    var html = '';
    for (var i = 0; i < blocks; i++) html += '<i class="' + (i < na ? 'a' : i < na + nd ? 'd' : '') + '"></i>';
    return '<span class="bar">' + html + '</span>';
  }

  /* opts:
   *   expanded: Set of folder paths that are open
   *   checked:  Set of file indices that are ticked (null: no checkboxes)
   *   open:     index of the file whose diff is shown (-1: none)
   *   fileExtra(file, i): extra HTML after a file name (buttons)
   *   after(file, i): HTML placed under the file row (its diff)
   */
  function render(root, opts) {
    opts = opts || {};
    var out = [];
    walk(root, 0);
    return out.join('');

    function checkbox(state, attr) {
      if (!opts.checked) return '';
      return '<input type="checkbox" class="tchk" ' + attr + (state === 'all' ? ' checked' : '') +
        (state === 'some' ? ' data-mixed="1"' : '') + '>';
    }

    function dirState(d) {
      var idx = filesUnder(d), n = 0;
      idx.forEach(function (i) { if (opts.checked.has(i)) n++; });
      return { n: n, total: idx.length, state: n === 0 ? 'none' : n === idx.length ? 'all' : 'some' };
    }

    function walk(dir, depth) {
      dir.dirs.forEach(function (d) {
        var open = opts.expanded && opts.expanded.has(d.path);
        var st = opts.checked ? dirState(d) : null;
        var info = d.count + (d.count === 1 ? ' file' : ' files') + (st && st.state === 'some' ? ' · ' + st.n + ' selected' : '');
        out.push('<div class="trow tdir' + (open ? ' open' : '') + '" style="--depth:' + depth + '" data-dir="' + esc(d.path) +
          '" role="treeitem" aria-expanded="' + open + '" tabindex="0" title="' + esc(d.path) + '">' +
          checkbox(st && st.state, 'data-dir="' + esc(d.path) + '" aria-label="Select folder ' + esc(d.path) + '"') +
          CHEVRON + FOLDER + '<span class="tname"><bdi>' + esc(d.name) + '</bdi></span>' +
          '<span class="tnum"><span class="muted">' + info + (d.binary === d.count ? ' · binary' : '') + '</span>' +
          counts(d.added, d.deleted) + '</span></div>');
        if (open) walk(d, depth + 1);
      });
      dir.files.forEach(function (fe) {
        var f = fe.file, i = fe.i;
        var letter = f.untracked ? 'U' : String(f.status || 'M')[0];
        var badge = f.untracked ? '<span class="badge N" title="new, not tracked yet">N</span>'
          : '<span class="badge ' + letter + '" title="' + esc(STATUS[letter] || f.status) + '">' + esc(letter) + '</span>';
        var num = f.added === null || f.added === undefined
          ? (f.untracked ? '' : '<span class="muted">' + (f.added === null && !f.dir ? 'binary' : '') + '</span>')
          : counts(f.added, f.deleted) + bar(f.added, f.deleted);
        var label = f.from ? f.from + ' → ' + f.path : f.path;
        var isOpen = opts.open === i;
        out.push('<div class="trow tfile' + (isOpen ? ' open' : '') + (f.conflict ? ' conflict' : '') + '" style="--depth:' + depth +
          '" data-i="' + i + '" role="treeitem" tabindex="0" title="' + esc(label) + '">' +
          checkbox(opts.checked && opts.checked.has(i) ? 'all' : 'none', 'data-i="' + i + '" aria-label="Select ' + esc(f.path) + '"') +
          badge + '<span class="tname"><bdi>' + esc(f.from ? fe.name + ' ← ' + f.from : fe.name) + '</bdi></span>' +
          (f.staged && opts.checked ? '<span class="staged" title="already staged">staged</span>' : '') +
          (opts.fileExtra ? opts.fileExtra(f, i) : '') +
          '<span class="tnum">' + num + '</span></div>');
        if (isOpen && opts.after) out.push(opts.after(f, i));
      });
    }
  }

  return { build: build, render: render, dirPaths: dirPaths, filesUnder: filesUnder, find: find, esc: esc };
}));
