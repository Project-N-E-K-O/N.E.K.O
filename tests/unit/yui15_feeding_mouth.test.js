'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');
const script = new vm.Script(fs.readFileSync(path.resolve(__dirname,
    '../../static/tutorial/yui15/lessons/avatar-practice.js'), 'utf8'));

async function feeding(reduced = false) {
    const abort = new AbortController(), frames = new Set(), writes = [], spoken = [], bounces = [];
    let ms = 0, cleanup, finish, ready, covering = false, speaking = false;
    const mounted = new Promise(resolve => { ready = resolve; });
    const drop = new Promise(resolve => { finish = resolve; });
    const element = () => Object.assign(new EventTarget(), {
        style: {}, setAttribute() {}, classList: { toggle() {} }, append() {},
        animate() { const a = {cancel() { a.cancelled = true; }}; bounces.push(a); return a; }
    });
    const canvas = Object.assign(element(), {
        isConnected: true,
        getBoundingClientRect: () => ({ left: 0, top: 0, right: 600, bottom: 450, width: 600, height: 450 })
    });
    const transform = {apply: p => p};
    const model = {
        worldTransform: transform,
        internalModel: {localTransform: transform, getDrawableBounds(id) {
            const x = { ArtMesh195: 250, ArtMesh217: 350, ArtMesh230: 300 }[id];
            return { x: x - 2, y: 198, width: 4, height: 4 };
        }}
    };
    const manager = {
        modelName: 'yui-lolita', currentModel: model,
        pixi_app: { view: canvas, renderer: {screen: {width: 600, height: 450}} },
        mouthValue: 0, hasActiveLipSync: () => speaking,
        beginLipSync() { assert.fail('Practice must never acquire the voice channel'); },
        setMouth(value) {
            assert.equal(arguments.length, 1);
            assert.equal(this.currentModel, model);
            assert.equal(speaking, false);
            writes.push(value);
            this.mouthValue = value;
            return true;
        }
    };
    const bites = [];
    const window = Object.assign(new EventTarget(), {
        live2dManager: manager, innerWidth: 600, innerHeight: 450, performance: {now: () => ms}, appState: {}
    });
    const document = {createElement: element, elementFromPoint: () => covering ? null : canvas};
    script.runInNewContext({
        window, document, AbortController, Audio: class {
            async play() { bites.push(this.volume); }
            pause() {}
        },
        requestAnimationFrame(f) { frames.add(f); return f; }, cancelAnimationFrame(f) { frames.delete(f); }
    });
    const t = {
        anchor: canvas, signal: abort.signal, reduced, muted: true,
        cleanup(f) { cleanup = f; }, prop: () => () => {}, caption() {},
        async say(id) {
            spoken.push(id);
            assert.equal(manager.mouthValue, 0, 'no residual opening at the start of a line');
            if (id === 104) speaking = true;
        },
        async practice(_, {action}) {
            if (action === 'drop') { ready(); return drop; }
            return {ok:true};
        }
    };
    const done = window.Yui15AvatarPractice.useTool(t, true);
    await mounted;
    const frame = (dt = 20) => {
        ms += dt;
        for (const f of [...frames]) { frames.delete(f); f(ms); }
        return manager.mouthValue;
    };
    const input = (type, x = 300) => canvas.dispatchEvent(Object.assign(new Event(type),
        { clientX: x, clientY: 200, pointerId: 1, isPrimary: true, button: 0 }));
    const hit = () => { input('pointerdown'); input('pointerup'); };
    async function close(cancel = false) {
        if (cancel) { abort.abort(); cleanup(); }
        finish();
        const count = await done;
        cleanup();
        assert.equal(frames.size, 0);
        return count;
    }
    return { window, manager, model, frame, input, hit, writes, spoken, bounces, close, bites, t,
        cover(v) { covering = v; }, voice(v) { speaking = v !== null; manager.mouthValue = v ?? 0; } };
}

test('each bite uses the current system effects gain without changing the feed count', async () => {
    for (const muted of [false, true]) {
        const f = await feeding();
        f.t.muted = muted;
        f.hit();
        f.window.getSfxGain = () => 0;
        f.hit();
        f.window.getSfxGain = () => .5;
        f.hit();
        assert.deepEqual(f.bites, muted ? [] : [.35, .175]);
        assert.equal(await f.close(), 3);
    }
});

