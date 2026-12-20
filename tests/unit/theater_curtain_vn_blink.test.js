const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync(path.resolve(__dirname, '../../static/theater/curtain/vn/vn-motion.js'), 'utf8');
const flush = () => new Promise(resolve => setImmediate(resolve));

// Use the public motion API without begin(): the face rig doesn't own the eyes yet.
function createMotion() {
    let now = 0;
    let pose;
    const frames = new Set();
    const timers = new Map();
    const writes = {};
    const core = {
        getParameterValueById(id) { return /^ParamEye[LR]Open$/.test(id) ? 1 : 0; },
        setParameterValueById(id, value) { writes[id] = value; },
    };
    const window = {
        performance: { now: () => now },
        addEventListener() {},
        dispatchEvent() {},
        live2dManager: {
            currentModel: { internalModel: { coreModel: core } },
            setTemporaryPoseOverride(key, fn) { pose = fn; },
            clearTemporaryPoseOverride() { pose = null; },
        },
        nekoFramePacing: {
            requestPacedFrame(fn) {
                frames.add(fn);
                return () => frames.delete(fn);
            },
        },
        setTimeout(fn, delay) { timers.set(fn, now + delay); return fn; },
        clearTimeout(fn) { timers.delete(fn); },
    };
    window.window = window;
    vm.runInNewContext(source, window);
    return {
        motion: window.DemoVNMotion,
        frames,
        async advance(ms) {
            now += ms;
            for (const fn of [...frames]) {
                if (frames.delete(fn)) fn(now);
            }
            for (const [fn, due] of [...timers]) {
                if (due <= now && timers.delete(fn)) fn();
            }
            await flush();
        },
        eyes() {
            delete writes.ParamEyeLOpen;
            delete writes.ParamEyeROpen;
            pose(core);
            return [writes.ParamEyeLOpen, writes.ParamEyeROpen];
        },
    };
}

test('a completed blink closes both eyes and restores the current expression', async () => {
    const h = createMotion();
    await h.motion.expression('surprised', { duration: 0, blink: false });
    const blink = h.motion.blink({ times: 1, duration: 110, interval: 0 });
    await flush();
    await h.advance(22);
    assert.ok(h.eyes().every(value => value < 0.05));
    await h.advance(88);
    assert.equal(await blink, true);
    assert.deepEqual(h.eyes(), [1.35, 1.35]);
});

test('reset cancels the current blink and does not start the next one', async () => {
    for (const times of [1, 2]) {
        const h = createMotion();
        const blink = h.motion.blink({ times, interval: 0 });
        await flush();
        assert.equal(h.frames.size, 1);
        await h.motion.reset();
        await flush();
        assert.equal(h.frames.size, 0);
        assert.equal(await blink, false);
    }
});

test('a cancelled blink cannot overwrite a new expression on a later frame', async () => {
    const h = createMotion();
    const blink = h.motion.blink({ times: 2, duration: 110, interval: 0 });
    await flush();
    await h.motion.reset();
    await flush();
    await h.motion.expression('surprised', { duration: 0, blink: false });
    assert.deepEqual(h.eyes(), [1.35, 1.35]);
    for (const elapsed of [22, 88]) {
        await h.advance(elapsed);
        assert.deepEqual(h.eyes(), [1.35, 1.35]);
    }
    assert.equal(await blink, false);
});

test('a blink waiting for readiness does not restart after a synchronous reset', async () => {
    const h = createMotion();
    const blink = h.motion.blink({ times: 1, interval: 0 });
    await h.motion.reset();
    await flush();
    assert.equal(h.frames.size, 0);
    assert.equal(await blink, false);
});

test('the next expression keeps its closed-eye targets even if an earlier blink finishes', async () => {
    const h = createMotion();
    await h.motion.expression('surprised', { duration: 0, blink: false });
    const blink = h.motion.blink({ times: 2, duration: 110, interval: 0 });
    await flush();
    await h.advance(22);
    await h.motion.expression('pained', { duration: 0, blink: false });
    await h.advance(88);
    assert.deepEqual(h.eyes(), [0, 0]);
    assert.equal(await blink, false);

    const nextBlink = h.motion.blink({ times: 1, duration: 110, interval: 0 });
    await flush();
    await h.advance(110);
    assert.equal(await nextBlink, true);
    assert.deepEqual(h.eyes(), [0, 0], 'zero is a valid eyelid target');
});

test('reset between blinks invalidates the remaining delayed steps', async () => {
    const h = createMotion();
    const blink = h.motion.blink({ times: 2, duration: 110, interval: 220 });
    await flush();
    await h.advance(110);
    assert.equal(h.frames.size, 0);
    await h.motion.reset();
    await h.advance(220);
    assert.equal(h.frames.size, 0);
    assert.equal(await blink, false);
});
