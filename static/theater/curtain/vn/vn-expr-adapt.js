/*!
 * vn-expr-adapt.js — cross-model adaptation of theater expressions
 *
 * Follows the approach of the singing stage runtime:
 *   1. Basic face parameters (eye open, eye smile, brows, mouth form, blush, eyeballs) are expressed as
 *      channels and mapped onto the current model by NekoParamAdapter: standard IDs first, then groups /
 *      display names; unresolved ones are skipped, never guessed by numbered ID (Param66 means different
 *      things on different models).
 *   2. "Big" expressions that parameters cannot produce (heart eyes, blush, crying, angry pout, star eyes...)
 *      use the model's own expression files:
 *        a. the host emotion mapping (emotionMapping.expressions: happy / sad / angry / surprised);
 *        b. a category prefix in the expression name (happy_xxx / sad_xxx..., common in VTS and N.E.K.O);
 *        c. whole-face expressions changing many parameters: scored by values (eye smile / mouth corners up /
 *           blush -> happy, mouth corners down / tears -> sad...);
 *        d. "hotkey" expressions touching only a few parameters: keywords in the expression name + parameter
 *           display names (including Japanese);
 *        e. none at all: synthesize a generic expression from standard parameters.
 *      Props, gestures and toggles (waving, finger hearts, holding a doll, hats, watermarks...) are never used.
 *   3. The theater's 23 emotions are first folded into happy / sad / angry / surprised with a strength,
 *      then layered onto the model.
 * Yui (yui-sister) has a hand-checked toggle table and keeps the original vn-motion path; this module
 * takes over only for other models.
 *
 * API: window.DemoVNExprAdapt = { ready(), active(), info(), fxFor(emotion), write(cm, emotion, w), describe() }
 */
