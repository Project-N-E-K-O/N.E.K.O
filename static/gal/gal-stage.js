/*!
 * gal-stage.js — 小剧场 GAL v0.01：桌面上的她按原来小剧场的规则走位、表情、动作
 *
 * 直接复用原小剧场（「互动剧场」外置演出 vn-actor-stage.js）的那一套，同一批模块原样搬进来（static/gal/stage/）：
 *   DemoVNMotion（出场 / 退场 / 景别 / 表情）、DemoVNStaging（16 种出场方式）、DemoVNActions（动作库）、
 *   DemoVNDirector（情绪判断 / 场景环境）、DemoVNStageFX（天气粒子 / 滤镜 / 转场）、DemoVNExprAdapt（跨模型表情）。
 * 规则和原来一样：
 *   · 换场：她先退场 → 背景换 → 第一句话时按场景氛围挑一种出场方式进场；
 *   · 每句台词按情绪换表情；括号里的动作匹配动作库去演（全身 / 互动动作立绘做不到的，交给 CG）；
 *   · 结局：退场 + 转场。
 * 只改了一处：立绘不是演示页里的那个，就是主程序桌面上的她（window.live2dManager 的当前模型）。
 * 演完 / 结束：DemoVNMotion.end() 把舞台变换还原，她回到桌面原来的位置，鼠标跟随照旧。
 *
 * 事件来自 gal-curtain.js（neko:gal-stage-*），只在有她的窗口里跑。
 */
