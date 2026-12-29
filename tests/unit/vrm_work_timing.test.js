const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

function makeFrame() {
    const window = { THREE: {}, addEventListener() {}, AvatarRuntimeHost: { getWorkPose: () => ({ idleSpeed: 0.5 }) } };
    const context = vm.createContext({ window, console, requestAnimationFrame: () => 1 });
    for (const file of ['vrm-manager.js', 'vrm-animation.js']) {
        const source = fs.readFileSync(path.join(__dirname, '../../static/vrm', file), 'utf8');
        vm.runInContext(source, context, { filename: file });
    }
    const manager = Object.create(window.VRMManager.prototype);
    const mixer = [], mouth = {};
    const expressionManager = { setValue(key, value) { mouth[key] = value; }, update() {} };
    manager.currentModel = { vrm: { expressionManager } };
    manager.clock = { getDelta: () => 0.02 };
    manager._startIdleFpsGovernor = () => {};
    const animation = manager.animation = new window.VRMAnimation(manager);
    animation.isIdleAnimation = animation.vrmaIsPlaying = animation.lipSyncActive = true;
    animation.vrmaMixer = { update: delta => mixer.push(delta) };
    animation.analyser = { frequencyBinCount: 10, getByteFrequencyData: data => data.fill(128) };
    manager.startAnimateLoop();
    return { frame: manager._renderFrame, animation, mixer, mouth, window, manager };
}

test('legacy VRM gaze respects the mouse preference during and after work', () => {
    const { manager, frame, window } = makeFrame();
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

test('VRM work idle slows the mixer while formants keep the audio clock', () => {
    const { frame, animation, mixer, window } = makeFrame();
    const formants = [];
    animation._lipSyncAnalyzer = { update(delta) { formants.push(delta); return {}; } };
    frame();
    animation.isIdleAnimation = false;
    frame();
    animation.isIdleAnimation = true;
    window.AvatarRuntimeHost.getWorkPose = () => null;
    frame();
    assert.deepEqual(mixer, [0.01, 0.02, 0.02]);
    assert.deepEqual(formants, [0.02, 0.02, 0.02]);
});

test('VRM work idle preserves the volume fallback attack and release', () => {
    const { frame, animation, mouth } = makeFrame();
    frame();
    assert.equal(mouth.aa, 0.24);
    animation.analyser.getByteFrequencyData = data => data.fill(0);
    frame();
    assert.equal(mouth.aa, 0.24 * (1 - 0.24));
});

test('VRM one-argument updates apply the clip time scale only to the mixer', () => {
    const { animation, mixer, mouth } = makeFrame();
    animation.playbackSpeed = 1.5;
    animation.update(0.02);
    assert.deepEqual(mixer, [0.03]);
    assert.equal(mouth.aa, 0.24);
});
