// Music sway: stream handling, yielding rules and the additive pose, run in a
// vm with a stubbed window, EventSource and frame clock.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

const SOURCE = fs.readFileSync(path.join(__dirname, '../../static/avatar/avatar-music-groove.js'), 'utf8');

const RANGES = {
    ParamAngleX: [-30, 30], ParamAngleY: [-30, 30], ParamAngleZ: [-30, 30],
    ParamBodyAngleX: [-10, 10], ParamBodyAngleY: [-10, 10], ParamBodyAngleZ: [-10, 10]
};

function harness({ modelType = 'live2d', audible = false, storage = {}, ranges = RANGES } = {}) {
    let now = 1000, rafCalls = 0, timer = null;
    const listeners = {}, sources = [];
    const ids = Object.keys(ranges);
    const coreModel = {
        added: {},
        getParameterIndex: id => ids.indexOf(id),
        getParameterMinimumValue: i => ranges[ids[i]][0],
        getParameterMaximumValue: i => ranges[ids[i]][1],
        addParameterValueByIndex(i, v) { this.added[ids[i]] = (this.added[ids[i]] || 0) + v; }
    };
    const manager = {
        currentModel: {},
        _temporaryPoseOverrides: new Map(),
        _isDraggingModel: false,
        locked: false,
        _allowsAvatarOperation(_, capability) { return !(this.locked && capability === 'motion'); },
        setTemporaryPoseOverride(source, apply, options) {
            this._temporaryPoseOverrides.set(source, { source, apply, priority: options.priority });
            return true;
        },
        clearTemporaryPoseOverride(source, entry) {
            if (this._temporaryPoseOverrides.get(source) === entry) this._temporaryPoseOverrides.delete(source);
        }
    };
    class FakeEventSource {
        constructor(url) { this.url = url; this.closed = false; this.readyState = 1; this.handlers = {}; sources.push(this); }
        addEventListener(type, fn) { this.handlers[type] = fn; }
        close() { this.closed = true; this.readyState = 2; }
        send(data) { this.handlers.groove({ data: JSON.stringify(data) }); }
    }
    const window = {
        live2dManager: manager,
        lanlan_config: { model_type: modelType },
        isMusicAudible: () => audible,
        localStorage: {
            getItem: key => (key in storage ? storage[key] : null),
            setItem: (key, value) => { storage[key] = String(value); }
        },
        addEventListener(type, fn) { (listeners[type] ||= []).push(fn); },
        setInterval(fn) { timer = fn; return 1; },
        clearInterval() { timer = null; }
    };
    const context = {
        window, EventSource: FakeEventSource, console, Math, JSON, Number, String, Set, Map, Object, Promise,
        document: { hidden: false },
        performance: { now: () => now },
        requestAnimationFrame: () => { rafCalls++; }
    };
    vm.runInNewContext(SOURCE, context);
    const h = {
        window, manager, coreModel, sources, storage, context,
        get rafCalls() { return rafCalls; },
        get now() { return now; },
        get api() { return window.nekoMusicGroove; },
        get stream() { return sources[sources.length - 1]; },
        // Simulates the renderer: 60 frames a second, the pose hook twice per
        // frame (before and after the core update), the 1 s housekeeping timer.
        async run(seconds, feed) {
            const steps = Math.round(seconds * 60);
            for (let i = 0; i < steps; i++) {
                now += 1000 / 60;
                if (feed && h.stream && !h.stream.closed && i % 3 === 0) h.stream.send(feed(now / 1000));
                if (i % 60 === 59 && timer) timer();
                const entry = manager._temporaryPoseOverrides.get('music_groove');
                coreModel.added = {};
                if (entry) {
                    entry.apply(coreModel, { now });
                    entry.apply(coreModel, { now: now + 1 });
                }
                await Promise.resolve();
            }
        },
        emit(type, detail = {}) { for (const fn of listeners[type] || []) fn({ detail }); },
        music(bpm = 128, extra = {}) {
            return t => ({ mode: 'music', app: 'Spotify', energy: 0.8, onset: 0.2, punch: 0.4, bpm,
                confidence: 0.95, phase: (t * bpm / 60) % 1, ...extra });
        }
    };
    return h;
}