(function () {
  'use strict';

  var FX_BLOCK = /^(ParamMouthOpenY|ParamMouthOpen|ParamA)$/;   // mouth opening belongs to lip sync; expression files must not take it
  var FX_CATS = ['happy', 'sad', 'angry', 'surprised'];
  var FX_KW = {
    happy: /心心眼|爱心眼|星星眼|笑|开心|喜|脸红|害羞|照れ|ハート|キラ|笑顔|happy|smile|joy|heart|blush|sparkl/i,
    sad: /泪|哭|难过|伤心|悲|雾|涙|泣|sad|cry|tear/i,
    angry: /生气|怒|嘟嘴|黑脸|脸黑|ぷく|angry|mad|pout|black.?face/i,
    surprised: /惊|慌|晕|眩晕|汗|驚|ぐるぐる|青ざめ|surprise|shock|dizzy|sweat|spiral|pale/i
  };
  var FX_SKIP = /开关|挥手|比心|抱|手势|手$|^手|伞|帽|水印|游戏机|道具|发情|胸|耳朵|尾|衣|裙|动物|武器|舌|item|prop|hand|hat|switch|tongue/i;
  var FX_SYNTH = {
    // Merged left/right IDs (ParamEyeSmile / ParamBrowY / ParamBrowAngle, used by some models) count too
    happy: [['ParamEyeLSmile', .8], ['ParamEyeRSmile', .8], ['ParamEyeSmile', .8], ['ParamMouthForm', .8], ['ParamCheek', .8], ['ParamBrowLY', .3], ['ParamBrowRY', .3], ['ParamBrowY', .3]],
    sad: [['ParamMouthForm', -.7], ['ParamBrowLForm', -.7], ['ParamBrowRForm', -.7], ['ParamBrowForm', -.7], ['ParamBrowLAngle', .5], ['ParamBrowRAngle', .5], ['ParamBrowAngle', .5]],
    angry: [['ParamBrowLAngle', -.8], ['ParamBrowRAngle', -.8], ['ParamBrowAngle', -.8], ['ParamBrowLY', -.4], ['ParamBrowRY', -.4], ['ParamBrowY', -.4], ['ParamMouthForm', -.5]],
    surprised: [['ParamBrowLY', .8], ['ParamBrowRY', .8], ['ParamBrowY', .8], ['ParamEyeLOpen', .2], ['ParamEyeROpen', .2]]
  };
  // Theater emotion -> expression category + strength (only for pronounced emotions; calm / thinking add nothing)
  var EMO_FX = {
    happy: { happy: .7 }, laugh: { happy: 1 }, sparkle: { happy: 1 }, shy: { happy: .8 }, tender: { happy: .45 },
    smug: { happy: .5 }, embarrassed: { surprised: .5, happy: .3 },
    sad: { sad: .8 }, tearful: { sad: 1 }, lonely: { sad: .5 }, pained: { sad: .6 },
    angry: { angry: 1 }, pout: { angry: .7 },
    surprised: { surprised: 1 }, flustered: { surprised: .8 }, afraid: { surprised: .7, sad: .3 }, dizzy: { surprised: .8 },
    awkward: { surprised: .4 }, speechless: { angry: .3 }
  };
  // "shy" prefers a happy expression with blush, "tearful" one with tears
  var PREFER = { happy: /脸红|照れ|blush|笑|smile/i, tender: /脸红|照れ|blush|笑|smile/i, sad: /泪目|涙目|雾|哭|泪/i, pout: /嘟|ぷく|pout/i,
                 shy: /脸红|照れ|blush|cheek|害羞/i, embarrassed: /脸红|汗|照れ|blush|sweat/i, tearful: /泪|哭|涙|tear|cry/i,
                 sparkle: /星星|キラ|sparkl|heart|心心/i, laugh: /笑|smile/i, angry: /生气|怒|angry|皱眉/i,
                 dizzy: /晕|ぐるぐる|dizzy|spiral/i, flustered: /汗|慌|sweat/i };

  var lib = { model: null, url: null, cats: {}, loading: null, diag: {} };

  function mgr() { return window.live2dManager; }
  function model() { var g = mgr(); return g && g.currentModel; }
  function core(m) { m = m || model(); return m && m.internalModel && m.internalModel.coreModel; }
  function settings(m) { return m && m.internalModel && m.internalModel.settings; }
  function modelUrl(m) { var st = settings(m); return st && st.url ? String(st.url) : ''; }
  /** Yui (yui-sister) has a hand-checked toggle table handled by vn-motion; other models are adapted here */
  function isYui(m) { return /yui-sister/i.test(modelUrl(m || model())); }

  var fxDelta = function (p) { return p.b === 'Multiply' ? p.v - 1 : p.b === 'Overwrite' ? 1 : p.v; };

  function fetchJson(url) {
    return fetch(url, { cache: 'force-cache' }).then(function (r) { return r.ok ? r.json() : null; }).catch(function () { return null; });
  }
  function paramsOf(j) {
    return ((j && j.Parameters) || []).filter(function (x) { return x && x.Id && !FX_BLOCK.test(x.Id); })
      .map(function (x) { return { id: x.Id, v: Number(x.Value) || 0, b: x.Blend || 'Add' }; });
  }

  /** Read all of the model's expression files and classify them into happy / sad / angry / surprised (same steps as the stage) */
  function build(m) {
    var st = settings(m);
    if (!st || !st.url) return Promise.resolve({ cats: {}, diag: { reason: 'no_settings' } });
    var base = new URL(st.url, location.href);
    var json = st.json || {};
    var files = ((json.FileReferences && json.FileReferences.Expressions) || []).map(function (e) {
      return { name: String(e.Name || e.name || ''), file: String(e.File || e.file || '') };
    }).filter(function (e) { return e.file; });
    var cats = {}, diag = { files: files.length, via: {} }, seen = {};
    function push(cat, f, ps, via) {
      var k = cat + '|' + f.file;
      if (seen[k]) return;
      seen[k] = 1;
      (cats[cat] = cats[cat] || []).push({ file: f.file, name: f.name, ps: ps, via: via });
      diag.via[f.name || f.file] = cat + ':' + via;
    }
    var names = {};
    var disp = json.FileReferences && json.FileReferences.DisplayInfo;
    var pNames = disp ? fetchJson(new URL(disp, base).href).then(function (j) {
      ((j && j.Parameters) || []).forEach(function (p) { names[p.Id] = String(p.Name || ''); });
    }) : Promise.resolve();
    var map = (mgr() && mgr().emotionMapping && mgr().emotionMapping.expressions) || {};
    return pNames.then(function () {
      return Promise.all(files.map(function (f) {
        return fetchJson(new URL(f.file, base).href).then(function (j) { f.ps = paramsOf(j); });
      }));
    }).then(function () {
      files.forEach(function (f) {
        var nz = (f.ps || []).filter(function (p) { return Math.abs(fxDelta(p)) > 1e-3; });
        if (!nz.length) return;
        var nzNames = nz.map(function (p) { return names[p.id] || ''; }).join(' ');
        if (FX_SKIP.test(f.name + ' ' + f.file + ' ' + nzNames)) return;
        f.text = f.name + ' ' + f.file + ' ' + nzNames;
        // a. host emotion mapping
        for (var ci = 0; ci < FX_CATS.length; ci++) {
          var lst = map[FX_CATS[ci]];
          if (Array.isArray(lst) && lst.some(function (x) { return String(x) === f.file || String(x).split('/').pop() === f.file.split('/').pop(); })) {
            push(FX_CATS[ci], f, nz, 'map'); return;
          }
        }
        // b. category prefix in the name
        var pre = /^(happy|sad|angry|surprised)[_\-\s]/i.exec(f.name);
        if (pre) { push(pre[1].toLowerCase(), f, nz, 'prefix'); return; }
        // c. whole-face, many parameters: score by values
        if (nz.length >= 4) {
          var val = function (re) { var t = 0; nz.forEach(function (p) { if (re.test((names[p.id] || '') + ' ' + p.id)) t += fxDelta(p); }); return t; };
          var sc = {
            happy: val(/smile|笑/i) + val(/corner upward|mouthup|嘴角.*上|MouthForm/i) + val(/blush|cheek|脸红|照れ/i) * .5,
            sad: -Math.min(0, val(/MouthForm/i)) + val(/corner downward|mouthdown|嘴角.*下/i) + val(/tear|泪|涙/i),
            angry: val(/pout|angry|嘟/i) - Math.min(0, val(/brow.*angle|眉.*角/i)) * .5,
            surprised: -Math.min(0, val(/shrink|eyeballform|瞳孔/i)) + Math.max(0, val(/EyeLOpen|EyeROpen|睁/i)) * .5
          };
          var best = FX_CATS.slice().sort(function (x, y) { return sc[y] - sc[x]; })[0];
          if (sc[best] > .4) { push(best, f, nz, 'score'); return; }
        }
        // d. keywords
        for (var k = 0; k < FX_CATS.length; k++) if (FX_KW[FX_CATS[k]].test(f.text)) { push(FX_CATS[k], f, nz, 'keyword'); return; }
      });
      // d2. No expression file, but the model has effect-toggle parameters recognizable by name (blush / crying /
      //     star eyes / heart eyes / pout / frown / dark face): treat each as a single-parameter expression,
      //     written at the parameter's own maximum
      var c = core(m);
      // Effect parameters on any model are recognized by name meaning (Chinese / Japanese / English, numbered
      // suffixes allowed), excluding physics, sway, left/right components and toggle combos that are not the expression itself
      var SW = [
        ['happy', /(心心眼|爱心眼|ハート目?|heart.?eyes?)/i, 'heart'], ['happy', /^(脸红|臉紅|照れ|赤面|blush|红晕|害羞)/i, 'blush'],
        ['happy', /(星星眼|キラキラ目?|star.?eye|sparkle)/i, 'star'],
        ['sad', /^(哭哭|哭|流泪|泪|眼泪|涙|泣き|tears?|cry)/i, 'tears'], ['sad', /(雾气|泪目|涙目|水汪汪|tearful|teary)/i, 'tearful'],
        ['angry', /(嘟嘴|ぷくー?|^pout|鼓嘴|气鼓鼓|cheek.?puff)/i, 'pout'], ['angry', /^(皱眉|生气|怒|怒り|青筋|angry|anger)/i, 'frown'],
        ['angry', /(脸黑|黒顔|黑脸|阴影脸|dark.?face|shadow.?face|^black$)/i, 'dark'],
        ['surprised', /^(汗|冷汗|慌张|焦り|眩晕|ぐるぐる|sweat|panic|dizzy|惊讶|驚き|shock)/i, 'sweat']
      ];
      var SW_SKIP = /物理|摇|揺|晃|飘|phys|sway|swing|puker|touch|drag|empty|limit|[_\s]?[xyz]\d*$|^[lr]$|[左右]\d|位置|角度|开关组|淡入|变色|颜色/i;
      // Models without cdi3 display names often use English parameter IDs (HeartEyes / Black / Tear...):
      // split the ID into words and use that as the name (pure numbers like Param123 do not count);
      // matches still go through the core checks below
      try {
        var rawM = c && (c._model || (c.getModel && c.getModel()));
        var allIds = rawM && rawM.parameters ? Array.prototype.slice.call(rawM.parameters.ids) : [];
        allIds.forEach(function (id) {
          if (names[id] || /^Param\d*$/.test(id) || /^Param(Angle|Body|Eye|Brow|Mouth|Breath|Hair|Cheek)/.test(id)) return;
          names[id] = id.replace(/^Param/, '').replace(/([a-z])([A-Z])/g, '$1 $2').replace(/[_\-]+/g, ' ').trim();
        });
      } catch (e) { /* ignore */ }
      Object.keys(names).forEach(function (id) {
        var nm = String(names[id] || '').replace(/\s+/g, '');
        if (!nm || SW_SKIP.test(nm)) return;
        SW.forEach(function (sw) {
          if (!sw[1].test(nm)) return;
          var idx = -1, hi = 1, def = 0;
          try { idx = c.getParameterIndex(id); hi = c.getParameterMaximumValue(idx); def = c.getParameterDefaultValue(idx); } catch (e) { return; }
          if (idx < 0 || hi === def) return;
          // Skip if an expression file already covers this category; one category may hold several toggles (happy: blush + heart eyes + star eyes)
          if (cats[sw[0]] && cats[sw[0]].some(function (x) { return x.via !== 'switch'; })) return;
          push(sw[0], { name: nm, file: 'param:' + id, text: nm }, [{ id: id, v: hi - def, b: 'Add' }], 'switch');
          cats[sw[0]][cats[sw[0]].length - 1].text = nm;
        });
      });
      // e. synthesize
      FX_CATS.forEach(function (cat) {
        if (cats[cat]) return;
        var ps = FX_SYNTH[cat].filter(function (p) { try { return c.getParameterIndex(p[0]) >= 0; } catch (e) { return false; } })
          .map(function (p) { return { id: p[0], v: p[1], b: 'Add' }; });
        if (ps.length >= 2) { cats[cat] = [{ file: 'synth:' + cat, name: '合成', ps: ps, via: 'synth', text: '' }]; diag.via['合成:' + cat] = cat + ':synth'; }
      });
      return { cats: cats, diag: diag };
    });
  }

  // ================================================================ Bindings: auto-generate -> verify by rendering -> save -> reuse
  /*
   * The first time a model appears: classify automatically with the rules above, then actually evaluate it:
   * a neutral face versus each candidate applied at full strength. Candidates that change almost nothing
   * (parameter exists but drives no layer, is overridden by physics, or is suppressed by another toggle) are
   * dropped in favor of the next; if a category ends up empty it is synthesized from standard parameters.
   * Results are stored server-side per model URL (the theater's stage data dir) and reused
   * next time without re-classifying; bindings edited by the user (auto=false) always win.
   */
  var BIND_API = '/api/theater-numeric/stage/expr-binding';
  // Through the theater's shared transport (CSRF headers on POST, parsed JSON with _status).
  function bindRequest(key, body) {
    var T = window.nekoTheaterTransport;
    if (!T || typeof T.requestJson !== 'function') return Promise.reject(new Error('theater transport unavailable'));
    var opts = body === undefined ? { method: 'GET' } : { method: 'POST', body: body };
    return Promise.resolve(T.requestJson(BIND_API + '/' + key, opts)).then(function (b) {
      return b && !(b._status >= 400) ? b : null;
    });
  }
  function hashKey(u) {
    var h = 5381, h2 = 52711;
    for (var i = 0; i < u.length; i++) { var c = u.charCodeAt(i); h = ((h * 33) ^ c) >>> 0; h2 = ((h2 * 31) + c) >>> 0; }
    return 'mb-' + (h.toString(36) + h2.toString(36)).slice(0, 14);
  }
  function bindKey(m) { return hashKey(decodeURIComponent(modelUrl(m)).replace(/^https?:\/\/[^/]+/, '')); }
  function modelName(m) { var u = decodeURIComponent(modelUrl(m)); return (u.split('/').pop() || '').replace(/\.model3\.json$/, ''); }

  /** Binding (stored format) -> runtime expression items */
  function fromBinding(bind, cats) {
    var out = {};
    Object.keys(bind || {}).forEach(function (cat) {
      (bind[cat] || []).forEach(function (b) {
        var hit = null;
        (cats[cat] || []).concat(Object.keys(cats).reduce(function (a, c) { return a.concat(cats[c]); }, [])).forEach(function (x) {
          if (!hit && ((b.file && x.file === b.file) || (b.id && x.file === 'param:' + b.id))) hit = x;
        });
        if (!hit && b.src === 'param' && b.id) {
          // Manually bound parameter (not found by the auto rules): push from its default to the farthest end of its own range
          var v = 1;
          try { var c0 = core(), ix = c0.getParameterIndex(b.id); if (ix >= 0) { var lo = c0.getParameterMinimumValue(ix), hi = c0.getParameterMaximumValue(ix), df = c0.getParameterDefaultValue(ix); v = (hi - df) >= (df - lo) ? hi - df : lo - df; } } catch (e) { /* ignore */ }
          hit = { file: 'param:' + b.id, name: b.name, ps: [{ id: b.id, v: v, b: 'Add' }], via: 'bound', text: b.name };
        }
        if (!hit && b.src === 'synth' && /^synth:/.test(b.file || '')) {
          // Saved synthesized expression: this load's classification may not have produced it (it found the
          // file that verification rejected), so rebuild it from the standard parameters this model really has
          var scat = b.file.slice(6), c1 = core(), cnt = 0;
          try { cnt = c1.getParameterCount(); } catch (e) { cnt = 0; }
          var sps = (FX_SYNTH[scat] || []).filter(function (p) {
            // Cubism may hand out a virtual index (>= count) for an unknown ID
            try { var ix = c1.getParameterIndex(p[0]); return ix >= 0 && (!(cnt > 0) || ix < cnt); } catch (e) { return false; }
          }).map(function (p) { return { id: p[0], v: p[1], b: 'Add' }; });
          if (sps.length >= 2) hit = { file: b.file, name: b.name || '合成', ps: sps, via: 'synth', text: '' };
        }
        if (hit) (out[cat] = out[cat] || []).push(Object.assign({}, hit, { kmul: b.k === undefined ? 1 : b.k }));
      });
    });
    return out;
  }
  function toBinding(cats) {
    var out = {};
    Object.keys(cats).forEach(function (cat) {
      out[cat] = cats[cat].map(function (x) {
        var src = /^synth:/.test(x.file) ? 'synth' : (/^param:/.test(x.file) ? 'param' : 'expr');
        var b = { src: src, name: x.name || '', via: x.via, k: x.kmul === undefined ? 1 : x.kmul };
        if (src === 'param') b.id = x.file.slice(6); else b.file = x.file;
        return b;
      });
    });
    return out;
  }

  /**
   * Verification: compute one frame directly on the Cubism core. Apply each candidate fully, run
   * model.update(), and measure how much all drawables' vertex positions and opacities moved relative
   * to the neutral face (no screenshots needed; works regardless of whether or how large the model is on
   * screen). Candidates with ~0 change (parameter drives no layer / is suppressed by another toggle) are
   * invisible on screen and get dropped.
   */
  function verify(m, cats) {
    var c = core(m);
    var raw = c && (c._model || (c.getModel && c.getModel()));
    if (!raw || !raw.drawables || typeof raw.update !== 'function' || !raw.parameters) return Promise.resolve(null);
    var P = raw.parameters, D = raw.drawables;
    var saved = Array.prototype.slice.call(P.values);
    var idIndex = {};
    for (var i = 0; i < P.count; i++) idIndex[P.ids[i]] = i;
    function snap() {
      raw.update();
      var op = Array.prototype.slice.call(D.opacities);
      var vx = [];
      for (var d = 0; d < D.count; d++) {
        var vp = D.vertexPositions[d];
        // Sample ~6 vertices per drawable as a fingerprint; enough to tell whether it moved
        var n = vp.length, st = Math.max(2, Math.floor(n / 12) * 2);
        for (var k = 0; k < n; k += st) vx.push(vp[k], vp[k + 1]);
      }
      return { op: op, vx: vx };
    }
    function reset() { for (var j = 0; j < P.count; j++) P.values[j] = P.defaultValues[j]; }
    function apply(ps) {
      ps.forEach(function (p) {
        var j = idIndex[p.id];
        if (j === undefined) return;
        var cur = P.values[j];
        var v = p.b === 'Multiply' ? cur * p.v : p.b === 'Overwrite' ? p.v : cur + p.v;
        P.values[j] = Math.max(P.minimumValues[j], Math.min(P.maximumValues[j], v));
      });
    }
    function diff(a, b) {
      var t = 0;
      for (var i = 0; i < a.op.length; i++) t += Math.abs(a.op[i] - b.op[i]);
      var vt = 0;
      for (var k = 0; k < a.vx.length; k++) vt += Math.abs(a.vx[k] - b.vx[k]);
      // Opacity change (layer toggles like swapped eyes / blush / tears) + deformation (brows, mouth corners)
      return t / Math.max(1, a.op.length) * 20 + vt / Math.max(1, a.vx.length) * 50;
    }
    var report = {};
    try {
      reset();
      var base = snap();
      Object.keys(cats).forEach(function (cat) {
        cats[cat].forEach(function (x) {
          reset();
          apply(x.ps);
          x.score = diff(base, snap());
          report[cat + ':' + (x.name || x.file)] = Math.round(x.score * 10000) / 10000;
        });
      });
    } catch (e) {
      report = null;
    } finally {
      for (var r = 0; r < P.count; r++) P.values[r] = saved[r];
      try { raw.update(); } catch (e2) { /* ignore */ }
    }
    if (!report) return Promise.resolve(null);
    var rejected = {};
    Object.keys(cats).forEach(function (cat) {
      var keep = cats[cat].filter(function (x) { if (!(x.score > 0.002)) rejected[x.file] = 1; return x.score > 0.002; });
      keep.sort(function (a, b) { return b.score - a.score; });
      if (keep.length) cats[cat] = keep; else delete cats[cat];
    });
    FX_CATS.forEach(function (cat) {   // category empty after verification -> synthesize it
      if (cats[cat] || rejected['synth:' + cat]) return;   // never re-add the synth candidate verification just dropped
      var ps = FX_SYNTH[cat].filter(function (p) { return idIndex[p[0]] !== undefined; }).map(function (p) { return { id: p[0], v: p[1], b: 'Add' }; });
      if (ps.length < 2) return;
      // A new fallback candidate goes through the same check and threshold; with none visible the category stays empty
      var x = { file: 'synth:' + cat, name: '合成', ps: ps, via: 'synth', text: '' };
      try { reset(); apply(ps); x.score = diff(base, snap()); } catch (e) { x.score = 0; }
      finally {
        for (var r2 = 0; r2 < P.count; r2++) P.values[r2] = saved[r2];
        try { raw.update(); } catch (e3) { /* ignore */ }
      }
      report[cat + ':合成'] = Math.round(x.score * 10000) / 10000;
      if (x.score > 0.002) cats[cat] = [x];
    });
    return Promise.resolve(report);
  }

  function ensure() {
    var m = model();
    if (!m) return Promise.resolve(false);
    if (lib.model === m) return Promise.resolve(true);
    if (lib.loading && lib.loading.m === m) return lib.loading.p;
    var key = bindKey(m), saved = null;
    var p = bindRequest(key).catch(function () { return null; })
      .then(function (b) { saved = b && b.ok ? b : null; return build(m); })
      .then(function (r) {
        if (model() !== m) return null;
        // Existing binding: use it as-is (manually edited, or a verified auto binding)
        if (saved && saved.bind && Object.keys(saved.bind).length) {
          var cats = fromBinding(saved.bind, r.cats);
          if (Object.keys(cats).length) return { cats: cats, diag: Object.assign({}, r.diag, { bound: saved.auto === false ? 'manual' : 'saved', verify: saved.verify }) };
        }
        // First time seeing this model: auto-classify -> verify -> save
        return verify(m, r.cats).then(function (rep) {
          r.diag.bound = 'auto';
          r.diag.verify = rep;
          bindRequest(key, { model: decodeURIComponent(modelUrl(m)), name: modelName(m), bind: toBinding(r.cats), verify: rep || {}, auto: true })
            .catch(function () { /* service not running: use for this page session only */ });
          return r;
        });
      })
      .then(function (r) {
        if (!r || model() !== m) return false;
      lib = { model: m, url: modelUrl(m), key: key, cats: r.cats, diag: r.diag, loading: null };
      // Let the adapter complete its channel map from the model's display names (Chinese / Japanese names in cdi3)
      try {
        var A = window.NekoParamAdapter, st = settings(m);
        if (A && A.attachInfo && st && st.json) {
          var info = { settings: st.json, name: modelName(m) };
          A.attachInfo(core(m), info);   // groups (EyeBlink / LipSync) and expression files
          var cdi = st.json.FileReferences && st.json.FileReferences.DisplayInfo;
          if (cdi && st.url) {
            fetchJson(new URL(cdi, new URL(st.url, location.href)).href).then(function (d) {
              if (d && model() === m) A.attachInfo(core(m), { settings: st.json, name: info.name, displayInfo: d });
            });
          }
        }
      } catch (e) { /* ignore */ }
      try { window.dispatchEvent(new CustomEvent('demovnexpr:ready', { detail: describe() })); } catch (e) { /* ignore */ }
      return true;
    }).catch(function () { lib.loading = null; return false; });
    lib.loading = { m: m, p: p };
    return p;
  }

  /** Manually rebind category cat to items ([{src:'expr',file}|{src:'param',id}], k); saved as auto=false so auto never overwrites it */
  function setBinding(cat, items) {
    var m = model();
    if (!m || lib.model !== m) return Promise.resolve(false);
    var b = toBinding(lib.cats);
    b[cat] = items;
    return bindRequest(lib.key, { model: decodeURIComponent(modelUrl(m)), name: modelName(m), bind: b, auto: false })
      .then(reloadIfSaved, function () { return false; });
  }
  /** Re-run auto binding (discard manual edits, re-classify + verify) */
  function rebind() {
    var m = model();
    if (!m) return Promise.resolve(false);
    var key = bindKey(m);
    return build(m).then(function (r) { return verify(m, r.cats).then(function (rep) {
      return bindRequest(key, { model: decodeURIComponent(modelUrl(m)), name: modelName(m), bind: toBinding(r.cats), verify: rep || {}, auto: true, force: true });
    }); }).then(reloadIfSaved, function () { return false; });
  }
  /** Reload the bindings only after the server stored them; on failure keep the current ones and report false */
  function reloadIfSaved(res) {
    if (!res || !res.ok) return false;
    lib.model = null;
    return ensure();
  }
  /** All candidate expressions for this model (for the manual binding panel) */
  function candidates() {
    var m = model();
    if (!m) return Promise.resolve([]);
    return build(m).then(function (r) {
      var out = [];
      Object.keys(r.cats).forEach(function (c) { r.cats[c].forEach(function (x) { out.push({ cat: c, name: x.name, file: x.file, via: x.via }); }); });
      return out;
    });
  }

  /** Emotion -> [{ex, k}]: which expressions to layer on this model and at what strength */
  function fxFor(emotion) {
    var want = EMO_FX[emotion];
    if (!want || lib.model !== model()) return [];
    var out = [];
    Object.keys(want).forEach(function (cat) {
      var list = lib.cats[cat];
      if (!list || !list.length) return;
      var pref = PREFER[emotion], pick = null;
      if (pref) list.forEach(function (x) { if (!pick && pref.test(x.text || x.name || '')) pick = x; });
      var ex = pick || list[0];
      out.push({ ex: ex, k: want[cat] * (ex.kmul === undefined ? 1 : ex.kmul) });
    });
    return out;
  }

  /** Per-frame layering: w is the expression layer weight (0..1, faded on switch); Add adds v*k, Multiply lerps 1->v, Overwrite lerps to v */
  function write(cm, items, w) {
    if (!cm || !items || !items.length || !(w > 0.001)) return;
    items.forEach(function (it) {
      var k = Math.max(0, Math.min(1, it.k * w));
      it.ex.ps.forEach(function (p) {
        try {
          if (cm.getParameterIndex && cm.getParameterIndex(p.id) < 0) return;
          var cur = Number(cm.getParameterValueById(p.id)) || 0;
          var v = p.b === 'Multiply' ? cur * (1 + (p.v - 1) * k) : p.b === 'Overwrite' ? cur + (p.v - cur) * k : cur + p.v * k;
          cm.setParameterValueById(p.id, v);
        } catch (e) { /* ignore */ }
      });
    });
  }

  function describe() {
    var out = { model: lib.url, yui: isYui(lib.model), cats: {} };
    Object.keys(lib.cats).forEach(function (c) { out.cats[c] = lib.cats[c].map(function (x) { return (x.name || x.file) + '(' + x.via + ')'; }); });
    out.files = lib.diag && lib.diag.files;
    out.key = lib.key;
    out.bound = lib.diag && lib.diag.bound;
    out.verify = lib.diag && lib.diag.verify;
    try { var A = window.NekoParamAdapter; if (A && core()) out.channels = A.describe(core()); } catch (e) { /* ignore */ }
    return out;
  }

  // Re-classify whenever the model changes
  // Only while a theater show runs (the curtain is active): no binding requests outside a show.
  function showRunning() {
    var c = window.nekoGalCurtain;
    return !!(c && typeof c.state === 'function' && c.state().active);
  }
  (function watch() {
    var m = model();
    if (m && showRunning() && lib.model !== m && !(lib.loading && lib.loading.m === m)) ensure();
    setTimeout(watch, 800);
  })();

  window.DemoVNExprAdapt = {
    ready: ensure,
    active: function () { var m = model(); return !!(m && !isYui(m)); },
    isYui: isYui,
    fxFor: fxFor,
    write: write,
    describe: describe,
    setBinding: setBinding,
    rebind: rebind,
    candidates: candidates,
    EMO_FX: EMO_FX
  };
})();
