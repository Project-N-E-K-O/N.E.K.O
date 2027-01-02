/*
 * Music sway and game reactions for Live2D, VRM, MMD and PNGTuber.
 * The same clock produces head/body offsets for all four renderers.
 * Live2D uses a low-priority pose override. 3D bones are restored after
 * drawing. PNGTuber composes small offsets with its own layout transform.
 * Games bypass the music clock and only react to sudden effects.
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
    let installedOn = null, installedEntry = null, installedModel = null;
    const reactions = window.nekoAmbientReactions;
    let speaking = 0, inTurn = false;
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

    function avatarManager() {
        const cfg = window.lanlan_config || {};
        let type = window.appAudioPlayback?.getActiveAvatarModelType?.() || cfg.model_type || 'live2d';
        if (type === 'live3d') type = cfg.live3d_sub_type || '';
        type = type.toLowerCase();
        const manager = window[type + 'Manager'];
        if (!manager || manager._renderingPaused) return null;
        const container = document.getElementById?.(type + '-container') || manager.container;
        if (container?.style?.display === 'none' || container?.classList?.contains('hidden')) return null;
        if (type === 'pngtuber') return manager.image && manager.setAmbientMotion ? manager : null;
        if (type === 'vrm') return manager.currentModel?.vrm ? manager : null;
        if (type === 'mmd') return manager.currentModel?.mesh ? manager : null;
        return type === 'live2d' && manager.currentModel && manager.setTemporaryPoseOverride ? manager : null;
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
        if (!keepFeed) {
            feed = { ...feed, mode: 'idle' };
            reactions?.listening(false);
            reactions?.stop();
        }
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
        const stream = source;
        source.addEventListener('groove', (event) => {
            if (stream !== source) return;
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
        const mode = data.mode === 'music' || data.mode === 'game' ? data.mode : 'idle';
        if (mode !== feed.mode || app !== feed.app) {
            reactions?.stop();
            if (mode === 'game' || feed.mode === 'game') uninstall();
        }
        feed = {
            mode,
            energy: clamp(Number(data.energy) || 0, 0, 1),
            onset: clamp(Number(data.onset) || 0, 0, 1),
            punch: clamp(Number(data.punch) || 0, 0, 1),
            bpm, confidence: clamp(conf, 0, 1), phase,
            app,
            self: data.self === true
        };
        feedAt = now;
        const manager = active();
        reactions?.listening(!!manager && mode === 'music', sourceSelf);
        if (manager && reactions && mode !== 'idle') {
            reactions.update(manager, mode, data.reaction, !inTurn && allowedGate(manager) === 1);
        }
        if (!installedHere()) maybeInstall();
        // The 20 Hz stream also drives static PNGs that have no frame loop.
        if (manager && installedOn === manager && manager === window.pngtuberManager) {
            if (mode === 'idle' || !allowedGate(manager) || !advance(now)) {
                uninstall();
            } else {
                const emphasis = reactions?.moving() ? 1 : 0.45;
                const x = clamp(offsets.ParamBodyAngleZ * 6 * emphasis, -13, 13);
                const y = clamp(-offsets.ParamAngleY * 5 * emphasis, -14, 8);
                manager.setAmbientMotion(x, y);
            }
        }
    }

    // ---- motion -----------------------------------------------------------

    function theaterOnStage() {
        try { return !!window.nekoGalStage?.state?.()?.began; } catch (_) { return false; }
    }

    // The face layer keeps the motion lock nearly all the time, but it only adds
    // small head and body offsets of its own: swaying on top of it is fine.
    function lockedAway(manager) {
        if (typeof manager._allowsAvatarOperation !== 'function' || manager._allowsAvatarOperation({}, 'motion')) return false;
        return !(manager === window.live2dManager && window.NekoFaceBridge?.holding === true);
    }

    function allowedGate(manager) {
        if (suppressors.size > 0 || window.isInTutorial === true || theaterOnStage()) return 0;
        if (manager._isDraggingModel || manager.isDragging || manager.interaction?.isDragging || manager._goodbyeClicked) return 0;
        if (manager.animationModule?.isPaused || window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) return 0;
        try {
            if (lockedAway(manager)) return 0;
        } catch (_) { return 0; }
        if (feed.mode !== 'game' && window.AvatarRuntimeHost?.getWorkPose?.(manager)) return 0.18;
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
        if (advance(now)) writeOffsets(coreModel);
    }

    function advance(now) {
        const dt = lastApplyAt === null ? 1 / 60 : clamp((now - lastApplyAt) / 1000, 0, 0.1);
        lastApplyAt = now;
        const { strength, wanted } = step(dt, installedOn);
        if (reactions?.moving()) {
            if (allowedGate(installedOn) === 1 && !inTurn) reactions.apply(offsets);
            else reactions.stop();
        }
        if (!wanted && strength < 0.002 && !reactions?.moving()) {
            const owner = installedOn;
            Promise.resolve().then(() => { if (owner === installedOn) uninstall(); });
            return false;
        }
        return true;
    }

    // Borrow raw bones only for the draw. Restoring in the renderer's finally
    // keeps these deltas out of animation mixers, IK and cursor-follow baselines.
    let rig = null;
    function resolveRig(manager) {
        const model = manager.currentModel;
        const humanoid = model.vrm?.humanoid;
        const bones = model.mesh?.skeleton?.bones;
        const named = names => bones?.find(bone => names.includes(bone.name));
        const head = humanoid ? humanoid.getRawBoneNode('head') : named(['頭', 'head', 'Head', 'あたま']);
        const body = humanoid ? (humanoid.getRawBoneNode('chest') || humanoid.getRawBoneNode('spine'))
            : named(['上半身', 'upper body', 'spine', 'Spine']);
        return [[head, 'ParamAngle'], [body, 'ParamBodyAngle']]
            .filter(([bone]) => bone?.quaternion?.clone && bone.quaternion.copy && bone.rotateX && bone.rotateY && bone.rotateZ)
            .map(([bone, prefix]) => ({ bone, prefix, saved: bone.quaternion.clone() }));
    }

    function pose3D(manager) {
        if (manager !== installedOn || manager.currentModel !== installedModel || !installedModel) return;
        if (!allowedGate(manager) || !advance(performance.now())) return;
        if (!rig) {
            try { rig = resolveRig(manager); }
            catch (_) { rig = []; } // Nonstandard skeletons must still render.
        }
        if (!rig.length) return;
        const frameRig = rig;
        const rad = Math.PI / 180;
        for (const { bone, saved } of frameRig) saved.copy(bone.quaternion);
        const restore = () => {
            for (const { bone, saved } of frameRig) bone.quaternion.copy(saved);
        };
        try {
            for (const { bone, prefix } of rig) {
                const angle = axis => {
                    const id = prefix + axis;
                    return clamp(offsets[id] * PARAMS[id].amp, -16, 16) * rad;
                };
                bone.rotateX(-angle('Y'));
                bone.rotateY(angle('X'));
                bone.rotateZ(angle('Z'));
            }
            return restore;
        } catch (_) { restore(); }
    }

    function uninstall() {
        if (installedOn && installedOn === window.pngtuberManager) installedOn.setAmbientMotion(0, 0);
        installedModel = null;
        rig = null;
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
        if (!installedOn || installedOn !== active()) return false;
        if (installedModel !== (installedOn.currentModel || installedOn.image)) return false;
        if (installedOn !== window.live2dManager) return true;
        const map = installedOn._temporaryPoseOverrides;
        return !(map && typeof map.get === 'function') || map.get(SOURCE) === installedEntry;
    }

    function install(manager) {
        const current = manager._temporaryPoseOverrides && manager._temporaryPoseOverrides.get
            ? manager._temporaryPoseOverrides.get(SOURCE) : null;
        if (installedOn === manager && current && current === installedEntry) return;
        uninstall();
        const live = manager === window.live2dManager;
        const ok = !live || manager.setTemporaryPoseOverride(SOURCE, onPoseFrame, { priority: PRIORITY });
        if (ok) {
            installedOn = manager;
            installedModel = manager.currentModel || manager.image;
            installedEntry = live ? manager._temporaryPoseOverrides.get(SOURCE) : null;
            lastApplyAt = null;
            resync = true;
        }
    }

    function active() {
        return enabled && !unsupported && !document.hidden ? avatarManager() : null;
    }

    function maybeInstall() {
        if (installedOn && !installedHere()) uninstall();
        const manager = active();
        if (!manager || performance.now() - feedAt >= 1500 || allowedGate(manager) <= 0) return;
        if ((feed.mode !== 'music' || feed.energy <= 0.03) && !reactions?.moving()) return;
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
        if (performance.now() - feedAt >= 1500) {
            reactions?.listening(false);
            if (installedOn && installedOn !== window.live2dManager) uninstall();
        }
        openStream();
        if (!installedHere()) maybeInstall();
    }

    window.addEventListener('neko-assistant-turn-start', () => { inTurn = true; reactions?.stop(); });
    window.addEventListener('neko-assistant-turn-end', () => { inTurn = false; });
    window.addEventListener('neko-assistant-speech-start', () => { speaking++; reactions?.stop(); });
    for (const kind of ['live2d', 'vrm', 'mmd', 'pngtuber']) {
        window.addEventListener(kind + '-model-loaded', () => { reactions?.stop(); uninstall(); });
    }
    document.addEventListener?.('visibilitychange', housekeeping);
    window.addEventListener('neko-assistant-speech-end', () => { speaking = 0; });
    window.addEventListener('neko-assistant-speech-cancel', () => { inTurn = false; speaking = 0; });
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
        pose3D,
        setEnabled(value) {
            enabled = value !== false;
            try { window.localStorage.setItem(STORAGE_KEY, enabled ? 'true' : 'false'); } catch (_) { /* ignore */ }
            housekeeping();
        },
        isEnabled: () => enabled,
        // The owner drives the body from now on: stop writing at once
        // instead of fading out underneath it.
        suppress(owner) { suppressors.add(String(owner || 'unknown')); reactions?.stop(); uninstall(); },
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
