/*!
 * vn-actions.js - runtime for the preset action library.
 *
 * Schema: static/gal/stage/actions/schema.json.
 *
 * Three portable layers:
 *   1. Action definitions  /static/gal/stage/actions/library.json (semantic channels only, so they
 *      work across models; falls back to built-in stub data if missing)
 *   2. Model bindings      /static/gal/stage/actions/bindings/<model_key>.json (optional; exp3 / motion3)
 *   3. This runtime        translates 1 + 2 into public DemoVNMotion calls + setTemporaryPoseOverride
 *
 * Public API:
 *   window.DemoVNActions.play(id, args)   play an action, returns Promise<report>
 *   window.DemoVNActions.list()           copy of the action library array
 *   window.DemoVNActions.lastReport()     fallback/coverage report of the last play
 *   window.DemoVNActions.match(text)      match text to action ids via tags
 *   window.DemoVNActions.stop()           clear the action pose immediately
 *
 * Touches no other files: hooks in via vn-player's `act` hook op and listens to demovnactor:snapshot.
 * Priority 40 < vn-motion's 50, so peek/expressions always win.
 */
(function () {
  'use strict';

  var ACT_SOURCE = 'demo_actions';
  var ACT_PRIORITY = 40;
  var LIB_URL = '/static/gal/stage/actions/library.json';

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
  }

  function loadLibrary() {
    setLibrary(STUB_LIB);         // stub data first so the page is usable immediately
    return fetch(LIB_URL, { cache: 'no-store' })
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
    var url = '/static/gal/stage/actions/bindings/' + bindingFileName(key) + '.json';
    return fetch(url, { cache: 'no-store' })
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
  function ensureBindingsLoaded() {
    if (Object.keys(bindings).length > 0) return Promise.resolve(bindings);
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
  function coverageOf(action) {
    var ad = adapter();
    var cm = coreModel();
    var channels = (action.pose && action.pose.channels) || {};
    var names = Object.keys(channels);
    if (!names.length) return { resolved: 0, total: 0, ratio: 1 };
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
      safe(function () { mm.peek({ dir: step.dir || 'front', duration: 600 }); });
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

  function estimateMs(action, args) {
    if (!action) return 0;
    var st = action.stage || {};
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

    // 1. Bindings first: exp3 file (mapped to a vn-motion gesture/expression name) or motion3 (idle only).
    //    But if the action's compose declares an expression explicitly, that wins; otherwise the
    //    binding distorts the meaning (expr.surprised is bound to z2, which is "flustered", not surprised).
    var bind = bindings[id];
    if (bind && motion()) {
      var composeOwnsExpression = composeHasExpression(action);
      if (bind.gesture) {
        safe(function () { motion().gesture(bind.gesture); });
        markGesture();
        report.usedBinding = 'gesture:' + bind.gesture;
      } else if (bind.exp3) {
        var mapped = exp3ToMotion(bind.exp3);
        if (mapped && mapped.kind === 'gesture') {
          safe(function () { motion().gesture(mapped.name); });
          markGesture();
          report.usedBinding = 'exp3→gesture:' + mapped.name;
        } else if (mapped && mapped.kind === 'expression' && composeOwnsExpression) {
          // The action's own expression wins; skip the binding (recorded in the report for debugging)
          report.bindingSkipped = 'exp3:' + bind.exp3 + '（动作自带 ' +
            '(compose) 语义优先）';
        } else if (mapped && mapped.kind === 'expression') {
          safe(function () { motion().expression(mapped.name, { duration: 250 }); });
          report.usedBinding = 'exp3→expression:' + mapped.name;
        } else if (!mapped) {
          // Unmapped (e.g. yyy dizzy eyes): don't force an expression, leave it to pose.channels
          report.bindingSkipped = 'exp3:' + bind.exp3 + '（无对应表情）';
        }
      }
      if (bind.motion3_group && action.category === 'idle') {
        safe(function () { motion().motion(bind.motion3_group); });
        report.usedBinding = 'motion:' + bind.motion3_group;
      }
    }

    // 2. Coverage: if more than half the channels can't be resolved, use the fallback chain
    var cov = coverageOf(action);
    report.coverage = cov;
    if (cov.total > 0 && cov.ratio < 0.5) {
      var fb = findPlayableFallback(action, 0);
      if (fb && fb !== id) {
        chain.push(fb);
        report.fellBack = true;
        action = libIndex[fb] || action;
      }
    }

    // 3. Stage-level actions: run the stage move first, then the pose one beat later
    var stageDur = 0;
    if (action.stage) {
      var mm2 = motion();
      if (mm2 && action.stage.peek && typeof mm2.peek === 'function') {
        safe(function () { mm2.peek({ dir: action.stage.peek, duration: 600 }); }); stageDur = 650;
      } else if (mm2 && action.stage.shot && typeof mm2.shot === 'function') {
        safe(function () { mm2.shot(action.stage.shot, { duration: 400 }); }); stageDur = 450;
      } else if (mm2 && action.stage.exit && typeof mm2.exit === 'function') {
        safe(function () { mm2.exit({ dx: 40, scale: 0.92, duration: 1000 }); }); stageDur = 1050;
      }
    }

    var startDelay = stageDur;
    later(startDelay, function () {
      if (token !== seqToken) return;
      var dur = runPose(action, args, token);
      // 4. compose steps (delayed by at_ms)
      (action.compose || []).forEach(function (step) {
        var at = Math.max(0, Number(step.at_ms) || 0);
        if (!at) { execCompose(step, token); return; }
        later(startDelay + at, function () { execCompose(step, token); });
      });
      // 5. If no channel is playable at all, fall back to neutral
      if (cov.total > 0 && cov.ratio === 0 && (!action.compose || !action.compose.length)) {
        safe(function () { if (motion()) motion().expression('neutral', { duration: 250 }); });
        chain.push('expr.neutral');
        report.fellBack = true;
      }
    });

    // Record when this action finishes (including the pose-switch fade-out)
    busyUntil = nowMs() + estimateMs(action, args) + (weight > 0.05 ? CROSS_OUT_MS : 0);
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
      var hasCompose = a.compose && a.compose.length;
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
  // Text -> action matching (same algorithm as services/gal_theater/action_match.py:
  // weighted coverage length with greedy span claiming).
  // 'shyly turns away' matches turn_away on both 'shy' and 'turn around' (5 chars),
  // beating shy.basic which only matches 'shy' (2 chars).
  // ---------------------------------------------------------------
  var CATEGORY_WEIGHT = { stage: 5, emo: 4, pose: 4, gest: 3, react: 3, look: 2, idle: 1, expr: 0 };
  var SEG_SPLIT = /[。！？!?；;\n，,]+/;

  // Index and shared-tag set (kept consistent with action_match.py)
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
      matchSegment(seg).forEach(function (h) { h.at += off; chosen.push(h); });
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
