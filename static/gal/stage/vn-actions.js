/*!
 * vn-actions.js — 预设动作库运行时（工作包 F，M3 / B1）
 *
 * 依据：docs/action-library-plan-20261123.md（第二节 schema、第四节挂载机制、第四节 4.3 执行顺序）。
 *
 * 三层可移植结构：
 *   ① 动作定义  /static/vn/actions/library.json（只写语义通道，跨模型通用；缺失时用内置桩数据）
 *   ② 模型绑定  /static/vn/actions/bindings/<model_key>.json（可选；exp3 / motion3）
 *   ③ 本运行时  把 ①② 翻译成 DemoVNMotion 的公开调用 + setTemporaryPoseOverride
 *
 * 公开接口：
 *   window.DemoVNActions.play(id, args)   播放一个动作，返回 Promise<report>
 *   window.DemoVNActions.list()           返回动作库数组（副本）
 *   window.DemoVNActions.lastReport()     最近一次播放的回退/覆盖率报告
 *   window.DemoVNActions.match(text)      用标签把一段文字匹配成动作 id
 *   window.DemoVNActions.stop()           立即清除动作姿态
 *
 * 不修改任何受保护文件：通过 vn-player 的 hook op（act）接入，收听 demovnactor:snapshot 旁路。
 * 优先级 40 < vn-motion 的 50，因此 peek/表情永远优先。
 */
