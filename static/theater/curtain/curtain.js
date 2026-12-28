/*!
 * curtain.js — the theater's curtain: the built-in theater's backdrop behind the desktop
 * character during a show (part of static/theater, driven by app-theater-runtime.js).
 *
 * The main app runs the theater as usual (story, her replies, voice and input all belong to the
 * app); this file only lays a curtain behind her on the desktop:
 *   - backdrop: on each new scene, find a picture from the scene text (place / time / weather /
 *     mood) among previously generated backgrounds; when the configured sources allow generation,
 *     ask the theater's stage-media service to draw one (swapped in once ready, never leaving a blank);
 *   - illustration (CG): when the narration has an action a Live2D model cannot do (holding
 *     hands, a hug, handing over an umbrella...) or an emotional peak, show a full-screen
 *     illustration for a few lines;
 *   - cut-in: a small frame in a corner (an item being handed over, a line on a phone...); she stays;
 *   - music: change tracks with the scene mood.
 * She is the app's own desktop model, untouched: draggable, clickable, expressions and motions as
 * usual; the curtain sits behind her (z-index below #live2d-container) and takes no clicks itself.
 * Dialogue stays in the app's furball chat box (on desktop mirror.js shows it in this window).
 *
 * Input: window 'neko:theater-stage' events from app-theater-runtime.js (snapshot / performance /
 * line / waiting / choices / end), or the same messages over BroadcastChannel 'neko-gal-curtain'
 * when the theater runs in the desktop chat window.
 * API: /api/theater-numeric/stage/* (the theater's stage-media routes), through
 * window.nekoTheaterTransport.requestJson. Generated files come back as
 * /api/theater-numeric/stage/files/<name> URLs.
 * Diagnostics: window.nekoGalCurtain.state()
 */
