/*!
 * vn-staging.js — theater polish: character entrances / background transitions / fonts & text styles / text reveals
 *
 * Modeled on common visual-novel engine practice (Ren'Py built-in transitions: moveinleft/right/top/bottom, easein..., zoomin,
 * dissolve, wipe/slide/push/iris/blinds; text: per-character speed, pauses, font, outline, color), as a preset library:
 *
 *   (1) Character ENTRANCES (16): slide / ease in from each side, pop, drop, float, zoom, spin, dissolve, silhouette reveal,
 *      flash, afterimage, peek... each = start offset (screen fraction) + scale + rotation + opacity + curve + duration + optional fx
 *   (2) BG_TRANSITIONS (13): dissolve, fade to black, fade to white, slide left/right, push up/down, wipe, blinds, iris,
 *      zoom push, blur focus, pixelate
 *   (3) FONTS (7 sets, system fonts only, nothing downloaded) + STYLES (outline, shadow, glow, weight, spacing, size)
 *   (4) TEXT_REVEALS (8): typewriter, per-char fade, per-char rise, per-char bounce, per-char blur focus, line fade,
 *      whole-sentence fade, narration style (whole sentence + letter-spacing collapse)
 *
 * Selection rules (picked automatically by the director layer, or pinned in settings):
 *   entrance -> scene mood / emotion of her first line / whether the node is a memory; alternate sides within one story,
 *              never repeat the same entrance back to back
 *   background -> relation between consecutive scenes (same place: dissolve, new place: fade, memory: white, tense: quick cut...)
 *
 * API: window.DemoVNStaging = { ENTRANCES, BG_TRANSITIONS, FONTS, STYLES, TEXT_REVEALS,
 *        enter(id, opts), bg(url|name, id, opts), pickEntrance(ctx), pickBg(ctx),
 *        settings(), set(patch), applyText(el, text, opts) }
 */
