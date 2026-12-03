/*!
 * vn-stage-fx.js — theater preset effects layer
 *
 * Reads the preset catalog (static/gal/stage/presets.json) and provides:
 *   filter     stage filters (background + Live2D layers only; dialog/UI untouched)
 *   particles  particles (canvas above the model, below the dialog)
 *   transition transitions (full-screen mask, used on scene changes)
 *   screen_fx  screen effects (white/red flash, shake, heartbeat, focus blur, cinema bars)
 *
 * Script usage: through the player's existing hook op
 *   { op:'hook', name:'filter',     args:{ id:'memory', ms:600 } }
 *   { op:'hook', name:'particles',  args:{ id:'rain' } }
 *   { op:'hook', name:'transition', args:{ id:'fade_black' } }
 *   { op:'hook', name:'screenfx',   args:{ id:'flash_white' } }   // cinema accepts on:true/false
 *
 * API: window.DemoVNStageFX = { ready, catalog, list(cat), filter, particles,
 *        transition, screenfx, clear, state }
 * On show end (demovn:finish / demovn:stop) filters, particles and cinema bars are cleared.
 * Unknown ids are ignored and recorded in state().lastError; never throws.
 */
(function () {
  'use strict';

  var CATALOG_URL = '/static/gal/stage/presets.json';
  var catalog = null;
  var byId = {};          // cat -> id -> preset
  var cur = { filter: 'none', particles: 'none', cinema: false, lastError: null };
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
  // Filter targets: background image, shader background, Live2D container (all below the dialog)
  function filterTargets() {
    return ['demovn-bg', 'demofx-bg-canvas', 'live2d-container']
      .map($).filter(Boolean);
  }

  // Filters are split into background and character parts: applying the full CSS filter and tint
  // to the character turned her grey-purple at night, washed her face out in "sweet", and blurred it
  // in "dream". Now the background gets the full effect and the character only a slight matching tint.
  function bgTargets() {
    return ['demovn-bg', 'demofx-bg-canvas'].map($).filter(Boolean);
  }
  function charTargets() {
    return ['live2d-container'].map($).filter(Boolean);
  }

  var bgTint = null;      // background-only tint / glow (z0, below the character)
  var overlay = null;     // vignette / scanlines / light character tint (filter overlay, above the character)
  var pcanvas = null;     // particle canvas
  var mask = null;        // transition mask
  var flash = null;       // flash layer
  var bars = null;        // cinema bars

  function ensureLayers() {
    if (overlay) return;
    bgTint = el('div', 'vnfx-bgtint');
    overlay = el('div', 'vnfx-overlay');
    pcanvas = el('canvas', 'vnfx-particles');
    mask = el('div', 'vnfx-mask');
    flash = el('div', 'vnfx-flash');
    bars = el('div', 'vnfx-bars');
    bars.appendChild(el('div', null, 'vnfx-bar vnfx-bar-top'));
    bars.appendChild(el('div', null, 'vnfx-bar vnfx-bar-bottom'));
    [bgTint, overlay, pcanvas, flash, bars, mask].forEach(function (n) { document.body.appendChild(n); });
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
      cancelPulse(t);   // an older pulse must not restore the previous scene's filter over this one
      t.style.transition = 'filter ' + dur + 'ms ease';
      t.style.filter = v;
      t.removeAttribute('data-vnfx-base');   // temporary camera-fx filters rebase on the new base filter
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
    pcanvas.style.zIndex = layer === 'back' ? '0' : '';
    var p = preset('particles', id || 'none');
    if (!p) return false;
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

  // ---------------------------------------------------------------- Transitions
  // Mask in -> (mid callback, used to swap the background) -> mask out. Returns a Promise.
  // The running transition: a newer transition or clear() cancels its timers and settles its Promise,
  // so its callbacks never touch the shared mask after it has been replaced
  var transRun = null;
  function cancelTransition() {
    var r = transRun;
    if (!r) return;
    transRun = null;
    clearTimeout(r.t1); clearTimeout(r.t2);
    r.resolve(false);
  }
  function transition(id, mid) {
    ensureLayers();
    var p = preset('transition', id);
    if (!p) { if (typeof mid === 'function') mid(); return Promise.resolve(false); }
    cancelTransition();
    var half = Math.max(80, Math.round((p.ms || 800) / 2));
    mask.className = 'vnfx-mask vnfx-t-' + p.id;
    mask.style.setProperty('--vnfx-ms', half + 'ms');
    // force a reflow before adding the in class
    void mask.offsetWidth;
    mask.classList.add('vnfx-in');
    return new Promise(function (resolve) {
      var run = { t1: 0, t2: 0, resolve: resolve };
      transRun = run;
      run.t1 = setTimeout(function () {
        if (transRun !== run) return;
        try { if (typeof mid === 'function') mid(); } catch (e) {}
        mask.classList.remove('vnfx-in');
        mask.classList.add('vnfx-out');
        run.t2 = setTimeout(function () {
          if (transRun !== run) return;
          transRun = null;
          mask.className = 'vnfx-mask';
          resolve(true);
        }, half + 40);
      }, half + 40);
    });
  }

  // ---------------------------------------------------------------- Screen effects
  function restartAnim(node, cls, ms) {
    node.classList.remove(cls);
    void node.offsetWidth;
    node.style.setProperty('--vnfx-ms', ms + 'ms');
    node.classList.add(cls);
    setTimeout(function () { node.classList.remove(cls); }, ms + 50);
  }

  // opts.on: only for toggle effects (cinema); toggles when omitted
  function screenfx(id, opts) {
    ensureLayers();
    var p = preset('screen_fx', id);
    if (!p) return false;
    var ms = p.ms || 400;
    var live = $('live2d-container');
    switch (p.id) {
      case 'flash_white': flash.style.background = '#fff'; restartAnim(flash, 'vnfx-flashing', ms); break;
      case 'flash_red': flash.style.background = '#e0202a'; restartAnim(flash, 'vnfx-flashing', ms); break;
      case 'shake': restartAnim(document.body, 'vnfx-shaking', ms); break;
      case 'heartbeat': restartAnim(overlay, 'vnfx-heartbeat', ms); overlay.style.opacity = '1'; break;
      case 'focus_blur':
        if (live) restartAnim(live, 'vnfx-focusblur', ms);
        break;
      case 'cinema':
        cur.cinema = (opts && typeof opts.on === 'boolean') ? opts.on : !cur.cinema;
        bars.classList.toggle('vnfx-bars-on', cur.cinema);
        break;
    }
    return true;
  }

  // ================================================================ Camera moves / camera effects / shake
  // ---- Camera moves: call DemoVNMotion public methods per step ----
  var moveTimers = [];
  function move(id) {
    var p = preset('camera_moves', id);
    var M = window.DemoVNMotion;
    if (!p || !M) return false;
    moveTimers.forEach(clearTimeout); moveTimers = [];
    (p.steps || []).forEach(function (st) {
      var run = function () {
        if (typeof M[st.fn] !== 'function') return;
        try { M[st.fn].apply(M, JSON.parse(JSON.stringify(st.args || []))); } catch (e) { /* ignore */ }
      };
      if (st.at) moveTimers.push(setTimeout(run, st.at)); else run();
    });
    cur.move = p.id;
    return true;
  }

  // ---- Camera effects: overlay layer ----
  var fxLayer = null, fxHold = Object.create(null);
  var camfxTimers = [];   // delayed camera-fx nodes (the second flash of flash2)
  function ensureFxLayer() {
    ensureLayers();
    if (fxLayer) return fxLayer;
    fxLayer = el('div', 'vnfx-camfx');
    document.body.appendChild(fxLayer);
    return fxLayer;
  }
  function stageTargets() { return filterTargets(); }
  function addNode(cls, css, ms, keep) {
    var n = el('div', null, 'vnfx-cf ' + cls);
    if (css) n.setAttribute('style', css);
    n.style.setProperty('--vnfx-ms', ms + 'ms');
    ensureFxLayer().appendChild(n);
    if (!keep) setTimeout(function () { if (n.parentNode) n.parentNode.removeChild(n); }, ms + 80);
    return n;
  }
  function holdNode(key, n) {
    if (fxHold[key] && fxHold[key].parentNode) fxHold[key].parentNode.removeChild(fxHold[key]);
    fxHold[key] = n;
  }
  // Pending pulse restores, one per target; a newer scene filter / effect / cleanup cancels them
  var pulseTimers = [];
  function cancelPulse(t) {
    pulseTimers = pulseTimers.filter(function (x) {
      if (t && x.t !== t) return true;
      clearTimeout(x.timer);
      return false;
    });
  }
  function stageFilterPulse(css, ms, hold) {
    stageTargets().forEach(function (t) {
      cancelPulse(t);
      var base = t.getAttribute('data-vnfx-base');
      if (base === null) { base = t.style.filter || ''; t.setAttribute('data-vnfx-base', base); }
      t.style.transition = 'filter ' + Math.round(ms / (hold ? 1 : 2)) + 'ms ease';
      t.style.filter = (base && base !== 'none' ? base + ' ' : '') + css;
      if (!hold) {
        var job = { t: t, timer: 0 };
        job.timer = setTimeout(function () {
          pulseTimers = pulseTimers.filter(function (x) { return x !== job; });
          t.style.filter = base;
        }, Math.round(ms / 2));
        pulseTimers.push(job);
      }
    });
  }
  function camfx(id) {
    var p = preset('camera_fx', id);
    if (!p) return false;
    var ms = p.ms || 600, rgb = p.color || '0,0,0';
    switch (p.kind) {
      case 'flash': addNode('vnfx-cf-flash', 'background:' + p.color + ';--vnfx-peak:' + (p.peak || 0.9), ms); break;
      case 'flash2':
        addNode('vnfx-cf-flash', 'background:' + p.color + ';--vnfx-peak:' + (p.peak || 0.9), ms / 2);
        var second = setTimeout(function () {
          camfxTimers = camfxTimers.filter(function (x) { return x !== second; });
          addNode('vnfx-cf-flash', 'background:' + p.color + ';--vnfx-peak:' + (p.peak || 0.9), ms / 2);
        }, ms / 2);
        camfxTimers.push(second);   // cancelled by clearCamfx()
        break;
      case 'vignette': {
        var size = p.size !== undefined ? p.size : 0.45;
        var c = p.color || '0,0,0';
        var n = addNode('vnfx-cf-vignette', 'background:radial-gradient(ellipse at center, rgba(' + c + ',0) ' + Math.round(size * 100) + '%, rgba(' + c + ',' + p.strength + ') 100%)', ms, p.hold);
        if (p.hold) holdNode('vignette', n);
        break;
      }
      case 'vignette_pulse': addNode('vnfx-cf-vpulse', 'background:radial-gradient(ellipse at center, rgba(' + rgb + ',0) 40%, rgba(' + rgb + ',' + p.strength + ') 100%)', ms); break;
      case 'spotlight': holdNode('vignette', addNode('vnfx-cf-vignette', 'background:radial-gradient(circle at 62% 40%, rgba(0,0,0,0) 18%, rgba(0,0,0,.82) 40%)', ms, true)); break;
      case 'bars': screenfx('cinema', { on: !!p.on }); break;
      case 'blur_pulse': stageFilterPulse('blur(' + (p.amount || 6) + 'px)', ms, false); break;
      case 'blur_hold': stageFilterPulse('blur(' + (p.amount || 8) + 'px)', ms, true); break;
      case 'blur_release': releaseStageFilter(ms); break;
      case 'glow': holdNode('glow', addNode('vnfx-cf-glow', '--vnfx-strength:' + (p.strength || 0.5), ms, p.hold)); break;
      case 'tiltshift': holdNode('tilt', addNode('vnfx-cf-tilt', '', ms, true)); break;
      case 'ghost': addNode('vnfx-cf-ghost', '', ms); stageFilterPulse('blur(1.5px)', ms, false); break;
      case 'css_hold': stageFilterPulse(p.css, ms, true); break;
      case 'css_pulse': stageFilterPulse(p.css, ms, false); break;
      case 'tint': holdNode('tint', addNode('vnfx-cf-tint', 'background:rgba(' + p.color + ',' + p.alpha + ')', ms, p.hold)); break;
      case 'chroma': addNode('vnfx-cf-chroma', '--vnfx-amt:' + (p.amount || 6) + 'px', ms); break;
      case 'glitch': addNode('vnfx-cf-glitch', '', ms); break;
      case 'scan': holdNode('scan', addNode('vnfx-cf-scan', '', ms, true)); break;
      case 'noise': holdNode('noise', addNode('vnfx-cf-noise', '', ms, true)); break;
      case 'pixel': addNode('vnfx-cf-pixel', '', ms); break;
      case 'wave': stageFilterPulse('blur(0.6px) saturate(1.2)', ms, false); addNode('vnfx-cf-wave', '', ms); break;
      case 'radial': addNode('vnfx-cf-radial', '', ms); break;
      case 'leak': addNode('vnfx-cf-leak', '', ms); break;
      case 'flare': holdNode('flare', addNode('vnfx-cf-flare', '', ms, true)); break;
      case 'rays': holdNode('rays', addNode('vnfx-cf-rays', '', ms, true)); break;
      case 'sparkle': burst('✦', 14, ms, '#fff6c8'); break;
      case 'hearts': burst('♥', 10, ms, '#ff8fb6'); break;
      case 'speedlines': addNode('vnfx-cf-speed', '', ms); break;
      case 'raindrops': holdNode('drops', addNode('vnfx-cf-drops', '', ms, true)); break;
      case 'frost': holdNode('frost', addNode('vnfx-cf-frost', '', ms, true)); break;
      case 'fade': holdNode('fade', addNode('vnfx-cf-fade', 'background:' + p.color, ms, true)); break;
    }
    cur.camfx = p.id;
    return true;
  }
  // Hearts / stars burst out on both sides of her (face at x~62%, y~30-45%), not over her face
  function burst(ch, n, ms, color) {
    var fx = 62;
    for (var i = 0; i < n; i++) {
      var side = i % 2 ? 1 : -1;
      var x = fx + side * rnd(14, 26), y = rnd(28, 62);
      addNode('vnfx-cf-glyph', 'left:' + x + '%;top:' + y + '%;color:' + color + ';font-size:' + Math.round(rnd(14, 30)) + 'px;' +
        'animation-delay:' + Math.round(rnd(0, ms * 0.4)) + 'ms;--vnfx-dx:' + Math.round(rnd(-40, 40)) + 'px', ms).textContent = ch;
    }
  }
  function releaseStageFilter(ms) {
    stageTargets().forEach(function (t) {
      cancelPulse(t);
      var base = t.getAttribute('data-vnfx-base');
      t.style.transition = 'filter ' + (ms || 600) + 'ms ease';
      t.style.filter = base || '';
      t.removeAttribute('data-vnfx-base');
    });
  }
  function clearCamfx() {
    camfxTimers.forEach(clearTimeout); camfxTimers = [];
    Object.keys(fxHold).forEach(function (k) { if (fxHold[k] && fxHold[k].parentNode) fxHold[k].parentNode.removeChild(fxHold[k]); delete fxHold[k]; });
    if (fxLayer) fxLayer.innerHTML = '';
    releaseStageFilter(300);
  }

  // ---- Shake: parametric (waveform / amplitude / frequency / decay / direction / rotation / scale), on the stage layer or whole page ----
  var shakeRun = null;
  function wave(kind, t, freq) {
    var w = 2 * Math.PI * freq * t;
    switch (kind) {
      case 'sine': return [Math.sin(w), Math.cos(w * 0.9)];
      case 'square': return [Math.sign(Math.sin(w)), Math.sign(Math.cos(w))];
      case 'step': return [Math.round(Math.sin(w * 0.5) * 3) / 3, Math.round(Math.cos(w * 0.37) * 3) / 3];
      case 'bump': var b = Math.max(0, Math.sin(w)); return [0, b * b];
      case 'knock': var k1 = Math.exp(-Math.pow((t - 0.12) * 30, 2)) + Math.exp(-Math.pow((t - 0.42) * 30, 2)); return [k1, 0];
      case 'buzz': return [Math.sin(w) * (Math.sin(t * 2 * Math.PI * 2) > 0 ? 1 : 0), 0];
      default: return [Math.sin(w * 1.0) * 0.6 + Math.sin(w * 2.3 + 1.3) * 0.4, Math.cos(w * 1.1) * 0.6 + Math.sin(w * 1.9 + 0.7) * 0.4];
    }
  }
  function beatZoom(kind, t) {
    var period = kind === 'beat_fast' ? 0.42 : 0.7;
    var ph = (t % period) / period;
    return Math.exp(-Math.pow((ph - 0.08) * 14, 2)) + 0.6 * Math.exp(-Math.pow((ph - 0.3) * 14, 2));
  }
  function envelope(decay, p) {
    switch (decay) {
      case 'none': return Math.min(1, p * 8, (1 - p) * 8);
      case 'fast': return Math.pow(1 - p, 3);
      case 'slow': return 1 - p;
      case 'bounce': return Math.abs(Math.cos(p * Math.PI * 2.5)) * (1 - p);
      default: return Math.exp(-4 * p);
    }
  }
  function shake(id) {
    var p = preset('shakes', id);
    if (!p) return false;
    if (shakeRun) shakeRun.cancelled = true;
    var run = { cancelled: false }; shakeRun = run;
    var targets = p.target === 'page' ? [document.body] : stageTargets();
    var t0 = (window.performance ? performance.now() : Date.now());
    var ms = p.ms || 500;
    targets.forEach(function (n) { n.style.willChange = 'transform'; });
    (function frame() {
      if (run.cancelled) { resetShake(targets); return; }
      var now = (window.performance ? performance.now() : Date.now());
      var el = now - t0, pr = Math.min(1, el / ms), ts = el / 1000;
      var env = envelope(p.decay, pr);
      var xy = wave(p.wave, p.wave === 'knock' ? pr * (ms / 1000) : ts, p.freq || 10);
      var ax = p.axis || 'xy';
      var dx = (ax === 'y' ? 0 : xy[0]) * (p.amp || 0) * env;
      var dy = (ax === 'x' ? 0 : xy[1]) * (p.amp || 0) * env;
      var rot = (p.rot || 0) * Math.sin(ts * 2 * Math.PI * Math.max(0.3, (p.freq || 1) * 0.5)) * env;
      var z = 0;
      if (p.wave === 'beat' || p.wave === 'beat_fast') z = (p.zoom || 0) * beatZoom(p.wave, ts) * env;
      else if (p.wave === 'punch') z = (p.zoom || 0) * Math.sin(pr * Math.PI) * (1 - pr * 0.3);
      else if (p.zoom) z = p.zoom * Math.sin(ts * 2 * Math.PI * Math.max(0.3, p.freq || 1)) * env;
      var tf = 'translate(' + dx.toFixed(2) + 'px,' + dy.toFixed(2) + 'px) rotate(' + rot.toFixed(3) + 'deg) scale(' + (1 + z).toFixed(4) + ')';
      targets.forEach(function (n) { n.style.transform = tf; });
      if (pr >= 1) { resetShake(targets); return; }
      requestAnimationFrame(frame);
    })();
    cur.shake = p.id;
    return true;
  }
  function resetShake(targets) {
    (targets || [document.body].concat(stageTargets())).forEach(function (n) { n.style.transform = ''; n.style.willChange = ''; });
  }

  // ---------------------------------------------------------------- Cleanup
  var sfxTimers = [];   // delayed performance sound effects
  function clear() {
    // Sound-only shows may never have created the effect layers, so cancel pending sounds first
    sfxTimers.forEach(clearTimeout); sfxTimers = [];
    if (!overlay) return;
    cancelTransition();
    filter('none', 300);
    particles('none');
    cur.cinema = false;
    bars.classList.remove('vnfx-bars-on');
    mask.className = 'vnfx-mask';
    moveTimers.forEach(clearTimeout); moveTimers = [];
    if (shakeRun) shakeRun.cancelled = true;
    resetShake();
    clearCamfx();
  }

  // ---------------------------------------------------------------- Loading and wiring
  function index(cat) {
    byId = {};
    Object.keys(cat.categories || {}).forEach(function (k) {
      byId[k] = {};
      (cat.categories[k] || []).forEach(function (p) { byId[k][p.id] = p; });
    });
  }

  function wireHooks() {
    var vn = window.DemoVN;
    if (!vn || typeof vn.registerHook !== 'function') return false;
    vn.registerHook('filter', function (a) { filter(a && a.id, a && a.ms); return []; });
    vn.registerHook('particles', function (a) { particles(a && a.id, a && a.layer); return []; });
    vn.registerHook('transition', function (a) { transition(a && a.id); return []; });
    vn.registerHook('screenfx', function (a) { screenfx(a && a.id, a); return []; });
    vn.registerHook('move', function (a) { move(a && a.id); return []; });
    vn.registerHook('camfx', function (a) { camfx(a && a.id); return []; });
    vn.registerHook('camfx_clear', function () { clearCamfx(); return []; });
    vn.registerHook('shake', function (a) { shake(a && a.id); return []; });
    // Performance sound effects: { id, delay?, gain? }; delay aligns the sound with an animation keyframe
    vn.registerHook('sfx', function (a) {
      if (!a || !a.id || !window.DemoVNAudio || !window.DemoVNAudio.play) return [];
      var go = function () { window.DemoVNAudio.play(a.id, { gain: a.gain }); };
      if (a.delay) {
        var t = setTimeout(function () { sfxTimers = sfxTimers.filter(function (x) { return x !== t; }); go(); }, a.delay);
        sfxTimers.push(t);
      } else go();
      return [];
    });
    return true;
  }

  window.addEventListener('demovn:finish', clear);
  window.addEventListener('demovn:stop', clear);

  fetch(CATALOG_URL, { cache: 'no-store' })
    .then(function (r) { return r.ok ? r.json() : null; })
    .then(function (data) {
      catalog = data || { categories: {} };
      index(catalog);
    })
    .catch(function () { catalog = { categories: {} }; index(catalog); })
    .then(function () {
      if (!wireHooks()) window.addEventListener('demovn:ready', wireHooks);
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
    transition: transition,
    screenfx: screenfx,
    move: move,
    camfx: camfx,
    clearCamfx: clearCamfx,
    shake: shake,
    clear: clear,
    state: function () {
      return { filter: cur.filter, particles: cur.particles, cinema: cur.cinema, lastError: cur.lastError,
               move: cur.move || null, camfx: cur.camfx || null, shake: cur.shake || null,
               held: Object.keys(fxHold) };
    }
  };
})();