test('nothing is written while no music app is playing', async () => {
    const h = harness();
    await h.run(1, () => ({ mode: 'idle' }));
    assert.equal(h.sources.length, 1);
    assert.equal(h.manager._temporaryPoseOverrides.size, 0);
    assert.equal(h.api.snapshot().strength, 0);
});

test('music sways the model with bounded additive offsets at low priority', async () => {
    const h = harness();
    let maxZ = 0, maxBodyZ = 0;
    for (let i = 0; i < 12; i++) {
        await h.run(0.25, h.music());
        maxZ = Math.max(maxZ, Math.abs(h.coreModel.added.ParamAngleZ || 0));
        maxBodyZ = Math.max(maxBodyZ, Math.abs(h.coreModel.added.ParamBodyAngleZ || 0));
    }
    const entry = h.manager._temporaryPoseOverrides.get('music_groove');
    assert.ok(entry);
    assert.equal(entry.priority, 5);
    assert.ok(maxZ > 1 && maxZ <= 10, `head tilt ${maxZ}`);
    assert.ok(maxBodyZ > 0.5 && maxBodyZ <= 6, `body sway ${maxBodyZ}`);
    for (const [id, value] of Object.entries(h.coreModel.added)) {
        assert.ok(Math.abs(value) <= 12, `${id}=${value}`);
    }
    assert.equal(h.api.snapshot().app, 'Spotify');
    assert.ok(Math.abs(h.api.snapshot().bpm - 128) < 2);
});

test('offsets are added once per frame although the hook runs twice', async () => {
    const h = harness();
    await h.run(3, h.music());
    const once = { ...h.coreModel.added };
    const offsets = h.api.snapshot().offsets;
    assert.ok(Math.abs(once.ParamAngleZ - offsets.ParamAngleZ * 8) < 1e-6);
});

test('offsets follow each model\'s own parameter range, never beyond the standard size', async () => {
    const narrow = harness({ ranges: { ...RANGES, ParamAngleZ: [-10, 10] } });
    const wide = harness({ ranges: { ...RANGES, ParamAngleZ: [-90, 90] } });
    let n = 0, w = 0;
    for (let i = 0; i < 12; i++) {
        await narrow.run(0.25, narrow.music());
        await wide.run(0.25, wide.music());
        n = Math.max(n, Math.abs(narrow.coreModel.added.ParamAngleZ || 0));
        w = Math.max(w, Math.abs(wide.coreModel.added.ParamAngleZ || 0));
    }
    assert.ok(n <= 10 / 3 + 0.01, `narrow ${n}`);
    assert.ok(w <= 10, `wide ${w}`);
});

test('the nod dips on the beat for a steady fast song', async () => {
    const h = harness();
    await h.run(4, h.music(120));
    const samples = [];
    for (let i = 0; i < 60; i++) {
        await h.run(1 / 60, h.music(120));
        samples.push({ y: h.api.snapshot().offsets.ParamAngleY, phase: (h.context.performance.now() / 1000 * 2) % 1 });
    }
    const lowest = samples.reduce((a, b) => (b.y < a.y ? b : a));
    const distance = Math.min(lowest.phase, 1 - lowest.phase);
    assert.ok(distance < 0.15, `lowest nod at phase ${lowest.phase}`);
});

test('she sways less while speaking and fully again afterwards', async () => {
    const h = harness();
    await h.run(3, h.music());
    assert.ok(h.api.snapshot().strength > 0.9);
    h.emit('neko-assistant-speech-start', { turnId: 't' });
    await h.run(2, h.music());
    assert.ok(Math.abs(h.api.snapshot().strength - 0.35) < 0.05, String(h.api.snapshot().strength));
    h.emit('neko-assistant-speech-end', { turnId: 't' });
    await h.run(2, h.music());
    assert.ok(h.api.snapshot().strength > 0.9);
});