test('only an exposed hit target opens the mouth, smoothly and proportionally', async () => {
    const f = await feeding();
    f.input('pointermove', 349);
    assert.equal(f.frame(), 0);
    f.input('pointermove', 347);
    const start = f.frame();
    const edge = f.frame(64);
    assert.ok(start > 0 && start < edge && edge < .4);
    f.input('pointermove');
    assert.ok(f.frame(64) > .45);
    assert.ok(f.frame(64) > .65);
    f.cover(true);
    assert.ok(f.frame(64) < .25);
    for (let i = 0; i < 4; i++) f.frame(64);
    assert.equal(f.manager.mouthValue, 0);
    f.cover(false);
    assert.ok(f.frame() > 0);
    f.window.dispatchEvent(new Event('blur'));
    assert.equal(f.frame(), 0);
    f.input('pointermove');
    assert.ok(f.frame() > 0);
    f.model.visible = false;
    assert.equal(f.frame(), 0);
    assert.equal(await f.close(), 0);
});

test('first bite hands off to the line, later bites close and rebound, third one settles shut', async () => {
    const f = await feeding();
    f.input('pointermove');
    assert.ok(f.frame(64) > .4);
    f.hit();
    assert.deepEqual(f.spoken, [103, 104]);
    assert.equal(f.frame(), 0);
    f.voice(null);
    for (let i = 0; i < 2; i++) {
        assert.equal(f.frame(64), 0);
        f.input('pointermove', 301);
        assert.equal(f.frame(64), 0);
        f.input('pointermove', 312);
        assert.equal(f.frame(64), 0);
        f.input('pointermove', 308);
        f.frame(64);
        f.frame(64);
        assert.ok(f.frame(64) > .6);
        f.hit();
        assert.equal(f.frame(40), 0);
        assert.ok(f.frame(50) > .1);
        assert.ok(f.frame(50) > .3);
        assert.ok(f.frame(50) < .2);
        f.frame(45);
        f.frame(20);
    }
    f.hit();
    for (let i = 0; i < 6; i++) assert.equal(f.frame(64), 0);
    assert.equal(f.bounces.length, 3);
    assert.equal(await f.close(), 3);
    assert.ok(f.bounces.every(a => a.cancelled));
});

test('withdrawing after a second bite stays shut until a real return or re-entry', async () => {
    for (const leave of [false, true]) {
        const f = await feeding();
        f.hit();
        f.voice(null);
        f.hit();
        assert.ok(f.frame(140) > .3);
        for (let j = 0; j < 7; j++) f.frame(60);
        for (const x of [309.7, 320.7, 320, 319, 317]) {
            f.input('pointermove', x);
            assert.equal(f.frame(40), 0, 'outward motion and jitter should keep the mouth closed');
        }
        if (leave) {
            f.input('pointermove', 348.5);
            assert.equal(f.frame(40), 0);
            f.input('pointermove', 347.8); // Re-enter the 48px radius with a short move.
        } else {
            f.input('pointermove', 316); // More than 4px closer, still inside.
        }
        assert.ok(f.frame(40) > 0);
        assert.equal(await f.close(), 2);
    }
});

test('a stationary repeat click still registers and rebounds without reopening on its own', async () => {
    const f = await feeding();
    f.hit();
    f.voice(null);
    for (let i = 0; i < 2; i++) {
        assert.equal(f.frame(500), 0);
        f.hit();
        assert.ok(f.frame(140) > .3);
        for (let j = 0; j < 6; j++) f.frame(60);
        assert.equal(f.frame(500), 0);
    }
    assert.equal(await f.close(), 3);
    assert.equal(f.bounces.length, 3);
});

test('silent gaps and rapid clicks during speech keep the voice owner, with feedback on each hit', async () => {
    const f = await feeding();
    f.hit();
    for (const v of [0, .68]) {
        f.voice(v);
        f.hit();
        assert.equal(f.frame(), v);
    }
    assert.equal(f.bounces.length, 3);
    assert.deepEqual(f.writes, []);
    assert.equal(await f.close(), 3);
    assert.equal(f.manager.mouthValue, .68);
});

test('drop, cancellation, model replacement and other writers cannot leave a stale override', async () => {
    for (const mode of ['drop','cancel','speech','swap','unowned','reduced']) {
        const f = await feeding(mode === 'reduced');
        f.input('pointermove');
        const opened = f.frame(64);
        if (mode === 'reduced') assert.equal(opened, 0);
        else assert.ok(opened > .4);
        if (mode === 'swap') {
            f.manager.currentModel = {};
            f.manager.mouthValue = .56;
        } else if (mode === 'speech') f.voice(.56);
        else if (mode === 'unowned') f.manager.mouthValue = .56;
        f.frame(64);
        await f.close(mode === 'cancel');
        assert.equal(f.manager.mouthValue, ['drop','cancel','reduced'].includes(mode) ? 0 : .56);
    }
});
