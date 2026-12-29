'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const vm = require('node:vm');
const { createAvatarRuntimeHost } = require('../../static/avatar/avatar-runtime-host.js');
const source = readFileSync(join(__dirname, '../../static/pngtuber-core.js'), 'utf8');
const desk = { x: -0.24, y: -0.48 };
const rest = { x: -0.32, y: -0.09 };

function fixture(state, features = {}) {
    let pose = null, now = 1000, id = 0;
    const frames = new Map(), draws = [];
    const window = new EventTarget();
    window.innerWidth = window.innerHeight = 120;
    window.AvatarRuntimeHost = { getWorkPose: () => pose };
    const schedule = fn => { frames.set(++id, fn); return id; };
    const document = { hidden: false, createElement: () => ({ getContext: () => ({ ...ctx, drawImage() {} }) }) };
    vm.runInNewContext(source, {
        window, document, CustomEvent,
        performance: { now: () => now },
        requestAnimationFrame: schedule, setTimeout: schedule,
        cancelAnimationFrame: key => frames.delete(key), clearTimeout: key => frames.delete(key)
    });
    const m = window.pngtuberManager = new window.PNGTuberManager();
    const layer = { _imageIndex: 0, state };
    m.config = { adapter: 'layered_canvas_v1', layered_metadata: 'local.json', source_format: 'pngtube_remix_pngremix' };
    m.layeredMetadata = { layers: [layer], runtime_features: { layered_breathing: false, ...features } };
    m.layeredImages.set(0, { width: 10 * (state.hframes || 1), height: 10 * (state.vframes || 1) });
    m.layeredAnimationStart = 123;
    let offset;
    const ctx = {
        setTransform() {}, clearRect() {}, save() {}, restore() {}, rotate() {}, scale() {},
        translate(x, y) { offset = [x - 5, y - 5]; },
        drawImage(_, sx, sy) { draws.push({ offset, sheet: [sx / 10, sy / 10] }); }
    };
    m.layeredCanvasLogicalWidth = m.layeredCanvasLogicalHeight = 10;
    m.canvasElement = { width: 10, height: 10, getContext: () => ctx,
        getBoundingClientRect: () => ({ left: 0, top: 0, width: 10, height: 10, right: 10, bottom: 10 }) };
    m.drawLayeredState();
    m.startLayeredAnimationLoop({ preserveTimeline: true });
    function change(next) {
        pose = next;
        window.dispatchEvent(new Event('neko:life-surface'));
    }
    function frame() {
        assert.equal(frames.size, 1, 'only the existing frame loop should run');
        now += 20;
        const [key, tick] = frames.entries().next().value;
        frames.delete(key);
        tick(now);
    }
    function settle() {
        const before = draws.length;
        for (let i = 0; i < 180 && frames.size; i++) frame();
        assert.equal(frames.size, 0, 'a settled gaze must not hold the frame loop open');
        assert.equal(m.layeredAnimationFrame, null);
        assert.equal(m.layeredAnimationStart, 123);
        return draws.length - before;
    }
    return { m, layer, change, settle, frame, document, window, frames, draws, last: () => draws.at(-1) };
}

test('a stopped position-only canvas wakes for work, break and exit without a pointer event', () => {
    const f = fixture({ follow_type: 0, pos_x_min: -20, pos_x_max: 20, pos_y_min: -10, pos_y_max: 10 });
    assert.equal(f.settle(), 0);
    f.change(desk);
    f.settle();
    assert.ok(f.draws.length > 1, 'work must wake the canvas');
    assert.ok(Math.abs(f.last().offset[0] + 4.8) < 0.05 && Math.abs(f.last().offset[1] - 4.8) < 0.05);
    const atRest = f.draws.length;
    f.change({ ...desk });
    f.m.handleLayeredPointerMove({ clientX: 10, clientY: 0 });
    f.settle();
    assert.equal(f.draws.length, atRest, 'duplicate snapshots and pointer input cannot wake a quiet pose');
    f.change(rest);
    f.settle();
    assert.ok(Math.abs(f.last().offset[1] - 0.9) < 0.05);
    f.m.setMouseTrackingEnabled(false);
    f.change(null);
    f.settle();
    assert.ok(Math.hypot(...f.last().offset) < 0.05);
    assert.equal(f.m.isMouseTrackingEnabled(), false);
});