(function (global) {
  'use strict';
  if (global.nekoGalCurtain) return;
  // The theater's stage-media routes (main_routers/numeric_theater_stage.py, under /api/theater-numeric).
  var API = '/api/theater-numeric/stage';
  // Every request goes through the theater's shared transport (static/js/theater_transport.js):
  // it adds the main app's CSRF headers to POSTs and returns the parsed JSON (with _status).
  function api(path, method, body) {
    var T = global.nekoTheaterTransport;
    if (!T || typeof T.requestJson !== 'function') return Promise.reject(new Error('theater transport unavailable'));
    var opts = { method: method || 'GET' };
    if (body !== undefined) opts.body = body;
    return Promise.resolve(T.requestJson(API + path, opts));
  }
  var KEY_ON = 'neko.galCurtain.enabled';

  function enabled() { try { return localStorage.getItem(KEY_ON) !== 'off'; } catch (e) { return true; } }
  // Reuse the theater's own locale keys (all 8 locales already carry them).
  function tr(key, fallback) {
    try { var v = typeof global.t === 'function' ? global.t(key) : ''; return v && v !== key ? v : fallback; } catch (e) { return fallback; }
  }
  // Silent unless window.__nekoGalDebug is set (e.g. from the devtools console).
  function log() {
    if (!global.__nekoGalDebug) return;
    try { var a = [].slice.call(arguments); a.unshift('[gal-curtain]'); console.debug.apply(console, a); } catch (e) { }
  }

  var S = { active: false, storyId: '', sessionId: '', scene: null, sceneKey: '', bg: '', bgm: '', cg: null, cgLeft: 0, cgCount: 0, cgShown: {},
            lines: [], sources: null, lastError: '' };
  var root = null, bgA = null, bgB = null, cgEl = null, cutEl = null, styleEl = null, audio = null;

  // ---------------------------------------------------------------- Layers
  function ensure() {
    if (root) return;
    styleEl = document.createElement('style');
    styleEl.id = 'neko-gal-curtain-style';
    styleEl.textContent = [
      // Behind her: #live2d-container is z-index 10, the curtain 5; no layer takes the mouse.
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
      // Top-right close button ends the show (the desktop shell treats .neko-dialog elements as clickable).
      '#neko-gal-curtain-x,#neko-gal-sources-btn{position:fixed;right:22px;top:22px;z-index:2147483000;width:40px;height:40px;border-radius:50%;display:none;',
      'align-items:center;justify-content:center;font:600 18px/1 system-ui,sans-serif;color:#fff;cursor:pointer;pointer-events:auto;',
      'background:rgba(18,18,22,.55);backdrop-filter:blur(6px);border:1px solid rgba(255,255,255,.22);user-select:none;}',
      'body.neko-gal-curtain-on #neko-gal-curtain-x,body.neko-gal-curtain-on #neko-gal-sources-btn{display:flex;}',
      // dark-mode.css dims every class containing "-icon" at night; these two are white on black in both themes.
      '#neko-gal-curtain-x .nk-icon,#neko-gal-sources-btn .nk-icon{filter:none;}',
      // Next to the close button: a small panel to switch picture / music generation during a show.
      '#neko-gal-sources-btn{right:72px;}',
      '#neko-gal-sources{position:fixed;right:22px;top:72px;z-index:2147483000;display:none;min-width:230px;padding:8px 14px;border-radius:12px;',
      'background:rgba(18,18,22,.84);backdrop-filter:blur(8px);border:1px solid rgba(255,255,255,.22);color:#fff;font:14px/1.4 system-ui,sans-serif;pointer-events:auto;}',
      'body.neko-gal-curtain-on #neko-gal-sources.show{display:block;}',
      '#neko-gal-sources label{display:flex;align-items:center;gap:8px;padding:6px 0;cursor:pointer;}',
      '#neko-gal-sources label.off{opacity:.55;cursor:default;}',
      '#neko-gal-sources small{margin-left:auto;opacity:.75;}',
      // During the show her floating buttons, lock and return button are hidden and unclickable
      // (she can still be clicked; dragging is blocked during the show, see live2d-interaction.js).
      'body.neko-gal-curtain-on [id$="-floating-buttons"],body.neko-gal-curtain-on [id$="-lock-icon"],',
      'body.neko-gal-curtain-on [id$="-return-button-container"],body.neko-gal-curtain-on #agent-task-hud,',
      'body.neko-gal-curtain-on #status-toast{display:none!important;visibility:hidden!important;pointer-events:none!important;clip-path:inset(50%)!important;}',
      // After calling her back the app writes inline display/visibility/opacity !important on the
      // floating buttons (inline beats the stylesheet); it never writes clip-path, which hides them.
      // Full-screen CG: she steps behind it (the illustration already shows her); cut-ins keep her.
      'body.neko-gal-cg-full #live2d-container{opacity:0!important;transition:opacity .5s ease;}',
      // Click anywhere on the scene (behind her) for the next line; she stays clickable.
      '#neko-gal-advance{position:fixed;inset:0;z-index:11;display:none;cursor:pointer;background:transparent;pointer-events:auto;}',
      'body.neko-gal-curtain-on.neko-gal-waiting #neko-gal-advance{display:block;}',
      '#neko-gal-next{position:fixed;left:50%;bottom:7vh;transform:translateX(-50%);z-index:12;display:none;color:#fff;font-size:20px;',
      'text-shadow:0 1px 6px rgba(0,0,0,.6);pointer-events:none;animation:ngc-bob 1s ease-in-out infinite;}',
      'body.neko-gal-curtain-on.neko-gal-waiting #neko-gal-next{display:block;}',
      '@keyframes ngc-bob{0%,100%{transform:translate(-50%,0);opacity:1}50%{transform:translate(-50%,5px);opacity:.55}}',
      // Choices float over the scene, like a visual-novel player.
      '#neko-gal-choices{position:fixed;left:max(4vw,calc(31% - 230px));top:38%;transform:translateY(-50%);z-index:30;display:none;',
      'flex-direction:column;gap:14px;width:min(460px,44vw);font-family:"Microsoft YaHei","PingFang SC",system-ui,sans-serif;pointer-events:auto;}',
      // YaHei draws the curly quotes one em wide: in these four languages neko-ui.css (section 10) has a face for them alone.
      // Its glyphs are taller: with the line height YaHei has at 18px a choice is as high with quotes as without.
      '#neko-gal-choices:is(:lang(en),:lang(ru),:lang(es),:lang(pt)){font-family:"Neko Latin Quotes","Microsoft YaHei","PingFang SC",system-ui,sans-serif;line-height:24px;}',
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
    x.id = 'neko-gal-curtain-x'; x.className = 'neko-dialog'; setIcon(x, 'x', '\u2715'); x.title = tr('theater.endPerformance', 'End performance');
    x.setAttribute('aria-label', x.title);
    x.addEventListener('click', function (e) { e.stopPropagation(); requestEnd(); });
    document.body.appendChild(x);
    var g = document.createElement('button');
    g.type = 'button';
    g.id = 'neko-gal-sources-btn'; g.className = 'neko-dialog'; setIcon(g, 'gear', '\u2699'); g.title = tr('theater.galSourcesButton', 'Pictures and music');
    g.setAttribute('aria-label', g.title);
    g.addEventListener('click', function (e) { e.stopPropagation(); toggleSourcesPanel(); });
    document.body.appendChild(g);
    srcPanel = div('neko-dialog'); srcPanel.id = 'neko-gal-sources';
    srcPanel.addEventListener('click', function (e) { e.stopPropagation(); });
    document.body.appendChild(srcPanel);
    // neko-dialog-overlay: the desktop shell then lets the whole pet window take clicks
    // while it is shown (otherwise clicks on the scene fall through to the desktop).
    var adv = div('neko-dialog-overlay'); adv.id = 'neko-gal-advance';
    adv.addEventListener('click', function (e) {
      e.stopPropagation();
      // A click on her body still plays her touch motion; anywhere else: next line. During a
      // full-screen CG she is hidden behind it, so the click always advances.
      if (!document.body.classList.contains('neko-gal-cg-full') && tapHer(e.clientX, e.clientY)) return;
      sendInput({ kind: 'advance' });
    });
    document.body.appendChild(adv);
    var nx = div(''); nx.id = 'neko-gal-next'; nx.textContent = '▼';
    document.body.appendChild(nx);
    choicesEl = div(''); choicesEl.id = 'neko-gal-choices';
    choicesEl.className = 'neko-dialog';   // the desktop shell treats it as clickable
    document.body.appendChild(choicesEl);
  }
  // Icon from the shared registry (static/avatar/avatar-ui-icons.js); the character is the fallback on a page without it.
  function setIcon(button, name, fallback) {
    if (global.NekoIcons) button.appendChild(global.NekoIcons.create(name));
    else button.textContent = fallback;
  }
  var choicesEl = null, srcPanel = null;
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
    // Also while a line is still typing or playing (no 'waiting' yet): the runtime then speeds the
    // text up or keeps the click for the next wait, as a click on the box in its own page does.
    if (!S.active || !HOST) return;
    // Theater in this same page (web): its own listener handles the click; one entry only.
    if (global.nekoTheaterRuntime && global.nekoTheaterRuntime.isActive && global.nekoTheaterRuntime.isActive()) return;
    var t = e.target;
    if (t && t.closest && t.closest('#react-chat-window-root') && !t.closest('input, textarea, button, a, [role="button"]')) sendInput({ kind: 'advance' });
  }, true);
  function sendInput(m) {
    var rt = global.nekoTheaterRuntime;
    // Theater in this page (web): one event. Theater in the chat window (desktop): the channel.
    // Addressed to the show on stage, so a second theater window ignores it.
    m = Object.assign({ sessionId: S.sessionId || '' }, m);
    // The page's own runtime only when it runs the show on the curtain: a show of another
    // theater window (a later snapshot moved the curtain to it) gets its inputs over the channel.
    // A runtime that has no session yet takes only unnamed inputs.
    var own = rt && rt.isActive && rt.isActive() ? runtimeSession(rt) : null;
    if (own !== null && (!m.sessionId || own === m.sessionId)) {
      try { global.dispatchEvent(new CustomEvent('neko:gal-stage-input', { detail: m })); } catch (e) { }
      return;
    }
    // Over the channel every theater window hears it and an unnamed input would act on all of
    // them: without a known show, send nothing.
    if (!m.sessionId) return;
    postStage(m);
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
  // Positions / expressions / actions are staged by stage.js.
  // Whether she is on stage, for a staging module that loads late (stageReplay): a dialogue or
  // action line brings her in, and a scene in another place sends her off, by the same place
  // rule stage.js uses (DemoVNDirector.sceneEnv; the first scene of a show never does).
  function trackStagePlace(sc) {
    var D = global.DemoVNDirector, prev = S.stageEnv, env = null;
    try { env = D && typeof D.sceneEnv === 'function' ? D.sceneEnv({ id: 'gal', setting: sc.setting, time: sc.time, weather: sc.weather, mood: sc.mood }, prev) : null; } catch (e) { env = null; }
    if (!env) return;
    var same = !!(prev && (env.samePlace || prev.setting === env.setting));
    if (prev && !same) S.onStage = false;
    S.stageEnv = env;
  }
  function stageEv(kind, detail) { try { global.dispatchEvent(new CustomEvent('neko:gal-stage', { detail: Object.assign({ kind: kind }, detail || {}) })); } catch (e) { } }

  // ---------------------------------------------------------------- Windows: heartbeat and narration state
  // Desktop: the theater runs in the chat window and the curtain in the character's window. During
  // a show the chat box is mirrored into this window (mirror.js) and the chat window is hidden,
  // so nothing has to show through the curtain. The two windows still talk over the stage channel:
  //   - the chat window sends 'curtain-beat' every second; if the beats stop for a while during a
  //     show (window closed / reloaded / crashed) the curtain closes itself instead of covering the
  //     desktop with no way out. The chat window is hidden during the show and Chromium may
  //     throttle its timers (down to about once a minute after five minutes hidden), so after two
  //     quiet seconds this (visible) window asks with 'curtain-ping' and the chat window answers
  //     from its message handler, which is not throttled. Only a window that answers nothing
  //     for the whole timeout counts as gone;
  //   - the character's window sends 'curtain-showing' whenever a picture goes up or away and in
  //     reply to every beat, so the chat window knows a curtain is really being shown. Nothing
  //     hides the narration any more: the sticky chat box is mirrored into this window instead.
  //     A chat page open on its own (web /chat_full with no home page) hears no answer and keeps
  //     its ordinary suggestion buttons (state().host is false).
  var WIN_ID = Math.random().toString(36).slice(2);
  var BEAT_MS = 1000, BEAT_TIMEOUT_MS = 8000;
  function postStage(m) {
    if (!inputChan) return;
    // Heartbeat traffic names the session this window shows / runs (unless the message names one).
    try { inputChan.postMessage(Object.assign({ from: WIN_ID, sessionId: S.sessionId || '' }, m)); } catch (e) { }
  }
  // Theater side: an answer or a ping from a host showing another session says nothing about ours.
  function forOurShow(d) { return !d.sessionId || !S.sessionId || String(d.sessionId) === S.sessionId; }
  var lastBeat = 0, remoteShow = false;
  // Theater side: when a window showing the curtain last spoke. HOST_TIMEOUT_MS covers a
  // throttled hidden chat window too: the visible host pings after two quiet seconds.
  var hostSeenAt = 0, hostWas = false, HOST_TIMEOUT_MS = 6000;
  function hostPresent() { return HOST || (S.active && hostSeenAt > 0 && Date.now() - hostSeenAt < HOST_TIMEOUT_MS); }
  // The theater re-renders when a host appears or goes away (suggestion buttons vs floating choices).
  function checkHost() {
    var now = hostPresent();
    if (now === hostWas) return;
    hostWas = now;
    try { var rt = global.nekoTheaterRuntime; if (rt && typeof rt.refresh === 'function') rt.refresh(); } catch (e) { }
  }
  function hostSpoke() { if (!HOST) { hostSeenAt = Date.now(); checkHost(); } }
  setInterval(function () {
    if (!HOST || !S.active || !remoteShow) return;
    var quiet = Date.now() - lastBeat;
    if (quiet > BEAT_TIMEOUT_MS) stop('theater-window-gone');
    else if (quiet > BEAT_MS * 2) postStage({ kind: 'curtain-ping' });
  }, 2000);
  function beat() {
    checkHost();
    if (!S.active) { clearInterval(S.beatTimer); S.beatTimer = 0; return; }
    postStage({ kind: 'curtain-beat', sessionId: S.sessionId || '', showing: !!(S.active && curPicture()) });
  }
  function curPicture() {
    if (cgEl && cgEl.classList.contains('show')) return cgEl.style.backgroundImage;
    var b = (bgA && bgA.classList.contains('show')) ? bgA : bgB;
    return b && b.classList.contains('show') ? b.style.backgroundImage : '';
  }
  // Character's window: recompute after every picture change and tell the other window.
  // The message is the host's answer to the beats (hostSpoke), not a narration switch: nothing
  // hides the narration any more, so the "on" field carries no rendering meaning.
  function syncShowing() {
    if (!HOST) return;
    postStage({ kind: 'curtain-showing', on: S.active && !!curPicture() });
  }

  function preload(url) {
    return new Promise(function (res) { var i = new Image(); i.onload = function () { res(true); }; i.onerror = function () { res(false); }; i.src = url; });
  }
  var bgSeq = 0, shownBg = '';
  function setBg(url) {
    if (!url || url === S.bg) return;
    S.bg = url;
    var mine = ++bgSeq;   // a later load or the end of the show makes this one stale
    preload(url).then(function (ok) {
      // A picture that failed to load is forgotten, so a later scene may ask for it again;
      // the one on screen stays.
      if (!ok) { if (mine === bgSeq && S.bg === url) S.bg = shownBg; return; }
      if (mine !== bgSeq || !S.active || S.bg !== url) return;
      shownBg = url;
      var cur = bgA.classList.contains('show') ? bgA : bgB, next = cur === bgA ? bgB : bgA;
      next.style.backgroundImage = 'url("' + url + '")';
      next.classList.add('show'); cur.classList.remove('show');
      syncShowing();
    });
  }
  function setBgm(url) {
    if (!S.active || !url || url === S.bgm) return;
    S.bgm = url;
    // One music player per page (reused if the script is loaded again, so two tracks never overlap).
    if (!audio) audio = global.__nekoGalCurtainAudio || null;
    if (!audio) { audio = new Audio(); audio.loop = true; audio.volume = 0; global.__nekoGalCurtainAudio = audio; }
    var target = 0.32;
    fade(audio, 0, 600, function () {
      if (!S.active || S.bgm !== url) return;   // show ended / track changed during the fade-out
      audio.src = url;
      var play = function () {
        return audio.play().then(function () { if (S.active && S.bgm === url) fade(audio, target, 1500); else audio.pause(); });
      };
      play().catch(function () {
        // Autoplay blocked: try again on the next click, if this track still belongs to the running show.
        document.addEventListener('pointerdown', function () {
          if (S.active && S.bgm === url) play().catch(function () { });
        }, { once: true, capture: true });
      });
    });
  }
  // Only one fade changes the volume at a time: a new fade cancels the previous one (otherwise the
  // closing fade-out could be overridden by a track-change fade-in and the music never stopped).
  var fadeToken = 0;
  function fade(a, to, ms, done) {
    var my = ++fadeToken, from = a.volume, t0 = Date.now();
    (function step() {
      if (my !== fadeToken) return;
      var k = Math.min(1, (Date.now() - t0) / ms);
      a.volume = Math.max(0, Math.min(1, from + (to - from) * k));
      // setTimeout, not requestAnimationFrame: rAF pauses while the window is covered, freezing the fade.
      if (k < 1) setTimeout(step, 30); else if (done) done();
    })();
  }
  // Which avatar the app shows (same rule as app-audio-playback.js): the visible container first,
  // then lanlan_config. Only a Live2D model steps behind a full-screen illustration
  // (body.neko-gal-cg-full hides #live2d-container) and is staged by stage.js; a VRM / MMD /
  // PNGTuber avatar would cover the illustration, so it gets corner close-ups and no staging,
  // while backdrops and music work as usual.
  function shown(id) {
    var el = document.getElementById(id);
    return !!(el && el.style && el.style.display !== 'none' && !(el.classList && el.classList.contains('hidden')));
  }
  function avatarKind() {
    if (shown('vrm-container')) return 'vrm';
    if (shown('mmd-container')) return 'mmd';
    if (shown('pngtuber-container')) return 'pngtuber';
    var cfg = global.lanlan_config || {};
    var mt = String(cfg.model_type || '').toLowerCase(), sub = String(cfg.live3d_sub_type || '').toLowerCase();
    if (mt === 'pngtuber') return 'pngtuber';
    if (mt === 'live3d' && (sub === 'vrm' || sub === 'mmd')) return sub;
    if (mt === 'vrm' || mt === 'mmd') return mt;
    return 'live2d';
  }
  function showCg(kind, url) {
    if (kind === 'cutin' || kind === 'item' || avatarKind() !== 'live2d') {
      cutEl.style.backgroundImage = 'url("' + url + '")';
      cutEl.classList.add('show');
    } else {
      cgEl.style.backgroundImage = 'url("' + url + '")';
      cgEl.className = 'ngc-cg show' + (kind === 'memory' ? ' memory' : '');
      document.body.classList.add('neko-gal-cg-full');
      stageEv('cg', { full: true });
      syncShowing();
    }
  }
  function hideCg() {
    if (!cgEl) { S.cg = null; S.cgLeft = 0; return; }   // layers never built (chat window)
    cgEl.classList.remove('show'); cutEl.classList.remove('show');
    if (document.body.classList.contains('neko-gal-cg-full')) stageEv('cg', { full: false });
    var wasFull = cgEl.classList.contains('show') || document.body.classList.contains('neko-gal-cg-full');
    document.body.classList.remove('neko-gal-cg-full');
    S.cg = null; S.cgLeft = 0;
    if (wasFull) syncShowing();
  }

  // ---------------------------------------------------------------- Media sources (chosen in settings)
  var sourcesP = null;
  // Bumped when a POST /sources succeeds: a GET that started before then may carry the old
  // value and must not overwrite the choice just saved. A failed POST invalidates nothing.
  var srcWriteSeq = 0;
  function loadSources(retry) {
    if (sourcesP && !retry) return sourcesP;
    var seq = srcWriteSeq;
    sourcesP = api('/sources')
      .then(function (b) {
        if (seq !== srcWriteSeq) return S.sources;   // a write happened meanwhile: keep its answer
        S.sources = b && b.ok ? b : null; return S.sources;
      }).catch(function () { return null; })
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
  // Values stored by POST /api/theater-numeric/stage/sources for "on" / "off" of each source.
  var SRC_ON = { image: 'api', music: 'plugin' }, SRC_OFF = { image: 'off', music: 'off' };
  // Sources that could run (image API configured / music plugin installed) but are still off.
  function askable(src) {
    var st = (src && src.status) || {}, out = [];
    ['image', 'music'].forEach(function (k) { if (src && src[k] === SRC_OFF[k] && st[k] && st[k].available) out.push(k); });
    return out;
  }
  // Store a choice server-side (sources.json); when a source just became usable, redo the scene.
  // Writes go one at a time, in the order they were made: the transport may await its headers
  // before sending, and the server's lock does not keep arrival order, so overlapping writes
  // could land in either order. In turn, each answer is newer than the ones before and is applied.
  // When the latest write fails, earlier ones may still have landed: read what the server holds.
  var srcPostSeq = 0, srcQueue = Promise.resolve();
  function applySources(b) {
    srcWriteSeq += 1;   // a read already under way is stale
    var had = { image: canGenImage(), music: canGenMusic() };
    S.sources = b; sourcesP = Promise.resolve(b);
    renderSourcesPanel();
    if (S.active && S.sceneArgs && ((!had.image && canGenImage()) || (!had.music && canGenMusic()))) {
      var a = S.sceneArgs; S.sceneKey = ''; S.chapter = ''; applyScene(a[0], a[1]);
    }
  }
  function postSources(body) {
    var my = ++srcPostSeq;
    var run = srcQueue.then(function () {
      return api('/sources', 'POST', body).then(function (b) { return b && b.ok ? b : null; }, function () { return null; });
    }).then(function (b) {
      if (b) { applySources(b); return b; }
      if (my !== srcPostSeq) return S.sources;   // a later write follows and settles the state
      return api('/sources').then(function (g) {
        if (g && g.ok && my === srcPostSeq) applySources(g);
        return null;   // this write failed
      }, function () { return null; });
    });
    srcQueue = run.catch(function () { });
    return run;
  }
  // Generation stays off until the user agrees: images send scene text and lines to the image
  // service filled in under API settings (may charge per image, at most one quality redraw per
  // picture); scene music runs the music plugin on this computer and asks the chat model for a
  // short scene description. One dialog per page covers whatever is available and still off;
  // "Not now" stores nothing (asked again on a later page load), and the panel next to the close
  // button changes the choice at any time during a show.
  var consentAsked = false;
  function askConsent() {
    var ask = askable(S.sources);
    if (consentAsked || !ask.length) return;
    consentAsked = true;
    if (typeof global.showConfirm !== 'function') return;   // no dialog available: stay off
    var parts = [tr('theater.galMediaConsentIntro', 'This show can make its own pictures and music. Allow it?')];
    if (ask.indexOf('image') >= 0) parts.push(tr('theater.galImageConsent',
      '- Backgrounds and illustrations: scene descriptions and lines are sent to the image service set in API settings, which may charge per image. Each picture takes at most two requests (one redraw if the first fails the quality check). Your chat model also writes a short scene description before each background (up to 3 attempts per scene) and one prompt per illustration; a call refused for rate limiting is retried automatically.'));
    if (ask.indexOf('music') >= 0) parts.push(tr('theater.galMusicConsent',
      '- Scene music: composed on this computer by the music plugin (it uses the GPU and a lot of memory for a few minutes per track). Your chat model first writes a short description of the scene (up to 3 attempts per scene; a call refused for rate limiting is retried automatically).'));
    parts.push(tr('theater.galMediaConsentLater', 'You can change this at any time during a show with the "Pictures and music" button next to the close button.'));
    Promise.resolve(global.showConfirm(parts.join('\n\n'), tr('theater.galMediaConsentTitle', 'Pictures and music for the show'), {
      okText: tr('theater.galMediaConsentYes', 'Allow'), cancelText: tr('theater.galMediaConsentNo', 'Not now'), skin: 'theater'
    })).then(function (ok) {
      if (!ok) return;
      var body = {};
      ask.forEach(function (k) { body[k] = SRC_ON[k]; });
      return postSources(body);
    }).catch(function () { });
  }
  // The settings panel: one switch per source; a source that is not set up is shown disabled.
  function renderSourcesPanel() {
    if (!srcPanel) return;
    srcPanel.innerHTML = '';
    var src = S.sources || {}, st = src.status || {};
    [['image', 'theater.galSourcesImages', 'Generate pictures'], ['music', 'theater.galSourcesMusic', 'Generate scene music']].forEach(function (row) {
      var k = row[0], avail = !!(st[k] && st[k].available);
      var label = document.createElement('label');
      var box = document.createElement('input');
      box.type = 'checkbox'; box.checked = src[k] === SRC_ON[k]; box.disabled = !avail;
      box.addEventListener('change', function () {
        var b = {}; b[k] = box.checked ? SRC_ON[k] : SRC_OFF[k];
        box.disabled = true;
        postSources(b).then(function (r) { if (!r) renderSourcesPanel(); });   // failed: show the stored state again
      });
      var name = document.createElement('span'); name.textContent = tr(row[1], row[2]);
      label.appendChild(box); label.appendChild(name);
      if (!avail) {
        label.className = 'off';
        var why = document.createElement('small'); why.textContent = tr('theater.galSourcesUnavailable', 'Not set up');
        label.appendChild(why);
      }
      srcPanel.appendChild(label);
    });
  }
  function toggleSourcesPanel(on) {
    if (!srcPanel) return;
    var show = on === undefined ? !srcPanel.classList.contains('show') : !!on;
    srcPanel.classList.toggle('show', show);
    if (!show) return;
    renderSourcesPanel();
    loadSources(true).then(function () { renderSourcesPanel(); });   // re-read: settings may have changed
  }

  // ---------------------------------------------------------------- Scene: place / time / weather / mood from text
  // Story text follows the user's language. The Simplified Chinese lists are the original ones;
  // each is extended with Traditional Chinese and Japanese spellings that cannot occur in
  // Simplified Chinese text (so Simplified Chinese results are unchanged) and with English
  // words, matched case-insensitively as whole words. Japanese words written only with
  // characters Chinese also uses (e.g. the words for rooftop, room, night) are consulted only
  // when nothing else matched.
  // Lookbehind is missing before Safari 16.4: there a word boundary stands in for it (same
  // result for the letter-initial English words used here); elsewhere the pattern is unchanged.
  var LOOKBEHIND = (function () { try { return new RegExp('(?<![a-z])a').test('a'); } catch (e) { return false; } })();
  function en(words) { return (LOOKBEHIND ? '(?<![a-z])' : '\\b') + '(?:' + words + ')(?![a-z])'; }
  // One capture group over: original alternatives | extra CJK alternatives | English words.
  function rx(base, more, english) {
    return new RegExp('(' + [base, more, english ? en(english) : ''].filter(Boolean).join('|') + ')', 'i');
  }
  var PLACES = ['教室', '天台', '图书馆', '车站', '站台', '便利店', '咖啡馆', '咖啡店', '书店', '花店', '面包店', '店里', '河边', '河堤', '海边', '沙滩',
                '公园', '神社', '游乐园', '摩天轮', '街', '巷', '桥', '房间', '卧室', '客厅', '家', '走廊', '操场', '校门', '鞋柜', '校园', '屋檐', '医院', '码头', '小镇', '书房', '阳台', '沙发', '书桌'];
  var PLACES_MORE = [
    // Traditional Chinese
    '天臺', '圖書館', '車站', '站臺', '咖啡館', '書店', '麵包店', '店裡', '店裏', '河邊', '海邊', '沙灘', '公園', '遊樂園', '摩天輪',
    '橋', '房間', '臥室', '客廳', '操場', '校門', '鞋櫃', '校園', '屋簷', '醫院', '碼頭', '小鎮', '書房', '陽台', '陽臺', '沙發', '書桌',
    // Japanese
    '図書館', '駅', 'コンビニ', 'カフェ', '喫茶店', 'パン屋', '海辺', '浜辺', '砂浜', '遊園地', '観覧車', '居間', 'リビング', '下駄箱',
    '体育館', '実家', '我が家', 'わが家', '川辺', 'ベランダ'];
  var PLACES_SHARED = ['屋上', '部屋', '寝室', '廊下', '校庭', '病院', '保健室', '自宅', '本屋', '月台', '便利商店', '河原', '路地', '学校', '校舎'];
  var PLACE_EN = new RegExp(en('classrooms?|rooftops?|roof|librar(?:y|ies)|(?:train )?stations?|platforms?|convenience stores?|caf[eé]s?|coffee shops?' +
    '|bookstores?|bookshops?|flower shops?|baker(?:y|ies)|riverbanks?|riverside|rivers?|beach(?:es)?|seaside|shore|sea|ocean' +
    '|amusement park|theme park|ferris wheel|parks?|shrines?|temples?|streets?|alley(?:way)?s?|bridges?|bedrooms?|living rooms?|study room|rooms?' +
    '|home|house|apartment|corridors?|hallways?|school ?gates?|school ?yard|playground|campus|' + (LOOKBEHIND ? '(?<!after )' : '') + 'school|hospital|clinic|infirmary' +
    '|piers?|docks?|harbou?r|town|balcony|sofa|couch|desk|gym(?:nasium)?|shops?|stores?'), 'i');
  // Earliest place in the text wins; at the same position the longer word wins.
  function firstPlace(text, list) {
    var where = '', best = -1;
    list.forEach(function (p) {
      var i = text.indexOf(p);
      if (p === '家') { var mm = /(?:回|在|到|她|我|你|他)家/.exec(text); i = mm ? mm.index + mm[0].length - 1 : -1; }
      if (i >= 0 && (best < 0 || i < best || (i === best && p.length > where.length))) { best = i; where = p; }
    });
    return { at: best, word: where };
  }
  // Each list is in priority order (night before dusk before morning before daytime, ...).
  var TIME = [rx('深夜|凌晨|夜里|晚上|夜晚', '夜裡|夜更け', 'midnight|late at night|night(?:time)?|tonight|evening'),
              rx('黄昏|傍晚|夕阳', '黃昏|夕陽|夕暮れ|夕焼け|日暮れ', 'dusk|sunset|twilight|sundown'),
              rx('清晨|早上|早晨', '明け方|夜明け', 'dawn|daybreak|sunrise|morning'),
              rx('中午|午后|下午|白天', '午後|放課後|昼休み|昼下がり', 'noon|midday|afternoon|daytime|after school|lunch ?break')];
  var TIME_SHARED = [/(真夜中|夜中|夜)/, /(夕方)/, /(早朝|朝)/, /(正午|昼)/];
  var WEATHER = [rx('大雨|暴雨|小雨|下雨|雨', '', 'heavy rain|rain(?:s|ing|y|ed|fall)?|downpour|drizzl(?:e|ing)|(?:thunder)?storms?'),
                 rx('下雪|雪', '', 'snow(?:s|ing|y|fall)?|blizzard'),
                 rx('晴|阳光|阴天', '陽光|陰天|日差し|曇り', 'sunny|sunshine|sunlight|clear sky|cloudy|overcast')];
  var MOOD = [rx('紧张|不安|害怕', '緊張|怖い|こわい', 'nervous|tense|anxious|afraid|scared|fear(?:ful)?|uneasy'),
              rx('伤感|难过|离别|寂寞', '傷感|難過|離別|悲しい|寂しい|切ない|別れ', 'sad(?:ness)?|lonely|loneliness|farewell|goodbye|parting'),
              rx('回忆|小时候|从前', '回憶|小時候|從前|思い出|子供の頃|幼い頃', 'memor(?:y|ies)|childhood|long ago|nostalgi[ac]'),
              rx('甜蜜|心动|告白', '心動|ドキドキ', 'sweet|heart (?:beat|racing|pounding)|confess(?:ion|es|ed)?|in love'),
              rx('温暖|温柔|热闹|轻松', '溫暖|溫柔|熱鬧|輕鬆|温かい|優しい|賑やか|楽しい', 'warm|gentle|cheerful|lively|relaxed|cozy|cosy')];
  var MOOD_SHARED = [/(恐怖)/, /(恋)/];
  function firstOf(list, text) {
    for (var i = 0; i < list.length; i++) { var m = list[i].exec(text); if (m) return m[1].toLowerCase(); }
    return '';
  }
  function readScene(text) {
    text = String(text || '');
    var hit = firstPlace(text, PLACES.concat(PLACES_MORE)), where = hit.word;
    // Without lookbehind PLACE_EN cannot skip "after school" itself: blank that word out first
    // (same length, so positions stay comparable with the CJK hit).
    var em = PLACE_EN.exec(LOOKBEHIND ? text : text.replace(/after school(?! ?(?:gates?|yard))(?![a-z])/gi, function (m) { return m.slice(0, 6) + '######'; }));
    if (em && (hit.at < 0 || em.index < hit.at)) where = em[0].toLowerCase();
    if (!where) where = firstPlace(text, PLACES_SHARED).word;
    var time = firstOf(TIME, text) || firstOf(TIME_SHARED, text);
    var weather = firstOf(WEATHER, text);
    var mood = firstOf(MOOD, text) || firstOf(MOOD_SHARED, text) || '日常';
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

  // ---------------------------------------------------------------- Finding / requesting pictures
  // Backgrounds and tracks generated earlier, matched by scene text (re-read at most once a minute).
  var lib = { bg: [], bgm: [], at: 0 };
  function loadLibrary() {
    if (Date.now() - lib.at < 60000) return Promise.resolve(lib);
    return api('/media').catch(function () { return null; })
      .then(function (r) {
        // Failed (service still starting, a network blip): keep what we had and ask again next scene.
        if (!r || !Array.isArray(r.items)) return lib;
        var items = r.items;
        lib.bg = items.filter(function (x) { return x.bg && x.bg.url; }).map(function (x) { return { url: x.bg.url, text: x.text || '' }; });
        lib.bgm = items.filter(function (x) { return x.bgm && x.bgm.url; }).map(function (x) { return { url: x.bgm.url, text: (x.text || '') + ' ' + (x.bgm.mood || '') }; });
        lib.at = Date.now();
        return lib;
      });
  }
  // [class, Simplified Chinese, other languages (Traditional Chinese / Japanese / English)]
  var PLACE_CLASS = [['room', /房间|卧室|客厅|书房|沙发|书桌|家/, rx('房間|臥室|客廳|書房|沙發|書桌|部屋|寝室|居間|リビング|自宅|実家|我が家|わが家', '', 'bedrooms?|living rooms?|study room|rooms?|home|house|apartment|sofa|couch|desk')],
                     ['shop', /店|咖啡|超市/, rx('喫茶|カフェ|コンビニ|パン屋|本屋|麵包', '', 'shops?|stores?|caf[eé]s?|coffee shops?|baker(?:y|ies)|bookstores?|bookshops?|supermarkets?')],
                     ['clinic', /医院|诊所/, rx('醫院|診所|病院|保健室|クリニック', '', 'hospitals?|clinics?|infirmary')],
                     ['classroom', /教室/, rx('', '', 'classrooms?')],
                     ['library', /图书馆/, rx('圖書館|図書館', '', 'librar(?:y|ies)')],
                     ['roof', /天台|屋顶|阳台/, rx('天臺|屋頂|陽台|陽臺|屋上|ベランダ', '', 'rooftops?|roof|balcon(?:y|ies)|terrace')],
                     ['station', /车站|站台/, rx('車站|站臺|月台|駅|ホーム', '', '(?:train )?stations?|platforms?')],
                     ['sea', /海|沙滩|堤|码头/, rx('沙灘|碼頭|浜|港', '', 'sea|seaside|beach(?:es)?|ocean|shore|piers?|docks?|harbou?r')],
                     ['shrine', /神社/, rx('', '', 'shrines?|temples?')],
                     ['amuse', /游乐|摩天轮/, rx('遊樂|摩天輪|遊園地|観覧車', '', 'amusement park|theme park|ferris wheel|carnival')],
                     ['campus', /校园|操场|校门|走廊|鞋柜/, rx('校園|操場|校門|鞋櫃|廊下|校庭|下駄箱|体育館|體育館|學校|学校|校舎', '', 'campus|school ?yard|school ?gates?|playground|corridors?|hallways?|gym(?:nasium)?|school')],
                     ['park', /公园/, rx('公園', '', 'parks?')],
                     ['river', /河/, rx('川辺|河原|川', '', 'rivers?|riverbanks?|riverside|stream')],
                     ['street', /街|路|巷|桥|镇|屋檐/, rx('橋|鎮|屋簷|路地|町', '', 'streets?|roads?|alley(?:way)?s?|bridges?|town|downtown|eaves|sidewalk')]];
  // Only the place part of a description counts (words in a scene name or mood do not: a scene
  // called "going home" must not turn a rooftop into a room). The Chinese patterns are tried
  // first for every class; the other-language ones only on a recognised place name.
  function classOf(t) {
    var m = /地点：([^；]*)/.exec(t), seg = m ? m[1] : t, i;
    for (i = 0; i < PLACE_CLASS.length; i++) if (PLACE_CLASS[i][1].test(seg)) return PLACE_CLASS[i][0];
    if (m) for (i = 0; i < PLACE_CLASS.length; i++) if (PLACE_CLASS[i][2].test(seg)) return PLACE_CLASS[i][0];
    return null;
  }
  // Score of the last pick(): 0.5 means "same kind of place" only, no shared words.
  var lastPickScore = 0;
  function stripLabels(t) { return String(t || '').replace(/(?:地点|时间|天气|氛围|场景)：/g, ' '); }
  function pick(list, desc, sameClass) {
    var want = classOf(desc), best = null, score = 0, core = stripLabels(desc);
    lastPickScore = 0;
    if (sameClass && !want) return null;   // unknown kind of place: keep the previous picture rather than borrow one
    list.forEach(function (x, i) {
      if (sameClass && classOf(x.text) !== want) return;
      var s = 0.5;   // the same kind of place already counts as a match
      // Scored on the scene values only: the labels describe() adds (地点 / 时间 / 天气 / 氛围 /
      // 场景) are in every description and would make any track look like a match.
      var text = stripLabels(x.text);
      for (var k = 0; k < core.length - 1; k++) { var bi = core.substr(k, 2); if (/[^\s：；]{2}/.test(bi) && text.indexOf(bi) >= 0) s += 1; }
      // Later entries lose a little, relative to the list length, so ties go to the earlier
      // one however long the library grows (a fixed step per entry would eat the 0.5 base).
      s -= (i / list.length) * 0.01;
      if (s > score) { score = s; best = x; }
    });
    lastPickScore = score;
    return best;
  }
  // UI language (zh-CN, en, ja ...): the service writes the scene card's readable fields in it.
  function uiLang() { try { return String((global.i18next && global.i18next.language) || document.documentElement.lang || ''); } catch (e) { return ''; } }
  // onPartial(result) sees every unfinished status, so a finished background goes up while
  // the music (which may wait minutes for memory) is still being made.
  // Music can take 600 s (waiting for memory) + 900 s (composing), and a job may wait up to
  // 1800 s for another job of the same scene, so the page keeps polling while the job runs
  // and the scene is still on stage (alive()); MEDIA_POLLS is only a backstop above that.
  var MEDIA_POLLS = 1200;   // x 4 s = 80 min
  function requestMedia(desc, want, onPartial, alive) {
    return api('/media', 'POST', { text: desc, lines: 6, want: want, lang: uiLang() }).then(function (b) {
        if (!b.ok) return null;
        if (b.cached) return b.result;
        return poll('/media/' + b.media_id, MEDIA_POLLS, onPartial, alive);
      }).catch(function () { return null; });
  }
  function poll(path, tries, onPartial, alive) {
    return new Promise(function (res) {
      (function tick(n) {
        if (alive && !alive()) { res(null); return; }   // show ended / scene moved on: stop asking
        api(path).then(function (b) {
          // A job that is gone (404 media_not_found, e.g. pruned after a restart) ends the wait;
          // other errors (503 while the service restarts) are retried like a network error.
          var gone = b._status === 404 || b.reason === 'media_not_found';
          if (b.state === 'done' || b.state === 'failed' || gone || n <= 0) { res(b.result || null); return; }
          if (onPartial && b.result) { try { onPartial(b.result); } catch (e) { } }
          setTimeout(function () { tick(n - 1); }, 4000);
        }).catch(function () { if (n <= 0) res(null); else setTimeout(function () { tick(n - 1); }, 6000); });
      })(tries);
    });
  }

  // One backdrop per act (the story's chapter): asking again for every narration line within an
  // act would swap e.g. an armoury for a study and back.
  function applyScene(text, chapter) {
    S.sceneArgs = [text, chapter];
    if (chapter) {
      if (chapter === S.chapter) return;
      S.chapter = chapter;
    }
    var sc = readScene(text);
    var desc = describe(sc);
    // Unrecognised place (an escort agency, an old mansion, a spaceship...): ask with the scene
    // text itself so the curtain is not left empty.
    if (!sc.setting && String(text || '').trim()) desc = '场景：' + String(text).trim().slice(0, 120) + (desc ? '；' + desc : '');
    if (!desc || desc === S.sceneKey) return;
    S.sceneKey = desc;
    S.stageScene = sc;
    trackStagePlace(sc);
    stageEv('scene', { scene: sc });
    Promise.all([loadLibrary(), loadSources()]).then(function () {
      if (!S.active || S.sceneKey !== desc) return;   // a newer scene (or the end) superseded this lookup
      var b = pick(lib.bg, desc, true);
      if (b) setBg(b.url);
      var m = pick(lib.bgm, desc, false);
      // Music has no place filter: a track that shares no words with the scene is only a
      // stand-in. It plays when nothing plays yet, and a new track is still asked for.
      var mMatched = !!m && lastPickScore > 0.5;
      if (m && (mMatched || !S.bgm)) setBgm(m.url);
      var want = [];
      if (!S.active || S.sceneKey !== desc) return;   // show ended / switched off meanwhile
      if (!b && canGenImage()) want.push('bg');
      if (!mMatched && canGenMusic()) want.push('bgm');
      if ((!b && !canGenImage()) || (!mMatched && !canGenMusic())) askConsent();
      if (!want.length) return;
      var early = '';
      requestMedia(desc, want, function (r) {
        if (!S.active || S.sceneKey !== desc || !(r.bg && r.bg.url) || r.bg.url === early) return;
        early = r.bg.url;
        setBg(early);
      }, function () { return S.active && S.sceneKey === desc; }).then(function (r) {
        if (!r || !S.active || S.sceneKey !== desc) return;   // ready after the show / scene moved on: drop it
        if (r.bg && r.bg.url && r.bg.url !== early) setBg(r.bg.url);
        if (r.bgm && r.bgm.url) setBgm(r.bgm.url);
        lib.at = 0;
      });
    });
  }

  // ---------------------------------------------------------------- Illustrations: actions a model cannot do / emotional peaks
  // Whole-body actions a Live2D model cannot perform (including period / fantasy staples such as
  // mounting a horse, drawing a sword, pushing a door open to set off...).
  var CG_ACT = /牵(住|起)?.{0,3}手|拥抱|抱住|抱紧|搂|靠在.{0,4}肩|依偎|背起|摔倒|扶住|跑(过来|过去)|蹲(下|在)|踮(起)?脚|递(给|过来|到)|接过|撑(着)?伞|写(字|信|下)|捧着|戴上|围上|/.source +
    /翻身上马|上马|策马|勒马|骑(着|上)|拔(出)?(剑|刀)|挥(剑|刀)|出鞘|推开.{0,6}门|跨出门|并肩|一前一后|踏(出|进|入)|跃|攀|拉(住|起)你/.source;
  // Other languages: Traditional Chinese / Japanese spellings (never valid Simplified Chinese) and English.
  CG_ACT = new RegExp(CG_ACT +
    '|牽(住|起)?.{0,3}手|擁抱|抱緊|摟|跑(過來|過去)|遞(給|過來|到)|接過|撐(著)?傘|寫(字|信|下)|捧著|圍上|翻身上馬|上馬|策馬|勒馬|騎(著|上)|拔(出)?劍|揮劍|推開.{0,6}門|跨出門|並肩|一前一後|踏(出|進)|躍' +
    '|手をつな|手を繋|手を握|抱きしめ|抱きつ|寄り添|もたれ|おんぶ|転ん|駆け寄|しゃがみ|手渡|差し出|受け取|傘を差|傘をさ|手紙を書|馬に乗|剣を抜|刀を抜|扉を開|ドアを開|並んで歩|飛び込' +
    '|' + en('hold(?:s|ing)? (?:her |his |my |your |their )?hands?|held (?:her |his |my |your |their )?hands?|hug(?:s|ged|ging)?|embrac(?:e|es|ed|ing)' +
      '|cuddl(?:e|es|ed|ing)|lean(?:s|ed|ing)? on .{0,16}shoulder|piggyback|trip(?:s|ped)? (?:and|over)|stumbl(?:e|es|ed)|f[ae]ll(?:s)? down|kneel(?:s|ing)?|knelt' +
      '|crouch(?:es|ed|ing)?|tiptoe(?:s|d)?|hands? (?:it |her |him |you |me )?over|passe[sd]? (?:it )?to|open(?:s|ed)? (?:an |the |her |his |my )?umbrella' +
      '|writ(?:e|es|ing) (?:a )?letter|wrote (?:a )?letter|(?:rides?|rode|mounts?|mounted) (?:a |the |his |her )?horse|on horseback' +
      '|draws? (?:a |the |her |his )?(?:sword|blade)|drew (?:a |the |her |his )?(?:sword|blade)|unsheathe[sd]?|push(?:es|ed)? (?:open )?the door' +
      '|side by side|jump(?:s|ed)?|leap(?:s|ed|t)?|climb(?:s|ed|ing)?'), 'i');
  // Cut-in: an item in the narration (something handed over, a sword in a box, a letter on the desk...).
  var CG_ITEM = new RegExp(/(手机|屏幕|信|照片|礼物|戒指|钥匙|车票|便当|花束|发卡|围巾|木匣|匣|剑|刀|玉佩|信物|文书|地图|令牌|灯笼|酒|茶|书|铃|簪|伞|画)/.source +
    '|手機|螢幕|禮物|鑰匙|車票|發卡|圍巾|劍|地圖|燈籠|書|鈴|傘|畫' +
    '|スマホ|携帯|手紙|プレゼント|指輪|鍵|きっぷ|弁当|ヘアピン|マフラー|剣|お茶|絵' +
    '|' + en('phones?|screens?|letters?|photo(?:graph)?s?|gifts?|rings?|keys?|tickets?|bento|lunch ?box(?:es)?|bouquets?|hair ?pins?|hair ?clips?' +
      '|scarf|scarves|swords?|blades?|maps?|lanterns?|tea|books?|bells?|umbrellas?|paintings?|pendants?'), 'i');
  var CG_PEAK = new RegExp(/喜欢你|告白|对不起|哭了|眼泪|泪水|笑着哭|别走|等我|一定回来|约定|发誓/.source +
    '|喜歡你|對不起|眼淚|淚水|笑著哭|別走|一定回來|約定|發誓' +
    '|好きです|好きだ|大好き|ごめん|泣い|涙|行かないで|待って|約束|誓う|誓い' +
    '|' + en('i love you|i like you|confess(?:es|ed|ion)?|sorry|cry|cries|cried|crying|tears|don[\'’]?t go|wait for me|promise[sd]?|swear|i[\'’]?ll come back'), 'i');
  // After a long stretch without an illustration (a whole act of plain lines), draw one for the
  // next scene narration so the show is not backdrop-only.
  var CG_QUIET_LINES = 8;
  function maybeCg(line) {
    if (S.cg) {
      // Still being drawn (about 20 s each): does not count as display time; the count starts once
      // it is up. Waited too long (the story has moved on): give it up.
      if (S.cg.pending) { S.cg.waited = (S.cg.waited || 0) + 1; if (S.cg.waited > 6) hideCg(); return; }
      S.cgLeft -= 1;
      if (S.cgLeft <= 0) hideCg();
      return;
    }
    S.quiet = (S.quiet || 0) + 1;
    var text = line.text || '';
    // With images off, or once this show has drawn its 8 illustrations, an illustration that
    // was already paid for can still be shown: the request asks for the cache only (the backend
    // answers 200 cached, or 409 when there is none). The cap counts new drawings only.
    var imagesOff = !canGenImage();
    var cacheOnly = imagesOff || S.cgCount >= 8;
    var act = CG_ACT.test(text), peak = CG_PEAK.test(text), item = !act && line.type === 'narration' && CG_ITEM.test(text);
    var quiet = !act && !peak && !item && line.type === 'narration' && S.quiet >= CG_QUIET_LINES && text.length >= 12;
    if (!act && !peak && !item && !quiet) return;
    if (quiet) act = true;
    var quietBefore = S.quiet;
    S.quiet = 0;
    var key = text.replace(/\s+/g, '').slice(0, 30);
    if (S.cgShown[key]) return;
    S.cgShown[key] = 1;
    var kind = item ? 'item' : (act ? 'event' : 'memory');
    var before = S.lines.slice(-3, -1).map(function (x) { return x.text; });
    var body = { lang: uiLang(), heroine: S.heroine || '', scene: S.sceneKey.replace(/地点：|时间：|天气：|氛围：/g, '').replace(/；/g, '，'), before: before, line: text,
                 cg: { kind: kind, show: text.slice(0, 110), because: (before[before.length - 1] || '这一刻').slice(0, 110) } };
    if (cacheOnly) body.cache_only = true;
    var mine = S.cg = { kind: kind, pending: true, cacheOnly: cacheOnly };
    S.cgLeft = kind === 'item' ? 2 : 3;
    // A possible new drawing takes its slot when the request is sent: an earlier request may
    // still be in flight after hideCg() let this one start, so counting on the answer could
    // let a ninth through. The slot goes back only when the backend says it started nothing:
    // a cache hit, or a refusal it answered before creating a job (400 invalid, 409
    // source_disabled, 503 the service / worker failed). A timeout, a network error or an
    // unreadable answer keeps it: the job may exist and bill, so the cap errs on the safe side.
    // Only the show that took the slot gets it back.
    var show = S.showId, reserved = !cacheOnly;
    if (reserved) S.cgCount += 1;
    function release() { if (reserved && S.showId === show) { S.cgCount = Math.max(0, S.cgCount - 1); } reserved = false; }
    var NOT_STARTED = { 400: 1, 409: 1, 503: 1 };
    api('/cg', 'POST', body).then(function (b) {
        if (b.cached || (b.ok === false && NOT_STARTED[b._status])) release();
        if (!b.ok) return null;
        if (b.cached) return b.result;
        // Given up (hidden, replaced, or the show ended): stop asking.
        return poll('/media/' + b.media_id, 60, null, function () { return S.cg === mine && mine.pending; });
      }).then(function (r) {
        // A late answer for an older request (hidden, replaced, or a previous show) is dropped.
        if (S.cg !== mine || !mine.pending) return;
        if (!r) {
          // Nothing cached behind the same line (or the backend failed): this one would have to
          // be drawn. With images off ask about turning them on; the dialog is shown at most once
          // per page, and the request was cache-only so the show's illustration cap is untouched.
          // A cache-only miss showed nothing: forget the line and restore the quiet count, so
          // the next fitting line can still get an illustration (e.g. after "Allow").
          if (cacheOnly) {
            delete S.cgShown[key];
            S.quiet = Math.max(S.quiet || 0, quietBefore);
            if (imagesOff) askConsent();
          }
          hideCg();
          return;
        }
        var url = r && r.cg && r.cg.url;
        if (!url) { hideCg(); return; }
        // Still pending while the picture downloads: its display lines start once it is up.
        preload(url).then(function (ok) {
          if (S.cg !== mine) return;
          if (!ok) { hideCg(); return; }   // failed image: keep the backdrop and her
          mine.pending = false;
          showCg(kind, url);
        });
      }).catch(function () { if (S.cg === mine && mine.pending) hideCg(); });   // slot kept, see above
  }

  // ✕: ask the theater to end the show (same path as "End performance" in the chat box); when the
  // theater runs in another window the request goes over a channel.
  var endChan = null;
  try {
    endChan = new BroadcastChannel('neko-gal-curtain-end');
    endChan.onmessage = function (ev) {
      var m = ev.data || {};
      // The theater's window took the request: from here its 'end' (or, if ending fails, the
      // show simply going on) decides; a slow end call must not close the curtain early.
      // Only the ack for our own request cancels its watch: another session's ack does not.
      if (m.t === 'ack') { if (m.id && m.id === endReqId) clearTimeout(endWatch); return; }
      if (m.t !== 'end') return;
      // The request names the show it was made for: a theater window running another
      // session ignores it (and does not ack), so it is never ended without its own confirm.
      if (localEnd(m.confirmed, null, m.sessionId, m.selectorOpened === true)) { try { endChan.postMessage({ t: 'ack', id: m.id || '' }); } catch (e) { } }
    };
  } catch (e) { endChan = null; }
  function runtimeSession(rt) {
    try { var st = rt.getState && rt.getState(); return st && st.sessionId ? String(st.sessionId) : ''; } catch (e) { return ''; }
  }
  // selectorElsewhere: the selector was opened in the window that asked (the pet window); the
  // theater window cannot reach it directly and hands the end receipt over by broadcast.
  function localEnd(confirmed, selector, sessionId, selectorElsewhere) {
    var rt = global.nekoTheaterRuntime;
    if (rt && rt.isActive && rt.isActive() && rt.requestEnd) {
      var own = runtimeSession(rt);
      if (sessionId && own && String(sessionId) !== own) return false;
      try {
        rt.requestEnd(confirmed ? { confirmed: true, selector: selector || null, selectorElsewhere: !selector && !!selectorElsewhere } : undefined);
      } catch (e) { }
      return true;
    }
    return false;
  }
  // ✕: confirm in the window where ✕ was clicked (the pet window is on top, a dialog in another
  // window could not be clicked), then end the show.
  // The selector page must be opened inside the confirm click itself (a later
  // window.open is blocked by the desktop window policy); the theater then reuses it.
  function openSelectorNow(storyId) {
    if (!storyId) return null;
    var url = '/theater?story_id=' + encodeURIComponent(storyId);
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
  var endWatch = 0, endReqId = '';
  function requestEnd() {
    var selector = null;
    // The show the user is asked about: if another show replaces it while the dialog is open,
    // the answer applies to nothing (never to the new show).
    var show = S.showId, sessionId = S.sessionId || '', storyId = S.storyId || '';
    function same() { return S.active && S.showId === show; }
    askEnd(function () { if (same()) selector = openSelectorNow(storyId); }).then(function (ok) {
      if (!ok || !same()) return;
      if (localEnd(true, selector, sessionId)) return;
      // Nobody took it (chat window closed / reloaded / crashed): close the curtain here.
      // Armed before posting so the theater window's 'ack' always finds it.
      clearTimeout(endWatch);
      endReqId = Math.random().toString(36).slice(2);
      endWatch = setTimeout(function () { if (S.active) stop('end-unanswered'); }, 2000);
      if (endChan) {
        try { endChan.postMessage({ t: 'end', confirmed: true, id: endReqId, sessionId: sessionId, storyId: storyId, selectorOpened: !!selector }); } catch (e) { }
      }
    });
  }

  // ---------------------------------------------------------------- Hooking into the app's theater
  // resumed: a saved show continued / restored after a reload; no opening lines will follow.
  // userLaunch: the player started this show from the selector just now (stage.js may then
  // call her back if she was sent away).
  function start(resumed, userLaunch) {
    if (S.active) return;
    // Curtain off: no show starts here, so keep no show's session either (a show switched on
    // mid-way without its snapshot would otherwise be filtered against an older one).
    if (!enabled()) { S.sessionId = ''; S.storyId = ''; return; }
    ensure();
    S.showId = (S.showId || 0) + 1;
    S.active = true; S.cgCount = 0; S.cgShown = {}; S.lines = []; S.sceneKey = ''; S.sceneArgs = null; S.bg = ''; S.bgm = ''; S.chapter = ''; S.quiet = CG_QUIET_LINES - 2;
    clearBackdrops();
    document.body.classList.remove('neko-gal-waiting');   // a new show waits for its own 'waiting'
    root.classList.add('on');
    document.body.classList.add('neko-gal-curtain-on');
    var begin = { live2d: avatarKind() === 'live2d' };
    if (resumed) begin.resumed = true;
    if (userLaunch) begin.userLaunch = true;
    S.stageBegin = begin; S.stageScene = null; S.onStage = false; S.stageEnv = null;
    stageEv('begin', begin);
    try { if (global.nekoGalMirror && global.nekoGalMirror.beat) global.nekoGalMirror.beat(); } catch (e) { }
    sourcesP = null;   // every show reads the current settings / service state
    loadSources();
    log('start', S.storyId);
  }
  function clearBackdrops() {
    bgSeq += 1;   // pending background loads no longer apply
    shownBg = '';
    [bgA, bgB].forEach(function (b) { if (b) { b.classList.remove('show'); b.style.backgroundImage = ''; } });
  }
  function stop(reason) {
    if (!S.active) return;
    S.active = false;
    clearBackdrops();
    // The in-window furball box (mirror.js) and its click area go away with the show.
    try { if (global.nekoGalMirror) global.nekoGalMirror.hide(); } catch (e) { }
    showChoices([]);
    toggleSourcesPanel(false);
    document.body.classList.remove('neko-gal-waiting');
    remoteShow = false;
    if (HOST) postStage({ kind: 'curtain-showing', on: false });
    clearTimeout(endWatch);
    hideCg();
    if (root) root.classList.remove('on');
    document.body.classList.remove('neko-gal-curtain-on');
    if (audio) fade(audio, 0, 900, function () { try { audio.pause(); audio.removeAttribute('src'); audio.load(); } catch (e) { } });
    S.bgm = ''; S.sceneKey = ''; S.chapter = ''; S.sessionId = ''; S.stageBegin = null; S.stageScene = null; S.onStage = false; S.stageEnv = null;
    stageEv('end');
    log('stop', reason || '');
  }

  // A theater in the same page (web) sends window events; the desktop theater runs in the chat
  // window and its events come over BroadcastChannel. When both arrive (theater and curtain in the
  // same page) they are de-duplicated by kind + revision + index.
  var seen = {}, seenAdds = 0;
  function onStage(d) {
    if (d.kind === 'waiting' || d.kind === 'choices' || d.kind === 'advance' || d.kind === 'choose') { handle(d); return; }
    var k = [d.kind, d.sessionId || '', d.revision || '', d.index === undefined ? '' : d.index, (d.text || '').slice(0, 20)].join('|');
    var now = Date.now();
    if (seen[k] && now - seen[k] < 1500) return;
    seen[k] = now;
    // Keys outside the 1.5 s window are no longer needed: drop them now and then.
    if (++seenAdds % 50 === 0) Object.keys(seen).forEach(function (key) { if (now - seen[key] >= 1500) delete seen[key]; });
    handle(d);
  }
  global.addEventListener('neko:theater-stage', function (ev) { onStage((ev && ev.detail) || {}); });
  try {
    var bc = new BroadcastChannel('neko-gal-curtain');
    bc.onmessage = function (ev) {
      var d = (ev && ev.data) || {};
      if (d.from && d.from === WIN_ID) return;   // our own message, echoed by the other channel object
      if (d.kind === 'curtain-showing') { if (!HOST && forOurShow(d)) { hostSpoke(); } return; }
      // The character's window did not hear a beat lately (our timers may be throttled while
      // this window is hidden): answer right away.
      if (d.kind === 'curtain-ping') { if (!HOST && S.active && forOurShow(d)) { hostSpoke(); beat(); } return; }
      // Stage events / heartbeat from another window: that window owns the show, so watch its heartbeat.
      // Only this show's traffic counts: another session's (or another character's) messages
      // must not keep an orphaned curtain up after its own theater window is gone.
      var mine = !d.sessionId || !S.sessionId ? !(d.sessionId && otherSessions[d.sessionId]) : String(d.sessionId) === S.sessionId;
      if (HOST && mine && d.kind !== 'end' && !(global.nekoTheaterRuntime && global.nekoTheaterRuntime.isActive && global.nekoTheaterRuntime.isActive())) {
        remoteShow = true; lastBeat = Math.max(lastBeat, Date.now());
      }
      if (d.kind === 'curtain-beat') {
        if (HOST && S.active) postStage({ kind: 'curtain-showing', on: !!(S.active && curPicture()) });
        return;
      }
      onStage(d);
    };
  } catch (e) { }
  // The curtain is laid only in the window that shows her (pet window / web home page). The desktop
  // chat window (body.electron-chat-window) also has a #live2d-container and is excluded; there this
  // file only sends the heartbeat and tracks whether narration is hidden.
  // The chat page loads this file through loader.js with data-gal-role="theater" (/chat and,
  // on the web, /chat_full): the theater side, never the host.
  var HOST = !!document.getElementById('live2d-container') && !(document.body && document.body.classList.contains('electron-chat-window'))
             && !/\/chat(\?|$)/.test(global.location.pathname) && !(global.nekoGalLoader && global.nekoGalLoader.role === 'theater');

  // A home page pinned to one character (/<name> or ?lanlan_name=) shows only that
  // character's shows; an unpinned page follows the current character as before.
  function pinnedCharacter() {
    try { return typeof global.explicitPageCharacterName === 'function' ? String(global.explicitPageCharacterName() || '') : ''; } catch (e) { return ''; }
  }
  var otherSessions = {};   // sessions of another character, ignored by this host
  // Theater side: only the window whose own runtime runs this session beats for it. An idle
  // /chat_full page that loaded curtain.js earlier hears the other window's broadcasts too, and
  // its beats would keep an orphaned curtain up after the real theater window is gone.
  function ownsSession(d) {
    var rt = global.nekoTheaterRuntime;
    if (!rt || typeof rt.isActive !== 'function' || !rt.isActive()) return false;
    var own = runtimeSession(rt);
    return !d.sessionId || !own || String(d.sessionId) === own;
  }
  function handle(d) {
    if (!HOST) {
      // The session first: the first beat (sent right below) already names it. A new session
      // starts without a host: an answer heard for the previous one says nothing about it
      // (the same session's snapshot keeps a valid answer).
      if (d.kind === 'snapshot' && d.sessionId && ownsSession(d) && String(d.sessionId) !== S.sessionId) {
        S.sessionId = String(d.sessionId);
        hostSeenAt = 0;
        checkHost();
      }
      // Chat window (runs the theater): heartbeat while the show runs.
      if ((d.kind === 'snapshot' || d.kind === 'performance' || d.kind === 'line') && ownsSession(d)) {
        S.active = enabled();
        if (S.active && !S.beatTimer) { S.beatTimer = setInterval(beat, BEAT_MS); beat(); }
      } else if (d.kind === 'end' && (!d.sessionId || !S.sessionId || String(d.sessionId) === S.sessionId)) {
        S.active = false;
        clearInterval(S.beatTimer); S.beatTimer = 0;
      }
      return;
    }
    var pinned = pinnedCharacter();
    if (d.sessionId && otherSessions[d.sessionId]) return;
    // Every message that names its character is checked, not only the snapshot: a page opened
    // (or reloaded) in the middle of another character's show never saw that show's snapshot.
    if (pinned && d.catgirlName && String(d.catgirlName) !== pinned) {
      if (d.sessionId) otherSessions[d.sessionId] = true;   // another character's show: not ours
      return;
    }
    // Lines, waits and choices of another session (another window's show) leave this one alone.
    if (d.kind !== 'snapshot' && d.sessionId && S.sessionId && String(d.sessionId) !== S.sessionId) return;
    try {
      if (d.kind === 'snapshot') {
        // Another story launched over the running one (a second selector window) replaces the
        // session without an 'end': close the old show first so backdrop, music, CG and her
        // entrance start over for the new one.
        if (S.active && d.sessionId && S.sessionId && d.sessionId !== S.sessionId) {
          // stop() clears the remote-window state; the new show's window is still watched.
          var wasRemote = remoteShow;
          stop('replaced');
          if (wasRemote) { remoteShow = true; lastBeat = Math.max(lastBeat, Date.now()); }
        }
        if (d.sessionId) S.sessionId = String(d.sessionId);
        S.storyId = d.storyId || S.storyId;
        if (d.catgirlName) S.heroine = String(d.catgirlName);
        S.scene = d.scene || S.scene;
        start(!!d.resumed, !!d.userLaunch);
        if (!S.active) return;   // curtain switched off: no backdrop work, no generation requests
        if (d.scene && d.scene.summary) applyScene(d.scene.summary, d.scene.chapter);
        if (d.scene && d.scene.terminal) hideCg();
      } else if (d.kind === 'performance') {
        // A page that missed the snapshot (opened or reloaded mid-show) learns the show from its
        // first performance, which passed the character and session checks above.
        if (!S.active) {
          if (d.sessionId) S.sessionId = String(d.sessionId);
          if (d.storyId) S.storyId = d.storyId;
          if (d.catgirlName) S.heroine = String(d.catgirlName);
        }
        start();
        if (!S.active) return;
        // Scene change: this part's narration (or the node summary) picks the backdrop.
        var narr = (d.groups || []).filter(function (g) { return g.type === 'narration'; }).map(function (g) { return g.text; }).join('。');
        // With a chapter name the backdrop follows the chapter and uses its summary (more complete
        // than one narration block); otherwise the narration decides.
        if (d.scene && d.scene.chapter) applyScene(d.scene.summary || narr || '', d.scene.chapter);
        else applyScene(narr || (d.scene && d.scene.summary) || '');
      } else if (d.kind === 'line') {
        if (!S.active) return;
        S.lines.push({ type: d.type, text: d.text });
        // Kept for the whole show (S.lines keeps only the latest 40): has a line brought her in?
        if (d.type !== 'narration') S.onStage = true;
        if (S.lines.length > 40) S.lines.shift();
        stageEv('line', { type: d.type, text: d.text });
        maybeCg({ type: d.type, text: d.text });
      } else if (d.kind === 'waiting') {
        // Only for the show on stage (like 'line'): a pinned page that never opened for another
        // character's show must not keep its marker for its own next show.
        document.body.classList.toggle('neko-gal-waiting', !!(S.active && d.on));
      } else if (d.kind === 'choices') {
        showChoices(S.active ? d.options : []);
      } else if (d.kind === 'end') {
        // Another session's end (a second theater window) leaves this show up; an end without
        // a session id (older sender) still closes it.
        if (d.sessionId && S.sessionId && String(d.sessionId) !== S.sessionId) return;
        stop(d.reason);
      }
    } catch (e) {
      S.lastError = String(e && e.message || e);
    }
  }

  global.nekoGalCurtain = {
    // Nothing hides the narration any more: the sticky chat box is mirrored into this window
    // while a show runs, so there is no narration flag to report.
    // Confirm in this visible window, open the selector in the click, then end the show.
    requestEnd: function () { requestEnd(); },
    // What the staging module needs to catch up with the running show when it loads late (a
    // retry after it failed to download): this show's begin, its latest scene and a full CG.
    stageReplay: function () {
      if (!S.active || !S.stageBegin) return [];
      var out = [Object.assign({ kind: 'begin' }, S.stageBegin)];
      // A dialogue or action line has already brought her in: enter right after begin, as for
      // a resumed show (the lines themselves are not replayed). Narration alone does not.
      if (S.onStage) out[0].onStage = true;
      if (S.stageScene) out.push({ kind: 'scene', scene: S.stageScene });
      if (document.body.classList.contains('neko-gal-cg-full')) out.push({ kind: 'cg', full: true });
      return out;
    },
    enabled: enabled,
    // Switch picture / music generation: { image, music } as true / false (or a stored value such
    // as 'api' / 'plugin' / 'off'); resolves with the new sources (null on failure).
    setSources: function (o) {
      o = o || {};
      var b = {};
      ['image', 'music'].forEach(function (k) {
        if (o[k] === undefined) return;
        b[k] = typeof o[k] === 'string' ? o[k] : (o[k] ? SRC_ON[k] : SRC_OFF[k]);
      });
      return Object.keys(b).length ? postSources(b) : Promise.resolve(S.sources);
    },
    setEnabled: function (on) { try { localStorage.setItem(KEY_ON, on ? 'on' : 'off'); } catch (e) { } if (!on) stop('disabled'); return enabled(); },
    state: function () { return { active: S.active, host: hostPresent(), sessionId: S.sessionId || '', storyId: S.storyId, scene: S.sceneKey, bg: S.bg, bgm: S.bgm, cg: S.cg, cgCount: S.cgCount, sources: !!S.sources, lastError: S.lastError }; },
    _debug: { readScene: readScene, describe: describe, classOf: classOf, start: start, stop: stop, applyScene: applyScene, maybeCg: maybeCg,
              setBg: setBg, askConsent: askConsent, avatarKind: avatarKind, toggleSourcesPanel: toggleSourcesPanel,
              keywords: { act: CG_ACT, item: CG_ITEM, peak: CG_PEAK } }
  };
  // Loaded on demand by loader.js: handle the messages that started the show.
  try {
    var ld = global.nekoGalLoader;
    if (ld && typeof ld.drain === 'function') {
      ld.drain().forEach(function (d) { if (d) onStage(d); });
      // Web (theater in this page): it rendered the first lines before the curtain existed;
      // render again so the route choice floats over the scene and lines wait for clicks.
      var rt = global.nekoTheaterRuntime;
      if (S.active && rt && typeof rt.refresh === 'function') rt.refresh();
    }
  } catch (e) { }
})(window);
