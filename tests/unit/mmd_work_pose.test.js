'use strict';

const { test } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const vm = require('node:vm');
const { createAvatarRuntimeHost } = require('../../static/avatar/avatar-runtime-host.js');

const read = file => readFileSync(join(__dirname, '../../static', file), 'utf8');
const three = import('data:text/javascript;base64,' + Buffer.from(read('libs/three.core.js')).toString('base64'));

async function scene(t, mouseTrackingEnabled = true) {
    const THREE = await three;
    t.mock.timers.enable({ apis: ['Date', 'setInterval', 'setTimeout'] });
    const window = {
        THREE, mouseTrackingEnabled, addEventListener() {},
        lanlan_config: { lanlan_name: 'A' },
        __nekoLifeSurface: { lanlan_name: 'A', mode: 'work', working: true },
        nekoFramePacing: { activeTimerTickFps: () => 60 },
    };
    window.AvatarRuntimeHost = createAvatarRuntimeHost({ window });
    const ctx = vm.createContext({
        window, console, performance: { now: Date.now },
        localStorage: { getItem: () => 'high' },
        setInterval, clearInterval, setTimeout, clearTimeout,
    });
    vm.runInContext(read('mmd/mmd-core.js'), ctx);
    vm.runInContext(read('mmd/mmd-cursor-follow.js'), ctx);
    const head = new THREE.Bone();
    head.name = '頭';
    const camera = new THREE.PerspectiveCamera();
    camera.position.set(0, 0, 5);
    camera.updateMatrixWorld();
    const manager = {
        camera, _shouldRender: true, clock: { getDelta: () => 1 / 60 },
        currentModel: { mesh: { skeleton: { bones: [head] } } },
        renderer: { render() {}, domElement: {
            getBoundingClientRect: () => ({ left: 0, top: 0, width: 640, height: 480 }),
        } },
    };
    const core = new window.MMDCore(manager);
    const gaze = manager.cursorFollow = new (vm.runInContext('MMDCursorFollow', ctx))(manager);
    gaze.init();
    t.after(() => core._stopIdleGovernor());
    const move = x => gaze._pointerMoveHandler({ type: 'pointermove', clientX: x, clientY: 240 });
    // The governor can renew its decay timer during a transition.
    const tick = ms => {
        for (let elapsed = 0; elapsed < ms; elapsed += 10) t.mock.timers.tick(10);
    };
    return { core, gaze, head, window, move, tick };
}

test('MMD settles at the work target even with a different pointer target and continuous mouse input', async t => {
    const { core, gaze, window, move, tick } = await scene(t);
    window.__nekoLifeSurface.mode = 'leisure';
    move(630);
    core._renderFrame(0);
    const yaw = gaze._targetYaw;
    assert.ok(yaw > 0);
    window.__nekoLifeSurface.mode = 'work';
    core._startIdleGovernor();
    tick(20);
    assert.equal(core._hasRenderActivity(), true);
    tick(3000);
    assert.ok(gaze._currentYaw < 0 && gaze._currentPitch > 0);
    assert.equal(core._hasRenderActivity(), false);
    assert.equal(core._idleTickFps, 30);
    for (const x of [15, 600, 15]) {
        move(x);
        assert.equal(core._hasRenderActivity(), false);
        tick(350);
        assert.equal(core._idleTickFps, 30);
    }
    assert.equal(gaze._targetYaw, yaw);
    window.__nekoLifeSurface.working = false;
    tick(40);
    assert.equal(core._hasRenderActivity(), true);
    tick(300);
    assert.equal(core._idleTickFps, 60);
    tick(2700);
    assert.equal(core._idleTickFps, 30);
    window.__nekoLifeSurface = null;
    tick(40);
    assert.ok(gaze._targetYaw < 0);
    assert.equal(core._hasRenderActivity(), true);
    tick(3000);
    assert.equal(core._hasRenderActivity(), false);
    move(630);
    assert.equal(core._hasRenderActivity(), true);
});

test('MMD with tracking off still animates into the desk pose and releases to neutral', async t => {
    const { core, gaze, window, head, tick } = await scene(t, false);
    core._renderFrame(0);
    assert.equal(core._hasRenderActivity(), true);
    core._startIdleGovernor();
    tick(3000);
    assert.equal(core._idleTickFps, 30);
    assert.ok(head.rotation.x > 0);
    // A skipped frame must not lose the restoration owed on release.
    core.manager.camera = null;
    tick(40);
    window.__nekoLifeSurface = null;
    tick(40);
    assert.ok(Math.abs(head.rotation.x) < 1e-8);
    assert.equal(core._hasRenderActivity(), false);
    assert.equal(gaze.enabled, false);
    assert.equal(window.mouseTrackingEnabled, false);
});