(function (global) {
  'use strict';
  if (global.nekoGalStage || !document.getElementById('live2d-container') || /\/chat(\?|$)/.test(global.location.pathname)) return;

  function safe(fn, d) { try { var r = fn(); return r === undefined ? d : r; } catch (e) { return d; } }
  function M() { return global.DemoVNMotion; }
  function ST() { return global.DemoVNStaging; }
  function D() { return global.DemoVNDirector; }
  function FX() { return global.DemoVNStageFX; }
  function A() { return global.DemoVNActions; }

  var S = { active: false, visible: false, lastEmo: null, entrances: [], env: null, began: false, queue: Promise.resolve() };
  // 立绘做不到的全身 / 互动动作：不硬演（插图会画）
  var BODY_ONLY = /牵(住|起)?.{0,3}手|拥抱|抱住|抱紧|搂|靠在.{0,4}肩|依偎|背起|摔倒|扶住|跑(过来|过去|向)|蹲(下|在)|坐(下|在)|躺|踮(起)?脚|递(给|过来|到)|接过|撑(着)?伞|写(字|信|下)|捧着|推到|塞进|戴上|围上|擦(干|了擦)/;

  var SHOT = 'FS';
  function emotionOf(text) { return safe(function () { return D().inferEmotion(text); }, null) || 'neutral'; }

  // 她在「请她离开」状态（主程序闲置久了会自动进入）：开演前先请她回来——走主程序自己的「回来」按钮，
  // 和用户亲手点一样（会话状态、工具栏、锁都由主程序自己恢复）。否则整场只有背景，看不到她。
  function summon() {
    var m = global.live2dManager;
    if (!m || !m._goodbyeClicked) return Promise.resolve(false);
    var btn = document.getElementById('live2d-btn-return');
    if (btn) { try { btn.click(); } catch (e) { } }
    return new Promise(function (res) {
      var n = 0;
      (function wait() {
        if (!m._goodbyeClicked || ++n > 30) { res(true); return; }
        setTimeout(wait, 100);
      })();
    });
  }

  var beginP = null, showGen = 0;
  function begin() {
    if (S.began) return beginP || Promise.resolve(true);
    S.began = true;
    S.visible = false;
    var gen = ++showGen;
    // end() during the wait bumps showGen: the late steps must not hide her again.
    function live() { return gen === showGen && S.began; }
    // 开演前她先不在画面上：第一句话时按氛围挑一种方式出场。
    // 先把她藏好、再放行台词——否则台词先到、她刚出场又被这里藏回去（以前她会整场看不见）
    beginP = summon().then(function () { return live() ? safe(function () { return M().begin(); }, false) : false; }).then(function (ok) {
      if (!live()) { safe(function () { M().end(); }); return false; }
      return Promise.resolve(safe(function () { return M().shot('W', { duration: 0 }); }, false)).then(function () {
        if (!live()) { safe(function () { M().end(); }); return false; }
        return ok;
      });
    });
    return beginP;
  }
  function enterIfNeeded(emo) {
    if (S.visible) return;
    S.visible = true;
    var est = safe(function () {
      return ST().pickEntrance({ mood: S.env && S.env.mood, emotion: emo, side: 'right', prev: S.entrances });
    }, null);
    S.entrances = S.entrances.concat(est ? [est] : []).slice(-3);
    // 桌面是整块屏幕：用全身景别（FS），中景（MS）在 2K 屏上已经是半身特写
    if (est) safe(function () { ST().enter(est, { shot: SHOT }); });
    else safe(function () { M().enter({ from: 'right', shot: SHOT, duration: 900 }); });
  }
  function scene(sc) {
    // 换场：她退场；环境（滤镜 / 天气粒子）按原来小剧场的 sceneEnv 判断
    var prev = S.env;
    var env = safe(function () { return D().sceneEnv({ id: 'gal', setting: sc.setting, time: sc.time, weather: sc.weather, mood: sc.mood }, prev); }, null);
    var same = !!(prev && env && prev.setting === env.setting);
    if (env) {
      S.env = env;
      safe(function () { FX().filter(env.filter, prev ? 600 : 1200); });
      safe(function () { FX().particles(env.particles, env.particleLayer); });
    }
    if (prev && !same && S.visible) { safe(function () { M().exit({ dx: 40, scale: 0.92, duration: 600 }); }); S.visible = false; }
  }
  function dialogue(text) {
    var emo = emotionOf(text);
    enterIfNeeded(emo);
    if (emo !== S.lastEmo) safe(function () { M().expression(emo, { duration: 380 }); });
    S.lastEmo = emo;
  }
  function action(text) {
    var emo = emotionOf(text);
    enterIfNeeded(emo);
    if (emo && emo !== 'neutral' && emo !== S.lastEmo) { safe(function () { M().expression(emo, { duration: 380 }); }); S.lastEmo = emo; }
    if (BODY_ONLY.test(text)) return;
    var hit = safe(function () { return (A().match(text) || [])[0]; }, null);
    if (hit && !/^(expr|stage)\./.test(hit.id)) safe(function () { A().play(hit.id, {}); });
  }
  /** 一组台词：「（动作）话」拆开——先演动作，再说话 */
  function line(type, text) {
    text = String(text || '');
    if (type === 'narration') return;
    var re = /[（(]([^（()）]*)[)）]/g, m, acts = [];
    while ((m = re.exec(text)) !== null) acts.push(m[1]);
    acts.forEach(action);
    var said = text.replace(re, '').trim();
    if (said) dialogue(said);
  }
  function hideForCg(on) {
    // 整幅插图时她退到幕后（不打断走位，只是看不见）
    var c = document.getElementById('live2d-container');
    if (c) c.style.visibility = on ? 'hidden' : '';
  }
  function end() {
    if (!S.began) return;
    showGen += 1;
    S.began = false; S.visible = false; S.lastEmo = null; S.env = null; beginP = null;
    hideForCg(false);
    safe(function () { FX().particles('none'); FX().filter('none', 0); });
    safe(function () { A().stop(); });
    safe(function () { M().end(); });
  }

  // 守着画面：演出期间她的眼线如果被别的东西推出了屏幕（主程序重排模型、窗口变化等），拉回全身景别。
  // 只在她该在画面上、没有整幅插图、没有动画在跑的时候检查。
  setInterval(function () {
    if (!S.began || !S.visible) return;
    var c = document.getElementById('live2d-container');
    if (c && c.style.visibility === 'hidden') return;
    var st = safe(function () { return global.live2dManager.pixi_app.stage; }, null);
    if (!st) return;
    var eye = st.position.y / (global.innerHeight || 1);
    if (st.alpha < 0.05 || !st.visible) {
      // 透明了（退场动画被打断、或者出场补间没跑完就被别的动作接管）：直接显出来
      S.fixes = (S.fixes || 0) + 1;
      try { st.visible = true; st.alpha = 1; } catch (e) { }
    }
    if (eye > 0.9 || eye < -0.1) {
      S.fixes = (S.fixes || 0) + 1;
      safe(function () { M().shot(SHOT, { duration: 500 }); });
    }
  }, 1500);

  global.addEventListener('neko:gal-stage', function (ev) {
    var d = (ev && ev.detail) || {};
    if (d.kind === 'begin') begin();
    else if (d.kind === 'scene') { begin().then(function () { if (S.began) scene(d.scene || {}); }); }
    else if (d.kind === 'line') { begin().then(function () { if (S.began) line(d.type, d.text); }); }
    else if (d.kind === 'cg') hideForCg(!!d.full);
    else if (d.kind === 'end') end();
  });

  global.nekoGalStage = {
    state: function () { return { fixes: S.fixes || 0, began: S.began, visible: S.visible, lastEmo: S.lastEmo, env: S.env && { setting: S.env.setting, filter: S.env.filter, particles: S.env.particles }, motion: safe(function () { return M().state(); }, null) }; },
    _debug: { begin: begin, line: line, scene: scene, end: end }
  };
})(window);
