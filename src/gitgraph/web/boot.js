/*
 * @file boot.js
 * @author Claude Code - Opus 5.5 - medium
 * @date 2026/12/17
 * @brief Starts the page's first requests (settings, metadata, the default history)
 *        before the rest of the page has loaded; app.js picks the answers up.
 */
(function (root) {
  'use strict';

  // the history request for the options (shared with app.js, so both ask for the same URL)
  function logUrl(o, meta, first) {
    var p = ['order=' + o.order];
    if (o.scope.indexOf('ref:') === 0) p.push('scope=refs', 'ref=' + encodeURIComponent(o.scope.slice(4)));
    else p.push('scope=' + o.scope);
    p.push('remotes=' + (o.remotes ? 1 : 0), 'tags=' + (o.tags ? 1 : 0));
    if (meta && meta.defaults.maxCount) p.push('max=' + meta.defaults.maxCount);
    if (first && meta) p.push('initial=' + meta.signature); // claims the walk the server started early
    return 'api/log?' + p.join('&');
  }

  var B = { logUrl: logUrl, log: null, logUrlStarted: null, logController: null, cancelled: false };
  if (root.fetch && !/[?&]shot=1/.test(root.location.search)) {
    B.prefs = root.fetch('api/prefs');
    B.meta = root.fetch('api/meta').then(function (res) {
      if (!res.ok) return res;
      // the history with the default options, asked for at once
      res.clone().json().then(function (meta) {
        if (B.cancelled) return; // app.js asked for its history itself
        var d = meta.defaults;
        var url = logUrl({ order: d.order, scope: d.scope, remotes: d.remotes, tags: d.tags }, meta, true);
        B.logController = root.AbortController ? new root.AbortController() : null;
        B.logUrlStarted = url;
        B.log = root.fetch(url, B.logController ? { signal: B.logController.signal } : {});
        B.log.catch(function () { /* app.js reports it */ });
      }, function () { /* app.js reports it */ });
      return res;
    });
  }
  root.GitGraphBoot = B;
})(this);
