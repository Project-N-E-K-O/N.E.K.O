/**
 * 《雨停之前》VN 演出 demo · 模型动态层
 * window.DemoVNMotion —— 冻结接口见《设计计划与素材需求_20261121.md》§2.2
 *
 * 全部方法返回 Promise，永远不 reject；模型未就绪或失败时 resolve 为 false。
 *
 * 三条硬约束（来自实测，违反即失效）：
 *   1. 参数只能走 live2dManager.setTemporaryPoseOverride('demo_vn', fn, {priority:50})。
 *      在 beforeModelUpdate 里写、或给 coreModel.update 打补丁，都会被引擎同帧的
 *      视线 / 常驻表情写入覆盖（F3）。
 *   2. 出场、退场、镜头推拉只改 pixi_app.stage 的变换，绝不改模型本体坐标 ——
 *      引擎在 window resize 时会重算模型的 x/y/scale（F8）。
 *   3. 台词演出期间不播内置 motion3：它们都是约 6 秒循环，会写 ParamAngle* /
 *      ParamCheek / ParamMouthForm，与探头和表情抢参数（F2）。
 *   4. 景别以「头高占屏高的比例」定义（F13）；stage 缩放值由 MODEL_LANDMARKS 在运行时
 *      推算（calibrate），不准写死。立绘底部永远出画，眼线锚定在 (FACE_X, shot.eye)。
 */
