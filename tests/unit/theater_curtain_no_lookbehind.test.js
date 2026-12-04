// Browsers without regex lookbehind (Safari before 16.4): the curtain's keyword patterns must
// still build, so a show is not left without its curtain, staging or action matching. Each
// file is loaded in a context whose RegExp constructor refuses lookbehind, like those engines.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const root = path.resolve(__dirname, '..', '..', 'static', 'theater', 'curtain');
const read = (rel) => fs.readFileSync(path.join(root, rel), 'utf8');

function NoLookbehindRegExp(src, flags) {
    const text = src instanceof RegExp ? src.source : String(src);
    if (/\(\?<[!=]/.test(text)) throw new SyntaxError('Invalid regular expression: lookbehind');
    return new RegExp(src, flags);
}
NoLookbehindRegExp.prototype = RegExp.prototype;

function context(extra) {
    const listeners = {};
    const window = Object.assign({
        addEventListener(type, fn) { (listeners[type] = listeners[type] || []).push(fn); },
        dispatchEvent() {},
        location: { pathname: '/' },
        localStorage: { getItem: () => null, setItem() {} },
        setInterval: () => 0, clearInterval() {}, setTimeout: () => 0, clearTimeout() {},
        CustomEvent: function CustomEvent() {},
    }, extra || {});
    window.window = window;
    window.RegExp = NoLookbehindRegExp;
    return vm.createContext(window);
}

test('director: emotion and scene rules still build and match English words', () => {
    const ctx = context();
    vm.runInContext(read('vn/vn-director.js'), ctx);
    const d = ctx.window.DemoVNDirector || ctx.DemoVNDirector;
    assert.ok(d, 'vn-director.js loaded');
    const normal = require(path.join(root, 'vn', 'vn-director.js'));
    for (const text of ['It is raining at the station tonight', 'She laughs, haha', 'a brainstorm in the classroom']) {
        assert.deepEqual(JSON.parse(JSON.stringify(d.sceneEnv({ id: 'x', setting: text, time: '', weather: text, mood: text }, null))),
            JSON.parse(JSON.stringify(normal.sceneEnv({ id: 'x', setting: text, time: '', weather: text, mood: text }, null))));
        assert.equal(d.inferEmotion(text), normal.inferEmotion(text));
    }
});

test('actions: the alias index builds completely and English aliases still match', async () => {
    const libText = read('vn/actions/library.json');
    const make = (RegExpCtor) => {
        const window = { addEventListener() {}, dispatchEvent() {} };
        const ctx = vm.createContext({
            window, RegExp: RegExpCtor,
            document: { currentScript: { src: 'http://127.0.0.1/static/theater/curtain/vn/vn-actions.js?v=1' } },
            setTimeout: () => 0, clearTimeout() {}, CustomEvent: function CustomEvent() {}, unescape, encodeURIComponent,
            fetch: (url) => Promise.resolve(url.indexOf('library.json') >= 0
                ? { ok: true, json: async () => JSON.parse(libText) } : { ok: false, json: async () => null }),
        });
        vm.runInContext(read('vn/vn-actions.js'), ctx);
        return new Promise((resolve) => setImmediate(() => setImmediate(() => resolve(window.DemoVNActions))));
    };
    const old = await make(NoLookbehindRegExp);
    const modern = await make(RegExp);
    for (const text of ['she nods off', 'she waves and then nods', 'she node', 'She takes a deep breath']) {
        assert.deepEqual(JSON.parse(JSON.stringify(old.match(text).map((h) => h.id))),
            JSON.parse(JSON.stringify(modern.match(text).map((h) => h.id))), text);
    }
});

test('stage and curtain load without lookbehind', () => {
    const stageCtx = context({ document: { getElementById: (id) => (id === 'live2d-container' ? { style: {} } : null) } });
    vm.runInContext(read('stage.js'), stageCtx);
    assert.ok(stageCtx.nekoGalStage, 'stage.js loaded');

    const el = () => ({ style: {}, classList: { add() {}, remove() {}, contains: () => false, toggle() {} },
        appendChild() {}, addEventListener() {}, setAttribute() {} });
    const curtainCtx = context({
        document: { body: el(), head: el(), getElementById: () => null, createElement: el, addEventListener() {} },
        BroadcastChannel: class { postMessage() {} close() {} },
    });
    vm.runInContext(read('curtain.js'), curtainCtx);
    const c = curtainCtx.nekoGalCurtain;
    assert.ok(c, 'curtain.js loaded');
    assert.equal(c._debug.readScene('We meet on the rooftop at night').setting, 'rooftop');
    assert.equal(c._debug.readScene('after school in the library').setting, 'library');
});
