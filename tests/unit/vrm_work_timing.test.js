const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const { pathToFileURL } = require('node:url');
const vm = require('node:vm');
const { createAvatarRuntimeHost } = require('../../static/avatar/avatar-runtime-host.js');

const threeUrl = pathToFileURL(path.join(__dirname, '../../static/libs/three.module.js')).href;

async function makeFrame() {
    const THREE = await import(threeUrl);
    const window = { THREE, addEventListener() {}, lanlan_config: { lanlan_name: 'A' },
        __nekoLifeSurface: { lanlan_name: 'A', mode: 'work', working: true } };
    window.AvatarRuntimeHost = createAvatarRuntimeHost({ window });
    const timers = [];
    const context = vm.createContext({ window, console, performance, requestAnimationFrame: () => 1,
        setTimeout: (callback, delay) => timers.push({ callback, delay }) });
    for (const file of ['vrm-manager.js', 'vrm-animation.js', 'vrm-cursor-follow.js']) {
        const source = fs.readFileSync(path.join(__dirname, '../../static/vrm', file), 'utf8');
        vm.runInContext(source, context, { filename: file });
    }
    const manager = Object.create(window.VRMManager.prototype);
    const mouth = {};
    const expressionManager = { setValue(key, value) { mouth[key] = value; }, update() {} };
    manager.currentModel = { vrm: { expressionManager, scene: new THREE.Group() } };
    manager.clock = { getDelta: () => 0.02 };
    manager._startIdleFpsGovernor = () => {};
    const animation = manager.animation = new window.VRMAnimation(manager);
    animation.isIdleAnimation = animation.vrmaIsPlaying = animation.lipSyncActive = true;
    animation.vrmaMixer = new THREE.AnimationMixer(manager.currentModel.vrm.scene);
    animation.currentAction = animation.vrmaMixer.clipAction(new THREE.AnimationClip('idle', 10, [])).play();
    animation.analyser = { frequencyBinCount: 10, getByteFrequencyData: data => data.fill(128) };
    manager.startAnimateLoop();
    return { frame: manager._renderFrame, animation, mouth, window, manager, timers };
}

test('legacy VRM gaze respects the mouse preference during and after work', async () => {
    const { manager, frame, window } = await makeFrame();
    const pointer = manager._lookAtTarget = {};
    const lookAt = manager.currentModel.vrm.lookAt = { target: pointer, update() {} };
    const workPose = window.AvatarRuntimeHost.getWorkPose;
    for (const enabled of [false, true]) {
        manager._mouseTrackingEnabled = enabled;
        lookAt.target = pointer;
        window.AvatarRuntimeHost.getWorkPose = workPose;
        frame();
        assert.equal(lookAt.target, null, 'work drops any prior mouse target');
        window.AvatarRuntimeHost.getWorkPose = () => null;
        frame();
        assert.equal(lookAt.target, enabled ? pointer : null, 'leaving work respects the saved preference');
    }
});

test('VRM work idle slows only the clip while formants keep the audio clock', async () => {
    const { frame, animation, window } = await makeFrame();
    const formants = [];
    animation._lipSyncAnalyzer = { update(delta) { formants.push(delta); return {}; } };
    frame();
    assert.equal(animation.currentAction.time, 0.01);
    animation.isIdleAnimation = false;
    frame();
    assert.equal(animation.currentAction.time, 0.03);
    animation.isIdleAnimation = true;
    window.__nekoLifeSurface = null;
    frame();
    assert.equal(animation.currentAction.time, 0.05);
    assert.deepEqual(formants, [0.02, 0.02, 0.02]);
});

test('VRM work idle preserves the volume fallback attack and release', async () => {
    const { frame, animation, mouth } = await makeFrame();
    frame();
    assert.equal(mouth.aa, 0.24);
    animation.analyser.getByteFrequencyData = data => data.fill(0);
    frame();
    assert.equal(mouth.aa, 0.24 * (1 - 0.24));
});

test('VRM one-argument updates preserve clip speed and the audio clock', async () => {
    const { animation, mouth } = await makeFrame();
    animation.playbackSpeed = 1.5;
    animation.update(0.02);
    assert.equal(animation.currentAction.time, 0.03);
    assert.equal(mouth.aa, 0.24);
});

