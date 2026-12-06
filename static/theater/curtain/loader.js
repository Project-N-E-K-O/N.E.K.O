/*!
 * loader.js — loads the theater's curtain only when a show actually starts.
 *
 * Part of the built-in theater (static/theater/curtain/): the curtain adds a backdrop, CG and
 * desktop staging to the Numeric v2 theater; app-theater-runtime.js drives it.
 *
 * The home page / pet window used to load the whole staging stack (about eleven
 * scripts plus the action library and the effect presets) on every visit, and its
 * timers kept running with no show at all. Those JSON files are now fetched by the
 * stage modules with the same ?v= version as their scripts and normal caching.
 * This file is the only thing the page loads up front. On the first theater stage
 * message (same-page event, or the desktop chat window over BroadcastChannel) it
 * loads the stack in order, then hands that first message to the curtain, which
 * from then on listens for itself. With the curtain switched off nothing is loaded.
 *
 * The desktop chat window (where the theater itself runs) includes this file with
 * data-gal-role="theater": there it opens no channel and, on the first stage message
 * of its own theater, loads only curtain.js (heartbeat / narration state / end
 * requests for the pet window); the staging stack is never loaded in that window.
 */
(function (global) {
  'use strict';
  if (global.nekoGalLoader) return;

  var KEY_ON = 'neko.galCurtain.enabled';
  var STYLES = ['/static/theater/curtain/vn/vn-staging.css', '/static/theater/curtain/vn/vn-stage-fx.css'];
  var SCRIPTS = [
    '/static/theater/curtain/vn/param-adapter.js',
    '/static/theater/curtain/vn/vn-director.js',
    '/static/theater/curtain/vn/vn-face.js',
    '/static/theater/curtain/vn/vn-expr-adapt.js',
    '/static/theater/curtain/vn/vn-motion.js',
    '/static/theater/curtain/vn/vn-staging.js',
    '/static/theater/curtain/vn/vn-stage-fx.js',
    '/static/theater/curtain/vn/vn-actions.js',
    '/static/theater/curtain/stage.js',
    '/static/theater/curtain/curtain.js',
    '/static/theater/curtain/mirror.js'
  ];
  // Messages that mean a show is running (a lone 'end' or 'waiting' does not start anything).
  var START_KINDS = { snapshot: 1, performance: 1, line: 1 };

  // Every lazily loaded file carries the page's static asset version (the ?v= of this script);
  // the server folds static/theater/curtain/** into that fingerprint (pages_router.py).
  var version = '', role = '';
  try {
    var cur = document.currentScript;
    var me = cur && cur.src;
    var m = me && /[?&]v=([^&]+)/.exec(me);
    version = m ? m[1] : '';
    role = (cur && typeof cur.getAttribute === 'function' && cur.getAttribute('data-gal-role')) || '';
  } catch (e) { version = ''; }
  var THEATER_SIDE = role === 'theater';
  if (THEATER_SIDE) { STYLES = []; SCRIPTS = ['/static/theater/curtain/curtain.js']; }

  function enabled() { try { return localStorage.getItem(KEY_ON) !== 'off'; } catch (e) { return true; } }
  function withVersion(url) { return version ? url + '?v=' + encodeURIComponent(version) : url; }

  function addStyle(href) {
    var l = document.createElement('link');
    l.rel = 'stylesheet';
    l.href = withVersion(href);
    document.head.appendChild(l);
  }
  // Scripts that already ran: a retry after a failed batch only adds the ones that failed
  // (running a module twice would register its listeners twice).
  var loaded = {};
  function addScript(src) {
    if (loaded[src]) return Promise.resolve(true);
    return new Promise(function (resolve) {
      var s = document.createElement('script');
      s.src = withVersion(src);
      s.async = false;   // keep execution order: later modules read globals set by earlier ones
      s.onload = function () { loaded[src] = true; resolve(true); };
      s.onerror = function () { if (s.parentNode) s.parentNode.removeChild(s); resolve(false); };
      document.head.appendChild(s);
    });
  }

  var loading = null, pending = [], styled = false, complete = false;
  // The running show's context, kept across a failed load so a retry started by a later line
  // still opens the curtain on the right show: its latest snapshot (which session / story)
  // and its latest performance (the scene). Updated by every message, also while loading;
  // an 'end' clears it and another session's snapshot replaces it.
  var CONTEXT_KINDS = { snapshot: 1, performance: 1 };
  var ctx = { snapshot: null, performance: null };
  function track(d) {
    var sid = d.sessionId || '';
    var cur = (ctx.snapshot && ctx.snapshot.sessionId) || (ctx.performance && ctx.performance.sessionId) || '';
    if (d.kind === 'end') {
      // Same rule as curtain.js: an end naming another session leaves this show's context;
      // an end without a session id (older sender) clears it.
      if (!sid || !cur || sid === cur) { ctx.snapshot = null; ctx.performance = null; }
      return;
    }
    // Any message of another session means that show is no longer the one on stage.
    if (sid && cur && sid !== cur) { ctx.snapshot = null; ctx.performance = null; }
    if (d.kind === 'snapshot') ctx.snapshot = d;
    else if (d.kind === 'performance') ctx.performance = d;
  }
  function context() {
    var out = [];
    if (ctx.snapshot) out.push(ctx.snapshot);
    if (ctx.performance) out.push(ctx.performance);
    return out;
  }
  function load() {
    if (loading) return loading;
    if (!styled) { styled = true; STYLES.forEach(addStyle); }
    // async=false scripts run in insertion order; wait for all of them.
    loading = Promise.all(SCRIPTS.map(addScript)).then(function (results) {
      var all = results.every(Boolean);
      if (all) { complete = true; return true; }
      failures += 1;
      // A script failed (network blip, server restarting): let the next show-start message
      // try again (only the scripts that failed are added again). The show's own context is
      // kept for that retry; everything else queued is dropped instead of queueing forever.
      loading = null;
      // The curtain listens for itself already; otherwise only the current show's context.
      pending = global.nekoGalCurtain ? [] : context();
      return !!global.nekoGalCurtain;
    });
    return loading;
  }
  // Called synchronously by curtain.js as it initialises, so the queued messages are
  // handled before any message that arrives after its own listeners are in place.
  function drain() { var q = pending; pending = []; return q; }

  // A module that keeps failing (e.g. a 404) is not re-requested on every line: after
  // MAX_LINE_RETRIES failed loads only a snapshot / performance starts another attempt.
  var failures = 0, MAX_LINE_RETRIES = 3;
  function mayRetry(d) { return START_KINDS[d.kind] && (CONTEXT_KINDS[d.kind] || failures < MAX_LINE_RETRIES) && enabled(); }
  function onMessage(d) {
    if (!d || complete) return;   // everything loaded: the curtain listens for itself
    if (global.nekoGalCurtain) {
      // The curtain is up but another module (e.g. mirror.js) failed: retry it on the next
      // show-start message; the curtain handles the message itself, so nothing is queued.
      if (!loading && mayRetry(d)) load();
      return;
    }
    track(d);
    if (!loading) {
      // The show ended, or another show replaced it: the kept context no longer applies.
      pending = context();
      if (!mayRetry(d)) return;
      load();
      if (CONTEXT_KINDS[d.kind]) return;   // already in the context just queued
    }
    pending.push(d);
  }

  global.addEventListener('neko:theater-stage', function (ev) { onMessage((ev && ev.detail) || null); });
  var stageChan = null;
  // Theater side: its stage messages are same-window events, so no channel is needed here.
  if (!THEATER_SIDE) try {
    stageChan = new BroadcastChannel('neko-gal-curtain');
    stageChan.onmessage = function (ev) {
      onMessage((ev && ev.data) || null);
      // Closed once everything is in: until then a later show-start message may retry a module.
      if (complete) { stageChan.close(); stageChan = null; }
    };
  } catch (e) { stageChan = null; }
  // Desktop pet window: no separate trigger for the theater's mirror requests ('props' on
  // 'neko-gal-mirror'). The chat window only sends them once mirror.js in this window has
  // announced itself, and mirror.js is part of the stack loaded above, so the stage
  // messages always start the load first.

  global.nekoGalLoader = { load: load, drain: drain, role: role, loaded: function () { return !!global.nekoGalCurtain; },
                          complete: function () { return complete; } };
})(window);
