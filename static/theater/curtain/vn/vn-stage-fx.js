/*!
 * vn-stage-fx.js — stage filters and weather particles for the theater curtain's stage.
 *
 * Reads the preset catalog (static/theater/curtain/vn/presets.json) and provides:
 *   filter     stage filters (background + Live2D layers only; dialog/UI untouched)
 *   particles  particles (canvas above the model, below the dialog)
 * stage.js picks the ids from DemoVNDirector.sceneEnv() and clears both when the show ends.
 *
 * API: window.DemoVNStageFX = { ready, catalog, list(cat), filter, particles, clear, state }
 * Unknown ids are ignored and recorded in state().lastError; never throws.
 */
(function () {
  'use strict';

  // The loader appends ?v=<static asset version> to this script; reuse it for the catalog so the
  // browser caches it normally and fetches a fresh copy after an upgrade.
  var VERSION = (function () {
    try {
      var src = document.currentScript && document.currentScript.src;
      var m = src && /[?&]v=([^&#]+)/.exec(src);
      return m ? m[1] : '';
    } catch (e) { return ''; }
  })();
  var CATALOG_URL = '/static/theater/curtain/vn/presets.json' + (VERSION ? '?v=' + VERSION : '');
  var catalog = null;
  var byId = {};          // cat -> id -> preset
  var cur = { filter: 'none', particles: 'none', lastError: null };
  var readyResolve;
  var ready = new Promise(function (r) { readyResolve = r; });

  // ---------------------------------------------------------------- Utilities
  function $(id) { return document.getElementById(id); }
  function el(tag, id, cls) {
    var e = document.createElement(tag);
    if (id) e.id = id;
    if (cls) e.className = cls;
    return e;
  }
  function rnd(a, b) { return a + Math.random() * (b - a); }
  function pair(v, d) { return Array.isArray(v) ? v : [d, d]; }
  function preset(cat, id) {
    var p = byId[cat] && byId[cat][id];
    if (!p) cur.lastError = 'unknown ' + cat + ': ' + id;
    return p || null;
  }

  // ---------------------------------------------------------------- Layers
  // Filters are split into background and character parts: applying the full CSS filter and tint
  // to the character turned her grey-purple at night, washed her face out in "sweet", and blurred it
  // in "dream". Now the background gets the full effect and the character only a slight matching tint.
  function bgTargets() {
    var out = ['demovn-bg', 'demofx-bg-canvas'].map($).filter(Boolean);
    // The curtain's two backdrop buffers (curtain.js): both, so the filter survives a crossfade.
    try {
      if (document.querySelectorAll) out = out.concat(Array.prototype.slice.call(document.querySelectorAll('#neko-gal-curtain .ngc-bg')));
    } catch (e) { /* ignore */ }
    return out;
  }
  function charTargets() {
    return ['live2d-container'].map($).filter(Boolean);
  }

  var bgTint = null;      // background-only tint / glow (above the backdrop, below the character)
  var overlay = null;     // vignette / scanlines / light character tint (filter overlay, above the character)
  var pcanvas = null;     // particle canvas

  function ensureLayers() {
    if (overlay) return;
    bgTint = el('div', 'vnfx-bgtint');
    overlay = el('div', 'vnfx-overlay');
    pcanvas = el('canvas', 'vnfx-particles');
    [bgTint, overlay, pcanvas].forEach(function (n) { document.body.appendChild(n); });
    window.addEventListener('resize', sizeCanvas);
    sizeCanvas();
  }

  // ---------------------------------------------------------------- Filters
  function filter(id, ms) {
    ensureLayers();
    var p = preset('filter', id || 'none');
    if (!p) return false;
    var dur = (typeof ms === 'number') ? ms : 600;
    var css = p.css && p.css !== 'none' ? p.css : '';
    var ccss = p.char_css && p.char_css !== 'none' ? p.char_css : '';
    var apply = function (t, v) {
      // The curtain's backdrop buffers crossfade with their own opacity transition (curtain.js):
      // an inline transition replaces the stylesheet's, so keep that one next to the filter's.
      var keepFade = t.classList && typeof t.classList.contains === 'function' && t.classList.contains('ngc-bg');
      t.style.transition = (keepFade ? 'opacity 1.2s ease, ' : '') + 'filter ' + dur + 'ms ease';
      t.style.filter = v;
    };
    bgTargets().forEach(function (t) { apply(t, css); });
    charTargets().forEach(function (t) { apply(t, ccss); });
    // Background tint + glow, below the character; light source at the window (top left), not on her face
    var under = [];
    if (p.tint) under.push('linear-gradient(' + p.tint + ',' + p.tint + ')');
    if (p.glow) under.push('radial-gradient(ellipse at 22% 18%, rgba(255,255,255,' + (p.glow * 0.7) + ') 0%, rgba(255,255,255,0) 55%)');
    bgTint.style.transition = 'opacity ' + dur + 'ms ease';
    bgTint.style.backgroundImage = under.join(',');
    bgTint.style.opacity = under.length ? '1' : '0';
    // Above the character only: vignette (edges only), scanlines, optional light character tint
    var layers = [];
    if (p.char_tint) layers.push('linear-gradient(' + p.char_tint + ',' + p.char_tint + ')');
    if (p.vignette) layers.push('radial-gradient(ellipse at 60% 45%, rgba(0,0,0,0) 50%, rgba(0,0,0,' + p.vignette + ') 100%)');
    overlay.style.transition = 'opacity ' + dur + 'ms ease';
    overlay.style.backgroundImage = layers.join(',');
    overlay.classList.toggle('vnfx-scanlines', !!p.scanlines);
    overlay.style.opacity = (layers.length || p.scanlines) ? '1' : '0';
    cur.filter = p.id;
    return true;
  }

  // ---------------------------------------------------------------- Particles
  var parts = [];
  var pconf = null;
  var raf = 0;

  function sizeCanvas() {
    if (!pcanvas) return;
    var dpr = Math.min(window.devicePixelRatio || 1, 2);
    pcanvas.width = Math.round(window.innerWidth * dpr);
    pcanvas.height = Math.round(window.innerHeight * dpr);
    var ctx = pcanvas.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  }

  function spawn(p, initial) {
    var W = window.innerWidth, H = window.innerHeight;
    var sp = pair(p.speed, 1), sz = pair(p.size, 3), ln = pair(p.len, 12);
    var up = sp[0] < 0;
    return {
      x: rnd(-40, W + 40),
      y: initial ? rnd(0, H) : (up ? H + 20 : -20),
      v: rnd(sp[0], sp[1]),
      s: rnd(sz[0], sz[1]),
      l: rnd(ln[0], ln[1]),
      ph: rnd(0, Math.PI * 2),
      rot: rnd(0, Math.PI * 2)
    };
  }

  function tick() {
    raf = 0;
    if (!pconf || !pcanvas) return;
    var ctx = pcanvas.getContext('2d');
    var W = window.innerWidth, H = window.innerHeight;
    ctx.clearRect(0, 0, W, H);
    var p = pconf, a = (p.angle || 0) * Math.PI / 180;
    ctx.fillStyle = p.color; ctx.strokeStyle = p.color;
    for (var i = 0; i < parts.length; i++) {
      var q = parts[i];
      q.ph += 0.02;
      if (p.kind === 'streak') {
        q.x += Math.sin(a) * q.v; q.y += Math.cos(a) * q.v;
        ctx.lineWidth = 1.1;
        ctx.beginPath(); ctx.moveTo(q.x, q.y);
        ctx.lineTo(q.x - Math.sin(a) * q.l, q.y - Math.cos(a) * q.l); ctx.stroke();
      } else {
        q.y += q.v; q.x += Math.sin(q.ph) * (p.drift || 0);
        if (p.kind === 'petal') {
          q.rot += 0.03;
          ctx.save(); ctx.translate(q.x, q.y); ctx.rotate(q.rot);
          ctx.beginPath(); ctx.ellipse(0, 0, q.s, q.s * 0.55, 0, 0, Math.PI * 2); ctx.fill();
          ctx.restore();
        } else if (p.kind === 'ring') {
          ctx.lineWidth = 1.2;
          ctx.beginPath(); ctx.arc(q.x, q.y, q.s, 0, Math.PI * 2); ctx.stroke();
        } else {
          if (p.kind === 'glow') ctx.globalAlpha = 0.45 + 0.55 * Math.abs(Math.sin(q.ph));
          ctx.beginPath(); ctx.arc(q.x, q.y, q.s, 0, Math.PI * 2); ctx.fill();
          ctx.globalAlpha = 1;
        }
      }
      if (q.y > H + 40 || q.y < -60 || q.x > W + 80 || q.x < -80) parts[i] = spawn(p, false);
    }
    raf = requestAnimationFrame(tick);
  }

  /** layer = 'back' draws particles between background and character (rain seen from under the eaves); default is in front of the camera */
  function particles(id, layer) {
    ensureLayers();
    var p = preset('particles', id || 'none');
    if (!p) return false;   // an unknown id changes nothing, not even the layer
    // Back layer: above the curtain's backdrop (5) and below her (10); see vn-stage-fx.css.
    pcanvas.style.zIndex = layer === 'back' ? '6' : '';
    pcanvas.classList.toggle('vnfx-back', layer === 'back');
    if (raf) { cancelAnimationFrame(raf); raf = 0; }
    parts = [];
    pconf = null;
    var ctx = pcanvas.getContext('2d');
    ctx.clearRect(0, 0, pcanvas.width, pcanvas.height);
    cur.particles = p.id;
    if (p.id === 'none' || !p.count) { pcanvas.style.opacity = '0'; return true; }
    pconf = p;
    for (var i = 0; i < p.count; i++) parts.push(spawn(p, true));
    pcanvas.style.opacity = '1';
    raf = requestAnimationFrame(tick);
    return true;
  }

  // ---------------------------------------------------------------- Cleanup
  function clear() {
    if (!overlay) return;
    filter('none', 300);
    particles('none');
  }

  // ---------------------------------------------------------------- Loading
  function index(cat) {
    byId = {};
    Object.keys(cat.categories || {}).forEach(function (k) {
      byId[k] = {};
      (cat.categories[k] || []).forEach(function (p) { byId[k][p.id] = p; });
    });
  }

  fetch(CATALOG_URL)
    .then(function (r) { return r.ok ? r.json() : null; })
    .then(function (data) {
      catalog = data || { categories: {} };
      index(catalog);
    })
    .catch(function () { catalog = { categories: {} }; index(catalog); })
    .then(function () {
      readyResolve(true);
      try { window.dispatchEvent(new CustomEvent('vnstagefx:ready')); } catch (e) {}
    });

  window.DemoVNStageFX = {
    ready: ready,
    catalog: function () { return catalog; },
    list: function (cat) {
      return ((catalog && catalog.categories && catalog.categories[cat]) || []).slice();
    },
    filter: filter,
    particles: particles,
    clear: clear,
    state: function () {
      return { filter: cur.filter, particles: cur.particles, lastError: cur.lastError };
    }
  };
})();
