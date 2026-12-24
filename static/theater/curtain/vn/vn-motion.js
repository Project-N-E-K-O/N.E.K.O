/**
 * VN staging · model motion layer
 * window.DemoVNMotion — public interface for the VN player and director.
 *
 * Every method returns a Promise that never rejects; it resolves to false when the model is not ready or the call fails.
 *
 * Hard constraints (found in testing; violating any of them breaks the effect):
 *   1. Parameters may only be written via live2dManager.setTemporaryPoseOverride('demo_vn', fn, {priority:50}).
 *      Writing in beforeModelUpdate, or patching coreModel.update, gets overwritten in the same frame by the
 *      engine's gaze / persistent expression writes.
 *   2. Entrances, exits and camera push/pull only change the pixi_app.stage transform, never the model's own
 *      coordinates -- the engine recomputes the model's x/y/scale on window resize.
 *   3. Do not play built-in motion3 clips during dialogue: they are ~6s loops that write ParamAngle* /
 *      ParamCheek / ParamMouthForm and fight with peek and expression parameters.
 *   4. Shot sizes are defined as "head height as a fraction of screen height"; the stage scale is derived at
 *      runtime from MODEL_LANDMARKS (calibrate), never hard-coded. The bottom of the sprite always stays off-screen,
 *      and the eye line is anchored at (FACE_X, shot.eye).
 */
