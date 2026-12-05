// vn-actions against the current model: a side peek starts once, a gesture-only action uses
// its fallback on a non-Yui model, and bindings loaded for one model are not used for another.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const dir = path.join(__dirname, '..', '..', 'static', 'theater', 'curtain', 'vn');
const source = fs.readFileSync(path.join(dir, 'vn-actions.js'), 'utf8');
const libText = fs.readFileSync(path.join(dir, 'actions', 'library.json'), 'utf8');

function load({ foreign = false, model = 'A', bindingsFor = {}, extraActions = [] } = {}) {
    const calls = [];
    const manager = { modelName: model };
    const window = {
        addEventListener() {}, dispatchEvent() {},
        live2dManager: manager,
        DemoVNExprAdapt: { active: () => foreign },
        DemoVNMotion: {
            peek(o) { calls.push('peek:' + o.dir); },
            unpeek() { calls.push('unpeek'); },
            gesture(n) { calls.push('gesture:' + n); },
            expression(n) { calls.push('expr:' + n); },
            shot() {}, tilt() {}, blink() {},
            exit() { calls.push('exit'); },
        },
    };
    const ctx = vm.createContext({
        window,
        document: { currentScript: { src: 'http://127.0.0.1/static/theater/curtain/vn/vn-actions.js?v=1' } },
        setTimeout, clearTimeout, setInterval, clearInterval, CustomEvent: function CustomEvent() {}, unescape, encodeURIComponent,
        fetch(url) {
            if (url.indexOf('library.json') >= 0) {
                const lib = JSON.parse(libText);
                lib.actions = lib.actions.concat(extraActions);
                return Promise.resolve({ ok: true, json: async () => lib });
            }
            const m = /bindings\/([^.?]+)\.json/.exec(url);
            const b = m && bindingsFor[decodeURIComponent(m[1])];
            return Promise.resolve(b ? { ok: true, json: async () => ({ bindings: b }) } : { ok: false, json: async () => null });
        },
    });
    vm.runInContext(source, ctx);
    return new Promise((resolve) => setTimeout(() => resolve({ api: window.DemoVNActions, calls, manager }), 20));
}
const wait = (ms) => new Promise((r) => setTimeout(r, ms));

test('a side peek starts once and stays on its side', async () => {
    const { api, calls } = await load();
    await api.play('stage.peek_side', { now: true });
    await wait(800);
    assert.deepEqual(calls.filter((c) => c.startsWith('peek')), ['peek:left']);
});

test('a gesture-only action falls back on a non-Yui model, and plays its gesture on Yui', async () => {
    const other = await load({ foreign: true });
    assert.equal(other.api.coverage('gest.wave.right').ratio, 0);
    const rep = await other.api.play('gest.wave.right', { now: true });
    assert.equal(rep.fellBack, true);
    const yui = await load({ foreign: false });
    assert.equal(yui.api.coverage('gest.wave.right').ratio, 1);
    const rep2 = await yui.api.play('gest.wave.right', { now: true });
    assert.equal(rep2.fellBack, false);
    await wait(50);
    assert.ok(yui.calls.includes('gesture:wave_r'));
});

test("bindings loaded for one model are not used after switching to another", async () => {
    const h = await load({ model: 'A', bindingsFor: { A: { 'gest.wave.right': { gesture: 'heart' } } } });
    const key = h.api.modelKey();
    assert.ok(key, 'model key resolves');
    await h.api.RELOAD();
    const repA = await h.api.play('gest.wave.right', { now: true });
    assert.equal(repA.usedBinding, 'gesture:heart', "model A uses its binding");
    h.manager.modelName = 'B';         // switched; B's bindings have not arrived
    await wait(10);
    const repB = await h.api.play('gest.wave.right', { now: true });
    assert.equal(repB.usedBinding, null, "B never plays A's binding");
});

test('on a non-Yui model the fallback chain skips a gesture-only candidate it cannot play', async () => {
    const other = await load({ foreign: true });
    const rep = await other.api.play('gest.beckon', { now: true });
    assert.equal(rep.fellBack, true);
    assert.notEqual(rep.chain[rep.chain.length - 1], 'gest.wave.right', JSON.stringify(rep.chain));
    const yui = await load({ foreign: false });
    const rep2 = await yui.api.play('gest.beckon', { now: true });
    // On Yui the wave is playable, so it stays the first choice when the pose cannot be covered.
    assert.ok(!rep2.fellBack || rep2.chain[rep2.chain.length - 1] === 'gest.wave.right', JSON.stringify(rep2.chain));
});