for (const [name, block] of [
    ['the tutorial', h => { h.window.isInTutorial = true; }],
    ['a theater show', h => { h.window.nekoGalStage = { state: () => ({ began: true }) }; }],
    ['a performance that locks motion', h => { h.manager.locked = true; }],
    ['dragging', h => { h.manager._isDraggingModel = true; }],
    ['a module that takes over', h => { h.api.suppress('plugin'); }]
]) {
    test(`it steps aside during ${name}`, async () => {
        const h = harness();
        await h.run(3, h.music());
        assert.ok(h.manager._temporaryPoseOverrides.has('music_groove'));
        block(h);
        await h.run(3, h.music());
        assert.equal(h.manager._temporaryPoseOverrides.has('music_groove'), false);
    });
}

test('released suppression brings the sway back', async () => {
    const h = harness();
    h.api.suppress('plugin');
    await h.run(3, h.music());
    assert.equal(h.manager._temporaryPoseOverrides.size, 0);
    h.api.release('plugin');
    await h.run(3, h.music());
    assert.ok(h.manager._temporaryPoseOverrides.has('music_groove'));
});

test('stopping the music fades out and removes the pose', async () => {
    const h = harness();
    await h.run(3, h.music());
    await h.run(4, () => ({ mode: 'idle' }));
    assert.equal(h.manager._temporaryPoseOverrides.size, 0);
});

test('a stalled stream is treated as no music', async () => {
    const h = harness();
    await h.run(3, h.music());
    await h.run(4);
    assert.equal(h.manager._temporaryPoseOverrides.size, 0);
});

test('turning it off closes the stream and is remembered', async () => {
    const h = harness();
    await h.run(2, h.music());
    h.api.setEnabled(false);
    await h.run(0.5, h.music());
    assert.equal(h.stream.closed, true);
    assert.equal(h.manager._temporaryPoseOverrides.size, 0);
    assert.equal(h.storage['neko.musicGroove.enabled'], 'false');
    const again = harness({ storage: h.storage });
    await again.run(1);
    assert.equal(again.sources.length, 0);
});

test('non-Live2D models never open the stream', async () => {
    const h = harness({ modelType: 'vrm' });
    await h.run(1);
    assert.equal(h.sources.length, 0);
});

test('an unsupported platform closes the stream for good', async () => {
    const h = harness();
    await h.run(0.1);
    h.stream.send({ mode: 'unsupported' });
    await h.run(2);
    assert.equal(h.sources.length, 1);
    assert.equal(h.stream.closed, true);
    assert.equal(h.api.snapshot().unsupported, true);
});

test('the built-in player is counted only while it is audible', async () => {
    const quiet = harness();
    await quiet.run(0.1);
    assert.equal(quiet.stream.url, '/api/music/groove/stream');
    const playing = harness({ audible: true });
    await playing.run(0.1);
    assert.equal(playing.stream.url, '/api/music/groove/stream?include_self=true');
});

test('it never runs a frame loop of its own, so the pet window can idle', async () => {
    const h = harness();
    await h.run(2, () => ({ mode: 'idle' }));
    await h.run(3, h.music());
    await h.run(4, () => ({ mode: 'idle' }));
    assert.equal(h.rafCalls, 0);
});

test('nothing is computed while the pose is not installed', async () => {
    const h = harness();
    await h.run(2, () => ({ mode: 'idle' }));
    assert.equal(h.manager._temporaryPoseOverrides.size, 0);
    assert.deepEqual(Object.values(h.api.snapshot().offsets).filter(Boolean), []);
});

test('a stream the browser gave up on is opened again', async () => {
    const h = harness();
    await h.run(0.5, h.music());
    // An HTTP error while the server restarts closes EventSource for good.
    h.stream.readyState = 2;
    await h.run(2.1);
    assert.equal(h.sources.length, 2);
    assert.equal(h.stream.readyState, 1);
    await h.run(3, h.music());
    assert.ok(h.manager._temporaryPoseOverrides.has('music_groove'));
});

