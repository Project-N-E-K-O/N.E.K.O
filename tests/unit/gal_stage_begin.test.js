const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const projectRoot = path.resolve(__dirname, '..', '..');
const stageSource = fs.readFileSync(path.join(projectRoot, 'static', 'gal', 'gal-stage.js'), 'utf8');

// The pet window with a fake motion module whose begin() can be held open, so the order of
// begin / end / begin and late callbacks can be controlled.
function createStage() {
    const calls = [];
    const listeners = {};
    const holds = [];
    const motion = {
        begin() { calls.push('begin'); return new Promise((resolve) => holds.push(resolve)); },
        end() { calls.push('end'); },
        shot(name) { calls.push('shot:' + name); },
        enter(o) { calls.push('enter:' + o.shot); },
        exit() { calls.push('exit'); },
        expression(emo) { calls.push('expr:' + emo); },
        state() { return {}; },
    };
    const window = {
        document: { getElementById: (id) => (id === 'live2d-container' ? { style: {} } : null) },
        location: { pathname: '/' },
        addEventListener(type, fn) { (listeners[type] = listeners[type] || []).push(fn); },
        setInterval: () => 0,
        setTimeout: () => 0,
        DemoVNMotion: motion,
        DemoVNDirector: { inferEmotion: () => 'happy', sceneEnv: (sc) => ({ setting: sc.setting, filter: 'none', particles: 'none' }) },
        DemoVNStageFX: { filter() {}, particles() {} },
        DemoVNActions: { match: () => [], play() {}, stop() {} },
    };
    window.window = window;
    vm.createContext(window);
    vm.runInContext(stageSource, window);
    return {
        calls,
        stage: window.nekoGalStage,
        send(detail) { (listeners['neko:gal-stage'] || []).forEach((fn) => fn({ detail })); },
        release(i) { holds[i](true); },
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
