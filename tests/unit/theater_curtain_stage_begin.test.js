const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const projectRoot = path.resolve(__dirname, '..', '..');
const stageSource = fs.readFileSync(path.join(projectRoot, 'static', 'theater', 'curtain', 'stage.js'), 'utf8');

// The pet window with a fake motion module whose begin() can be held open, so the order of
// begin / end / begin and late callbacks can be controlled.
function createStage({ goodbye = false, fx = null, curtain = null } = {}) {
    const calls = [];
    const listeners = {};
    const holds = [];
    const envCalls = [];
    const motion = {
        begin() { calls.push('begin'); return new Promise((resolve) => holds.push(resolve)); },
        end() { calls.push('end'); },
        reset() { calls.push('reset'); },
        shot(name) { calls.push('shot:' + name); },
        enter(o) { calls.push('enter:' + o.shot); },
        exit() { calls.push('exit'); },
        expression(emo) { calls.push('expr:' + emo); },
        state() { return {}; },
    };
    // Sent away ("goodbye"): the app's return button calls her back.
    const manager = { _goodbyeClicked: goodbye };
    const returnButton = { click() { calls.push('summon'); manager._goodbyeClicked = false; } };
    const window = {
        live2dManager: manager,
        document: { getElementById: (id) => (id === 'live2d-container' ? { style: {} } : (id === 'live2d-btn-return' ? returnButton : null)) },
        location: { pathname: '/' },
        addEventListener(type, fn) { (listeners[type] = listeners[type] || []).push(fn); },
        setInterval: () => 0,
        setTimeout: () => 0,
        DemoVNMotion: motion,
        DemoVNDirector: { inferEmotion: () => 'happy', sceneEnv: (sc) => { envCalls.push(sc.setting); return { setting: sc.setting, filter: 'none', particles: 'none' }; } },
        DemoVNStageFX: fx || { filter() {}, particles() {} },
        DemoVNActions: { match: () => [], play() {}, stop() {} },
    };
    if (curtain) window.nekoGalCurtain = curtain;
    window.window = window;
    vm.createContext(window);
    vm.runInContext(stageSource, window);
    return {
        calls,
        envCalls,
        stage: window.nekoGalStage,
        send(detail) { (listeners['neko:gal-stage'] || []).forEach((fn) => fn({ detail })); },
        release(i, value = true) { holds[i](value); },
    };
}
const flush = () => new Promise((resolve) => setImmediate(resolve));

test('a new opening keeps her off screen until the first line', async () => {
    const s = createStage();
    s.send({ kind: 'begin' });
    await flush();
    s.release(0);
    await flush();
    assert.equal(s.stage.state().visible, false);
    assert.ok(!s.calls.some((c) => c.startsWith('enter')));
    s.send({ kind: 'line', type: 'dialogue', text: 'hello' });
    await flush();
    assert.equal(s.stage.state().visible, true);
});

test('a resumed show brings her in right after begin', async () => {
    const s = createStage();
    s.send({ kind: 'begin', resumed: true });
    await flush();
    s.release(0);
    await flush();
    assert.equal(s.stage.state().visible, true);
    assert.deepEqual(s.calls, ['begin', 'shot:W', 'enter:FS']);
});

test('a stale begin does not end the motion session of the next show', async () => {
    const s = createStage();
    s.send({ kind: 'begin' });        // show A, motion begin still pending
    await flush();
    s.send({ kind: 'end' });          // A ends
    s.send({ kind: 'begin' });        // show B starts
    await flush();
    s.release(1);                     // B's begin finishes first
    await flush();
    s.release(0);                     // then A's late answer
    await flush();
    assert.equal(s.stage.state().began, true);
    // Only A's own end() (before B began) ended the motion session.
    assert.equal(s.calls.filter((c) => c === 'end').length, 1);
});