async function checkFade(leaveMidFade) {
    const { frame, animation, manager, window, timers } = await makeFrame();
    const { THREE } = window;
    const vrm = manager.currentModel.vrm;
    const outgoing = animation.currentAction;
    const timeScale = leaveMidFade ? 0.8 : 1;
    const incoming = animation._createAndConfigureAction(
        new THREE.AnimationClip('next', 10, []), vrm.scene, { loop: true, timeScale });
    animation._playAction(incoming, { fadeDuration: 0.4 }, vrm);
    const start = incoming.time;
    for (let i = 0; i < 10; ++i) frame();
    const halfOut = outgoing.getEffectiveWeight(), halfIn = incoming.getEffectiveWeight();
    assert.ok(Math.abs(incoming.time - start - 0.1 * timeScale) < 1e-6);
    if (leaveMidFade) window.__nekoLifeSurface = null;
    for (let i = 0; i < 10; ++i) frame();
    assert.ok(Math.abs(incoming.time - start - (leaveMidFade ? 0.3 : 0.2) * timeScale) < 1e-6);
    assert.equal(outgoing.getEffectiveWeight(), 0);
    assert.equal(incoming.getEffectiveWeight(), 1);
    assert.ok(Math.abs(halfOut - 0.5) < 0.01 && Math.abs(halfIn - 0.5) < 0.01);
    assert.equal(timers[0].delay, 450);
    timers[0].callback();
    assert.equal(outgoing.isScheduled(), false);
    assert.equal(incoming.isRunning(), true);
}

test('a 400ms fade finishes before cleanup while working', () => checkFade(false));
test('a 400ms fade finishes before cleanup when leaving work mid-fade', () => checkFade(true));

async function makeEyes() {
    const runtime = await makeFrame();
    const { manager, window } = runtime;
    const { THREE } = window;
    // The browser import map points the bundled SDK's bare "three" imports at this same module.
    const source = fs.readFileSync(path.join(__dirname, '../../static/libs/three-vrm.module.min.js'), 'utf8')
        .replaceAll('from"three"', 'from' + JSON.stringify(threeUrl));
    const sdk = await import('data:text/javascript;base64,' + Buffer.from(source).toString('base64'));
    const vrm = manager.currentModel.vrm;
    const head = new THREE.Bone(), leftEye = new THREE.Bone(), normalized = new THREE.Bone();
    leftEye.rotation.y = 0.1;
    const rest = leftEye.quaternion.clone();
    head.add(leftEye);
    vrm.scene.add(head);
    vrm.scene.updateMatrixWorld(true);
    vrm.humanoid = {
        getRawBoneNode: name => ({ head, leftEye })[name],
        getNormalizedBoneNode: name => name === 'leftEye' ? normalized : null,
    };
    const range = new sdk.VRMLookAtRangeMap(90, 45);
    const applier = new sdk.VRMLookAtBoneApplier(vrm.humanoid, range, range, range, range);
    const lookAt = vrm.lookAt = new sdk.VRMLookAt(vrm.humanoid, applier);
    manager.camera = new THREE.PerspectiveCamera();
    manager.camera.position.z = 5;
    manager.camera.updateMatrixWorld();
    manager.renderer = { domElement: { getBoundingClientRect: () => ({ left: 0, top: 0, width: 640, height: 480 }) } };
    const cursor = manager._cursorFollow = new window.CursorFollowController();
    cursor.init(manager);
    manager.setMouseTrackingEnabled(false);
    return { ...runtime, lookAt, cursor, leftEye, rest };
}

test('disabled tracking releases the SDK eye pose once on drag and again on leaving work', async () => {
    const { frame, manager, window, lookAt, leftEye, rest } = await makeEyes();
    frame();
    assert.ok(leftEye.quaternion.angleTo(rest) > 0.01);
    manager.isDragging = true;
    frame();
    assert.equal(lookAt.target, null);
    assert.ok(leftEye.quaternion.angleTo(rest) < 1e-6);
    manager.isDragging = false;
    frame();
    assert.ok(leftEye.quaternion.angleTo(rest) > 0.01);
    window.__nekoLifeSurface = null;
    frame();
    assert.equal(lookAt.target, null);
    assert.ok(leftEye.quaternion.angleTo(rest) < 1e-6);
    lookAt.yaw = 12;
    frame();
    assert.equal(lookAt.yaw, 12, 'later animation gaze remains in charge');
    assert.ok(leftEye.quaternion.angleTo(rest) > 0.01);
});

test('leaving work with tracking enabled returns gaze to the pointer', async () => {
    const { frame, manager, window, lookAt, cursor } = await makeEyes();
    manager.setMouseTrackingEnabled(true);
    cursor._onPointerMove({ type: 'pointermove', clientX: 630, clientY: 240 });
    for (let i = 0; i < 30; ++i) frame();
    assert.ok(cursor.eyesTarget.position.x < 0);
    window.__nekoLifeSurface = null;
    for (let i = 0; i < 30; ++i) frame();
    assert.equal(lookAt.target, cursor.eyesTarget);
    assert.ok(cursor.eyesTarget.position.x > 0);
});

test('a manual motion that has already taken over the gaze keeps its own angles', async () => {
    const { frame, animation, lookAt } = await makeEyes();
    frame();
    animation.isIdleAnimation = false;
    lookAt.target = null;
    lookAt.yaw = 15;
    lookAt.pitch = -5;
    frame();
    assert.equal(lookAt.yaw, 15);
    assert.equal(lookAt.pitch, -5);
});