test('velocity-following layers return to rest even when they reach each moving target in one frame', () => {
    for (const dragSpeed of [1, 3]) {
        const f = fixture({ follow_type: 0, follow_mouse_velocity: true, dragSpeed, pos_x_max: 20, pos_y_max: 10 });
        f.m.handleLayeredPointerMove({ clientX: 5, clientY: 5 });
        f.settle();
        f.change(desk);
        f.frame();
        assert.ok(Math.hypot(...f.last().offset) > 1, 'the pose change gives the layer an impulse');
        f.settle();
        assert.ok(Math.hypot(...f.last().offset) < 0.05, 'the impulse must decay before drawing stops');
        f.change(rest);
        f.frame();
        f.m.setMouseTrackingEnabled(false);
        f.change(null);
        f.settle();
        assert.ok(Math.hypot(...f.last().offset) < 0.05, 'losing pointer samples must not freeze the impulse');
    }
});

test('a snapped velocity layer keeps its chosen position without running extra frames', () => {
    const f = fixture({ follow_type: 0, follow_mouse_velocity: true, snap_pos: true, dragSpeed: 1, pos_x_max: 20 });
    f.m.handleLayeredPointerMove({ clientX: 5, clientY: 5 });
    f.settle();
    f.change(desk);
    f.frame();
    assert.ok(Math.abs(f.last().offset[0]) > 1);
    assert.equal(f.settle(), 0);
});

test('a hidden document waits for a browser frame instead of polling the unfinished pose', () => {
    const f = fixture({ follow_type: 0, pos_y_max: 10 });
    f.change(desk);
    f.frame();
    f.document.hidden = true;
    const before = f.draws.length;
    f.frame();
    assert.equal(f.draws.length, before);
    assert.equal(f.m._layeredAnimationDriveMode, 'raf');
    f.document.hidden = false;
    f.settle();
    assert.ok(Math.abs(f.last().offset[1] - 4.8) < 0.05);
});

test('an unavailable canvas cannot leave a pending work frame spinning', () => {
    const f = fixture({ follow_type: 0, pos_y_max: 10 });
    f.change(desk);
    f.frame();
    f.m.canvasElement.getContext = () => null;
    assert.equal(f.settle(), 0);
});

for (const event of ['neko-character-switch-settled', 'neko:home-tutorial-lock-changed', 'neko-game-window-state-change']) {
    test(`a deferred work snapshot takes effect on ${event} without another pointer event`, async () => {
        const f = fixture({ follow_type: 0, pos_y_max: 10 });
        const host = f.window.AvatarRuntimeHost;
        const read = host.getWorkPose;
        let blocked = true;
        host.getWorkPose = () => blocked ? null : read();
        f.change(desk);
        assert.equal(f.settle(), 0);
        // The game window's visibility handler can run after the PNG listener.
        f.window.addEventListener(event, () => { blocked = false; });
        f.window.dispatchEvent(new Event(event));
        await Promise.resolve();
        f.settle();
        assert.ok(Math.abs(f.last().offset[1] - 4.8) < 0.05);
    });
}

test('an unchanged raw pointer can still observe a newly effective work pose', () => {
    const f = fixture({ follow_type: 0, pos_y_max: 10 });
    const move = () => f.m.handleLayeredPointerMove({ clientX: 5, clientY: 5 });
    move();
    f.settle();
    f.window.AvatarRuntimeHost.getWorkPose = () => desk;
    move();
    f.settle();
    assert.ok(Math.abs(f.last().offset[1] - 4.8) < 0.05);
});

