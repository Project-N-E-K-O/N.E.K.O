/*
 * Music sway for Live2D models.
 *
 * While a known music app is playing (see utils/music_groove_meter.py and
 * GET /api/music/groove/stream), the model sways to the beat: a slow side
 * sway and head tilt for slow or loose songs, a nod on every beat plus a body
 * sway every two beats for steady faster songs. Other audio (videos, games,
 * the character's own voice) never starts it.
 *
 * The motion is added on top of whatever the model is doing through
 * live2dManager.setTemporaryPoseOverride at a low priority, so idle motions,
 * mouse tracking, blinking and lip sync keep working underneath. It fades out
 * during the tutorial, a theater show or an avatar performance that locks
 * motion, while the model is dragged, and drops to a third while she speaks.
 *
 * window.nekoMusicGroove.setEnabled(false) turns it off (remembered locally);
 * suppress(owner) / release(owner) let another module that drives the body
 * to music take over without touching that setting.
 */
(function () {
    'use strict';
    if (window.nekoMusicGroove) return;

    const STREAM_URL = '/api/music/groove/stream';
    const SOURCE = 'music_groove';
    const PRIORITY = 5;
    const STORAGE_KEY = 'neko.musicGroove.enabled';

    // Peak offsets in degrees on a standard rig (head ±30, body ±10); scaled
    // to each model's own parameter range.
    const PARAMS = {
        ParamAngleX: { amp: 6, span: 60 },
        ParamAngleY: { amp: 6, span: 60 },
        ParamAngleZ: { amp: 8, span: 60 },
        ParamBodyAngleX: { amp: 3, span: 20 },
        ParamBodyAngleY: { amp: 2.5, span: 20 },
        ParamBodyAngleZ: { amp: 4.5, span: 20 }
    };
    // Component weights per figure: turn, nod, tilt, body sway, body turn, bounce.
    const FIGURES = {
        sway:   [0.7, 0.45, 1.0, 1.0, 0.35, 0.35],
        nod:    [0.3, 1.0, 0.45, 0.55, 0.2, 0.85],
        tilt:   [0.55, 0.5, 1.2, 0.65, 0.25, 0.3],
        bounce: [0.45, 0.75, 0.5, 0.8, 0.55, 1.0]
    };
    const FIGURE_NAMES = Object.keys(FIGURES);
    const FIGURE_BEATS = 16;
    const FIGURE_FADE = 2.0;
    const SAME_FRAME_MS = 3;
    const HOUSEKEEPING_MS = 1000;
    const RETRY_MAX_MS = 60000;
    // Half-time dancing for very fast songs, with hysteresis so a tempo near
    // the edge does not flip between the two grids.
    const HALF_TIME_ON_BPM = 150;
    const HALF_TIME_OFF_BPM = 140;
    const LEAD_BEATS = 0.04;

    let enabled = readEnabled();
    let source = null, sourceSelf = false, unsupported = false;
    // A stream the server keeps refusing is retried with a growing delay.
    let failures = 0, retryAt = 0;
    let feed = { mode: 'idle', energy: 0, onset: 0, punch: 0, bpm: 0, confidence: 0, phase: 0, app: null, self: false };
    let feedAt = 0;
    let installedOn = null, installedEntry = null;
    let speaking = 0;
    let lastApplyAt = null, resync = false;
    // Local beat clock, locked to the server phase.
    let beat = 0, rate = 0, haveTempo = false, calmClock = 0;
    // The motion clock only ever moves forward smoothly: tempo changes alter
    // its speed and nudge its phase, never make it jump.
    let motion = 0, halfTime = false;
    // Smoothed envelopes.
    let amp = 0, gate = 0, groove = 0, energy = 0, accent = 0, lastAccentBeat = -1;
    // Figure changes count beats while there is a tempo and seconds while
    // there is none; each clock keeps its own start.
    let figure = 'sway', figureFrom = null, figureFade = 0, figureStartBeat = 0, figureStartCalm = 0;
    const offsets = {};
    // Modules that drive the body to music themselves (e.g. a plugin) claim it here.
    const suppressors = new Set();

    function readEnabled() {
        try { return window.localStorage.getItem(STORAGE_KEY) !== 'false'; } catch (_) { return true; }
    }

    function clamp(v, lo, hi) { return v < lo ? lo : (v > hi ? hi : v); }
    function smoothstep(lo, hi, v) { const t = clamp((v - lo) / (hi - lo), 0, 1); return t * t * (3 - 2 * t); }
    function approach(cur, target, dt, tau) { return cur + (target - cur) * (1 - Math.exp(-dt / Math.max(tau, 1e-3))); }

    function live2dManager() {
        const type = String(window.lanlan_config?.model_type || '').toLowerCase();
        if (type && type !== 'live2d') return null;
        const manager = window.live2dManager;
        return manager && manager.currentModel && typeof manager.setTemporaryPoseOverride === 'function' ? manager : null;
    }

    // The shell's audio session also carries her voice, so it only counts as
    // music while the built-in player is playing at a volume above zero.
    function builtInPlayerAudible() {
        try {
            if (typeof window.getMusicPlaybackSnapshot === 'function') {
                const snap = window.getMusicPlaybackSnapshot();
                return !!snap && snap.audible === true && snap.muted !== true;
            }
            return typeof window.isMusicAudible === 'function' && window.isMusicAudible() === true;
        } catch (_) { return false; }
    }

    // ---- stream -----------------------------------------------------------

    function closeStream(keepFeed) {
        if (source) source.close();
        source = null;
        if (!keepFeed) feed = { ...feed, mode: 'idle' };
    }

    // Two kinds of failure: a network error (the port is closed while the
    // server restarts) leaves EventSource CONNECTING and the browser retries
    // by itself every `retry:` (3 s, set by the server). An HTTP error (403,
    // 500) closes it for good; that one is retried here with a growing delay.
    // A stream closed for good counts as one more refusal: 1 s, 2 s, 4 s ...
    // up to a minute before the next try; a received event resets it.
    function noteRefused() {
        if (!source || source.readyState !== 2) return;
        failures += 1;
        retryAt = performance.now() + Math.min(RETRY_MAX_MS, HOUSEKEEPING_MS * Math.pow(2, failures - 1));
        haveTempo = false;
        closeStream();
    }

    function openStream() {
        const self = builtInPlayerAudible();
        const now = performance.now();
        noteRefused();
        if (source && sourceSelf === self) return;
        // Also while the page was hidden or the feature switched off meanwhile.
        if (!source && now < retryAt - 100) return;   // the timer drifts a little
        // Switching include_self keeps the last beat until the new stream
        // speaks, unless that beat came from the built-in player just dropped.
        const keep = !!source && !(sourceSelf && !self && feed.self);
        if (!keep) haveTempo = false;
        closeStream(keep);
        sourceSelf = self;
        try {
            source = new EventSource(STREAM_URL + (self ? '?include_self=true' : ''));
        } catch (_) {
            source = null;
            return;
        }
        source.addEventListener('groove', (event) => {
            let data;
            try { data = JSON.parse(event.data); } catch (_) { return; }
            if (!data || typeof data !== 'object') return;
            failures = 0;
            retryAt = 0;
            if (data.mode === 'unsupported') {
                unsupported = true;
                closeStream();
                return;
            }
            onFeed(data);
        });
    }

    function onFeed(data) {
        const now = performance.now();
        const bpm = Number(data.bpm) || 0;
        const conf = Number(data.confidence) || 0;
        const phase = Number(data.phase) || 0;
        const app = typeof data.app === 'string' ? data.app : null;
        if (data.mode !== 'music' || bpm <= 0 || app !== feed.app) {
            // No tempo yet, or another player: the old beat must not drive the
            // motion; the first tempo of the new source starts a fresh grid.
            haveTempo = false;
        }
        if (data.mode === 'music' && bpm > 0) {
            const target = bpm / 60;
            if (resync || !haveTempo || Math.abs(target - rate) / Math.max(rate, 1e-3) > 0.08) {
                resync = false;
                // New song or a real tempo change: jump onto the new grid.
                const whole = Math.floor(beat);
                beat = whole + phase + (phase < (beat - whole) - 0.5 ? 1 : 0);
                rate = target;
                haveTempo = true;
            } else {
                // Same tempo: correct drift gently, no visible jump.
                const local = beat - Math.floor(beat);
                let err = phase - local;
                if (err > 0.5) err -= 1;
                if (err < -0.5) err += 1;
                beat += err * 0.12;
                rate += (target - rate) * 0.1;
            }
        }
        feed = {
            mode: data.mode === 'music' ? 'music' : 'idle',
            energy: clamp(Number(data.energy) || 0, 0, 1),
            onset: clamp(Number(data.onset) || 0, 0, 1),
            punch: clamp(Number(data.punch) || 0, 0, 1),
            bpm, confidence: clamp(conf, 0, 1), phase,
            app,
            self: data.self === true
        };
        feedAt = now;
        if (!installedHere()) maybeInstall();
    }

    // ---- motion -----------------------------------------------------------

    function theaterOnStage() {
        try { return !!window.nekoGalStage?.state?.()?.began; } catch (_) { return false; }
    }

    function allowedGate(manager) {
        if (suppressors.size > 0 || window.isInTutorial === true || theaterOnStage()) return 0;
        if (manager._isDraggingModel) return 0;
        try {
            if (typeof manager._allowsAvatarOperation === 'function' && !manager._allowsAvatarOperation({}, 'motion')) return 0;
        } catch (_) { return 0; }
        return speaking > 0 ? 0.35 : 1;
    }

    function pickFigure() {
        const choices = FIGURE_NAMES.filter(name => name !== figure);
        figureFrom = FIGURES[figure];
        figure = choices[Math.floor(Math.random() * choices.length)];
        figureFade = 0;
    }

    function figureWeights() {
        const to = FIGURES[figure];
        if (!figureFrom) return to;
        const k = smoothstep(0, 1, figureFade / FIGURE_FADE);
        return to.map((v, i) => figureFrom[i] + (v - figureFrom[i]) * k);
    }

    function step(dt, manager) {
        const live = feed.mode === 'music' && performance.now() - feedAt < 1500;
        if (haveTempo) beat += rate * dt;
        calmClock += dt;
        const playing = live && feed.energy > 0.03;
        amp = approach(amp, playing ? 1 : 0, dt, playing ? 0.6 : 0.45);
        gate = approach(gate, playing ? allowedGate(manager) : 0, dt, 0.35);
        energy = approach(energy, feed.energy, dt, 0.4);
        // Steady and fast enough for a nod on every beat; otherwise a slow sway.
        const target = haveTempo ? smoothstep(84, 100, rate * 60) * smoothstep(0.3, 0.55, feed.confidence) : 0;
        groove = approach(groove, target, dt, 1.5);

        if (haveTempo && (beat - figureStartBeat >= FIGURE_BEATS || beat < figureStartBeat)) {
            figureStartBeat = Math.floor(beat);
            pickFigure();
        } else if (!haveTempo && calmClock - figureStartCalm >= 12) {
            figureStartCalm = calmClock;
            pickFigure();
        }
        if (figureFrom) {
            figureFade += dt;
            if (figureFade >= FIGURE_FADE) figureFrom = null;
        }

        // A strong hit adds one short extra dip, at most once per beat.
        const whole = Math.floor(beat);
        if (haveTempo && feed.onset > 0.6 && feed.punch > 0.45 && whole !== lastAccentBeat) {
            lastAccentBeat = whole;
            accent = Math.max(accent, feed.punch);
        }
        accent *= Math.exp(-dt / 0.22);

        const w = figureWeights();
        // Very fast songs are danced in half time: a nod every other beat.
        const bpm = haveTempo ? rate * 60 : 0;
        if (!halfTime && bpm > HALF_TIME_ON_BPM) halfTime = true;
        else if (halfTime && bpm < HALF_TIME_OFF_BPM) halfTime = false;
        motion += dt * (haveTempo ? (halfTime ? rate / 2 : rate) : 0.7);
        if (haveTempo) {
            // Pull the motion onto the beat grid (slightly ahead of it, to
            // hide render latency) over about half a second.
            const goal = (halfTime ? (beat + LEAD_BEATS) / 2 : beat + LEAD_BEATS);
            let err = (goal - motion) % 1;
            if (err > 0.5) err -= 1;
            if (err < -0.5) err += 1;
            motion += err * (1 - Math.exp(-dt / 0.5));
        }
        const b = motion;
        const two = Math.cos(Math.PI * b);              // one side per beat, extremes on beats
        const four = Math.cos(Math.PI * b / 2);         // a full side-to-side every four beats
        const frac = b - Math.floor(b);
        const dip = Math.pow(0.5 + 0.5 * Math.cos(2 * Math.PI * frac), 3);   // 1 on the beat
        const side = four + (two - four) * groove * 0.6;
        const nod = (dip - 0.35) * (0.25 + 0.75 * groove) + accent * 0.5;
        const strength = amp * gate * (0.45 + 0.55 * energy) * (0.65 + 0.35 * groove);

        offsets.ParamAngleX = side * w[0] * strength;
        offsets.ParamAngleY = -nod * w[1] * strength;
        offsets.ParamAngleZ = Math.cos(Math.PI * b / 2 + 0.6) * w[2] * strength;
        offsets.ParamBodyAngleZ = side * w[3] * strength;
        offsets.ParamBodyAngleX = Math.sin(Math.PI * b / 2) * w[4] * strength;
        offsets.ParamBodyAngleY = -nod * w[5] * strength * (0.3 + 0.7 * groove);
        return { strength, wanted: playing && allowedGate(manager) > 0 };
    }

    function writeOffsets(coreModel) {
        for (const id in PARAMS) {
            const k = offsets[id];
            if (!k) continue;
            const index = coreModel.getParameterIndex(id);
            if (index < 0) continue;
            let span = PARAMS[id].span;
            try {
                const lo = coreModel.getParameterMinimumValue(index);
                const hi = coreModel.getParameterMaximumValue(index);
                if (Number.isFinite(lo) && Number.isFinite(hi) && hi > lo) span = hi - lo;
            } catch (_) { /* keep the standard span */ }
            // A narrower rig turns further per unit; a wider one keeps degrees.
            const delta = k * PARAMS[id].amp * Math.min(1, span / PARAMS[id].span);
            try { coreModel.addParameterValueByIndex(index, delta); } catch (_) { /* model went away */ }
        }
    }

    // Runs inside the renderer's own frame (the pose hook), so this module
    // never keeps a frame loop of its own and the pet window can still drop
    // to its idle frame rate. The hook runs twice per frame (before and after
    // the core update): the second call is skipped by its timestamp.
    function onPoseFrame(coreModel, context) {
        if (!coreModel || typeof coreModel.getParameterIndex !== 'function' || !installedOn) return;
        const now = Number.isFinite(context?.now) ? context.now : performance.now();
        if (lastApplyAt !== null && now - lastApplyAt < SAME_FRAME_MS) return;
        const dt = lastApplyAt === null ? 1 / 60 : clamp((now - lastApplyAt) / 1000, 0, 0.1);
        lastApplyAt = now;
        const { strength, wanted } = step(dt, installedOn);
        writeOffsets(coreModel);
        if (!wanted && strength < 0.002) Promise.resolve().then(uninstall);
    }

    function uninstall() {
        if (installedOn && installedEntry) {
            try { installedOn.clearTemporaryPoseOverride(SOURCE, installedEntry); } catch (_) { /* ignore */ }
        }
        installedOn = null;
        installedEntry = null;
        amp = 0;
        gate = 0;
        for (const id in offsets) offsets[id] = 0;
    }

    // The manager rebuilds its override map when it loads another model, which
    // silently drops the entry: only the entry that is really there counts.
    function installedHere() {
        if (!installedOn || installedOn !== window.live2dManager) return false;
        const map = installedOn._temporaryPoseOverrides;
        return !(map && typeof map.get === 'function') || map.get(SOURCE) === installedEntry;
    }

    function install(manager) {
        const current = manager._temporaryPoseOverrides && manager._temporaryPoseOverrides.get
            ? manager._temporaryPoseOverrides.get(SOURCE) : null;
        if (installedOn === manager && current && current === installedEntry) return;
        uninstall();
        const ok = manager.setTemporaryPoseOverride(SOURCE, onPoseFrame, { priority: PRIORITY });
        if (ok) {
            installedOn = manager;
            installedEntry = manager._temporaryPoseOverrides.get(SOURCE) || null;
            lastApplyAt = null;
            resync = true;
        }
    }

    function active() {
        return enabled && !unsupported && !document.hidden ? live2dManager() : null;
    }

    function maybeInstall() {
        if (installedOn && !installedHere()) uninstall();
        const manager = active();
        if (!manager || feed.mode !== 'music' || feed.energy <= 0.03 || allowedGate(manager) <= 0) return;
        install(manager);
    }

    // Opens or closes the stream; cheap, so a slow timer covers model loads,
    // model swaps and the setting without hooking each of them.
    function housekeeping() {
        if (!active()) {
            noteRefused();   // a refusal right before hiding still backs off
            if (source) closeStream();
            if (installedOn) uninstall();
            return;
        }
        openStream();
        if (!installedHere()) maybeInstall();
    }

    function onSpeech(delta) {
        return () => { speaking = Math.max(0, speaking + delta); };
    }
    window.addEventListener('neko-assistant-speech-start', onSpeech(1));
    window.addEventListener('neko-assistant-speech-end', () => { speaking = 0; });
    window.addEventListener('neko-assistant-speech-cancel', () => { speaking = 0; });
    window.addEventListener('neko-assistant-speech-unavailable', () => { speaking = 0; });
    window.addEventListener('neko-music-playback-change', () => { if (source) openStream(); });
    window.addEventListener('pagehide', (event) => {
        if (event.persisted) return;
        window.clearInterval(housekeepingTimer);
        closeStream();
        uninstall();
    });
    const housekeepingTimer = window.setInterval(housekeeping, HOUSEKEEPING_MS);
    housekeeping();

    window.nekoMusicGroove = {
        setEnabled(value) {
            enabled = value !== false;
            try { window.localStorage.setItem(STORAGE_KEY, enabled ? 'true' : 'false'); } catch (_) { /* ignore */ }
            housekeeping();
        },
        isEnabled: () => enabled,
        // The owner drives the body from now on: stop writing at once
        // instead of fading out underneath it.
        suppress(owner) { suppressors.add(String(owner || 'unknown')); uninstall(); },
        release(owner) { suppressors.delete(String(owner || 'unknown')); },
        snapshot: () => ({
            enabled, unsupported, suppressed: [...suppressors],
            connected: !!source,
            mode: feed.mode, app: feed.app,
            bpm: haveTempo ? Math.round(rate * 600) / 10 : 0,
            confidence: feed.confidence,
            figure, groove: Math.round(groove * 100) / 100,
            strength: Math.round(amp * gate * 100) / 100,
            installed: !!installedOn,
            offsets: { ...offsets }
        })
    };
})();
