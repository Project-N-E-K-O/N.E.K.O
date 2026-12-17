/**
 * Live2D model parameter adapter: lets theater blocking / expressions drive
 * non-Yui models through semantic channels (window.NekoParamAdapter).
 *
 * Motion / expression / mouth code only states intent (semantic channel +
 * normalized value); this layer maps it onto the current model:
 *   1. Find the parameter: standard ID first; otherwise the model3.json
 *      LipSync/EyeBlink groups, the Chinese/English/Japanese display names in
 *      cdi3, and the model's own expression files. Unresolved channels are
 *      skipped and recorded; we never guess by numbered IDs (Param57 etc.),
 *      whose meaning differs per model.
 *   2. Convert the value: channels use normalized values (bidirectional -1..1,
 *      unidirectional 0..1), expanded on write using the model's own
 *      min/max/default. A ±30 eyeball and a ±1 eyeball both get 0.5 and
 *      appear to turn by the same amount.
 *
 * Each coreModel is resolved once (cached in a WeakMap); per frame we only do
 * lookups and multiplications. Uses only public Cubism Core APIs: getParameterIndex / getParameterCount /
 * getParameterMinimumValue / getParameterMaximumValue / getParameterDefaultValue /
 * getParameterValueById / setParameterValueById / addParameterValueById。
 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else if (!root.NekoParamAdapter) root.NekoParamAdapter = factory();
})(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  // ---- Semantic channels ----
  // kind: 'bi'  bidirectional (centered on the default; -1..1 maps to default->min / default->max)
  //       'uni' unidirectional (0..1 maps from the default to the end farthest from it)
  // ids: standard IDs (most models follow the Cubism standard parameter list)
  // names: regex over cdi3 display names (Chinese / Japanese / English), used only when the standard ID is missing
  // exclude: names that match but must not be used (e.g. a tear-sway parameter is not the tears themselves)
  var CHANNELS = {
    headX:      { kind: 'bi', ids: ['ParamAngleX'], names: /^角度\s*X$|angle\s*x$/i },
    headY:      { kind: 'bi', ids: ['ParamAngleY'], names: /^角度\s*Y$|angle\s*y$/i },
    headZ:      { kind: 'bi', ids: ['ParamAngleZ'], names: /^角度\s*Z$|angle\s*z$/i },
    bodyX:      { kind: 'bi', ids: ['ParamBodyAngleX'], names: /身体.*(旋转|角度).*X|体.*X|body.*x/i },
    bodyY:      { kind: 'bi', ids: ['ParamBodyAngleY'], names: /身体.*(旋转|角度).*Y|体.*Y|body.*y/i },
    bodyZ:      { kind: 'bi', ids: ['ParamBodyAngleZ'], names: /身体.*(旋转|角度).*Z|体.*Z|body.*z/i },
    breath:     { kind: 'uni', ids: ['ParamBreath'], names: /呼吸|breath/i },
    eyeBallX:   { kind: 'bi', ids: ['ParamEyeBallX'], names: /眼球\s*X|eye\s*ball\s*x/i },
    eyeBallY:   { kind: 'bi', ids: ['ParamEyeBallY'], names: /眼球\s*Y|eye\s*ball\s*y/i },
    eyeLOpen:   { kind: 'uni', ids: ['ParamEyeLOpen'], group: 'EyeBlink', side: 'L' },
    eyeROpen:   { kind: 'uni', ids: ['ParamEyeROpen'], group: 'EyeBlink', side: 'R' },
    eyeLSmile:  { kind: 'uni', ids: ['ParamEyeLSmile'], names: /左眼.*(微笑|笑)|eye\s*l.*smile/i },
    eyeRSmile:  { kind: 'uni', ids: ['ParamEyeRSmile'], names: /右眼.*(微笑|笑)|eye\s*r.*smile/i },
    browLY:     { kind: 'bi', ids: ['ParamBrowLY'], names: /左眉.*(上下|Y)|brow\s*l.*y/i },
    browRY:     { kind: 'bi', ids: ['ParamBrowRY'], names: /右眉.*(上下|Y)|brow\s*r.*y/i },
    browLAngle: { kind: 'bi', ids: ['ParamBrowLAngle'], names: /左眉.*角度|brow\s*l.*angle/i },
    browRAngle: { kind: 'bi', ids: ['ParamBrowRAngle'], names: /右眉.*角度|brow\s*r.*angle/i },
    browLForm:  { kind: 'bi', ids: ['ParamBrowLForm'], names: /左眉.*(变形|形)|brow\s*l.*form/i },
    browRForm:  { kind: 'bi', ids: ['ParamBrowRForm'], names: /右眉.*(变形|形)|brow\s*r.*form/i },
    mouthOpen:  { kind: 'uni', ids: ['ParamMouthOpenY', 'ParamMouthOpen'], group: 'LipSync',
                  names: /嘴.*(张开|開閉|开合)|口.*開閉|mouth\s*open/i, alt: ['ParamA'], shareAlt: true },
    mouthForm:  { kind: 'bi', ids: ['ParamMouthForm'], names: /嘴.*变形|口.*変形|mouth\s*form/i },
    // Vowel mouth shapes (common on VTube Studio / face-tracking models; otherwise only open + form are used)
    vowelA:     { kind: 'uni', ids: ['ParamA'], names: /^(口\s*)?(あ|啊|vowel\s*a)$/i },
    vowelI:     { kind: 'uni', ids: ['ParamI'], names: /^(口\s*)?(い|衣|vowel\s*i)$/i },
    vowelU:     { kind: 'uni', ids: ['ParamU'], names: /^(口\s*)?(う|乌|vowel\s*u)$/i },
    vowelE:     { kind: 'uni', ids: ['ParamE'], names: /^(口\s*)?(え|诶|vowel\s*e)$/i },
    vowelO:     { kind: 'uni', ids: ['ParamO'], names: /^(口\s*)?(お|哦|vowel\s*o)$/i },
    cheek:      { kind: 'uni', ids: ['ParamCheek'], names: /^(脸红|臉紅|照れ|赤面|blush)|脸颊.*泛红|頬/i,
                  exclude: /呼吸|鼓|puff/i },
    hairFront:  { kind: 'bi', ids: ['ParamHairFront'], names: /前发.*(摇|摆)|hair\s*front/i },
    hairSide:   { kind: 'bi', ids: ['ParamHairSide'], names: /侧发.*(摇|摆)|hair\s*side/i },
    hairBack:   { kind: 'bi', ids: ['ParamHairBack'], names: /后发.*(摇|摆)|hair\s*back/i },
    // ---- Model-specific effects below: matched by name only, never by numbered ID ----
    smile2:     { kind: 'bi', names: /^(笑|嘴角)$|mouth\s*corner\s*up/i, exclude: /眼|eye/i },
    mouthX:     { kind: 'bi', names: /^嘴\s*X$|^mouth\s*x$/i, prefer: /^嘴/ },
    teeth:      { kind: 'uni', names: /^(牙|牙齿|歯)$|teeth|tooth/i },
    blushFx:    { kind: 'uni', names: /^(脸红|臉紅|照れ|赤面)$/ },
    tears:      { kind: 'uni', names: /^(流泪|泪|淚|涙)$|^tears?$/i, exclude: /摇|揺|眼泪[LR]\d/ },
    tearfulEye: { kind: 'uni', names: /^(涙目|泪眼|泪目)$|tearful/i },
    darkFace:   { kind: 'uni', names: /^(脸黑|黒顔|阴影脸)$/ },
    angerMark:  { kind: 'uni', names: /^(生气|怒|怒り|青筋|anger)$/i },
    sweat:      { kind: 'uni', names: /^(汗|冷汗)$|^sweat$/i },
    pout:       { kind: 'uni', names: /嘟嘴|pout/i },
    flower:     { kind: 'uni', names: /^花花$/ }
  };

  // Emotion -> name keywords for the model's own expression files (fallback when no parameter exists)
  var EXPRESSION_HINTS = {
    happy:    /happy|joy|smile|笑|喜|开心|高兴|嬉|xxy|wy/i,
    sad:      /sad|cry|悲|哭|伤心|泣|涙/i,
    angry:    /angry|anger|怒|生气|气/i,
    surprised:/surpris|惊|驚|吃惊/i,
    shy:      /shy|blush|害羞|照れ|脸红/i
  };

  var cache = (typeof WeakMap === 'function') ? new WeakMap() : null;
  var lastProfile = null;

  function num(v, d) { v = Number(v); return isFinite(v) ? v : d; }
  function clamp(v, lo, hi) { return v < lo ? lo : (v > hi ? hi : v); }

  function paramCount(core) {
    try { return num(core.getParameterCount(), 0); } catch (e) { return 0; }
  }

  function paramIds(core) {
    // Cubism Web Framework's CubismModel has _parameterIds; the raw Live2DCubismCore
    // has _model.parameters.ids. If neither is available, probe standard IDs one by one.
    try {
      if (core._parameterIds && core._parameterIds.length) {
        return core._parameterIds.map(function (x) {
          return typeof x === 'string' ? x : (x && typeof x.getString === 'function'
            ? String(x.getString().s || x.getString()) : String(x && (x.s || x.id || x)));
        });
      }
    } catch (e) { /* try the next one */ }
    try {
      var ids = core._model && core._model.parameters && core._model.parameters.ids;
      if (ids && ids.length) return Array.prototype.slice.call(ids).map(String);
    } catch (e2) { /* try the next one */ }
    return null;
  }

  function rangeOf(core, idx) {
    var lo = 0, hi = 1, def = 0;
    try { lo = num(core.getParameterMinimumValue(idx), 0); } catch (e) { lo = 0; }
    try { hi = num(core.getParameterMaximumValue(idx), 1); } catch (e) { hi = 1; }
    try { def = num(core.getParameterDefaultValue(idx), NaN); } catch (e) { def = NaN; }
    if (!(hi > lo)) return null;              // a locked parameter counts as missing
    if (!isFinite(def)) def = (lo <= 0 && hi >= 0) ? 0 : lo;
    def = clamp(def, lo, hi);
    return { lo: lo, hi: hi, def: def };
  }

  // Center of a bidirectional channel: usually the default. If the default sits at
  // one end (e.g. mouth form 0..1, default 0) there is no other side, so use the
  // range midpoint and let -1..1 span the whole range.
  function biCenter(m) {
    var span = m.hi - m.lo;
    if (m.def - m.lo < span * 0.1 || m.hi - m.def < span * 0.1) return (m.lo + m.hi) / 2;
    return m.def;
  }

  function exists(core, id, count) {
    var idx = -1;
    try { idx = core.getParameterIndex(id); } catch (e) { idx = -1; }
    // Cubism assigns a virtual index (>= parameter count) to unknown IDs; reject those
    if (!(idx >= 0) || (count > 0 && idx >= count)) return -1;
    return idx;
  }

  /**
   * Build the channel map for a coreModel. info (optional):
   *   { settings: model3.json object, displayInfo: cdi3.json object, name: model name }
   */
  function profile(core, info) {
    if (!core) return null;
    if (cache) {
      var hit = cache.get(core);
      if (hit && (!info || hit.infoKey === infoKey(info))) return hit;
    }
    info = info || {};
    var count = paramCount(core);
    var ids = paramIds(core);
    var names = {};
    var dParams = info.displayInfo && info.displayInfo.Parameters;
    if (dParams && dParams.length) {
      for (var i = 0; i < dParams.length; i++) {
        if (dParams[i] && dParams[i].Id) names[dParams[i].Id] = String(dParams[i].Name || '').trim();
      }
      if (!ids) ids = dParams.map(function (p) { return p.Id; });
    }
    var groups = {};
    var gs = info.settings && info.settings.Groups;
    if (gs && gs.length) {
      for (var g = 0; g < gs.length; g++) {
        if (gs[g] && gs[g].Target === 'Parameter' && gs[g].Ids && gs[g].Ids.length) groups[gs[g].Name] = gs[g].Ids.slice();
      }
    }

    var map = {}, used = {}, missing = [], via = {};
    function take(ch, id, how) {
      var idx = exists(core, id, count);
      if (idx < 0 || used[id]) return false;
      var r = rangeOf(core, idx);
      if (!r) return false;
      map[ch] = { id: id, idx: idx, lo: r.lo, hi: r.hi, def: r.def, kind: CHANNELS[ch].kind };
      used[id] = ch;
      via[ch] = how;
      return true;
    }
    // Pass 1: every channel's own standard IDs, so a fallback for one channel can never
    // occupy another channel's standard parameter (e.g. ParamEyeROpen for the left eye,
    // ParamA for the mouth before the vowel A takes it).
    var pending = [];
    Object.keys(CHANNELS).forEach(function (ch) {
      var spec = CHANNELS[ch], k;
      if (spec.ids) for (k = 0; k < spec.ids.length; k++) if (take(ch, spec.ids[k], 'std')) return;
      pending.push(ch);
    });
    // Pass 2: the fallbacks (groups, display names, aliases) for the channels still open.
    pending.forEach(function (ch) {
      var spec = CHANNELS[ch], k;
      if (spec.group && groups[spec.group]) {
        var gIds = groups[spec.group];
        if (spec.side) {
          // Pick one eye from the EyeBlink group by L/R (or a left/right word)
          var pick = gIds.filter(function (id) {
            var n = (names[id] || '') + ' ' + id;
            // A side word, or an uppercase L / R not inside an uppercase word and not
            // starting a lowercase word: ParamEyeOpenL / EyeBlinkL / Eye_L count, while
            // "Control" (lowercase l), "EYE_BLINK_R" (the L of BLINK) and "Rotation" do not.
            return spec.side === 'L' ? (/(?:^|[^A-Z])L(?![a-z])/.test(n) || /左|left/i.test(n))
                                     : (/(?:^|[^A-Z])R(?![a-z])/.test(n) || /右|right/i.test(n));
          });
          for (k = 0; k < pick.length; k++) if (take(ch, pick[k], 'group')) return;
        } else {
          for (k = 0; k < gIds.length; k++) if (take(ch, gIds[k], 'group')) return;
        }
      }
      if (spec.names && ids && spec.prefer) {
        // When several names match, prefer the artist's Chinese name over a face-tracking input like MOUTHX
        for (k = 0; k < ids.length; k++) {
          var pid = ids[k], pn = names[pid] || '';
          if (pn && !used[pid] && spec.prefer.test(pn) && spec.names.test(pn) && take(ch, pid, 'name')) return;
        }
      }
      if (spec.names && ids) {
        for (k = 0; k < ids.length; k++) {
          var id = ids[k], n = names[id] || '';
          if (!n || used[id]) continue;
          if (spec.exclude && spec.exclude.test(n)) continue;
          if (spec.names.test(n) && take(ch, id, 'name')) return;
        }
      }
      if (spec.alt) for (k = 0; k < spec.alt.length; k++) {
        if (take(ch, spec.alt[k], 'alt')) return;
        // shareAlt: with no parameter of its own the channel may share another channel's alias
        // (a model with only ParamA: vowel A keeps it and mouth open drives the same parameter)
        var owner = used[spec.alt[k]];
        if (spec.shareAlt && owner && map[owner]) {
          map[ch] = Object.assign({}, map[owner], { kind: spec.kind });
          via[ch] = 'shared:' + owner;
          return;
        }
      }
      missing.push(ch);
    });

    var exps = [];
    var fr = info.settings && info.settings.FileReferences;
    if (fr && fr.Expressions && fr.Expressions.length) {
      exps = fr.Expressions.map(function (e) { return { name: String(e.Name || ''), file: String(e.File || '') }; });
    }

    var p = {
      core: core, name: info.name || '', infoKey: infoKey(info), count: count,
      map: map, via: via, missing: missing, expressions: exps, calibrated: false, names: names, rig: null,
      has: function (ch) { return !!map[ch]; }
    };
    applyCalibration(p);
    if (cache) cache.set(core, p);
    lastProfile = p;
    return p;
  }

  function infoKey(info) {
    if (!info) return '';
    return (info.name || '') + '|' + (info.settings ? 1 : 0) + '|' + (info.displayInfo ? 1 : 0);
  }

  // ---- Measured calibration (optional window.NekoL2DAdapt) ----
  // When present, the calibrator nudges each parameter through Cubism Core on model
  // load and measures the real mesh displacement:
  //   - a standard parameter that exists but does nothing (e.g. ParamAngleX only feeding
  //     physics) is replaced by the stand-in that actually moves the model;
  //   - each channel gets a gain so the same motion looks equally large on every model
  //     (relative to a reference model at 1x).
  // Calibration results override these channels; without them (still measuring, or
  // unmeasurable) values are converted by range only.
  var CAL_STD = { headX: 'ParamAngleX', headY: 'ParamAngleY', headZ: 'ParamAngleZ',
                  bodyX: 'ParamBodyAngleX', bodyY: 'ParamBodyAngleY', bodyZ: 'ParamBodyAngleZ',
                  eyeBallX: 'ParamEyeBallX', eyeBallY: 'ParamEyeBallY',
                  browLY: 'ParamBrowLY', browRY: 'ParamBrowRY', browLForm: 'ParamBrowLForm',
                  browRForm: 'ParamBrowRForm', browLAngle: 'ParamBrowLAngle', browRAngle: 'ParamBrowRAngle',
                  mouthOpen: 'ParamMouthOpenY', mouthForm: 'ParamMouthForm' };
  function calibrator() {
    var g = (typeof self !== 'undefined') ? self : (typeof globalThis !== 'undefined' ? globalThis : null);
    return g && g.NekoL2DAdapt || null;
  }
  function calProfile(core) {
    var C = calibrator();
    if (!C || !core) return null;
    // NekoL2DAdapt caches per model (internalModel.coreModel); we only have core, so wrap it for profileOf
    try { var cp = C.profileOf({ internalModel: { coreModel: core } }); return cp && cp.ok ? cp : null; }
    catch (e) { return null; }
  }
  function applyCalibration(p) {
    var cp = calProfile(p.core);
    if (!cp) return false;
    Object.keys(CAL_STD).forEach(function (ch) {
      var cm = cp.map[CAL_STD[ch]];
      if (!cm) return;
      if (!cm.id) {                               // measured: this model cannot produce this channel
        if (p.map[ch]) { delete p.map[ch]; if (p.missing.indexOf(ch) < 0) p.missing.push(ch); p.via[ch] = 'dead'; }
        return;
      }
      var idx = exists(p.core, cm.id, p.count);
      var r = idx >= 0 ? rangeOf(p.core, idx) : null;
      if (!r) return;
      var m = { id: cm.id, idx: idx, lo: r.lo, hi: r.hi, def: r.def, kind: CHANNELS[ch].kind,
                calStd: CAL_STD[ch] };
      p.map[ch] = m;
      var mi = p.missing.indexOf(ch); if (mi >= 0) p.missing.splice(mi, 1);
      p.via[ch] = 'cal:' + (cm.why || 'std');
    });
    p.cal = cp;
    p.calibrated = true;
    return true;
  }

  // Normalized value -> model value
  function toRaw(m, v) {
    if (m.kind === 'uni') {
      v = clamp(v, 0, 1);
      // Unidirectional: expand from the default toward the farthest end (works for 0..1 / 0..30 / -1..0)
      var far = (m.hi - m.def) >= (m.def - m.lo) ? m.hi : m.lo;
      return m.def + (far - m.def) * v;
    }
    v = clamp(v, -1, 1);
    var c = biCenter(m);
    return v >= 0 ? c + (m.hi - c) * v : c + (c - m.lo) * v;
  }

  // Normalized delta -> model delta (for additive writes). Scaled by half-range; symmetric models behave as before.
  function toRawDelta(m, dv) {
    if (m.kind === 'uni') {
      var far = (m.hi - m.def) >= (m.def - m.lo) ? m.hi : m.lo;
      return (far - m.def) * dv;
    }
    var c = biCenter(m);
    return dv >= 0 ? (m.hi - c) * dv : (c - m.lo) * dv;
  }

  function toNorm(m, raw) {
    if (m.kind === 'uni') {
      var far = (m.hi - m.def) >= (m.def - m.lo) ? m.hi : m.lo;
      return far === m.def ? 0 : clamp((raw - m.def) / (far - m.def), 0, 1);
    }
    var c = biCenter(m);
    if (raw >= c) return m.hi === c ? 0 : clamp((raw - c) / (m.hi - c), 0, 1);
    return m.lo === c ? 0 : -clamp((c - raw) / (c - m.lo), 0, 1);
  }

  // Calibrated channels: convert the caller's normalized value back to reference-model
  // units before handing it to NekoL2DAdapt (its gains / mouth curve take reference units).
  var CAL_HALF = { ParamAngleX: 30, ParamAngleY: 30, ParamAngleZ: 30,
                   ParamBodyAngleX: 10, ParamBodyAngleY: 10, ParamBodyAngleZ: 10 };
  function calHalf(m) { return CAL_HALF[m.calStd] || 1; }
  function refreshCal(p) {
    // Calibration finishes asynchronously, after the profile is built; apply it late (a single lookup)
    if (!p.calibrated && calProfile(p.core)) applyCalibration(p);
  }

  /** Absolute write: v is normalized. Returns 1 = written, 0 = model lacks this channel. */
  function set(core, ch, v) {
    var p = profile(core);
    if (p) refreshCal(p);
    var m = p && p.map[ch];
    if (!m || !isFinite(v)) return 0;
    try {
      if (m.calStd && p.cal) {
        var r = calibrator().resolve(p.cal, m.calStd, v * calHalf(m));
        if (!r) return 0;
        core.setParameterValueById(r[0], r[1]);
        return 1;
      }
      core.setParameterValueById(m.id, toRaw(m, v));
      return 1;
    } catch (e) { return 0; }
  }

  /**
   * Normalized value -> [real parameter ID, value to write], without writing. Calibrated
   * channels use the measured gain (aligned to the reference model); others convert by
   * range. For engines that smooth / rate-limit before writing and need the target value.
   */
  function rawOf(core, ch, v) {
    var p = profile(core);
    if (p) refreshCal(p);
    var m = p && p.map[ch];
    if (!m || !isFinite(v)) return null;
    try {
      if (m.calStd && p.cal) {
        var r = calibrator().resolve(p.cal, m.calStd, clamp(v, -1, 1) * calHalf(m));
        return r ? [r[0], r[1]] : null;
      }
      return [m.id, toRaw(m, v)];
    } catch (e) { return null; }
  }

  /** Additive write: dv is a normalized delta added to the current value (clamped to range). */
  function add(core, ch, dv) {
    var p = profile(core);
    if (p) refreshCal(p);
    var m = p && p.map[ch];
    if (!m || !isFinite(dv) || !dv) return 0;
    try {
      var cur = num(core.getParameterValueById(m.id), m.def);
      var delta;
      if (m.calStd && p.cal) {
        var r = calibrator().resolveDelta(p.cal, m.calStd, dv * calHalf(m));
        if (!r) return 0;
        delta = r[1];
      } else {
        delta = toRawDelta(m, dv);
      }
      core.setParameterValueById(m.id, clamp(cur + delta, m.lo, m.hi));
      return 1;
    } catch (e) { return 0; }
  }

  /** Read: returns the normalized value, or NaN if the model lacks this channel. */
  function get(core, ch) {
    var p = profile(core);
    if (p) refreshCal(p);
    var m = p && p.map[ch];
    if (!m) return NaN;
    try { return toNorm(m, num(core.getParameterValueById(m.id), m.def)); } catch (e) { return NaN; }
  }

  /** Reset a channel to the model default (used after singing). */
  function reset(core, ch) {
    var p = profile(core);
    if (p) refreshCal(p);
    var m = p && p.map[ch];
    if (!m) return 0;
    try { core.setParameterValueById(m.id, m.def); return 1; } catch (e) { return 0; }
  }

  // ---- Reference-model units ----
  // Existing motion / expression values were tuned on a standard-range model (head ±30°,
  // body ±10°, eyeballs/brows/mouth form ±1, mouth open/cheek 0..1). These helpers convert
  // such values to normalized ones: standard-range models behave exactly as before, others
  // are scaled proportionally.
  var REF_HALF = { headX: 30, headY: 30, headZ: 30, bodyX: 10, bodyY: 10, bodyZ: 10 };

  function refHalf(ch) { return REF_HALF[ch] || 1; }

  /** Additive write; dv in reference-model units (degrees / raw parameter value). */
  function addRef(core, ch, dv) { return add(core, ch, dv / refHalf(ch)); }

  /** Absolute write; v in reference-model units. */
  function setRef(core, ch, v) { return set(core, ch, v / refHalf(ch)); }

  /**
   * Reference-unit delta -> { id, idx, lo, hi, d } (d = raw model delta), without writing.
   * Calibrated channels use the measured gain / stand-in parameter.
   * For additive motions that track how much they wrote on the previous frame.
   */
  function refDelta(core, ch, dvRef) {
    var p = profile(core);
    if (p) refreshCal(p);
    var m = p && p.map[ch];
    if (!m || !isFinite(dvRef)) return null;
    var d;
    try {
      if (m.calStd && p.cal) {
        var r = calibrator().resolveDelta(p.cal, m.calStd, dvRef / refHalf(ch) * calHalf(m));
        if (!r) return null;
        d = r[1];
      } else {
        d = toRawDelta(m, dvRef / refHalf(ch));
      }
    } catch (e) { return null; }
    return { id: m.id, idx: m.idx, lo: m.lo, hi: m.hi, d: d };
  }

  // ---- Attachments: ears / tail (detected from physics3.json) ----
  // Artists name physics groups and outputs very inconsistently (numbered duplicates,
  // per-side groups, groups mixing eye and ear outputs, ...), so decide by group name
  // plus each output's display name:
  //   - output name itself looks like an ear/tail -> keep;
  //   - output name is clearly another part (eye / heart / hair ...) -> drop;
  //   - output name is uninformative -> follow the group name.
  // Name false positives (ponytail, earrings, earphones, ear picks) are excluded at both
  // group and output level. Only physics outputs are used: physics recomputes them every
  // frame, so added offsets never accumulate across frames.
  var RIG_PARTS = {
    tail: { re: /尾|tail|しっぽ|尻尾|シッポ/i,
            not: /马尾|馬尾|ポニー|pony|发|髪|hair/i },
    ear:  { re: /耳|ear(?!ring|phone)|みみ|ミミ|mimi/i,
            not: /耳环|耳環|耳坠|耳墜|耳饰|耳飾|耳机|耳機|耳勺|イヤリング|イヤホン|ピアス|earring|earphone|headphone/i }
  };
  var OTHER_PART = /眼|目|eye|心|脸|臉|顔|嘴|口|mouth|发|髪|hair|眉|brow|手|hand|腕|arm|裙|skirt/i;
  // Group belongs to another object (dog ears on a ribbon, a toggle inside a heart): not her ears, whatever the output name says
  var OTHER_OBJECT = /蝴蝶结|蝴蝶結|リボン|ribbon|bow|玩偶|娃娃|人形|doll|爱心|愛心|ハート|heart|饰|飾|帽|hat/i;

  function sideOf(s) {
    if (!s) return '';
    // A trailing standalone l / r is the artist's mirror marker (a "left" name ending in " r" is the right one); it wins over side words
    if (/\s+r$/i.test(s)) return 'R';
    if (/\s+l$/i.test(s)) return 'L';
    if (/左|left/i.test(s)) return 'L';
    if (/右|right/i.test(s)) return 'R';
    if (/(^|[^A-Za-z])L\d*$|_L\d*$|\dL$|\s+l$/.test(s)) return 'L';
    if (/(^|[^A-Za-z])R\d*$|_R\d*$|\dR$|\s+r$/.test(s)) return 'R';
    return '';
  }

  /**
   * Pure parsing (does not touch coreModel; runs offline). names: { paramId: displayName }.
   * Returns { tail: [...], ear: [...], groups, inputs }, each output being:
   *   { id, part, seg (segment index on the chain), w (0.35..1, larger toward the tip), side ('L'|'R'|''), group }
   */
  function parseRig(physJson, names) {
    names = names || {};
    var out = { tail: [], ear: [], groups: { tail: [], ear: [] }, inputs: { tail: [], ear: [] } };
    if (!physJson || !physJson.PhysicsSettings) return out;
    var dict = {};
    ((physJson.Meta && physJson.Meta.PhysicsDictionary) || []).forEach(function (d) { dict[d.Id] = String(d.Name || ''); });
    var seen = {}, earGroupNo = 0, pairedNames = {};
    // One normalisation for indexing and lookup: "Cat Ears (2)" and "Cat Ears(2)" are the same pair name
    var pairKey = function (n) { return String(n || '').trim().replace(/\s*\((\d+)\)$/, '($1)'); };
    physJson.PhysicsSettings.forEach(function (s) { pairedNames[pairKey(dict[s.Id] || String(s.Id || ''))] = 1; });
    physJson.PhysicsSettings.forEach(function (s) {
      var gname = dict[s.Id] || String(s.Id || '');
      Object.keys(RIG_PARTS).forEach(function (part) {
        var P = RIG_PARTS[part];
        var groupHit = P.re.test(gname) && !P.not.test(gname);
        var picked = [];
        (s.Output || []).forEach(function (o, i) {
          var id = o.Destination && o.Destination.Id;
          if (!id || seen[id]) return;
          var n = names[id] || '';
          var ok;
          if (n && P.not.test(n)) ok = false;
          // An accessory group (ribbon, bow, hat...) is never a body part, even if it names one.
          else if (OTHER_OBJECT.test(gname)) ok = false;
          else if (n && P.re.test(n)) ok = true;
          else if (n && OTHER_PART.test(n)) ok = false;
          else ok = groupHit;
          if (!ok) return;
          picked.push({ id: id, part: part, seg: num(o.VertexIndex, i + 1),
                        side: sideOf(n) || sideOf(id) || sideOf(gname), group: gname });
        });
        if (!picked.length) return;
        var maxSeg = Math.max.apply(null, picked.map(function (x) { return x.seg; })) || 1;
        // When the side is unknown:
        //  - a sibling with the same stem has a side (name1 next to name1R) -> take the other side;
        //  - no output in the group has a side and groups come in pairs (name / name(2)) -> alternate R then L per group;
        //  - a single output (whole-ear rotation) -> leave empty = shared by both ears.
        var fallbackSide = '';
        if (part === 'ear') {
          var stem = function (x) { return (names[x.id] || x.id).replace(/\s*[LRlr]$|[LRlr](?=\d*$)/, ''); };
          picked.forEach(function (x) {
            if (x.side) return;
            var twin = picked.filter(function (y) { return y !== x && y.side && stem(y) === stem(x); })[0];
            if (twin) x.side = twin.side === 'L' ? 'R' : 'L';
          });
          // Alternate only for paired groups, i.e. when the twin really exists ("name" next to "name (2)")
          var key = pairKey(gname), base = key.replace(/\(\d+\)$/, '');
          var numbered = base !== key;
          var paired = numbered ? !!pairedNames[base] : !!pairedNames[base + '(2)'];
          if (paired && picked.every(function (x) { return !x.side; })) fallbackSide = numbered ? 'L' : 'R';
          earGroupNo++;
        }
        picked.forEach(function (x) {
          x.w = 0.35 + 0.65 * (x.seg / maxSeg);
          if (!x.side) x.side = fallbackSide;
          seen[x.id] = 1;
          out[part].push(x);
        });
        out.groups[part].push(gname);
        (s.Input || []).forEach(function (inp) {
          var sid = inp.Source && inp.Source.Id;
          if (sid && out.inputs[part].indexOf(sid) < 0) out.inputs[part].push(sid);
        });
      });
    });
    return out;
  }

  /** Called by the host / idle-life layer once physics3.json is loaded: parse attachments and fill in indices and ranges for this model. */
  function attachPhysics(core, physJson, displayInfo) {
    var p = profile(core);
    if (!p) return null;
    var names = p.names || {};
    var dp = displayInfo && displayInfo.Parameters;
    if (dp && dp.length) {
      names = {};
      for (var i = 0; i < dp.length; i++) if (dp[i] && dp[i].Id) names[dp[i].Id] = String(dp[i].Name || '').trim();
    }
    p.physics = physJson;   // kept so a later name update can re-classify the attachments
    var rig = parseRig(physJson, names);
    ['tail', 'ear'].forEach(function (part) {
      rig[part] = rig[part].filter(function (x) {
        var idx = exists(core, x.id, p.count);
        var r = idx >= 0 ? rangeOf(core, idx) : null;
        if (!r) return false;
        x.idx = idx; x.lo = r.lo; x.hi = r.hi; x.def = r.def; x.half = (r.hi - r.lo) / 2;
        return true;
      });
    });
    rig.has = { tail: rig.tail.length > 0, ear: rig.ear.length > 0 };
    p.rig = rig;
    return rig;
  }

  /** Attachments of the current model (null before attachPhysics; empty arrays if no ears/tail). */
  function rigOf(core) { var p = profile(core); return (p && p.rig) || null; }

  /** Emotion -> the model's own expression name (first match), or null. */
  function expressionFor(core, emotion) {
    var p = profile(core), re = EXPRESSION_HINTS[emotion];
    if (!p || !re) return null;
    // Host naming convention <emotion>_<name> (happy_xxx / sad_xxx) is the most reliable
    var prefix = new RegExp('^' + emotion + '[_-]', 'i');
    for (var j = 0; j < p.expressions.length; j++) {
      if (prefix.test(p.expressions[j].name)) return p.expressions[j].name;
    }
    for (var i = 0; i < p.expressions.length; i++) {
      var e = p.expressions[i];
      if (/^neutral[_-]/i.test(e.name)) continue;   // host's back-to-neutral expression, not an emotion
      if (re.test(e.name) || re.test(e.file)) return e.name;
    }
    return null;
  }

  /** Diagnostics: which parameter each channel maps to, how it was found, and which are missing. */
  function describe(core) {
    var p = profile(core);
    if (!p) return null;
    var out = { name: p.name, count: p.count, channels: {}, missing: p.missing.slice(),
                expressions: p.expressions.length };
    Object.keys(p.map).forEach(function (ch) {
      var m = p.map[ch];
      out.channels[ch] = m.id + '[' + m.lo + '..' + m.hi + ' d' + m.def + '](' + p.via[ch] + ')';
    });
    if (p.rig) {
      var side = function (s) { return p.rig.ear.filter(function (x) { return x.side === s; }).length; };
      out.rig = {
        tail: p.rig.tail.length + ' (' + p.rig.groups.tail.join('/') + ')',
        ear: p.rig.ear.length + ' L' + side('L') + ' R' + side('R') + ' (' + p.rig.groups.ear.join('/') + ')',
        tailInputs: p.rig.inputs.tail.join(','), earInputs: p.rig.inputs.ear.join(',')
      };
    }
    return out;
  }

  /** Called by the host once model3.json / cdi3.json are loaded, to complete the map using names. */
  function attachInfo(core, info) {
    // New names require rebuilding the channel map, but keep the parsed attachments
    // (ears/tail): the host gets cdi3 later than the idle-life layer, and a rebuild would drop the rig
    var old = cache && core ? cache.get(core) : null;
    if (cache && core) cache.delete(core);
    var p = profile(core, info);
    if (p && old && old.physics && !p.rig) {
      // Re-classify from the raw physics with the new names (same result whether the names
      // arrive before or after the physics file), instead of copying the old classification.
      attachPhysics(core, old.physics, info && info.displayInfo);
    }
    return p;
  }

  return {
    CHANNELS: CHANNELS,
    profile: profile, attachInfo: attachInfo,
    set: set, add: add, get: get, reset: reset, addRef: addRef, setRef: setRef, refHalf: refHalf,
    toRaw: toRaw, toRawDelta: toRawDelta, toNorm: toNorm, rawOf: rawOf,
    expressionFor: expressionFor, describe: describe,
    refDelta: refDelta, parseRig: parseRig, attachPhysics: attachPhysics, rigOf: rigOf,
    last: function () { return lastProfile; },
    calibrated: function (core) { var p = profile(core); if (p) refreshCal(p); return !!(p && p.calibrated); },
    REV: 'a3'
  };
});