(function () {
  'use strict';

  var MANAGER_WAIT_MS = 20000;
  var POSE_SOURCE = 'demo_vn';
  var POSE_PRIORITY = 50;

  // ---------------------------------------------------------------- 状态

  var started = false;

  /**
   * 用户进入 VN 模式**之前**的鼠标跟踪设置。
   * null 表示当前没有会话持有它（已还原或从未进入过）。
   *
   * 关键：begin() 只在它为 null 时才捕获，绝不能每次 begin 都用「当前值」重写 ——
   * 重播路径是 resetPlayback() → reset() → begin()，若 reset() 不还原，
   * 第二次 begin 就会把已经关掉的 false 当成原值，用户的 true 永久丢失。
   */
  var mouseTrackingOriginal = null;

  var currentExpression = null;
  var currentGesture = null;
  var currentPeek = null;

  /** 目标姿态：参数名 -> 目标值。只有非零项会被写入。 */
  var trailTargets = Object.create(null);
  /** 0..1。为 0 时回调完全不写参数，引擎的待机/呼吸/眨眼照常工作。 */
  var trailWeight = 0;

  /** 构图：脸部锚点落在视口宽度 62%（F12）、高度 38% 处。 */
  var stageBase = { ratio: 0.62, yRatio: 0.38, anchor: null, dx: 0 };

  /**
   * yui-sister 定标常量（F13）：stage 为单位变换、待机姿态下，以 model.getBounds()
   * 包围盒归一化。实测见 _demo_env/opus_review/shot_plan/model_head_zoom.png。
   */
  var MODEL_LANDMARKS = {
    faceX: 0.500, crownY: 0.080, eyeY: 0.170, chinY: 0.225,
    earTipY: 0.035, feetY: 0.957
  };

  /** 眼线中点的横向槽位（屏宽比例，沿用 F12 的 0.62）。 */
  var FACE_X = 0.62;

  /** 景别表：head = 头高/屏高，eye = 眼线/屏高。W = 空镜（隐去角色）。 */
  var SHOTS = {
    W:   { hidden: true },
    FS:  { head: 0.20, eye: 0.27 },   // M5 全身偏远：人物小、留环境（孤独、疏离、开场站位）
    MS:  { head: 0.30, eye: 0.31 },
    MCU: { head: 0.39, eye: 0.36 },
    CU:  { head: 0.51, eye: 0.38 },
    ECU: { head: 0.66, eye: 0.42 }    // M5 大特写：只留眼睛到下巴（窒息感、真相、告白的一瞬）
  };

  /** 定标缓存：只在单位变换下测量（begin / resize 重排）。 */
  var calib = null;        // { pivotX, pivotY, headPx, bbH }
  var currentShot = null;  // 'W' | 'MS' | 'MCU' | 'CU' | null
  var shotBeforePeek = null;
  var view = { eye: 0, dx: 0 };  // 当前眼线屏高比例与横向偏移（像素）

  // ---------------------------------------------------------------- 基础工具

  function now() {
    return (window.performance && performance.now) ? performance.now() : Date.now();
  }

  function clamp01(v) { return v < 0 ? 0 : (v > 1 ? 1 : v); }

  function lerp(a, b, t) { return a + (b - a) * t; }

  function easeOutCubic(t) { return 1 - Math.pow(1 - t, 3); }

  function easeInCubic(t) { return t * t * t; }

  function easeInOutSine(t) { return -(Math.cos(Math.PI * t) - 1) / 2; }

  /**
   * 带回弹的缓出。overshoot 是超过终点的比例（0.06 = 冲过 6%）。
   * 由 easeOutBack 的标准参数 c1 反推，保证语义直观。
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

  // ---------------------------------------------------------------- tween 池

  var activeTweens = [];

  function stopTweens() {
    for (var i = 0; i < activeTweens.length; i++) activeTweens[i].cancelled = true;
    activeTweens.length = 0;
  }

  /**
   * duration 毫秒内驱动 onUpdate(进度 0..1, 已缓动)。
   * duration 为 0 时同步跳到终点（SKIP 模式依赖这一点）。
   */
  function tween(duration, onUpdate, onDone, easing) {
    var ease = easing || easeOutCubic;
    var ms = Math.max(0, Number(duration) || 0);

    if (ms === 0) {
      try { onUpdate(1); } catch (e) { /* 单帧异常不中断 */ }
      if (onDone) { try { onDone(); } catch (e2) { /* 忽略 */ } }
      return Promise.resolve(true);
    }

    return new Promise(function (resolve) {
      var token = { cancelled: false };
      activeTweens.push(token);
      var t0 = now();

      function frame() {
        if (token.cancelled) { resolve(false); return; }
        var p = clamp01((now() - t0) / ms);
        try { onUpdate(ease(p)); } catch (e) { /* 单帧失败继续 */ }
        if (p >= 1) {
          var idx = activeTweens.indexOf(token);
          if (idx >= 0) activeTweens.splice(idx, 1);
          if (onDone) { try { onDone(); } catch (e3) { /* 忽略 */ } }
          resolve(true);
          return;
        }
        requestAnimationFrame(frame);
      }
      requestAnimationFrame(frame);
    });
  }

  // ---------------------------------------------------------------- 姿态写入

  /**
   * 唯一的参数写入点，每帧由引擎在 update 之后调用（渲染前最后一步）。
   *
   *   普通参数：值 = lerp(引擎当前值, 目标值, 权重)
   *   眼睛开度：按乘系数处理（base * target 再按权重过渡），不写绝对值，
   *             这样不会破坏引擎的自动眨眼。
   *
   * 目标为 0 或权重为 0 的参数一律不写 —— 引擎自己的待机与呼吸照常工作。
   */
  /*
   * M9 身体平滑：演出模式下，模型自带待机动作的头 / 身体角度先经过一个「跟随弹簧」再写回——
   * 动作的节奏保留，但幅度乘 BODY_AMP、急转被抹圆（待机里有 0.7 秒头转 20° 的急摆，看起来像抽动）。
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
      // 临界阻尼弹簧（k=40, c=2√k）：约 0.35 秒追上，无回弹
      var k = 40, c = 12.6;
      for (var j = 0; j < 2; j++) {
        var h = dt / 2, a = k * (target - body.x[id]) - c * body.v[id];
        body.v[id] += a * h; body.x[id] += body.v[id] * h;
      }
      var w = clamp01(faceOwn);
      try { coreModel.setParameterValueById(id, lerp(raw, body.x[id], w)); } catch (e2) { /* 忽略 */ }
    }
  }

  // 引擎每帧调用覆盖两次（相隔几毫秒）：第一次计算并记录所有写入，第二次原样重放 → 完全幂等
  var poseFrame = { t: -1, writes: null };
  function poseApply(coreModel) {
    if (!coreModel) return;
    var tNow = now();
    if (poseFrame.writes && tNow - poseFrame.t <= 8) {
      for (var rid in poseFrame.writes) {
        try { coreModel.setParameterValueById(rid, poseFrame.writes[rid]); } catch (e0) { /* 忽略 */ }
      }
      return;
    }
    poseFrame.t = tNow;
    var writes = poseFrame.writes = {};
    var realSet = coreModel.setParameterValueById;
    var cm = {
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
      try { coreModel.setParameterValueById(id, v); } catch (e) { /* 参数不存在则跳过 */ }
    }
    if (faceOwn > 0.001) bodySmooth(coreModel, tNow);
    // 开关层（exp3 等价）：值本身就是 0..1 的淡入进度。
    // M8：模型自带的待机 / 情绪动作会自己打开这些开关（idle2/6 → 半睁眼 Param86，idle5/6 → 捂嘴 Param76，
    // idle3 → 无语 Param67…），在 VN 模式下就会出现「表情没要求、脸却半张半闭」的状态。
    // 所以 VN 模式（faceOwn）下所有开关都归表情层：没被表情 / 手势点名的一律按 0 写。
    updateMouthMute(tNow);
    var foreignSw = foreignModel();   // M33：Param66… 只是 Yui 的开关编号，别的模型上是别的东西，不写
    for (var si = 0; si < ALL_SWITCHES.length && !foreignSw; si++) {
      var sid = ALL_SWITCHES[si];
      var sv = switchVals[sid] || 0;
      // M10：说话时把「整张换嘴」的开关淡出，否则口型被盖住、嘴不动（眼睛眉毛仍保留表情）
      if (mouthMute > 0 && MOUTH_SWITCHES[sid]) sv *= (1 - mouthMute);
      if (faceOwn > 0.001) set(sid, lerp(get(sid), sv, faceOwn));
      else if (sv > 0.001) set(sid, Math.max(get(sid), sv));
    }
    if (faceOwn > 0.001) rigWrite(coreModel);
    if (faceOwn > 0.001) fxLayerWrite(coreModel, tNow);   // M33：模型自己的大表情（心心眼 / 脸红 / 哭 / 嘟嘴…）
    if (trailWeight <= 0) return;
    var w = clamp01(trailWeight);

    for (var id in trailTargets) {
      if (faceOwn > 0.001 && RIG_IDS[id]) continue;          // 脸归 face rig
      if (faceOwn > 0.001 && FACE_OWNED.indexOf(id) !== -1) continue;
      if ((mouthYielded || hostLipSync()) && id === 'ParamMouthOpenY') continue;
      var target = trailTargets[id];
      var cur = get(id);
      if (id === 'ParamEyeLOpen' || id === 'ParamEyeROpen') {
        if (target === 1) continue;
        // M9：不再写 cur * target（每帧两次覆盖会把系数乘两遍 → 0.7 变 0.49 来回闪）；改为以 1 为基准的绝对值
        set(id, lerp(cur, target, w));
      } else {
        // 目标正在淡回 0 时也要写（lerp 到 0），否则在最后一帧会从中间值直接跳回引擎值
        if (target === 0) continue;
        set(id, lerp(cur, target, w));
      }
    }
  }

  /**
   * 面部所有权：VN 模式下表情层接管这些面部参数（idle 动作在循环衔接处会把
   * ParamEyeLSmile 等从 0.7 硬切到 0，实测 M5）。不在当前表情里的键按 0 写入，
   * 由 faceOwn 权重在 begin/end 时 400ms 平滑交接，不会突变。
   * 不接管：睁眼（引擎自动眨眼）、嘴开合（口型）、头身角度（呼吸与待机摆动）。
   */
  var FACE_OWNED = ['ParamEyeLSmile', 'ParamEyeRSmile', 'ParamBrowLY', 'ParamBrowRY',
    'ParamBrowLAngle', 'ParamBrowRAngle', 'ParamBrowLForm', 'ParamBrowRForm', 'ParamMouthForm'];
  var faceOwn = 0;
  var mouthYielded = false;   // M8：说话时把 ParamMouthOpenY 交给引擎口型
  /**
   * M10：这几个开关直接换掉整张嘴的画法（实测截图：开关为 1 时 MouthOpenY 0↔1 嘴型完全不变）：
   *   Param71 齿口（surprised）、Param72 慌张嘴（flustered / afraid）、Param78 生气嘟嘴（pout / angry，几乎不动）。
   * 说话期间按 mouthMute（0..1，约 180ms 渐变）把它们压下去，说完再恢复。
   */
  var MOUTH_SWITCHES = { Param71: 1, Param72: 1, Param78: 1 };
  var mouthMute = 0, mouthMuteT = 0;
  function updateMouthMute(t) {
    var dt = mouthMuteT ? Math.min(100, Math.max(0, t - mouthMuteT)) : 16;
    mouthMuteT = t;
    var goal = mouthYielded ? 1 : 0;
    var step = dt / (mouthYielded ? 180 : 320);
    mouthMute = goal > mouthMute ? Math.min(goal, mouthMute + step) : Math.max(goal, mouthMute - step);
  }
  var faceOwnToken = null;
  function setFaceOwn(target, ms) {
    if (faceOwnToken) faceOwnToken.cancelled = true;
    var token = { cancelled: false }; faceOwnToken = token;
    var from = faceOwn, dur = (ms === undefined) ? 400 : ms;
    if (dur <= 0) { faceOwn = target; return; }
    var t0 = now();
    (function step() {
      if (token.cancelled) return;
      var p = clamp01((now() - t0) / dur);
      faceOwn = lerp(from, target, easeInOutSine(p));
      if (p < 1) requestAnimationFrame(step);
    })();
  }
  function applyFaceOwnership(coreModel) {
    if (faceOwn <= 0.001) return;
    if (foreignModel()) return;   // M33：换角色时由骨架按通道写
    // 所有权内：值 = 表情目标（没写的键 = 0，即中性脸）；所有权权重在交接时从引擎值平滑过渡过来
    for (var i = 0; i < FACE_OWNED.length; i++) {
      var id = FACE_OWNED[i];
      var want = trailTargets[id] || 0;
      var cur;
      try { cur = coreModel.getParameterValueById(id) || 0; } catch (e) { continue; }
      try { coreModel.setParameterValueById(id, lerp(cur, want, faceOwn)); } catch (e2) { /* 忽略 */ }
    }
    // M8：不说话时嘴巴也归表情层（待机动作会把 MouthOpenY 抬到 0.1–0.16，看起来像「半张开又张不开」）；
    // 说话时（mouthYielded）完全交给引擎口型
    if (!mouthYielded) {
      try {
        var mc = coreModel.getParameterValueById('ParamMouthOpenY') || 0;
        coreModel.setParameterValueById('ParamMouthOpenY', lerp(mc, trailTargets.ParamMouthOpenY || 0, faceOwn));
      } catch (e3) { /* 忽略 */ }
    }
  }

  // ================================================================ M9 面部骨架（face rig）
  /*
   * 演出模式下，眼睛 / 眼皮 / 眉毛 / 嘴 / 笑眼 全部由这里以「绝对值」写入（与模型当前值无关），
   * 所以引擎一帧调用两次覆盖也得到同样的结果；待机动作只能动头身和头发，不能动脸。
   * 每个通道都有自己的弹簧（spring）：位置 x 追目标 t，速度 v，刚度 k、阻尼 c 决定这个部位的「性格」——
   * 眉毛快而带一点回弹，眼皮稳，嘴最后到。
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
  // 通道性格：k 刚度、c 阻尼（临界阻尼 c≈2√k；小于它会回弹）、lag 起步延迟（ms）
  var FACE_SPRING = {
    // M9 调参：眉毛先动、略带回弹（情绪「起」），眼睛随后稳定落位，嘴最后到（情绪「落」）。
    // 刚度降低让中间态持续 250–450ms，肉眼能看清「表情在形成」；每帧最大变化约 0.15–0.25。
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

  // 自然眨眼：闭 80ms、停 40ms、睁 140ms；2.6–5.6 秒一次，四分之一概率连眨两下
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
  var forcedBlink = null;   // 过渡时的「眨眼拍」：{t0, dur}
  function forcedBlinkValue(t) {
    if (!forcedBlink) return 1;
    var e = t - forcedBlink.t0, d = forcedBlink.dur;
    if (e >= d) { forcedBlink = null; return 1; }
    var half = d * 0.42;
    if (e < half) return 1 - easeInCubic(e / half);
    if (e < d * 0.55) return 0;
    return easeOutCubic((e - d * 0.55) / (d * 0.45));
  }

  // 微表情：眼珠小幅跳动（saccade）+ 慢漂移，眉毛随呼吸轻动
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
      // 半隐式欧拉，分两小步更稳
      for (var i = 0; i < 2; i++) {
        var h = dt / 2;
        var a = sp.k * (rig.t[k] - rig.x[k]) - sp.c * rig.v[k];
        rig.v[k] += a * h;
        rig.x[k] += rig.v[k] * h;
      }
    });
  }

  /** 每帧调用两次也只推进一次物理（按时间戳），写入的值相同 → 幂等 */
  // 引擎每帧调用覆盖两次（注入点 3 + update 之后），两次之间相隔几毫秒。
  // 同一帧内只计算一次，第二次直接复用 → 两次写入完全相同，不会在一帧内来回跳。
  var rigFrame = { t: -1, vals: null };
  function rigCompute(t) {
    rigStep(t);
    var m = microValues(t);
    var lids = Math.min(blinkValue(t), forcedBlinkValue(t));
    // 眨眼一律完整闭合（之前笑眼时只闭一半，看起来像「眼睛闭不上」）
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
      if (foreign) { foreignWrite(coreModel, pid, vals[pid], w); continue; }   // M33：换角色时按通道写
      try {
        if (w >= 0.999) coreModel.setParameterValueById(pid, vals[pid]);
        else coreModel.setParameterValueById(pid, lerp(coreModel.getParameterValueById(pid) || 0, vals[pid], w));
      } catch (e) { /* 参数不存在则跳过 */ }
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

  // ================================================================ M33 换角色时的表情适配
  /*
   * 上面的面部骨架、开关表都是按 Yui（yui-sister）逐个核对的：Param66 = ＞＜、Param78 = 生气嘟嘴……
   * 换成别的模型，这些编号是别的东西（Param66 可能是衣服开关），标准参数的区间也不同（mao_pro 没有嘴形）。
   * 所以非 Yui 模型时：
   *   · 面部骨架的值按「通道」经 NekoParamAdapter 写（标准 ID → 分组 → 显示名，认不出就跳过）；
   *   · Yui 的编号开关一律不写；
   *   · 心心眼 / 脸红 / 哭 / 嘟嘴这类大表情，用模型自己的表情文件（vn-expr-adapt 按舞台的规则归好类），按情绪强度叠加。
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
  /** 非 Yui 模型：把骨架算出的一个值（Yui 单位：±1 / 0..1，睁眼 0..1.5 默认 1）写到对应通道 */
  function foreignWrite(coreModel, pid, v, w) {
    var A = window.NekoParamAdapter;
    if (EYE_OPEN[pid]) {
      // 睁眼：标准 ID 几乎都有，按这个模型自己的区间钳住（白毛宝宝最大 1、小侦探 1.3）
      try {
        var idx = coreModel.getParameterIndex ? coreModel.getParameterIndex(pid) : 0;
        if (idx < 0) return;
        var lo = coreModel.getParameterMinimumValue ? coreModel.getParameterMinimumValue(idx) : 0;
        var hi = coreModel.getParameterMaximumValue ? coreModel.getParameterMaximumValue(idx) : 1;
        var raw = Math.max(lo, Math.min(hi, v));
        coreModel.setParameterValueById(pid, w >= 0.999 ? raw : lerp(coreModel.getParameterValueById(pid) || 0, raw, w));
      } catch (e) { /* 忽略 */ }
      return;
    }
    var ch = RIG_CHANNEL[pid];
    if (!ch || !A) return;
    var r = A.rawOf(coreModel, ch, v);   // [真实参数 ID, 值]；这个模型没有这个通道时返回 null
    if (!r) return;
    try { coreModel.setParameterValueById(r[0], w >= 0.999 ? r[1] : lerp(coreModel.getParameterValueById(r[0]) || 0, r[1], w)); } catch (e) { /* 忽略 */ }
  }
  // 大表情层：当前 / 上一个表情各一组表情文件，切换时交叉淡变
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
      try { g.clearTemporaryPoseOverride(POSE_SOURCE); } catch (e) { /* 忽略 */ }
    }
  }

  /**
   * 把姿态渐变到 targets。未列出的旧参数会一起淡出，避免上一个表情的残留。
   */
  function setTrail(targets, duration, easing) {
    var ms = (duration === undefined) ? 400 : duration;
    var from = Object.create(null);
    var keys = Object.keys(targets || {});
    var i;

    // 起点：当前所有非零目标值（含即将被淡出的旧键）
    var allKeys = Object.create(null);
    for (i = 0; i < keys.length; i++) allKeys[keys[i]] = true;
    for (var oldId in trailTargets) allKeys[oldId] = true;

    var list = Object.keys(allKeys);
    // 睁眼是「乘系数」，中性值是 1 而不是 0：以 0 为起点会让眼睛在过渡第一帧闭上，
    // 看起来就是「卡一下 / 眨一下才变」（M5 实测：EyeLOpen 1 → 0 → 1.3）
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

    return tween(ms, function (p) {
      trailWeight = lerp(fromWeight, 1, p);
      for (i = 0; i < list.length; i++) {
        var k = list[i];
        trailTargets[k] = lerp(from[k], to[k], p);
      }
      if (p >= 1) {
        // 收敛后清掉归零的键，保持轨迹表精简
        for (var id2 in trailTargets) {
          if (trailTargets[id2] === neutralOf(id2)) delete trailTargets[id2];
        }
      }
    }, null, easing);
  }

  /** 把所有姿态平滑放回引擎默认（权重一起降到 0）。 */
  function releaseTrail(duration) {
    var ms = (duration === undefined) ? 400 : duration;
    var list = Object.keys(trailTargets);
    if (!list.length && trailWeight <= 0) return Promise.resolve(true);

    var from = Object.create(null);
    for (var i = 0; i < list.length; i++) from[list[i]] = trailTargets[list[i]];
    var fromWeight = trailWeight;

    return tween(ms, function (p) {
      for (var j = 0; j < list.length; j++) {
        var n0 = (list[j] === 'ParamEyeLOpen' || list[j] === 'ParamEyeROpen') ? 1 : 0;
        trailTargets[list[j]] = lerp(from[list[j]], n0, p);
      }
      trailWeight = lerp(fromWeight, 0, p);
      if (p >= 1) clearTrail();
    });
  }

  /** 立即清空，无过渡。 */
  function clearTrail() {
    for (var id in trailTargets) delete trailTargets[id];
    trailWeight = 0;
  }

  // ---------------------------------------------------------------- 舞台变换

  /** stage 只有模型一个子节点，还原单位变换即可（F8 实测安全）。 */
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
      console.warn('[DemoVNMotion] 复位舞台失败:', e);
    }
  }

  /**
   * 读取模型当前的「脸部锚点」，单位是**屏幕像素**。
   *
   * 必须用 getBounds()（stage 为单位变换时它等于屏幕坐标），不能用
   * getLocalBounds() —— 后者返回的是 5000x7000 的画布坐标，与 stage.pivot
   * 所处的坐标系不同，用它当 pivot 会把模型推出画面（已实测）。
   *
   * 由于 getBounds 会随 stage 变换改变，调用前必须保证 stage 是单位变换，
   * 且结果要缓存，不能在 tween 里每帧重算（否则形成锚点漂移的反馈回路）。
   *
   * 注：景别化之后构图改由 calibrate() 负责，本函数不再被调用（保留备查）。
   */
  function measureAnchor(focus) {
    var model = getModel();
    if (!model || typeof model.getBounds !== 'function') return null;
    try {
      var b = model.getBounds();
      if (!b || !(b.width > 0)) return null;
      return {
        x: b.x + b.width / 2,
        // 脸部在包围盒上部 20% 处；body 取中点
        y: b.y + b.height * (focus === 'body' ? 0.5 : 0.2),
        w: b.width,
        h: b.height
      };
    } catch (e) {
      return null;
    }
  }

  /**
   * 把 stage 摆成「以 anchor 为中心缩放 scale，并整体平移 (dx, dy)」。
   *
   * PIXI 关系：world = position + (local - pivot) * scale。
   * 取 pivot = anchor、position = anchor + (dx, dy) 时，
   * 锚点处的世界坐标恰好平移 (dx, dy)，其余部分以锚点为中心缩放。
   *
   * 注：景别化之后放置改由 placeView() 负责，本函数不再被调用（保留备查）。
   */
  function placeStage(anchor, scale, dx, alpha, visible) {
    var s = getStage();
    if (!s) return;
    try {
      var ax = anchor ? anchor.x : 0;
      var ay = anchor ? anchor.y : 0;
      if (s.pivot) s.pivot.set(ax, ay);
      // 垂直方向：把脸部锚点放到视口约 38% 高度处，给上下都留出画面
      var viewH = window.innerHeight || 720;
      var dy = anchor ? (viewH * stageBase.yRatio - ay) : 0;
      s.position.set(ax + (dx || 0), ay + dy);
      if (s.scale) s.scale.set(scale, scale);
      if (alpha !== undefined) s.alpha = alpha;
      if (visible !== undefined) s.visible = visible;
    } catch (e) {
      console.warn('[DemoVNMotion] 舞台写入失败:', e);
    }
  }

  // ---------------------------------------------------------------- 景别定标

  /** 在单位变换下测量定标。调用前会 resetStage()。成功返回 true。 */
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

  /** 某景别的 stage 缩放值 k（W 返回 null）。 */
  function shotScale(name) {
    var sh = SHOTS[name];
    if (!sh || sh.hidden || !calib) return null;
    return sh.head * (window.innerHeight || 720) / calib.headPx;
  }

  /**
   * 放置 stage：眼线落在 (FACE_X·W + dx, eye·H)，以眼线为中心缩放 k。
   * alpha / visible 传 undefined 时保持不变。
   */
  var viewRot = 0;   // M5 荷兰角（弧度）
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
      console.warn('[DemoVNMotion] 舞台写入失败:', e);
    }
  }

  // ---------------------------------------------------------------- 表情

  /*
   * M9 表情表（逐个重新设计）。设计原则：
   *   · 眼皮只有三种状态：明确睁开（≥0.85）/ 有意义的柔和（0.6–0.75，必须配合眉毛或嘴说明「为什么半闭」）/ 明确闭上（0）。
   *     不再出现说不清的 0.3–0.5 半睁。
   *   · 每个表情都有一个「一眼能认出」的主特征（眉、眼、嘴里至少一个推到极值），其余部位只做支撑。
   *   · 笑眼（EyeSmile）和睁眼不混用：笑就笑弯，不笑就别半弯。
   *   · 张嘴只由口型或模型自带的嘴型开关负责，这里不写 MouthOpenY。
   */
  var EXPRESSION_PARAMS = {
    neutral: {
      // 平静：眼睛完全睁开，眉毛自然，嘴角微微上扬（不是死板的一字嘴）
      'ParamMouthForm': 0.15
    },
    laugh: {
      // 闭眼笑：主特征是 ＞＜ 开关；脸颊红、嘴角大幅上扬、眉毛抬起
      'ParamMouthForm': 1, 'ParamBrowLY': 0.6, 'ParamBrowRY': 0.6, 'ParamCheek': 0.5
    },
    happy: {
      // 开心：笑弯眼（0.85，眼神还在）+ 嘴角上扬 + 眉毛轻抬
      'ParamEyeLSmile': 0.85, 'ParamEyeRSmile': 0.85,
      'ParamMouthForm': 1,
      'ParamBrowLY': 0.45, 'ParamBrowRY': 0.45, 'ParamCheek': 0.25
    },
    surprised: {
      // 惊讶：主特征是瞪大的眼睛 + 高挑的眉毛；张嘴交给「齿口」开关
      'ParamEyeLOpen': 1.35, 'ParamEyeROpen': 1.35,
      'ParamBrowLY': 1, 'ParamBrowRY': 1, 'ParamBrowLForm': 0.4, 'ParamBrowRForm': 0.4
    },
    shy: {
      // 害羞：脸红是主特征；眼皮柔和（0.72）因为在躲视线——视线向下、头微低微歪，眉毛轻轻上提成八字
      'ParamCheek': 1, 'ParamAngleY': -8, 'ParamAngleZ': 6,
      'ParamEyeBallY': -0.55, 'ParamEyeBallX': 0.2,
      'ParamEyeLOpen': 0.72, 'ParamEyeROpen': 0.72,
      'ParamBrowLY': 0.2, 'ParamBrowRY': 0.2, 'ParamBrowLAngle': 0.4, 'ParamBrowRAngle': 0.4,
      'ParamMouthForm': 0.25
    },
    sad: {
      // 难过：主特征是八字眉（内侧上提）+ 下垂嘴角；眼皮 0.7 是因为低落、看着下方
      'ParamBrowLY': -0.3, 'ParamBrowRY': -0.3,
      'ParamBrowLAngle': 1, 'ParamBrowRAngle': 1,
      'ParamBrowLForm': -0.8, 'ParamBrowRForm': -0.8,
      'ParamMouthForm': -1,
      'ParamEyeLOpen': 0.7, 'ParamEyeROpen': 0.7, 'ParamEyeBallY': -0.45,
      'ParamAngleY': -10
    },
    pout: {
      // 嘟嘴：主特征是「生气嘟嘴」开关；眼睛完全睁开盯着你，眉毛压低一点
      'ParamMouthForm': -0.6, 'ParamBrowLY': -0.35, 'ParamBrowRY': -0.35,
      'ParamBrowLAngle': -0.4, 'ParamBrowRAngle': -0.4, 'ParamCheek': 0.45
    },
    speechless: {
      // 无语：主特征是「无语」开关（黑线眼）；嘴平、眉一高一低
      'ParamMouthForm': -0.3,
      'ParamBrowLY': -0.5, 'ParamBrowRY': 0.4
    },
    flustered: {
      // 慌张：瞪眼 + 高眉 + 脸红；张嘴交给「慌张嘴」开关；眼珠乱动由微表情负责
      'ParamEyeLOpen': 1.3, 'ParamEyeROpen': 1.3,
      'ParamBrowLY': 0.9, 'ParamBrowRY': 0.9, 'ParamBrowLAngle': 0.6, 'ParamBrowRAngle': 0.6,
      'ParamCheek': 0.7
    },
    sparkle: {
      // 期待：主特征是「星星眼」开关；眼睛睁大不笑弯（笑弯会把星星眼挡住）+ 嘴角上扬 + 眉毛抬
      'ParamEyeLOpen': 1.15, 'ParamEyeROpen': 1.15,
      'ParamMouthForm': 1,
      'ParamBrowLY': 0.7, 'ParamBrowRY': 0.7, 'ParamCheek': 0.3
    },
    afraid: {
      // 害怕：眉心上提内收（八字 + 上抬）+ 瞪大眼 + 嘴角向下；张嘴交给「慌张嘴」；视线略向下回避
      'ParamBrowLY': 0.7, 'ParamBrowRY': 0.7, 'ParamBrowLAngle': 1, 'ParamBrowRAngle': 1,
      'ParamBrowLForm': -0.7, 'ParamBrowRForm': -0.7,
      'ParamEyeLOpen': 1.25, 'ParamEyeROpen': 1.25, 'ParamEyeBallY': -0.15,
      'ParamMouthForm': -0.7, 'ParamAngleY': -5
    },
    tearful: {
      // 含泪：难过的眉（更强）+ 眼皮 0.65 + 视线向下 + 嘴角下压 + 脸颊发红（哭过）
      'ParamBrowLY': -0.1, 'ParamBrowRY': -0.1, 'ParamBrowLAngle': 1, 'ParamBrowRAngle': 1,
      'ParamBrowLForm': -1, 'ParamBrowRForm': -1,
      'ParamEyeLOpen': 0.65, 'ParamEyeROpen': 0.65, 'ParamEyeBallY': -0.5,
      'ParamMouthForm': -0.85, 'ParamCheek': 0.6, 'ParamAngleY': -10
    },
    determined: {
      // 坚定：眼睛完全睁开直视（眼珠居中）+ 眉毛压低成一字、略向内 + 嘴抿 + 下巴微抬
      'ParamBrowLY': -0.35, 'ParamBrowRY': -0.35, 'ParamBrowLAngle': -0.7, 'ParamBrowRAngle': -0.7,
      'ParamBrowLForm': 0.6, 'ParamBrowRForm': 0.6,
      'ParamMouthForm': -0.15, 'ParamAngleY': 4
    },
    tender: {
      // 温柔：轻笑眼（0.55，不完全弯）+ 嘴角上扬 + 头轻歪 + 淡淡脸红；眼皮保持睁开 0.9，让眼神在
      'ParamEyeLSmile': 0.55, 'ParamEyeRSmile': 0.55,
      'ParamEyeLOpen': 0.9, 'ParamEyeROpen': 0.9,
      'ParamMouthForm': 0.75, 'ParamBrowLY': 0.2, 'ParamBrowRY': 0.2,
      'ParamAngleZ': 5, 'ParamCheek': 0.3
    },
    smug: {
      // 得意：单边挑眉 + 右眼笑弯更多（坏笑的不对称）+ 嘴角上扬 + 头一歪下巴一抬
      'ParamEyeLSmile': 0.25, 'ParamEyeRSmile': 0.7,
      'ParamBrowLY': 0.75, 'ParamBrowRY': -0.25,
      'ParamMouthForm': 0.85, 'ParamAngleZ': -4, 'ParamAngleY': 3
    },
    lonely: {
      // 寂寞：眉内侧轻抬 + 视线落在下方远处 + 嘴角平 + 低头；眼皮 0.75 因为在出神
      'ParamBrowLY': -0.15, 'ParamBrowRY': -0.15, 'ParamBrowLAngle': 0.6, 'ParamBrowRAngle': 0.6,
      'ParamEyeLOpen': 0.75, 'ParamEyeROpen': 0.75,
      'ParamEyeBallX': -0.5, 'ParamEyeBallY': -0.45,
      'ParamMouthForm': -0.3, 'ParamAngleY': -8, 'ParamAngleX': -6
    },
    angry: {
      // 生气：倒八字眉压低（主特征）+ 瞪眼 + 「生气嘟嘴」开关 + 脸红
      'ParamBrowLY': -0.85, 'ParamBrowRY': -0.85, 'ParamBrowLAngle': -1, 'ParamBrowRAngle': -1,
      'ParamBrowLForm': 1, 'ParamBrowRForm': 1,
      'ParamEyeLOpen': 1.1, 'ParamEyeROpen': 1.1, 'ParamCheek': 0.5
    },
    embarrassed: {
      // 窘迫：脸红（主特征）+ 汗 + 眼睛睁开但视线躲向一边 + 八字眉 + 嘴角发僵
      'ParamCheek': 1, 'ParamEyeBallX': 0.55, 'ParamEyeBallY': -0.25,
      'ParamBrowLY': 0.35, 'ParamBrowRY': 0.35, 'ParamBrowLAngle': 0.6, 'ParamBrowRAngle': 0.6,
      'ParamMouthForm': -0.3, 'ParamAngleZ': 4
    },
    pained: {
      // 强忍：眉心紧皱（最强的八字 + 变形）+ 眼睛闭紧（0，明确地闭上，不是半闭）+ 嘴角紧抿下压
      'ParamBrowLY': -0.3, 'ParamBrowRY': -0.3, 'ParamBrowLAngle': 1, 'ParamBrowRAngle': 1,
      'ParamBrowLForm': -1, 'ParamBrowRForm': -1,
      'ParamEyeLOpen': 0, 'ParamEyeROpen': 0,
      'ParamMouthForm': -1, 'ParamAngleY': -6
    },
    sleepy: {
      // 犯困：主特征是模型的「半睁眼」开关（专门画的困眼，而不是把普通眼皮压到一半）+ 眉放松 + 头歪
      'ParamBrowLY': -0.2, 'ParamBrowRY': -0.2, 'ParamAngleZ': 7, 'ParamMouthForm': 0.1
    },
    dizzy: {
      // 头晕：「晕晕眼」开关 + 头歪 + 嘴角松
      'ParamAngleZ': 10, 'ParamMouthForm': -0.3, 'ParamBrowLAngle': 0.4, 'ParamBrowRAngle': 0.4
    },
    awkward: {
      // 尴尬：「省略号」开关 + 汗意 + 眉一高一低 + 视线飘开 + 嘴角发僵；眼睛保持睁开
      'ParamBrowLY': 0.3, 'ParamBrowRY': -0.3, 'ParamMouthForm': -0.4,
      'ParamEyeBallX': 0.45, 'ParamEyeBallY': 0.1
    },
    thinking: {
      // 思考：视线看向上方一侧（主特征）+ 眉一高一低 + 嘴平 + 头一歪
      'ParamEyeBallX': 0.55, 'ParamEyeBallY': 0.65, 'ParamBrowLY': 0.45, 'ParamBrowRY': -0.1,
      'ParamMouthForm': -0.1, 'ParamAngleZ': -6, 'ParamAngleX': 6
    }
  };

  /** M5：表情附带的点缀开关（汗、省略号、半睁眼、晕晕眼），随表情一起淡入淡出。 */
  var EXPRESSION_ACCENT = {
    afraid: 'sweat', embarrassed: 'sweat', awkward: 'dots', sleepy: 'halfeye', dizzy: 'dizzy'
  };

  /**
   * 表情额外叠加的原生 exp3（F5）。同一时刻只能有一个瞬时表情，新的顶掉旧的。
   * 注意 exp3 只提供「眼睛/嘴型」这一层，脸的朝向与红晕仍由参数表负责，
   * 所以这里允许两者叠加，不互斥。
   */
  var EXPRESSION_EXP3 = {
    laugh: 'expressions/by.exp3.json',     // ＞＜ 闭眼笑
    sparkle: 'expressions/xxy.exp3.json',  // 星星眼
    speechless: 'expressions/wuyu.exp3.json',
    pout: 'expressions/z3.exp3.json',
    flustered: 'expressions/z2.exp3.json',
    surprised: 'expressions/z1.exp3.json',
    angry: 'expressions/z3.exp3.json',      // 生气嘟嘴
    afraid: 'expressions/z2.exp3.json'      // 慌张嘴
  };

  /** 原生 exp3 手势。 */
  var GESTURE_EXP3 = {
    wave_r: 'expressions/syhs.exp3.json',
    wave_l: 'expressions/szhs.exp3.json',
    heart: 'expressions/sbx.exp3.json',
    cover_mouth: 'expressions/swz.exp3.json'
  };
  // 注：han（流汗）没有在 model3 里登记，使用会报 warning，故不提供（F5）。

  /**
   * M5：exp3 文件里只有一个「开关参数 = 1, Blend: Add」（例如 by → Param66 ＞＜眼）。
   * 引擎的 playExpression 会先 clearExpression 再硬切，表现为「卡一下才变」。
   * 改为直接在姿态层里把开关参数从 0 渐变到 1（旧开关同时 1→0），和面部参数一起交叉淡化，
   * 全程无清空帧。映射来自 yui-sister/expressions/*.exp3.json（已逐个核对）。
   */
  var EXP3_PARAM = {
    'expressions/by.exp3.json': 'Param66',    // ＞＜
    'expressions/xxy.exp3.json': 'Param68',   // 星星眼
    'expressions/wuyu.exp3.json': 'Param67',  // 无语
    'expressions/z1.exp3.json': 'Param71',    // 齿口
    'expressions/z2.exp3.json': 'Param72',    // 慌张嘴
    'expressions/z3.exp3.json': 'Param78',    // 生气嘟嘴
    'expressions/yyy.exp3.json': 'Param73',   // 眩晕眼
    'expressions/sbx.exp3.json': 'Param74',   // 比心
    'expressions/swz.exp3.json': 'Param76',   // 捂嘴
    'expressions/syhs.exp3.json': 'Param75',  // 右挥手
    'expressions/szhs.exp3.json': 'Param77'   // 左挥手
  };
  /** 模型里全部的表情 / 手势 / 点缀开关（cdi3 核对）：VN 模式下统一由表情层控制。 */
  var ALL_SWITCHES = ['Param66', 'Param67', 'Param68', 'Param69', 'Param70', 'Param71', 'Param72',
    'Param73', 'Param74', 'Param75', 'Param76', 'Param77', 'Param78', 'Param86'];
  /** 额外的「点缀」开关（模型自带、未登记为 exp3，但参数存在）：汗、省略号、半睁眼。 */
  var ACCENT_PARAM = { sweat: 'Param69', dots: 'Param70', halfeye: 'Param86', dizzy: 'Param73' };

  // 开关层：参数名 -> 当前值（0..1），由 poseApply 每帧写入；独立于 trail，不受表情权重影响
  var switchVals = Object.create(null);
  var switchTarget = Object.create(null);   // 'face' | 'hand' | 'accent' -> 参数名
  var switchTweens = Object.create(null);

  function fadeSwitch(slot, param, ms) {
    var dur = (ms === undefined) ? 320 : ms;
    var old = switchTarget[slot] || null;
    if (old === param) return Promise.resolve(true);
    switchTarget[slot] = param || null;
    if (switchTweens[slot]) switchTweens[slot].cancelled = true;
    var token = { cancelled: false };
    switchTweens[slot] = token;
    var fromOld = old ? (switchVals[old] || 0) : 0;
    var fromNew = param ? (switchVals[param] || 0) : 0;
    installPose();
    // 不进共享 tween 池：舞台动作（shot/enter）会 stopTweens()，开关不能被它打断停在半途
    return new Promise(function (resolve) {
      var t0 = now();
      function step() {
        if (token.cancelled) { resolve(false); return; }
        var p = dur > 0 ? clamp01((now() - t0) / dur) : 1;
        var e = easeInOutSine(p);
        if (old) switchVals[old] = lerp(fromOld, 0, e);
        if (param) switchVals[param] = lerp(fromNew, 1, e);
        if (p >= 1) {
          if (old && !switchVals[old]) delete switchVals[old];
          resolve(true);
          return;
        }
        requestAnimationFrame(step);
      }
      if (dur <= 0) step(); else requestAnimationFrame(step);
    });
  }

  function clearSwitches() {
    for (var k in switchTweens) if (switchTweens[k]) switchTweens[k].cancelled = true;
    for (var a in switchVals) delete switchVals[a];
    for (var b in switchTarget) delete switchTarget[b];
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
      try { g.clearExpression(); } catch (e) { /* 忽略 */ }
    }
  }

  // ---------------------------------------------------------------- 探头姿态

  /**
   * F7：这个模型上 AngleX=10 几乎看不出，
   * AngleZ=30 + BodyAngleZ=10 才构成明显的歪头。
   *
   * dir 的语义是「朝画面哪一侧探身」：
   *   left  向画面左侧倾身，头向左歪，从左侧探进来
   *   right 向画面右侧倾身，头向右歪，从右侧探进来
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

  // ---------------------------------------------------------------- 舞台守卫

  /**
   * 舞台类方法（出场/退场/探头/镜头）必须先进入 VN 模式。
   *
   * 未 begin() 时以 false 短路，避免在演示页的日常状态下把模型移出画面 ——
   * 这是 M5 验收提到的小问题④在运动层侧的可修部分。
   * 表情、手势、歪头、眨眼只写参数，不碰 stage，因此不受此守卫限制。
   */
  function requireStaging(what) {
    if (started && getStage()) return true;
    if (!started) {
      console.log('[DemoVNMotion] ' + what + ' 已忽略：尚未进入 VN 模式（请先调用 begin()）');
    }
    return false;
  }

  // ---------------------------------------------------------------- API

  var api = {};

  /** 等待 live2dManager.currentModel 可用；就绪后派发 demovnmotion:ready。 */
  api.ready = function () {
    return new Promise(function (resolve) {
      if (getManager()) { resolve(true); return; }
      var waited = 0;
      var step = 120;
      var timer = setInterval(function () {
        if (getManager()) {
          clearInterval(timer);
          try { window.dispatchEvent(new Event('demovnmotion:ready')); } catch (e) { /* 忽略 */ }
          resolve(true);
          return;
        }
        waited += step;
        if (waited >= MANAGER_WAIT_MS) { clearInterval(timer); resolve(false); }
      }, step);
    });
  };

  /** 进入 VN 模式：关鼠标跟踪、装姿态钩子、构图到 62%。 */
  api.begin = function () {
    return api.ready().then(function (ok) {
      if (!ok) return false;
      var g = getManager();
      if (!getStage()) return false;

      try {
        // 只在没有会话持有原值时捕获一次。
        // 重播时 reset() 已把原值还原回引擎，这里的当前值就等于用户原值；
        // 即使中间出现异常路径，也不会用被改过的值覆盖真正的原值。
        if (mouseTrackingOriginal === null && typeof g.isMouseTrackingEnabled === 'function') {
          mouseTrackingOriginal = g.isMouseTrackingEnabled();
        }
        if (typeof g.setMouseTrackingEnabled === 'function') g.setMouseTrackingEnabled(false);
      } catch (e) { /* 忽略 */ }

      installPose();
      // M9：face rig 从模型当前的脸起步（不跳），再追到中性
      try {
        var core0 = getCore();
        if (core0) FACE_KEYS.forEach(function (k) {
          var v0 = core0.getParameterValueById(FACE[k]);
          rig.x[k] = (typeof v0 === 'number' && isFinite(v0)) ? v0 : (FACE_NEUTRAL[k] || 0);
          rig.v[k] = 0;
        });
      } catch (e0) { /* 忽略 */ }
      rigTargets({}, now());
      blinkPlan.next = now() + 1200; blinkPlan.t0 = -1;
      setFaceOwn(1, 400);

      // 景别定标 + 直接以 MS 落位（F13）
      calibrate();
      placeView(shotScale('MS'), SHOTS.MS.eye, 0, 1, true);

      started = true;
      currentExpression = null;
      currentGesture = null;
      currentPeek = null;
      currentShot = 'MS';
      shotBeforePeek = null;
      return true;
    }).catch(function (e) {
      console.warn('[DemoVNMotion] begin 失败:', e);
      return false;
    });
  };

  /**
   * 退出 VN 模式并恢复鼠标跟踪。
   *
   * 注意 reset() 是「瞬间回到引擎原始状态」（重播用），会立刻跳回画面最右侧。
   * 正常收场应该用 end()：先把 stage 平滑淡出，再走 reset()，观众看不出跳变。
   * 鼠标跟踪的还原由 reset() 负责，这里不再重复处理，避免两条路径各写一份。
   */
  api.end = function () {
    var g = window.live2dManager;
    var s = getStage();
    var canAnimate = !!(g && s && s.alpha !== undefined);

    var p = canAnimate
      ? tween(420, function (t) {
          try { s.alpha = lerp(s.alpha, 0, t); } catch (e) { /* 忽略 */ }
        }).then(function () { return api.reset(); })
      : api.reset();

    return p.then(function () {
      started = false;
      return true;
    });
  };

  /** 恢复用户的原始鼠标跟踪设置；没有会话持有原值时不动。 */
  function restoreMouseTracking() {
    var g = window.live2dManager;
    try {
      if (g && typeof g.setMouseTrackingEnabled === 'function'
          && mouseTrackingOriginal !== null) {
        g.setMouseTrackingEnabled(mouseTrackingOriginal);
      }
    } catch (e) { /* 忽略 */ }
    mouseTrackingOriginal = null;
  }

  /**
   * 同步复位：清钩子、清表情、stage 回单位变换、alpha=1、停所有 tween。
   *
   * 同时把鼠标跟踪还原成用户原值：这是重播路径（resetPlayback → begin）上
   * 唯一的还原点。还原后原值清空，下一次 begin 会重新从引擎捕获（此时正是
   * 用户原值），因此重播任意多次都不会丢失或累积错误。
   */
  api.reset = function () {
    stopTweens();
    clearTrail();
    currentExpression = null;
    currentGesture = null;
    currentPeek = null;
    started = false;

    uninstallPose();
    setFaceOwn(0, 0);
    clearSwitches();
    clearExp3();
    resetStage();
    restoreMouseTracking();

    stageBase.anchor = null;
    stageBase.dx = 0;
    viewRot = 0;
    if (shakeToken) { shakeToken.cancelled = true; shakeToken = null; }

    // 景别状态（F13）
    calib = null;
    currentShot = null;
    shotBeforePeek = null;
    view.eye = 0;
    view.dx = 0;
    return Promise.resolve(true);
  };

  /** 从画外滑入，末端回弹。shot 指定落位景别（默认 MS；W 或未知值按 MS）。 */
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
      // 从画外滑入：起点把立绘整体推到屏幕之外
      var dx0 = (from === 'left' ? -1 : 1) * 0.95 * viewW;

      placeView(k, eye, dx0, 0, true);

      return tween(duration, function (p) {
        try {
          placeView(k, eye, lerp(dx0, 0, p), clamp01(p / 0.4), true);
        } catch (e) { /* 忽略 */ }
      }, function () {
        currentShot = shotName;
      }, function (t) { return easeOutBack(t, overshoot); });
    }).catch(function (e) {
      console.warn('[DemoVNMotion] enter 失败:', e);
      return false;
    });
  };

  /** 后退并淡出（B9：「后退半步」用缩小表达比平移更像后退）。 */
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

      // scale 是相对当前景别的倍数（F13 语义变更），不是绝对缩放值
      var k0 = s.scale ? s.scale.x : 1;
      var k1 = k0 * relScale;
      var eye0 = view.eye;
      var dx0 = view.dx;
      var alpha0 = (s.alpha === undefined) ? 1 : s.alpha;

      return tween(duration, function (p) {
        try {
          placeView(lerp(k0, k1, p), eye0, dx0 + dx * p, lerp(alpha0, 0, p));
        } catch (e) { /* 忽略 */ }
      }, function () {
        // 退场结束保持透明，避免闪回；变换留给 reset() 收拾
        try { s.visible = false; } catch (e) { /* 忽略 */ }
        currentShot = 'W';
      }, easeInCubic);
    }).catch(function (e) {
      console.warn('[DemoVNMotion] exit 失败:', e);
      return false;
    });
  };

  /**
   * 探头。
   *   front：原地前倾
   *   left/right：侧身探头，默认从画外滑进来（slide:false 则原地侧身）
   *
   * 目标景别 T 的确定顺序（F13）：
   *   1. opts.shot
   *   2. 旧参数 push 换算：≥1.4 → CU，≥1.15 → MCU，否则 MS
   *   3. 保持 currentShot（为 W 或 null 时用 MS）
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

      // ---- 确定目标景别 ----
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

      // ---- 起点：侧探从画外，其余从当前 ----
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
        } catch (e) { /* 忽略 */ }
      }, function () {
        currentShot = target;
      });

      return Promise.all([pPose, pCam]).then(function () { return true; });
    }).catch(function (e) {
      console.warn('[DemoVNMotion] peek 失败:', e);
      return false;
    });
  };

  /**
   * 回到某景别：姿态淡出，舞台回到该景别的位置。
   * 目标景别 T 依次取 opts.shot、shotBeforePeek、'MS'。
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
        } catch (e) { /* 忽略 */ }
      }, function () {
        placeView(kT, eyeT, 0, 1, true);
        currentShot = target;
        shotBeforePeek = null;
      });

      return Promise.all([pPose, pCam]).then(function () { return true; });
    }).catch(function (e) {
      console.warn('[DemoVNMotion] unpeek 失败:', e);
      return false;
    });
  };

  /**
   * 切换到某个表情。参数表立即生效；laugh / sparkle 额外叠一个原生 exp3。
   * 未知名字安全返回 false，不抛异常。
   */
  api.expression = function (name, opts) {
    opts = opts || {};
    var duration = (opts.duration === undefined) ? 380 : opts.duration;

    return api.ready().then(function (ok) {
      if (!ok) return false;
      if (EXPRESSION_PARAMS[name] === undefined) return false;
      if (!trailWeight) installPose(); // reset 后再次使用表情时把钩子装回来

      var params = EXPRESSION_PARAMS[name];
      var exp3 = EXPRESSION_EXP3[name];

      currentExpression = name;

      // 与参数渐变同时开始切换 exp3，而不是等渐变结束后再硬切：
      // 旧表情随渐变淡出，新表情随渐变淡入，中间不再有停顿或跳变
      // M9：分段过渡——眼睛先「换一口气」（大幅变化时快速眨一下 / 小变化时只柔化），
      // 然后眉毛先到、眼睛跟上、嘴最后到；每个部位用自己的弹簧，所以中间态是连贯的「表情在形成」，
      // 不是所有参数一起线性混合出来的四不像。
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
      console.warn('[DemoVNMotion] expression 失败:', e);
      return false;
    });
  };

  /** 原生手势（exp3）。none 清掉当前瞬时表情。 */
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

  /** 歪头：写 AngleZ，联动 BodyAngleZ（1/4）。 */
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
   * 连续眨眼。走姿态覆盖的眼睛乘系数，不用 SDK 的 blink，
   * 这样和表情同时存在也不会互相打架。
   */
  api.blink = function (opts) {
    opts = opts || {};
    var times = (opts.times === undefined) ? 2 : opts.times;
    var interval = (opts.interval === undefined) ? 220 : opts.interval;
    var closeMs = (opts.duration === undefined) ? 110 : opts.duration;

    return api.ready().then(function (ok) {
      if (!ok) return false;
      if (!getCore()) return false;
      if (!trailWeight) installPose();

      var seq = Promise.resolve();
      var saved = {
        l: trailTargets['ParamEyeLOpen'] || 1,
        r: trailTargets['ParamEyeROpen'] || 1
      };

      if (faceOwn > 0.001) {
        // M9：演出模式下眼睛归 face rig：用「眨眼拍」实现，闭得完整、睁得自然
        var seqR = Promise.resolve();
        for (var bi = 0; bi < times; bi++) {
          seqR = seqR.then(function () {
            forcedBlink = { t0: now(), dur: Math.max(200, closeMs * 2.4) };
            return sleep(Math.max(200, closeMs * 2.4) + interval);
          });
        }
        return seqR.then(function () { return true; });
      }

      function one() {
        // 睁眼系数 1 -> 0 -> 1
        return tween(closeMs, function (p) {
          var k = (p < 0.5) ? (1 - p * 2) : ((p - 0.5) * 2);
          trailTargets['ParamEyeLOpen'] = k;
          trailTargets['ParamEyeROpen'] = k;
        }).then(function () {
          trailTargets['ParamEyeLOpen'] = saved.l;
          trailTargets['ParamEyeROpen'] = saved.r;
          if (saved.l === 1) delete trailTargets['ParamEyeLOpen'];
          if (saved.r === 1) delete trailTargets['ParamEyeROpen'];
          return sleep(interval);
        });
      }

      for (var i = 0; i < times; i++) seq = seq.then(one);
      return seq.then(function () { return true; });
    }).catch(function () { return false; });
  };

  /**
   * 镜头兼容层（旧剧本可能仍在用，新剧本禁止使用 camera）。
   *
   * 有 opts.shot 时等同于 shot(opts.shot)。否则把 scale 视为**相对 MS 的倍数**，
   * 以眼线为锚点缩放；focus 参数忽略（保留签名以兼容旧调用）。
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
        } catch (e) { /* 忽略 */ }
      }, function () {
        currentShot = (target === 1) ? 'MS' : null;
      });
    }).catch(function () { return false; });
  };

  /**
   * 切换景别（F13）。name 取 'W' | 'MS' | 'MCU' | 'CU'。
   *
   * 可见景别：duration 内把 scale 与 eye 从当前值插值到目标值，dx 归零，
   *           easeOutCubic，**不改 alpha / visible**。
   * 'W'：duration 内把 alpha 淡到 0，结束时 visible = false，不改缩放和位置。
   * 未知名称返回 false。永不 reject。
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

      // ---- W：空镜，隐去角色 ----
      if (sh.hidden) {
        var duration = (opts.duration === undefined) ? 600 : opts.duration;
        var a0 = (s.alpha === undefined) ? 1 : s.alpha;
        return tween(duration, function (p) {
          try { s.alpha = lerp(a0, 0, p); } catch (e) { /* 忽略 */ }
        }, function () {
          try { s.visible = false; } catch (e) { /* 忽略 */ }
          currentShot = 'W';
        });
      }

      // ---- 可见景别 ----
      var dur = (opts.duration === undefined) ? 350 : opts.duration;
      var k1 = shotScale(name);
      if (k1 === null) return false;
      // M6：dy 为眼线的纵向偏移（屏高比例，正 = 人物下移，镜头上摇；负 = 人物上移，镜头下摇）
      var eye1 = sh.eye + (Number(opts.dy) || 0);
      var k0 = s.scale ? s.scale.x : 1;
      var eye0 = view.eye;
      var dx0 = view.dx;
      // M5：dx 为屏宽比例的构图偏移（负 = 人物偏左，给右侧留白）；未给时回到正中槽位
      var dx1 = (opts.dx === undefined) ? 0 : Number(opts.dx) * (window.innerWidth || 1280);
      var ease = EASINGS[opts.ease] || null;
      try { if (!s.visible) { s.visible = true; s.alpha = 1; } } catch (e0) { /* 忽略 */ }

      return tween(dur, function (p) {
        try {
          placeView(lerp(k0, k1, p), lerp(eye0, eye1, p), lerp(dx0, dx1, p));
        } catch (e) { /* 忽略 */ }
      }, function () {
        currentShot = name;
      }, ease);
    }).catch(function (e) {
      console.warn('[DemoVNMotion] shot 失败:', e);
      return false;
    });
  };

  // ---------------------------------------------------------------- M5 运镜扩展
  var EASINGS = {
    linear: function (t) { return t; },
    in: easeInCubic,
    out: easeOutCubic,
    inout: easeInOutSine,
    slow: function (t) { return t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2; },
    // M6：回弹 / 弹性 / 落地弹跳
    back: function (t) { var c1 = 1.70158, c3 = c1 + 1; return 1 + c3 * Math.pow(t - 1, 3) + c1 * Math.pow(t - 1, 2); },
    elastic: function (t) { if (t === 0 || t === 1) return t; return Math.pow(2, -10 * t) * Math.sin((t * 10 - 0.75) * (2 * Math.PI) / 3) + 1; },
    bounce: function (t) { var n = 7.5625, d = 2.75; if (t < 1 / d) return n * t * t; if (t < 2 / d) return n * (t -= 1.5 / d) * t + 0.75; if (t < 2.5 / d) return n * (t -= 2.25 / d) * t + 0.9375; return n * (t -= 2.625 / d) * t + 0.984375; }
  };
  api.easings = function () { return Object.keys(EASINGS); };

  /** 荷兰角：画面倾斜 deg 度（0 = 回正）。用于失衡、恐惧、错乱。 */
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
   * 手持晃动：在当前构图上叠加 duration 毫秒的低频抖动（不进 tween 池，不打断其他动画）。
   * amp 为屏高比例（0.004 约 3px）。用于紧张、心跳、奔跑后的喘息。
   */
  var shakeToken = null;
  api.handheld = function (opts) {
    opts = opts || {};
    var ms = (opts.duration === undefined) ? 1200 : opts.duration;
    var amp = (opts.amp === undefined) ? 0.004 : opts.amp;
    return api.ready().then(function (ok) {
      if (!ok || !requireStaging('handheld') || !calib) return false;
      if (shakeToken) shakeToken.cancelled = true;
      var token = { cancelled: false }; shakeToken = token;
      var s = getStage();
      var t0 = now();
      return new Promise(function (resolve) {
        function step() {
          if (token.cancelled || !s) { resolve(false); return; }
          var H = window.innerHeight || 720, W = window.innerWidth || 1280;
          var t = now() - t0, p = clamp01(t / ms);
          var fade = Math.sin(Math.PI * p);           // 起止都平滑，不会突然停
          var ox = (Math.sin(t / 97) + Math.sin(t / 53) * 0.5) * amp * H * fade;
          var oy = (Math.cos(t / 83) + Math.sin(t / 41) * 0.5) * amp * H * fade;
          try { s.position.set(FACE_X * W + view.dx + ox, view.eye * H + oy); } catch (e) { /* 忽略 */ }
          if (p >= 1) { resolve(true); return; }
          requestAnimationFrame(step);
        }
        requestAnimationFrame(step);
      });
    }).catch(function () { return false; });
  };

  /**
   * 缓慢漂移（呼吸镜头）：在 duration 内把当前景别再推/拉 amount（相对缩放，0.04 = 4%）。
   * 用于长台词、沉默、回忆，让画面「活着」而不是定格。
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
   * 后缩：人物向后退半步（缩小 + 微下沉 + 身体后仰参数），用于害怕、被吓到、想逃。
   * 与镜头后拉不同：镜头不动，是「人」在退。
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

  /** 点缀开关：sweat 汗 / dots 省略号 / halfeye 半睁眼 / dizzy 晕晕眼；on=false 淡出。 */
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
   * 报告当前画面的几何信息（屏幕比例），供验收脚本读取。
   * 未 begin 或没有定标时返回 null。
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

  /** 可选：直接播放 SDK 动作组。剧本默认不使用（F2）。 */
  api.motion = function (group) {
    return api.ready().then(function (ok) {
      if (!ok) return false;
      var g = window.live2dManager;
      if (!g || typeof g.playMotion !== 'function') return false;
      try {
        if (typeof g.stopAllMotions === 'function') g.stopAllMotions();
      } catch (e) { /* 忽略 */ }
      return Promise.resolve(g.playMotion(group)).then(
        function (r) { return r !== false; },
        function () { return false; }
      );
    }).catch(function () { return false; });
  };

  /** M9：演出中身体动作的幅度（0..1，默认按参数 0.55–0.7） */
  api.bodyAmplitude = function (k) {
    if (typeof k === 'number') BODY_PARAMS.forEach(function (id) { BODY_AMP[id] = Math.max(0, Math.min(1, k)); });
    return BODY_AMP;
  };

  /** M9：face rig 状态（验收脚本用） */
  api.faceRig = function () {
    var o = {};
    FACE_KEYS.forEach(function (k) { o[k] = { x: +rig.x[k].toFixed(3), t: rig.t[k] }; });
    return { on: faceOwn > 0.5, profile: rigProfile, ch: o };
  };

  /** M8：说话时让出嘴巴（vn-voice 调用）；结束后恢复表情层对嘴的控制 */
  api.yieldMouth = function (on) { mouthYielded = !!on; };

  /** M5：可用表情名（导演层与界面用来校验） */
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
   * 引擎在 resize 时会重算模型的 x/y/scale（F8），所以构图位移必须按新视口重算。
   * 动画进行中不打断，交给动画自己收尾。
   */
  /**
   * resize 后重算构图。
   *
   * 必须延后执行：resize 事件触发时，PIXI 的 renderer 分辨率与引擎的模型重排
   * （F8：引擎会重算模型 x/y/scale）都还没落地，此时 getBounds() 读到的仍是旧
   * 变换，会算出错误的 dx，导致构图漂移（实测 0.62 → 0.40）。
   * 用 rAF 等到下一帧渲染完再测，读到的才是重排后的真实坐标。
   */
  var resizeTimer = null;

  function rescheduleForResize() {
    if (!started) return;
    if (!getStage()) return;
    if (resizeTimer) clearTimeout(resizeTimer);
    // 双保险：rAF 等渲染帧，再加一个小延时吸收引擎的防抖重排
    resizeTimer = setTimeout(function () {
      resizeTimer = null;
      if (!started) return;
      // 动画进行中不打断，交给动画自身收尾
      if (activeTweens.length > 0) return;
      requestAnimationFrame(function () {
        if (!started || !getStage() || activeTweens.length > 0) return;
        // 引擎已按新视口重排模型坐标，必须重新定标（F13）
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

  // 若模型此刻已就绪，补发一次 ready，避免监听方错过。
  if (getManager()) {
    setTimeout(function () {
      try { window.dispatchEvent(new Event('demovnmotion:ready')); } catch (e) { /* 忽略 */ }
    }, 0);
  }
})();
