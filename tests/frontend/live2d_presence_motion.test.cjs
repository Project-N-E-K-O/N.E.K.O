'use strict';

const { test } = require('node:test');
const assert = require('node:assert/strict');
const { EventEmitter } = require('node:events');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { runInNewContext } = require('node:vm');
const source = readFileSync(join(__dirname, '../../static/live2d/live2d-presence-motion.js'), 'utf8');
const everyday = readFileSync(join(__dirname, '../../static/live2d/face/neko-everyday.js'), 'utf8');

function fixture(options = {}) {
    const window = new EventTarget(), view = new EventTarget();
    runInNewContext(source, { window });
    const rect = { left: 200, right: 400, top: 50, bottom: 260 };
    const projection = { a: .002, d: -.004, b: 0, c: 0, tx: -1, ty: 1 };
    const matrix = { a: -.01, d: -.02, b: .003, c: .004, tx: -.4, ty: .4 };
    const renderer = {
        screen: { width: 1000, height: 500 },
        globalUniforms: { uniforms: { projectionMatrix: projection } }
    };
    const internal = Object.assign(new EventEmitter(), {
        drawingMatrix: { ...matrix },
        draw() {
            assert.equal(this, internal);
            if (internal.fail) throw new Error('draw failed');
            return { ...this.drawingMatrix };
        }
    });
    const model = Object.assign(new EventEmitter(), {
        internalModel: internal, x: 300, y: 150, scale: { x: -1, y: 1 }, rotation: 0,
        containsPoint(p) { return p.x > 200 && p.x < 400; },
        hitTest(x, y) { return x > 200 && x < 400 && y < 260 ? ['head'] : []; }
    });
    const manager = {
        currentModel: model, pixi_app: { renderer, view },
        getModelScreenBounds: () => ({ ...rect, bottom: 600 }),
        getHeadScreenRectInfo: () => ({ rect: { ...rect, top: 120 } }),
        getModelDrawableScreenRects: () => [rect],
        getModelInputRegionRects: () => [rect]
    };
    const cancelled = [];
    const api = window.NekoLive2DPresenceMotion;
    const motion = api.create(manager, { onCancel: reason => cancelled.push(reason), ...options });
    return { api, motion, manager, model, internal, renderer, view, window, matrix, rect, cancelled };
}

test('screen projection is signed, uniform, non-accumulating and restored even on exceptions', () => {
    const { motion, model, manager, internal, renderer, matrix } = fixture();
    const original = [internal.draw, model.containsPoint, model.hitTest, manager.getModelInputRegionRects];
    assert(motion.apply({ near: 1, side: .5 }));
    const a = internal.draw();
    for (const key of ['a', 'b', 'c', 'd']) assert.equal(a[key], 1.19 * matrix[key]);
    assert(Math.abs(a.tx - (-.4 + 46 * .002)) < 1e-10);
    assert.deepEqual(internal.drawingMatrix, matrix);
    assert.deepEqual(internal.draw(), a);
    assert.deepEqual(model.scale, { x: -1, y: 1 });
    assert.deepEqual([model.x, model.y, model.rotation], [300, 150, 0]);
    internal.fail = true;
    assert.throws(() => internal.draw(), /draw failed/);
    assert.deepEqual(internal.drawingMatrix, matrix);
    internal.fail = false;
    renderer.renderTexture = { current: {} };
    assert.deepEqual(internal.draw(), matrix);
    renderer.renderTexture.current = null;
    renderer.objectRenderer = { renderingToScreen: false };
    assert.deepEqual(internal.draw(), matrix);
    motion.reset();
    assert.deepEqual([internal.draw, model.containsPoint, model.hitTest, manager.getModelInputRegionRects], original);
    assert.equal(model.listenerCount('destroy'), 0);
});

test('a vertical bob moves only the projection and maps the input region back to the same head', () => {
    const { motion, manager, internal, matrix, model, rect } = fixture();
    const [x,y] = [model.x, model.y];
    for (const bob of [1, -.5, 0]) {
        assert.equal(motion.apply({ bob }), true);
        const drawn = internal.draw();
        const [area] = manager.getModelInputRegionRects();
        const dy = (rect.bottom - rect.top) * bob * .071;
        assert.ok(Math.abs(area.top - rect.top - dy) < .001);
        assert.ok(Math.abs(drawn.ty - matrix.ty + .004 * dy) < .0001);
        assert.deepEqual([model.x, model.y], [x, y]);
        assert.deepEqual(internal.drawingMatrix, matrix);
    }
    assert.equal(motion.apply({ bob: NaN }), false);
});