test('lines and scenes queued for an ended show are not applied to the next one', async () => {
    const s = createStage();
    s.send({ kind: 'begin' });
    await flush();
    s.send({ kind: 'line', type: 'dialogue', text: 'from A' });   // waits for A's begin
    s.send({ kind: 'scene', scene: { setting: 'A room' } });
    s.send({ kind: 'end' });
    s.send({ kind: 'begin' });
    await flush();
    s.release(1);
    s.release(0);
    await flush();
    assert.equal(s.stage.state().visible, false, 'A\'s line did not bring her in during B');
    assert.equal(s.stage.state().env, null, 'A\'s scene did not set B\'s environment');
});

test('she is called back only for a show the player launched just now', async () => {
    const launched = createStage({ goodbye: true });
    launched.send({ kind: 'begin', userLaunch: true });
    await flush();
    assert.deepEqual(launched.calls, ['summon', 'begin']);
    // Restored after a reload (or any start without a launch click): the button is not pressed.
    const restored = createStage({ goodbye: true });
    restored.send({ kind: 'begin', resumed: true });
    await flush();
    assert.deepEqual(restored.calls, ['begin']);
});

test('a non-Live2D avatar is not staged; the next Live2D show is', async () => {
    const s = createStage({ goodbye: true });
    s.send({ kind: 'begin', live2d: false, userLaunch: true });
    s.send({ kind: 'scene', scene: { setting: 'room' } });
    s.send({ kind: 'line', type: 'dialogue', text: 'hello' });
    s.send({ kind: 'cg', full: true });
    await flush();
    assert.deepEqual(s.calls, [], 'no summon, no motion session, no entrance');
    assert.equal(s.stage.state().off, true);
    s.send({ kind: 'end' });
    s.send({ kind: 'begin', live2d: true });
    await flush();
    assert.deepEqual(s.calls, ['begin']);
    assert.equal(s.stage.state().off, false);
});

test('on a cold load the first scene waits for the effect presets, then applies them', async () => {
    let ready = null;
    const applied = [];
    const fx = {
        ready: new Promise((resolve) => { ready = resolve; }),
        filter(id) { applied.push('filter:' + id); },
        particles(id) { applied.push('particles:' + id); },
    };
    const s = createStage({ fx });
    s.send({ kind: 'begin' });
    s.send({ kind: 'scene', scene: { setting: 'classroom' } });
    await flush();
    s.release(0);
    await flush();
    assert.deepEqual(applied, [], 'nothing is applied before the presets exist');
    ready(true);
    await flush();
    assert.deepEqual(applied, ['filter:none', 'particles:none']);
});

test('presets that arrive after the show ended are not applied to it', async () => {
    let ready = null;
    const applied = [];
    const fx = {
        ready: new Promise((resolve) => { ready = resolve; }),
        filter(id) { applied.push('filter:' + id); },
        particles(id) { applied.push('particles:' + id); },
    };
    const s = createStage({ fx });
    s.send({ kind: 'begin' });
    s.send({ kind: 'scene', scene: { setting: 'classroom' } });
    await flush();
    s.release(0);
    await flush();
    s.send({ kind: 'end' });
    applied.length = 0;   // end() clears the effects itself
    ready(true);
    await flush();
    assert.deepEqual(applied, [], 'the ended show\'s scene is dropped');
});

test('a begin whose model never became ready lets the next event try again', async () => {
    const s = createStage();
    s.send({ kind: 'begin' });
    s.send({ kind: 'line', type: 'dialogue', text: 'hello' });
    await flush();
    s.release(0, false);   // the model was not ready in time
    await flush();
    assert.ok(!s.calls.some((c) => c.startsWith('enter')), 'no line runs against a stage that was never set up');
    assert.equal(s.stage.state().began, false);
    s.send({ kind: 'line', type: 'dialogue', text: 'again' });
    await flush();
    assert.equal(s.calls.filter((c) => c === 'begin').length, 2, 'the next event retries');
    s.release(1, true);
    await flush();
    await flush();
    assert.equal(s.stage.state().visible, true);
});

