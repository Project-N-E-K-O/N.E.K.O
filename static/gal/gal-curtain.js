/*!
 * gal-curtain.js — 小剧场 GAL 幕布（v0.01）
 *
 * 主程序自己的小剧场照常演（剧情、她的回应、语音、输入都是主程序的）；这里只在桌面上的她「身后」铺一块幕布：
 *   · 背景：每到一个新场景，按场景文字（地点 / 时间 / 天气 / 氛围）找图——官方素材库 / 生成过的同类背景；
 *           素材来源允许生成时，请生成服务现画（画好再换上，不让画面空着）；
 *   · 插图（CG）：叙述里出现立绘做不到的动作（牵手、拥抱、递伞……）或情绪高点时，铺一张整幅插图，停留几句；
 *   · 特写：画面一角的小框（递过来的东西、手机上的一行字……），她不退场；
 *   · 配乐：按场景氛围换曲。
 * 她本人：就是主程序桌面上的那个模型，原封不动——可以拖、可以点、表情和动作照常；幕布在她后面（z-index 低于 live2d-container）。
 * 字幕：主程序的毛球对话框（app-theater-runtime.js 在幕布开着时只显示台词，不显示旁白和动作描写）。
 * 点击：幕布不接鼠标——点到她以外的地方照旧点穿到桌面，和平时一样。
 *
 * 事件来源：app-theater-runtime.js 发的 window 'neko:theater-stage'（snapshot / performance / line / end）。
 * 接口：/theater-gen/*（gal_theater_router 转给生成服务）。诊断：window.nekoGalCurtain.state()
 */