test('only the displayed frame feeds native regions, PIXI, custom areas and the initial wheel', () => {
    const { api, motion, model, manager, internal, view, rect, cancelled } = fixture();
    motion.apply({ side: 1 });
    assert.equal(model.containsPoint({ x: 450 }), false);
    internal.draw();
    motion.apply({ side: -1 });
    const [visible] = manager.getModelInputRegionRects();
    assert.deepEqual([visible.left, visible.right], [292, 492]);
    assert.equal(model.containsPoint({ x: 450 }), true);
    assert.deepEqual(model.hitTest(450, 100), ['head']);
    assert.deepEqual(model.hitTest(245, 100), []);
    assert.deepEqual(api.press(model, new Event('pointerdown'), 450, 100).hitAreas, ['head']);
    const wheel = new Event('wheel');
    view.dispatchEvent(wheel);
    assert.equal(api.inputPoint(model, wheel, 450, 100).x, 358);
    assert.equal(api.inputPoint(model, new Event('wheel'), 450, 100), undefined);
    assert.equal(api.inputPoint({}, wheel, 450, 100), undefined);
    assert.equal(model.containsPoint({ x: 450 }), false);
    assert.equal(manager.getModelInputRegionRects()[0], rect);
    view.dispatchEvent(new Event('wheel'));
    assert.deepEqual(cancelled, ['wheel']);
    assert.equal(motion.apply({ near: 1 }), false);
    motion.reset();
    assert(motion.apply({ near: .2 }));
    motion.destroy();
    motion.reset();
    assert.equal(motion.apply({ near: 1 }), false);
});

test('the upper silhouette stays inside the visible window, even when scaled against a corner', () => {
    const { motion, window, internal, manager, rect } = fixture();
    window.getLive2DDesktopDefaultViewport = () => ({ width: 401, height: 300 });
    rect.top = 2;
    for (const side of [1, -1]) {
        motion.apply({ near: 2, side });
        internal.draw();
        const [ear] = manager.getModelInputRegionRects();
        assert(ear.top >= 2 && ear.right <= 400 && ear.left > 0);
        assert(ear.bottom < 300 && ear.width > 200 && ear.width < 238);
    }
});

test('the camera yields to other owners and never restores over real layout changes', () => {
    for (const [reason, change] of [
        ['input', f => { f.manager._isDraggingModel = true; }],
        ['input', f => { f.manager._touchGestures = { active: true }; }],
        ['input', f => { f.window.isLive2DHostModelDragActive = () => true; }],
        ['layout', f => { f.manager._pendingDisplaySwitch = true; }],
        ['layout', f => { f.manager._isSnapping = true; }],
        ['layout', f => { f.window.__nekoNiriPetPhysicalCrop = { isActive: () => true }; }],
        ['layout', f => { f.model.x += 62; f.model.scale.x = .4; }],
        ['layout', f => { f.renderer.screen.width += 80; }],
        ['locked', f => { f.manager.isLocked = true; }],
        ['locked', f => { f.manager.isLive2DPeekActive = () => true; }],
        ['model', f => { f.manager.currentModel = {}; }],
        ['model', f => { f.model.emit('destroy'); }],
        ['stage', f => { f.window.isInTutorial = true; }],
        ['stage', f => { f.window.nekoGalStage = { state: () => ({ began: true }) }; }],
        ['blur', f => { f.window.dispatchEvent(new Event('blur')); }],
        ['pointerdown', f => { f.view.dispatchEvent(new Event('pointerdown')); }],
        ['webglcontextlost', f => { f.view.dispatchEvent(new Event('webglcontextlost')); }],
    ]) {
        const f = fixture();
        const draw = f.internal.draw;
        assert(f.motion.apply({ near: .5 }));
        change(f);
        const pose = [f.model.x, f.model.scale.x];
        assert.deepEqual(f.internal.draw(), f.matrix);
        assert.equal(f.internal.draw, draw);
        assert.deepEqual(f.cancelled, [reason]);
        assert.equal(f.motion.apply({ side: 1 }), false);
        assert.deepEqual([f.model.x, f.model.scale.x], pose);
    }
});

test('one controller per model, with an optional host veto and non-owning cleanup', () => {
    let allowed = true;
    const f = fixture({ canPlay: () => allowed });
    const other = f.api.create(f.manager);
    assert(f.motion.apply({ side: 1 }));
    assert.equal(other.apply({ near: 1 }), false);
    allowed = false;
    assert.deepEqual(f.internal.draw(), f.matrix);
    assert.deepEqual(f.cancelled, ['host']);
    assert(other.apply({ near: 1 }));
    const newer = () => ['replacement'];
    f.model.hitTest = newer;
    other.destroy();
    assert.equal(f.model.hitTest, newer);
    f.motion.reset();
    assert.equal(f.motion.apply({ side: -1 }), false);
    assert.deepEqual(f.cancelled, ['host']);
});

