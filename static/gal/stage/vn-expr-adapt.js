/*!
 * vn-expr-adapt.js — 小剧场表情的跨模型适配（M33）
 *
 * 照「为她而唱」舞台（music_synth/static/stage/stage-runtime.js 第 28 / 68 / 69 轮）的做法：
 *   ① 脸部基础参数（睁眼、笑眼、眉毛、嘴形、脸红、眼球）只说「通道」，经 NekoParamAdapter 落到当前模型上
 *      ——标准 ID 优先，缺了按分组 / 显示名认，认不出就跳过，绝不按编号猜（Param66 在别的模型上是别的东西）。
 *   ② 「大表情」（心心眼、脸红、哭、生气嘟嘴、星星眼……这些参数做不出来的）用模型自己的表情文件：
 *        a. 主程序的情绪映射（emotionMapping.expressions：happy / sad / angry / surprised）；
 *        b. 表情名带分类前缀（happy_xxx / sad_xxx…，VTS 和 N.E.K.O 常见写法）；
 *        c. 整张脸多条参数一起改的：按值打分（笑眼 / 嘴角上扬 / 脸红 → 开心，嘴角下垂 / 眼泪 → 难过…）；
 *        d. 少数几条参数的「按键」表情：按表情名 + 参数显示名的关键词（含日文）；
 *        e. 一个都没有：用标准参数合成一个通用大表情。
 *      道具、手势、开关类（挥手、比心、抱娃娃、帽子、水印…）一律不用。
 *   ③ 小剧场的 23 种情绪先归到 开心 / 难过 / 生气 / 惊讶 四类并给强度，再叠加到模型上。
 * Yui（yui-sister）有手工核对过的开关表，仍走 vn-motion 原来的路径；换成其他模型时才由这里接管。
 *
 * 对外：window.DemoVNExprAdapt = { ready(), active(), info(), fxFor(emotion), write(cm, emotion, w), describe() }
 */
