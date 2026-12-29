'use strict';

const { test } = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const { read } = require('../unit/fixtures/live2d_runtime_fixture.cjs');
const { createFaceFixture } = require('../unit/fixtures/live2d_face_fixture.cjs');
const { createAvatarRuntimeHost } = require('../../static/avatar/avatar-runtime-host.js');

function work(win = {}) {
    win.lanlan_config = { lanlan_name: 'A' };
    win.__nekoLifeSurface = { lanlan_name: 'A', mode: 'work', working: true, work: null };
    win.AvatarRuntimeHost = createAvatarRuntimeHost({ window: win });
    return win;
}

test('the work pose belongs to one window and yields to manual actions and games', () => {
    let playing = false;
    const a = work({ document: { body: { classList: { contains: k => k === 'neko-game-active' && playing } } } });
    const b = work();
    const pose = a.AvatarRuntimeHost.getWorkPose;
    const active = pose();
    assert.ok(active.y < 0 && active.x !== 0);
    assert.equal(pose({ hasActiveActionMotion: () => true }), null);
    assert.equal(pose({ isAvatarPerformanceCapabilityLocked: () => true }), null);
    assert.equal(pose({ animation: { vrmaIsPlaying: true, isIdleAnimation: false } }), null);
    assert.equal(pose({ _currentAnimationMode: 'dance' }), null);
    assert.equal(pose({ interaction: { isDragging: true } }), null);
    playing = true;
    assert.equal(pose(), null);
    playing = false;
    a.__nekoLifeSurface.working = false;
    assert.ok(pose().y > active.y && pose().idleSpeed < 1);
    a.__nekoLifeSurface.mode = 'game';
    assert.equal(pose(), null);
    a.__nekoLifeSurface.mode = 'work';
    a.lanlan_config.lanlan_name = 'B';
    assert.equal(pose(), null);
    assert.equal(b.AvatarRuntimeHost.getWorkPose(), active);
    b.__nekoLifeSurface = null;
    assert.equal(b.AvatarRuntimeHost.getWorkPose(), null);
});

test('Cubism draws the desk gaze over pointer focus and NekoFace without saving it', async t => {
    const f = await createFaceFixture();
    t.after(() => f.release());
    const win = work(f.ctx);
    const rendered = [];
    f.m.setTemporaryPoseOverride('inspect', () => rendered.push([f.value('ParamEyeBallY'), f.value('ParamAngleY')]));
    for (const y of [-1, 1]) {
        f.core.saveParameters();
        f.core.setParameterValueById('ParamEyeBallY', y);
        f.core.setParameterValueById('ParamAngleY', y * 20);
        f.core.update();
        const [eye, head] = rendered.at(-1);
        assert.ok(eye < -0.3 && head < -4);
        f.core.loadParameters();
        assert.ok(f.value('ParamEyeBallY') > -0.3);
    }
    f.m._mouseTrackingEnabled = false;
    win.__nekoLifeSurface = null;
    f.core.setParameterValueById('ParamEyeBallY', 0.5);
    f.core.update();
    assert.equal(rendered.at(-1)[0], 0.5);
    assert.equal(f.m.isMouseTrackingEnabled(), false);
});

test('startup Idle at NORMAL priority allows work gaze while explicitly playing the same clip takes precedence', async t => {
    const f = await createFaceFixture();
    t.after(() => f.release());
    f.ctx.NekoFaceBridge.detach();
    const host = work(f.ctx).AvatarRuntimeHost;
    f.m.emotionMapping.motions = { Idle: ['Tap.motion3.json'] };
    await f.m.setEmotion('Idle', { startupIdle: true });
    assert.equal(f.native.state.currentGroup, 'Tap');
    assert.equal(f.native.state.currentPriority, 2);
    assert.equal(f.m.hasActiveActionMotion(), true, 'other motion callers still see an occupied slot');
    assert.ok(host.getWorkPose(f.m));
    f.native.stopAllMotions();
    // The SDK can retain a NORMAL reservation while the native IDLE loop
    // continues. A reservation alone has no rendered motion to protect.
    f.native.state.setCurrent('Idle', 3, 1);
    f.native.state.setReserved('Idle', 1, 2);
    assert.equal(f.m.hasActiveActionMotion(), true);
    assert.ok(host.getWorkPose(f.m));
    f.native.stopAllMotions();
    assert.equal(await f.m.playActionMotion('Tap', 0), true);
    assert.equal(host.getWorkPose(f.m), null);
});