(function () {
  'use strict';

  var KEY = 'demovn.staging';

  // ================================================================ (1) Character entrances
  // dx / dy: start offset relative to the final position (multiples of screen width / height); s0 start scale; r0 start rotation (deg); a0 start opacity
  // ease: curve; ms: duration; fx: extra effect (flash white / silhouette dark then color / ghost afterimage / shake landing / sweep light)
  var ENTRANCES = {
    slide_left:   { name: '左侧滑入',   dx: -0.95, dy: 0,     s0: 1,    r0: 0,  a0: 0.2, ease: 'outBack', ms: 900,  why: '最常见：从画面一侧走进来' },
    slide_right:  { name: '右侧滑入',   dx: 0.95,  dy: 0,     s0: 1,    r0: 0,  a0: 0.2, ease: 'outBack', ms: 900,  why: '从画面右侧走进来（和左侧交替用）' },
    ease_left:    { name: '左侧缓入',   dx: -0.35, dy: 0,     s0: 1,    r0: 0,  a0: 0,   ease: 'outCubic', ms: 1100, why: '安静地出现：短距离 + 淡入，适合温柔 / 安静' },
    ease_right:   { name: '右侧缓入',   dx: 0.35,  dy: 0,     s0: 1,    r0: 0,  a0: 0,   ease: 'outCubic', ms: 1100, why: '从右边安静地出现：短距离 + 淡入' },
    drop_top:     { name: '从上落下',   dx: 0,     dy: -1.05, s0: 1,    r0: 0,  a0: 1,   ease: 'bounce',  ms: 1000, fx: 'shake', why: '突然跳出来：活泼 / 搞笑 / 惊喜' },
    float_top:    { name: '从上飘下',   dx: 0,     dy: -0.4,  s0: 1,    r0: 0,  a0: 0,   ease: 'outCubic', ms: 1600, why: '梦境 / 幻想：轻轻飘下来' },
    rise_bottom:  { name: '从下升起',   dx: 0,     dy: 0.9,   s0: 1,    r0: 0,  a0: 1,   ease: 'outBack', ms: 1000, why: '从桌后 / 画面下方冒出来，俏皮' },
    peek_bottom:  { name: '下方探头',   dx: 0,     dy: 0.55,  s0: 1,    r0: -6, a0: 1,   ease: 'outElastic', ms: 1300, why: '先探个头再站起来：害羞 / 偷看' },
    pop:          { name: '弹出',       dx: 0,     dy: 0,     s0: 0.55, r0: 0,  a0: 0,   ease: 'outBack', ms: 650,  why: '「噔」地出现：开心 / 元气' },
    zoom_in:      { name: '镜头推近',   dx: 0,     dy: 0,     s0: 0.82, r0: 0,  a0: 0,   ease: 'outCubic', ms: 1300, why: '从远处走近：郑重 / 重要人物登场' },
    zoom_out:     { name: '贴脸后退',   dx: 0,     dy: 0.05,  s0: 1.35, r0: 0,  a0: 0,   ease: 'outCubic', ms: 900,  why: '突然凑到镜头前再退开：惊吓 / 搞怪' },
    spin_in:      { name: '旋转入场',   dx: 0.5,   dy: 0,     s0: 0.8,  r0: 14, a0: 0,   ease: 'outBack', ms: 1000, why: '转个圈出现：得意 / 舞台感' },
    dissolve:     { name: '原地浮现',   dx: 0,     dy: 0,     s0: 1,    r0: 0,  a0: 0,   ease: 'inOut',   ms: 1200, why: '已经在那里了：回忆 / 平静' },
    silhouette:   { name: '剪影显形',   dx: 0,     dy: 0,     s0: 1,    r0: 0,  a0: 0,   ease: 'inOut',   ms: 1600, fx: 'silhouette', why: '先是黑色剪影再显出样子：神秘 / 悬念' },
    flash_in:     { name: '闪光登场',   dx: 0,     dy: 0,     s0: 1.05, r0: 0,  a0: 0,   ease: 'outCubic', ms: 500,  fx: 'flash', why: '一道白光后出现：震撼 / 高潮' },
    ghost_in:     { name: '残影滑入',   dx: 0.6,   dy: 0,     s0: 1,    r0: 0,  a0: 0,   ease: 'outExpo', ms: 700,  fx: 'ghost', why: '冲过来的速度感：着急 / 跑来' }
  };

  // ================================================================ (2) Background transitions
  var BG_TRANSITIONS = {
    dissolve:   { name: '交叉溶解', ms: 900,  why: '同一地点换时间 / 换角度' },
    fade_black: { name: '黑场',     ms: 1100, why: '换地点、时间流逝' },
    fade_white: { name: '白场',     ms: 1100, why: '进入回忆 / 梦醒' },
    slide_left: { name: '向左滑',   ms: 900,  why: '同一时间的另一个地方' },
    slide_right:{ name: '向右滑',   ms: 900,  why: '回到原来的地方' },
    push_up:    { name: '向上推',   ms: 900,  why: '镜头抬起：天空 / 天台' },
    push_down:  { name: '向下推',   ms: 900,  why: '镜头放低：地面 / 楼下' },
    wipe:       { name: '横向擦除', ms: 900,  why: '干脆的换场' },
    blinds:     { name: '百叶窗',   ms: 1100, why: '复古 / 轻快' },
    iris:       { name: '圆形开启', ms: 1100, why: '故事开场' },
    zoom_push:  { name: '推进换场', ms: 1000, why: '一头扎进新场景：紧张 / 赶时间' },
    focus:      { name: '模糊对焦', ms: 1400, why: '醒来 / 回过神来' },
    pixel:      { name: '像素化',   ms: 900,  why: '游戏感 / 故障' }
  };

  // ================================================================ (3) Fonts and text styles (system fonts only)
  var FONTS = {
    yahei:  { name: '微软雅黑（默认）', css: '"Microsoft YaHei", "PingFang SC", "Noto Sans SC", sans-serif' },
    deng:   { name: '等线（细）',       css: '"DengXian", "Dengxian", "Microsoft YaHei", sans-serif', weight: 300 },
    hei:    { name: '黑体（粗）',       css: '"SimHei", "Heiti SC", sans-serif', weight: 700 },
    song:   { name: '宋体（文艺）',     css: '"Noto Serif SC", "Source Han Serif SC", "SimSun", serif' },
    fang:   { name: '仿宋（书卷）',     css: '"STFangsong", "FangSong", "SimFang", serif' },
    kai:    { name: '楷体（手写感）',   css: '"STKaiti", "KaiTi", "SimKai", serif' },
    xingkai:{ name: '行楷（古风）',     css: '"STXingkai", "STKaiti", "KaiTi", serif' }
  };
  var STYLES = {
    shadow:  { name: '柔和阴影', css: { textShadow: '0 1px 2px rgba(0,0,0,.55)' } },
    outline: { name: '描边',     css: { textShadow: '-1px -1px 0 #3a2230, 1px -1px 0 #3a2230, -1px 1px 0 #3a2230, 1px 1px 0 #3a2230, 0 2px 4px rgba(0,0,0,.4)' } },
    glow:    { name: '发光',     css: { textShadow: '0 0 6px rgba(255,200,230,.9), 0 0 14px rgba(247,168,191,.6)' } },
    plain:   { name: '无效果',   css: { textShadow: 'none' } }
  };

  // ================================================================ (4) Text reveals
  var TEXT_REVEALS = {
    typewriter: { name: '打字机（默认）', why: '经典逐字' },
    fade:       { name: '逐字淡入',       why: '柔和，适合温柔 / 回忆' },
    rise:       { name: '逐字上浮',       why: '轻盈，适合开心 / 期待' },
    bounce:     { name: '逐字弹跳',       why: '活泼，适合元气 / 搞笑' },
    blur:       { name: '逐字对焦',       why: '朦胧，适合梦境 / 回过神' },
    shake:      { name: '颤抖',           why: '害怕 / 生气：字在发抖' },
    line:       { name: '整句渐显',       why: '旁白 / 内心独白' },
    spread:     { name: '字距收拢',       why: '郑重的一句（高潮）' }
  };

  // ================================================================ Settings
  var DEFAULTS = { entrance: 'auto', bgTransition: 'auto', font: 'yahei', style: 'shadow', size: 1, spacing: 0.04,
                   reveal: 'auto', speed: 1 };
  var cfg = (function () { try { return Object.assign({}, DEFAULTS, JSON.parse(localStorage.getItem(KEY) || '{}')); } catch (e) { return Object.assign({}, DEFAULTS); } })();
  function save() { try { localStorage.setItem(KEY, JSON.stringify(cfg)); } catch (e) { /* ignore */ } applyTextStyle(); }

  // ================================================================ Easing curves
  var EASE = {
    linear: function (t) { return t; },
    inOut: function (t) { return -(Math.cos(Math.PI * t) - 1) / 2; },
    outCubic: function (t) { return 1 - Math.pow(1 - t, 3); },
    outExpo: function (t) { return t === 1 ? 1 : 1 - Math.pow(2, -10 * t); },
    outBack: function (t) { var c1 = 1.4, c3 = c1 + 1; return 1 + c3 * Math.pow(t - 1, 3) + c1 * Math.pow(t - 1, 2); },
    outElastic: function (t) { if (t === 0 || t === 1) return t; return Math.pow(2, -10 * t) * Math.sin((t * 10 - 0.75) * (2 * Math.PI) / 3) + 1; },
    bounce: function (t) { var n = 7.5625, d = 2.75; if (t < 1 / d) return n * t * t; if (t < 2 / d) return n * (t -= 1.5 / d) * t + 0.75; if (t < 2.5 / d) return n * (t -= 2.25 / d) * t + 0.9375; return n * (t -= 2.625 / d) * t + 0.984375; }
  };

  // ================================================================ Character entrance: takes over the stage transform after vn-motion's enter
  function stage() {
    var m = window.live2dManager;
    var app = m && (m.pixi_app || m.pixiApp || m.app);
    return app && app.stage ? app.stage : null;
  }
  function container() { return document.getElementById('live2d-container'); }

  function fxOverlay(cls, ms) {
    var n = document.createElement('div');
    n.className = 'vnst-fx ' + cls;
    n.style.setProperty('--vnst-ms', ms + 'ms');
    document.body.appendChild(n);
    setTimeout(function () { if (n.parentNode) n.parentNode.removeChild(n); }, ms + 80);
    return n;
  }

  /**
   * Play an entrance. First let vn-motion place her at the final position as usual (enter with duration 0),
   * record the final stage transform, then tween back from the start pose, so every entrance lands on the same correct shot / position.
   * opts.alive(): checked every frame; once it is false (the show ended or was replaced) the
   * entrance stops writing the stage and clears its own filter / class.
   */
  function enter(id, opts) {
    opts = opts || {};
    var alive = typeof opts.alive === 'function' ? opts.alive : function () { return true; };
    var E = ENTRANCES[id] || ENTRANCES.slide_right;
    var M = window.DemoVNMotion;
    var from = E.dx < 0 ? 'left' : 'right';
    var ms = Math.round(E.ms * (opts.speed || 1));
    if (!M || typeof M.enter !== 'function') return Promise.resolve(false);
    return Promise.resolve(M.enter({ from: from, shot: opts.shot || 'MS', duration: 0 })).then(function () {
      var s = stage();
      if (!s || !alive()) return false;
      var W = window.innerWidth || 1280, H = window.innerHeight || 720;
      var fin = { x: s.position.x, y: s.position.y, sx: s.scale.x, sy: s.scale.y, r: s.rotation || 0, a: s.alpha };
      var ease = EASE[E.ease] || EASE.outCubic;
      var cont = container();
      if (E.fx === 'silhouette' && cont) { cont.style.transition = 'none'; cont.style.filter = 'brightness(0)'; }
      if (E.fx === 'flash') fxOverlay('vnst-flash', 420);
      if (E.fx === 'ghost' && cont) cont.classList.add('vnst-ghost');
      return new Promise(function (resolve) {
        var t0 = performance.now();
        (function step(now) {
          if (!alive()) {
            if (cont) { cont.style.filter = ''; cont.classList.remove('vnst-ghost'); }
            resolve(false);
            return;
          }
          var p = Math.min(1, (now - t0) / Math.max(1, ms));
          var e = ease(p);
          try {
            s.position.set(fin.x + E.dx * W * (1 - e), fin.y + E.dy * H * (1 - e));
            var k = E.s0 + (1 - E.s0) * e;
            s.scale.set(fin.sx * k, fin.sy * k);
            s.rotation = fin.r + (E.r0 * Math.PI / 180) * (1 - e);
            s.alpha = fin.a * (E.a0 + (1 - E.a0) * Math.min(1, p / 0.45));
          } catch (err) { /* ignore */ }
          if (E.fx === 'silhouette' && cont && p > 0.45) {
            cont.style.filter = 'brightness(' + Math.min(1, (p - 0.45) / 0.45).toFixed(2) + ')';
          }
          if (p < 1) { requestAnimationFrame(step); return; }
          try { s.position.set(fin.x, fin.y); s.scale.set(fin.sx, fin.sy); s.rotation = fin.r; s.alpha = fin.a; } catch (err2) { /* ignore */ }
          if (cont) { cont.style.filter = ''; cont.classList.remove('vnst-ghost'); }
          if (E.fx === 'shake') document.body.animate([{ transform: 'translateY(0)' }, { transform: 'translateY(6px)' }, { transform: 'translateY(-3px)' }, { transform: 'translateY(0)' }], { duration: 260 });
          resolve(true);
        })(t0);
      });
    });
  }

  /** Auto-pick an entrance: ctx = { mood, emotion, memory, peak, prev[], side, first } */
  function pickEntrance(ctx) {
    if (cfg.entrance && cfg.entrance !== 'auto' && ENTRANCES[cfg.entrance]) return cfg.entrance;
    ctx = ctx || {};
    var m = String(ctx.mood || ''), e = String(ctx.emotion || ''), side = ctx.side === 'left' ? 'left' : 'right';
    var c = [];
    if (/梦/.test(m)) c = ['float_top', 'dissolve'];
    else if (ctx.memory || /回忆/.test(m)) c = ['dissolve', 'silhouette'];
    else if (/紧张|危机|恐|不安/.test(m)) c = ['ghost_in', 'flash_in'];
    else if (/神秘|悬念|夜/.test(m)) c = ['silhouette', 'dissolve'];
    else if (/laugh|sparkle|smug/.test(e)) c = ['pop', 'drop_top', 'spin_in'];
    else if (/surprised/.test(e)) c = ['zoom_out', 'drop_top'];
    else if (/shy|embarrassed|flustered/.test(e)) c = ['peek_bottom', 'ease_' + side];
    else if (/happy/.test(e)) c = ['rise_bottom', 'pop', 'slide_' + side];
    else if (/sad|lonely|tearful|tender/.test(e) || /伤感|寂寞|安静|温暖/.test(m)) c = ['ease_' + side, 'dissolve'];
    else if (/determined|angry/.test(e)) c = ['zoom_in', 'slide_' + side];
    else c = ['slide_' + side, 'ease_' + side, 'rise_bottom'];
    var prev = ctx.prev || [];
    // Append generic fallbacks to every mood so a story that keeps the same atmosphere does not repeat one entrance
    c = c.concat(['slide_' + side, 'rise_bottom', 'ease_' + side, 'pop']);
    for (var i = 0; i < c.length; i++) if (prev.indexOf(c[i]) === -1) return c[i];
    return c[0];
  }

  // ================================================================ Background transitions
  function bgLayer() { return document.getElementById('demovn-bg'); }
  // Bumped by every bg() call: an older call whose image finishes loading later must not
  // put its picture back over the newer one.
  var bgGen = 0;
  /** Swap the background layer from the old image to a new one (url or asset name) using the given transition */
  function bg(url, id, opts) {
    opts = opts || {};
    var T = BG_TRANSITIONS[id] || BG_TRANSITIONS.dissolve;
    var layer = bgLayer();
    if (!layer || !url) return Promise.resolve(false);
    if (!/^\/|^https?:|^url\(/.test(url) && window.DemoVNAssets) url = window.DemoVNAssets.url(url) || url;
    if (!opts._loaded) bgGen += 1;
    // Starting the transition before the new image has loaded slides in a black block. Load first (the old image stays meanwhile)
    if (!opts._loaded && !/^url\(/.test(url)) {
      var gen = bgGen;
      return new Promise(function (res) {
        var img = new Image();
        img.onload = function () {
          if (gen !== bgGen) { res(false); return; }   // a newer bg() call owns the layer now
          res(bg(url, id, Object.assign({}, opts, { _loaded: true })));
        };
        img.onerror = function () { res(false); };   // keep the old background rather than fade to a broken one
        img.src = url;
      });
    }
    var ms = T.ms;
    // The old image becomes a snapshot layer on top that leaves via the transition; the new image goes straight into the bg layer
    var old = layer.cloneNode(false);
    old.id = 'vnst-bg-old';
    old.style.cssText = layer.style.cssText;
    old.style.zIndex = '0';
    old.style.transition = 'none';
    layer.parentNode.insertBefore(old, layer.nextSibling);
    layer.style.transition = 'none';
    // A ready-made CSS url(...) value is used as is; anything else is wrapped
    layer.style.backgroundImage = /^url\(/.test(url) ? url : 'url("' + url + '")';
    layer.style.opacity = String(opts.dim || 1);
    var anim = null, newAnim = null, D = { duration: ms, easing: 'cubic-bezier(.65,0,.35,1)', fill: 'forwards' };
    switch (id) {
      case 'fade_black': case 'fade_white': {
        var cur = fxOverlay('vnst-curtain ' + (id === 'fade_white' ? 'vnst-white' : 'vnst-black'), ms);
        cur.animate([{ opacity: 0 }, { opacity: 1, offset: 0.45 }, { opacity: 1, offset: 0.55 }, { opacity: 0 }], { duration: ms, fill: 'forwards' });
        anim = old.animate([{ opacity: 1 }, { opacity: 1, offset: 0.5 }, { opacity: 0, offset: 0.501 }, { opacity: 0 }], D);
        break;
      }
      case 'slide_left':  anim = old.animate([{ transform: 'translateX(0)' }, { transform: 'translateX(-100%)' }], D); newAnim = layer.animate([{ transform: 'translateX(100%)' }, { transform: 'translateX(0)' }], D); break;
      case 'slide_right': anim = old.animate([{ transform: 'translateX(0)' }, { transform: 'translateX(100%)' }], D); newAnim = layer.animate([{ transform: 'translateX(-100%)' }, { transform: 'translateX(0)' }], D); break;
      case 'push_up':     anim = old.animate([{ transform: 'translateY(0)' }, { transform: 'translateY(-100%)' }], D); newAnim = layer.animate([{ transform: 'translateY(100%)' }, { transform: 'translateY(0)' }], D); break;
      case 'push_down':   anim = old.animate([{ transform: 'translateY(0)' }, { transform: 'translateY(100%)' }], D); newAnim = layer.animate([{ transform: 'translateY(-100%)' }, { transform: 'translateY(0)' }], D); break;
      case 'wipe':        anim = old.animate([{ clipPath: 'inset(0 0 0 0)' }, { clipPath: 'inset(0 0 0 100%)' }], D); break;
      case 'blinds':      old.style.webkitMaskImage = old.style.maskImage = 'repeating-linear-gradient(90deg,#000 0 8%,transparent 8% 10%)';
                          anim = old.animate([{ opacity: 1, transform: 'scaleX(1)' }, { opacity: 0, transform: 'scaleX(1.06)' }], D); break;
      case 'iris':        newAnim = layer.animate([{ clipPath: 'circle(0% at 50% 50%)' }, { clipPath: 'circle(75% at 50% 50%)' }], D);
                          anim = old.animate([{ opacity: 1 }, { opacity: 0 }], { duration: ms * 0.3, delay: ms * 0.7, fill: 'forwards' }); break;
      case 'zoom_push':   anim = old.animate([{ transform: 'scale(1)', opacity: 1, filter: 'blur(0)' }, { transform: 'scale(1.6)', opacity: 0, filter: 'blur(6px)' }], D);
                          newAnim = layer.animate([{ transform: 'scale(.85)' }, { transform: 'scale(1)' }], D); break;
      case 'focus':       anim = old.animate([{ opacity: 1 }, { opacity: 0 }], { duration: ms * 0.4, fill: 'forwards' });
                          newAnim = layer.animate([{ filter: 'blur(14px)', transform: 'scale(1.04)' }, { filter: 'blur(0)', transform: 'scale(1)' }], D); break;
      case 'pixel':       anim = old.animate([{ filter: 'blur(0) contrast(1)', opacity: 1 }, { filter: 'blur(8px) contrast(3)', opacity: 0 }], D); break;
      default:            anim = old.animate([{ opacity: 1 }, { opacity: 0 }], D);
    }
    return new Promise(function (resolve) {
      setTimeout(function () {
        if (old.parentNode) old.parentNode.removeChild(old);
        try { if (newAnim) newAnim.cancel(); } catch (e) { /* ignore */ }
        // filter is left alone: DemoVNStageFX owns it (the scene filter must survive the change).
        layer.style.transform = ''; layer.style.clipPath = '';
        resolve(true);
      }, ms + 60);
    });
  }

  /** Used when the old background leaves via a transition and the new scene is a shader background (location without an image) */
  function bgOut(id) {
    var layer = bgLayer();
    if (!layer) return Promise.resolve(false);
    var T = BG_TRANSITIONS[id] || BG_TRANSITIONS.dissolve, ms = T.ms;
    var D = { duration: ms, easing: 'cubic-bezier(.65,0,.35,1)', fill: 'forwards' };
    var frames = {
      slide_left: [{ transform: 'translateX(0)' }, { transform: 'translateX(-100%)' }],
      slide_right: [{ transform: 'translateX(0)' }, { transform: 'translateX(100%)' }],
      push_up: [{ transform: 'translateY(0)' }, { transform: 'translateY(-100%)' }],
      push_down: [{ transform: 'translateY(0)' }, { transform: 'translateY(100%)' }],
      wipe: [{ clipPath: 'inset(0 0 0 0)' }, { clipPath: 'inset(0 0 0 100%)' }],
      zoom_push: [{ transform: 'scale(1)', opacity: 1, filter: 'blur(0)' }, { transform: 'scale(1.6)', opacity: 0, filter: 'blur(6px)' }],
      iris: [{ clipPath: 'circle(75% at 50% 50%)' }, { clipPath: 'circle(0% at 50% 50%)' }],
      focus: [{ filter: 'blur(0)', opacity: 1 }, { filter: 'blur(14px)', opacity: 0 }],
      pixel: [{ filter: 'blur(0) contrast(1)', opacity: 1 }, { filter: 'blur(8px) contrast(3)', opacity: 0 }]
    }[id] || [{ opacity: 1 }, { opacity: 0 }];
    if (id === 'fade_black' || id === 'fade_white') {
      var cur = fxOverlay('vnst-curtain ' + (id === 'fade_white' ? 'vnst-white' : 'vnst-black'), ms);
      cur.animate([{ opacity: 0 }, { opacity: 1, offset: 0.45 }, { opacity: 1, offset: 0.55 }, { opacity: 0 }], { duration: ms, fill: 'forwards' });
      frames = [{ opacity: 1 }, { opacity: 1, offset: 0.5 }, { opacity: 0, offset: 0.501 }, { opacity: 0 }];
    }
    var startImg = layer.style.backgroundImage;
    var a = layer.animate(frames, D);
    return new Promise(function (resolve) {
      setTimeout(function () {
        try { a.cancel(); } catch (e) { /* ignore */ }
        // A new background (fallback / freshly generated image) may have been set during the exit; do not clear it
        if (layer.style.backgroundImage === startImg) { layer.style.opacity = '0'; layer.style.backgroundImage = 'none'; }
        resolve(true);
      }, ms + 40);
    });
  }

  /** Auto-pick a background transition: ctx = { first, sameSetting, memory, prevMemory, mood, setting, prevSetting } */
  function pickBg(ctx) {
    if (cfg.bgTransition && cfg.bgTransition !== 'auto' && BG_TRANSITIONS[cfg.bgTransition]) return cfg.bgTransition;
    ctx = ctx || {};
    if (ctx.first) return 'iris';
    if (ctx.memory || ctx.prevMemory) return 'fade_white';
    if (/梦|醒/.test(ctx.mood || '')) return 'focus';
    if (/紧张|危机|追/.test(ctx.mood || '')) return 'zoom_push';
    if (ctx.sameSetting) return 'dissolve';
    if (/天台|屋顶|天空|楼上/.test(ctx.setting || '')) return 'push_up';
    if (/楼下|地下|门口/.test(ctx.setting || '') && /天台|楼上/.test(ctx.prevSetting || '')) return 'push_down';
    return ctx.index % 2 ? 'slide_left' : 'dissolve';   // plain location changes skip the black fade; that is reserved for time jumps (director-layer transitions)
  }

  // ================================================================ Fonts / text styles
  function textBox() { return document.getElementById('demovn-textbox'); }
  function applyTextStyle() {
    var box = textBox();
    if (!box) return;
    var F = FONTS[cfg.font] || FONTS.yahei, S = STYLES[cfg.style] || STYLES.shadow;
    box.style.fontFamily = F.css;
    box.style.fontWeight = F.weight || '';
    box.style.textShadow = S.css.textShadow;
    box.style.letterSpacing = (cfg.spacing || 0) + 'em';
    box.style.fontSize = 'calc(clamp(17px, 1.45vw, 21px) * ' + (cfg.size || 1) + ')';
  }

  // ================================================================ Text reveals
  /**
   * Render a line into the element: one span per character, revealed one by one according to the reveal mode.
   * Returns a controller { show(n), all() }. The player's typewriter timing (per character / punctuation pauses) is kept as-is;
   * this only handles how each character appears.
   */
  function revealFor(ctx) {
    if (cfg.reveal && cfg.reveal !== 'auto' && TEXT_REVEALS[cfg.reveal]) return cfg.reveal;
    ctx = ctx || {};
    var e = String(ctx.emotion || ''), m = String(ctx.mood || '');
    if (ctx.peak) return 'spread';
    if (ctx.narration) return /回忆|梦/.test(m) ? 'line' : 'fade';
    if (/afraid|angry/.test(e)) return 'shake';
    if (/梦/.test(m)) return 'blur';
    if (/laugh|sparkle/.test(e)) return 'bounce';
    if (/happy|smug/.test(e)) return 'rise';
    if (/sad|lonely|tender|tearful/.test(e) || /回忆/.test(m)) return 'fade';
    return 'typewriter';
  }

  function applyText(el, text, opts) {
    opts = opts || {};
    var mode = opts.mode || 'typewriter';
    el.innerHTML = '';
    el.setAttribute('data-reveal', mode);
    var spans = [];
    if (mode === 'line') {
      var sp = document.createElement('span'); sp.className = 'vnst-ch'; sp.textContent = text; el.appendChild(sp); spans.push(sp);
    } else {
      for (var i = 0; i < text.length; i++) {
        var s = document.createElement('span');
        s.className = 'vnst-ch';
        s.textContent = text.charAt(i);
        if (mode === 'shake') s.style.animationDelay = (Math.random() * -0.4).toFixed(2) + 's';
        el.appendChild(s); spans.push(s);
      }
    }
    return {
      show: function (n) { for (var i = 0; i < Math.min(n, spans.length); i++) spans[i].classList.add('on'); },
      all: function () { spans.forEach(function (s) { s.classList.add('on'); }); }
    };
  }

  window.DemoVNStaging = {
    ENTRANCES: ENTRANCES, BG_TRANSITIONS: BG_TRANSITIONS, FONTS: FONTS, STYLES: STYLES, TEXT_REVEALS: TEXT_REVEALS,
    enter: enter, bg: bg, bgOut: bgOut, pickEntrance: pickEntrance, pickBg: pickBg, revealFor: revealFor, applyText: applyText,
    applyTextStyle: applyTextStyle,
    settings: function () { return Object.assign({}, cfg); },
    set: function (patch) { Object.assign(cfg, patch || {}); save(); return Object.assign({}, cfg); }
  };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', applyTextStyle); else applyTextStyle();
  window.addEventListener('demovn:start', applyTextStyle);
})();
