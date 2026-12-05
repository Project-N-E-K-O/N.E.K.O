/*!
 * vn-actions.js - runtime for the preset action library.
 *
 * Schema: static/theater/curtain/vn/actions/schema.json.
 *
 * Three portable layers:
 *   1. Action definitions  /static/theater/curtain/vn/actions/library.json (semantic channels only, so they
 *      work across models; falls back to built-in stub data if missing)
 *   2. Model bindings      /static/theater/curtain/vn/actions/bindings/<model_key>.json (optional; exp3 / motion3)
 *   3. This runtime        translates 1 + 2 into public DemoVNMotion calls + setTemporaryPoseOverride
 *
 * Public API:
 *   window.DemoVNActions.play(id, args)   play an action, returns Promise<report>
 *   window.DemoVNActions.list()           copy of the action library array
 *   window.DemoVNActions.lastReport()     fallback/coverage report of the last play
 *   window.DemoVNActions.match(text)      match text to action ids via tags (+ ALIASES for other languages)
 *   window.DemoVNActions.stop()           clear the action pose immediately
 *
 * Touches no other files: hooks in via vn-player's `act` hook op and listens to demovnactor:snapshot.
 * Priority 40 < vn-motion's 50, so peek/expressions always win.
 */
(function () {
  'use strict';

  var ACT_SOURCE = 'demo_actions';
  var ACT_PRIORITY = 40;
  // The loader appends ?v=<static asset version> to this script; reuse it for the JSON assets so
  // the browser caches them normally and fetches fresh copies after an upgrade.
  var VERSION = (function () {
    try {
      var src = document.currentScript && document.currentScript.src;
      var m = src && /[?&]v=([^&#]+)/.exec(src);
      return m ? m[1] : '';
    } catch (e) { return ''; }
  })();
  function withVersion(url) { return VERSION ? url + '?v=' + VERSION : url; }
  var LIB_URL = withVersion('/static/theater/curtain/vn/actions/library.json');

  // ---------------------------------------------------------------
  // State
  // ---------------------------------------------------------------
  var lib = [];              // action definitions
  var libIndex = {};         // id -> action
  var bindings = {};         // bindings for the current model
  var overridesApplied = false; // whether the pose override is installed

  // Current action pose
  var targets = Object.create(null);   // channel -> value (intensity applied)
  var weight = 0;                      // 0..1 fade weight
  var fadeTimer = null;
  var holdMode = 'none';
  var seqToken = 0;                    // bumped on every play so stale callbacks can't clear a newer action
  var timers = [];
  var lastReport = null;

  // ---------------------------------------------------------------
  // Built-in stub data (used until library.json loads; same schema as schema.json)
  // ---------------------------------------------------------------
  var STUB_LIB = [
    {
      id: 'emo.shy.turn_away', name: '害羞地转过身去', category: 'emotion',
      tags: ['害羞', '转身', '回避', '脸红', '不好意思'],
      intent: '因为难为情而把脸和身体转开，脸红，视线躲开',
      duration_ms: 900, hold: 'until_next',
      params: { intensity: { default: 1.0, min: 0.3, max: 1.5 } },
      pose: { channels: { headX: -0.55, headZ: 0.15, bodyX: -0.45, eyeBallX: 0.4, cheek: 1.0 } },
      compose: [{ use: 'expression', name: 'shy' }],
      fallback: ['expr.shy'], stage: null, version: 1
    },
    {
      id: 'gest.wave.right', name: '右手挥手', category: 'gesture',
      tags: ['挥手', '打招呼', '再见', '挥挥'],
      intent: '抬起右手挥手打招呼或告别',
      duration_ms: 900, hold: 'none',
      params: {}, pose: { channels: {} },
      compose: [{ use: 'gesture', name: 'wave_r' }, { use: 'expression', name: 'happy' }],
      fallback: ['expr.happy'], stage: null, version: 1
    },
    {
      id: 'look.nod', name: '点头', category: 'look',
      tags: ['点头', '同意', '嗯', '好'],
      intent: '轻轻点头表示同意',
      duration_ms: 600, hold: 'none',
      params: {}, pose: { channels: { headY: -0.35 } },
      compose: [{ use: 'blink', times: 1, at_ms: 300 }],
      fallback: ['expr.neutral'], stage: null, version: 1
    },
    {
      id: 'react.sigh', name: '叹气', category: 'reaction',
      tags: ['叹气', '唉', '无奈', '累'],
      intent: '叹一口气，肩膀放松',
      duration_ms: 900, hold: 'none',
      params: {}, pose: { channels: { headY: -0.25, bodyX: -0.15 } },
      compose: [{ use: 'expression', name: 'speechless' }],
      fallback: ['expr.speechless'], stage: null, version: 1
    },
    {
      id: 'expr.shy', name: '害羞', category: 'expression',
      tags: ['害羞', '脸红', '不好意思'],
      intent: '害羞的表情',
      duration_ms: 500, hold: 'none',
      params: {}, pose: { channels: { cheek: 1.0 } },
      compose: [{ use: 'expression', name: 'shy' }],
      fallback: ['expr.neutral'], stage: null, version: 1
    },
    {
      id: 'expr.happy', name: '开心', category: 'expression',
      tags: ['开心', '高兴', '笑'],
      intent: '开心的表情',
      duration_ms: 400, hold: 'none',
      params: {}, pose: { channels: {} },
      compose: [{ use: 'expression', name: 'happy' }],
      fallback: ['expr.neutral'], stage: null, version: 1
    },
    {
      id: 'expr.neutral', name: '平常', category: 'expression',
      tags: ['平静', '普通'],
      intent: '平常的表情（最终回退）',
      duration_ms: 300, hold: 'none',
      params: {}, pose: { channels: {} },
      compose: [{ use: 'expression', name: 'neutral' }],
      fallback: [], stage: null, version: 1
    },
    {
      id: 'expr.speechless', name: '无语', category: 'expression',
      tags: ['无语', '无奈', '黑线'],
      intent: '无语的表情',
      duration_ms: 400, hold: 'none',
      params: {}, pose: { channels: {} },
      compose: [{ use: 'expression', name: 'speechless' }],
      fallback: ['expr.neutral'], stage: null, version: 1
    }
  ];

  // ---------------------------------------------------------------
  // Library loading
  // ---------------------------------------------------------------
  function setLibrary(arr) {
    lib = Array.isArray(arr) ? arr.slice() : [];
    libIndex = {};
    lib.forEach(function (a) { if (a && a.id) libIndex[a.id] = a; });
    matchIndex = null;     // library changed: rebuild match index and shared-tag set
    sharedTags = null;
    aliasIndex = null;
  }

  function loadLibrary() {
    setLibrary(STUB_LIB);         // stub data first so the page is usable immediately
    return fetch(LIB_URL)
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (data) {
        if (data && Array.isArray(data.actions) && data.actions.length) {
          setLibrary(data.actions);
        }
        return lib;
      })
      .catch(function () { return lib; });
  }

  function bindingFileName(key) {
    if (/^[ -~]+$/.test(key)) return encodeURIComponent(key);
    var bytes = unescape(encodeURIComponent(key)), hex = '';
    for (var i = 0; i < bytes.length; i++) hex += ('0' + bytes.charCodeAt(i).toString(16)).slice(-2);
    return 'u-' + hex;
  }

  function loadBindings() {
    var key = modelKey();
    if (!key) return Promise.resolve(null);
    // Bundled asset names must be ASCII (macOS codesign): non-ASCII model keys map to a stable hex slug.
    var url = withVersion('/static/theater/curtain/vn/actions/bindings/' + bindingFileName(key) + '.json');
    return fetch(url)
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (data) {
        // The model changed while this request was in flight: drop the stale response
        if (safe(modelKey, null) !== key) return null;
        bindings = (data && data.bindings) || {};
        lastBindingKey = key;
        return bindings;
      })
      .catch(function () {
        if (safe(modelKey, null) === key) bindings = {};   // never clear the current model's bindings
        return null;
      });
  }

  // Reload bindings once the model has loaded (it is often not ready at first init)
  var lastBindingKey = null;
  var bindingRetryTimer = null;
  // The loaded bindings only count for the model they were loaded for: after a model switch
  // (before the new file arrives) the generic actions are used, never the previous model's.
  function currentBindings() {
    return lastBindingKey && lastBindingKey === safe(modelKey, null) ? bindings : {};
  }
  function ensureBindingsLoaded() {
    if (Object.keys(currentBindings()).length > 0) return Promise.resolve(bindings);
    return loadBindings();
  }
  function watchForModel() {
    var tries = 0;
    var tick = function () {
      tries += 1;
      var key = safe(modelKey, null);
      if (key && key !== lastBindingKey) {
        loadBindings().then(function (b) {
          if (b && Object.keys(b).length) {
            safe(function () {
              window.dispatchEvent(new CustomEvent('demovnactions:bindings', { detail: { model: key, count: Object.keys(b).length } }));
            });
          }
        });
        return;
      }
      if (tries < 40) bindingRetryTimer = setTimeout(tick, 500);   // wait up to 20 s
    };
    bindingRetryTimer = setTimeout(tick, 300);
    // The engine fires an event after loading a model (name varies by version, so listen to all)
    ['live2d-model-loaded', 'live2d:model-loaded', 'demovn:model-ready'].forEach(function (ev) {
      window.addEventListener(ev, function () { setTimeout(function () { loadBindings(); }, 200); });
    });
    // Retry once more on the motion layer's start event
    window.addEventListener('demovn:start', function () { ensureBindingsLoaded(); });
  }

  // ---------------------------------------------------------------
  // Engine access
  // ---------------------------------------------------------------
  function manager() { return window.live2dManager || null; }
  function coreModel() {
    var m = manager();
    var model = m && m.currentModel;
    return (model && model.internalModel) ? model.internalModel.coreModel : null;
  }
  // Probe the model name from several places (in practice currentModel.modelUrl may not exist;
  // the real name lives on live2dManager.modelName / settings.jsonPath).
  function modelKey() {
    var candidates = [];
    var m = safe(function () { return window.live2dManager; }, null);
    var model = m && m.currentModel;

    if (m) {
      candidates.push(m.modelName);
      candidates.push(m._lastLoadedModelPath);
      candidates.push(m.modelRootPath);
    }
    // Most reliable: internalModel.settings.jsonPath
    var jsonPath = safe(function () {
      return model && model.internalModel && model.internalModel.settings &&
             (model.internalModel.settings.jsonPath || model.internalModel.settings.url);
    }, null);
    candidates.push(jsonPath);
    if (model) {
      candidates.push(model.modelUrl);
      candidates.push(model.modelPath);
    }
    var cfg = safe(function () { return window.lanlan_config || null; }, null);
    if (cfg) {
      candidates.push(cfg.model_path);
      candidates.push(cfg.model_name);
    }

    for (var i = 0; i < candidates.length; i++) {
      var s = candidates[i];
      if (typeof s !== 'string' || !s) continue;
      // e.g. /static/yui-sister/yui-sister.model3.json -> yui-sister
      var mm = /\/([^/\\]+?)\.model3\.json/i.exec(s);
      if (mm) return mm[1];
      // e.g. yui-sister.model3.json (no directory)
      mm = /^([^/\\]+?)\.model3\.json$/i.exec(s);
      if (mm) return mm[1];
      // e.g. modelName is just "yui-sister"
      if (/^[A-Za-z0-9._一-龥-]+$/.test(s) && !/\//.test(s)) return s;
      // e.g. a directory path .../yui-sister
      mm = /\/([^/\\]+)\/?$/.exec(s);
      if (mm && mm[1] && !/\.(json|moc3|png|jpg)$/i.test(mm[1])) return mm[1];
    }
    return null;
  }
  function adapter() { return window.NekoParamAdapter || null; }
  function motion() { return window.DemoVNMotion || null; }

  function safe(fn, d) { try { return fn(); } catch (e) { return d; } }

  // exp3 file name -> vn-motion public name (yui-sister's native expression files)
  //
  // exp3 meanings, as observed on the model:
  //   by=>< squint  xxy=sparkle eyes  wuyu=speechless  z3=angry pout  z2=flustered open mouth
  //   z1=teeth showing  syhs/szhs=wave right/left  sbx=finger heart  swz=cover mouth  yyy=dizzy eyes
  // Note: vn-motion has no "dizzy" expression, so yyy is deliberately NOT mapped.
  //   emo.dizzy conveys dizziness through pose.channels (headZ 0.35 / eyeBallX 0.5 / half-open eyes);
  //   mapping it to flustered would make it look identical to "flustered" (a past bug).
  var EXP3_MAP = {
    syhs: { kind: 'gesture', name: 'wave_r' },
    szhs: { kind: 'gesture', name: 'wave_l' },
    sbx: { kind: 'gesture', name: 'heart' },
    swz: { kind: 'gesture', name: 'cover_mouth' },
    by: { kind: 'expression', name: 'laugh' },
    xxy: { kind: 'expression', name: 'sparkle' },
    wuyu: { kind: 'expression', name: 'speechless' },
    z3: { kind: 'expression', name: 'pout' },
    z2: { kind: 'expression', name: 'flustered' },   // flustered open mouth
    z1: { kind: 'expression', name: 'surprised' }    // teeth showing (surprised)
    // yyy (dizzy eyes): not mapped, dizziness is left to pose.channels
  };

  function exp3ToMotion(path) {
    var m = /\/([a-z0-9]+)\.exp3\.json$/i.exec(String(path || ''));
    return m ? (EXP3_MAP[m[1].toLowerCase()] || null) : null;
  }

  // Does the action's compose already specify an expression explicitly?
  // If so, the action's own semantics win and the exp3 binding is skipped (otherwise the binding
  // can distort the meaning, e.g. expr.surprised is bound to z2 which is "flustered", not surprised).
  function composeHasExpression(action) {
    var list = action.compose || [];
    for (var i = 0; i < list.length; i++) {
      if (list[i] && list[i].use === 'expression') return true;
    }
    return false;
  }

  // ---------------------------------------------------------------
  // Pose override: priority 40, the only write point
  // ---------------------------------------------------------------
  // The engine calls the override twice per frame: the first call blends and records, the second replays
  var poseFrame = { t: -1, writes: null };
  function applyPose(cm) {
    if (!cm || weight <= 0) return;
    var ad = adapter();
    if (!ad || typeof ad.rawOf !== 'function') return;
    var t = (window.performance && performance.now) ? performance.now() : Date.now();
    var id;
    if (poseFrame.writes && t - poseFrame.t <= 8) {
      for (id in poseFrame.writes) safe(function () { cm.setParameterValueById(id, poseFrame.writes[id]); });
      return;
    }
    poseFrame.t = t;
    var writes = poseFrame.writes = {};
    var w = weight < 0 ? 0 : (weight > 1 ? 1 : weight);
    for (var ch in targets) {
      var v = targets[ch];
      if (!v) continue;
      // Resolve the full target on the real model, then blend from the engine's current value
      // (idle motion may have the head elsewhere), so the fade starts where she actually is
      safe(function () {
        var r = ad.rawOf(cm, ch, v);
        if (!r) return;
        var cur = Number(cm.getParameterValueById(r[0]));
        var out = (w >= 0.999 || !isFinite(cur)) ? r[1] : cur + (r[1] - cur) * w;
        cm.setParameterValueById(r[0], out);
        writes[r[0]] = out;
      });
    }
  }

  function installOverride() {
    var m = manager();
    if (!m || typeof m.setTemporaryPoseOverride !== 'function') return false;
    safe(function () { m.setTemporaryPoseOverride(ACT_SOURCE, applyPose, { priority: ACT_PRIORITY }); });
    overridesApplied = true;
    return true;
  }

  function removeOverride() {
    var m = manager();
    if (m && typeof m.clearTemporaryPoseOverride === 'function') {
      safe(function () { m.clearTemporaryPoseOverride(ACT_SOURCE); });
    }
    overridesApplied = false;
  }

  function overrideCount() {
    var m = manager();
    var map = m && m._temporaryPoseOverrides;
    return (map && typeof map.size === 'number') ? map.size : -1;
  }

  // ---------------------------------------------------------------
  // Fading
  // ---------------------------------------------------------------
  function clearTimers() {
    timers.forEach(function (t) { clearTimeout(t); });
    timers = [];
    if (fadeTimer) { clearInterval(fadeTimer); fadeTimer = null; }
  }

  function later(ms, fn) {
    var t = setTimeout(function () {
      var i = timers.indexOf(t);
      if (i >= 0) timers.splice(i, 1);
      safe(fn);
    }, Math.max(0, ms));
    timers.push(t);
    return t;
  }

  function fadeTo(target, ms, done) {
    if (fadeTimer) { clearInterval(fadeTimer); fadeTimer = null; }
    var from = weight;
    var dur = Math.max(1, ms || 1);
    var t0 = (window.performance && performance.now) ? performance.now() : Date.now();
    fadeTimer = setInterval(function () {
      var now = (window.performance && performance.now) ? performance.now() : Date.now();
      var p = Math.min(1, (now - t0) / dur);
      weight = from + (target - from) * p;
      if (p >= 1) {
        clearInterval(fadeTimer); fadeTimer = null;
        weight = target;
        if (done) safe(done);
      }
    }, 40);
  }

  // ---------------------------------------------------------------
  // Channel resolution: report how much of an action this model can actually express
  // ---------------------------------------------------------------
  // Whether at least one compose step does something visible on the current model. On a non-Yui
  // model vn-motion does not write Yui's gesture switches, so a gesture step only counts there
  // when the model has a binding for the action; every other step (expression, tilt, blink,
  // peek, shot, a nested action...) runs on any model.
  function foreignModel() {
    var X = window.DemoVNExprAdapt;
    return !!(X && typeof X.active === 'function' && safe(function () { return X.active(); }, false));
  }
  function visibleBinding(id, foreign) {
    var b = currentBindings()[id];
    if (!b) return null;
    if (!foreign) return b;
    var mapped = b.exp3 ? exp3ToMotion(b.exp3) : null;
    return mapped && mapped.kind === 'expression' ? b : null;
  }
  function composeRunnable(action, depth) {
    var d = depth || 0;
    var steps = action.compose || [];
    var X = window.DemoVNExprAdapt;
    var foreign = !!(X && typeof X.active === 'function' && safe(function () { return X.active(); }, false));
    // On a non-Yui model vn-motion writes no Yui gesture switch (Param74...), so a gesture binding
    // (or an exp3 that maps to a gesture) shows nothing there; only an expression binding does.
    var bound = !!visibleBinding(action.id, foreign);
    return steps.some(function (s) {
      if (!s) return false;
      if (s.use === 'gesture') return !!s.name && s.name !== 'none' && (!foreign || bound);
      if (s.use === 'action') {
        // A nested action runs its pose and its own steps (execCompose, depth < 3).
        var nested = libIndex[s.id || s.name];
        if (!nested || d >= 3) return false;
        var ch = (nested.pose && nested.pose.channels) || {};
        return Object.keys(ch).length > 0 || composeRunnable(nested, d + 1);
      }
      return true;
    });
  }
  function coverageOf(action) {
    var ad = adapter();
    var cm = coreModel();
    var channels = (action.pose && action.pose.channels) || {};
    var names = Object.keys(channels);
    if (!names.length) {
      // No pose of its own: the action is its compose steps. If none of them can run on this
      // model (only Yui gesture switches, see composeRunnable), use the fallback.
      if ((action.compose || []).length && !composeRunnable(action)) return { resolved: 0, total: 1, ratio: 0 };
      return { resolved: 0, total: 0, ratio: 1 };
    }
    if (!ad || !cm || typeof ad.profile !== 'function') {
      return { resolved: 0, total: names.length, ratio: 0 };
    }
    var p = safe(function () { return ad.profile(cm); }, null);
    var map = (p && p.map) || {};
    var resolved = 0;
    names.forEach(function (ch) { if (map[ch]) resolved += 1; });
    return { resolved: resolved, total: names.length, ratio: names.length ? resolved / names.length : 1 };
  }

  // ---------------------------------------------------------------
  // Main playback
  // ---------------------------------------------------------------
  var stagePeek = { token: -1, dir: '' };   // the peek the current action's stage move started
  function execCompose(step, token, depth) {
    if (token !== seqToken) return;
    var mm = motion();
    if (!mm) return;
    var use = step && step.use;
    var name = step && step.name;
    if (use === 'expression' && typeof mm.expression === 'function') {
      safe(function () { mm.expression(name, { duration: 250 }); });
    } else if (use === 'gesture' && typeof mm.gesture === 'function') {
      safe(function () { mm.gesture(name); });
      if (name && name !== 'none') markGesture();
    } else if (use === 'blink' && typeof mm.blink === 'function') {
      safe(function () { mm.blink({ times: step.times || 1 }); });
    } else if (use === 'tilt' && typeof mm.tilt === 'function') {
      safe(function () { mm.tilt(step.deg || 15, { duration: 400 }); });
    } else if (use === 'peek' && typeof mm.peek === 'function') {
      // Library steps name the side either as dir or as name.
      var peekDir = step.dir || name || 'front';
      // The action's stage move already started this peek: a second call would restart it.
      if (stagePeek.token === token && stagePeek.dir === peekDir) return;
      safe(function () { mm.peek({ dir: peekDir, duration: 600 }); });
    } else if (use === 'unpeek' && typeof mm.unpeek === 'function') {
      safe(function () { mm.unpeek({ duration: 500 }); });
    } else if (use === 'shot' && typeof mm.shot === 'function') {
      safe(function () { mm.shot(name || 'MS', { duration: 400 }); });
    } else if (use === 'action') {
      // Library steps reference the nested action by id; run its pose and its own compose steps
      // (gestures, expressions...) under the same token, with a depth guard against cycles
      var nested = libIndex[step.id || name];
      var d = depth || 0;
      if (nested && d < 3) {
        runPose(nested, null, token);
        (nested.compose || []).forEach(function (sub) {
          var at = Math.max(0, Number(sub.at_ms) || 0);
          if (!at) { execCompose(sub, token, d + 1); return; }
          later(at, function () { execCompose(sub, token, d + 1); });
        });
      }
    }
  }

  // Runs pose.channels only (never touches the stage)
  function runPose(action, args, token) {
    var chans = (action.pose && action.pose.channels) || {};
    var intensity = args && typeof args.intensity === 'number'
      ? args.intensity
      : ((action.params && action.params.intensity && action.params.intensity.default) || 1);
    var next = Object.create(null);
    Object.keys(chans).forEach(function (ch) {
      next[ch] = chans[ch] * intensity;
    });
    // side mirroring (pose.mirror_on)
    var mirror = action.pose && action.pose.mirror_on;
    if (mirror && args && args.side && args.side === mirror.side) {
      (mirror.flip || []).forEach(function (ch) { if (next[ch]) next[ch] = -next[ch]; });
    }
    // If a previous pose is still active, fade it out before switching targets instead of jumping (which looked like two actions overlapping)
    var swap = weight > 0.05 && Object.keys(targets).length > 0 ? CROSS_OUT_MS : 0;
    installOverride();
    if (swap) {
      fadeTo(0, swap, function () {
        if (token !== seqToken) return;
        targets = next;
        fadeTo(1, 220);
      });
    } else {
      targets = next;
      fadeTo(1, 220);
    }
    var dur = swap + (action.duration_ms || 600) * (args && args.speed ? (1 / args.speed) : 1);
    if (action.hold === 'none') {
      later(dur, function () {
        if (token !== seqToken) return;
        fadeTo(0, 260, function () { if (token === seqToken) targets = Object.create(null); });
      });
    }
    return dur;
  }

  // ---------------------------------------------------------------
  // Action queue: if the current action hasn't finished, new actions wait until it ends naturally.
  // (Preempting immediately made back-to-back actions overlap.)
  //   - busyUntil: when the current action finishes (stage move + pose duration, at least MIN_SHOW_MS)
  //   - at most MAX_QUEUE pending; beyond that the oldest is dropped (newer ones fit the current line better)
  //   - args.now = true preempts immediately (used by the action browser to preview one by one)
  // ---------------------------------------------------------------
  var MIN_SHOW_MS = 700;      // even short actions stay visible this long
  var CROSS_OUT_MS = 160;     // fade-out of the old pose when switching
  var MAX_QUEUE = 2;
  var queue = [];
  var queueTimer = null;
  var busyUntil = 0;

  function nowMs() { return (window.performance && performance.now) ? performance.now() : Date.now(); }

  // stage: the stage move that actually runs (the requested action's, also when the pose falls back).
  function estimateMs(action, args, stage) {
    if (!action) return 0;
    var st = stage || action.stage || {};
    var stageDur = st.peek ? 650 : (st.shot ? 450 : (st.exit ? 1050 : 0));
    var dur = (action.duration_ms || 600) * (args && args.speed ? (1 / args.speed) : 1);
    var tail = action.hold === 'none' ? 260 : 0;
    var compose = 0;
    (action.compose || []).forEach(function (c) { compose = Math.max(compose, Number(c && c.at_ms) || 0); });
    return stageDur + Math.max(MIN_SHOW_MS, dur, compose + 300) + tail;
  }

  /** Time left for the current + queued actions (the player uses it to advance action-only beats) */
  function remaining() {
    var t = Math.max(0, busyUntil - nowMs());
    queue.forEach(function (q) { t += estimateMs(libIndex[q.id], q.args) + CROSS_OUT_MS; });
    return Math.round(t);
  }

  function clearQueue(reason) {
    if (queueTimer) { clearTimeout(queueTimer); queueTimer = null; }
    var pending = queue; queue = [];
    pending.forEach(function (q) { q.resolve({ id: q.id, ok: false, reason: reason || 'cancelled', chain: [] }); });
  }

  function drainQueue() {
    queueTimer = null;
    if (!queue.length) return;
    var wait = busyUntil - nowMs();
    if (wait > 0) { queueTimer = setTimeout(drainQueue, wait); return; }
    var q = queue.shift();
    q.resolve(startAction(q.id, q.args));
    if (queue.length) queueTimer = setTimeout(drainQueue, Math.max(0, busyUntil - nowMs()));
  }

  function play(id, args) {
    args = args || {};
    if (!libIndex[id]) {
      lastReport = { id: id, ok: false, reason: 'unknown_action', chain: [] };
      return Promise.resolve(lastReport);
    }
    if (args.now) { clearQueue('preempted'); return Promise.resolve(startAction(id, args)); }
    if (!queue.length && nowMs() >= busyUntil) return Promise.resolve(startAction(id, args));
    return new Promise(function (resolve) {
      if (queue.length >= MAX_QUEUE) {
        var dropped = queue.shift();
        dropped.resolve({ id: dropped.id, ok: false, reason: 'dropped_queue_full', chain: [] });
      }
      queue.push({ id: id, args: args, resolve: resolve });
      if (!queueTimer) queueTimer = setTimeout(drainQueue, Math.max(0, busyUntil - nowMs()));
    });
  }

  // Bindings: exp3 file (mapped to a vn-motion gesture/expression name) or motion3 (idle only).
  // But if the action's compose declares an expression explicitly, that wins; otherwise the
  // binding distorts the meaning (expr.surprised is bound to z2, which is "flustered", not surprised).
  function applyBinding(id, action, report) {
    var bind = currentBindings()[id];
    if (!bind || !motion()) return;
    // What was called and what can be seen are kept apart: on a non-Yui model a gesture
    // binding is called but shows nothing (vn-motion writes no Yui switch there), so it is
    // recorded in invokedBinding only and must not stop a visible fallback binding later.
    var visible = !!visibleBinding(id, foreignModel());
    function used(label, anyModel) {
      report.invokedBinding = label;
      if (visible || anyModel) report.usedBinding = label;
    }
    var composeOwnsExpression = composeHasExpression(action);
    if (bind.gesture) {
      safe(function () { motion().gesture(bind.gesture); });
      markGesture();
      used('gesture:' + bind.gesture);
    } else if (bind.exp3) {
      var mapped = exp3ToMotion(bind.exp3);
      if (mapped && mapped.kind === 'gesture') {
        safe(function () { motion().gesture(mapped.name); });
        markGesture();
        used('exp3→gesture:' + mapped.name);
      } else if (mapped && mapped.kind === 'expression' && composeOwnsExpression) {
        // The action's own expression wins; skip the binding (recorded in the report for debugging)
        report.bindingSkipped = 'exp3:' + bind.exp3 + '（动作自带 ' +
          '(compose) 语义优先）';
      } else if (mapped && mapped.kind === 'expression') {
        safe(function () { motion().expression(mapped.name, { duration: 250 }); });
        used('exp3→expression:' + mapped.name);
      } else if (!mapped) {
        // Unmapped (e.g. yyy dizzy eyes): don't force an expression, leave it to pose.channels
        report.bindingSkipped = 'exp3:' + bind.exp3 + '（无对应表情）';
      }
    }
    if (bind.motion3_group && action.category === 'idle') {
      safe(function () { motion().motion(bind.motion3_group); });
      used('motion:' + bind.motion3_group, true);   // the model's own motion: visible on any model
    }
  }

  function startAction(id, args) {
    args = args || {};
    var action = libIndex[id];
    seqToken += 1;
    var token = seqToken;
    clearTimers();
    // Clear any gesture left by the previous action first (otherwise e.g. "cover mouth" stays on)
    clearGesture();
    holdMode = action.hold || 'none';
    var chain = [id];
    var report = { id: id, ok: true, chain: chain, coverage: null, fellBack: false, usedBinding: null };

    // 1. Bindings first (see applyBinding); a fallback chosen below gets its own binding too.
    applyBinding(id, action, report);

    // 2. Coverage: if more than half the channels can't be resolved, use the fallback chain
    var cov = coverageOf(action);
    report.coverage = cov;
    if (cov.total > 0 && cov.ratio < 0.5) {
      var fb = findPlayableFallback(action, 0);
      if (fb && fb !== id) {
        chain.push(fb);
        report.fellBack = true;
        action = libIndex[fb] || action;
        // The chosen fallback plays with its own binding (that is what made it playable here),
        // unless the requested action's binding already played: never two gestures at once.
        if (!report.usedBinding) applyBinding(fb, action, report);
      }
    }

    // 3. Stage-level actions: run the stage move first, then the pose one beat later.
    //    The requested action's stage move is kept when its pose / gestures fall back: an exit
    //    must still take her off stage on a model that cannot wave goodbye.
    var stageDur = 0;
    var stageOps = (libIndex[id] && libIndex[id].stage) || action.stage;
    if (stageOps) {
      var mm2 = motion();
      if (mm2 && stageOps.peek && typeof mm2.peek === 'function') {
        stagePeek = { token: token, dir: stageOps.peek };
        safe(function () { mm2.peek({ dir: stageOps.peek, duration: 600 }); }); stageDur = 650;
      } else if (mm2 && stageOps.shot && typeof mm2.shot === 'function') {
        safe(function () { mm2.shot(stageOps.shot, { duration: 400 }); }); stageDur = 450;
      } else if (mm2 && stageOps.exit && typeof mm2.exit === 'function') {
        safe(function () { mm2.exit({ dx: 40, scale: 0.92, duration: 1000 }); }); stageDur = 1050;
      }
    }

    var startDelay = stageDur;
    later(startDelay, function () {
      if (token !== seqToken) return;
      var dur = runPose(action, args, token);
      // 4. compose steps: at_ms counts from the start of the pose (this callback already ran
      //    after the stage move), the same timing estimateMs() uses for busyUntil.
      (action.compose || []).forEach(function (step) {
        var at = Math.max(0, Number(step.at_ms) || 0);
        if (!at) { execCompose(step, token); return; }
        later(at, function () { execCompose(step, token); });
      });
      // 5. If no channel is playable at all, fall back to neutral
      if (cov.total > 0 && cov.ratio === 0 && (!action.compose || !action.compose.length)) {
        safe(function () { if (motion()) motion().expression('neutral', { duration: 250 }); });
        chain.push('expr.neutral');
        report.fellBack = true;
      }
    });

    // Record when this action finishes (including the pose-switch fade-out)
    // The stage move that ran (stageOps, kept from the requested action) is part of the time: the
    // fallback's pose only starts after it, and the next action must not cut the exit short.
    busyUntil = nowMs() + estimateMs(action, args, stageOps) + (weight > 0.05 ? CROSS_OUT_MS : 0);
    report.busyMs = Math.round(busyUntil - nowMs());
    lastReport = report;
    return report;
  }

  function findPlayableFallback(action, depth) {
    if (depth > 3) return null;
    var list = action.fallback || [];
    for (var i = 0; i < list.length; i++) {
      var a = libIndex[list[i]];
      if (!a) continue;
      var cov = coverageOf(a);
      // A candidate whose compose cannot run here (a Yui-only gesture on another model) is no
      // better than the action it replaces: keep looking further down the chain.
      var hasCompose = a.compose && a.compose.length && composeRunnable(a);
      if (cov.ratio >= 0.5 || hasCompose) return a.id;
      var deeper = findPlayableFallback(a, depth + 1);
      if (deeper) return deeper;
    }
    return libIndex['expr.neutral'] ? 'expr.neutral' : null;
  }

  // exp3 gestures (implemented by vn-motion as transient expressions) stay on until cleared explicitly.
  // Track whether a gesture was played and call gesture('none') on action switch / finish.
  var gestureActive = false;
  function clearGesture() {
    if (!gestureActive) return;
    var mm = motion();
    if (mm && typeof mm.gesture === 'function') {
      safe(function () { mm.gesture('none'); });
    }
    gestureActive = false;
  }
  function markGesture() { gestureActive = true; }

  function stop() {
    seqToken += 1;
    clearQueue('stopped');
    busyUntil = 0;
    clearTimers();
    targets = Object.create(null);
    weight = 0;
    removeOverride();
    clearGesture();      // clear leftover gesture on stop
  }

  // ---------------------------------------------------------------
  // Text -> action matching: weighted coverage length with greedy span claiming.
  // 'shyly turns away' matches turn_away on both 'shy' and 'turn around' (5 chars),
  // beating shy.basic which only matches 'shy' (2 chars).
  // ---------------------------------------------------------------
  var CATEGORY_WEIGHT = { stage: 5, emo: 4, pose: 4, gest: 3, react: 3, look: 2, idle: 1, expr: 0 };
  var SEG_SPLIT = /[。！？!?；;\n，,]+/;

  // Index and shared-tag set
  //   - weight = category weight + id depth * 0.8 (more id segments => more specific)
  //   - no penalty by tag count (an earlier (4 - tag_count) went negative with more than 4 tags)
  var matchIndex = null;
  var sharedTags = null;

  function buildMatchIndex() {
    matchIndex = [];
    var owners = {};
    lib.forEach(function (a) {
      if (!a || !a.id) return;
      var w = (CATEGORY_WEIGHT[a.category] || 0)
            + ((String(a.id).split('.').length - 2) * 0.8);
      (a.tags || []).forEach(function (tag) {
        if (!tag) return;
        matchIndex.push({ tag: tag, id: a.id, w: w });
        (owners[tag] = owners[tag] || {})[a.id] = 1;
      });
    });
    sharedTags = {};
    Object.keys(owners).forEach(function (t) {
      if (Object.keys(owners[t]).length > 1) sharedTags[t] = 1;
    });
    // longer tags first, then higher weight
    matchIndex.sort(function (x, y) {
      return (y.tag.length - x.tag.length) || (y.w - x.w);
    });
  }

  // Support for shared tags: 1.0 = has independent evidence, 0.45 = only shared tags
  function supportScore(aid, seg, hitTags) {
    var independent = hitTags.filter(function (t) { return !sharedTags[t]; });
    if (independent.length) return 1.0;
    var a = libIndex[aid];
    var tags = (a && a.tags) || [];
    var extra = 0;
    tags.forEach(function (t) {
      if (hitTags.indexOf(t) !== -1) return;
      if (seg.indexOf(t) >= 0) extra += 1;
    });
    return extra ? 1.0 : 0.45;
  }

  function matchSegment(seg) {
    if (!seg) return [];
    if (!matchIndex) buildMatchIndex();
    // 1) collect every tag hit position per action in this segment
    var perAction = {};
    matchIndex.forEach(function (rec) {
      var tag = rec.tag, from = 0, at;
      while ((at = seg.indexOf(tag, from)) !== -1) {
        (perAction[rec.id] = perAction[rec.id] || []).push([at, at + tag.length, tag, rec.w]);
        from = at + 1;
      }
    });
    // 2) score: covered length * (1 + weight * 0.25) * support
    var scored = [];
    Object.keys(perAction).forEach(function (aid) {
      var spans = perAction[aid].slice().sort(function (x, y) { return x[0] - y[0]; });
      var picked = [], lastEnd = -1;
      spans.forEach(function (sp) {
        if (sp[0] >= lastEnd) { picked.push(sp); lastEnd = sp[1]; }
      });
      var covered = 0;
      picked.forEach(function (sp) { covered += sp[1] - sp[0]; });
      if (!covered) return;
      var w = picked[0][3];
      var hitTags = picked.map(function (sp) { return sp[2]; });
      var support = supportScore(aid, seg, hitTags);
      scored.push({
        id: aid, score: covered * (1 + w * 0.25) * support,
        support: support, spans: picked, at: picked[0][0]
      });
    });
    // 3) greedily claim spans by descending score (no two actions share the same text)
    scored.sort(function (x, y) { return (y.score - x.score) || (x.at - y.at); });
    var taken = [];
    var hits = [];
    scored.forEach(function (item) {
      var free = item.spans.filter(function (sp) {
        for (var i = sp[0]; i < sp[1]; i++) { if (taken[i]) return false; }
        return true;
      });
      if (!free.length) return;
      free.forEach(function (sp) { for (var i = sp[0]; i < sp[1]; i++) taken[i] = true; });
      hits.push({ id: item.id, tag: free[0][2], at: free[0][0], score: item.score });
    });
    hits.sort(function (x, y) { return x.at - y.at; });
    return hits;
  }

  // ---------------------------------------------------------------
  // Other languages: library.json tags are Simplified Chinese only. ALIASES adds English
  // (whole words, any case, common inflections) and Japanese / Traditional Chinese forms per
  // action id. The CJK forms only use spellings that cannot occur in Simplified Chinese text
  // (kana, or traditional characters), so Chinese results are exactly what the tags give.
  // Alias hits are found separately (longest phrase first) and merged by position.
  // ---------------------------------------------------------------
  var HER = '(?:her|his|my|their|your) ';
  var ALIASES = {
    'look.nod': { en: 'nod(?:s|ded|ding)?(?: ' + HER + 'head)?', cjk: 'うなず|頷|こくり|コクリ|點頭|點點頭' },
    'look.nod_eager': { en: 'nod(?:s|ded|ding)? (?:eagerly|vigorously|enthusiastically|repeatedly|quickly)', cjk: '何度もうなず|何度も頷|こくこく|連連點頭|連忙點頭|使勁點頭' },
    'look.shake': { en: '(?:shak(?:e|es|ing)|shook) (?:' + HER + ')?head', cjk: '首を横に振|首を振|搖頭' },
    'look.shake_soft': { en: '(?:shak(?:e|es|ing)|shook) (?:' + HER + ')?head (?:gently|slightly|softly)', cjk: '輕輕搖頭|微微搖頭' },
    'look.tilt': { en: '(?:tilt(?:s|ed|ing)?|cock(?:s|ed|ing)?) (?:' + HER + ')?head|head tilt', cjk: '首をかしげ|首を傾げ|歪頭' },
    'look.away': { en: '(?:look(?:s|ed|ing)?|glanc(?:e|es|ed|ing)|turn(?:s|ed|ing)? ' + HER + '(?:eyes|gaze)) away|avert(?:s|ed|ing)? ' + HER + '(?:eyes|gaze)',
                   cjk: '目をそら|目を逸ら|視線をそら|視線を逸ら|視線を外|目をそむけ|移開視線|別開視線|躲閃' },
    'look.down': { en: 'look(?:s|ed|ing)? down|lower(?:s|ed|ing)? ' + HER + '(?:eyes|gaze)', cjk: 'うつむ|俯い|目を伏せ|下を向|低頭|垂下眼簾' },
    'look.up': { en: 'look(?:s|ed|ing)? up', cjk: '見上げ|上を向|顔を上げ|抬頭|抬起頭' },
    'look.at_you': { en: '(?:look(?:s|ed|ing)?|star(?:e|es|ed|ing)|gaz(?:e|es|ed|ing)) at you|meet(?:s|ing)? your (?:eyes|gaze)', cjk: '見つめ|注視|對視|看著你' },
    'look.side_glance': { en: 'side(?:-| )?(?:glance|eye)|glanc(?:e|es|ed|ing) sideways', cjk: '横目で|ちらっと見|ちらりと見' },
    'idle.look_around': { en: '(?:look(?:s|ed|ing)?|glanc(?:e|es|ed|ing)) around', cjk: 'きょろきょろ|キョロキョロ|見回|辺りを見|張望' },
    'look.eye_roll': { en: 'roll(?:s|ed|ing)? ' + HER + 'eyes|eye ?roll', cjk: '白目をむ|呆れた目' },
    'emo.shy.basic': { en: 'shy(?:ly)?|bashful(?:ly)?', cjk: '照れ|恥ずかし' },
    'emo.shy.turn_away': { en: '(?:shy(?:ly)? )?turn(?:s|ed|ing)? (?:around|away)', cjk: '轉身|轉過身' },
    'emo.shy.peek_back': { en: 'peek(?:s|ed|ing)?|sneak(?:s|ed|ing)? a (?:look|glance|peek)', cjk: 'チラ見|ちら見|こっそり見|盗み見|振り返' },
    'pose.back_turned': { en: 'turn(?:s|ed|ing)? ' + HER + 'back', cjk: '背を向け|後ろを向|背過身' },
    'gest.wave.right': { en: 'wav(?:e|es|ed|ing)(?: ' + HER + 'hand| goodbye| hello)?', cjk: '手を振|揮手|揮揮手' },
    'gest.beckon': { en: 'beckon(?:s|ed|ing)?|wav(?:e|es|ed|ing) (?:you|me) over', cjk: '手招き' },
    'emo.grateful': { en: 'bow(?:s|ed|ing)?(?: (?:deeply|politely|' + HER + 'head))?', cjk: 'お辞儀|おじぎ|頭を下げ' },
    'emo.happy.soft': { en: 'smil(?:e|es|ed|ing)(?: (?:softly|gently|warmly|faintly))?', cjk: '微笑ん|微笑み|ほほえ|にっこり|にこっ|にこにこ|淺淺一笑' },
    'emo.happy.beam': { en: 'grin(?:s|ned|ning)?|beam(?:s|ed|ing)?', cjk: '満面の笑み' },
    'react.giggle_burst': { en: 'laugh(?:s|ed|ing)?|burst(?:s|ing)? (?:out )?laughing', cjk: '笑い出|吹き出|噴き出|笑出聲' },
    'pose.lean_back_laugh': { en: 'laugh(?:s|ed|ing)? (?:out loud|hard|heartily)', cjk: '大笑い|爆笑し' },
    'emo.happy.giggle': { en: 'giggl(?:e|es|ed|ing)|snicker(?:s|ed|ing)?', cjk: 'くすくす|クスクス|くすっ|クスッ' },
    'react.snort': { en: 'chuckl(?:e|es|ed|ing)', cjk: 'ふっと笑|鼻で笑|輕笑' },
    'emo.tease': { en: 'smirk(?:s|ed|ing)?|mischievous(?:ly)?|teas(?:e|es|ed|ing)', cjk: 'にやり|ニヤリ|にやっ|ニヤッ|にやにや|ニヤニヤ|壞笑' },
    'react.sigh': { en: 'sigh(?:s|ed|ing)?', cjk: 'ため息|ためいき|嘆氣|嘆了口氣' },
    'emo.relieved': { en: 'sigh(?:s|ed|ing)? (?:in|with) relief|relieved', cjk: 'ほっと|胸をなで下ろ|胸を撫で下ろ|鬆了口氣' },
    'pose.arms_crossed': { en: '(?:cross(?:es|ed|ing)?|fold(?:s|ed|ing)?) ' + HER + 'arms|arms (?:crossed|folded)|(?:crossed|folded) arms', cjk: '腕を組|腕組み|雙手抱胸|兩臂交叉|交叉雙臂' },
    'pose.hands_hips': { en: 'hands on ' + HER + 'hips|arms akimbo', cjk: '腰に手を|雙手叉腰' },
    'react.blush_sudden': { en: 'blush(?:es|ed|ing)?|flush(?:es|ed|ing)?|turn(?:s|ed|ing)? (?:bright )?red', cjk: '顔を赤ら|顔が赤|頬を染め|赤くな|臉一紅|臉紅' },
    'gest.cover_mouth': { en: '(?:cover(?:s|ed|ing)?|hid(?:e|es|ing)) ' + HER + 'mouth|hand over ' + HER + 'mouth', cjk: '口を押さえ|口元を押さえ|口に手を|口元に手を|摀嘴' },
    'emo.embarrassed.cover': { en: '(?:cover(?:s|ed|ing)?|hid(?:e|es|ing)) ' + HER + 'face|face ?palm(?:s|ed)?', cjk: '顔を覆|顔を隠|手で顔を|摀臉' },
    'gest.clap': { en: 'clap(?:s|ped|ping)?(?: ' + HER + 'hands)?|applaud(?:s|ed|ing)?', cjk: '手を叩|手をたた|パチパチ' },
    'emo.happy.bounce': { en: 'jump(?:s|ed|ing)?(?: (?:up and down|for joy|happily))?|hop(?:s|ped|ping)?|bounc(?:e|es|ed|ing)', cjk: '跳ね|ぴょん|ピョン' },
    'react.startle': { en: 'startl(?:e|es|ed|ing)|jump(?:s|ed)? (?:in surprise|back)', cjk: 'びくっ|ビクッ|びっくり|嚇了一跳|嚇一跳' },
    'react.gasp': { en: 'gasp(?:s|ed|ing)?', cjk: '息をのむ|息を呑|息を飲' },
    'react.flinch': { en: 'flinch(?:es|ed|ing)?', cjk: 'すくみ|ひるん|怯ん' },
    'pose.lean_in': { en: '(?:step(?:s|ped|ping)?|mov(?:e|es|ed|ing)|draw(?:s|ing)?|drew|lean(?:s|ed|ing)?|get(?:s|ting)?|come(?:s)?|came) closer|lean(?:s|ed|ing)? (?:in|forward)',
                      cjk: '近づ|身を乗り出|湊近|湊過來|靠過來' },
    'pose.lean_back': { en: '(?:step(?:s|ped|ping)?|lean(?:s|ed|ing)?|pull(?:s|ed|ing)?) back|back(?:s|ed|ing)? away', cjk: '後ずさ|あとずさ|一歩下が|身を引|後退|退開' },
    'pose.spin_away': { en: 'spin(?:s|ning)? (?:around|away)|spun (?:around|away)|whirl(?:s|ed|ing)? around', cjk: 'くるりと|くるっと|猛地轉身' },
    'gest.think': { en: 'think(?:s|ing)|ponder(?:s|ed|ing)?|hand on ' + HER + 'chin|deep in thought', cjk: '考え込|首をひね|托著腮' },
    'gest.cheer': { en: 'thumbs? up|fist pump|pump(?:s|ed|ing)? ' + HER + 'fist|cheer(?:s|ed|ing)?', cjk: 'ガッツポーズ|拳を握|親指を立て' },
    'gest.heart': { en: 'mak(?:e|es|ing) a heart|finger heart|heart (?:sign|gesture|shape)', cjk: 'ハートを作|指ハート' },
    'gest.shh': { en: 'shh+|finger (?:to|on) ' + HER + 'lips', cjk: '人差し指を口|人差し指を唇|しーっ|シーッ' },
    'gest.scratch_head': { en: 'scratch(?:es|ed|ing)? (?:' + HER + ')?(?:head|the back of ' + HER + 'head)', cjk: '頭をかい|頭を掻|頭をか|撓頭' },
    'gest.hand_chest': { en: '(?:hand|hands|clutch(?:es|ed|ing)?|press(?:es|ed|ing)? a hand)(?: (?:on|over|to))? ' + HER + '(?:chest|heart)', cjk: '胸に手を|胸を押さえ' },
    'gest.point_you': { en: 'point(?:s|ed|ing)? at you', cjk: 'あなたを指差|あなたを指さ' },
    'gest.point_self': { en: 'point(?:s|ed|ing)? (?:at|to) (?:herself|himself|myself)', cjk: '自分を指差|自分を指さ|指著自己' },
    'emo.fear.tremble': { en: 'trembl(?:e|es|ed|ing)|shak(?:e|es|ing) with fear', cjk: '震え|ぶるぶる|ガタガタ|發抖|顫抖' },
    'react.shiver': { en: 'shiver(?:s|ed|ing)?', cjk: '身震い|寒氣' },
    'react.yawn': { en: 'yawn(?:s|ed|ing)?', cjk: 'あくび' },
    'react.sneeze': { en: 'sneez(?:e|es|ed|ing)|achoo', cjk: 'くしゃみ|噴嚏' },
    'react.cough': { en: 'cough(?:s|ed|ing)?|clear(?:s|ed|ing)? ' + HER + 'throat', cjk: '咳払い|咳き込|こほん|コホン' },
    'react.tongue_out': { en: '(?:stick(?:s|ing)?|stuck) ' + HER + 'tongue out|tongue out', cjk: '舌を出|あっかんべ|吐舌頭' },
    'emo.sulky': { en: 'pout(?:s|ed|ing)?|sulk(?:s|ed|ing)?', cjk: '頬を膨らま|ふくれ|むくれ|口を尖ら' },
    'emo.angry.huff': { en: 'hmph|huff(?:s|ed|ing)?', cjk: 'ぷいっ|ぷいと|そっぽを向' },
    'emo.angry.glare': { en: 'glar(?:e|es|ed|ing)|scowl(?:s|ed|ing)?', cjk: 'にらみ|にらむ|にらん|睨み|睨む|睨ん' },
    'emo.worried': { en: 'frown(?:s|ed|ing)?|furrow(?:s|ed|ing)? ' + HER + 'brows?', cjk: '眉をひそめ|眉を寄せ|顔をしかめ|皺眉' },
    'emo.sad.tearful': { en: 'tear(?:s|ed|ing)? up|teary|tearful(?:ly)?|eyes (?:well|welling) up|wip(?:e|es|ed|ing) (?:away )?' + HER + 'tears', cjk: '涙ぐ|涙を拭|目を潤ま|眼淚' },
    'emo.sad.sob': { en: 'sob(?:s|bed|bing)?|cr(?:y|ies|ied|ying)', cjk: '泣き出|すすり泣|しくしく|泣いて|泣く' },
    'emo.sad.downcast': { en: 'downcast|(?:hang(?:s|ing)?|hung) ' + HER + 'head|slump(?:s|ed|ing)? ' + HER + 'shoulders', cjk: 'しょんぼり|肩を落と|垂頭喪氣' },
    'pose.shrink': { en: 'shrink(?:s|ing)? back|shrank back|cower(?:s|ed|ing)?|hunch(?:es|ed|ing)? ' + HER + 'shoulders', cjk: '縮こま|身をすくめ|縮起來' },
    'pose.chest_out': { en: 'puff(?:s|ed|ing)? (?:out )?' + HER + 'chest|chest out|proudly', cjk: '胸を張|ドヤ顔' },
    'idle.fidget': { en: 'fidget(?:s|ed|ing)?|twiddl(?:e|es|ed|ing)', cjk: 'そわそわ|ソワソワ' },
    'emo.shy.fidget': { en: 'squirm(?:s|ed|ing)?', cjk: 'もじもじ|モジモジ' },
    'idle.stretch': { en: 'stretch(?:es|ed|ing)?', cjk: '伸びをす|伸びをし|背伸び|伸懶腰' },
    'idle.breath_deep': { en: '(?:take|takes|took|taking) a deep breath|deep breath', cjk: '深く息を|深呼吸し' },
    'idle.doze': { en: 'doz(?:e|es|ed|ing)(?: off)?|nod(?:s|ded|ding)? off', cjk: 'うとうと|ウトウト|居眠り' }
  };

  // Lookbehind is missing before Safari 16.4: there a word boundary stands in for it (same
  // result for the letter-initial English words used here); elsewhere the pattern is unchanged.
  var LOOKBEHIND = (function () { try { return new RegExp('(?<![a-z])a').test('a'); } catch (e) { return false; } })();
  // English alternatives match whole words only ("nod" but not "node"), any case.
  function enWords(words) { return (LOOKBEHIND ? '(?<![a-z])' : '\\b') + '(?:' + words + ')(?![a-z])'; }
  var aliasIndex = null;
  function buildAliasIndex() {
    aliasIndex = [];
    Object.keys(ALIASES).forEach(function (id) {
      var a = ALIASES[id];
      if (!libIndex[id]) return;   // only actions the loaded library has
      var w = (CATEGORY_WEIGHT[libIndex[id].category] || 0) + ((String(id).split('.').length - 2) * 0.8);
      // A pattern this engine cannot compile is skipped; the other aliases still build.
      if (a.en) { try { aliasIndex.push({ re: new RegExp(enWords(a.en), 'gi'), id: id, w: w }); } catch (e) { } }
      if (a.cjk) { try { aliasIndex.push({ re: new RegExp(a.cjk, 'g'), id: id, w: w }); } catch (e) { } }
    });
  }
  // Longest phrase wins its text ("nods off" -> doze, not nod); ties go to the more specific action.
  function matchAliases(seg) {
    if (!aliasIndex) buildAliasIndex();
    var spans = [];
    aliasIndex.forEach(function (rec) {
      var m;
      rec.re.lastIndex = 0;
      while ((m = rec.re.exec(seg)) !== null) {
        if (!m[0]) { rec.re.lastIndex += 1; continue; }
        spans.push({ id: rec.id, tag: m[0], at: m.index, end: m.index + m[0].length, w: rec.w });
      }
    });
    if (!spans.length) return [];
    spans.sort(function (x, y) { return ((y.end - y.at) - (x.end - x.at)) || (y.w - x.w) || (x.at - y.at); });
    var taken = [], hits = [];
    spans.forEach(function (sp) {
      for (var i = sp.at; i < sp.end; i++) { if (taken[i]) return; }
      for (var j = sp.at; j < sp.end; j++) taken[j] = true;
      hits.push({ id: sp.id, tag: sp.tag, at: sp.at, score: (sp.end - sp.at) * (1 + sp.w * 0.25), alias: true });
    });
    hits.sort(function (x, y) { return x.at - y.at; });
    return hits;
  }

  function match(text) {
    if (!text) return [];
    var src = String(text);
    var segs = src.split(SEG_SPLIT);
    var chosen = [], pos = 0;
    segs.forEach(function (seg) {
      if (!seg) return;
      // Hit positions are segment-relative; shift them to full-text offsets so ordering follows the text
      var off = src.indexOf(seg, pos);
      if (off < 0) off = pos;
      pos = off + seg.length;
      matchSegment(seg).concat(matchAliases(seg)).forEach(function (h) { h.at += off; chosen.push(h); });
    });
    var seen = {}, out = [];
    chosen.sort(function (x, y) { return x.at - y.at; });
    chosen.forEach(function (h) {
      if (seen[h.id]) return;
      seen[h.id] = 1;
      out.push(h);
    });
    return out;
  }

  // ---------------------------------------------------------------
  // Wiring: act hook + actor snapshot + cleanup on finish
  // ---------------------------------------------------------------
  function wireHooks() {
    var vn = window.DemoVN;
    if (vn && typeof vn.registerHook === 'function') {
      vn.registerHook('act', function (args) {
        if (args && args.id) play(args.id, args);
        return [];   // insert no new steps
      });
    }
    // Live AI acting: match parenthesised action text in the actor's reply and play it
    window.addEventListener('demovnactor:snapshot', function (e) {
      var snap = e.detail || {};
      var perf = latestPerformance(snap);
      if (!perf) return;
      var re = /（([^）]*)）/g, m;
      while ((m = re.exec(perf)) !== null) {
        var hits = match(m[1]);
        if (hits.length) play(hits[0].id, {});
      }
    });
    window.addEventListener('demovn:finish', stop);
    window.addEventListener('demovn:stop', stop);
  }

  function latestPerformance(snap) {
    var s = snap.session || {};
    var hist = s.performance_history || [];
    if (hist.length) return hist[hist.length - 1].performance || '';
    if (s.opening_performance) return s.opening_performance.performance || '';
    return '';
  }

  // ---------------------------------------------------------------
  // Init
  // ---------------------------------------------------------------
  loadLibrary().then(function () { return loadBindings(); }).then(function () {
    wireHooks();
    watchForModel();   // model loads after this script: reload bindings once ready
    safe(function () { window.dispatchEvent(new CustomEvent('demovnactions:ready', { detail: { count: lib.length } })); });
  });

  window.DemoVNActions = {
    play: play,
    remaining: remaining,
    queued: function () { return queue.map(function (q) { return q.id; }); },
    list: function () { return lib.slice(); },
    lastReport: function () { return lastReport; },
    match: match,
    stop: stop,
    coverage: function (id) { var a = libIndex[id]; return a ? coverageOf(a) : null; },
    overrideCount: overrideCount,
    bindingCount: function () { return Object.keys(bindings).length; },
    modelKey: modelKey,
    RELOAD: function () { return loadLibrary().then(loadBindings); }
  };
})();