test('a failed begin gives back what vn-motion took, and the retry applies the latest scene', async () => {
    const applied = [];
    const fx = { ready: Promise.resolve(true), filter(id) { applied.push('filter:' + id); }, particles(id) { applied.push('particles:' + id); } };
    const s = createStage({ fx });
    s.send({ kind: 'begin' });
    s.send({ kind: 'scene', scene: { setting: 'classroom' } });
    await flush();
    s.release(0, false);
    await flush();
    assert.ok(s.calls.includes('reset'), 'mouse tracking and pose go back to the app');
    assert.deepEqual(applied, [], 'the scene of the failed try was dropped');
    s.send({ kind: 'line', type: 'dialogue', text: 'hello' });
    await flush();
    s.release(1, true);
    for (let i = 0; i < 4; i += 1) await flush();
    assert.deepEqual(applied, ['filter:none', 'particles:none'], 'the latest scene is applied after the retry');
});

test("a show that ends after a failed begin leaves no scene to the next show", async () => {
    const applied = [];
    const fx = { ready: Promise.resolve(true), filter(id) { applied.push('filter:' + id); }, particles() {} };
    const s = createStage({ fx });
    s.send({ kind: 'begin' });
    s.send({ kind: 'scene', scene: { setting: 'old show' } });
    await flush();
    s.release(0, false);
    await flush();
    s.send({ kind: 'end' });
    applied.length = 0;
    s.send({ kind: 'begin' });   // the next show, no scene yet
    await flush();
    s.release(1, true);
    for (let i = 0; i < 4; i += 1) await flush();
    assert.deepEqual(applied, [], "the old show's scene is not replayed");
});

test('a retry started by a new scene applies that scene once', async () => {
    const applied = [];
    const fx = { ready: Promise.resolve(true), filter(id) { applied.push('filter:' + id); }, particles() {} };
    const s = createStage({ fx });
    s.send({ kind: 'begin' });
    await flush();
    s.release(0, false);
    await flush();
    s.send({ kind: 'scene', scene: { setting: 'park' } });   // starts the retry
    await flush();
    s.release(1, true);
    for (let i = 0; i < 4; i += 1) await flush();
    assert.deepEqual(s.envCalls, ['park'], 'the scene is worked out once, not by both the replay and its own callback');
    assert.equal(applied.length, 1, JSON.stringify(applied));
});

test('loaded late (a retry after it failed to download), it catches up with the running show', async () => {
    // The curtain is up and already sent begin (a launch from the selector) and the opening scene.
    const replay = [{ kind: 'begin', live2d: true, userLaunch: true }, { kind: 'scene', scene: { setting: 'classroom' } }];
    const late = createStage({ goodbye: true, curtain: { stageReplay: () => replay } });
    await flush();
    assert.deepEqual(late.calls, ['summon', 'begin'], 'she is called back for the launch');
    late.release(0);
    await flush();
    assert.deepEqual(late.envCalls, ['classroom'], 'the opening scene is staged');
    // A normal load runs before curtain.js: nothing to replay.
    const first = createStage({ goodbye: true });
    await flush();
    assert.deepEqual(first.calls, []);
});

test('replayed after a line already brought her in, she enters right after begin', async () => {
    const replay = [{ kind: 'begin', live2d: true, onStage: true }, { kind: 'scene', scene: { setting: 'classroom' } }];
    const late = createStage({ curtain: { stageReplay: () => replay } });
    await flush();
    late.release(0);
    await flush();
    assert.ok(late.calls.some((c) => c.startsWith('enter')), 'she is on stage again: ' + late.calls.join(','));
    // Nothing had brought her in yet (narration only): she waits for the first line as usual.
    const early = createStage({ curtain: { stageReplay: () => [{ kind: 'begin', live2d: true }] } });
    await flush();
    early.release(0);
    await flush();
    assert.ok(!early.calls.some((c) => c.startsWith('enter')), early.calls.join(','));
});