test('a state change after settling renders the new range without waiting for cursor input', () => {
    const f = fixture({ follow_type: 0, pos_y_max: 10 });
    f.layer.states = [f.layer.state, { follow_type: 0, pos_y_max: 30 }];
    f.m.layeredMetadata.state_count = 2;
    f.change(desk);
    f.settle();
    assert.equal(f.m.setLayeredStateIndex(1), true);
    f.settle();
    assert.ok(Math.abs(f.last().offset[1] - 14.4) < 0.05);
});

for (const kind of ['talking', 'click', 'drag']) {
    test(`${kind} eases both ways when a slot changes the effective gaze without a life event`, () => {
        const f = fixture({ follow_type: 0, pos_x_min: -20, pos_x_max: 20, pos_y_min: -10, pos_y_max: 10 });
        f.window.AvatarRuntimeHost = createAvatarRuntimeHost({ window: f.window });
        f.window.lanlan_config = { lanlan_name: 'A' };
        f.m.layeredMetadata.state_count = 2;
        f.m.layeredMetadata.state_catalog = [{ state_index: 1, name: kind + '_image' }];
        f.layer.states = [f.layer.state, { ...f.layer.state }];
        f.m.handleLayeredPointerMove({ clientX: 10, clientY: 0 });
        f.settle();
        f.window.__nekoLifeSurface = { lanlan_name: 'A', mode: 'work', working: true };
        f.change(desk);
        f.settle();
        const distance = ([x, y], [u, v]) => Math.hypot(x - u, y - v);
        const target = [20 * 5 / 115, -10];
        const before = f.last().offset;
        assert.ok(distance(before, [-4.8, 4.8]) < 0.05);
        assert.equal(f.m.setLayeredTransientSlot(kind), true);
        assert.ok(distance(f.last().offset, before) < 1, 'the first slot frame stays near the desk');
        assert.ok(f.settle() > 0);
        assert.ok(distance(f.last().offset, target) < 0.05);
        assert.equal(f.m.clearLayeredTransientSlot(kind), true);
        assert.ok(distance(f.last().offset, target) < 1, 'the first return frame stays near the pointer');
        assert.ok(f.settle() > 0);
        assert.ok(distance(f.last().offset, before) < 0.05);
    });
}

test('closed eyes align with a stationary face on the first blink draw', () => {
    const f = fixture({ follow_type: 0, pos_y_max: 10, should_blink: true, open_eyes: true });
    f.m.layeredMetadata.layers.push({ _imageIndex: 0, order: 1, state: { ...f.layer.state, open_eyes: false } });
    f.change(desk);
    f.settle();
    f.m.startLayeredBlinkLoop();
    f.frame();
    assert.equal(f.m.layeredBlinking, true);
    assert.ok(Math.abs(f.last().offset[1] - 4.8) < 0.05);
    f.m.clearLayeredTimers();
});

test('turning tracking off after dragging recenters even an inactive pointer', () => {
    const f = fixture({ follow_type: 0, pos_x_max: 20 });
    const move = () => f.m.handleLayeredPointerMove({ clientX: 85, clientY: 5 });
    move();
    f.settle();
    f.m._dragState = {};
    move();
    f.m._dragState = null;
    assert.equal(f.m.layeredPointer.active, false);
    f.m.setMouseTrackingEnabled(false);
    f.settle();
    assert.ok(Math.abs(f.last().offset[0]) < 0.05);
});

test('only a live standalone redraw can restart interpolation after the geometry changes', () => {
    const f = fixture({ follow_type: 0, follow_mouse_velocity: true, dragSpeed: 1, pos_x_max: 20 });
    f.m.handleLayeredPointerMove({ clientX: 5, clientY: 5 });
    f.settle();
    const rect = f.m.canvasElement.getBoundingClientRect;
    f.m.canvasElement.getBoundingClientRect = () => ({ ...rect(), left: 10 });
    assert.ok(f.m.renderLayeredSnapshotCanvas());
    assert.equal(f.frames.size, 0);
    f.m.drawLayeredState();
    assert.ok(Math.abs(f.last().offset[0]) > 1);
    assert.ok(f.settle() > 0);
    assert.ok(Math.abs(f.last().offset[0]) < 0.05);
    f.m._renderingPaused = true;
    f.m.canvasElement.getBoundingClientRect = rect;
    f.m.drawLayeredState();
    assert.equal(f.frames.size, 0);
});

