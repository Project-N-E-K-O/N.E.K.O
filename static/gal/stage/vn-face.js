/*!
 * vn-face.js — 说话时的「脸」（M17）
 *
 * 真人说话时脸不只是嘴在动。这里按语音的节奏，在表情层之上叠很小的「说话附加动作」：
 *   · 重音（音量突起的字）：眉毛轻抬一下 + 头轻点一下（像在强调）
 *   · 句尾最后一个字：头轻轻收一点、眼睛微眯（说完的放松）
 *   · 长句中间换气：一次自然眨眼（真人在停顿处眨眼）
 *   · 大开口（a/o）时：脸颊和下巴随嘴微动（ParamAngleY 下沉一点、ParamCheek 微升），嘴不再像贴上去的
 *   · i/e（咧嘴）时：笑眼微微带一点（ParamEyeL/RSmile），表情更活
 * 全部是「相对表情的增量」，幅度很小，说完 300ms 淡出，不会改掉当前表情。
 * 优先级 55：在表情层(50)之后叠加，在口型嘴形(60)之前。
 *
 * 对外：window.DemoVNFace = { start(track, duration), drive(frame), end(), state() }
 */
(function () {
  'use strict';

  var OWNER = 'demo_vn_face';
  var active = false, held = false;
  var w = 0;                 // 整体权重（说话淡入淡出）
  var add = { browY: 0, angY: 0, angX: 0, angZ: 0, cheek: 0, smile: 0, eyeOpen: 0 };
  var goal = { browY: 0, angY: 0, angX: 0, angZ: 0, cheek: 0, smile: 0, eyeOpen: 0 };
  var rmsAvg = 0, lastAccent = -1, lastWordIdx = -1, blinkAt = -1, sway = 0;
  var stats = { accents: 0, blinks: 0 };
  var raf = 0, lastT = 0;

  function mgr() { return window.live2dManager || null; }
  function clamp(x, a, b) { return Math.max(a, Math.min(b, x)); }

  function install() {
    var m = mgr();
    if (!m || held || typeof m.setTemporaryPoseOverride !== 'function') return;
    held = true;
    m.setTemporaryPoseOverride(OWNER, function (cm) {
      if (w <= 0.001) return;
      function addTo(id, v, lo, hi) {
        try {
          var cur = cm.getParameterValueById(id) || 0;
          cm.setParameterValueById(id, clamp(cur + v * w, lo, hi));
        } catch (e) { /* 参数不存在则跳过 */ }
      }
      addTo('ParamBrowLY', add.browY, -1, 1); addTo('ParamBrowRY', add.browY, -1, 1);
      addTo('ParamAngleY', add.angY, -30, 30);
      addTo('ParamAngleX', add.angX, -30, 30);
      addTo('ParamAngleZ', add.angZ, -30, 30);
      addTo('ParamCheek', add.cheek, 0, 1);
      addTo('ParamEyeLSmile', add.smile, 0, 1); addTo('ParamEyeRSmile', add.smile, 0, 1);
      if (add.eyeOpen) { addTo('ParamEyeLOpen', add.eyeOpen, 0, 1.2); addTo('ParamEyeROpen', add.eyeOpen, 0, 1.2); }
    }, { priority: 55 });
  }
  function uninstall() {
    var m = mgr();
    if (!held || !m) return;
    held = false;
    try { m.clearTemporaryPoseOverride(OWNER); } catch (e) { /* 忽略 */ }
  }

  // 独立的平滑循环（drive 只更新目标；这里每帧把实际值追过去，说完继续淡出）
  function loop(ts) {
    var dt = lastT ? Math.min(0.05, (ts - lastT) / 1000) : 0.016;
    lastT = ts;
    w += ((active ? 1 : 0) - w) * Math.min(1, dt * (active ? 10 : 4));
    for (var k in add) {
      var rate = k === 'eyeOpen' ? 30 : (k === 'browY' ? 14 : 8);
      add[k] += (goal[k] - add[k]) * Math.min(1, dt * rate);
      // 目标自己衰减回 0（重音是一下就过去的）
      goal[k] *= Math.max(0, 1 - dt * (k === 'eyeOpen' ? 0 : 3.5));
    }
    if (blinkAt >= 0) {   // 眨眼：120ms 闭 → 120ms 开
      var e = ts - blinkAt;
      goal.eyeOpen = e < 120 ? -0.95 * (e / 120) : (e < 240 ? -0.95 * (1 - (e - 120) / 120) : 0);
      if (e >= 240) blinkAt = -1;
    }
    if (!active && w < 0.01) { w = 0; uninstall(); raf = 0; lastT = 0; return; }
    raf = requestAnimationFrame(loop);
  }

  function start(track) {
    active = true;
    rmsAvg = 0; lastAccent = -1; lastWordIdx = -1; sway = (Math.random() - 0.5) * 2;
    install();
    if (!raf) raf = requestAnimationFrame(loop);
  }

  function end() {
    active = false;
    for (var k in goal) goal[k] = 0;
  }

  /** 每帧由 vn-voice 调：{ level 开口, rms 音量, sh 当前口型, t 秒, track } */
  function drive(f) {
    if (!active) return;
    var rms = f.rms || 0, sh = f.sh;
    rmsAvg = rmsAvg ? rmsAvg * 0.96 + rms * 0.04 : rms;
    var z = sh && sh.z;
    var idx = z && f.track ? f.track.indexOf(z) : -1;

    // ① 重音：进入一个新字、且这个字比平均响 40% 以上 → 眉毛一抬、头一点（同一句至少隔 0.6 秒）
    if (idx >= 0 && idx !== lastWordIdx) {
      lastWordIdx = idx;
      if (rms > rmsAvg * 1.4 && f.t - lastAccent > 0.6) {
        lastAccent = f.t; stats.accents++;
        goal.browY = 0.35;
        goal.angY = -2.2;               // 头往下点
        goal.angX = sway * 1.2;         // 带一点点侧向，每句方向随机
      }
    }
    // ② 大开口时：下巴 / 脸颊随嘴（a、o）；咧嘴（i、e）时眼睛带笑
    if (z) {
      var big = (z.v === 'a' || z.v === 'o') ? f.level : 0;
      goal.angY = Math.min(goal.angY, -1.2 * big);
      goal.cheek = Math.max(goal.cheek, 0.12 * big);
      var wide = (z.v === 'i' || z.v === 'e' || z.v2 === 'i') ? f.level : 0;
      goal.smile = Math.max(goal.smile, 0.18 * wide);
      // ③ 句尾最后一个字的后半段：头轻收、眼微眯
      if (z.last && sh.p > 0.5) { goal.angY = Math.min(goal.angY, -1.5); goal.smile = Math.max(goal.smile, 0.12); }
    }
    // ④ 换气停顿（rest）里眨一次眼（一句话最多一次，且不在开头 0.8 秒）
    if (sh && sh.rest && blinkAt < 0 && !drive._blinked) {
      drive._blinked = true; blinkAt = performance.now(); stats.blinks++;
    }
  }

  var _start = start;
  start = function (track, dur) { drive._blinked = false; _start(track, dur); };

  window.DemoVNFace = {
    start: function (t, d) { start(t, d); },
    drive: drive,
    end: end,
    state: function () { return { active: active, w: +w.toFixed(2), add: JSON.parse(JSON.stringify(add)), stats: stats }; }
  };
})();
