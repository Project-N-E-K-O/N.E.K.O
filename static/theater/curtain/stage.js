/*!
 * stage.js — the theater curtain's staging of the desktop character during a show.
 *
 * Reuses the staging modules ported from the standalone theater player (static/theater/curtain/vn/):
 *   DemoVNMotion (enter / exit / shot size / expression), DemoVNStaging (16 entrance styles),
 *   DemoVNActions (action library), DemoVNDirector (emotion inference / scene environment),
 *   DemoVNStageFX (weather particles / colour filters), DemoVNExprAdapt (cross-model expressions).
 * Rules:
 *   - scene change: she exits, the backdrop changes, and on the first line she enters with an
 *     entrance picked from the scene mood;
 *   - each line sets an expression from its emotion; bracketed actions are matched against the
 *     action library (whole-body / two-person actions a Live2D model cannot do are left to the CG);
 *   - ending: she returns to her place; filters and particles are cleared.
 * The model is the main app's desktop character (window.live2dManager's current model).
 * When the show ends, DemoVNMotion.end() restores the stage transform: she returns to her
 * place on the desktop and mouse tracking resumes.
 *
 * Driven by curtain.js ('neko:gal-stage' events); runs only in the window that shows her.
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
  // Whole-body / two-person actions the model cannot perform: skip them (the CG draws them).
  // Traditional Chinese and Japanese forms only use spellings that cannot occur in Simplified
  // Chinese; English matches whole words, any case.
  // Lookbehind is missing before Safari 16.4: there a word boundary stands in for it (same
  // result for the letter-initial English words used here); elsewhere the pattern is unchanged.
  var LOOKBEHIND = (function () { try { return new RegExp('(?<![a-z])a').test('a'); } catch (e) { return false; } })();
  var BODY_ONLY = new RegExp(/牵(住|起)?.{0,3}手|拥抱|抱住|抱紧|搂|靠在.{0,4}肩|依偎|背起|摔倒|扶住|跑(过来|过去|向)|蹲(下|在)|坐(下|在)|躺|踮(起)?脚|递(给|过来|到)|接过|撑(着)?伞|写(字|信|下)|捧着|推到|塞进|戴上|围上|擦(干|了擦)/.source +
    '|牽(住|起)?.{0,3}手|擁抱|抱緊|摟|跑(過來|過去)|遞(給|過來|到)|接過|撐(著)?傘|寫(字|信|下)|捧著|圍上' +
    '|手をつな|手を繋|手を握|抱きしめ|抱きつ|寄り添|もたれ|おんぶ|転ん|駆け寄|しゃがみ|座っ|座る|寝転|横にな|手渡|差し出|受け取|傘を差|傘をさ|手紙を書' +
    '|' + (LOOKBEHIND ? '(?<![a-z])' : '\\b') + '(?:hold(?:s|ing)? (?:her |his |my |your |their )?hands?|held (?:her |his |my |your |their )?hands?|hug(?:s|ged|ging)?|embrac(?:e|es|ed|ing)|cuddl(?:e|es|ed|ing)' +
    '|lean(?:s|ed|ing)? on .{0,16}shoulder|piggyback|(?:trips?|tripped|stumbles?|stumbled|falls? down|fell down)|kneel(?:s|ing)?|knelt|crouch(?:es|ed|ing)?' +
    '|sits?(?: down)?|sat(?: down)?|sitting|lies? down|lay down|lying down|tiptoe(?:s|d)?|hands? (?:it |her |him |you |me )?over|passe[sd]? (?:it )?to' +
    '|open(?:s|ed)? (?:an |the |her |his |my )?umbrella|writ(?:e|es|ing) (?:a )?letter|wrote (?:a )?letter)(?![a-z])', 'i');

  var SHOT = 'FS';
  function emotionOf(text) { return safe(function () { return D().inferEmotion(text); }, null) || 'neutral'; }

  // If she was sent away (the main app does this after a long idle), call her back before the
  // show through the app's own return button, exactly like a user click (the app restores session
  // state, toolbar and lock itself). Otherwise the whole show would be backdrop without her.
  // Product decision (the owner asked for "bring her out before a show"): this happens only for
  // a show the player launched from the selector just now (begin carries userLaunch, set by
  // app-theater-runtime.js completeLaunch). Starting a show is the player asking for her, so the
  // launch click is the consent; a show restored after a reload or resumed by any other path
  // never presses the button.
  function summon() {
    var m = global.live2dManager;
    if (!S.userLaunch || !m || !m._goodbyeClicked) return Promise.resolve(false);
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
    // She starts off screen and enters on the first line with an entrance that fits the mood.
    // Hide her first, then let lines through: otherwise a line could make her enter and this
    // step would hide her again for the rest of the show.
    // A stale call cleans up only when no newer begin() has taken over (S.began is then true
    // again and the motion session belongs to the new show).
    function drop() { if (!S.began) safe(function () { M().end(); }); return false; }
    beginP = summon().then(function () { return live() ? safe(function () { return M().begin(); }, false) : false; }).then(function (ok) {
      if (!live()) return drop();
      if (!ok) {
        // The model never became ready: let the next event of this show try again instead of
        // running lines against a stage that was never set up. Whatever vn-motion had already
        // taken (mouse tracking) goes back now: end() returns early while S.began is false.
        S.began = false; beginP = null; S.beginFailed = true;
        safe(function () { M().reset(); });
        return false;
      }
      var retried = S.beginFailed;
      S.beginFailed = false;
      return Promise.resolve(safe(function () { return M().shot('W', { duration: 0 }); }, false)).then(function () {
        if (!live()) return drop();
        // The scene of a failed first try was dropped with it: apply the latest one now (the
        // curtain does not send the same act twice). Lines already passed are not replayed.
        // Only when no queued scene callback will apply it anyway (no double application).
        if (retried && S.lastScene && S.sceneSeq > (S.sceneDone || 0)) { S.sceneDone = S.sceneSeq; scene(S.lastScene); }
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
    // The desktop is the whole screen: use a full shot (FS); a medium shot (MS) is already a
    // half-body close-up on a 2K display.
    var gen = showGen;
    if (est) safe(function () { ST().enter(est, { shot: SHOT, alive: function () { return gen === showGen && S.began; } }); });
    else safe(function () { M().enter({ from: 'right', shot: SHOT, duration: 900 }); });
  }
  function scene(sc) {
    // Scene change: she exits; filter / weather particles come from DemoVNDirector.sceneEnv.
    var prev = S.env;
    var env = safe(function () { return D().sceneEnv({ id: 'gal', setting: sc.setting, time: sc.time, weather: sc.weather, mood: sc.mood }, prev); }, null);
    var same = !!(prev && env && (env.samePlace || prev.setting === env.setting));
    if (env) {
      S.env = env;
      // On a cold load the effect presets may still be loading; before DemoVNStageFX.ready
      // both calls would find no preset and the first act would keep no filter or weather.
      // Wait for it, and skip if this show ended or a newer scene took over meanwhile.
      var gen = showGen;
      Promise.resolve(safe(function () { return FX().ready; }, null)).then(function () {
        if (gen !== showGen || !S.began || S.env !== env) return;
        safe(function () { FX().filter(env.filter, prev ? 600 : 1200); });
        safe(function () { FX().particles(env.particles, env.particleLayer); });
      });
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
    if (hit && !/^(expr|stage)\./.test(hit.id)) {
      safe(function () { A().play(hit.id, {}); });
      S.lastEmo = null;   // the action may have changed her face: the next line sets it again
    }
  }
  /** A line like "(action) words": play the bracketed actions first, then the words. */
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
    // Full-screen CG: she is hidden behind it (staging continues, she is just not visible).
    var c = document.getElementById('live2d-container');
    if (c) c.style.visibility = on ? 'hidden' : '';
  }
  function end() {
    // Also after a failed begin (S.began is false then): the next show must not inherit its scene.
    S.lastScene = null; S.beginFailed = false; S.sceneSeq = 0; S.sceneDone = 0;
    if (!S.began) return;
    showGen += 1;
    S.began = false; S.visible = false; S.lastEmo = null; S.env = null; S.userLaunch = false; beginP = null;
    hideForCg(false);
    safe(function () { FX().particles('none'); FX().filter('none', 0); });
    safe(function () { A().stop(); });
    safe(function () { M().end(); });
  }

  // Watchdog: if something else (the app re-laying out the model, a window change) pushes her
  // eye line off screen during the show, return to the full shot. Only checked while she should
  // be visible and no full-screen CG is up.
  setInterval(function () {
    if (!S.began || !S.visible) return;
    var c = document.getElementById('live2d-container');
    if (c && c.style.visibility === 'hidden') return;
    var st = safe(function () { return global.live2dManager.pixi_app.stage; }, null);
    if (!st) return;
    var eye = st.position.y / (global.innerHeight || 1);
    if (st.alpha < 0.05 || !st.visible) {
      // Left transparent (an exit was interrupted, or an entrance tween was taken over): show her.
      S.fixes = (S.fixes || 0) + 1;
      try { st.visible = true; st.alpha = 1; } catch (e) { }
    }
    if (eye > 0.9 || eye < -0.1) {
      S.fixes = (S.fixes || 0) + 1;
      safe(function () { M().shot(SHOT, { duration: 500 }); });
    }
  }, 1500);

  // Runs fn once this show's begin() has finished, unless that show ended (or a newer one
  // started) in the meantime: a late callback of show A must not touch show B.
  function whenBegun(fn) {
    var p = begin(), gen = showGen;
    p.then(function (ok) { if (ok && gen === showGen && S.began) fn(); });
  }
  global.addEventListener('neko:gal-stage', function (ev) { onStageEvent((ev && ev.detail) || {}); });
  function onStageEvent(d) {
    // A resumed show (saved show continued, or restored after a reload) replays no lines,
    // so nothing would bring her in: enter right after begin().
    if (d.kind === 'begin') {
      // VRM / MMD / PNGTuber avatar (curtain.js sends live2d: false): the staging modules
      // only drive a Live2D model, so this show is not staged at all (no summon, no entrances,
      // expressions or effects); the curtain still lays backdrops and music.
      S.off = d.live2d === false;
      if (S.off) { end(); return; }
      S.userLaunch = !!d.userLaunch;
      // onStage: replayed to a late-loaded stage.js after a line already brought her in.
      if (d.resumed || d.onStage) whenBegun(function () { enterIfNeeded(S.lastEmo || 'neutral'); }); else begin();
    }
    else if (S.off) { if (d.kind === 'end') S.off = false; }
    else if (d.kind === 'scene') {
      // Scenes are numbered: each is applied once, either by its own queued callback or by the
      // replay after a failed begin, and a newer one is never overwritten by an older one.
      var sc = d.scene || {}, seq = S.sceneSeq = (S.sceneSeq || 0) + 1;
      S.lastScene = sc;
      whenBegun(function () { if (seq <= (S.sceneDone || 0)) return; S.sceneDone = seq; scene(sc); });
    }
    else if (d.kind === 'line') whenBegun(function () { line(d.type, d.text); });
    else if (d.kind === 'cg') hideForCg(!!d.full);
    else if (d.kind === 'end') end();
  }
  // Loaded after the curtain (a retry after this file failed to download): the show is already
  // running and its begin / scene went out before this listener existed. Catch up with them, so
  // a show launched from the selector still calls her back and the opening scene is staged.
  // On a normal load this file runs before curtain.js, and there is nothing to replay.
  try {
    var curtain = global.nekoGalCurtain;
    if (curtain && typeof curtain.stageReplay === 'function') curtain.stageReplay().forEach(onStageEvent);
  } catch (e) { }

  global.nekoGalStage = {
    state: function () { return { fixes: S.fixes || 0, off: !!S.off, began: S.began, visible: S.visible, lastEmo: S.lastEmo, env: S.env && { setting: S.env.setting, filter: S.env.filter, particles: S.env.particles }, motion: safe(function () { return M().state(); }, null) }; },
    _debug: { begin: begin, line: line, scene: scene, end: end }
  };
})(window);
