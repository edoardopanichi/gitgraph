/* Layout audit, evaluated inside the gitgraph page. Returns a list of problems:
 * text cut off without an ellipsis, text spilling out of its box, toolbar
 * controls overlapping, row content not vertically centred, popups outside
 * the window. */
(function () {
  var issues = [];
  var W = window.innerWidth, H = window.innerHeight;
  function shown(el) {
    var r = el.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) return false;
    for (var e = el; e && e.nodeType === 1; e = e.parentElement) {
      var cs = getComputedStyle(e);
      if (cs.display === 'none' || cs.visibility === 'hidden' || e.hidden) return false;
    }
    return true;
  }
  function name(el) {
    var cls = typeof el.className === 'string' && el.className.trim() ? '.' + el.className.trim().split(/\s+/).join('.') : '';
    return el.tagName.toLowerCase() + (el.id ? '#' + el.id : '') + cls + ' "' + (el.textContent || '').trim().slice(0, 30) + '"';
  }
  function ownText(el) {
    for (var n = el.firstChild; n; n = n.nextSibling) if (n.nodeType === 3 && n.nodeValue.trim()) return true;
    return false;
  }
  function inVerticalView(r) { return r.bottom > 0 && r.top < H; }

  // 1. text that is cut off (own box or a clipping ancestor) without an ellipsis
  var all = document.querySelectorAll('body *');
  for (var i = 0; i < all.length; i++) {
    var el = all[i];
    if (!ownText(el) || !shown(el)) continue;
    var r = el.getBoundingClientRect();
    if (!inVerticalView(r)) continue;
    var cs = getComputedStyle(el);
    var ellipsis = cs.textOverflow === 'ellipsis';
    if (el.scrollWidth > el.clientWidth + 1 && cs.overflowX !== 'visible' && !ellipsis &&
        cs.overflowX !== 'auto' && cs.overflowX !== 'scroll') {
      issues.push('text cut without ellipsis: ' + name(el));
      continue;
    }
    var clipped = false;
    for (var a = el.parentElement; a && a !== document.body; a = a.parentElement) {
      var acs = getComputedStyle(a);
      if (acs.overflowX === 'visible' && acs.overflowY === 'visible') continue;
      clipped = true;
      var ar = a.getBoundingClientRect();
      if (r.right > ar.right + 1 || r.left < ar.left - 1) {
        // an ellipsis on an ancestor that is itself the clipping box is fine
        if (!(acs.textOverflow === 'ellipsis' && a === el.parentElement)) {
          issues.push('text cut by ' + name(a).split(' ')[0] + ': ' + name(el));
        }
      }
      break;
    }
    if (!clipped && (r.right > W + 1 || r.left < -1)) issues.push('text outside the window: ' + name(el));
  }

  // 2. toolbar: controls must not overlap each other or leave the bar
  var bar = document.querySelector('.toolbar');
  var br = bar.getBoundingClientRect();
  var items = Array.prototype.filter.call(bar.querySelectorAll('.brand, .controls > *, .search, .right > *'), shown);
  for (var p = 0; p < items.length; p++) {
    var pr = items[p].getBoundingClientRect();
    if (pr.left < br.left - 1 || pr.right > br.right + 1 || pr.top < br.top - 1 || pr.bottom > br.bottom + 1) {
      issues.push('toolbar item outside the bar: ' + name(items[p]));
    }
    for (var q = p + 1; q < items.length; q++) {
      if (items[p].contains(items[q]) || items[q].contains(items[p])) continue;
      var qr = items[q].getBoundingClientRect();
      if (pr.left < qr.right - 1 && qr.left < pr.right - 1 && pr.top < qr.bottom - 1 && qr.top < pr.bottom - 1) {
        issues.push('toolbar overlap: ' + name(items[p]) + ' / ' + name(items[q]));
      }
    }
  }

  // 3. row content vertically centred in its row
  var rows = Array.prototype.filter.call(document.querySelectorAll('.rows .row'), shown);
  rows.forEach(function (row) {
    var rr = row.getBoundingClientRect();
    if (rr.top < 0 || rr.bottom > H) return;
    var mid = (rr.top + rr.bottom) / 2;
    Array.prototype.forEach.call(row.querySelectorAll('.avatar, .subject, .author, .date, .sha'), function (c) {
      if (!shown(c)) return;
      var cr = c.getBoundingClientRect();
      var cmid = (cr.top + cr.bottom) / 2;
      if (Math.abs(cmid - mid) > 1.6) issues.push('not centred in its row (' + (cmid - mid).toFixed(1) + 'px): ' + name(c));
      if (cr.height > rr.height + 0.5) issues.push('taller than its row: ' + name(c));
    });
  });

  // 3b. branch/tag labels: centred on their row, readable, inside their column
  var col = document.getElementById('labels');
  var colRect = col.getBoundingClientRect();
  Array.prototype.forEach.call(document.querySelectorAll('.ref-label'), function (label) {
    if (!shown(label)) return;
    var lr = label.getBoundingClientRect();
    if (lr.top < colRect.top || lr.bottom > colRect.bottom) return;
    var mid = (lr.top + lr.bottom) / 2;
    Array.prototype.forEach.call(label.querySelectorAll('.pill'), function (p) {
      if (!shown(p)) return;
      var pr = p.getBoundingClientRect();
      if (Math.abs((pr.top + pr.bottom) / 2 - mid) > 1.6) issues.push('label not centred on its row: ' + name(p));
      if (pr.left < colRect.left - 1) issues.push('label sticks out of the label column: ' + name(p));
    });
    Array.prototype.forEach.call(label.querySelectorAll('.pill > span'), function (s) {
      if (!shown(s.parentElement)) return;
      if (s.scrollWidth > s.clientWidth + 1 && s.clientWidth < 30) issues.push('ref name squeezed to ' + s.clientWidth + 'px: ' + name(s));
      if (s.scrollWidth > s.clientWidth + 1 && s.textContent.length <= 12) issues.push('short ref name truncated: ' + name(s));
    });
  });

  // 3c. the column header sits above the matching columns
  var head = document.querySelector('.colhead .ch-row');
  var firstRow = rows[0];
  if (head && firstRow) {
    ['subject', 'author', 'date', 'sha'].forEach(function (c) {
      var h = head.querySelector('.' + c), b = firstRow.querySelector('.' + c);
      if (!h || !b || !shown(b)) return;
      if (!shown(h)) { issues.push('column shown without a header: ' + c); return; }
      var hr = h.getBoundingClientRect(), brr = b.getBoundingClientRect();
      if (Math.abs(hr.left - brr.left) > 1 || Math.abs(hr.right - brr.right) > 1) issues.push('header not aligned with column: ' + c);
    });
  }

  // 4. floating panels stay inside the window
  ['tooltip', 'toast'].forEach(function (id) {
    var el = document.getElementById(id);
    if (!el || !shown(el)) return;
    var fr = el.getBoundingClientRect();
    if (fr.left < 0 || fr.top < 0 || fr.right > W + 1 || fr.bottom > H + 1) issues.push(id + ' outside the window');
  });
  var card = document.querySelector('.help-card');
  if (card && shown(card)) {
    var hr = card.getBoundingClientRect();
    if (hr.top < 0 || hr.bottom > H + 1 || hr.left < 0 || hr.right > W + 1) issues.push('help card outside the window');
  }

  // 5. graph canvas and rows must line up row for row
  var stage = document.getElementById('stage').getBoundingClientRect();
  var g = window.__gitgraph;
  if (g && rows.length) {
    var r0 = rows[0];
    var rowIdx = +r0.dataset.row;
    var dot = g.dot(rowIdx);
    var rr0 = r0.getBoundingClientRect();
    if (Math.abs(dot[1] - (rr0.top + rr0.bottom) / 2) > 1) issues.push('graph dot and its row are misaligned');
    if (rr0.left < stage.left) issues.push('rows start left of the stage');
  }
  return JSON.stringify(issues.filter(function (v, k, arr) { return arr.indexOf(v) === k; }));
})()
