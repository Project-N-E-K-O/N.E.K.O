/*!
 * vn-face.js — the "face" while speaking
 *
 * When people talk, more than the mouth moves. Following the rhythm of the voice, this layers
 * small "speech accents" on top of the expression layer:
 *   · Accent (a syllable with a loudness spike): brows lift slightly + a small head nod (emphasis)
 *   · Last syllable of a sentence: head settles slightly, eyes narrow a bit (relaxing after speaking)
 *   · Breath pause in a long sentence: one natural blink (people blink at pauses)
 *   · Wide-open vowels (a/o): cheeks and jaw follow the mouth (ParamAngleY dips, ParamCheek rises)
 *     so the mouth no longer looks pasted on
 *   · Spread vowels (i/e): a hint of smiling eyes (ParamEyeL/RSmile) for a livelier face
 * Everything is a small delta relative to the current expression; it fades out 300ms after
 * speech ends and never overwrites the expression itself.
 * Priority 55: applied after the expression layer (50) and before the lip-sync mouth shape (60).
 *
 * API: window.DemoVNFace = { start(track, duration), drive(frame), end(), state() }
 */
(function () {
  'use strict';

  var OWNER = 'demo_vn_face';
  var active = false, held = false;
  var w = 0;                 // overall weight (fades in/out with speech)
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
        } catch (e) { /* skip parameters the model does not have */ }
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
    try { m.clearTemporaryPoseOverride(OWNER); } catch (e) { /* ignore */ }
  }

  // Independent smoothing loop (drive only updates goals; each frame the actual values chase them and keep fading out after speech)
  function loop(ts) {
    var dt = lastT ? Math.min(0.05, (ts - lastT) / 1000) : 0.016;
    lastT = ts;
    w += ((active ? 1 : 0) - w) * Math.min(1, dt * (active ? 10 : 4));
    for (var k in add) {
      var rate = k === 'eyeOpen' ? 30 : (k === 'browY' ? 14 : 8);
      add[k] += (goal[k] - add[k]) * Math.min(1, dt * rate);
      // goals decay back to 0 on their own (an accent is momentary)
      goal[k] *= Math.max(0, 1 - dt * (k === 'eyeOpen' ? 0 : 3.5));
    }
    if (blinkAt >= 0) {   // blink: 120ms close -> 120ms open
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

  /** Called every frame by vn-voice: { level mouth openness, rms loudness, sh current viseme, t seconds, track } */
  function drive(f) {
    if (!active) return;
    var rms = f.rms || 0, sh = f.sh;
    rmsAvg = rmsAvg ? rmsAvg * 0.96 + rms * 0.04 : rms;
    var z = sh && sh.z;
    var idx = z && f.track ? f.track.indexOf(z) : -1;

    // (1) Accent: entering a new syllable that is 40%+ louder than average -> brow lift + head nod (at least 0.6s apart)
    if (idx >= 0 && idx !== lastWordIdx) {
      lastWordIdx = idx;
      if (rms > rmsAvg * 1.4 && f.t - lastAccent > 0.6) {
        lastAccent = f.t; stats.accents++;
        goal.browY = 0.35;
        goal.angY = -2.2;               // nod down
        goal.angX = sway * 1.2;         // slight sideways tilt, random direction per sentence
      }
    }
    // (2) Wide-open vowels (a, o): jaw / cheeks follow the mouth; spread vowels (i, e): eyes smile
    if (z) {
      var big = (z.v === 'a' || z.v === 'o') ? f.level : 0;
      goal.angY = Math.min(goal.angY, -1.2 * big);
      goal.cheek = Math.max(goal.cheek, 0.12 * big);
      var wide = (z.v === 'i' || z.v === 'e' || z.v2 === 'i') ? f.level : 0;
      goal.smile = Math.max(goal.smile, 0.18 * wide);
      // (3) Second half of the sentence's last syllable: head settles, eyes narrow slightly
      if (z.last && sh.p > 0.5) { goal.angY = Math.min(goal.angY, -1.5); goal.smile = Math.max(goal.smile, 0.12); }
    }
    // (4) Blink once during a breath pause (rest); at most once per sentence, not within the first 0.8s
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