test('VRM and MMD can look down before a first pointer move and release without an input event', async () => {
    const THREE = await import('data:text/javascript;base64,' + Buffer.from(read('static/libs/three.core.js')).toString('base64'));
    const win = work({ THREE, mouseTrackingEnabled: false, addEventListener() {} });
    const ctx = vm.createContext({ window: win, performance, console });
    vm.runInContext(read('static/vrm/vrm-cursor-follow.js'), ctx);
    vm.runInContext(read('static/mmd/mmd-cursor-follow.js'), ctx);
    const camera = new THREE.PerspectiveCamera();
    camera.position.set(0, 1.4, 5);
    const head = new THREE.Bone();
    head.name = '頭';
    const vrm = new win.CursorFollowController();
    vrm.init({ camera });
    vrm.setEnabled(false);
    const mmd = new (vm.runInContext('MMDCursorFollow', ctx))({
        camera, currentModel: { mesh: { skeleton: { bones: [head] } } }
    });
    mmd.init();
    const tick = () => {
        const pose = win.AvatarRuntimeHost.getWorkPose();
        vrm.updateTarget(0.1, pose);
        mmd.update(0.1, pose);
    };
    for (let i = 0; i < 60; ++i) tick();
    assert.ok(vrm.eyesTarget.position.y < 1.4);
    assert.ok(head.rotation.x > 0 && head.rotation.x < 0.15);
    assert.equal(win.mouseTrackingEnabled, false);
    win.__nekoLifeSurface = null;
    tick();
    assert.equal(vrm.isEnabled(), false);
    assert.equal(mmd.enabled, false);
    assert.equal(vrm.eyesTarget.position.y, 1.4);
    assert.ok(head.quaternion.equals(new THREE.Quaternion()));
    vrm.setEnabled(true);
    mmd.setEnabled(true);
    const rect = () => ({ left: 0, top: 0, width: 640, height: 480 });
    mmd.manager.renderer = vrm.manager.renderer = { domElement: { getBoundingClientRect: rect } };
    win.__nekoLifeSurface = { lanlan_name: 'A', mode: 'work', working: true };
    const point = x => {
        const e = { type: 'pointermove', clientX: x, clientY: 100 };
        vrm._onPointerMove(e);
        mmd._pointerMoveHandler(e);
        for (let i = 0; i < 60; ++i) tick();
    };
    point(1);
    const eyeX = vrm.eyesTarget.position.x;
    const yaw = head.rotation.y;
    point(639);
    assert.ok(Math.abs(vrm.eyesTarget.position.x - eyeX) < 1e-6);
    assert.ok(Math.abs(head.rotation.y - yaw) < 1e-6);
    win.__nekoLifeSurface = null;
    point(639);
    assert.ok(vrm.eyesTarget.position.x > 0 && head.rotation.y > 0);
    assert.equal(vrm.isEnabled(), true);
    assert.equal(mmd.enabled, true);
});

test('layered PNG uses screen-space Y and keeps the original pointer for release', () => {
    const win = work();
    vm.runInNewContext(read('static/pngtuber-core.js'), { window: win });
    const model = Object.create(win.PNGTuberManager.prototype);
    const pointer = { x: 0.8, y: -0.8 };
    model.updateLayeredPointer = () => pointer;
    const frame = () => model.layeredPointerForLayer({}, {}, {}, 100);
    assert.ok(frame().y > 0);
    model.layeredTransientSlots = [{ kind: 'click' }];
    assert.equal(frame(), pointer);
    model.layeredTransientSlots = [];
    win.__nekoLifeSurface = null;
    assert.equal(frame(), pointer);
});