test('a zero-weight frame must clear the same vetoes as a moving frame', () => {
    for (const veto of [
        f => { f.manager.isLocked = true; },
        f => { f.manager._live2DPeekState = { active: true, model: f.model }; },
        f => { f.window.isInTutorial = true; },
        f => { f.manager._isDraggingModel = true; },
    ]) {
        const f = fixture();
        veto(f);
        assert.equal(f.motion.apply({ near: 0, side: 0 }), false);
    }
    let allowed = true;
    const f = fixture({ canPlay: () => allowed });
    assert(f.motion.apply({ near: 1 }));
    allowed = false;
    assert.equal(f.motion.apply({}), false);
    assert.deepEqual(f.cancelled, ['host']);
});

// Run the real daily controller through the draw hook. The camera starts
// several frames after a click or a spoken cue can start changing the face.
function perform(x, text, { peek = false, anchor = x, viewport = 1000 } = {}) {
    const { window, model, manager, rect, internal } = fixture();
    const calls = [];
    model.x = anchor;
    rect.left = x - 100; rect.right = x + 100;
    manager.getModelScreenBounds = () => ({ ...rect, centerX: x, bottom: 600 });
    manager._live2DPeekState = { model, active: peek, phase: 'peeking' };
    window.getLive2DDesktopDefaultViewport = () => ({ width: viewport, height: 500 });
    window.NekoPresence = { apply: (_, cue) => calls.push(cue) };
    runInNewContext(everyday, { window });
    const face = { enabled: true, state: 'speaking', plan: { s: { text } } };
    let clock = 0;
    const day = window.NekoEveryday.create(manager, { face, canPlay: () => true, now: () => clock });
    if (text) {
        day.observe('turn', 'chat', text);
        day.planned('turn', text);
    } else day.tap();
    for (clock of [0, .03, .06, .09, .12, .18, .3, .6, 1.22]) {
        day.update(text ? 'turn' : null, face.plan.s, { voiced: true }, true);
        internal.emit('beforeModelUpdate');
        internal.draw();
    }
    const [shown] = manager.getModelInputRegionRects();
    day.destroy();
    assert.equal(model.x, anchor);
    return { dx: (shown.left + shown.right) / 2 - x, calls };
}

test('a host veto does not reserve the face or consume the cooldown of a later reply', () => {
    for (const key of ['isLocked', '_isDraggingModel', '_isSnapping']) {
        const { window, manager } = fixture();
        runInNewContext(everyday, { window });
        const face = { enabled: true, state: 'speaking' };
        let time = 0;
        const day = window.NekoEveryday.create(manager, { face, canPlay: () => true, now: () => time });
        function reply(id, expected) {
            const s = { text: '我在听。' };
            day.observe(id, 'chat', s.text);
            day.planned(id, s.text);
            face.plan = { s };
            assert.equal(day.reserves(id), expected, key);
            day.update(id, s, { voiced: true }, true);
            assert.equal(day.reserves(id), expected, key);
        }
        manager[key] = true;
        reply('locked', false);
        manager[key] = false;
        time = 8;
        reply('free', true);
        day.destroy();
    }
});

test('unlocked peek suppresses the whole click and voice, including pre-motion face cues', () => {
    for (const text of [null, '我在听。', '（凑近你）嗯。']) {
        assert.deepEqual(perform(875, text, { peek: true }), { dx: 0, calls: [] });
        const free = perform(700, text);
        assert(free.calls.length > 0 && free.calls.every(c => c.side === -1));
        assert(free.dx < 0);
    }
});

test('unspecified side moves away from the visible centre while explicit directions are kept', () => {
    assert.equal(perform(700, '我让开。').dx, 92);
    assert.equal(perform(400, '我让开。', { anchor: 530 }).dx, -92);
    assert.equal(perform(400, '我让开。', { viewport: 650 }).dx, 91);
    assert.equal(perform(105, '我让开。').dx, 0);
    assert.equal(perform(895, '我让开。').dx, 0);
    assert.equal(perform(700, '我往左挪一点。').dx, -92);
    assert.equal(perform(300, '我往右挪一点。').dx, 92);
});

test('an offset, CSS-scaled toolbar limits travel only on its visible side', () => {
    const f = fixture();
    f.view.getBoundingClientRect = () => ({ left: 20, right: 520, top: 10, bottom: 260 });
    // Toolbar begins at logical x=450. Face initially ends at 400.
    f.window.document = { querySelectorAll: () => [
        { getBoundingClientRect: () => ({ left: 245, right: 270, top: 85, bottom: 150 }) },
        { getBoundingClientRect: () => ({ left: 66, right: 116, top: 90, bottom: 175 }),
            checkVisibility: () => false }
    ] };
    for (const [side, right] of [[1, 438], [-1, 308]]) {
        assert(f.motion.apply({ side }));
        f.internal.draw();
        assert.equal(f.manager.getModelInputRegionRects()[0].right, right);
    }
});
