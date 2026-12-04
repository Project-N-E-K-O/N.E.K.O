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

function load({ foreign = false, model = 'A', bindingsFor = {} } = {}) {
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
            if (url.indexOf('library.json') >= 0) return Promise.resolve({ ok: true, json: async () => JSON.parse(libText) });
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

test("a fallback chosen for its binding plays that binding on a non-Yui model", async () => {
    const h = await load({ foreign: true, model: 'A', bindingsFor: { A: { 'gest.wave.right': { gesture: 'heart' } } } });
    await h.api.RELOAD();
    const rep = await h.api.play('gest.beckon', { now: true });
    assert.equal(rep.chain[rep.chain.length - 1], 'gest.wave.right', JSON.stringify(rep.chain));
    assert.equal(rep.usedBinding, 'gesture:heart');
    assert.ok(h.calls.includes('gesture:heart'));
});

test('an exit still takes her off stage when its wave falls back on a non-Yui model', async () => {
    const h = await load({ foreign: true });
    const rep = await h.api.play('stage.leave', { now: true });
    assert.equal(rep.fellBack, true);
    assert.ok(h.calls.includes('exit'), JSON.stringify(h.calls));
});

test("the requested action's binding is not followed by the fallback's", async () => {
    const h = await load({ foreign: true, model: 'A', bindingsFor: { A: {
        'gest.beckon': { gesture: 'beckon_bound' }, 'gest.wave.right': { gesture: 'heart' } } } });
    await h.api.RELOAD();
    const rep = await h.api.play('gest.beckon', { now: true });
    assert.equal(rep.usedBinding, 'gesture:beckon_bound');
    assert.ok(!h.calls.includes('gesture:heart'), JSON.stringify(h.calls));
});