(function () {
  'use strict';

  var MANAGER_WAIT_MS = 20000;
  var POSE_SOURCE = 'demo_vn';
  var POSE_PRIORITY = 50;

  // ---------------------------------------------------------------- State

  var started = false;

  /**
   * The user's mouse-tracking setting from **before** entering VN mode.
   * null means no session currently holds it (already restored, or never entered).
   *
   * Key point: begin() captures it only when it is null and must never overwrite it with the "current value" on every begin --
   * the replay path is resetPlayback() -> reset() -> begin(); if reset() did not restore it,
   * the second begin would record the already-disabled false as the original, losing the user's true forever.
   */
  var mouseTrackingOriginal = null;

  var currentExpression = null;
  var currentGesture = null;
  var currentPeek = null;

  /** Target pose: parameter name -> target value. Only non-zero entries are written. */
  var trailTargets = Object.create(null);
  /** 0..1. At 0 the callback writes nothing, so the engine's idle / breathing / blinking run as usual. */
  var trailWeight = 0;

  /** Composition: the face anchor sits at 62% of viewport width and 38% of its height. */
  var stageBase = { ratio: 0.62, yRatio: 0.38, anchor: null, dx: 0 };

  /**
   * yui-sister calibration constants: measured with an identity stage transform in the idle pose, normalized to the
   * model.getBounds() bounding box.
   */
  var MODEL_LANDMARKS = {
    faceX: 0.500, crownY: 0.080, eyeY: 0.170, chinY: 0.225,
    earTipY: 0.035, feetY: 0.957
  };

  /** Horizontal slot of the eye-line midpoint (fraction of screen width, 0.62 as above). */
  var FACE_X = 0.62;

  /** Shot table: head = head height / screen height, eye = eye line / screen height. W = empty shot (character hidden). */
  var SHOTS = {
    W:   { hidden: true },
    FS:  { head: 0.20, eye: 0.27 },   // full shot, distant: small figure, lots of environment (loneliness, distance, opening blocking)
    MS:  { head: 0.30, eye: 0.31 },
    MCU: { head: 0.39, eye: 0.36 },
    CU:  { head: 0.51, eye: 0.38 },
    ECU: { head: 0.66, eye: 0.42 }    // extreme close-up: eyes to chin only (suffocation, revelation, the moment of a confession)
  };

  /** Calibration cache: only measured under an identity transform (begin / resize relayout). */
  var calib = null;        // { pivotX, pivotY, headPx, bbH }
  var currentShot = null;  // 'W' | 'MS' | 'MCU' | 'CU' | null
  var shotBeforePeek = null;
  var view = { eye: 0, dx: 0 };  // current eye line (fraction of screen height) and horizontal offset (px)

  // ---------------------------------------------------------------- Basic utilities

  function now() {
    return (window.performance && performance.now) ? performance.now() : Date.now();
  }

  function clamp01(v) { return v < 0 ? 0 : (v > 1 ? 1 : v); }

  function lerp(a, b, t) { return a + (b - a) * t; }

  function easeOutCubic(t) { return 1 - Math.pow(1 - t, 3); }

  function easeInCubic(t) { return t * t * t; }

  function easeInOutSine(t) { return -(Math.cos(Math.PI * t) - 1) / 2; }

  /**
   * Ease-out with overshoot. overshoot is the fraction past the end point (0.06 = overshoot by 6%).
   * Converted back into easeOutBack's standard c1 parameter so the meaning stays intuitive.
   */
  function easeOutBack(t, overshoot) {
    var s = (overshoot === undefined) ? 0.06 : overshoot;
    var c1 = s * 17.0;
    var u = t - 1;
    return 1 + (c1 + 1) * u * u * u + c1 * u * u;
  }

  function sleep(ms) {
    if (!(ms > 0)) return Promise.resolve();
    return new Promise(function (r) { setTimeout(r, ms); });
  }

  function getManager() {
    return (window.live2dManager && window.live2dManager.currentModel)
      ? window.live2dManager : null;
  }

  function getStage() {
    var g = getManager();
    return (g && g.pixi_app && g.pixi_app.stage) ? g.pixi_app.stage : null;
  }

  function getModel() {
    var g = getManager();
    return g ? g.currentModel : null;
  }

  function getCore() {
    var m = getModel();
    return (m && m.internalModel) ? m.internalModel.coreModel : null;
  }

  function schedulePacedFrame(callback) {
    var pacing = typeof window !== 'undefined' ? window.nekoFramePacing : null;
    if (pacing && typeof pacing.requestPacedFrame === 'function') {
      return pacing.requestPacedFrame(callback);
    }
    var id = requestAnimationFrame(callback);
    return function () { cancelAnimationFrame(id); };
  }

  function cancelFrameToken(token) {
    if (!token) return;
    token.cancelled = true;
    if (typeof token.cancelFrame === 'function') {
      var cancel = token.cancelFrame;
      token.cancelFrame = null;
      try { cancel(); } catch (e) { /* ignore */ }
    }
    if (typeof token.onCancel === 'function') {
      var onCancel = token.onCancel;
      token.onCancel = null;
      try { onCancel(); } catch (e2) { /* ignore */ }
    }
  }

  // ---------------------------------------------------------------- Tween pool

  var activeTweens = [];
  var relayoutPending = false;   // a resize landed during an animation; re-lay out once it ends

  // A blink can also be waiting for ready() or between frames, outside the tween pool.
  var tweenGeneration = 0;
  function stopTweens() {
    tweenGeneration++;
    for (var i = 0; i < activeTweens.length; i++) cancelFrameToken(activeTweens[i]);
    activeTweens.length = 0;
  }

  /**
   * Drives onUpdate(progress 0..1, eased) over duration ms.
   * With duration 0 it jumps synchronously to the end (SKIP mode relies on this).
   */
  function tween(duration, onUpdate, onDone, easing) {
    var ease = easing || easeOutCubic;
    var ms = Math.max(0, Number(duration) || 0);

    if (ms === 0) {
      try { onUpdate(1); } catch (e) { /* a single-frame error does not abort */ }
      if (onDone) { try { onDone(); } catch (e2) { /* ignore */ } }
      return Promise.resolve(true);
    }

    return new Promise(function (resolve) {
      var token = { cancelled: false, cancelFrame: null, onCancel: null };
      token.onCancel = function () { resolve(false); };
      activeTweens.push(token);
      var t0 = now();

      function frame() {
        token.cancelFrame = null;
        if (token.cancelled) { token.onCancel = null; resolve(false); return; }
        var p = clamp01((now() - t0) / ms);
        try { onUpdate(ease(p)); } catch (e) { /* keep going after a single-frame failure */ }
        if (p >= 1) {
          var idx = activeTweens.indexOf(token);
          if (idx >= 0) activeTweens.splice(idx, 1);
          if (onDone) { try { onDone(); } catch (e3) { /* ignore */ } }
          // a resize arrived mid-animation: re-lay out now that the last animation has finished
          if (relayoutPending && activeTweens.length === 0) { relayoutPending = false; rescheduleForResize(); }
          token.onCancel = null;
          resolve(true);
          return;
        }
        token.cancelFrame = schedulePacedFrame(frame);
      }
      token.cancelFrame = schedulePacedFrame(frame);
    });
  }

  // ---------------------------------------------------------------- Pose writing

  /**
   * The single parameter write point, called by the engine every frame after update (the last step before rendering).
   *
   *   Regular parameters: value = lerp(current engine value, target, weight)
   *   Eye openness: treated as a multiplier (base * target, then blended by weight), never an absolute value,
   *             so the engine's automatic blinking keeps working.
   *
   * Parameters whose target or weight is 0 are never written -- the engine's own idle and breathing keep working.
   */
  /*
   * Body smoothing: in staging mode the head / body angles from the model's idle motion first pass through a
   * follower spring before being written back -- the rhythm survives, but amplitude is scaled by BODY_AMP and sharp turns
   * are rounded off (the idle has a 0.7s, 20-degree head flick that looks like a twitch).
   */
  var BODY_PARAMS = ['ParamAngleX', 'ParamAngleY', 'ParamAngleZ', 'ParamBodyAngleX', 'ParamBodyAngleY', 'ParamBodyAngleZ'];
  var BODY_AMP = { ParamAngleX: 0.6, ParamAngleY: 0.55, ParamAngleZ: 0.55, ParamBodyAngleX: 0.7, ParamBodyAngleY: 0.7, ParamBodyAngleZ: 0.7 };
  var body = { x: {}, v: {}, last: 0 };
  function bodySmooth(coreModel, t) {
    var dt = body.last ? Math.min(0.05, (t - body.last) / 1000) : 0.016;
    body.last = t;
    for (var i = 0; i < BODY_PARAMS.length; i++) {
      var id = BODY_PARAMS[i], raw;
      try { raw = coreModel.getParameterValueById(id) || 0; } catch (e) { continue; }
      var target = raw * BODY_AMP[id];
      if (body.x[id] === undefined) { body.x[id] = target; body.v[id] = 0; }
      // critically damped spring (k=40, c=2*sqrt(k)): catches up in ~0.35s, no overshoot
      var k = 40, c = 12.6;
      for (var j = 0; j < 2; j++) {
        var h = dt / 2, a = k * (target - body.x[id]) - c * body.v[id];
        body.v[id] += a * h; body.x[id] += body.v[id] * h;
      }
      var w = clamp01(faceOwn);
      try { coreModel.setParameterValueById(id, lerp(raw, body.x[id], w)); } catch (e2) { /* ignore */ }
    }
  }

  // The engine calls the override twice per frame (a few ms apart): the first call computes and records all writes,
  // the second replays them verbatim -> fully idempotent
  var poseFrame = { t: -1, writes: null };
  function poseApply(coreModel) {
    if (!coreModel) return;
    var tNow = now();
    if (poseFrame.writes && tNow - poseFrame.t <= 8) {
      for (var rid in poseFrame.writes) {
        try { coreModel.setParameterValueById(rid, poseFrame.writes[rid]); } catch (e0) { /* ignore */ }
      }
      return;
    }
    poseFrame.t = tNow;
    var writes = poseFrame.writes = {};
    var realSet = coreModel.setParameterValueById;
    // __core: the real model, for lookups that need parameter metadata (indexes, ranges, the
    // adapter's per-core profile cache); values are still read and written through this wrapper
    var cm = {
      __core: coreModel,
      getParameterValueById: function (id) { return id in writes ? writes[id] : coreModel.getParameterValueById(id); },
      setParameterValueById: function (id, v) { writes[id] = v; return realSet.call(coreModel, id, v); }
    };
    poseApplyOnce(cm, tNow);
  }

  function poseApplyOnce(coreModel, tNow) {
    function get(id) {
      try { return coreModel.getParameterValueById(id) || 0; } catch (e) { return 0; }
    }
    function set(id, v) {
      try { coreModel.setParameterValueById(id, v); } catch (e) { /* skip parameters the model does not have */ }
    }
    if (faceOwn > 0.001) bodySmooth(coreModel, tNow);
    // Switch layer (exp3 equivalent): the value itself is the 0..1 fade-in progress.
    // The model's own idle / emotion motions flip these switches on their own (idle2/6 -> half-closed eyes Param86,
    // idle5/6 -> hand over mouth Param76, idle3 -> speechless Param67...), which in VN mode yields a face
    // that is half-open/half-closed without any expression asking for it.
    // So in VN mode (faceOwn) every switch belongs to the expression layer: anything not named by an expression / gesture is written as 0.
    updateMouthMute(tNow);
    var foreignSw = foreignModel();   // Param66... are Yui-specific switch IDs that mean something else on other models; do not write them
    for (var si = 0; si < ALL_SWITCHES.length && !foreignSw; si++) {
      var sid = ALL_SWITCHES[si];
      var sv = switchVals[sid] || 0;
      // While speaking, fade out the switches that replace the whole mouth, otherwise the lip sync is covered and the mouth
      // does not move (eyes and brows keep the expression)
      if (mouthMute > 0 && MOUTH_SWITCHES[sid]) sv *= (1 - mouthMute);
      if (faceOwn > 0.001) set(sid, lerp(get(sid), sv, faceOwn));
      else if (sv > 0.001) set(sid, Math.max(get(sid), sv));
    }
    if (faceOwn > 0.001) rigWrite(coreModel);
    if (faceOwn > 0.001) fxLayerWrite(coreModel, tNow);   // the model's own big expressions (heart eyes / blush / crying / pout...)
    if (trailWeight <= 0) return;
    var w = clamp01(trailWeight);

    for (var id in trailTargets) {
      if (faceOwn > 0.001 && RIG_IDS[id]) continue;          // the face belongs to the face rig
      if (faceOwn > 0.001 && FACE_OWNED.indexOf(id) !== -1) continue;
      if ((mouthYielded || hostLipSync()) && id === 'ParamMouthOpenY') continue;
      var target = trailTargets[id];
      var cur = get(id);
      if (id === 'ParamEyeLOpen' || id === 'ParamEyeROpen') {
        if (target === 1) continue;
        // No longer writes cur * target (two overrides per frame would apply the factor twice -> 0.7 becomes 0.49 and flickers);
        // instead write an absolute value relative to 1
        set(id, lerp(cur, target, w));
      } else {
        // Also write while the target is fading back to 0 (lerp toward 0), otherwise the last frame jumps from a mid value straight to the engine value
        if (target === 0) continue;
        set(id, lerp(cur, target, w));
      }
    }
  }

  /**
   * Face ownership: in VN mode the expression layer takes over these face parameters (at loop seams the idle motions
   * hard-cut ParamEyeLSmile etc. from 0.7 to 0, observed in testing). Keys not in the current expression are written as 0,
   * and the faceOwn weight hands over smoothly over 400ms at begin/end, so nothing snaps.
   * Not taken over: eye openness (engine auto-blink), mouth open/close (lip sync), head/body angles (breathing and idle sway).
   */
  var FACE_OWNED = ['ParamEyeLSmile', 'ParamEyeRSmile', 'ParamBrowLY', 'ParamBrowRY',
    'ParamBrowLAngle', 'ParamBrowRAngle', 'ParamBrowLForm', 'ParamBrowRForm', 'ParamMouthForm'];
  var faceOwn = 0;
  var mouthYielded = false;   // while speaking, ParamMouthOpenY is handed to the engine's lip sync
  /**
   * These switches replace the entire mouth drawing (verified by screenshot: with the switch at 1, MouthOpenY 0<->1 does not change the mouth at all):
   *   Param71 teeth mouth (surprised), Param72 panicked mouth (flustered / afraid), Param78 angry pout (pout / angry, barely moves).
   * While speaking they are suppressed by mouthMute (0..1, ~180ms ramp) and restored afterwards.
   */
  var MOUTH_SWITCHES = { Param71: 1, Param72: 1, Param78: 1 };
  var mouthMute = 0, mouthMuteT = 0;
  function updateMouthMute(t) {
    var dt = mouthMuteT ? Math.min(100, Math.max(0, t - mouthMuteT)) : 16;
    mouthMuteT = t;
    // Desktop voice (host lip sync) also frees the mouth, so the whole-mouth switches must fade out then too
    var speaking = mouthYielded || hostLipSync();
    var goal = speaking ? 1 : 0;
    var step = dt / (speaking ? 180 : 320);
    mouthMute = goal > mouthMute ? Math.min(goal, mouthMute + step) : Math.max(goal, mouthMute - step);
  }
  var faceOwnToken = null;
  function setFaceOwn(target, ms) {
    if (faceOwnToken) cancelFrameToken(faceOwnToken);
    var token = { cancelled: false, cancelFrame: null }; faceOwnToken = token;
    var from = faceOwn, dur = (ms === undefined) ? 400 : ms;
    if (dur <= 0) { faceOwn = target; return; }
    var t0 = now();
    (function step() {
      token.cancelFrame = null;
      if (token.cancelled) return;
      var p = clamp01((now() - t0) / dur);
      faceOwn = lerp(from, target, easeInOutSine(p));
      if (p < 1) token.cancelFrame = schedulePacedFrame(step);
    })();
  }
  function applyFaceOwnership(coreModel) {
    if (faceOwn <= 0.001) return;
    if (foreignModel()) return;   // on other models the rig writes by channel instead
    // Within ownership: value = expression target (unset keys = 0, i.e. neutral face); the ownership weight blends over from the engine value during hand-over
    for (var i = 0; i < FACE_OWNED.length; i++) {
      var id = FACE_OWNED[i];
      var want = trailTargets[id] || 0;
      var cur;
      try { cur = coreModel.getParameterValueById(id) || 0; } catch (e) { continue; }
      try { coreModel.setParameterValueById(id, lerp(cur, want, faceOwn)); } catch (e2) { /* ignore */ }
    }
    // When not speaking the mouth also belongs to the expression layer (idle motions lift MouthOpenY to 0.1-0.16, which looks
    // like a mouth stuck half open); while speaking (mouthYielded) it is handed fully to the engine's lip sync
    if (!mouthYielded) {
      try {
        var mc = coreModel.getParameterValueById('ParamMouthOpenY') || 0;
        coreModel.setParameterValueById('ParamMouthOpenY', lerp(mc, trailTargets.ParamMouthOpenY || 0, faceOwn));
      } catch (e3) { /* ignore */ }
    }
  }

  // ================================================================ Face rig
  /*
   * In staging mode, eyes / eyelids / brows / mouth / eye smile are all written here as absolute values (independent of the
   * model's current values), so two override calls per frame give the same result; idle motions may only move head, body and hair, not the face.
   * Each channel has its own spring: position x chases target t with velocity v; stiffness k and damping c define the part's "personality" --
   * brows are quick with a little overshoot, eyelids are steady, the mouth arrives last.
   */
  var FACE = {
    eyeL: 'ParamEyeLOpen', eyeR: 'ParamEyeROpen', smileL: 'ParamEyeLSmile', smileR: 'ParamEyeRSmile',
    browLY: 'ParamBrowLY', browRY: 'ParamBrowRY', browLA: 'ParamBrowLAngle', browRA: 'ParamBrowRAngle',
    browLF: 'ParamBrowLForm', browRF: 'ParamBrowRForm', mouth: 'ParamMouthOpenY', mform: 'ParamMouthForm',
    ballX: 'ParamEyeBallX', ballY: 'ParamEyeBallY', cheek: 'ParamCheek'
  };
  var FACE_KEYS = Object.keys(FACE);
  var RIG_IDS = {};
  FACE_KEYS.forEach(function (k) { RIG_IDS[FACE[k]] = true; });
  var FACE_NEUTRAL = { eyeL: 1, eyeR: 1 };
  // Channel personality: k stiffness, c damping (critical damping c ~= 2*sqrt(k); lower overshoots), lag start delay (ms)
  var FACE_SPRING = {
    // Tuning: brows move first with slight overshoot (the emotion "rises"), eyes settle next, the mouth arrives last (the emotion "lands").
    // Lower stiffness keeps the in-between state visible for 250-450ms so the expression is seen forming; max change per frame is ~0.15-0.25.
    browLY: { k: 95, c: 15, lag: 0 }, browRY: { k: 95, c: 15, lag: 0 },
    browLA: { k: 85, c: 15, lag: 0 }, browRA: { k: 85, c: 15, lag: 0 },
    browLF: { k: 75, c: 16, lag: 30 }, browRF: { k: 75, c: 16, lag: 30 },
    eyeL: { k: 70, c: 17, lag: 80 }, eyeR: { k: 70, c: 17, lag: 80 },
    smileL: { k: 60, c: 16, lag: 100 }, smileR: { k: 60, c: 16, lag: 100 },
    ballX: { k: 180, c: 26, lag: 0 }, ballY: { k: 180, c: 26, lag: 0 },
    cheek: { k: 30, c: 11, lag: 150 },
    mform: { k: 55, c: 15, lag: 170 }, mouth: { k: 70, c: 17, lag: 190 }
  };

  var rig = { on: false, x: {}, v: {}, t: {}, startAt: {}, blink: 1, last: 0, micro: { ax: 0, ay: 0 } };
  FACE_KEYS.forEach(function (k) { rig.x[k] = FACE_NEUTRAL[k] || 0; rig.v[k] = 0; rig.t[k] = FACE_NEUTRAL[k] || 0; rig.startAt[k] = 0; });
  var rigProfile = { dart: 0.25, drift: 0.4, brow: 0.3, blinkMin: 2600, blinkMax: 5600 };

  function rigTargets(params, now0) {
    var map = {};
    FACE_KEYS.forEach(function (k) { map[k] = FACE_NEUTRAL[k] || 0; });
    Object.keys(params || {}).forEach(function (pid) {
      for (var k in FACE) if (FACE[k] === pid) map[k] = params[pid];
    });
    FACE_KEYS.forEach(function (k) {
      if (rig.t[k] !== map[k]) { rig.t[k] = map[k]; rig.startAt[k] = now0 + ((FACE_SPRING[k] || {}).lag || 0); }
    });
  }

  // Natural blink: close 80ms, hold 40ms, open 140ms; every 2.6-5.6s, with a 1-in-4 chance of a double blink
  var blinkPlan = { next: 0, t0: -1, double: false };
  function blinkValue(t) {
    if (blinkPlan.t0 < 0) {
      if (t >= blinkPlan.next) { blinkPlan.t0 = t; blinkPlan.double = Math.random() < 0.25; }
      else return 1;
    }
    var e = t - blinkPlan.t0;
    var cycle = 260, v;
    var ph = e % cycle, n = Math.floor(e / cycle);
    if (n >= (blinkPlan.double ? 2 : 1)) {
      blinkPlan.t0 = -1;
      blinkPlan.next = t + rigProfile.blinkMin + Math.random() * (rigProfile.blinkMax - rigProfile.blinkMin);
      return 1;
    }
    if (ph < 80) v = 1 - easeInCubic(ph / 80);
    else if (ph < 120) v = 0;
    else v = easeOutCubic((ph - 120) / 140);
    return v;
  }
  var forcedBlink = null;   // transition "blink beat": {t0, dur}
  function forcedBlinkValue(t) {
    if (!forcedBlink) return 1;
    var e = t - forcedBlink.t0, d = forcedBlink.dur;
    if (e >= d) { forcedBlink = null; return 1; }
    var half = d * 0.42;
    if (e < half) return 1 - easeInCubic(e / half);
    if (e < d * 0.55) return 0;
    return easeOutCubic((e - d * 0.55) / (d * 0.45));
  }

  // Micro-expressions: small eye saccades + slow drift; brows move lightly with breathing
  var microPlan = { nextDart: 0, dx: 0, dy: 0 };
  function microValues(t) {
    var p = rigProfile;
    if (t >= microPlan.nextDart) {
      microPlan.dx = (Math.random() * 2 - 1) * 0.18 * p.dart;
      microPlan.dy = (Math.random() * 2 - 1) * 0.10 * p.dart;
      microPlan.nextDart = t + 700 + Math.random() * 2200 * (1.2 - p.dart);
    }
    var drift = p.drift;
    return {
      bx: microPlan.dx + Math.sin(t / 2300) * 0.06 * drift,
      by: microPlan.dy + Math.sin(t / 3100 + 1.3) * 0.04 * drift,
      brow: Math.sin(t / 1700) * 0.035 * p.brow
    };
  }

  function rigStep(t) {
    var dt = rig.last ? Math.min(0.05, (t - rig.last) / 1000) : 0.016;
    if (dt <= 0) return;
    rig.last = t;
    FACE_KEYS.forEach(function (k) {
      if (t < rig.startAt[k]) return;
      var sp = FACE_SPRING[k] || { k: 160, c: 25 };
      // semi-implicit Euler, two half steps for stability
      for (var i = 0; i < 2; i++) {
        var h = dt / 2;
        var a = sp.k * (rig.t[k] - rig.x[k]) - sp.c * rig.v[k];
        rig.v[k] += a * h;
        rig.x[k] += rig.v[k] * h;
      }
    });
  }

  /** Physics advances only once per frame (by timestamp) even if called twice, and writes the same values -> idempotent */
  // The engine calls the override twice per frame (injection point 3 + after update), a few ms apart.
  // Compute once per frame and reuse on the second call -> both writes are identical, no jitter within a frame.
  var rigFrame = { t: -1, vals: null };
  function rigCompute(t) {
    rigStep(t);
    var m = microValues(t);
    var lids = Math.min(blinkValue(t), forcedBlinkValue(t));
    // Blinks always close fully (previously smiling eyes only closed halfway, which looked like the eyes could not shut)
    var blinkMix = lids;
    var v = {};
    v[FACE.eyeL] = Math.max(0, rig.x.eyeL) * blinkMix;
    v[FACE.eyeR] = Math.max(0, rig.x.eyeR) * blinkMix;
    v[FACE.smileL] = clamp01(rig.x.smileL);
    v[FACE.smileR] = clamp01(rig.x.smileR);
    v[FACE.browLY] = rig.x.browLY + m.brow;
    v[FACE.browRY] = rig.x.browRY + m.brow;
    v[FACE.browLA] = rig.x.browLA; v[FACE.browRA] = rig.x.browRA;
    v[FACE.browLF] = rig.x.browLF; v[FACE.browRF] = rig.x.browRF;
    v[FACE.mform] = rig.x.mform;
    v[FACE.ballX] = rig.x.ballX + m.bx;
    v[FACE.ballY] = rig.x.ballY + m.by;
    v[FACE.cheek] = clamp01(rig.x.cheek);
    v[FACE.mouth] = clamp01(rig.x.mouth);
    return v;
  }

  // On the desktop the main program drives the mouth from the voice audio; while it
  // does, the face rig must leave ParamMouthOpenY alone or she speaks with a closed mouth.
  function hostLipSync() {
    try { var m = window.live2dManager; return !!(m && typeof m.hasActiveLipSync === 'function' && m.hasActiveLipSync()); } catch (e) { return false; }
  }

  function rigWrite(coreModel) {
    var t = now();
    var mouthFree = mouthYielded || hostLipSync();
    if (!rigFrame.vals || t - rigFrame.t > 8) { rigFrame.vals = rigCompute(t); rigFrame.t = t; }
    var vals = rigFrame.vals;
    var w = clamp01(faceOwn);
    var foreign = foreignModel();
    for (var pid in vals) {
      if (pid === FACE.mouth && mouthFree) continue;
      if (foreign) { foreignWrite(coreModel, pid, vals[pid], w); continue; }   // other models: write by channel
      try {
        if (w >= 0.999) coreModel.setParameterValueById(pid, vals[pid]);
        else coreModel.setParameterValueById(pid, lerp(coreModel.getParameterValueById(pid) || 0, vals[pid], w));
      } catch (e) { /* skip parameters the model does not have */ }
    }
  }

  function faceDistance(params) {
    var d = 0;
    FACE_KEYS.forEach(function (k) {
      var v = FACE_NEUTRAL[k] || 0;
      for (var pid in params) if (FACE[k] === pid) v = params[pid];
      d += Math.abs(v - rig.t[k]);
    });
    return d;
  }
  var MICRO = {
    afraid: { dart: 1, drift: 0.3, brow: 0.6, blinkMin: 1400, blinkMax: 3000 },
    flustered: { dart: 0.9, drift: 0.3, brow: 0.5, blinkMin: 1500, blinkMax: 3200 },
    embarrassed: { dart: 0.8, drift: 0.4, brow: 0.4, blinkMin: 1800, blinkMax: 3600 },
    shy: { dart: 0.5, drift: 0.6, brow: 0.3, blinkMin: 2200, blinkMax: 4200 },
    tender: { dart: 0.1, drift: 0.8, brow: 0.2, blinkMin: 3200, blinkMax: 6000 },
    sad: { dart: 0.1, drift: 0.5, brow: 0.5, blinkMin: 3000, blinkMax: 6200 },
    tearful: { dart: 0.2, drift: 0.4, brow: 0.7, blinkMin: 1600, blinkMax: 3200 },
    lonely: { dart: 0.05, drift: 0.9, brow: 0.2, blinkMin: 3500, blinkMax: 7000 },
    determined: { dart: 0, drift: 0.05, brow: 0, blinkMin: 4500, blinkMax: 8000 },
    angry: { dart: 0.15, drift: 0.05, brow: 0.2, blinkMin: 4000, blinkMax: 7500 },
    thinking: { dart: 0.6, drift: 0.9, brow: 0.3, blinkMin: 2600, blinkMax: 5200 },
    sleepy: { dart: 0, drift: 0.4, brow: 0.1, blinkMin: 1800, blinkMax: 3400 },
    surprised: { dart: 0.3, drift: 0.1, brow: 0.2, blinkMin: 4000, blinkMax: 8000 }
  };
  function setMicroProfile(name) {
    var p = MICRO[name] || { dart: 0.25, drift: 0.4, brow: 0.3, blinkMin: 2600, blinkMax: 5600 };
    rigProfile = p;
  }

  // ================================================================ Expression adaptation for other models
  /*
   * The face rig and switch tables above were verified one by one against Yui (yui-sister): Param66 = squeezed-shut eyes, Param78 = angry pout...
   * On other models these IDs mean something else (Param66 may be a clothing toggle), and standard parameter ranges differ (mao_pro has no mouth form).
   * So for non-Yui models:
   *   · face rig values are written by "channel" via NekoParamAdapter (standard ID -> group -> display name; skipped if unrecognized);
   *   · Yui's numbered switches are never written;
   *   · big expressions such as heart eyes / blush / crying / pout use the model's own expression files (classified by vn-expr-adapt with the stage's rules), layered by emotion intensity.
   */
  var RIG_CHANNEL = {
    ParamEyeLSmile: 'eyeLSmile', ParamEyeRSmile: 'eyeRSmile', ParamBrowLY: 'browLY', ParamBrowRY: 'browRY',
    ParamBrowLAngle: 'browLAngle', ParamBrowRAngle: 'browRAngle', ParamBrowLForm: 'browLForm', ParamBrowRForm: 'browRForm',
    ParamMouthForm: 'mouthForm', ParamEyeBallX: 'eyeBallX', ParamEyeBallY: 'eyeBallY', ParamCheek: 'cheek',
    ParamMouthOpenY: 'mouthOpen'
  };
  var EYE_OPEN = { ParamEyeLOpen: 'eyeLOpen', ParamEyeROpen: 'eyeROpen' };
  function exprAdapt() { return window.DemoVNExprAdapt || null; }
  function foreignModel() { var X = exprAdapt(); return !!(X && X.active()); }
  /** Non-Yui models: write one value computed by the rig (Yui units: +-1 / 0..1, eye open 0..1.5 default 1) to the matching channel */
  function foreignWrite(coreModel, pid, v, w) {
    var A = window.NekoParamAdapter;
    // Resolve channels / ranges on the real model (the per-frame pose wrapper has no metadata),
    // but write through coreModel so the frame's second override call replays the same values
    var core = coreModel.__core || coreModel;
    if (EYE_OPEN[pid]) {
      // Eye open: clamp to this model's own range (max 1 on some models, 1.3 on others). The adapter's
      // binding is the standard ID when it really exists, else the EyeBlink group's eye for that side.
      try {
        var em = A && A.profile ? A.profile(core) : null;
        em = em && em.map && em.map[EYE_OPEN[pid]];
        var eid = pid, lo, hi;
        if (em) { eid = em.id; lo = em.lo; hi = em.hi; }
        else {
          if (A) return;   // the adapter found no real eye parameter (missing IDs may get virtual indexes)
          var idx = core.getParameterIndex ? core.getParameterIndex(pid) : 0;
          if (idx < 0) return;
          lo = core.getParameterMinimumValue ? core.getParameterMinimumValue(idx) : 0;
          hi = core.getParameterMaximumValue ? core.getParameterMaximumValue(idx) : 1;
        }
        var raw = Math.max(lo, Math.min(hi, v));
        coreModel.setParameterValueById(eid, w >= 0.999 ? raw : lerp(coreModel.getParameterValueById(eid) || 0, raw, w));
      } catch (e) { /* ignore */ }
      return;
    }
    var ch = RIG_CHANNEL[pid];
    if (!ch || !A) return;
    var r = A.rawOf(core, ch, v);   // [real parameter ID, value]; null when this model lacks the channel
    if (!r) return;
    try { coreModel.setParameterValueById(r[0], w >= 0.999 ? r[1] : lerp(coreModel.getParameterValueById(r[0]) || 0, r[1], w)); } catch (e) { /* ignore */ }
  }
  // Big-expression layer: one set of expression files each for the current / previous expression, cross-faded on switch
  var fxLayer = { cur: [], prev: [], t0: 0, dur: 420 };
  function setFxLayer(name, ms) {
    var X = exprAdapt();
    var items = (X && X.active()) ? X.fxFor(name) : [];
    fxLayer.prev = fxLayer.cur;
    fxLayer.cur = items;
    fxLayer.t0 = now();
    fxLayer.dur = Math.max(200, ms || 420);
  }
  function fxLayerWrite(coreModel, tNow) {
    var X = exprAdapt();
    if (!X || !X.active() || faceOwn <= 0.001) return;
    var p = clamp01((tNow - fxLayer.t0) / fxLayer.dur), e = easeInOutSine(p);
    if (fxLayer.prev.length && e < 1) X.write(coreModel, fxLayer.prev, (1 - e) * faceOwn);
    if (fxLayer.cur.length) X.write(coreModel, fxLayer.cur, e * faceOwn);
  }

  function installPose() {
    var g = getManager();
    if (!g || typeof g.setTemporaryPoseOverride !== 'function') return false;
    g.setTemporaryPoseOverride(POSE_SOURCE, poseApply, { priority: POSE_PRIORITY });
    return true;
  }

  function uninstallPose() {
    var g = window.live2dManager;
    if (g && typeof g.clearTemporaryPoseOverride === 'function') {
      try { g.clearTemporaryPoseOverride(POSE_SOURCE); } catch (e) { /* ignore */ }
    }
  }

  /**
   * Fade the pose to targets. Old parameters not listed fade out too, so nothing lingers from the previous expression.
   */
  // Bumped by every setTrail / releaseTrail: only the newest transition writes trailTargets
  // (an older one still running would otherwise put back keys the new target dropped).
  var trailGen = 0;
  function setTrail(targets, duration, easing) {
    var ms = (duration === undefined) ? 400 : duration;
    var from = Object.create(null);
    var keys = Object.keys(targets || {});
    var i;

    // Start point: all current non-zero targets (including old keys about to fade out)
    var allKeys = Object.create(null);
    for (i = 0; i < keys.length; i++) allKeys[keys[i]] = true;
    for (var oldId in trailTargets) allKeys[oldId] = true;

    var list = Object.keys(allKeys);
    // Eye openness is a multiplier whose neutral value is 1, not 0: starting from 0 would close the eyes on the first frame of the transition,
    // which looks like a hitch / blink before the change (observed: EyeLOpen 1 -> 0 -> 1.3)
    function neutralOf(id) { return (id === 'ParamEyeLOpen' || id === 'ParamEyeROpen') ? 1 : 0; }
    for (i = 0; i < list.length; i++) {
      var id = list[i];
      from[id] = (trailTargets[id] === undefined) ? neutralOf(id) : trailTargets[id];
    }

    var fromWeight = trailWeight;
    var to = Object.create(null);
    for (i = 0; i < list.length; i++) {
      to[list[i]] = (targets && targets[list[i]] !== undefined) ? targets[list[i]] : neutralOf(list[i]);
    }

    var myTrail = ++trailGen;
    return tween(ms, function (p) {
      if (myTrail !== trailGen) return;   // a newer transition took over from the current values
      trailWeight = lerp(fromWeight, 1, p);
      for (i = 0; i < list.length; i++) {
        var k = list[i];
        trailTargets[k] = lerp(from[k], to[k], p);
      }
      if (p >= 1) {
        // After convergence drop keys that reached zero to keep the track table small
        for (var id2 in trailTargets) {
          if (trailTargets[id2] === neutralOf(id2)) delete trailTargets[id2];
        }
      }
    }, null, easing);
  }

  /** Smoothly return every pose to the engine defaults (weight goes to 0 as well). */
  function releaseTrail(duration) {
    var ms = (duration === undefined) ? 400 : duration;
    var list = Object.keys(trailTargets);
    if (!list.length && trailWeight <= 0) return Promise.resolve(true);

    var from = Object.create(null);
    for (var i = 0; i < list.length; i++) from[list[i]] = trailTargets[list[i]];
    var fromWeight = trailWeight;

    var myTrail = ++trailGen;
    return tween(ms, function (p) {
      if (myTrail !== trailGen) return;
      for (var j = 0; j < list.length; j++) {
        var n0 = (list[j] === 'ParamEyeLOpen' || list[j] === 'ParamEyeROpen') ? 1 : 0;
        trailTargets[list[j]] = lerp(from[list[j]], n0, p);
      }
      trailWeight = lerp(fromWeight, 0, p);
      if (p >= 1) clearTrail();
    });
  }

  /** Clear immediately, no transition. */
  function clearTrail() {
    for (var id in trailTargets) delete trailTargets[id];
    trailWeight = 0;
  }

  // ---------------------------------------------------------------- Stage transform

  /** The stage has the model as its only child, so restoring the identity transform is enough (verified safe). */
  function resetStage() {
    var s = getStage();
    if (!s) return;
    try {
      if (s.pivot) s.pivot.set(0, 0);
      if (s.position) s.position.set(0, 0);
      if (s.scale) s.scale.set(1, 1);
      if (typeof s.rotation === 'number') s.rotation = 0;
      s.alpha = 1;
      s.visible = true;
    } catch (e) {
      console.warn('[DemoVNMotion] stage reset failed:', e);
    }
  }

  /**
   * Read the model's current "face anchor" in **screen pixels**.
   *
   * Must use getBounds() (equal to screen coordinates while the stage has an identity transform), not
   * getLocalBounds() -- the latter returns 5000x7000 canvas coordinates, a different space from stage.pivot,
   * and using it as the pivot pushes the model off-screen (verified).
   *
   * Because getBounds changes with the stage transform, the stage must be identity when this is called,
   * and the result must be cached rather than recomputed every tween frame (that creates an anchor-drift feedback loop).
   *
   * Note: since shot sizes were introduced, composition is handled by calibrate(); this function is no longer called (kept for reference).
   */
  function measureAnchor(focus) {
    var model = getModel();
    if (!model || typeof model.getBounds !== 'function') return null;
    try {
      var b = model.getBounds();
      if (!b || !(b.width > 0)) return null;
      return {
        x: b.x + b.width / 2,
        // the face sits at the top 20% of the bounding box; body uses the middle
        y: b.y + b.height * (focus === 'body' ? 0.5 : 0.2),
        w: b.width,
        h: b.height
      };
    } catch (e) {
      return null;
    }
  }

  /**
   * Arrange the stage as "scale by `scale` around anchor, then translate by (dx, dy)".
   *
   * PIXI relation: world = position + (local - pivot) * scale.
   * With pivot = anchor and position = anchor + (dx, dy),
   * the anchor's world position moves by exactly (dx, dy) and everything else scales around it.
   *
   * Note: since shot sizes were introduced, placement is handled by placeView(); this function is no longer called (kept for reference).
   */
  function placeStage(anchor, scale, dx, alpha, visible) {
    var s = getStage();
    if (!s) return;
    try {
      var ax = anchor ? anchor.x : 0;
      var ay = anchor ? anchor.y : 0;
      if (s.pivot) s.pivot.set(ax, ay);
      // vertically: put the face anchor at ~38% of viewport height, leaving room above and below
      var viewH = window.innerHeight || 720;
      var dy = anchor ? (viewH * stageBase.yRatio - ay) : 0;
      s.position.set(ax + (dx || 0), ay + dy);
      if (s.scale) s.scale.set(scale, scale);
      if (alpha !== undefined) s.alpha = alpha;
      if (visible !== undefined) s.visible = visible;
    } catch (e) {
      console.warn('[DemoVNMotion] stage write failed:', e);
    }
  }

  // ---------------------------------------------------------------- Shot calibration

  /** Measure calibration under an identity transform. Calls resetStage() first. Returns true on success. */
  function calibrate() {
    resetStage();
    var model = getModel();
    if (!model || typeof model.getBounds !== 'function') { calib = null; return false; }
    var b = model.getBounds();
    if (!b || !(b.width > 0) || !(b.height > 0)) { calib = null; return false; }
    var L = MODEL_LANDMARKS;
    calib = {
      pivotX: b.x + L.faceX * b.width,
      pivotY: b.y + L.eyeY * b.height,
      headPx: (L.chinY - L.crownY) * b.height,
      bbH: b.height
    };
    return true;
  }

  /** Stage scale k for a shot (null for W). */
  function shotScale(name) {
    var sh = SHOTS[name];
    if (!sh || sh.hidden || !calib) return null;
    return sh.head * (window.innerHeight || 720) / calib.headPx;
  }

  /**
   * Place the stage: eye line at (FACE_X*W + dx, eye*H), scaled by k around the eye line.
   * alpha / visible are left unchanged when undefined.
   */
  var viewRot = 0;   // Dutch angle (radians)
  function placeView(k, eye, dx, alpha, visible) {
    var s = getStage();
    if (!s || !calib) return;
    try {
      s.pivot.set(calib.pivotX, calib.pivotY);
      if (typeof s.rotation === 'number') s.rotation = viewRot;
      s.position.set(FACE_X * (window.innerWidth || 1280) + (dx || 0),
                     eye * (window.innerHeight || 720));
      s.scale.set(k, k);
      if (alpha !== undefined) s.alpha = alpha;
      if (visible !== undefined) s.visible = visible;
      view.eye = eye; view.dx = dx || 0;
    } catch (e) {
      console.warn('[DemoVNMotion] stage write failed:', e);
    }
  }

  // ---------------------------------------------------------------- Expressions

  /*
   * Expression table (each redesigned individually). Design principles:
   *   · Eyelids have only three states: clearly open (>=0.85) / meaningfully soft (0.6-0.75, must be explained by brows or mouth) / clearly closed (0).
   *     No more ambiguous 0.3-0.5 half-open eyes.
   *   · Each expression has one instantly recognizable main feature (at least one of brows, eyes or mouth pushed to an extreme); other parts only support it.
   *   · Eye smile (EyeSmile) and eye openness are not mixed: either a full smile curve or none at all.
   *   · Mouth opening is handled only by lip sync or the model's own mouth switches; MouthOpenY is not written here.
   */
  var EXPRESSION_PARAMS = {
    neutral: {
      // Calm: eyes fully open, brows natural, mouth corners slightly raised (not a rigid flat line)
      'ParamMouthForm': 0.15
    },
    laugh: {
      // Closed-eye laugh: main feature is the squeezed-shut-eyes switch; blushing cheeks, wide smile, raised brows
      'ParamMouthForm': 1, 'ParamBrowLY': 0.6, 'ParamBrowRY': 0.6, 'ParamCheek': 0.5
    },
    happy: {
      // Happy: curved smiling eyes (0.85, still looking out) + raised mouth corners + slightly raised brows
      'ParamEyeLSmile': 0.85, 'ParamEyeRSmile': 0.85,
      'ParamMouthForm': 1,
      'ParamBrowLY': 0.45, 'ParamBrowRY': 0.45, 'ParamCheek': 0.25
    },
    surprised: {
      // Surprised: main feature is wide eyes + high brows; mouth opening left to the teeth-mouth switch
      'ParamEyeLOpen': 1.35, 'ParamEyeROpen': 1.35,
      'ParamBrowLY': 1, 'ParamBrowRY': 1, 'ParamBrowLForm': 0.4, 'ParamBrowRForm': 0.4
    },
    shy: {
      // Shy: blush is the main feature; soft eyelids (0.72) because she avoids eye contact -- gaze down, head slightly lowered and tilted, brows lifted into a worried slant
      'ParamCheek': 1, 'ParamAngleY': -8, 'ParamAngleZ': 6,
      'ParamEyeBallY': -0.55, 'ParamEyeBallX': 0.2,
      'ParamEyeLOpen': 0.72, 'ParamEyeROpen': 0.72,
      'ParamBrowLY': 0.2, 'ParamBrowRY': 0.2, 'ParamBrowLAngle': 0.4, 'ParamBrowRAngle': 0.4,
      'ParamMouthForm': 0.25
    },
    sad: {
      // Sad: main feature is worried brows (inner ends raised) + drooping mouth corners; eyelids 0.7 because she is low and looking down
      'ParamBrowLY': -0.3, 'ParamBrowRY': -0.3,
      'ParamBrowLAngle': 1, 'ParamBrowRAngle': 1,
      'ParamBrowLForm': -0.8, 'ParamBrowRForm': -0.8,
      'ParamMouthForm': -1,
      'ParamEyeLOpen': 0.7, 'ParamEyeROpen': 0.7, 'ParamEyeBallY': -0.45,
      'ParamAngleY': -10
    },
    pout: {
      // Pout: main feature is the angry-pout switch; eyes fully open staring at you, brows slightly lowered
      'ParamMouthForm': -0.6, 'ParamBrowLY': -0.35, 'ParamBrowRY': -0.35,
      'ParamBrowLAngle': -0.4, 'ParamBrowRAngle': -0.4, 'ParamCheek': 0.45
    },
    speechless: {
      // Speechless: main feature is the speechless switch (shadowed eyes); flat mouth, uneven brows
      'ParamMouthForm': -0.3,
      'ParamBrowLY': -0.5, 'ParamBrowRY': 0.4
    },
    flustered: {
      // Flustered: wide eyes + high brows + blush; mouth opening left to the panicked-mouth switch; eye darting handled by micro-expressions
      'ParamEyeLOpen': 1.3, 'ParamEyeROpen': 1.3,
      'ParamBrowLY': 0.9, 'ParamBrowRY': 0.9, 'ParamBrowLAngle': 0.6, 'ParamBrowRAngle': 0.6,
      'ParamCheek': 0.7
    },
    sparkle: {
      // Expectant: main feature is the starry-eyes switch; eyes wide, not curved (curving would hide the stars) + raised mouth corners + raised brows
      'ParamEyeLOpen': 1.15, 'ParamEyeROpen': 1.15,
      'ParamMouthForm': 1,
      'ParamBrowLY': 0.7, 'ParamBrowRY': 0.7, 'ParamCheek': 0.3
    },
    afraid: {
      // Afraid: brows raised and drawn together (worried slant + lift) + wide eyes + mouth corners down; mouth opening left to the panicked-mouth switch; gaze slightly down and away
      'ParamBrowLY': 0.7, 'ParamBrowRY': 0.7, 'ParamBrowLAngle': 1, 'ParamBrowRAngle': 1,
      'ParamBrowLForm': -0.7, 'ParamBrowRForm': -0.7,
      'ParamEyeLOpen': 1.25, 'ParamEyeROpen': 1.25, 'ParamEyeBallY': -0.15,
      'ParamMouthForm': -0.7, 'ParamAngleY': -5
    },
    tearful: {
      // Tearful: sad brows (stronger) + eyelids 0.65 + gaze down + mouth corners pressed down + flushed cheeks (has been crying)
      'ParamBrowLY': -0.1, 'ParamBrowRY': -0.1, 'ParamBrowLAngle': 1, 'ParamBrowRAngle': 1,
      'ParamBrowLForm': -1, 'ParamBrowRForm': -1,
      'ParamEyeLOpen': 0.65, 'ParamEyeROpen': 0.65, 'ParamEyeBallY': -0.5,
      'ParamMouthForm': -0.85, 'ParamCheek': 0.6, 'ParamAngleY': -10
    },
    determined: {
      // Determined: eyes fully open looking straight ahead (pupils centered) + brows lowered into a flat line, slightly inward + lips pressed + chin slightly up
      'ParamBrowLY': -0.35, 'ParamBrowRY': -0.35, 'ParamBrowLAngle': -0.7, 'ParamBrowRAngle': -0.7,
      'ParamBrowLForm': 0.6, 'ParamBrowRForm': 0.6,
      'ParamMouthForm': -0.15, 'ParamAngleY': 4
    },
    tender: {
      // Tender: light smiling eyes (0.55, not fully curved) + raised mouth corners + slight head tilt + faint blush; eyelids stay open at 0.9 so the gaze remains
      'ParamEyeLSmile': 0.55, 'ParamEyeRSmile': 0.55,
      'ParamEyeLOpen': 0.9, 'ParamEyeROpen': 0.9,
      'ParamMouthForm': 0.75, 'ParamBrowLY': 0.2, 'ParamBrowRY': 0.2,
      'ParamAngleZ': 5, 'ParamCheek': 0.3
    },
    smug: {
      // Smug: one raised brow + right eye curved more (asymmetric grin) + raised mouth corners + head tilt with chin up
      'ParamEyeLSmile': 0.25, 'ParamEyeRSmile': 0.7,
      'ParamBrowLY': 0.75, 'ParamBrowRY': -0.25,
      'ParamMouthForm': 0.85, 'ParamAngleZ': -4, 'ParamAngleY': 3
    },
    lonely: {
      // Lonely: inner brows slightly raised + gaze resting low in the distance + flat mouth + head down; eyelids 0.75 because she is lost in thought
      'ParamBrowLY': -0.15, 'ParamBrowRY': -0.15, 'ParamBrowLAngle': 0.6, 'ParamBrowRAngle': 0.6,
      'ParamEyeLOpen': 0.75, 'ParamEyeROpen': 0.75,
      'ParamEyeBallX': -0.5, 'ParamEyeBallY': -0.45,
      'ParamMouthForm': -0.3, 'ParamAngleY': -8, 'ParamAngleX': -6
    },
    angry: {
      // Angry: lowered V-shaped brows (main feature) + wide eyes + angry-pout switch + blush
      'ParamBrowLY': -0.85, 'ParamBrowRY': -0.85, 'ParamBrowLAngle': -1, 'ParamBrowRAngle': -1,
      'ParamBrowLForm': 1, 'ParamBrowRForm': 1,
      'ParamEyeLOpen': 1.1, 'ParamEyeROpen': 1.1, 'ParamCheek': 0.5
    },
    embarrassed: {
      // Embarrassed: blush (main feature) + sweat + eyes open but gaze averted to one side + worried brows + stiff mouth corners
      'ParamCheek': 1, 'ParamEyeBallX': 0.55, 'ParamEyeBallY': -0.25,
      'ParamBrowLY': 0.35, 'ParamBrowRY': 0.35, 'ParamBrowLAngle': 0.6, 'ParamBrowRAngle': 0.6,
      'ParamMouthForm': -0.3, 'ParamAngleZ': 4
    },
    pained: {
      // Holding back: tightly knit brows (strongest worried slant + deformation) + eyes shut tight (0, clearly closed, not half) + lips pressed down
      'ParamBrowLY': -0.3, 'ParamBrowRY': -0.3, 'ParamBrowLAngle': 1, 'ParamBrowRAngle': 1,
      'ParamBrowLForm': -1, 'ParamBrowRForm': -1,
      'ParamEyeLOpen': 0, 'ParamEyeROpen': 0,
      'ParamMouthForm': -1, 'ParamAngleY': -6
    },
    sleepy: {
      // Sleepy: main feature is the model's half-closed-eyes switch (purpose-drawn sleepy eyes, not normal lids pushed halfway) + relaxed brows + head tilt
      'ParamBrowLY': -0.2, 'ParamBrowRY': -0.2, 'ParamAngleZ': 7, 'ParamMouthForm': 0.1
    },
    dizzy: {
      // Dizzy: dizzy-eyes switch + head tilt + slack mouth corners
      'ParamAngleZ': 10, 'ParamMouthForm': -0.3, 'ParamBrowLAngle': 0.4, 'ParamBrowRAngle': 0.4
    },
    awkward: {
      // Awkward: ellipsis switch + a hint of sweat + uneven brows + wandering gaze + stiff mouth corners; eyes stay open
      'ParamBrowLY': 0.3, 'ParamBrowRY': -0.3, 'ParamMouthForm': -0.4,
      'ParamEyeBallX': 0.45, 'ParamEyeBallY': 0.1
    },
    thinking: {
      // Thinking: gaze toward an upper side (main feature) + uneven brows + flat mouth + head tilt
      'ParamEyeBallX': 0.55, 'ParamEyeBallY': 0.65, 'ParamBrowLY': 0.45, 'ParamBrowRY': -0.1,
      'ParamMouthForm': -0.1, 'ParamAngleZ': -6, 'ParamAngleX': 6
    }
  };

  /** Accent switches attached to expressions (sweat, ellipsis, half-closed eyes, dizzy eyes), faded in and out with the expression. */
  var EXPRESSION_ACCENT = {
    afraid: 'sweat', embarrassed: 'sweat', awkward: 'dots', sleepy: 'halfeye', dizzy: 'dizzy'
  };

  /**
   * Native exp3 layered on top of an expression. Only one transient expression at a time; a new one replaces the old.
   * exp3 only provides the eyes / mouth-shape layer; face direction and blush still come from the parameter table,
   * so the two are allowed to stack rather than being mutually exclusive.
   */
  var EXPRESSION_EXP3 = {
    laugh: 'expressions/by.exp3.json',     // squeezed-shut-eyes laugh
    sparkle: 'expressions/xxy.exp3.json',  // starry eyes
    speechless: 'expressions/wuyu.exp3.json',
    pout: 'expressions/z3.exp3.json',
    flustered: 'expressions/z2.exp3.json',
    surprised: 'expressions/z1.exp3.json',
    angry: 'expressions/z3.exp3.json',      // angry pout
    afraid: 'expressions/z2.exp3.json'      // panicked mouth
  };

  /** Native exp3 gestures. */
  var GESTURE_EXP3 = {
    wave_r: 'expressions/syhs.exp3.json',
    wave_l: 'expressions/szhs.exp3.json',
    heart: 'expressions/sbx.exp3.json',
    cover_mouth: 'expressions/swz.exp3.json'
  };
  // Note: han (sweat) is not registered in model3 and using it logs a warning, so it is not offered.

  /**
   * Each exp3 file contains just one "switch parameter = 1, Blend: Add" (e.g. by -> Param66 squeezed-shut eyes).
   * The engine's playExpression clears the expression first and then hard-cuts, which looks like a hitch before the change.
   * Instead the pose layer ramps the switch parameter from 0 to 1 (old switch 1 -> 0 at the same time), cross-fading with the face
   * parameters, with no cleared frame at all. Mapping taken from yui-sister/expressions/*.exp3.json (verified one by one).
   */
  var EXP3_PARAM = {
    'expressions/by.exp3.json': 'Param66',    // squeezed-shut eyes
    'expressions/xxy.exp3.json': 'Param68',   // starry eyes
    'expressions/wuyu.exp3.json': 'Param67',  // speechless
    'expressions/z1.exp3.json': 'Param71',    // teeth mouth
    'expressions/z2.exp3.json': 'Param72',    // panicked mouth
    'expressions/z3.exp3.json': 'Param78',    // angry pout
    'expressions/yyy.exp3.json': 'Param73',   // dizzy eyes
    'expressions/sbx.exp3.json': 'Param74',   // finger heart
    'expressions/swz.exp3.json': 'Param76',   // cover mouth
    'expressions/syhs.exp3.json': 'Param75',  // wave right
    'expressions/szhs.exp3.json': 'Param77'   // wave left
  };
  /** Every expression / gesture / accent switch in the model (checked against cdi3): in VN mode all are controlled by the expression layer. */
  var ALL_SWITCHES = ['Param66', 'Param67', 'Param68', 'Param69', 'Param70', 'Param71', 'Param72',
    'Param73', 'Param74', 'Param75', 'Param76', 'Param77', 'Param78', 'Param86'];
  /** Extra accent switches (built into the model, not registered as exp3, but the parameters exist): sweat, ellipsis, half-closed eyes. */
  var ACCENT_PARAM = { sweat: 'Param69', dots: 'Param70', halfeye: 'Param86', dizzy: 'Param73' };

  // Switch layer: parameter name -> current value (0..1), written every frame by poseApply; independent of trail and of the expression weight
  var switchVals = Object.create(null);
  var switchTarget = Object.create(null);   // 'face' | 'hand' | 'accent' -> parameter name
  var switchTweens = Object.create(null);
  var slotParams = Object.create(null);   // slot -> every switch it has driven (leftovers to fade)

  function fadeSwitch(slot, param, ms) {
    var dur = (ms === undefined) ? 320 : ms;
    var old = switchTarget[slot] || null;
    if (old === param) return Promise.resolve(true);
    switchTarget[slot] = param || null;
    if (switchTweens[slot]) cancelFrameToken(switchTweens[slot]);
    var token = { cancelled: false, cancelFrame: null, onCancel: null };
    switchTweens[slot] = token;
    var owned = slotParams[slot] || (slotParams[slot] = Object.create(null));
    if (param) owned[param] = true;
    // Every switch of this slot that still has weight fades out, not only the last target: an
    // interrupted change (laugh -> sparkle -> neutral) would otherwise leave laugh's switch on.
    var olds = Object.keys(owned).filter(function (k) { return k !== param && switchVals[k]; });
    var fromOlds = Object.create(null);
    olds.forEach(function (k) { fromOlds[k] = switchVals[k]; });
    var fromNew = param ? (switchVals[param] || 0) : 0;
    installPose();
    // Not in the shared tween pool: stage actions (shot/enter) call stopTweens(), and switches must not be cut off halfway
    return new Promise(function (resolve) {
      token.onCancel = function () { resolve(false); };
      var t0 = now();
      function step() {
        token.cancelFrame = null;
        if (token.cancelled) { token.onCancel = null; resolve(false); return; }
        var p = dur > 0 ? clamp01((now() - t0) / dur) : 1;
        var e = easeInOutSine(p);
        olds.forEach(function (k) { switchVals[k] = lerp(fromOlds[k], 0, e); });
        if (param) switchVals[param] = lerp(fromNew, 1, e);
        if (p >= 1) {
          olds.forEach(function (k) { if (!switchVals[k]) delete switchVals[k]; });
          if (switchTweens[slot] === token) delete switchTweens[slot];
          token.onCancel = null;
          resolve(true);
          return;
        }
        token.cancelFrame = schedulePacedFrame(step);
      }
      if (dur <= 0) step(); else token.cancelFrame = schedulePacedFrame(step);
    });
  }

  function clearSwitches() {
    for (var k in switchTweens) {
      if (switchTweens[k]) cancelFrameToken(switchTweens[k]);
      delete switchTweens[k];
    }
    for (var a in switchVals) delete switchVals[a];
    for (var b in switchTarget) delete switchTarget[b];
    for (var c in slotParams) delete slotParams[c];
  }

  function playExp3(file, slot, ms) {
    var param = EXP3_PARAM[file];
    if (param) return fadeSwitch(slot || 'face', param, ms);
    var g = window.live2dManager;
    if (!g || typeof g.playExpression !== 'function') return Promise.resolve(false);
    try {
      return Promise.resolve(g.playExpression('demo_vn', file)).then(
        function (ok) { return ok !== false; },
        function () { return false; }
      );
    } catch (e) {
      return Promise.resolve(false);
    }
  }

  function clearExp3(slot, ms) {
    if (slot) return fadeSwitch(slot, null, ms);
    fadeSwitch('face', null, 0);
    fadeSwitch('hand', null, 0);
    var g = window.live2dManager;
    if (g && typeof g.clearExpression === 'function') {
      try { g.clearExpression(); } catch (e) { /* ignore */ }
    }
  }

  // ---------------------------------------------------------------- Peek poses

  /**
   * On this model AngleX=10 is barely visible;
   * it takes AngleZ=30 + BodyAngleZ=10 to read as a clear head tilt.
   *
   * dir means "which side of the frame she leans toward":
   *   left  leans toward the left of the frame, head tilts left, peeks in from the left
   *   right leans toward the right of the frame, head tilts right, peeks in from the right
   */
  var PEEK_POSES = {
    front: {
      params: {
        'ParamAngleZ': 10, 'ParamBodyAngleZ': 6,
        'ParamAngleY': 6, 'ParamAngleX': 10, 'ParamBodyAngleX': 8
      },
      scale: 1.25,
      slideFrom: null
    },
    left: {
      params: {
        'ParamBodyAngleZ': 8, 'ParamAngleZ': 18,
        'ParamBodyAngleX': -10, 'ParamAngleX': -25
      },
      scale: 1.12,
      slideFrom: 'left'
    },
    right: {
      params: {
        'ParamBodyAngleZ': -8, 'ParamAngleZ': -18,
        'ParamBodyAngleX': 10, 'ParamAngleX': 25
      },
      scale: 1.12,
      slideFrom: 'right'
    }
  };

  // ---------------------------------------------------------------- Stage guard

  /**
   * Stage methods (enter / exit / peek / camera) require VN mode to have been entered first.
   *
   * Without begin() they short-circuit with false, so the model is never moved off-screen in the page's everyday state.
   * Expressions, gestures, head tilt and blinks only write parameters and never touch the stage, so this guard does not apply to them.
   */
  function requireStaging(what) {
    if (started && getStage()) return true;
    return false;
  }

  // ---------------------------------------------------------------- API

  var api = {};

  /** Wait for live2dManager.currentModel to become available; dispatches demovnmotion:ready once ready. */
  api.ready = function () {
    return new Promise(function (resolve) {
      if (getManager()) { resolve(true); return; }
      var waited = 0;
      var step = 120;
      var timer = setInterval(function () {
        if (getManager()) {
          clearInterval(timer);
          try { window.dispatchEvent(new Event('demovnmotion:ready')); } catch (e) { /* ignore */ }
          resolve(true);
          return;
        }
        waited += step;
        if (waited >= MANAGER_WAIT_MS) { clearInterval(timer); resolve(false); }
      }, step);
    });
  };

  // Show generation: bumped by begin(), so the fade-out of an earlier end() (the caller does not
  // await it) can never reset the show that started after it.
  var showGen = 0;
  var endPending = false;   // an end() whose fade-out has not reset the stage yet

  /** Enter VN mode: disable mouse tracking, install the pose hook, compose at 62%. */
  api.begin = function () {
    var gen = ++showGen;
    return api.ready().then(function (ok) {
      if (!ok) return false;
      // A newer begin() started while this call waited for the model: leave its state untouched.
      if (gen !== showGen) return false;
      var g = getManager();
      if (!getStage()) return false;
      // The previous show is still fading out: finish its cleanup now (this also cancels that fade)
      if (endPending) api.reset();
      // Shot calibration first: a model with no layout yet (zero-height bounds) cannot be framed,
      // so report the failure before taking mouse tracking and the pose away from the app.
      if (!calibrate()) return false;

      try {
        // Capture only once, when no session holds the original value.
        // On replay reset() has already restored the original to the engine, so the current value equals the user's original;
        // even on an abnormal path the true original is never overwritten by a modified value.
        if (mouseTrackingOriginal === null && typeof g.isMouseTrackingEnabled === 'function') {
          mouseTrackingOriginal = g.isMouseTrackingEnabled();
        }
        if (typeof g.setMouseTrackingEnabled === 'function') g.setMouseTrackingEnabled(false);
      } catch (e) { /* ignore */ }

      installPose();
      // the face rig starts from the model's current face (no jump), then chases neutral
      try {
        var core0 = getCore();
        if (core0) FACE_KEYS.forEach(function (k) {
          var v0 = core0.getParameterValueById(FACE[k]);
          rig.x[k] = (typeof v0 === 'number' && isFinite(v0)) ? v0 : (FACE_NEUTRAL[k] || 0);
          rig.v[k] = 0;
        });
      } catch (e0) { /* ignore */ }
      rigTargets({}, now());
      blinkPlan.next = now() + 1200; blinkPlan.t0 = -1;
      setFaceOwn(1, 400);

      // place directly at MS (calibrated above)
      placeView(shotScale('MS'), SHOTS.MS.eye, 0, 1, true);

      started = true;
      currentExpression = null;
      currentGesture = null;
      currentPeek = null;
      currentShot = 'MS';
      shotBeforePeek = null;
      return true;
    }).catch(function (e) {
      console.warn('[DemoVNMotion] begin failed:', e);
      return false;
    });
  };

  /**
   * Leave VN mode and restore mouse tracking.
   *
   * Note reset() is an instant return to the engine's original state (used for replay) and jumps straight back to the far right.
   * A normal ending should use end(): fade the stage out smoothly first, then reset(), so the audience sees no jump.
   * Mouse tracking is restored by reset(); it is not handled again here to avoid two code paths each writing it.
   */
  api.end = function () {
    var g = window.live2dManager;
    var s = getStage();
    var canAnimate = !!(g && s && s.alpha !== undefined);
    // A begin() still waiting for the model belongs to the show that is ending: bumping the
    // generation makes it give up instead of taking the stage back afterwards.
    var gen = ++showGen;
    endPending = true;

    var p = canAnimate
      ? tween(420, function (t) {
          try { s.alpha = lerp(s.alpha, 0, t); } catch (e) { /* ignore */ }
        }).then(function () { return gen === showGen ? api.reset() : false; })   // a newer show owns the stage now
      : api.reset();

    return p.then(function () {
      if (gen === showGen) started = false;
      return true;
    });
  };

  /** Restore the user's original mouse-tracking setting; does nothing when no session holds the original. */
  function restoreMouseTracking() {
    var g = window.live2dManager;
    try {
      if (g && typeof g.setMouseTrackingEnabled === 'function'
          && mouseTrackingOriginal !== null) {
        g.setMouseTrackingEnabled(mouseTrackingOriginal);
      }
    } catch (e) { /* ignore */ }
    mouseTrackingOriginal = null;
  }

  /**
   * Synchronous reset: clear the hook and expressions, stage back to identity, alpha=1, stop all tweens.
   *
   * Also restores mouse tracking to the user's original value: this is the only restore point on the replay path
   * (resetPlayback -> begin). The stored original is cleared afterwards and the next begin captures it again from the engine
   * (which is then the user's original), so any number of replays never loses or accumulates errors.
   */
  api.reset = function () {
    stopTweens();
    endPending = false;
    relayoutPending = false;
    clearTrail();
    currentExpression = null;
    currentGesture = null;
    currentPeek = null;
    started = false;

    uninstallPose();
    setFaceOwn(0, 0);
    fxLayer.cur = []; fxLayer.prev = [];   // a foreign model's expression effects end with the show
    clearSwitches();
    clearExp3();
    resetStage();
    restoreMouseTracking();

    stageBase.anchor = null;
    stageBase.dx = 0;
    viewRot = 0;
    if (shakeToken) { cancelFrameToken(shakeToken); shakeToken = null; }

    // shot state
    calib = null;
    currentShot = null;
    shotBeforePeek = null;
    view.eye = 0;
    view.dx = 0;
    return Promise.resolve(true);
  };

  /** Slide in from off-screen with overshoot at the end. shot sets the landing shot (default MS; W or unknown values use MS). */
  api.enter = function (opts) {
    opts = opts || {};
    var from = opts.from === 'left' ? 'left' : 'right';
    var duration = (opts.duration === undefined) ? 900 : opts.duration;
    var overshoot = (opts.overshoot === undefined) ? 0.06 : opts.overshoot;
    var shotName = opts.shot;
    if (!SHOTS[shotName] || SHOTS[shotName].hidden) shotName = 'MS';

    return api.ready().then(function (ok) {
      if (!ok) return false;
      if (!requireStaging('enter')) return false;
      stopTweens();
      var s = getStage();
      if (!s) return false;

      var k = shotScale(shotName);
      var eye = SHOTS[shotName].eye;
      var viewW = window.innerWidth || 1280;
      // slide in from off-screen: the start point pushes the whole sprite outside the screen
      var dx0 = (from === 'left' ? -1 : 1) * 0.95 * viewW;

      placeView(k, eye, dx0, 0, true);

      return tween(duration, function (p) {
        try {
          placeView(k, eye, lerp(dx0, 0, p), clamp01(p / 0.4), true);
        } catch (e) { /* ignore */ }
      }, function () {
        currentShot = shotName;
      }, function (t) { return easeOutBack(t, overshoot); });
    }).catch(function (e) {
      console.warn('[DemoVNMotion] enter failed:', e);
      return false;
    });
  };

  /** Step back and fade out (shrinking reads more like "stepping back half a step" than translating). */
  api.exit = function (opts) {
    opts = opts || {};
    var dx = (opts.dx === undefined) ? 40 : opts.dx;
    var relScale = (opts.scale === undefined) ? 0.96 : Number(opts.scale);
    var duration = (opts.duration === undefined) ? 1000 : opts.duration;

    return api.ready().then(function (ok) {
      if (!ok) return false;
      if (!requireStaging('exit')) return false;
      stopTweens();
      var s = getStage();
      if (!s) return false;

      // scale is a multiple of the current shot, not an absolute scale value
      var k0 = s.scale ? s.scale.x : 1;
      var k1 = k0 * relScale;
      var eye0 = view.eye;
      var dx0 = view.dx;
      var alpha0 = (s.alpha === undefined) ? 1 : s.alpha;

      return tween(duration, function (p) {
        try {
          placeView(lerp(k0, k1, p), eye0, dx0 + dx * p, lerp(alpha0, 0, p));
        } catch (e) { /* ignore */ }
      }, function () {
        // stay transparent after the exit to avoid flashing back; the transform is left for reset() to clean up
        try { s.visible = false; } catch (e) { /* ignore */ }
        currentShot = 'W';
      }, easeInCubic);
    }).catch(function (e) {
      console.warn('[DemoVNMotion] exit failed:', e);
      return false;
    });
  };

  /**
   * Peek.
   *   front: lean forward in place
   *   left/right: lean in sideways, sliding in from off-screen by default (slide:false leans in place)
   *
   * Target shot T is resolved in this order:
   *   1. opts.shot
   *   2. legacy push parameter: >=1.4 -> CU, >=1.15 -> MCU, otherwise MS
   *   3. keep currentShot (MS when it is W or null)
   */
  api.peek = function (opts) {
    opts = opts || {};
    var dir = opts.dir || 'front';
    var duration = (opts.duration === undefined) ? 800 : opts.duration;

    var pose = PEEK_POSES[dir];
    if (!pose) return Promise.resolve(false);

    return api.ready().then(function (ok) {
      if (!ok) return false;
      if (!requireStaging('peek')) return false;
      stopTweens();
      var s = getStage();
      if (!s) return false;

      // ---- resolve the target shot ----
      var target = null;
      if (opts.shot && SHOTS[opts.shot] && !SHOTS[opts.shot].hidden) {
        target = opts.shot;
      } else if (opts.push !== undefined) {
        var push = Number(opts.push);
        target = (push >= 1.4) ? 'CU' : (push >= 1.15 ? 'MCU' : 'MS');
      } else if (currentShot && !SHOTS[currentShot].hidden) {
        target = currentShot;
      } else {
        target = 'MS';
      }

      shotBeforePeek = currentShot;

      var kT = shotScale(target);
      var eyeT = SHOTS[target].eye;
      var viewW = window.innerWidth || 1280;
      var k0 = s.scale ? s.scale.x : 1;

      // ---- start point: side peeks come from off-screen, others from the current pose ----
      var dx0;
      if (dir !== 'front' && opts.slide !== false) {
        dx0 = (dir === 'left' ? -0.5 : 0.5) * viewW;
        placeView(kT, eyeT, dx0, 1, true);
        k0 = kT;
      } else {
        dx0 = view.dx;
      }

      currentPeek = dir;

      var pPose = setTrail(pose.params, Math.round(duration * 0.7));

      var pCam = tween(duration, function (p) {
        try {
          placeView(lerp(k0, kT, p), lerp(view.eye, eyeT, p), lerp(dx0, 0, p));
        } catch (e) { /* ignore */ }
      }, function () {
        currentShot = target;
      });

      return Promise.all([pPose, pCam]).then(function () { return true; });
    }).catch(function (e) {
      console.warn('[DemoVNMotion] peek failed:', e);
      return false;
    });
  };

  /**
   * Return to a shot: the pose fades out and the stage goes back to that shot's position.
   * Target shot T is opts.shot, then shotBeforePeek, then 'MS'.
   */
  api.unpeek = function (opts) {
    opts = opts || {};
    var duration = (opts.duration === undefined) ? 600 : opts.duration;

    return api.ready().then(function (ok) {
      if (!ok) return false;
      if (!requireStaging('unpeek')) return false;
      stopTweens();
      var s = getStage();
      if (!s) return false;

      var target = (opts.shot && SHOTS[opts.shot] && !SHOTS[opts.shot].hidden)
        ? opts.shot
        : (shotBeforePeek && SHOTS[shotBeforePeek] && !SHOTS[shotBeforePeek].hidden
          ? shotBeforePeek : 'MS');

      var kT = shotScale(target);
      var eyeT = SHOTS[target].eye;
      var k0 = s.scale ? s.scale.x : 1;
      var eye0 = view.eye;
      var dx0 = view.dx;
      currentPeek = null;

      var pPose = releaseTrail(duration);
      var pCam = tween(duration, function (p) {
        try {
          placeView(lerp(k0, kT, p), lerp(eye0, eyeT, p), lerp(dx0, 0, p), 1, true);
        } catch (e) { /* ignore */ }
      }, function () {
        placeView(kT, eyeT, 0, 1, true);
        currentShot = target;
        shotBeforePeek = null;
      });

      return Promise.all([pPose, pCam]).then(function () { return true; });
    }).catch(function (e) {
      console.warn('[DemoVNMotion] unpeek failed:', e);
      return false;
    });
  };

  /**
   * Switch to an expression. The parameter table applies immediately; laugh / sparkle also layer a native exp3.
   * Unknown names safely return false without throwing.
   */
  api.expression = function (name, opts) {
    opts = opts || {};
    var duration = (opts.duration === undefined) ? 380 : opts.duration;

    return api.ready().then(function (ok) {
      if (!ok) return false;
      if (EXPRESSION_PARAMS[name] === undefined) return false;
      if (!trailWeight) installPose(); // reinstall the hook when an expression is used again after reset

      var params = EXPRESSION_PARAMS[name];
      var exp3 = EXPRESSION_EXP3[name];

      currentExpression = name;

      // Switch exp3 at the same time as the parameter ramp instead of hard-cutting after it finishes:
      // the old expression fades out with the ramp and the new one fades in, with no pause or jump in between.
      // Staged transition: the eyes "take a breath" first (a quick blink for large changes / just softening for small ones),
      // then brows arrive first, eyes follow, mouth last; each part has its own spring, so the in-between state reads as one
      // expression forming rather than a linear blend of every parameter at once.
      var tNow = now();
      var change = faceDistance(params);
      if (change > 1.1 && opts.blink !== false) forcedBlink = { t0: tNow, dur: 230 };
      rigTargets(params, tNow + (change > 1.1 ? 110 : 0));
      setMicroProfile(name);
      var pParams = setTrail(params, duration, easeInOutSine);
      fadeSwitch('face', exp3 ? EXP3_PARAM[exp3] : null, Math.max(duration, 420));
      setFxLayer(name, Math.max(duration, 420));
      var acc = EXPRESSION_ACCENT[name];
      fadeSwitch('accent', acc ? ACCENT_PARAM[acc] : null, Math.max(duration, 480));
      return pParams.then(function () { return true; });
    }).catch(function (e) {
      console.warn('[DemoVNMotion] expression failed:', e);
      return false;
    });
  };

  /** Native gesture (exp3). none clears the current transient expression. */
  api.gesture = function (name) {
    return api.ready().then(function (ok) {
      if (!ok) return false;
      if (name === 'none') {
        currentGesture = null;
        return fadeSwitch('hand', null, 300);
      }
      var file = GESTURE_EXP3[name];
      if (!file) return false;
      currentGesture = name;
      return playExp3(file, 'hand', 320);
    }).catch(function () { return false; });
  };

  /** Head tilt: writes AngleZ, with BodyAngleZ following at 1/4. */
  api.tilt = function (deg, opts) {
    opts = opts || {};
    var duration = (opts.duration === undefined) ? 400 : opts.duration;
    var angle = Number(deg) || 0;

    return api.ready().then(function (ok) {
      if (!ok) return false;
      if (!trailWeight) installPose();
      return setTrail({
        'ParamAngleZ': angle,
        'ParamBodyAngleZ': angle / 4
      }, duration).then(function () { return true; });
    }).catch(function () { return false; });
  };

  /**
   * Repeated blinks. Uses the pose override's eye multiplier instead of the SDK blink,
   * so it never fights with an active expression.
   */
  api.blink = function (opts) {
    opts = opts || {};
    var times = (opts.times === undefined) ? 2 : opts.times;
    var interval = (opts.interval === undefined) ? 220 : opts.interval;
    var closeMs = (opts.duration === undefined) ? 110 : opts.duration;

    var blinkGen = showGen;
    var tweenGen = tweenGeneration;
    function isCurrent() {
      return blinkGen === showGen && tweenGen === tweenGeneration;
    }
    return api.ready().then(function (ok) {
      if (!ok || !isCurrent()) return false;
      if (!getCore()) return false;
      if (!trailWeight) installPose();

      if (faceOwn > 0.001) {
        // in staging mode the eyes belong to the face rig: use a "blink beat" so they close fully and open naturally
        var seqR = Promise.resolve();
        for (var bi = 0; bi < times; bi++) {
          seqR = seqR.then(function () {
            if (blinkGen !== showGen) return null;   // that show ended: no blink in the next one
            forcedBlink = { t0: now(), dur: Math.max(200, closeMs * 2.4) };
            return sleep(Math.max(200, closeMs * 2.4) + interval);
          });
        }
        return seqR.then(function () { return true; });
      }

      var poseGen = trailGen;
      var left = trailTargets.ParamEyeLOpen;
      var right = trailTargets.ParamEyeROpen;
      function ownsEyes() {
        return isCurrent() && poseGen === trailGen;
      }
      function one(completed) {
        if (!completed || !ownsEyes()) return false;
        return tween(closeMs, function (p) {
          if (!ownsEyes()) return;
          var k = (p < 0.5) ? (1 - p * 2) : ((p - 0.5) * 2);
          trailTargets.ParamEyeLOpen = k;
          trailTargets.ParamEyeROpen = k;
        }).then(function (finished) {
          // Reset cleared the pose, or a new expression owns it. Never restore old eyes over it.
          if (!finished || !ownsEyes()) return false;
          if (left === undefined) delete trailTargets.ParamEyeLOpen;
          else trailTargets.ParamEyeLOpen = left;
          if (right === undefined) delete trailTargets.ParamEyeROpen;
          else trailTargets.ParamEyeROpen = right;
          return sleep(interval).then(ownsEyes);
        });
      }

      var seq = Promise.resolve(true);
      for (var i = 0; i < times; i++) seq = seq.then(one);
      return seq;
    }).catch(function () { return false; });
  };

  /**
   * Camera compatibility layer (older scripts may still use it; new scripts must not use camera).
   *
   * With opts.shot it is equivalent to shot(opts.shot). Otherwise scale is treated as a **multiple of MS**,
   * scaled around the eye line; focus is ignored (the signature is kept for compatibility with old callers).
   */
  api.camera = function (opts) {
    opts = opts || {};
    var duration = (opts.duration === undefined) ? 700 : opts.duration;

    if (opts.shot) {
      return api.shot(opts.shot, { duration: duration });
    }

    var target = (opts.scale === undefined) ? 1 : Number(opts.scale);

    return api.ready().then(function (ok) {
      if (!ok) return false;
      if (!requireStaging('camera')) return false;
      stopTweens();
      var s = getStage();
      if (!s) return false;

      var k1 = shotScale('MS') * target;
      var k0 = s.scale ? s.scale.x : 1;
      var eye0 = view.eye;
      var dx0 = view.dx;

      return tween(duration, function (p) {
        try {
          placeView(lerp(k0, k1, p), eye0, lerp(dx0, 0, p));
        } catch (e) { /* ignore */ }
      }, function () {
        currentShot = (target === 1) ? 'MS' : null;
      });
    }).catch(function () { return false; });
  };

  /**
   * Switch shot. name is 'W' | 'MS' | 'MCU' | 'CU'.
   *
   * Visible shots: over duration, interpolate scale and eye from current to target, reset dx to zero,
   *           easeOutCubic, **without changing alpha / visible**.
   * 'W': over duration fade alpha to 0, then visible = false; scale and position are unchanged.
   * Unknown names return false. Never rejects.
   */
  api.shot = function (name, opts) {
    opts = opts || {};
    var sh = SHOTS[name];
    if (!sh) return Promise.resolve(false);

    return api.ready().then(function (ok) {
      if (!ok) return false;
      if (!requireStaging('shot')) return false;
      stopTweens();
      var s = getStage();
      if (!s) return false;
      if (!calib && !calibrate()) return false;

      // ---- W: empty shot, character hidden ----
      if (sh.hidden) {
        var duration = (opts.duration === undefined) ? 600 : opts.duration;
        var a0 = (s.alpha === undefined) ? 1 : s.alpha;
        return tween(duration, function (p) {
          try { s.alpha = lerp(a0, 0, p); } catch (e) { /* ignore */ }
        }, function () {
          try { s.visible = false; } catch (e) { /* ignore */ }
          currentShot = 'W';
        });
      }

      // ---- visible shots ----
      var dur = (opts.duration === undefined) ? 350 : opts.duration;
      var k1 = shotScale(name);
      if (k1 === null) return false;
      // dy is the vertical eye-line offset (fraction of screen height; positive = figure moves down / camera tilts up, negative = figure up / camera tilts down)
      var eye1 = sh.eye + (Number(opts.dy) || 0);
      var k0 = s.scale ? s.scale.x : 1;
      var eye0 = view.eye;
      var dx0 = view.dx;
      // dx is a horizontal composition offset as a fraction of screen width (negative = figure left, leaving space on the right); defaults back to the center slot
      var dx1 = (opts.dx === undefined) ? 0 : Number(opts.dx) * (window.innerWidth || 1280);
      var ease = EASINGS[opts.ease] || null;
      try { if (!s.visible) { s.visible = true; s.alpha = 1; } } catch (e0) { /* ignore */ }

      return tween(dur, function (p) {
        try {
          placeView(lerp(k0, k1, p), lerp(eye0, eye1, p), lerp(dx0, dx1, p));
        } catch (e) { /* ignore */ }
      }, function () {
        currentShot = name;
      }, ease);
    }).catch(function (e) {
      console.warn('[DemoVNMotion] shot failed:', e);
      return false;
    });
  };

  // ---------------------------------------------------------------- Camera move extensions
  var EASINGS = {
    linear: function (t) { return t; },
    in: easeInCubic,
    out: easeOutCubic,
    inout: easeInOutSine,
    slow: function (t) { return t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2; },
    // overshoot / elastic / landing bounce
    back: function (t) { var c1 = 1.70158, c3 = c1 + 1; return 1 + c3 * Math.pow(t - 1, 3) + c1 * Math.pow(t - 1, 2); },
    elastic: function (t) { if (t === 0 || t === 1) return t; return Math.pow(2, -10 * t) * Math.sin((t * 10 - 0.75) * (2 * Math.PI) / 3) + 1; },
    bounce: function (t) { var n = 7.5625, d = 2.75; if (t < 1 / d) return n * t * t; if (t < 2 / d) return n * (t -= 1.5 / d) * t + 0.75; if (t < 2.5 / d) return n * (t -= 2.25 / d) * t + 0.9375; return n * (t -= 2.625 / d) * t + 0.984375; }
  };
  api.easings = function () { return Object.keys(EASINGS); };

  /** Dutch angle: tilt the frame by deg degrees (0 = level). For imbalance, fear, confusion. */
  api.dutch = function (deg, opts) {
    opts = opts || {};
    var dur = (opts.duration === undefined) ? 700 : opts.duration;
    return api.ready().then(function (ok) {
      if (!ok || !requireStaging('dutch') || !calib) return false;
      var r0 = viewRot, r1 = (Number(deg) || 0) * Math.PI / 180;
      var s = getStage();
      var k = (s && s.scale) ? s.scale.x : shotScale('MS');
      return tween(dur, function (p) {
        viewRot = lerp(r0, r1, p);
        placeView(k, view.eye, view.dx);
      }, null, easeInOutSine);
    }).catch(function () { return false; });
  };

  /**
   * Handheld shake: low-frequency jitter over the current composition for duration ms (not in the tween pool, does not interrupt other animations).
   * amp is a fraction of screen height (0.004 ~= 3px). For tension, heartbeat, catching breath after running.
   */
  var shakeToken = null;
  api.handheld = function (opts) {
    opts = opts || {};
    var ms = (opts.duration === undefined) ? 1200 : opts.duration;
    var amp = (opts.amp === undefined) ? 0.004 : opts.amp;
    return api.ready().then(function (ok) {
      if (!ok || !requireStaging('handheld') || !calib) return false;
      if (shakeToken) cancelFrameToken(shakeToken);
      var token = { cancelled: false, cancelFrame: null, onCancel: null }; shakeToken = token;
      var s = getStage();
      var t0 = now();
      return new Promise(function (resolve) {
        token.onCancel = function () { resolve(false); };
        function step() {
          token.cancelFrame = null;
          if (token.cancelled || !s) {
            if (shakeToken === token) shakeToken = null;
            token.onCancel = null;
            resolve(false);
            return;
          }
          var H = window.innerHeight || 720, W = window.innerWidth || 1280;
          var t = now() - t0, p = clamp01(t / ms);
          var fade = Math.sin(Math.PI * p);           // smooth at both ends, no abrupt stop
          var ox = (Math.sin(t / 97) + Math.sin(t / 53) * 0.5) * amp * H * fade;
          var oy = (Math.cos(t / 83) + Math.sin(t / 41) * 0.5) * amp * H * fade;
          try { s.position.set(FACE_X * W + view.dx + ox, view.eye * H + oy); } catch (e) { /* ignore */ }
          if (p >= 1) {
            if (shakeToken === token) shakeToken = null;
            token.onCancel = null;
            resolve(true);
            return;
          }
          token.cancelFrame = schedulePacedFrame(step);
        }
        token.cancelFrame = schedulePacedFrame(step);
      });
    }).catch(function () { return false; });
  };

  /**
   * Slow drift (breathing camera): push/pull the current shot by amount over duration (relative scale, 0.04 = 4%).
   * For long lines, silence and memories, so the frame feels alive instead of frozen.
   */
  api.drift = function (opts) {
    opts = opts || {};
    var dur = (opts.duration === undefined) ? 3000 : opts.duration;
    var amount = (opts.amount === undefined) ? 0.04 : opts.amount;
    var dx = (opts.dx === undefined) ? 0 : Number(opts.dx) * (window.innerWidth || 1280);
    return api.ready().then(function (ok) {
      if (!ok || !requireStaging('drift') || !calib) return false;
      var s = getStage();
      if (!s || !s.visible) return false;
      var k0 = s.scale.x, k1 = k0 * (1 + amount), dx0 = view.dx, dx1 = dx0 + dx, eye = view.eye;
      return tween(dur, function (p) { placeView(lerp(k0, k1, p), eye, lerp(dx0, dx1, p)); },
        null, EASINGS.linear);
    }).catch(function () { return false; });
  };

  /**
   * Recoil: the character steps back half a step (shrink + slight sink + body lean-back parameters), for fear, being startled, wanting to flee.
   * Unlike a camera pull-back, the camera stays still and the character is the one retreating.
   */
  api.recoil = function (opts) {
    opts = opts || {};
    var dur = (opts.duration === undefined) ? 520 : opts.duration;
    var depth = (opts.depth === undefined) ? 0.9 : opts.depth;
    return api.ready().then(function (ok) {
      if (!ok || !requireStaging('recoil') || !calib) return false;
      var s = getStage();
      if (!s || !s.visible) return false;
      var k0 = s.scale.x, k1 = k0 * depth, eye0 = view.eye, eye1 = eye0 + 0.02;
      if (!trailWeight) installPose();
      var base = {};
      for (var key in trailTargets) base[key] = trailTargets[key];
      base.ParamBodyAngleX = -6; base.ParamAngleY = (base.ParamAngleY || 0) - 4;
      setTrail(base, dur, easeOutCubic);
      return tween(dur, function (p) { placeView(lerp(k0, k1, p), lerp(eye0, eye1, p), view.dx); },
        null, easeOutCubic);
    }).catch(function () { return false; });
  };

  /** Accent switches: sweat / dots (ellipsis) / halfeye (half-closed eyes) / dizzy; on=false fades out. */
  api.accent = function (name, on, opts) {
    opts = opts || {};
    var p = ACCENT_PARAM[name];
    if (!p) return Promise.resolve(false);
    return api.ready().then(function (ok) {
      if (!ok) return false;
      return fadeSwitch('accent', on === false ? null : p, opts.duration === undefined ? 360 : opts.duration);
    });
  };

  /**
   * Report the current frame geometry (as screen fractions) for acceptance scripts.
   * Returns null before begin or without calibration.
   *
   * screenY(f) = (py + (bboxY(f) − vy) × k) / innerHeight
   * bboxY(f)   = calib.pivotY + (f − eyeY) × calib.bbH
   */
  api.frame = function () {
    var s = getStage();
    if (!s || !calib || !started) return null;
    var L = MODEL_LANDMARKS;
    var k = s.scale ? s.scale.x : 1;
    var px = s.position ? s.position.x : 0;
    var py = s.position ? s.position.y : 0;
    var vx = s.pivot ? s.pivot.x : 0;
    var vy = s.pivot ? s.pivot.y : 0;
    var viewH = window.innerHeight || 720;
    var viewW = window.innerWidth || 1280;

    function screenY(f) {
      var bboxY = calib.pivotY + (f - L.eyeY) * calib.bbH;
      return (py + (bboxY - vy) * k) / viewH;
    }
    function r4(v) { return Math.round(v * 10000) / 10000; }

    return {
      shot: currentShot,
      scale: r4(k),
      headFrac: r4((L.chinY - L.crownY) * calib.bbH * k / viewH),
      crownY: r4(screenY(L.crownY)),
      eyeY: r4(screenY(L.eyeY)),
      chinY: r4(screenY(L.chinY)),
      eyeX: r4(px / viewW),
      earTipY: r4(screenY(L.earTipY)),
      spriteBottomY: r4(screenY(L.feetY)),
      alpha: r4(s.alpha === undefined ? 1 : s.alpha),
      visible: !!s.visible
    };
  };

  /** Optional: play an SDK motion group directly. Scripts do not use this by default. */
  api.motion = function (group) {
    return api.ready().then(function (ok) {
      if (!ok) return false;
      var g = window.live2dManager;
      if (!g || typeof g.playMotion !== 'function') return false;
      try {
        if (typeof g.stopAllMotions === 'function') g.stopAllMotions();
      } catch (e) { /* ignore */ }
      return Promise.resolve(g.playMotion(group)).then(
        function (r) { return r !== false; },
        function () { return false; }
      );
    }).catch(function () { return false; });
  };

  /** Body motion amplitude during staging (0..1, default 0.55-0.7 per parameter) */
  api.bodyAmplitude = function (k) {
    if (typeof k === 'number') BODY_PARAMS.forEach(function (id) { BODY_AMP[id] = Math.max(0, Math.min(1, k)); });
    return BODY_AMP;
  };

  /** Face rig state (for acceptance scripts) */
  api.faceRig = function () {
    var o = {};
    FACE_KEYS.forEach(function (k) { o[k] = { x: +rig.x[k].toFixed(3), t: rig.t[k] }; });
    return { on: faceOwn > 0.5, profile: rigProfile, ch: o };
  };

  /** Yield the mouth while speaking (called by vn-voice); afterwards the expression layer regains control of the mouth */
  api.yieldMouth = function (on) { mouthYielded = !!on; };

  /** Available expression names (used by the director layer and UI for validation) */
  api.expressions = function () { return Object.keys(EXPRESSION_PARAMS); };

  api.state = function () {
    var s = getStage();
    var kNow = (s && s.scale) ? s.scale.x : 1;
    var kMS = shotScale('MS');
    var rel = (kMS && kMS > 0) ? (kNow / kMS) : 1;
    return {
      active: started,
      shot: currentShot,
      expression: currentExpression,
      exprAdapt: foreignModel() ? { fx: fxLayer.cur.map(function (x) { return (x.ex.name || x.ex.file) + '×' + x.k; }) } : 'yui',
      gesture: currentGesture,
      peek: currentPeek,
      cameraScale: Math.round(rel * 10000) / 10000
    };
  };

  // ---------------------------------------------------------------- resize

  /**
   * The engine recomputes the model's x/y/scale on resize, so the composition offset must be recomputed for the new viewport.
   * Running animations are not interrupted; they finish on their own.
   */
  /**
   * Recompute composition after resize.
   *
   * Must be deferred: when the resize event fires, neither the PIXI renderer resolution nor the engine's model relayout
   * (the engine recomputes model x/y/scale) has landed yet, so getBounds() still reads the old
   * transform and yields a wrong dx, drifting the composition (observed 0.62 -> 0.40).
   * Waiting one rAF for the next rendered frame reads the real post-relayout coordinates.
   */
  var resizeTimer = null;
  var cancelResizeFrame = null;

  function rescheduleForResize() {
    if (!started) return;
    if (!getStage()) return;
    if (resizeTimer) clearTimeout(resizeTimer);
    if (cancelResizeFrame) {
      try { cancelResizeFrame(); } catch (e) { /* ignore */ }
      cancelResizeFrame = null;
    }
    // belt and braces: paced frame waits for a rendered frame, plus a short delay to absorb the engine's debounced relayout
    resizeTimer = setTimeout(function () {
      resizeTimer = null;
      if (!started) return;
      // running animations are not interrupted; they finish on their own, then the re-layout runs
      if (activeTweens.length > 0) { relayoutPending = true; return; }
      cancelResizeFrame = schedulePacedFrame(function () {
        cancelResizeFrame = null;
        if (!started || !getStage()) return;
        if (activeTweens.length > 0) { relayoutPending = true; return; }
        // the engine has relaid out the model for the new viewport, so calibration must be redone
        var keepShot = currentShot;
        var keepDx = view.dx;
        if (!calibrate()) return;
        if (keepShot && SHOTS[keepShot] && !SHOTS[keepShot].hidden) {
          placeView(shotScale(keepShot), SHOTS[keepShot].eye, keepDx, 1, true);
        } else if (keepShot === 'W') {
          placeView(shotScale('MS'), SHOTS.MS.eye, 0, 0, false);
        } else {
          placeView(shotScale('MS'), SHOTS.MS.eye, 0);
        }
      });
    }, 120);
  }

  if (typeof window !== 'undefined') {
    window.addEventListener('resize', rescheduleForResize);
  }

  window.DemoVNMotion = api;

  // If the model is already ready, dispatch ready once more so listeners do not miss it.
  if (getManager()) {
    setTimeout(function () {
      try { window.dispatchEvent(new Event('demovnmotion:ready')); } catch (e) { /* ignore */ }
    }, 0);
  }
})();
