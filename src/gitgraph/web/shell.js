/* gitgraph window shell: a tab bar and one iframe per repository. The first
 * tab is this server's own page; later gitgraph launches join the window and
 * their pages (other ports) arrive as "addtab" messages from the first tab.
 * Frames talk to the shell with postMessage only; an iframe is never
 * navigated after it is created. */
(function () {
  'use strict';

  var tabsEl = document.getElementById('tabs');
  var framesEl = document.getElementById('frames');
  var tabs = [];
  var active = null;
  var seq = 0;
  var OPEN_URL = /^http:\/\/127\.0\.0\.1:(\d{1,5})\/open\/[A-Za-z0-9_-]{8,128}\?tab=1$/;

  function esc(s) {
    return String(s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  // follow the theme of the tabs (they share one setting)
  function applyTheme(theme) {
    if (theme === 'light' || theme === 'dark') document.documentElement.setAttribute('data-theme', theme);
  }
  try { applyTheme(localStorage.getItem('gitgraph.theme')); } catch (e) { /* ignore */ }
  if (!document.documentElement.getAttribute('data-theme')) {
    applyTheme(window.matchMedia && matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light');
  }

  function addTab(url, origin) {
    var tab = { id: ++seq, url: url, origin: origin, title: 'Loading…', path: '', head: '' };
    tab.frame = document.createElement('iframe');
    tab.frame.className = 'frame';
    tab.frame.title = 'Repository';
    tab.frame.allow = 'clipboard-write'; // other tabs are other origins (ports): Copy must still work
    tab.frame.src = url;
    tab.el = document.createElement('div');
    tab.el.className = 'tab';
    tab.el.setAttribute('role', 'tab');
    tab.el.tabIndex = -1;
    tab.el.innerHTML = '<svg class="tab-ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M6 7.2v9.6M18 10.3c0 4.2-5.5 4.4-10.3 7.4"/>' +
      '<circle cx="6" cy="5" r="2.3"/><circle cx="6" cy="19" r="2.3"/><circle cx="18" cy="8" r="2.3"/></svg>' +
      '<span class="tab-title"></span><button type="button" class="tab-close" title="Close this repository (Ctrl+W)" aria-label="Close tab">' +
      '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6 6 18"/></svg></button>';
    tab.el.addEventListener('mousedown', function (e) {
      if (e.button === 1) { e.preventDefault(); closeTab(tab); }
    });
    tab.el.addEventListener('click', function (e) {
      if (e.target.closest('.tab-close')) closeTab(tab);
      else activate(tab);
    });
    tabs.push(tab);
    tabsEl.appendChild(tab.el);
    framesEl.appendChild(tab.frame);
    label(tab);
    activate(tab);
    syncBar();
    return tab;
  }

  function label(tab) {
    tab.el.querySelector('.tab-title').textContent = tab.title;
    tab.el.title = tab.path ? tab.path + (tab.head ? '\n' + tab.head : '') : tab.title;
  }

  function post(tab, msg) {
    try { tab.frame.contentWindow.postMessage(msg, tab.origin); } catch (e) { /* not loaded yet */ }
  }

  function activate(tab) {
    if (active === tab) return;
    active = tab;
    tabs.forEach(function (t) {
      var on = t === tab;
      t.el.classList.toggle('on', on);
      t.el.setAttribute('aria-selected', String(on));
      t.frame.hidden = !on;
      post(t, { gitgraph: 'visible', visible: on });
    });
    document.title = tab.title + ' · gitgraph';
    tab.frame.focus();
    post(tab, { gitgraph: 'focus' });
  }

  function closeTab(tab) {
    var i = tabs.indexOf(tab);
    if (i < 0) return;
    tabs.splice(i, 1);
    // removing the frame unloads its page: that gitgraph process then exits
    tab.frame.remove();
    tab.el.remove();
    if (!tabs.length) { window.close(); return; }
    if (active === tab) { active = null; activate(tabs[Math.min(i, tabs.length - 1)]); }
    syncBar();
  }

  // one repository: no tab bar (it looks like a plain gitgraph window)
  function syncBar() { tabsEl.hidden = tabs.length < 2; }

  function tabOf(source) {
    for (var i = 0; i < tabs.length; i++) if (tabs[i].frame.contentWindow === source) return tabs[i];
    return null;
  }

  // only known settings with valid values are passed on to the other tabs
  function cleanPrefs(p) {
    var out = {};
    if (p.theme === 'light' || p.theme === 'dark' || p.theme === null) out.theme = p.theme;
    if (p.diffMode === 'inline' || p.diffMode === 'split') out.diffMode = p.diffMode;
    if (p.graphW === null || (typeof p.graphW === 'number' && p.graphW >= 40 && p.graphW <= 4000)) out.graphW = p.graphW;
    ['detailsW', 'changesW'].forEach(function (k) {
      if (p[k] === null || (typeof p[k] === 'number' && p[k] >= 240 && p[k] <= 4000)) out[k] = p[k];
    });
    if (p.syncMode === 'fetch' || p.syncMode === 'pull') out.syncMode = p.syncMode;
    return out;
  }

  function step(dir) {
    if (tabs.length < 2) return;
    var i = tabs.indexOf(active);
    activate(tabs[(i + dir + tabs.length) % tabs.length]);
  }

  window.addEventListener('message', function (e) {
    var tab = tabOf(e.source);
    var m = e.data;
    if (!tab || !m || typeof m !== 'object' || e.origin !== tab.origin) return;
    switch (m.gitgraph) {
      case 'title':
        tab.title = String(m.title || 'gitgraph').slice(0, 200);
        tab.path = String(m.path || '').slice(0, 2000);
        tab.head = String(m.head || '').slice(0, 300);
        label(tab);
        if (tab === active) {
          document.title = tab.title + ' · gitgraph';
          applyTheme(m.theme); // the saved theme lives on the tabs' servers, not here
        } else {
          post(tab, { gitgraph: 'visible', visible: false }); // it loaded after it was hidden
        }
        break;
      case 'addtab': {
        var match = OPEN_URL.exec(String(m.url || ''));
        if (!match || +match[1] > 65535) return;
        addTab(m.url, 'http://127.0.0.1:' + match[1]);
        break;
      }
      case 'gone':
        closeTab(tab);
        break;
      case 'prefs': // one tab changed a setting: the others follow
        if (m.prefs && typeof m.prefs === 'object') {
          var p = cleanPrefs(m.prefs);
          applyTheme(p.theme);
          tabs.forEach(function (t) { if (t !== tab) post(t, { gitgraph: 'prefs', prefs: p }); });
        }
        break;
      case 'key': // only the tab on screen has the keyboard
        if (tab === active) shortcut(String(m.key), !!m.shift);
        break;
    }
  });

  function shortcut(key, shift) {
    if (key === 'w') { if (active) closeTab(active); }
    else if (key === 'Tab') step(shift ? -1 : 1);
    else if (key === 'PageDown') step(1);
    else if (key === 'PageUp') step(-1);
    else if (/^[1-9]$/.test(key)) {
      var n = +key;
      var t = n === 9 ? tabs[tabs.length - 1] : tabs[n - 1];
      if (t) activate(t);
    }
  }

  // keys that reach the shell itself (focus on the tab bar)
  document.addEventListener('keydown', function (e) {
    var mod = e.ctrlKey || e.metaKey;
    if (e.key === 'F5' || (mod && (e.key === 'r' || e.key === 'R'))) { e.preventDefault(); return; }
    if (mod && /^(w|Tab|PageUp|PageDown|[1-9])$/.test(e.key)) { e.preventDefault(); shortcut(e.key, e.shiftKey); }
  });
  document.addEventListener('contextmenu', function (e) { e.preventDefault(); });

  // macOS has no "start maximized": fill the screen once (best effort)
  if (/Mac/.test(navigator.platform || '') && window.outerWidth < screen.availWidth - 40) {
    try { window.moveTo(0, 0); window.resizeTo(screen.availWidth, screen.availHeight); } catch (e) { /* not allowed */ }
  }

  addTab('./?framed=1', location.origin);
}());
