/*!
 * gal-loader.js — loads the GAL curtain only when a show actually starts.
 *
 * The home page / pet window used to load the whole staging stack (about eleven
 * scripts, plus a 7000-line action library and a 3600-line preset catalog fetched
 * with no-store) on every visit, and its timers kept running with no show at all.
 * This file is the only thing the page loads up front. On the first theater stage
 * message (same-page event, or the desktop chat window over BroadcastChannel) it
 * loads the stack in order, then hands that first message to the curtain, which
 * from then on listens for itself. With the curtain switched off nothing is loaded.
 */
(function (global) {
  'use strict';
  if (global.nekoGalLoader) return;

  var KEY_ON = 'neko.galCurtain.enabled';
  var STYLES = ['/static/gal/stage/vn-staging.css', '/static/gal/stage/vn-stage-fx.css'];
  var SCRIPTS = [
    '/static/gal/stage/param-adapter.js',
    '/static/gal/stage/vn-director.js',
    '/static/gal/stage/vn-face.js',
    '/static/gal/stage/vn-expr-adapt.js',
    '/static/gal/stage/vn-motion.js',
    '/static/gal/stage/vn-staging.js',
    '/static/gal/stage/vn-stage-fx.js',
    '/static/gal/stage/vn-actions.js',
    '/static/gal/gal-stage.js',
    '/static/gal/gal-curtain.js',
    '/static/gal/gal-mirror.js'
  ];
  // Messages that mean a show is running (a lone 'end' or 'waiting' does not start anything).
  var START_KINDS = { snapshot: 1, performance: 1, line: 1 };

  var version = '';
  try {
    var me = document.currentScript && document.currentScript.src;
    var m = me && /[?&]v=([^&]+)/.exec(me);
    version = m ? m[1] : '';
  } catch (e) { version = ''; }

  function enabled() { try { return localStorage.getItem(KEY_ON) !== 'off'; } catch (e) { return true; } }
  function withVersion(url) { return version ? url + '?v=' + encodeURIComponent(version) : url; }

  function addStyle(href) {
    var l = document.createElement('link');
    l.rel = 'stylesheet';
    l.href = withVersion(href);
    document.head.appendChild(l);
  }
  function addScript(src) {
    return new Promise(function (resolve) {
      var s = document.createElement('script');
      s.src = withVersion(src);
      s.async = false;   // keep execution order: later modules read globals set by earlier ones
      s.onload = function () { resolve(true); };
      s.onerror = function () { resolve(false); };
      document.head.appendChild(s);
    });
  }

  var loading = null, pending = [];
  function load() {
    if (loading) return loading;
    STYLES.forEach(addStyle);
    // async=false scripts run in insertion order; wait for all of them.
    loading = Promise.all(SCRIPTS.map(addScript)).then(function () { return !!global.nekoGalCurtain; });
    return loading;
  }
  // Called synchronously by gal-curtain.js as it initialises, so the queued messages are
  // handled before any message that arrives after its own listeners are in place.
  function drain() { var q = pending; pending = []; return q; }

  function onMessage(d) {
    if (!d || global.nekoGalCurtain) return;   // loaded: the curtain listens for itself
    if (!loading) {
      if (!START_KINDS[d.kind] || !enabled()) return;
      load();
    }
    pending.push(d);
  }

  global.addEventListener('neko:theater-stage', function (ev) { onMessage((ev && ev.detail) || null); });
  var stageChan = null, mirrorChan = null;
  try {
    stageChan = new BroadcastChannel('neko-gal-curtain');
    stageChan.onmessage = function (ev) {
      onMessage((ev && ev.data) || null);
      if (global.nekoGalCurtain) { stageChan.close(); stageChan = null; }
    };
  } catch (e) { stageChan = null; }
  // Desktop pet window: the theater's first mirror request also counts as a show start.
  if (global.__LANLAN_IS_ELECTRON_PET__ === true) {
    try {
      mirrorChan = new BroadcastChannel('neko-gal-mirror');
      mirrorChan.onmessage = function (ev) {
        var msg = (ev && ev.data) || {};
        if (!loading && msg.t === 'props' && msg.props && msg.props.theaterPresentation
            && msg.props.theaterPresentation.active && enabled()) {
          load().then(function () {
            if (mirrorChan) { mirrorChan.close(); mirrorChan = null; }
            // gal-mirror.js announced itself on load ('sync'): the theater resends its props.
          });
        }
      };
    } catch (e) { mirrorChan = null; }
  }

  global.nekoGalLoader = { load: load, drain: drain, loaded: function () { return !!global.nekoGalCurtain; } };
})(window);
