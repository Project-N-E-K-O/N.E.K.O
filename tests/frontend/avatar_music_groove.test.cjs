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
    let now = 1000;
    const frames = [], listeners = {}, sources = [];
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
        constructor(url) { this.url = url; this.closed = false; this.handlers = {}; sources.push(this); }
        addEventListener(type, fn) { this.handlers[type] = fn; }
        close() { this.closed = true; }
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
        addEventListener(type, fn) { (listeners[type] ||= []).push(fn); }
    };
    const context = {
        window, EventSource: FakeEventSource, console, Math, JSON, Number, String, Set, Map, Object,
        document: { hidden: false },
        performance: { now: () => now },
        requestAnimationFrame: fn => frames.push(fn)
    };
    vm.runInNewContext(SOURCE, context);
    const h = {
        window, manager, coreModel, sources, storage, context,
        get api() { return window.nekoMusicGroove; },
        get stream() { return sources[sources.length - 1]; },
        run(seconds, feed) {
            const steps = Math.round(seconds * 60);
            for (let i = 0; i < steps; i++) {
                now += 1000 / 60;
                if (feed && h.stream && !h.stream.closed && i % 3 === 0) h.stream.send(feed(now / 1000));
                const fn = frames.shift();
                if (fn) fn(now);
                const entry = manager._temporaryPoseOverrides.get('music_groove');
                if (entry) { coreModel.added = {}; entry.apply(coreModel); entry.apply(coreModel); }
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

test('nothing is written while no music app is playing', () => {
    const h = harness();
    h.run(1, () => ({ mode: 'idle' }));
    assert.equal(h.sources.length, 1);
    assert.equal(h.manager._temporaryPoseOverrides.size, 0);
    assert.equal(h.api.snapshot().strength, 0);
});

test('music sways the model with bounded additive offsets at low priority', () => {
    const h = harness();
    let maxZ = 0, maxBodyZ = 0;
    for (let i = 0; i < 12; i++) {
        h.run(0.25, h.music());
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

test('offsets are added once per frame although the hook runs twice', () => {
    const h = harness();
    h.run(3, h.music());
    const once = { ...h.coreModel.added };
    const offsets = h.api.snapshot().offsets;
    assert.ok(Math.abs(once.ParamAngleZ - offsets.ParamAngleZ * 8) < 1e-6);
});

test('offsets follow each model\'s own parameter range, never beyond the standard size', () => {
    const narrow = harness({ ranges: { ...RANGES, ParamAngleZ: [-10, 10] } });
    const wide = harness({ ranges: { ...RANGES, ParamAngleZ: [-90, 90] } });
    let n = 0, w = 0;
    for (let i = 0; i < 12; i++) {
        narrow.run(0.25, narrow.music());
        wide.run(0.25, wide.music());
        n = Math.max(n, Math.abs(narrow.coreModel.added.ParamAngleZ || 0));
        w = Math.max(w, Math.abs(wide.coreModel.added.ParamAngleZ || 0));
    }
    assert.ok(n <= 10 / 3 + 0.01, `narrow ${n}`);
    assert.ok(w <= 10, `wide ${w}`);
});

test('the nod dips on the beat for a steady fast song', () => {
    const h = harness();
    h.run(4, h.music(120));
    const samples = [];
    for (let i = 0; i < 60; i++) {
        h.run(1 / 60, h.music(120));
        samples.push({ y: h.api.snapshot().offsets.ParamAngleY, phase: (h.context.performance.now() / 1000 * 2) % 1 });
    }
    const lowest = samples.reduce((a, b) => (b.y < a.y ? b : a));
    const distance = Math.min(lowest.phase, 1 - lowest.phase);
    assert.ok(distance < 0.15, `lowest nod at phase ${lowest.phase}`);
});

test('she sways less while speaking and fully again afterwards', () => {
    const h = harness();
    h.run(3, h.music());
    assert.ok(h.api.snapshot().strength > 0.9);
    h.emit('neko-assistant-speech-start', { turnId: 't' });
    h.run(2, h.music());
    assert.ok(Math.abs(h.api.snapshot().strength - 0.35) < 0.05, String(h.api.snapshot().strength));
    h.emit('neko-assistant-speech-end', { turnId: 't' });
    h.run(2, h.music());
    assert.ok(h.api.snapshot().strength > 0.9);
});

for (const [name, block] of [
    ['the tutorial', h => { h.window.isInTutorial = true; }],
    ['a theater show', h => { h.window.nekoGalStage = { state: () => ({ began: true }) }; }],
    ['a performance that locks motion', h => { h.manager.locked = true; }],
    ['dragging', h => { h.manager._isDraggingModel = true; }],
    ['a module that takes over', h => { h.api.suppress('plugin'); }]
]) {
    test(`it steps aside during ${name}`, () => {
        const h = harness();
        h.run(3, h.music());
        assert.ok(h.manager._temporaryPoseOverrides.has('music_groove'));
        block(h);
        h.run(3, h.music());
        assert.equal(h.manager._temporaryPoseOverrides.has('music_groove'), false);
    });
}

test('released suppression brings the sway back', () => {
    const h = harness();
    h.api.suppress('plugin');
    h.run(3, h.music());
    assert.equal(h.manager._temporaryPoseOverrides.size, 0);
    h.api.release('plugin');
    h.run(3, h.music());
    assert.ok(h.manager._temporaryPoseOverrides.has('music_groove'));
});

test('stopping the music fades out and removes the pose', () => {
    const h = harness();
    h.run(3, h.music());
    h.run(4, () => ({ mode: 'idle' }));
    assert.equal(h.manager._temporaryPoseOverrides.size, 0);
});

test('a stalled stream is treated as no music', () => {
    const h = harness();
    h.run(3, h.music());
    h.run(4);
    assert.equal(h.manager._temporaryPoseOverrides.size, 0);
});

test('turning it off closes the stream and is remembered', () => {
    const h = harness();
    h.run(2, h.music());
    h.api.setEnabled(false);
    h.run(0.5, h.music());
    assert.equal(h.stream.closed, true);
    assert.equal(h.manager._temporaryPoseOverrides.size, 0);
    assert.equal(h.storage['neko.musicGroove.enabled'], 'false');
    const again = harness({ storage: h.storage });
    again.run(1);
    assert.equal(again.sources.length, 0);
});

test('non-Live2D models never open the stream', () => {
    const h = harness({ modelType: 'vrm' });
    h.run(1);
    assert.equal(h.sources.length, 0);
});

test('an unsupported platform closes the stream for good', () => {
    const h = harness();
    h.run(0.1);
    h.stream.send({ mode: 'unsupported' });
    h.run(2);
    assert.equal(h.sources.length, 1);
    assert.equal(h.stream.closed, true);
    assert.equal(h.api.snapshot().unsupported, true);
});

test('the built-in player is counted only while it is audible', () => {
    const quiet = harness();
    quiet.run(0.1);
    assert.equal(quiet.stream.url, '/api/music/groove/stream');
    const playing = harness({ audible: true });
    playing.run(0.1);
    assert.equal(playing.stream.url, '/api/music/groove/stream?include_self=true');
});