(function () {
  'use strict';

  var FX_BLOCK = /^(ParamMouthOpenY|ParamMouthOpen|ParamA)$/;   // 张嘴归口型，不让表情文件抢
  var FX_CATS = ['happy', 'sad', 'angry', 'surprised'];
  var FX_KW = {
    happy: /心心眼|爱心眼|星星眼|笑|开心|喜|脸红|害羞|照れ|ハート|キラ|笑顔|happy|smile|joy|heart|blush|sparkl/i,
    sad: /泪|哭|难过|伤心|悲|雾|涙|泣|sad|cry|tear/i,
    angry: /生气|怒|嘟嘴|黑脸|脸黑|ぷく|angry|mad|pout|black.?face/i,
    surprised: /惊|慌|晕|眩晕|汗|驚|ぐるぐる|青ざめ|surprise|shock|dizzy|sweat|spiral|pale/i
  };
  var FX_SKIP = /开关|挥手|比心|抱|手势|手$|^手|伞|帽|水印|游戏机|道具|发情|胸|耳朵|尾|衣|裙|动物|武器|舌|item|prop|hand|hat|switch|tongue/i;
  var FX_SYNTH = {
    // M34：左右合并的写法（ParamEyeSmile / ParamBrowY / ParamBrowAngle，碧蓝航线这类）也算
    happy: [['ParamEyeLSmile', .8], ['ParamEyeRSmile', .8], ['ParamEyeSmile', .8], ['ParamMouthForm', .8], ['ParamCheek', .8], ['ParamBrowLY', .3], ['ParamBrowRY', .3], ['ParamBrowY', .3]],
    sad: [['ParamMouthForm', -.7], ['ParamBrowLForm', -.7], ['ParamBrowRForm', -.7], ['ParamBrowForm', -.7], ['ParamBrowLAngle', .5], ['ParamBrowRAngle', .5], ['ParamBrowAngle', .5]],
    angry: [['ParamBrowLAngle', -.8], ['ParamBrowRAngle', -.8], ['ParamBrowAngle', -.8], ['ParamBrowLY', -.4], ['ParamBrowRY', -.4], ['ParamBrowY', -.4], ['ParamMouthForm', -.5]],
    surprised: [['ParamBrowLY', .8], ['ParamBrowRY', .8], ['ParamBrowY', .8], ['ParamEyeLOpen', .2], ['ParamEyeROpen', .2]]
  };
  // 小剧场情绪 → 大表情类别 + 强度（只有情绪明显时才叠，平静 / 思考不叠）
  var EMO_FX = {
    happy: { happy: .7 }, laugh: { happy: 1 }, sparkle: { happy: 1 }, shy: { happy: .8 }, tender: { happy: .45 },
    smug: { happy: .5 }, embarrassed: { surprised: .5, happy: .3 },
    sad: { sad: .8 }, tearful: { sad: 1 }, lonely: { sad: .5 }, pained: { sad: .6 },
    angry: { angry: 1 }, pout: { angry: .7 },
    surprised: { surprised: 1 }, flustered: { surprised: .8 }, afraid: { surprised: .7, sad: .3 }, dizzy: { surprised: .8 },
    awkward: { surprised: .4 }, speechless: { angry: .3 }
  };
  // 「害羞」优先挑带脸红的那张开心表情，「含泪」优先挑带眼泪的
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
  /** Yui（yui-sister）有手工核对过的开关表，vn-motion 自己处理；其他模型由这里适配 */
  function isYui(m) { return /yui-sister/i.test(modelUrl(m || model())); }

  var fxDelta = function (p) { return p.b === 'Multiply' ? p.v - 1 : p.b === 'Overwrite' ? 1 : p.v; };

  function fetchJson(url) {
    return fetch(url, { cache: 'force-cache' }).then(function (r) { return r.ok ? r.json() : null; }).catch(function () { return null; });
  }
  function paramsOf(j) {
    return ((j && j.Parameters) || []).filter(function (x) { return x && x.Id && !FX_BLOCK.test(x.Id); })
      .map(function (x) { return { id: x.Id, v: Number(x.Value) || 0, b: x.Blend || 'Add' }; });
  }

  /** 读模型的全部表情文件，归类到 happy / sad / angry / surprised（步骤同舞台） */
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
        // a. 主程序情绪映射
        for (var ci = 0; ci < FX_CATS.length; ci++) {
          var lst = map[FX_CATS[ci]];
          if (Array.isArray(lst) && lst.some(function (x) { return String(x) === f.file || String(x).split('/').pop() === f.file.split('/').pop(); })) {
            push(FX_CATS[ci], f, nz, 'map'); return;
          }
        }
        // b. 名字带分类前缀
        var pre = /^(happy|sad|angry|surprised)[_\-\s]/i.exec(f.name);
        if (pre) { push(pre[1].toLowerCase(), f, nz, 'prefix'); return; }
        // c. 整张脸多参数：按值打分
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
        // d. 关键词
        for (var k = 0; k < FX_CATS.length; k++) if (FX_KW[FX_CATS[k]].test(f.text)) { push(FX_CATS[k], f, nz, 'keyword'); return; }
      });
      // d2. 没有表情文件、但模型里有按名字就能认出来的「效果开关」参数（小侦探：脸红 / 哭哭 / 星星眼 / 心心眼 / 嘟嘴 / 皱眉 / 脸黑）
      //     ——直接把这个参数当成一张单参数表情；开关类参数按它自己的最大值写
      var c = core(m);
      // M34：任何模型的效果参数都按「名字含义」认（中文 / 日文 / 英文 / 带编号后缀都行），
      //       排除物理、摇晃、左右分量、开关组合这类不是「表情本身」的参数
      var SW = [
        ['happy', /(心心眼|爱心眼|ハート目?|heart.?eyes?)/i, 'heart'], ['happy', /^(脸红|臉紅|照れ|赤面|blush|红晕|害羞)/i, 'blush'],
        ['happy', /(星星眼|キラキラ目?|star.?eye|sparkle)/i, 'star'],
        ['sad', /^(哭哭|哭|流泪|泪|眼泪|涙|泣き|tears?|cry)/i, 'tears'], ['sad', /(雾气|泪目|涙目|水汪汪|tearful|teary)/i, 'tearful'],
        ['angry', /(嘟嘴|ぷくー?|^pout|鼓嘴|气鼓鼓|cheek.?puff)/i, 'pout'], ['angry', /^(皱眉|生气|怒|怒り|青筋|angry|anger)/i, 'frown'],
        ['angry', /(脸黑|黒顔|黑脸|阴影脸|dark.?face|shadow.?face|^black$)/i, 'dark'],
        ['surprised', /^(汗|冷汗|慌张|焦り|眩晕|ぐるぐる|sweat|panic|dizzy|惊讶|驚き|shock)/i, 'sweat']
      ];
      var SW_SKIP = /物理|摇|揺|晃|飘|phys|sway|swing|puker|touch|drag|empty|limit|[_\s]?[xyz]\d*$|^[lr]$|[左右]\d|位置|角度|开关组|淡入|变色|颜色/i;
      // M34：没有 cdi3 显示名的模型（碧蓝航线这类）：参数 ID 本身就是英文名（HeartEyes / Black / Tear…），
      //       把 ID 拆成词当名字用（Param123 这种纯编号不算）；认出来的仍要经过下面的核心校验
      try {
        var rawM = c && (c._model || (c.getModel && c.getModel()));
        var allIds = rawM && rawM.parameters ? Array.prototype.slice.call(rawM.parameters.ids) : [];
        allIds.forEach(function (id) {
          if (names[id] || /^Param\d*$/.test(id) || /^Param(Angle|Body|Eye|Brow|Mouth|Breath|Hair|Cheek)/.test(id)) return;
          names[id] = id.replace(/^Param/, '').replace(/([a-z])([A-Z])/g, '$1 $2').replace(/[_\-]+/g, ' ').trim();
        });
      } catch (e) { /* 忽略 */ }
      Object.keys(names).forEach(function (id) {
        var nm = String(names[id] || '').replace(/\s+/g, '');
        if (!nm || SW_SKIP.test(nm)) return;
        SW.forEach(function (sw) {
          if (!sw[1].test(nm)) return;
          var idx = -1, hi = 1, def = 0;
          try { idx = c.getParameterIndex(id); hi = c.getParameterMaximumValue(idx); def = c.getParameterDefaultValue(idx); } catch (e) { return; }
          if (idx < 0 || hi === def) return;
          // 已经被表情文件覆盖了这个类别就不再补；同一类可以有好几个开关（开心：脸红 + 心心眼 + 星星眼）
          if (cats[sw[0]] && cats[sw[0]].some(function (x) { return x.via !== 'switch'; })) return;
          push(sw[0], { name: nm, file: 'param:' + id, text: nm }, [{ id: id, v: hi - def, b: 'Add' }], 'switch');
          cats[sw[0]][cats[sw[0]].length - 1].text = nm;
        });
      });
      // e. 合成
      FX_CATS.forEach(function (cat) {
        if (cats[cat]) return;
        var ps = FX_SYNTH[cat].filter(function (p) { try { return c.getParameterIndex(p[0]) >= 0; } catch (e) { return false; } })
          .map(function (p) { return { id: p[0], v: p[1], b: 'Add' }; });
        if (ps.length >= 2) { cats[cat] = [{ file: 'synth:' + cat, name: '合成', ps: ps, via: 'synth', text: '' }]; diag.via['合成:' + cat] = cat + ':synth'; }
      });
      return { cats: cats, diag: diag };
    });
  }

  // ================================================================ M34 绑定：自动生成 → 渲染校验 → 存档 → 下次直接用
  /*
   * 任意模型第一次出现：按上面的规则自动归类，然后真的渲染一下——中性脸截一张，每个候选表情叠满再截一张，
   * 比对脸部区域的像素变化；几乎不变的候选（参数存在但不连任何图层、被物理盖掉、被别的开关压住）丢掉，
   * 换下一个；一类都不剩就用标准参数合成。结果按模型地址存到服务端（gen_workspace/expr_bindings/），
   * 下次同一个模型直接读，不再重新判断；用户手动改过的绑定（auto=false）永远优先。
   */
  var BIND_API = '/theater-gen/expr-binding/';
  function hashKey(u) {
    var h = 5381, h2 = 52711;
    for (var i = 0; i < u.length; i++) { var c = u.charCodeAt(i); h = ((h * 33) ^ c) >>> 0; h2 = ((h2 * 31) + c) >>> 0; }
    return 'mb-' + (h.toString(36) + h2.toString(36)).slice(0, 14);
  }
  function bindKey(m) { return hashKey(decodeURIComponent(modelUrl(m)).replace(/^https?:\/\/[^/]+/, '')); }
  function modelName(m) { var u = decodeURIComponent(modelUrl(m)); return (u.split('/').pop() || '').replace(/\.model3\.json$/, ''); }

  /** 绑定（存档格式）→ 运行时的表情项 */
  function fromBinding(bind, cats) {
    var out = {};
    Object.keys(bind || {}).forEach(function (cat) {
      (bind[cat] || []).forEach(function (b) {
        var hit = null;
        (cats[cat] || []).concat(Object.keys(cats).reduce(function (a, c) { return a.concat(cats[c]); }, [])).forEach(function (x) {
          if (!hit && ((b.file && x.file === b.file) || (b.id && x.file === 'param:' + b.id))) hit = x;
        });
        if (!hit && b.src === 'param' && b.id) {
          // 手动绑的参数（自动规则没认出来的）：按这个参数自己的区间，从默认值推到离它最远的一端
          var v = 1;
          try { var c0 = core(), ix = c0.getParameterIndex(b.id); if (ix >= 0) { var lo = c0.getParameterMinimumValue(ix), hi = c0.getParameterMaximumValue(ix), df = c0.getParameterDefaultValue(ix); v = (hi - df) >= (df - lo) ? hi - df : lo - df; } } catch (e) { /* 忽略 */ }
          hit = { file: 'param:' + b.id, name: b.name, ps: [{ id: b.id, v: v, b: 'Add' }], via: 'bound', text: b.name };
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
   * 校验：直接在 Cubism 核心上「算一帧」——每个候选叠满后跑一次 model.update()，比对全部图层的
   * 顶点位置和不透明度相对中性脸变了多少（不依赖屏幕截图，模型在不在画面上、多大都能测）。
   * 变化 ≈ 0 的候选 = 参数存在但不连任何图层 / 被别的开关压住，在画面上看不出来，丢掉。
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
        // 每个图层取 6 个顶点做指纹，够看出动没动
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
      // 不透明度变化（换眼睛 / 脸红 / 眼泪这类图层开关）+ 形变（眉毛、嘴角）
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
      try { raw.update(); } catch (e2) { /* 忽略 */ }
    }
    if (!report) return Promise.resolve(null);
    Object.keys(cats).forEach(function (cat) {
      var keep = cats[cat].filter(function (x) { return x.score > 0.002; });
      keep.sort(function (a, b) { return b.score - a.score; });
      if (keep.length) cats[cat] = keep; else delete cats[cat];
    });
    FX_CATS.forEach(function (cat) {   // 校验后整类空了 → 合成补上
      if (cats[cat]) return;
      var ps = FX_SYNTH[cat].filter(function (p) { return idIndex[p[0]] !== undefined; }).map(function (p) { return { id: p[0], v: p[1], b: 'Add' }; });
      if (ps.length >= 2) cats[cat] = [{ file: 'synth:' + cat, name: '合成', ps: ps, via: 'synth', text: '' }];
    });
    return Promise.resolve(report);
  }

  function ensure() {
    var m = model();
    if (!m) return Promise.resolve(false);
    if (lib.model === m) return Promise.resolve(true);
    if (lib.loading && lib.loading.m === m) return lib.loading.p;
    var key = bindKey(m), saved = null;
    var p = fetch(BIND_API + key).then(function (r) { return r.ok ? r.json() : null; }).catch(function () { return null; })
      .then(function (b) { saved = b && b.ok ? b : null; return build(m); })
      .then(function (r) {
        if (model() !== m) return null;
        // 已有绑定：直接用（手动改过的、或校验过的自动绑定）
        if (saved && saved.bind && Object.keys(saved.bind).length) {
          var cats = fromBinding(saved.bind, r.cats);
          if (Object.keys(cats).length) return { cats: cats, diag: Object.assign({}, r.diag, { bound: saved.auto === false ? 'manual' : 'saved', verify: saved.verify }) };
        }
        // 第一次见到这个模型：自动归类 → 渲染校验 → 存档
        return verify(m, r.cats).then(function (rep) {
          r.diag.bound = 'auto';
          r.diag.verify = rep;
          fetch(BIND_API + key, { method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ model: decodeURIComponent(modelUrl(m)), name: modelName(m), bind: toBinding(r.cats), verify: rep || {}, auto: true }) })
            .catch(function () { /* 服务没开时只在本次页面里用 */ });
          return r;
        });
      })
      .then(function (r) {
        if (!r || model() !== m) return false;
      lib = { model: m, url: modelUrl(m), key: key, cats: r.cats, diag: r.diag, loading: null };
      // 适配层用模型的显示名补全通道映射（cdi3 里中文 / 日文的「脸红」「眼泪」…）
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
      } catch (e) { /* 忽略 */ }
      try { window.dispatchEvent(new CustomEvent('demovnexpr:ready', { detail: describe() })); } catch (e) { /* 忽略 */ }
      return true;
    }).catch(function () { lib.loading = null; return false; });
    lib.loading = { m: m, p: p };
    return p;
  }

  /** 手动改绑定：cat 类改成 items（[{src:'expr',file}|{src:'param',id}], k）；存成 auto=false，以后不被自动覆盖 */
  function setBinding(cat, items) {
    var m = model();
    if (!m || lib.model !== m) return Promise.resolve(false);
    var b = toBinding(lib.cats);
    b[cat] = items;
    return fetch(BIND_API + lib.key, { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ model: decodeURIComponent(modelUrl(m)), name: modelName(m), bind: b, auto: false }) })
      .then(function () { lib.model = null; return ensure(); });
  }
  /** 重新自动绑定（丢掉手动改动，重新归类 + 校验） */
  function rebind() {
    var m = model();
    if (!m) return Promise.resolve(false);
    var key = bindKey(m);
    return build(m).then(function (r) { return verify(m, r.cats).then(function (rep) {
      return fetch(BIND_API + key, { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ model: decodeURIComponent(modelUrl(m)), name: modelName(m), bind: toBinding(r.cats), verify: rep || {}, auto: true, force: true }) });
    }); }).then(function () { lib.model = null; return ensure(); });
  }
  /** 这个模型所有可选的表情（给手动绑定面板用） */
  function candidates() {
    var m = model();
    if (!m) return Promise.resolve([]);
    return build(m).then(function (r) {
      var out = [];
      Object.keys(r.cats).forEach(function (c) { r.cats[c].forEach(function (x) { out.push({ cat: c, name: x.name, file: x.file, via: x.via }); }); });
      return out;
    });
  }

  /** 情绪 → [{ex, k}]：这个模型上要叠哪些表情文件、各多少强度 */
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

  /** 每帧叠加：w 是表情层权重（0..1，表情切换时渐变）；Add 加 v·k，Multiply 按 1→v 插值，Overwrite 插值到 v */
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
        } catch (e) { /* 忽略 */ }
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
    try { var A = window.NekoParamAdapter; if (A && core()) out.channels = A.describe(core()); } catch (e) { /* 忽略 */ }
    return out;
  }

  // 模型换了就重新归类
  // Only while a GAL show runs: contacting the service would start the generation worker.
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