test('the sway comes back after the model is reloaded in the same manager', async () => {
    const h = harness();
    await h.run(3, h.music());
    assert.ok(h.manager._temporaryPoseOverrides.has('music_groove'));
    // Loading another model rebuilds the override map.
    h.manager._temporaryPoseOverrides = new Map();
    await h.run(0.5, h.music());
    assert.ok(h.manager._temporaryPoseOverrides.has('music_groove'));
    assert.equal(h.api.snapshot().installed, true);
});

test('a module that takes over stops the writes at once', async () => {
    const h = harness();
    await h.run(3, h.music());
    h.api.suppress('plugin');
    assert.equal(h.manager._temporaryPoseOverrides.has('music_groove'), false);
    await h.run(1 / 60, h.music());
    assert.deepEqual(h.coreModel.added, {});
});

test('another player without a tempo yet does not inherit the old beat', async () => {
    const h = harness();
    await h.run(3, h.music(150));
    assert.ok(h.api.snapshot().bpm > 140);
    await h.run(0.5, h.music(0, { app: 'QQ Music', confidence: 0 }));
    assert.equal(h.api.snapshot().bpm, 0);
    await h.run(1, h.music(96, { app: 'QQ Music' }));
    assert.ok(Math.abs(h.api.snapshot().bpm - 96) < 2, String(h.api.snapshot().bpm));
});

test('figures keep changing after a long song gives way to a loose one', async () => {
    const h = harness();
    await h.run(60, h.music(120));
    // The song ends, then one without a steady beat starts.
    await h.run(3, () => ({ mode: 'idle' }));
    const figures = new Set();
    for (let i = 0; i < 28; i++) {
        await h.run(0.5, h.music(0, { confidence: 0 }));
        figures.add(h.api.snapshot().figure);
    }
    assert.ok(figures.size >= 2, [...figures].join(','));
});

test('a server that keeps refusing is retried less and less often', async () => {
    const h = harness();
    await h.run(0.5);
    const opened = [];
    for (let i = 0; i < 180; i++) {
        if (h.stream.readyState !== 2) {
            opened.push(h.now);
            h.stream.readyState = 2;   // every attempt is refused (403)
        }
        await h.run(1);
    }
    // 1 s, 2 s, 4 s ... capped at a minute: a handful of attempts, not 180.
    assert.ok(h.sources.length <= 10, String(h.sources.length));
    const gaps = opened.slice(1).map((t, i) => t - opened[i]);
    assert.ok(gaps[gaps.length - 1] >= 50000, gaps.join(','));
});

test('a stream that worked again retries quickly the next time', async () => {
    const h = harness();
    await h.run(0.5);
    for (let i = 0; i < 4; i++) { h.stream.readyState = 2; await h.run(20); }
    await h.run(1, h.music());   // connected and talking again
    const before = h.sources.length;
    h.stream.readyState = 2;
    await h.run(2.1);
    assert.equal(h.sources.length, before + 1);
});

function maxFrameStep(samples) {
    let worst = 0;
    for (let i = 1; i < samples.length; i++) {
        for (const id of Object.keys(samples[i])) {
            worst = Math.max(worst, Math.abs((samples[i][id] || 0) - (samples[i - 1][id] || 0)));
        }
    }
    return worst;
}

async function record(h, seconds, feed) {
    const out = [];
    for (let i = 0; i < Math.round(seconds * 60); i++) {
        await h.run(1 / 60, feed);
        out.push({ ...h.coreModel.added });
    }
    return out;
}

test('the pose does not jump when the tempo locks in', async () => {
    const h = harness();
    await h.run(3, h.music(0, { confidence: 0 }));   // the first seconds of a song: no tempo yet
    const steady = maxFrameStep(await record(h, 3, h.music(128)));
    const h2 = harness();
    await h2.run(3, h2.music(0, { confidence: 0 }));
    const before = await record(h2, 0.1, h2.music(0, { confidence: 0 }));
    const locking = maxFrameStep(before.concat(await record(h2, 0.5, h2.music(128))));
    assert.ok(locking < Math.max(1, steady * 1.5), `lock ${locking} vs steady ${steady}`);
});

