// Non-Yui models: the face rig writes semantic channels through NekoParamAdapter. vn-motion's pose
// override hands the rig a per-frame wrapper around the core model; channel lookups must still
// resolve on the real core (display names, EyeBlink group, ranges) while writes go through the wrapper.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const projectRoot = path.resolve(__dirname, '..', '..');
const read = (rel) => fs.readFileSync(path.join(projectRoot, rel), 'utf8');
const adapterSource = read('static/theater/curtain/vn/param-adapter.js');
const motionSource = read('static/theater/curtain/vn/vn-motion.js');

// A non-standard model: blush / mouth form only reachable by display name, eyes only via the EyeBlink group.
const PARAMS = [
    { id: 'Param56', name: '脸红', lo: 0, hi: 1, def: 0, v: 0.4 },
    { id: 'Param57', name: '嘴变形', lo: -1, hi: 1, def: 0, v: 0.9 },
    { id: 'ParamCustomL', name: 'Eye L', lo: 0, hi: 1, def: 1, v: 0.3 },
    { id: 'ParamCustomR', name: 'Eye R', lo: 0, hi: 1, def: 1, v: 0.3 },
];

function fakeCore() {
    const ids = PARAMS.map((p) => p.id);
    const values = Object.fromEntries(PARAMS.map((p) => [p.id, p.v]));
    const writes = [];
    let virtual = ids.length;
    const virtualIds = {};
    return {
        values,
        writes,
        _parameterIds: ids.slice(),
        getParameterCount: () => ids.length,
        // Like Cubism Web: an unknown ID gets a virtual index past the real parameters
        getParameterIndex(id) {
            const i = ids.indexOf(id);
            if (i >= 0) return i;
            if (!(id in virtualIds)) virtualIds[id] = virtual++;
            return virtualIds[id];
        },
        getParameterMinimumValue: (i) => (PARAMS[i] ? PARAMS[i].lo : 0),
        getParameterMaximumValue: (i) => (PARAMS[i] ? PARAMS[i].hi : 1),
        getParameterDefaultValue: (i) => (PARAMS[i] ? PARAMS[i].def : 0),
        getParameterValueById: (id) => (id in values ? values[id] : 0),
        setParameterValueById(id, v) { writes.push(id); if (id in values) values[id] = v; },
    };
}

function createHarness({ bounds = { x: 0, y: 0, width: 400, height: 1000 } } = {}) {
    let clock = 1000;
    const rafs = [];
    let override = null;
    const core = fakeCore();
    const mouse = [];
    const manager = {
        currentModel: { internalModel: { coreModel: core }, getBounds: () => bounds },
        pixi_app: { stage: { alpha: 1, visible: true, rotation: 0, pivot: { set() {} }, position: { set() {} }, scale: { set() {} } } },
        isMouseTrackingEnabled: () => true,
        setMouseTrackingEnabled(on) { mouse.push(on); },
        setTemporaryPoseOverride(source, fn) { override = fn; },
        clearTemporaryPoseOverride() { override = null; },
    };
    const window = {
        innerWidth: 1280,
        innerHeight: 720,
        performance: { now: () => clock },
        live2dManager: manager,
        // An active expression adapter marks the model as non-Yui (foreign)
        DemoVNExprAdapt: { active: () => true, fxFor: () => [], write() {} },
        addEventListener() {},
        dispatchEvent() {},
        requestAnimationFrame(fn) { rafs.push(fn); return rafs.length; },
        console,
    };
    window.window = window;
    window.self = window;
    const context = vm.createContext(window);
    Object.assign(context, { setTimeout, clearTimeout, setInterval, clearInterval, Promise, Event: class { constructor(t) { this.type = t; } } });
    vm.runInContext(adapterSource, context);
    vm.runInContext(motionSource, context);
    return {
        window: context,
        core,
        mouse,
        advance(ms) {
            clock += ms;
            const batch = rafs.splice(0);
            batch.forEach((fn) => fn());
        },
        frame() { assert.ok(override, 'pose override installed'); override(core); },
    };
}