test("on a non-Yui model a gesture binding shows nothing: the chain goes on; an expression binding counts", async () => {
    // vn-motion writes no Yui gesture switch on another model, so gesture:heart would be invisible.
    const g = await load({ foreign: true, model: 'A', bindingsFor: { A: { 'gest.wave.right': { gesture: 'heart' } } } });
    await g.api.RELOAD();
    const rep = await g.api.play('gest.beckon', { now: true });
    assert.notEqual(rep.chain[rep.chain.length - 1], 'gest.wave.right', JSON.stringify(rep.chain));
    assert.ok(!g.calls.includes('gesture:heart'), JSON.stringify(g.calls));
    // An exp3 binding that maps to an expression (by -> laugh) is visible on any model.
    const e = await load({ foreign: true, model: 'A', bindingsFor: { A: { 'gest.wave.right': { exp3: 'expressions/by.exp3.json' } } } });
    await e.api.RELOAD();
    const rep2 = await e.api.play('gest.beckon', { now: true });
    assert.equal(rep2.chain[rep2.chain.length - 1], 'gest.wave.right', JSON.stringify(rep2.chain));
    assert.ok(e.calls.includes('expr:laugh'), JSON.stringify(e.calls));
    // Yui: the gesture binding plays as before.
    const y = await load({ foreign: false, model: 'A', bindingsFor: { A: { 'gest.beckon': { gesture: 'heart' } } } });
    await y.api.RELOAD();
    await y.api.play('gest.beckon', { now: true });
    assert.ok(y.calls.includes('gesture:heart'));
});

test('an exit still takes her off stage when its wave falls back on a non-Yui model', async () => {
    const h = await load({ foreign: true });
    const rep = await h.api.play('stage.leave', { now: true });
    assert.equal(rep.fellBack, true);
    assert.ok(h.calls.includes('exit'), JSON.stringify(h.calls));
});

test("the requested action's binding is not followed by the fallback's (when it is visible)", async () => {
    // Yui: the requested action's gesture binding is visible; the fallback's is not stacked on it.
    const y = await load({ foreign: false, model: 'A', bindingsFor: { A: {
        'gest.beckon': { gesture: 'beckon_bound' }, 'gest.wave.right': { exp3: 'expressions/by.exp3.json' } } } });
    await y.api.RELOAD();
    const rep = await y.api.play('gest.beckon', { now: true });
    assert.equal(rep.usedBinding, 'gesture:beckon_bound');
    assert.ok(!y.calls.includes('expr:laugh'), JSON.stringify(y.calls));
});

test('an invisible binding on a non-Yui model does not block the fallback\'s visible one', async () => {
    const h = await load({ foreign: true, model: 'A', bindingsFor: { A: {
        'gest.beckon': { gesture: 'heart' }, 'gest.wave.right': { exp3: 'expressions/by.exp3.json' } } } });
    await h.api.RELOAD();
    const rep = await h.api.play('gest.beckon', { now: true });
    assert.equal(rep.invokedBinding, 'exp3→expression:laugh');
    assert.equal(rep.chain[rep.chain.length - 1], 'gest.wave.right', JSON.stringify(rep.chain));
    assert.equal(rep.usedBinding, 'exp3→expression:laugh', 'the visible binding is the one recorded as used');
    assert.ok(h.calls.includes('expr:laugh'), JSON.stringify(h.calls));
});

test('an exit kept from the requested action counts in the busy time', async () => {
    const h = await load({ foreign: true });
    const rep = await h.api.play('stage.leave', { now: true });
    assert.equal(rep.fellBack, true);
    // exit (1050 ms) + the fallback expression: the next action queues behind both.
    assert.ok(rep.busyMs >= 1050 + 600, String(rep.busyMs));
    assert.ok(h.api.remaining() >= 1500);
    const next = h.api.play('stage.peek_side');   // not now: it must wait
    await wait(300);
    assert.ok(!h.calls.includes('peek:left'), 'the exit is not cut short');
    assert.equal(h.api.queued().length, 1);
    void next;
});

test('a compose step of an action with a stage move waits for the stage move once', async () => {
    const action = { id: 'test.shot_then_smile', name: 't', category: 'stage', tags: [], duration_ms: 600, hold: 'none',
        pose: { channels: {} }, compose: [{ use: 'expression', name: 'happy', at_ms: 200 }], stage: { shot: 'MS' }, fallback: [] };
    const h = await load({ extraActions: [action] });
    const t0 = Date.now();
    const rep = await h.api.play('test.shot_then_smile', { now: true });
    // shot (450 ms) + at_ms (200 ms) = 650 ms, well inside the busy time; not 2 x 450 + 200.
    while (!h.calls.includes('expr:happy') && Date.now() - t0 < 1500) await wait(20);
    const at = Date.now() - t0;
    assert.ok(h.calls.includes('expr:happy'));
    assert.ok(at < 850, 'ran at ' + at + ' ms');
    assert.ok(rep.busyMs >= 650, String(rep.busyMs));
});
