/* gitgraph: one file's unified diff as HTML, inline or side by side.
 * Pure functions (tested with node). The part of a changed line that really
 * changed is highlighted: the text between the common prefix and suffix of a
 * removed line and the added line paired with it. */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.GitGraphDiff = factory();
}(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  function esc(s) {
    return String(s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  var HUNK = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@(.*)$/;

  // -> [{header, ctx, lines: [{t: ' '|'+'|'-'|'\\', text, o, n}]}]
  function parse(text) {
    var hunks = [], cur = null, o = 0, n = 0;
    var lines = String(text || '').split('\n');
    if (lines.length && lines[lines.length - 1] === '') lines.pop();
    for (var i = 0; i < lines.length; i++) {
      var ln = lines[i];
      var m = HUNK.exec(ln);
      if (m) {
        o = +m[1]; n = +m[2];
        cur = { header: ln, ctx: m[3].trim(), lines: [] };
        hunks.push(cur);
        continue;
      }
      if (ln.indexOf('diff --git ') === 0) { cur = null; continue; } // a second section (type change)
      if (!cur) continue; // "diff --git", "index", "---", "+++" lines
      var t = ln.charAt(0);
      var body = ln.slice(1);
      if (t === '+') cur.lines.push({ t: '+', text: body, o: 0, n: n++ });
      else if (t === '-') cur.lines.push({ t: '-', text: body, o: o++, n: 0 });
      else if (t === '\\') cur.lines.push({ t: '\\', text: ln, o: 0, n: 0 });
      else cur.lines.push({ t: ' ', text: body, o: o++, n: n++ });
    }
    return hunks;
  }

  function stats(hunks) {
    var a = 0, d = 0;
    hunks.forEach(function (h) { h.lines.forEach(function (l) { if (l.t === '+') a++; else if (l.t === '-') d++; }); });
    return { added: a, deleted: d };
  }

  // [prefix, changed, suffix] lengths for a pair of lines
  function isHigh(c) { return c >= 0xD800 && c <= 0xDBFF; }
  function isLow(c) { return c >= 0xDC00 && c <= 0xDFFF; }
  function changedSpan(a, b) {
    var p = 0, max = Math.min(a.length, b.length);
    while (p < max && a.charCodeAt(p) === b.charCodeAt(p)) p++;
    var s = 0;
    while (s < max - p && a.charCodeAt(a.length - 1 - s) === b.charCodeAt(b.length - 1 - s)) s++;
    // never split a surrogate pair (an emoji): move the edges out of it
    if (p > 0 && isHigh(a.charCodeAt(p - 1))) p--;
    if (s > 0 && isLow(a.charCodeAt(a.length - s))) s--;
    return [p, s];
  }

  var TAB = '    ';
  function code(text, span) {
    var t = text.replace(/\t/g, TAB);
    if (!span) return esc(t) || ' ';
    // spans are computed on the raw text: recompute on the expanded text
    var p = span[0], s = span[1];
    var mid = t.slice(p, t.length - s);
    if (!mid || (p === 0 && s === 0)) return esc(t) || ' ';
    return esc(t.slice(0, p)) + '<em>' + esc(mid) + '</em>' + esc(t.slice(t.length - s));
  }

  // within each run of removed lines followed by added lines, pair them up
  function pairRuns(lines, fn) {
    var i = 0;
    while (i < lines.length) {
      if (lines[i].t !== '-') { fn([lines[i]], null); i++; continue; }
      var dels = [], adds = [];
      while (i < lines.length && lines[i].t === '-') dels.push(lines[i++]);
      while (i < lines.length && lines[i].t === '+') adds.push(lines[i++]);
      fn(dels, adds);
    }
  }

  function spansFor(dels, adds) {
    var sd = [], sa = [];
    for (var k = 0; k < Math.max(dels.length, adds.length); k++) {
      var d = dels[k], a = adds[k];
      if (d && a && Math.abs(d.text.length - a.text.length) < 200) {
        var dt = d.text.replace(/\t/g, TAB), at = a.text.replace(/\t/g, TAB);
        var sp = changedSpan(dt, at);
        // only worth showing when most of the line stayed the same
        var keep = sp[0] + sp[1];
        if (keep >= Math.min(dt.length, at.length) * 0.4) { sd[k] = sp; sa[k] = sp; }
      }
    }
    return [sd, sa];
  }

  function hunkHead(h, cols) {
    return '<tr class="dh"><td colspan="' + cols + '">' + esc(h.header.replace(/ @@.*$/, ' @@')) +
      (h.ctx ? ' <span class="dctx">' + esc(h.ctx) + '</span>' : '') + '</td></tr>';
  }

  function inline(hunks) {
    var out = ['<table class="diff inline"><colgroup><col class="dno"><col class="dno"><col></colgroup>'];
    hunks.forEach(function (h) {
      out.push(hunkHead(h, 3));
      pairRuns(h.lines, function (dels, adds) {
        if (!adds) {
          var l = dels[0];
          if (l.t === '\\') out.push('<tr class="dn"><td></td><td></td><td>' + esc(l.text) + '</td></tr>');
          else if (l.t === '+') out.push(row('da', '', l.n, '+', code(l.text)));
          else out.push(row('', l.o, l.n, ' ', code(l.text)));
          return;
        }
        var sp = spansFor(dels, adds);
        dels.forEach(function (d, k) { out.push(row('dd', d.o, '', '-', code(d.text, sp[0][k]))); });
        adds.forEach(function (a, k) { out.push(row('da', '', a.n, '+', code(a.text, sp[1][k]))); });
      });
    });
    out.push('</table>');
    return out.join('');

    function row(cls, o, n, sign, html) {
      return '<tr' + (cls ? ' class="' + cls + '"' : '') + '><td class="no">' + o + '</td><td class="no">' + n +
        '</td><td class="code" data-sign="' + sign + '">' + html + '</td></tr>';
    }
  }

  function split(hunks) {
    var out = ['<table class="diff split"><colgroup><col class="dno"><col><col class="dno"><col></colgroup>'];
    hunks.forEach(function (h) {
      out.push(hunkHead(h, 4));
      pairRuns(h.lines, function (dels, adds) {
        if (!adds) {
          var l = dels[0];
          if (l.t === '\\') { out.push('<tr class="dn"><td></td><td colspan="3">' + esc(l.text) + '</td></tr>'); return; }
          if (l.t === '+') { out.push(side(null) + side(l, 'da') + '</tr>'); return; }
          out.push('<tr>' + cell(l.o, code(l.text), '') + cell(l.n, code(l.text), '') + '</tr>');
          return;
        }
        var sp = spansFor(dels, adds);
        for (var k = 0; k < Math.max(dels.length, adds.length); k++) {
          var d = dels[k], a = adds[k];
          out.push('<tr>' + (d ? cell(d.o, code(d.text, sp[0][k]), 'dd') : cell('', '', 'de')) +
            (a ? cell(a.n, code(a.text, sp[1][k]), 'da') : cell('', '', 'de')) + '</tr>');
        }
      });
    });
    out.push('</table>');
    return out.join('');

    function side(l, cls) {
      if (!l) return '<tr>' + cell('', '', 'de');
      return cell(l.n, code(l.text), cls);
    }
    function cell(no, html, cls) {
      return '<td class="no' + (cls ? ' ' + cls : '') + '">' + no + '</td><td class="code' + (cls ? ' ' + cls : '') + '">' + html + '</td>';
    }
  }

  // res: what api/diff or api/wdiff returned
  function render(res, mode) {
    if (res.folder) return '<div class="dmsg">An untracked folder: its files are listed once it is expanded by git (or tick it to include all of it).</div>';
    if (res.binary) return '<div class="dmsg">Binary file: no text diff.</div>';
    if (res.tooLarge) return '<div class="dmsg">This diff is too large to show here' + (res.bytes ? ' (' + Math.round(res.bytes / 1024) + ' KB)' : '') + '. Open the file instead.</div>';
    if (res.error) return '<div class="dmsg">' + esc(res.error) + '</div>';
    var hunks = parse(res.text);
    if (!hunks.length) return '<div class="dmsg">No text changes (only the file mode or an empty file).</div>';
    return mode === 'split' ? split(hunks) : inline(hunks);
  }

  return { parse: parse, stats: stats, changedSpan: changedSpan, inline: inline, split: split, render: render };
}));