test('foreign rig writes reach real parameters resolved by display name / EyeBlink group', async () => {
    const h = createHarness();
    const A = h.window.NekoParamAdapter;
    assert.ok(A, 'adapter loaded');
    // What vn-expr-adapt does once cdi3 / model3 are loaded
    A.attachInfo(h.core, {
        name: 'foreign',
        settings: { Groups: [{ Target: 'Parameter', Name: 'EyeBlink', Ids: ['ParamCustomL', 'ParamCustomR'] }] },
        displayInfo: { Parameters: PARAMS.map((p) => ({ Id: p.id, Name: p.name })) },
    });
    assert.equal(A.rawOf(h.core, 'cheek', 1)[0], 'Param56');
    assert.equal(A.rawOf(h.core, 'mouthForm', 0)[0], 'Param57');

    const ok = await h.window.DemoVNMotion.begin();
    assert.equal(ok, true);
    h.advance(500);   // face ownership fade (400 ms) completes
    h.frame();

    // Neutral face: the rig drives mouth form and blush to their defaults,
    // all through the wrapper onto the real (non-standard) parameters
    assert.equal(h.core.values.Param57, 0, 'mouth form written to Param57');
    assert.equal(h.core.values.Param56, 0, 'blush written to Param56');
    // (the eye value itself follows the rig's spring / blink; what matters is where it lands)
    assert.ok(h.core.writes.includes('ParamCustomL'), 'left eye written to the EyeBlink parameter');
    assert.ok(h.core.writes.includes('ParamCustomR'), 'right eye written to the EyeBlink parameter');
    assert.notEqual(h.core.values.ParamCustomL, 0.3);
    // The missing standard eye IDs (virtual indexes) are never written
    assert.ok(!h.core.writes.includes('ParamEyeLOpen'));

    // The second override call of the same frame replays the recorded values
    h.core.values.Param57 = 0.5;
    h.frame();
    assert.equal(h.core.values.Param57, 0);
});

test('a begin() overtaken while waiting for the model leaves the newer show alone', async () => {
    const h = createHarness();
    const M = h.window.DemoVNMotion;
    const first = M.begin();    // show A
    const second = M.begin();   // show B starts before A's wait resolves
    assert.equal(await first, false, 'the stale begin does nothing');
    assert.equal(await second, true);
});

test('a model with no layout yet: begin() fails before taking mouse tracking or the pose', async () => {
    const h = createHarness({ bounds: { x: 0, y: 0, width: 400, height: 0 } });
    assert.equal(await h.window.DemoVNMotion.begin(), false);
    assert.deepEqual(h.mouse, [], 'mouse tracking was never switched off');
});

test('vn-actions on a non-Yui model: a gesture-bound wave is not taken as the fallback; the real vn-motion writes no Yui switch', { timeout: 5000 }, async () => {
    const h = createHarness();
    const ctx = h.window;
    const M = ctx.DemoVNMotion;
    assert.equal(await M.begin(), true);
    const used = [];
    const gesture = M.gesture, expression = M.expression;
    M.gesture = function (n) { used.push('gesture:' + n); return gesture.apply(M, arguments); };
    M.expression = function (n, o) { used.push('expr:' + n); return expression.apply(M, arguments); };
    const libText = read('static/theater/curtain/vn/actions/library.json');
    ctx.live2dManager.modelName = 'A';
    ctx.document = { currentScript: { src: 'http://127.0.0.1/static/theater/curtain/vn/vn-actions.js?v=1' } };
    ctx.CustomEvent = function CustomEvent() {};
    ctx.unescape = unescape; ctx.encodeURIComponent = encodeURIComponent;
    ctx.fetch = (url) => Promise.resolve(url.indexOf('library.json') >= 0
        ? { ok: true, json: async () => JSON.parse(libText) }
        : (url.indexOf('/bindings/A.json') >= 0 ? { ok: true, json: async () => ({ bindings: { 'gest.wave.right': { gesture: 'heart' } } }) }
            : { ok: false, json: async () => null }));
    vm.runInContext(read('static/theater/curtain/vn/vn-actions.js'), ctx);
    await new Promise((r) => setTimeout(r, 20));
    const A = ctx.DemoVNActions;
    try {
        await A.RELOAD();
        const rep = await A.play('gest.beckon', { now: true });
        for (let i = 0; i < 12; i += 1) { h.advance(100); h.frame(); await new Promise((r) => setTimeout(r, 5)); }
        assert.notEqual(rep.chain[rep.chain.length - 1], 'gest.wave.right', JSON.stringify(rep.chain));
        assert.ok(!used.includes('gesture:heart'), JSON.stringify(used));
        assert.ok(used.some((u) => u.startsWith('expr:')), 'the fallback plays a visible expression: ' + JSON.stringify(used));
        assert.ok(!h.core.writes.includes('Param74'), 'no Yui gesture switch is written on this model');
    } finally {
        // Leave no timers behind (a pending gesture / queue would keep the process alive).
        try { A.stop(); } catch (e) { /* ignore */ }
        try { M.reset(); } catch (e) { /* ignore */ }
    }
});
