const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const projectRoot = path.resolve(__dirname, '..', '..');
const loaderSource = fs.readFileSync(path.join(projectRoot, 'static', 'gal', 'gal-loader.js'), 'utf8');

function createHarness({ curtainOff = false, pet = false } = {}) {
    const added = [];
    const listeners = new Map();
    const channels = [];
    const head = {
        appendChild(node) {
            added.push(node);
            if (node.tag === 'script') queueMicrotask(() => node.onload && node.onload());
        },
    };
    const document = {
        currentScript: { src: '/static/gal/gal-loader.js?v=abc' },
        head,
        createElement(tag) { return { tag }; },
    };
    class FakeChannel {
        constructor(name) { this.name = name; this.closed = false; channels.push(this); }
        close() { this.closed = true; }
    }
    const window = {
        document,
        BroadcastChannel: FakeChannel,
        localStorage: { getItem: (k) => (k === 'neko.galCurtain.enabled' && curtainOff ? 'off' : null) },
        addEventListener(type, fn) { listeners.set(type, fn); },
        __LANLAN_IS_ELECTRON_PET__: pet,
    };
    window.window = window;
    const context = vm.createContext({ window, document, localStorage: window.localStorage,
        BroadcastChannel: FakeChannel, Promise, queueMicrotask, encodeURIComponent });
    vm.runInContext(loaderSource, context);
    return {
        window,
        added,
        channels,
        stage(detail) { listeners.get('neko:theater-stage')({ detail }); },
        scripts() { return added.filter((n) => n.tag === 'script').map((n) => n.src); },
    };
}

const flush = () => new Promise((resolve) => setImmediate(resolve));

test('nothing from the staging stack loads with the page', async () => {
    const h = createHarness();
    await flush();
    assert.deepEqual(h.added, []);
});

test('a stage message that starts a show loads the stack in order, versioned', async () => {
    const h = createHarness();
    h.stage({ kind: 'snapshot', storyId: 's1' });
    await flush();
    const scripts = h.scripts();
    assert.equal(scripts.length, 11);
    assert.equal(scripts[0], '/static/gal/stage/param-adapter.js?v=abc');
    assert.equal(scripts.at(-2), '/static/gal/gal-curtain.js?v=abc');
    assert.ok(h.added.filter((n) => n.tag === 'script').every((n) => n.async === false));
    assert.equal(h.added.filter((n) => n.tag === 'link').length, 2);
    // The messages that arrived before the curtain existed are handed to it.
    h.stage({ kind: 'line', text: 'x' });
    assert.deepEqual(Array.from(h.window.nekoGalLoader.drain(), (d) => d.kind), ['snapshot', 'line']);
});

test('end / waiting alone do not start loading; a second start does not load twice', async () => {
    const h = createHarness();
    h.stage({ kind: 'end' });
    h.stage({ kind: 'waiting', on: true });
    await flush();
    assert.deepEqual(h.added, []);
    h.stage({ kind: 'performance' });
    h.stage({ kind: 'snapshot' });
    await flush();
    assert.equal(h.scripts().length, 11);
});

test('with the curtain switched off nothing loads', async () => {
    const h = createHarness({ curtainOff: true });
    h.stage({ kind: 'snapshot' });
    await flush();
    assert.deepEqual(h.added, []);
});

test('desktop pet window: an active mirror request from the theater also loads it', async () => {
    const h = createHarness({ pet: true });
    const mirror = h.channels.find((c) => c.name === 'neko-gal-mirror');
    assert.ok(mirror);
    mirror.onmessage({ data: { t: 'alive' } });
    await flush();
    assert.deepEqual(h.added, []);
    mirror.onmessage({ data: { t: 'props', props: { theaterPresentation: { active: true } } } });
    await flush();
    assert.equal(h.scripts().length, 11);
});