(function () {
  'use strict';

  var ACT_SOURCE = 'demo_actions';
  var ACT_PRIORITY = 40;
  var LIB_URL = '/static/gal/stage/actions/library.json';

  // ---------------------------------------------------------------
  // 状态
  // ---------------------------------------------------------------
  var lib = [];              // 动作定义数组
  var libIndex = {};         // id -> action
  var bindings = {};         // 当前模型的绑定表
  var overridesApplied = false; // 是否已安装 pose override

  // 当前动作姿态
  var targets = Object.create(null);   // channel -> value（已乘 intensity）
  var weight = 0;                      // 0..1 淡入淡出
  var fadeTimer = null;
  var holdMode = 'none';
  var seqToken = 0;                    // 每次 play 递增，避免旧回调清掉新动作
  var timers = [];
  var lastReport = null;

  // ---------------------------------------------------------------
  // 内置桩数据（WP-A 的 library.json 到位前使用；schema 与文档 2.2 一致）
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
  // 库加载
  // ---------------------------------------------------------------
  function setLibrary(arr) {
    lib = Array.isArray(arr) ? arr.slice() : [];
    libIndex = {};
    lib.forEach(function (a) { if (a && a.id) libIndex[a.id] = a; });
    matchIndex = null;     // 库变了，匹配索引与共享标签集合必须重建
    sharedTags = null;
  }

  function loadLibrary() {
    setLibrary(STUB_LIB);         // 先有桩数据，页面立刻可用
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
        bindings = (data && data.bindings) || {};
        lastBindingKey = key;
        return bindings;
      })
      .catch(function () { bindings = {}; return null; });
  }

  // 模型加载完成后重新加载一次绑定（初次初始化时模型往往还没就绪）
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
      if (tries < 40) bindingRetryTimer = setTimeout(tick, 500);   // 最多等 20 秒
    };
    bindingRetryTimer = setTimeout(tick, 300);
    // 引擎加载完模型后会派发事件（不同版本名字不一，全部监听）
    ['live2d-model-loaded', 'live2d:model-loaded', 'demovn:model-ready'].forEach(function (ev) {
      window.addEventListener(ev, function () { setTimeout(function () { loadBindings(); }, 200); });
    });
    // 动作层 ready 事件里再补一次
    window.addEventListener('demovn:start', function () { ensureBindingsLoaded(); });
  }

  // ---------------------------------------------------------------
  // 引擎访问
  // ---------------------------------------------------------------
  function manager() { return window.live2dManager || null; }
  function coreModel() {
    var m = manager();
    var model = m && m.currentModel;
    return (model && model.internalModel) ? model.internalModel.coreModel : null;
  }
  // 从多个位置探测模型名（实测 0.9.1 里 currentModel.modelUrl 不存在，
  // 真正的名字在 live2dManager.modelName / settings.jsonPath 上）。
  function modelKey() {
    var candidates = [];
    var m = safe(function () { return window.live2dManager; }, null);
    var model = m && m.currentModel;

    if (m) {
      candidates.push(m.modelName);
      candidates.push(m._lastLoadedModelPath);
      candidates.push(m.modelRootPath);
    }
    // 最可靠：internalModel.settings.jsonPath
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
      // 形如 /static/yui-sister/yui-sister.model3.json -> yui-sister
      var mm = /\/([^/\\]+?)\.model3\.json/i.exec(s);
      if (mm) return mm[1];
      // 形如 yui-sister.model3.json（无目录）
      mm = /^([^/\\]+?)\.model3\.json$/i.exec(s);
      if (mm) return mm[1];
      // 形如 modelName 直接是 "yui-sister"
      if (/^[A-Za-z0-9._一-龥-]+$/.test(s) && !/\//.test(s)) return s;
      // 形如目录名 .../yui-sister
      mm = /\/([^/\\]+)\/?$/.exec(s);
      if (mm && mm[1] && !/\.(json|moc3|png|jpg)$/i.test(mm[1])) return mm[1];
    }
    return null;
  }
  function adapter() { return window.NekoParamAdapter || null; }
  function motion() { return window.DemoVNMotion || null; }

  function safe(fn, d) { try { return fn(); } catch (e) { return d; } }

  // exp3 文件名 → vn-motion 公开接口名（yui-sister 的原生表情文件）
  //
  // 依据模型实测的 exp3 语义：
  //   by=＞＜闭眼  xxy=星星眼  wuyu=无语  z3=生气嘟嘴  z2=慌张张嘴  z1=齿口
  //   syhs/szhs=左右挥手  sbx=比心  swz=捂嘴  yyy=眩晕眼
  // 注意：vn-motion 没有「眩晕」表情，yyy **故意不映射**——
  //   emo.dizzy 靠 pose.channels（headZ 0.35 / eyeBallX 0.5 / 半睁眼）表现眩晕，
  //   若硬映射成 flustered 就会和「慌张」撞成同一个画面（曾出现过的缺陷）。
  var EXP3_MAP = {
    syhs: { kind: 'gesture', name: 'wave_r' },
    szhs: { kind: 'gesture', name: 'wave_l' },
    sbx: { kind: 'gesture', name: 'heart' },
    swz: { kind: 'gesture', name: 'cover_mouth' },
    by: { kind: 'expression', name: 'laugh' },
    xxy: { kind: 'expression', name: 'sparkle' },
    wuyu: { kind: 'expression', name: 'speechless' },
    z3: { kind: 'expression', name: 'pout' },
    z2: { kind: 'expression', name: 'flustered' },   // 慌张张嘴
    z1: { kind: 'expression', name: 'surprised' }    // 齿口（惊讶）
    // yyy（眩晕眼）：不映射，交给 pose.channels 表现眩晕
  };

  function exp3ToMotion(path) {
    var m = /\/([a-z0-9]+)\.exp3\.json$/i.exec(String(path || ''));
    return m ? (EXP3_MAP[m[1].toLowerCase()] || null) : null;
  }

  // 该动作的 compose 里是否已显式给了 expression？
  // 有的话以动作自己的语义为准，跳过 exp3 绑定（避免绑定把语义带偏，
  // 例如 expr.surprised 绑定的 z2 是「慌张张嘴」，不是惊讶）。
  function composeHasExpression(action) {
    var list = action.compose || [];
    for (var i = 0; i < list.length; i++) {
      if (list[i] && list[i].use === 'expression') return true;
    }
    return false;
  }

  // ---------------------------------------------------------------
  // pose override：priority 40，唯一写入点
  // ---------------------------------------------------------------
  function applyPose(cm) {
    if (!cm || weight <= 0) return;
    var ad = adapter();
    if (!ad || typeof ad.set !== 'function') return;
    var w = weight < 0 ? 0 : (weight > 1 ? 1 : weight);
    for (var ch in targets) {
      var v = targets[ch];
      if (!v) continue;
      // 双向通道 0 = 模型默认（中心），单向通道 0 = 默认；乘 weight 即是淡入淡出
      safe(function () { ad.set(cm, ch, v * w); });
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
  // 淡入淡出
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
  // 通道解算：报告每个动作在本模型上能落地多少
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
  // 主播放逻辑
  // ---------------------------------------------------------------
  function execCompose(step, token) {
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
      var nested = libIndex[name];
      if (nested) runPose(nested, null, token);
    }
  }

  // 只执行 pose.channels（不碰舞台）
  function runPose(action, args, token) {
    var chans = (action.pose && action.pose.channels) || {};
    var intensity = args && typeof args.intensity === 'number'
      ? args.intensity
      : ((action.params && action.params.intensity && action.params.intensity.default) || 1);
    var next = Object.create(null);
    Object.keys(chans).forEach(function (ch) {
      next[ch] = chans[ch] * intensity;
    });
    // side 镜像（文档 2.2 mirror_on）
    var mirror = action.pose && action.pose.mirror_on;
    if (mirror && args && args.side && args.side === mirror.side) {
      (mirror.flip || []).forEach(function (ch) { if (next[ch]) next[ch] = -next[ch]; });
    }
    // M10：上一个姿态还挂着时先淡出再换目标，不再把通道值直接跳到新动作（看起来像两个动作叠在一起）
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
  // M10 动作队列：上一个动作没演完时，新动作排队，等它自然结束再开始。
  // 之前 play() 直接抢占（清掉计时器、立刻换姿态），连续两个动作就会叠在一起。
  //   · busyUntil：当前动作「演完」的时刻（舞台动作 + 姿态时长，至少 MIN_SHOW_MS）
  //   · 队列最多 MAX_QUEUE 个；再多时丢掉最旧的待播动作（新的更贴近当前台词）
  //   · args.now = true 时立即抢占（动作浏览页逐个试播用）
  // ---------------------------------------------------------------
  var MIN_SHOW_MS = 700;      // 再短的动作也至少让人看清
  var CROSS_OUT_MS = 160;     // 换动作时旧姿态淡出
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

  /** 当前动作 + 排队动作还要多久演完（播放器据此决定纯动作拍何时推进） */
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
    // 必修 2：换动作前先清掉上一个动作留下的手势（否则「捂嘴」会一直挂着）
    clearGesture();
    holdMode = action.hold || 'none';
    var chain = [id];
    var report = { id: id, ok: true, chain: chain, coverage: null, fellBack: false, usedBinding: null };

    // ① 绑定优先：exp3 文件（映射到 vn-motion 的 gesture/expression 名）或 motion3（仅待机类）
    //    但若动作自己的 compose 里已显式声明了 expression，则以它为准——
    //    否则绑定会把语义带偏（expr.surprised 的绑定 z2 是「慌张张嘴」，不是惊讶）。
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
          // 动作自带表情为准，绑定跳过（记进报告便于排查）
          report.bindingSkipped = 'exp3:' + bind.exp3 + '（动作自带 ' +
            '(compose) 语义优先）';
        } else if (mapped && mapped.kind === 'expression') {
          safe(function () { motion().expression(mapped.name, { duration: 250 }); });
          report.usedBinding = 'exp3→expression:' + mapped.name;
        } else if (!mapped) {
          // 未映射（如 yyy 眩晕眼）：不硬套表情，交给 pose.channels
          report.bindingSkipped = 'exp3:' + bind.exp3 + '（无对应表情）';
        }
      }
      if (bind.motion3_group && action.category === 'idle') {
        safe(function () { motion().motion(bind.motion3_group); });
        report.usedBinding = 'motion:' + bind.motion3_group;
      }
    }

    // ② 覆盖率：通道一半以上解析不了 → 回退链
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

    // ③ 舞台级动作：先做舞台，错开一拍再做姿态（R1/R2）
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
      // ④ compose 步骤（带 at_ms 的延迟）
      (action.compose || []).forEach(function (step) {
        var at = Math.max(0, Number(step.at_ms) || 0);
        if (!at) { execCompose(step, token); return; }
        later(startDelay + at, function () { execCompose(step, token); });
      });
      // ⑤ 动作结束后：若最终仍无可播放通道，回退到中性
      if (cov.total > 0 && cov.ratio === 0 && (!action.compose || !action.compose.length)) {
        safe(function () { if (motion()) motion().expression('neutral', { duration: 250 }); });
        chain.push('expr.neutral');
        report.fellBack = true;
      }
    });

    // M10：记下这个动作演完的时刻（换姿态的淡出也算进去）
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

  // exp3 手势（被 vn-motion 以「瞬时表情」实现）会一直挂着直到显式清除。
  // 记录「当前是否播放过手势」，在换动作/收场时主动 gesture('none')。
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
    clearGesture();      // 必修 2：停止播放时清掉残留手势
  }

  // ---------------------------------------------------------------
  // 文字 → 动作匹配（与 WP-A 的 action_match.py 同一算法：覆盖长度加权占位）
  // 「害羞地转过身去」里 turn_away 命中「害羞」+「转过身」(5 字)
  // 胜过 shy.basic 只命中「害羞」(2 字)。
  // ---------------------------------------------------------------
  var CATEGORY_WEIGHT = { stage: 5, emo: 4, pose: 4, gest: 3, react: 3, look: 2, idle: 1, expr: 0 };
  var SEG_SPLIT = /[。！？!?；;\n，,]+/;

  // 索引与「共享标签」集合（与 WP-A 的 action_match.py 保持一致）
  //   · 权重 = 分类权重 + id 深度 × 0.8（id 段数多 => 更具体）
  //   · 不用 tag 数量做惩罚（早先版本 (4 - tag_count) 在 tag > 4 时会变负）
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
    // 长 tag 优先，其次权重高
    matchIndex.sort(function (x, y) {
      return (y.tag.length - x.tag.length) || (y.w - x.w);
    });
  }

  // 共享标签的支撑度：1.0 = 有独立证据，0.45 = 只靠共享标签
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
    // 1) 收集每个动作在本段的全部 tag 命中位置
    var perAction = {};
    matchIndex.forEach(function (rec) {
      var tag = rec.tag, from = 0, at;
      while ((at = seg.indexOf(tag, from)) !== -1) {
        (perAction[rec.id] = perAction[rec.id] || []).push([at, at + tag.length, tag, rec.w]);
        from = at + 1;
      }
    });
    // 2) 打分：覆盖总长度 × (1 + 权重×0.25) × 支撑度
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
    // 3) 分数降序贪心占位（避免两个动作抢同一段文字）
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
    var segs = String(text).split(SEG_SPLIT);
    var chosen = [];
    segs.forEach(function (seg) {
      if (seg) Array.prototype.push.apply(chosen, matchSegment(seg));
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
  // 接线：hook act + actor snapshot + 收场清理
  // ---------------------------------------------------------------
  function wireHooks() {
    var vn = window.DemoVN;
    if (vn && typeof vn.registerHook === 'function') {
      vn.registerHook('act', function (args) {
        if (args && args.id) play(args.id, args);
        return [];   // 不插入新步骤
      });
    }
    // AI 真演旁路：演员回复里的（动作）文字 → 匹配播放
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
  // 初始化
  // ---------------------------------------------------------------
  loadLibrary().then(function () { return loadBindings(); }).then(function () {
    wireHooks();
    watchForModel();   // 模型晚于本脚本加载：就绪后再加载一次绑定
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