test('hidden and paused canvases stay asleep and tracking preferences do not gate work', () => {
    const f = fixture({ follow_type: 0, pos_y_max: 10 });
    f.m.setMouseTrackingEnabled(false);
    const before = f.draws.length;
    for (const flag of ['_renderingPaused', '_reviewedHidden']) {
        f.m[flag] = true;
        f.change(desk);
        assert.equal(f.settle(), 0);
        f.m[flag] = false;
    }
    assert.equal(f.draws.length, before);
    f.change(desk);
    f.settle();
    assert.ok(Math.abs(f.last().offset[1] - 4.8) < 0.05);
    assert.equal(f.m.isMouseTrackingEnabled(), false);
});

test('animate_to_mouse receives only synthetic layer-relative distances including single-axis sheets', () => {
    const state = { non_animated_sheet: true, animate_to_mouse: true, hframes: 9, vframes: 9,
        pos_x_max: 100, pos_y_max: 50, animate_to_mouse_speed: 0.5 };
    const f = fixture(state, { sprite_sheet_animation: true });
    f.change(desk);
    const pointer = f.m.layeredPointer;
    Object.assign(pointer, { clientX: 900, clientY: 0, rawX: 500, rawY: -500 });
    const sample = overrides => f.m.layeredPointerForLayer(f.layer, { ...state, ...overrides }, null, 1000);
    const target = sample({});
    assert.deepEqual([target.rawX, target.rawY], [-24, 24]);
    assert.equal(target.clientX, undefined);
    assert.equal(sample({ pos_x_max: 0 }).rawX, 0);
    assert.equal(sample({ pos_y_max: 0 }).rawY, 0);
    f.settle();
    assert.deepEqual(f.last().sheet, [3, 6]);
    assert.equal(pointer.clientX, 900);
});

for (const [kind, state] of Object.entries({
    position: { follow_type: 0, pos_x_min: -20, pos_x_max: 20, pos_y_min: -10, pos_y_max: 10 },
    sheet: { non_animated_sheet: true, animate_to_mouse: true, hframes: 9, vframes: 9,
        pos_x_max: 100, pos_y_max: 50, animate_to_mouse_speed: 0.5 }
})) {
    test(`${kind}: raw movement beyond the canvas and disabling tracking each wake a stopped loop`, () => {
        const f = fixture(state, { sprite_sheet_animation: true });
        const move = clientX => f.m.handleLayeredPointerMove({ clientX, clientY: 5 });
        move(11);
        f.settle();
        const before = f.draws.length;
        move(85);
        assert.equal(f.draws.length, before, 'movement only schedules a draw');
        assert.ok(f.settle() > 0);
        if (kind === 'position') assert.ok(Math.abs(f.last().offset[0] - 13.91) < 0.05);
        else assert.deepEqual(f.last().sheet, [8, 4]);
        move(85);
        assert.equal(f.settle(), 0);
        f.m.setMouseTrackingEnabled(false);
        assert.ok(f.settle() > 0);
        if (kind === 'position') assert.ok(Math.abs(f.last().offset[0]) < 0.05);
        else assert.deepEqual(f.last().sheet, [4, 4]);
    });

    test(`${kind}: snapshot exports do not advance the on-screen work pose`, () => {
        function render(exports) {
            const f = fixture(state, { sprite_sheet_animation: true });
            f.change(desk);
            f.frame();
            for (let i = 0; i < exports; ++i) assert.ok(f.m.renderLayeredSnapshotCanvas());
            f.settle();
            return f.draws;
        }
        assert.deepEqual(render(12), render(0));
    });
}