(function (global) {
  'use strict';
  if (global.nekoGalCurtain) return;
  var API = '/theater-gen';
  var KEY_ON = 'neko.galCurtain.enabled';

  function enabled() { try { return localStorage.getItem(KEY_ON) !== 'off'; } catch (e) { return true; } }
  // Reuse the theater's own locale keys (all 8 locales already carry them).
  function tr(key, fallback) {
    try { var v = typeof global.t === 'function' ? global.t(key) : ''; return v && v !== key ? v : fallback; } catch (e) { return fallback; }
  }
  function safe(fn, d) { try { var r = fn(); return r === undefined ? d : r; } catch (e) { return d; } }
  function log() { try { var a = [].slice.call(arguments); a.unshift('[gal-curtain]'); console.log.apply(console, a); } catch (e) { } }

  var S = { active: false, storyId: '', scene: null, sceneKey: '', bg: '', bgm: '', cg: null, cgLeft: 0, cgCount: 0, cgShown: {},
            lines: [], sources: null, lastError: '' };
  var root = null, bgA = null, bgB = null, cgEl = null, cutEl = null, styleEl = null, audio = null;

  // ---------------------------------------------------------------- 画面
  function ensure() {
    if (root) return;
    styleEl = document.createElement('style');
    styleEl.id = 'neko-gal-curtain-style';
    styleEl.textContent = [
      // 幕布在她身后：live2d-container 是 z-index 10；幕布 5，所有层都不接鼠标
      '#neko-gal-curtain{position:fixed;inset:0;z-index:5;pointer-events:none;opacity:0;transition:opacity .8s ease;background:#0b0d14;}',
      '#neko-gal-curtain.on{opacity:1;}',
      '#neko-gal-curtain .ngc-bg{position:absolute;inset:0;background:center/cover no-repeat;opacity:0;transition:opacity 1.2s ease;}',
      '#neko-gal-curtain .ngc-bg.show{opacity:1;}',
      '#neko-gal-curtain .ngc-cg{position:absolute;inset:0;background:center/cover no-repeat #0b0d14;opacity:0;transition:opacity .7s ease;}',
      '#neko-gal-curtain .ngc-cg.show{opacity:1;}',
      '#neko-gal-curtain .ngc-cg.memory{filter:sepia(.35) saturate(.85) brightness(1.04);}',
      '#neko-gal-curtain .ngc-cut{position:absolute;right:4vw;top:8vh;width:34vw;height:22vw;border-radius:12px;background:center/cover no-repeat #111;',
      'box-shadow:0 18px 50px rgba(0,0,0,.45);border:2px solid rgba(255,255,255,.75);opacity:0;transform:translateY(-8px) scale(.98);transition:all .5s ease;}',
      '#neko-gal-curtain .ngc-cut.show{opacity:1;transform:none;}',
      // 右上角 ✕：结束这一场（幕布上唯一能点的地方；外壳认 .neko-dialog 类的浮层为可点区域）
      '#neko-gal-curtain-x{position:fixed;right:22px;top:22px;z-index:2147483000;width:40px;height:40px;border-radius:50%;display:none;',
      'align-items:center;justify-content:center;font:600 18px/1 system-ui,sans-serif;color:#fff;cursor:pointer;pointer-events:auto;',
      'background:rgba(18,18,22,.55);backdrop-filter:blur(6px);border:1px solid rgba(255,255,255,.22);user-select:none;}',
      'body.neko-gal-curtain-on #neko-gal-curtain-x{display:flex;}',
      // 演出期间：她旁边的浮动按钮、锁、返回按钮都收起来，点不到（她本人照样能拖、能点）
      'body.neko-gal-curtain-on [id$="-floating-buttons"],body.neko-gal-curtain-on [id$="-lock-icon"],',
      'body.neko-gal-curtain-on [id$="-return-button-container"],body.neko-gal-curtain-on #agent-task-hud,',
      'body.neko-gal-curtain-on #status-toast{display:none!important;visibility:hidden!important;pointer-events:none!important;clip-path:inset(50%)!important;}',
      // 主程序请她回来后会给浮动按钮写内联 display/visibility/opacity !important（内联优先于样式表），只有 clip-path 它不写，靠它把按钮剪没
      // 整幅插图时她退到幕后（插图本身画的就是她），特写时她留着
      'body.neko-gal-cg-full #live2d-container{opacity:0!important;transition:opacity .5s ease;}',
      // Click anywhere on the scene (behind her) for the next line; she stays clickable.
      '#neko-gal-advance{position:fixed;inset:0;z-index:11;display:none;cursor:pointer;background:transparent;pointer-events:auto;}',
      'body.neko-gal-curtain-on.neko-gal-waiting #neko-gal-advance{display:block;}',
      '#neko-gal-next{position:fixed;left:50%;bottom:7vh;transform:translateX(-50%);z-index:12;display:none;color:#fff;font-size:20px;',
      'text-shadow:0 1px 6px rgba(0,0,0,.6);pointer-events:none;animation:ngc-bob 1s ease-in-out infinite;}',
      'body.neko-gal-curtain-on.neko-gal-waiting #neko-gal-next{display:block;}',
      '@keyframes ngc-bob{0%,100%{transform:translate(-50%,0);opacity:1}50%{transform:translate(-50%,5px);opacity:.55}}',
      // Choices float over the scene, like the original GAL player.
      '#neko-gal-choices{position:fixed;left:max(4vw,calc(31% - 230px));top:38%;transform:translateY(-50%);z-index:30;display:none;',
      'flex-direction:column;gap:14px;width:min(460px,44vw);font-family:"Microsoft YaHei","PingFang SC",system-ui,sans-serif;pointer-events:auto;}',
      'body.neko-gal-curtain-on #neko-gal-choices.show{display:flex;}',
      '.ngc-choice{pointer-events:auto;cursor:pointer;padding:15px 24px;border-radius:14px;border:1px solid rgba(255,255,255,.28);text-align:left;',
      'background:linear-gradient(90deg,rgba(36,28,48,.82),rgba(52,36,60,.82));-webkit-backdrop-filter:blur(10px);backdrop-filter:blur(10px);',
      'color:#fbf6ff;font:inherit;font-size:18px;letter-spacing:.08em;box-shadow:0 10px 30px rgba(0,0,0,.35);opacity:0;',
      'animation:ngc-choice-in .35s ease-out forwards;transition:transform .15s,border-color .15s,background .15s;}',
      '.ngc-choice:hover{transform:translateX(6px);border-color:#f4a6b8;background:linear-gradient(90deg,rgba(244,166,184,.35),rgba(255,213,158,.22));}',
      '@keyframes ngc-choice-in{from{opacity:0;transform:translateY(10px)}to{opacity:1;transform:none}}'
    ].join('');
    document.head.appendChild(styleEl);
    root = document.createElement('div');
    root.id = 'neko-gal-curtain';
    root.setAttribute('aria-hidden', 'true');
    bgA = div('ngc-bg'); bgB = div('ngc-bg'); cgEl = div('ngc-cg'); cutEl = div('ngc-cut');
    root.appendChild(bgA); root.appendChild(bgB); root.appendChild(cgEl); root.appendChild(cutEl);
    document.body.appendChild(root);
    var x = document.createElement('button');
    x.type = 'button';
    x.id = 'neko-gal-curtain-x'; x.className = 'neko-dialog'; x.textContent = '✕'; x.title = tr('theater.endPerformance', 'End performance');
    x.setAttribute('aria-label', x.title);
    x.addEventListener('click', function (e) { e.stopPropagation(); requestEnd(); });
    document.body.appendChild(x);
    // neko-dialog-overlay: the desktop shell then lets the whole pet window take clicks
    // while it is shown (otherwise clicks on the scene fall through to the desktop).
    var adv = div('neko-dialog-overlay'); adv.id = 'neko-gal-advance';
    adv.addEventListener('click', function (e) {
      e.stopPropagation();
      // A click on her body still plays her touch motion; anywhere else: next line.
      if (tapHer(e.clientX, e.clientY)) return;
      sendInput({ kind: 'advance' });
    });
    document.body.appendChild(adv);
    var nx = div(''); nx.id = 'neko-gal-next'; nx.textContent = '▼';
    document.body.appendChild(nx);
    choicesEl = div(''); choicesEl.id = 'neko-gal-choices';
    choicesEl.className = 'neko-dialog';   // the desktop shell treats it as clickable
    document.body.appendChild(choicesEl);
  }
  var choicesEl = null;
  function tapHer(x, y) {
    var m = global.live2dManager, model = m && (m.currentModel || (m.getCurrentModel && m.getCurrentModel()));
    if (!model || typeof model.hitTest !== 'function') return false;
    try {
      var view = m.pixi_app.view, r = view.getBoundingClientRect(), scr = m.pixi_app.renderer.screen;
      var px = (x - r.left) * (scr.width / r.width), py = (y - r.top) * (scr.height / r.height);
      var b = model.getBounds();
      if (px < b.x || px > b.x + b.width || py < b.y || py > b.y + b.height) return false;
      var areas = model.hitTest(px, py) || [];
      if (!areas.length) return false;
      var area = typeof m._getPreferredTouchSetHitArea === 'function' ? m._getPreferredTouchSetHitArea(areas, null) : areas[0];
      if (typeof m._canTriggerTouchSetArea === 'function' && !m._canTriggerTouchSetArea(area)) return true;
      if (global.NekoAvatarClickShake && global.NekoAvatarClickShake.tap) global.NekoAvatarClickShake.tap(view);
      if (typeof m._playTouchSetWithFallback === 'function') m._playTouchSetWithFallback(area);
      return true;
    } catch (e) { return false; }
  }
  // Clicks / choices go back to the theater (same window: event; desktop: channel).
  var inputChan = null;
  try { inputChan = new BroadcastChannel('neko-gal-curtain'); } catch (e) { inputChan = null; }
  document.addEventListener('click', function (e) {
    if (!S.active || !HOST || !document.body.classList.contains('neko-gal-waiting')) return;
    // Theater in this same page (web): its own listener handles the click; one entry only.
    if (global.nekoTheaterRuntime && global.nekoTheaterRuntime.isActive && global.nekoTheaterRuntime.isActive()) return;
    var t = e.target;
    if (t && t.closest && t.closest('#react-chat-window-root') && !t.closest('input, textarea, button, a, [role="button"]')) sendInput({ kind: 'advance' });
  }, true);
  function sendInput(m) {
    var rt = global.nekoTheaterRuntime;
    // Theater in this page (web): one event. Theater in the chat window (desktop): the channel.
    if (rt && rt.isActive && rt.isActive()) { try { global.dispatchEvent(new CustomEvent('neko:gal-stage-input', { detail: m })); } catch (e) { } return; }
    if (inputChan) { try { inputChan.postMessage(m); } catch (e) { } }
  }
  function showChoices(list) {
    if (!choicesEl) return;
    choicesEl.innerHTML = '';
    (list || []).forEach(function (text, i) {
      var b = document.createElement('button');
      b.type = 'button'; b.className = 'ngc-choice'; b.textContent = text; b.style.animationDelay = (i * 90) + 'ms';
      b.addEventListener('click', function (e) { e.stopPropagation(); showChoices([]); sendInput({ kind: 'choose', text: text }); });
      choicesEl.appendChild(b);
    });
    choicesEl.classList.toggle('show', !!(list && list.length));
  }
  function div(cls) { var d = document.createElement('div'); d.className = cls; return d; }
  // 走位 / 表情 / 动作交给 gal-stage.js（原小剧场那一套）
  function stageEv(kind, detail) { try { global.dispatchEvent(new CustomEvent('neko:gal-stage', { detail: Object.assign({ kind: kind }, detail || {}) })); } catch (e) { } }
  // 桌面版：对话框是另一个窗口，压在幕布下面会被盖住——开演时把它提到最前
  function chatToFront() {
    // The furball box is shown in the character's window for the show (gal-mirror.js).
    if (global.__nekoGalChatHidden) return;
    try { var c = global.nekoChatWindow; if (c && c.bringToFront) { c.show && c.show(); c.bringToFront(); } } catch (e) { }
  }
  // During the show the furball box has no light edge or outer shadow: the hairline
  // around it against the backdrop looked like a seam.
  function chatStyle(on) {
    var st = document.getElementById('neko-gal-chat-style');
    if (!on) { if (st) st.remove(); document.body.classList.remove('neko-gal-chat-show'); return; }
    if (!st) {
      st = document.createElement('style'); st.id = 'neko-gal-chat-style';
      st.textContent = 'body.neko-gal-chat-show .compact-chat-surface-frame{border-color:transparent!important;box-shadow:none!important;}'
        + 'body.neko-gal-chat-show .compact-chat-surface-frame::before,body.neko-gal-chat-show .compact-chat-surface-frame::after{opacity:0!important;}';
      document.head.appendChild(st);
    }
    document.body.classList.add('neko-gal-chat-show');
  }
  // While the chat window is dragged its screen position changes every frame; the
  // backdrop under it and the hole in the curtain must follow the same frame, or the
  // desktop shows through for a moment (the trail) and the picture slides around.
  var lastSig = '';
  function frameSync() {
    S.frameSync = 0;
    if (!S.active || HOST) return;
    var rects = chatScreenRect();
    var sig = global.screenX + ',' + global.screenY + '|' + JSON.stringify(rects);
    if (sig !== lastSig) {
      lastSig = sig;
      if (holeChan) { try { holeChan.postMessage({ rect: rects }); } catch (e) { } }
      if (under && lastAt) paintUnder({ paint: underPic, at: lastAt });
    }
    S.frameSync = requestAnimationFrame(frameSync);
  }
  var holeChan = null;
  try { holeChan = new BroadcastChannel('neko-gal-curtain-hole'); } catch (e) { holeChan = null; }
  function chatScreenRect() {
    if (global.__nekoGalChatHidden) return null;   // box mirrored into the pet window: no hole
    // 对话框缩成毛球时：毛球是外壳单独的小窗，本来就浮在幕布上面——不挖洞（挖了反而露出一块桌面）
    if (safe(function () { return global.nekoChatWindow.isCollapsed(); }, false) === true) return null;
    // 对话框真正可见的部分：历史气泡 + 输入条 + 选项（比整个窗口小得多）
    var sel = '.compact-chat-surface-frame,.compact-export-history-bubble,[class*="suggest"],[class*="theater-header"],[class*="theater-bar"],button';
    // 每个看得见的部分一个洞（顶上的「结束演绎」和下面的对话框分开挖，不留一整条竖缝）
    var pad = 14, rects = [];
    // 对话框里的内容 + 弹出来的确认框（「结束演绎？」这类挂在 body 上，不在对话框根节点里）
    var list = [].slice.call(document.querySelectorAll('#react-chat-window-root ' + sel.split(',').join(',#react-chat-window-root ')))
      .concat([].slice.call(document.querySelectorAll('.modal-dialog,.neko-dialog,[role="dialog"] .modal-dialog')));
    list.forEach(function (e) {
      var r = e.getBoundingClientRect(), cs = getComputedStyle(e);
      if (r.width < 8 || r.height < 8 || cs.visibility === 'hidden' || cs.display === 'none' || +cs.opacity === 0) return;
      var q = { x: r.left - pad, y: r.top - pad, x2: r.right + pad, y2: r.bottom + pad };
      // 和已有的洞挨着 / 重叠就并成一个
      for (var i = 0; i < rects.length; i++) {
        var o = rects[i];
        if (q.x <= o.x2 + 20 && q.x2 >= o.x - 20 && q.y <= o.y2 + 20 && q.y2 >= o.y - 20) {
          o.x = Math.min(o.x, q.x); o.y = Math.min(o.y, q.y); o.x2 = Math.max(o.x2, q.x2); o.y2 = Math.max(o.y2, q.y2); return;
        }
      }
      rects.push(q);
    });
    // 只挖窗口里真正看得见的部分：对话框缩成毛球时窗口只有毛球那么大，超出窗口的气泡不算（否则会露出后面别的窗口）
    var W = global.innerWidth, H = global.innerHeight;
    rects = rects.map(function (o) { return { x: Math.max(0, o.x), y: Math.max(0, o.y), x2: Math.min(W, o.x2), y2: Math.min(H, o.y2) }; })
      .filter(function (o) { return o.x2 - o.x > 4 && o.y2 - o.y > 4; });
    if (!rects.length) return null;
    return rects.map(function (o) { return { x: global.screenX + o.x, y: global.screenY + o.y, w: o.x2 - o.x, h: o.y2 - o.y }; });
  }
  function sendHole() { if (holeChan && S.active) { try { holeChan.postMessage({ rect: chatScreenRect(), beat: true }); } catch (e) { } } }
  var hole = null;
  // The desktop theater runs in the chat window and pings ~3x/s (hole updates). If those
  // stop for a while during a show (window closed / reloaded / crashed) the curtain
  // closes itself instead of covering the desktop with no way out.
  var lastBeat = 0, remoteShow = false;
  setInterval(function () {
    if (HOST && S.active && remoteShow && Date.now() - lastBeat > 8000) stop('theater-window-gone');
  }, 2000);
  function applyHole() {
    if (!root) return;
    if (!hole || !S.active) { root.style.clipPath = ''; root.style.webkitClipPath = ''; return; }
    var W = global.innerWidth, H = global.innerHeight;
    // 外框 + 每个洞（evenodd：洞里的部分不画）
    var p = 'path(evenodd, "M0 0 L' + W + ' 0 L' + W + ' ' + H + ' L0 ' + H + ' Z ';
    (Array.isArray(hole) ? hole : [hole]).forEach(function (h) {
      var x = h.x - global.screenX, y = h.y - global.screenY, x2 = x + h.w, y2 = y + h.h;
      p += 'M' + x + ' ' + y + ' L' + x2 + ' ' + y + ' L' + x2 + ' ' + y2 + ' L' + x + ' ' + y2 + ' Z ';
    });
    p += '")';
    root.style.clipPath = p; root.style.webkitClipPath = p;
  }
  function curPicture() {
    if (cgEl && cgEl.classList.contains('show')) return cgEl.style.backgroundImage;
    var b = (bgA && bgA.classList.contains('show')) ? bgA : bgB;
    return b && b.classList.contains('show') ? b.style.backgroundImage : '';
  }
  // 幕布窗口把「现在铺的是哪张图」告诉对话框窗口：每次换图立刻发（不等下一次挖洞），两边同时开始淡入
  // Both windows track whether a picture is up; the theater re-renders when it flips.
  function markShowing(on) {
    on = !!on;
    if (S.showing === on) return;
    S.showing = on;
    try { var rt = global.nekoTheaterRuntime; if (rt && typeof rt.refresh === 'function') rt.refresh(); } catch (e) { }
  }
  function sendPaint() {
    if (!HOST || !holeChan) return;
    try { holeChan.postMessage({ paint: S.active ? curPicture() : '', at: { x: global.screenX, y: global.screenY, w: global.innerWidth, h: global.innerHeight } }); } catch (e) { }
  }
  if (holeChan) holeChan.onmessage = function (ev) {
    var d = ev.data || {};
    if (HOST && 'rect' in d) { hole = d.rect || null; lastBeat = Date.now(); applyHole(); sendPaint(); }
    else if (!HOST && 'paint' in d) { markShowing(!!(S.active && d.paint)); lastBeat = Date.now(); paintUnder(d); }
  };
  // 对话框窗口：洞里透出来的是桌面——在对话框底下垫同一块画面，看起来就是幕布接着铺过来
  // 一整块和桌宠窗口一样大、一样位置的底图（同样 cover 裁切），只露出对话框那几块——和幕布严丝合缝
  // 两层交替淡入（和幕布一样 1.2 秒），新图先解码好再换——不会先露出桌面再出图
  var under = null, underPic = '', underLayers = null;
  var lastAt = null;
  function paintUnder(d) {
    if (d && d.at) lastAt = d.at;
    if (!S.active || !d.at) { if (under) { under.remove(); under = null; underPic = ''; underLayers = null; } return; }
    if (!under) {
      under = document.createElement('div');
      under.id = 'neko-gal-curtain-under';
      underLayers = [document.createElement('div'), document.createElement('div')];
      underLayers.forEach(function (l) {
        l.style.cssText = 'position:absolute;inset:0;background:center/cover no-repeat;opacity:0;transition:opacity 1.2s ease;';
        under.appendChild(l);
      });
      document.body.insertBefore(under, document.body.firstChild);
    }
    var x = d.at.x - global.screenX, y = d.at.y - global.screenY, W = d.at.w, H = d.at.h;
    // 底色和幕布一样：图还没来时是深色，不是桌面
    under.style.cssText = 'position:fixed;pointer-events:none;z-index:-1;overflow:hidden;background:#0b0d14;left:' + x + 'px;top:' + y + 'px;width:' + W + 'px;height:' + H + 'px;';
    if (d.paint && d.paint !== underPic) {
      var pic = d.paint, m = /url\(["']?([^"')]+)["']?\)/.exec(pic);
      underPic = pic;
      (m ? preload(m[1]) : Promise.resolve(true)).then(function () {
        if (!underLayers || underPic !== pic) return;
        var cur = underLayers[0].style.opacity === '1' ? underLayers[0] : underLayers[1], next = cur === underLayers[0] ? underLayers[1] : underLayers[0];
        next.style.backgroundImage = pic;
        next.style.opacity = '1'; cur.style.opacity = '0';
      });
    }
    var rects = chatScreenRect() || [];
    // 多个矩形：用 path 拼（polygon 只能一条连续折线）
    var p = 'path(evenodd, "';
    rects.forEach(function (r) {
      var a = r.x - d.at.x, b = r.y - d.at.y, a2 = a + r.w, b2 = b + r.h;
      p += 'M' + a + ' ' + b + ' L' + a2 + ' ' + b + ' L' + a2 + ' ' + b2 + ' L' + a + ' ' + b2 + ' Z ';
    });
    p += '")';
    under.style.clipPath = rects.length ? p : 'inset(100%)';
  }

  function preload(url) {
    return new Promise(function (res) { var i = new Image(); i.onload = function () { res(true); }; i.onerror = function () { res(false); }; i.src = url; });
  }
  var bgSeq = 0;
  function setBg(url) {
    if (!url || url === S.bg) return;
    S.bg = url;
    var mine = ++bgSeq;   // a later load or the end of the show makes this one stale
    preload(url).then(function (ok) {
      if (!ok || mine !== bgSeq || !S.active || S.bg !== url) return;
      var cur = bgA.classList.contains('show') ? bgA : bgB, next = cur === bgA ? bgB : bgA;
      next.style.backgroundImage = 'url("' + url + '")';
      next.classList.add('show'); cur.classList.remove('show');
      markShowing(true);
      sendPaint();
    });
  }
  function setBgm(url) {
    if (!S.active || !url || url === S.bgm) return;
    S.bgm = url;
    // 全页只有一个配乐播放器（脚本重载时旧的那个也接着用，不会两首一起响）
    if (!audio) audio = global.__nekoGalCurtainAudio || null;
    if (!audio) { audio = new Audio(); audio.loop = true; audio.volume = 0; global.__nekoGalCurtainAudio = audio; }
    var target = 0.32;
    fade(audio, 0, 600, function () {
      if (!S.active || S.bgm !== url) return;   // 淡出期间演出结束了 / 又换了曲：不再放这一首
      audio.src = url;
      audio.play().then(function () { if (S.active && S.bgm === url) fade(audio, target, 1500); else audio.pause(); })
        .catch(function () { /* 自动播放被拦：下一次用户点击后再放 */ });
    });
  }
  // 同一时间只有一个淡入淡出在改音量：新的一次开始，旧的那次立刻作废（以前收场的淡出会被换曲的淡入盖掉，曲子停不下来）
  var fadeToken = 0;
  function fade(a, to, ms, done) {
    var my = ++fadeToken, from = a.volume, t0 = Date.now();
    (function step() {
      if (my !== fadeToken) return;
      var k = Math.min(1, (Date.now() - t0) / ms);
      a.volume = Math.max(0, Math.min(1, from + (to - from) * k));
      // 用定时器不用 requestAnimationFrame：窗口被挡住时 rAF 会停，淡出就卡在半路
      if (k < 1) setTimeout(step, 30); else if (done) done();
    })();
  }
  function showCg(kind, url) {
    if (kind === 'cutin' || kind === 'item') {
      cutEl.style.backgroundImage = 'url("' + url + '")';
      cutEl.classList.add('show');
    } else {
      cgEl.style.backgroundImage = 'url("' + url + '")';
      cgEl.className = 'ngc-cg show' + (kind === 'memory' ? ' memory' : '');
      document.body.classList.add('neko-gal-cg-full');
      stageEv('cg', { full: true });
      sendPaint();
    }
  }
  function hideCg() {
    cgEl.classList.remove('show'); cutEl.classList.remove('show');
    if (document.body.classList.contains('neko-gal-cg-full')) stageEv('cg', { full: false });
    var wasFull = cgEl.classList.contains('show') || document.body.classList.contains('neko-gal-cg-full');
    document.body.classList.remove('neko-gal-cg-full');
    S.cg = null; S.cgLeft = 0;
    if (wasFull) sendPaint();
  }

  // ---------------------------------------------------------------- 素材来源（设置里选的）
  var sourcesP = null;
  function loadSources(retry) {
    if (sourcesP && !retry) return sourcesP;
    sourcesP = fetch(API + '/sources', { cache: 'no-store' }).then(function (r) { return r.json(); })
      .then(function (b) { S.sources = b && b.ok ? b : null; return S.sources; }).catch(function () { return null; })
      .then(function (src) {
        // The service starts on first use and the first answer can fail; try once more.
        if (src) return src;
        if (retry) { sourcesP = null; return null; }   // do not pin a failure for the rest of the page
        return new Promise(function (res) { setTimeout(res, 3000); }).then(function () { return loadSources(true); });
      });
    return sourcesP;
  }
  function canGenImage() { return !!(S.sources && S.sources.effective && S.sources.effective.image); }
  function canGenMusic() { return !!(S.sources && S.sources.effective && S.sources.effective.music); }

  // ---------------------------------------------------------------- 场景：从文字里读出 地点 / 时间 / 天气 / 氛围
  var PLACES = ['教室', '天台', '图书馆', '车站', '站台', '便利店', '咖啡馆', '咖啡店', '书店', '花店', '面包店', '店里', '河边', '河堤', '海边', '沙滩',
                '公园', '神社', '游乐园', '摩天轮', '街', '巷', '桥', '房间', '卧室', '客厅', '家', '走廊', '操场', '校门', '鞋柜', '校园', '屋檐', '医院', '码头', '小镇', '书房', '阳台', '沙发', '书桌'];
  function readScene(text) {
    text = String(text || '');
    var where = '', best = -1;
    PLACES.forEach(function (p) {
      var i = text.indexOf(p);
      if (p === '家') { var mm = /(?:回|在|到|她|我|你|他)家/.exec(text); i = mm ? mm.index + mm[0].length - 1 : -1; }
      if (i >= 0 && (best < 0 || i < best || (i === best && p.length > where.length))) { best = i; where = p; }
    });
    var time = (/(深夜|凌晨|夜里|晚上|夜晚)/.exec(text) || /(黄昏|傍晚|夕阳)/.exec(text) || /(清晨|早上|早晨)/.exec(text) || /(中午|午后|下午|白天)/.exec(text) || [])[1] || '';
    var weather = (/(大雨|暴雨|小雨|下雨|雨)/.exec(text) || /(下雪|雪)/.exec(text) || /(晴|阳光|阴天)/.exec(text) || [])[1] || '';
    var mood = (/(紧张|不安|害怕)/.exec(text) || /(伤感|难过|离别|寂寞)/.exec(text) || /(回忆|小时候|从前)/.exec(text) ||
                /(甜蜜|心动|告白)/.exec(text) || /(温暖|温柔|热闹|轻松)/.exec(text) || [])[1] || '日常';
    return { setting: where, time: time, weather: weather, mood: mood };
  }
  function describe(sc) {
    var p = [];
    if (sc.setting) p.push('地点：' + sc.setting);
    if (sc.time) p.push('时间：' + sc.time);
    if (sc.weather) p.push('天气：' + sc.weather);
    if (sc.mood) p.push('氛围：' + sc.mood);
    return p.join('；');
  }

  // ---------------------------------------------------------------- 找图 / 要图
  var lib = { bg: [], bgm: [], at: 0 };
  function loadLibrary() {
    if (Date.now() - lib.at < 60000) return Promise.resolve(lib);
    return Promise.all([
      fetch(API + '/media', { cache: 'no-store' }).then(function (r) { return r.json(); }).catch(function () { return {}; }),
      fetch(API + '/library', { cache: 'no-store' }).then(function (r) { return r.ok ? r.json() : {}; }).catch(function () { return {}; })
    ]).then(function (r) {
      var items = (r[0] && r[0].items) || [];
      lib.bg = items.filter(function (x) { return x.bg && x.bg.url; }).map(function (x) { return { url: x.bg.url, text: x.text || '' }; });
      lib.bgm = items.filter(function (x) { return x.bgm && x.bgm.url; }).map(function (x) { return { url: x.bgm.url, text: (x.text || '') + ' ' + (x.bgm.mood || '') }; });
      // 官方素材库（有的话）排在前面
      var off = (r[1] && r[1].items) || [];
      lib.bg = off.filter(function (x) { return x.type === 'bg'; }).map(function (x) { return { url: x.url, text: (x.tags || []).join(' ') + ' ' + (x.title || '') }; }).concat(lib.bg);
      lib.bgm = off.filter(function (x) { return x.type === 'bgm'; }).map(function (x) { return { url: x.url, text: (x.tags || []).join(' ') + ' ' + (x.title || '') }; }).concat(lib.bgm);
      lib.at = Date.now();
      return lib;
    });
  }
  var PLACE_CLASS = [['room', /房间|卧室|客厅|书房|沙发|书桌|家/], ['shop', /店|咖啡|超市/], ['clinic', /医院|诊所/], ['classroom', /教室/], ['library', /图书馆/],
                     ['roof', /天台|屋顶|阳台/], ['station', /车站|站台/], ['sea', /海|沙滩|堤|码头/], ['shrine', /神社/], ['amuse', /游乐|摩天轮/],
                     ['campus', /校园|操场|校门|走廊|鞋柜/], ['park', /公园/], ['river', /河/], ['street', /街|路|巷|桥|镇|屋檐/]];
  // 只看「地点：」那一段（场景名、氛围里的字不算——「回家」的场景名不该把天台归成房间）
  function classOf(t) {
    var m = /地点：([^；]*)/.exec(t); t = m ? m[1] : t;
    for (var i = 0; i < PLACE_CLASS.length; i++) if (PLACE_CLASS[i][1].test(t)) return PLACE_CLASS[i][0];
    return null;
  }
  function pick(list, desc, sameClass) {
    var want = classOf(desc), best = null, score = 0;
    if (sameClass && !want) return null;   // 认不出是什么地方：不借别处的图（宁可留着上一张）
    list.forEach(function (x, i) {
      if (sameClass && classOf(x.text) !== want) return;
      var s = 0.5;   // 同一类地点本身就算匹配
      for (var k = 0; k < desc.length - 1; k++) { var bi = desc.substr(k, 2); if (/[^\s：；]{2}/.test(bi) && x.text.indexOf(bi) >= 0) s += 1; }
      s -= i * 0.0001;
      if (s > score) { score = s; best = x; }
    });
    return best;
  }
  function requestMedia(desc, want) {
    return fetch(API + '/media', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ text: desc, lines: 6, want: want }) })
      .then(function (r) { return r.json(); }).then(function (b) {
        if (!b.ok) return null;
        if (b.cached) return b.result;
        return poll('/media/' + b.media_id, 90);
      }).catch(function () { return null; });
  }
  function poll(path, tries) {
    return new Promise(function (res) {
      (function tick(n) {
        fetch(API + path, { cache: 'no-store' }).then(function (r) { return r.json(); }).then(function (b) {
          if (b.state === 'done' || b.state === 'failed' || n <= 0) { res(b.result || null); return; }
          setTimeout(function () { tick(n - 1); }, 4000);
        }).catch(function () { if (n <= 0) res(null); else setTimeout(function () { tick(n - 1); }, 6000); });
      })(tries);
    });
  }

  // 一幕（剧本的 chapter）只定一次背景：同一幕里每段旁白都去要图，会把兵器房换成书房、又换回来
  function applyScene(text, chapter) {
    if (chapter) {
      if (chapter === S.chapter) return;
      S.chapter = chapter;
    }
    var sc = readScene(text);
    var desc = describe(sc);
    // 认不出地名（镖局、古宅、飞船……）：直接用这段场景文字本身去要图，不让幕布空着
    if (!sc.setting && String(text || '').trim()) desc = '场景：' + String(text).trim().slice(0, 120) + (desc ? '；' + desc : '');
    if (!desc || desc === S.sceneKey) return;
    S.sceneKey = desc;
    stageEv('scene', { scene: sc });
    Promise.all([loadLibrary(), loadSources()]).then(function () {
      if (!S.active || S.sceneKey !== desc) return;   // a newer scene (or the end) superseded this lookup
      var b = pick(lib.bg, desc, true);
      if (b) setBg(b.url);
      var m = pick(lib.bgm, desc, false);
      if (m) setBgm(m.url);
      var want = [];
      if (!S.active || S.sceneKey !== desc) return;   // show ended / switched off meanwhile
      if (!b && canGenImage()) want.push('bg');
      if (!m && canGenMusic()) want.push('bgm');
      if (!want.length) return;
      requestMedia(desc, want).then(function (r) {
        if (!r || !S.active || S.sceneKey !== desc) return;   // 演完了才画好：不再换图 / 放曲
        if (r.bg && r.bg.url) setBg(r.bg.url);
        if (r.bgm && r.bgm.url) setBgm(r.bgm.url);
        lib.at = 0;
      });
    });
  }

  // ---------------------------------------------------------------- 插图：立绘做不到的动作 / 情绪高点
  // 立绘做不到的全身动作（含古风 / 奇幻里常见的骑马、拔剑、推门出发……）
  var CG_ACT = /牵(住|起)?.{0,3}手|拥抱|抱住|抱紧|搂|靠在.{0,4}肩|依偎|背起|摔倒|扶住|跑(过来|过去)|蹲(下|在)|踮(起)?脚|递(给|过来|到)|接过|撑(着)?伞|写(字|信|下)|捧着|戴上|围上|/.source +
    /翻身上马|上马|策马|勒马|骑(着|上)|拔(出)?(剑|刀)|挥(剑|刀)|出鞘|推开.{0,6}门|跨出门|并肩|一前一后|踏(出|进|入)|跃|攀|拉(住|起)你/.source;
  CG_ACT = new RegExp(CG_ACT);
  // 特写：叙述里出现的物件（递过来的东西、匣子里的剑、桌上的信……）
  var CG_ITEM = /(手机|屏幕|信|照片|礼物|戒指|钥匙|车票|便当|花束|发卡|围巾|木匣|匣|剑|刀|玉佩|信物|文书|地图|令牌|灯笼|酒|茶|书|铃|簪|伞|画)/;
  var CG_PEAK = /喜欢你|告白|对不起|哭了|眼泪|泪水|笑着哭|别走|等我|一定回来|约定|发誓/;
  // 很久没有插图时（一整幕都是普通台词），下一段场景叙述就画一张，不让整场只有背景
  var CG_QUIET_LINES = 8;
  function maybeCg(line) {
    if (S.cg) {
      // 还在画（一张约 20 秒）：不算停留时间，等画好再从头数；等太久（剧情已走远）就放弃这张
      if (S.cg.pending) { S.cg.waited = (S.cg.waited || 0) + 1; if (S.cg.waited > 6) hideCg(); return; }
      S.cgLeft -= 1;
      if (S.cgLeft <= 0) hideCg();
      return;
    }
    S.quiet = (S.quiet || 0) + 1;
    if (S.cgCount >= 8 || !canGenImage()) return;
    var text = line.text || '';
    var act = CG_ACT.test(text), peak = CG_PEAK.test(text), item = !act && line.type === 'narration' && CG_ITEM.test(text);
    var quiet = !act && !peak && !item && line.type === 'narration' && S.quiet >= CG_QUIET_LINES && text.length >= 12;
    if (!act && !peak && !item && !quiet) return;
    if (quiet) act = true;
    S.quiet = 0;
    var key = text.replace(/\s+/g, '').slice(0, 30);
    if (S.cgShown[key]) return;
    S.cgShown[key] = 1;
    S.cgCount += 1;
    var kind = item ? 'item' : (act ? 'event' : 'memory');
    var before = S.lines.slice(-3, -1).map(function (x) { return x.text; });
    var body = { heroine: S.heroine || '', scene: S.sceneKey.replace(/地点：|时间：|天气：|氛围：/g, '').replace(/；/g, '，'), before: before, line: text,
                 cg: { kind: kind, show: text.slice(0, 110), because: (before[before.length - 1] || '这一刻').slice(0, 110) } };
    var mine = S.cg = { kind: kind, pending: true };
    S.cgLeft = kind === 'item' ? 2 : 3;
    fetch(API + '/cg', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
      .then(function (r) { return r.json(); }).then(function (b) {
        if (!b.ok) return null;
        if (b.cached) return b.result;
        return poll('/media/' + b.media_id, 60);
      }).then(function (r) {
        // A late answer for an older request (hidden, replaced, or a previous show) is dropped.
        if (S.cg !== mine || !mine.pending) return;
        var url = r && r.cg && r.cg.url;
        if (!url) { hideCg(); return; }
        mine.pending = false;
        preload(url).then(function (ok) {
          if (S.cg !== mine) return;
          if (ok) showCg(kind, url); else hideCg();   // failed image: keep the backdrop and her
        });
      }).catch(function () { if (S.cg === mine && mine.pending) hideCg(); });
  }

  // ✕：请剧场正式结束这一场（和对话框里的「结束演绎」同一条路）；剧场跑在别的窗口时经频道转过去
  var endChan = null;
  try { endChan = new BroadcastChannel('neko-gal-curtain-end'); endChan.onmessage = function (ev) { localEnd((ev.data || {}).confirmed); }; } catch (e) { endChan = null; }
  function localEnd(confirmed, selector) {
    var rt = global.nekoTheaterRuntime;
    if (rt && rt.isActive && rt.isActive() && rt.requestEnd) {
      try { rt.requestEnd(confirmed ? { confirmed: true, selector: selector || null } : undefined); } catch (e) { }
      return true;
    }
    return false;
  }
  // ✕：确认框就在点 ✕ 的这个窗口里弹（桌宠窗口在最上面，别的窗口弹的框点不到），确认后再让剧场结束
  // The selector page must be opened inside the confirm click itself (a later
  // window.open is blocked by the desktop window policy); the theater then reuses it.
  function openSelectorNow() {
    if (!S.storyId) return null;
    var url = '/theater?story_id=' + encodeURIComponent(S.storyId);
    try {
      if (typeof global.openOrFocusWindow === 'function') {
        return global.openOrFocusWindow(url, 'neko_theater', 'width=1100,height=760,menubar=no,toolbar=no,location=no,status=no', { navigateOnReuse: true });
      }
      return global.open(url, 'neko_theater');
    } catch (e) { return null; }
  }
  function askEnd(onConfirmed) {
    var msg = tr('theater.endConfirm', 'End the current performance?');
    if (typeof global.showConfirm === 'function') {
      return Promise.resolve(global.showConfirm(msg, tr('theater.endPerformance', 'End performance'), {
        okText: tr('common.confirm', 'Confirm'), cancelText: tr('common.cancel', 'Cancel'), danger: true, skin: 'theater',
        onResolve: function (ok) { if (ok && onConfirmed) onConfirmed(); }
      }));
    }
    var ok = global.confirm(msg);
    if (ok && onConfirmed) onConfirmed();
    return Promise.resolve(ok);
  }
  var endWatch = 0;
  function requestEnd() {
    var selector = null;
    askEnd(function () { selector = openSelectorNow(); }).then(function (ok) {
      if (!ok) return;
      if (localEnd(true, selector)) return;
      if (endChan) { try { endChan.postMessage({ t: 'end', confirmed: true }); } catch (e) { } }
      // Nobody answered (chat window closed / reloaded / crashed): close the curtain here.
      clearTimeout(endWatch);
      endWatch = setTimeout(function () { if (S.active) stop('end-unanswered'); }, 2000);
    });
  }

  // ---------------------------------------------------------------- 接主程序剧场
  function start() {
    if (S.active || !enabled()) return;
    ensure();
    S.active = true; S.cgCount = 0; S.cgShown = {}; S.lines = []; S.sceneKey = ''; S.bg = ''; S.bgm = ''; S.chapter = ''; S.quiet = CG_QUIET_LINES - 2;
    clearBackdrops();
    root.classList.add('on');
    document.body.classList.add('neko-gal-curtain-on');
    stageEv('begin');
    sourcesP = null;   // every show reads the current settings / service state
    loadSources();
    log('start', S.storyId);
  }
  function clearBackdrops() {
    bgSeq += 1;   // pending background loads no longer apply
    [bgA, bgB].forEach(function (b) { if (b) { b.classList.remove('show'); b.style.backgroundImage = ''; } });
  }
  function stop(reason) {
    if (!S.active) return;
    S.active = false;
    clearBackdrops();
    // The in-window furball box (gal-mirror.js) and its click area go away with the show.
    try { if (global.nekoGalMirror) global.nekoGalMirror.hide(); } catch (e) { }
    showChoices([]);
    document.body.classList.remove('neko-gal-waiting');
    remoteShow = false;
    markShowing(false);
    clearTimeout(endWatch);
    hideCg();
    if (root) root.classList.remove('on');
    document.body.classList.remove('neko-gal-curtain-on');
    if (audio) fade(audio, 0, 900, function () { try { audio.pause(); audio.removeAttribute('src'); audio.load(); } catch (e) { } });
    S.bgm = ''; S.sceneKey = ''; S.chapter = '';
    stageEv('end');
    log('stop', reason || '');
  }

  // 同一页面里的剧场（网页版）发 window 事件；桌面版剧场在独立聊天窗口，经 BroadcastChannel 过来。
  // 两条都会收到时（剧场和幕布在同一页），按 kind+revision+index 去重。
  var seen = {};
  function onStage(d) {
    if (d.kind === 'waiting' || d.kind === 'choices' || d.kind === 'advance' || d.kind === 'choose') { handle(d); return; }
    var k = [d.kind, d.sessionId || '', d.revision || '', d.index === undefined ? '' : d.index, (d.text || '').slice(0, 20)].join('|');
    if (seen[k] && Date.now() - seen[k] < 1500) return;
    seen[k] = Date.now();
    handle(d);
  }
  global.addEventListener('neko:theater-stage', function (ev) { onStage((ev && ev.detail) || {}); });
  try {
    var bc = new BroadcastChannel('neko-gal-curtain');
    bc.onmessage = function (ev) {
      var d = (ev && ev.data) || {};
      // Stage events from another window: that window owns the show, so watch its heartbeat.
      if (HOST && d.kind !== 'end' && !(global.nekoTheaterRuntime && global.nekoTheaterRuntime.isActive && global.nekoTheaterRuntime.isActive())) {
        remoteShow = true; lastBeat = Math.max(lastBeat, Date.now());
      }
      onStage(d);
    };
  } catch (e) { }
  // 幕布只在有她的那个窗口（桌宠 / 网页首页）铺；独立聊天窗口里只负责「隐藏旁白」的判断
  // 有她的窗口才铺幕布：桌面版的独立聊天窗口（body.electron-chat-window）页面里也有 live2d-container，要排除
  var HOST = !!document.getElementById('live2d-container') && !(document.body && document.body.classList.contains('electron-chat-window'))
             && !/\/chat(\?|$)/.test(global.location.pathname);

  function handle(d) {
    if (!HOST) {
      // 对话框窗口：演出期间保持在幕布前面（点到桌宠窗口时外壳会把它提上去，所以每隔几秒、每句台词都再提一次）
      if (d.kind === 'snapshot' || d.kind === 'performance' || d.kind === 'line') {
        S.active = enabled();
        chatStyle(S.active);
        if (S.active) {
          chatToFront();
          sendHole();
          if (!S.raiseTimer) S.raiseTimer = setInterval(function () { if (S.active) sendHole(); }, 300);
          if (!S.frameSync) S.frameSync = requestAnimationFrame(frameSync);
        }
      } else if (d.kind === 'end') {
        S.active = false;
        chatStyle(false);
        if (S.frameSync) { cancelAnimationFrame(S.frameSync); S.frameSync = 0; }
        lastSig = '';
        if (S.raiseTimer) { clearInterval(S.raiseTimer); S.raiseTimer = 0; }
        if (holeChan) { try { holeChan.postMessage({ rect: null }); } catch (e) { } }
        if (under) { under.remove(); under = null; }
        underPic = ''; underLayers = null;
        markShowing(false);
      }
      return;
    }
    try {
      if (d.kind === 'snapshot') {
        S.storyId = d.storyId || S.storyId;
        if (d.catgirlName) S.heroine = String(d.catgirlName);
        S.scene = d.scene || S.scene;
        start();
        if (!S.active) return;   // curtain switched off: no backdrop work, no generation requests
        if (d.scene && d.scene.summary) applyScene(d.scene.summary, d.scene.chapter);
        if (d.scene && d.scene.terminal) hideCg();
      } else if (d.kind === 'performance') {
        start();
        if (!S.active) return;
        // 换场：这一段的场景旁白（没有就用节点梗概）决定背景
        var narr = (d.groups || []).filter(function (g) { return g.type === 'narration'; }).map(function (g) { return g.text; }).join('。');
        // 有幕名时按幕换景，背景用这一幕的梗概（比单段旁白完整）；没有幕名才看旁白
        if (d.scene && d.scene.chapter) applyScene(d.scene.summary || narr || '', d.scene.chapter);
        else applyScene(narr || (d.scene && d.scene.summary) || '');
      } else if (d.kind === 'line') {
        if (!S.active) return;
        S.lines.push({ type: d.type, text: d.text });
        if (S.lines.length > 40) S.lines.shift();
        stageEv('line', { type: d.type, text: d.text });
        maybeCg({ type: d.type, text: d.text });
      } else if (d.kind === 'waiting') {
        document.body.classList.toggle('neko-gal-waiting', !!d.on);
      } else if (d.kind === 'choices') {
        showChoices(S.active ? d.options : []);
      } else if (d.kind === 'end') {
        stop(d.reason);
      }
    } catch (e) {
      S.lastError = String(e && e.message || e);
    }
  }

  global.nekoGalCurtain = {
    // Narration is hidden only while the curtain really shows a picture; with no
    // background / illustration (no library, generation off, service down) the
    // dialog box keeps narration and actions exactly as before.
    // Confirm in this visible window, open the selector in the click, then end the show.
    requestEnd: function () { requestEnd(); },
    hidesNarration: function () { return S.active && !!S.showing; },
    enabled: enabled,
    setEnabled: function (on) { try { localStorage.setItem(KEY_ON, on ? 'on' : 'off'); } catch (e) { } if (!on) stop('disabled'); return enabled(); },
    state: function () { return { active: S.active, storyId: S.storyId, scene: S.sceneKey, bg: S.bg, bgm: S.bgm, cg: S.cg, cgCount: S.cgCount, sources: !!S.sources, lastError: S.lastError }; },
    _debug: { readScene: readScene, start: start, stop: stop, applyScene: applyScene, maybeCg: maybeCg }
  };
})(window);