test('a tempo hovering around the half-time edge does not shake the pose', async () => {
    const h = harness();
    await h.run(3, h.music(146));
    let samples = [];
    for (let i = 0; i < 8; i++) {
        samples = samples.concat(await record(h, 0.5, h.music(i % 2 ? 152 : 139)));
    }
    assert.ok(maxFrameStep(samples) < 1.2, String(maxFrameStep(samples)));
});

test('dropping the built-in player drops its beat at once', async () => {
    const h = harness({ audible: true });
    await h.run(3, h.music(120, { app: 'N.E.K.O', self: true }));
    assert.equal(h.api.snapshot().app, 'N.E.K.O');
    h.window.isMusicAudible = () => false;
    h.emit('neko-music-playback-change');
    assert.equal(h.stream.url, '/api/music/groove/stream');
    assert.equal(h.api.snapshot().mode, 'idle');
    assert.equal(h.api.snapshot().bpm, 0);
});

test('switching to the built-in player keeps an outside player\'s beat meanwhile', async () => {
    const h = harness();
    await h.run(3, h.music(120));
    h.window.isMusicAudible = () => true;
    h.emit('neko-music-playback-change');
    assert.equal(h.stream.url, '/api/music/groove/stream?include_self=true');
    assert.equal(h.api.snapshot().mode, 'music');
    assert.ok(h.api.snapshot().bpm > 100);
});

test('a network error is left to the browser, which retries by itself', async () => {
    const h = harness();
    await h.run(1, h.music());
    h.stream.readyState = 0;   // CONNECTING: the port is closed while the server restarts
    await h.run(10);
    assert.equal(h.sources.length, 1);
});

test('the old beat stops as soon as the stream is refused', async () => {
    const h = harness();
    await h.run(3, h.music());
    assert.ok(h.api.snapshot().bpm > 100);
    h.stream.readyState = 2;
    await h.run(1.1);
    assert.equal(h.api.snapshot().bpm, 0);
    assert.equal(h.api.snapshot().mode, 'idle');
});

test('switching the feature off and on keeps backing off', async () => {
    const h = harness();
    await h.run(0.5);
    for (let i = 0; i < 4; i++) { h.stream.readyState = 2; await h.run(1 / 60); while (h.sources[h.sources.length - 1].readyState === 2) await h.run(1); }
    h.stream.readyState = 2;
    await h.run(1.1);   // refused a fifth time: the next try is 16 s away
    const count = h.sources.length;
    h.api.setEnabled(false);
    h.api.setEnabled(true);
    await h.run(5);
    assert.equal(h.sources.length, count);
    await h.run(13);
    assert.equal(h.sources.length, count + 1);
});

test('a built-in player turned down to zero does not count as music', async () => {
    const h = harness();
    h.window.getMusicPlaybackSnapshot = () => ({ audible: true, muted: true, volume: 0 });
    h.emit('neko-music-playback-change');
    await h.run(0.1);
    assert.equal(h.stream.url, '/api/music/groove/stream');
    h.window.getMusicPlaybackSnapshot = () => ({ audible: true, muted: false, volume: 0.4 });
    h.emit('neko-music-playback-change');
    assert.equal(h.stream.url, '/api/music/groove/stream?include_self=true');
});

test('a refusal right before the page is hidden still backs off', async () => {
    const h = harness();
    await h.run(0.5);
    for (let i = 0; i < 3; i++) { h.stream.readyState = 2; await h.run(1 / 60); while (h.sources[h.sources.length - 1].readyState === 2) await h.run(1); }
    h.stream.readyState = 2;            // refused a fourth time ...
    h.context.document.hidden = true;   // ... and the window is hidden before the next tick
    await h.run(1.1);
    h.context.document.hidden = false;
    const count = h.sources.length;
    await h.run(3);
    assert.equal(h.sources.length, count, 'the 8 s back-off still applies');
    await h.run(6);
    assert.equal(h.sources.length, count + 1);
});
