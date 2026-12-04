const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const projectRoot = path.resolve(__dirname, '..', '..');
const loaderSource = fs.readFileSync(path.join(projectRoot, 'static', 'theater', 'curtain', 'loader.js'), 'utf8');

function createHarness({ curtainOff = false, pet = false, failOnce = '', failAlways = '', role = '' } = {}) {
    const added = [];
    const listeners = new Map();
    const channels = [];
    let failed = false;
    const head = {
        appendChild(node) {
            added.push(node);
            if (node.tag !== 'script') return;
            // failOnce: that script fails the first time; the curtain sets its global when it runs.
            if (failOnce && node.src.startsWith(failOnce + '?') && !failed) { failed = true; queueMicrotask(() => node.onerror()); return; }
            if (failAlways && node.src.startsWith(failAlways + '?')) { queueMicrotask(() => node.onerror()); return; }
            queueMicrotask(() => {
                if (node.src.startsWith('/static/theater/curtain/curtain.js?')) window.nekoGalCurtain = {};
                if (node.onload) node.onload();
            });
        },
    };
    const document = {
        currentScript: { src: '/static/theater/curtain/loader.js?v=abc', getAttribute: (n) => (n === 'data-gal-role' && role ? role : null) },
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
    h.stage({ kind: 'line', text: 'x' });
    await flush();
    const scripts = h.scripts();
    assert.equal(scripts.length, 11);
    assert.equal(scripts[0], '/static/theater/curtain/vn/param-adapter.js?v=abc');
    assert.equal(scripts.at(-2), '/static/theater/curtain/curtain.js?v=abc');
    assert.ok(h.added.filter((n) => n.tag === 'script').every((n) => n.async === false));
    assert.equal(h.added.filter((n) => n.tag === 'link').length, 2);
    // The messages that arrived before the curtain existed are handed to it.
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

test('desktop pet window: stage messages are the only trigger (no mirror listener)', async () => {
    const h = createHarness({ pet: true });
    assert.equal(h.channels.find((c) => c.name === 'neko-gal-mirror'), undefined);
    h.stage({ kind: 'snapshot' });
    await flush();
    assert.equal(h.scripts().length, 11);
});

test('a failed script is retried on the next show start; loaded ones are not added again', async () => {
    const h = createHarness({ failOnce: '/static/theater/curtain/curtain.js' });
    h.stage({ kind: 'snapshot', storyId: 's1' });
    await flush();
    assert.equal(h.scripts().length, 11);
    assert.equal(h.window.nekoGalLoader.loaded(), false);
    // Messages that do not start a show are not queued for nobody.
    h.stage({ kind: 'waiting', on: true });
    // The next show-start message loads only the script that failed.
    h.stage({ kind: 'line', text: 'x' });
    await flush();
    assert.deepEqual(h.scripts().slice(11), ['/static/theater/curtain/curtain.js?v=abc']);
    assert.equal(h.window.nekoGalLoader.loaded(), true);
    // The show's snapshot survived the failed load, so the curtain opens on this show first.
    assert.deepEqual(Array.from(h.window.nekoGalLoader.drain(), (d) => d.kind), ['snapshot', 'line']);
});

test('the kept show context is dropped when the show ends or another show replaces it', async () => {
    const h = createHarness({ failOnce: '/static/theater/curtain/curtain.js' });
    h.stage({ kind: 'snapshot', sessionId: 'a' });
    await flush();
    h.stage({ kind: 'end' });
    h.stage({ kind: 'snapshot', sessionId: 'b' });
    await flush();
    assert.deepEqual(Array.from(h.window.nekoGalLoader.drain(), (d) => d.sessionId), ['b']);

    const r = createHarness({ failOnce: '/static/theater/curtain/curtain.js' });
    r.stage({ kind: 'snapshot', sessionId: 'a' });
    await flush();
    r.stage({ kind: 'line', sessionId: 'b', text: 'x' });
    await flush();
    assert.deepEqual(Array.from(r.window.nekoGalLoader.drain(), (d) => d.sessionId), ['b']);
});

test('a module that failed after the curtain loaded is retried; nothing is queued for the curtain', async () => {
    const h = createHarness({ failOnce: '/static/theater/curtain/mirror.js' });
    h.stage({ kind: 'snapshot', sessionId: 'a' });
    await flush();
    assert.equal(h.window.nekoGalLoader.loaded(), true);
    assert.equal(h.window.nekoGalLoader.complete(), false);
    h.window.nekoGalLoader.drain();
    assert.equal(h.channels[0].closed, false, 'the channel stays open until everything is in');
    h.stage({ kind: 'line', sessionId: 'a', text: 'x' });
    await flush();
    assert.deepEqual(h.scripts().slice(11), ['/static/theater/curtain/mirror.js?v=abc']);
    assert.equal(h.window.nekoGalLoader.complete(), true);
    assert.deepEqual(Array.from(h.window.nekoGalLoader.drain()), [], 'the curtain heard the line itself');
});

test('chat window (theater side): no channel, and a show loads only the curtain, versioned', async () => {
    const h = createHarness({ role: 'theater' });
    await flush();
    assert.deepEqual(h.channels, [], 'nothing is opened before a show');
    assert.deepEqual(h.added, []);
    assert.equal(h.window.nekoGalLoader.role, 'theater');
    h.stage({ kind: 'end' });
    await flush();
    assert.deepEqual(h.added, []);
    h.stage({ kind: 'snapshot', storyId: 's1' });
    await flush();
    assert.deepEqual(h.scripts(), ['/static/theater/curtain/curtain.js?v=abc']);
    assert.equal(h.added.filter((n) => n.tag === 'link').length, 0, 'no staging styles in the chat window');
    assert.deepEqual(Array.from(h.window.nekoGalLoader.drain(), (d) => d.kind), ['snapshot']);
});

test('pet window / home page keep listening on the stage channel', () => {
    const h = createHarness();
    assert.deepEqual(h.channels.map((c) => c.name), ['neko-gal-curtain']);
});

test('a failed load keeps the show snapshot and its latest performance, even if both came while loading', async () => {
    const h = createHarness({ failOnce: '/static/theater/curtain/curtain.js' });
    h.stage({ kind: 'snapshot', sessionId: 'a', storyId: 's' });
    h.stage({ kind: 'performance', sessionId: 'a', revision: 1 });
    h.stage({ kind: 'performance', sessionId: 'a', revision: 2 });
    await flush();
    h.stage({ kind: 'line', sessionId: 'a', text: 'x' });
    await flush();
    const got = Array.from(h.window.nekoGalLoader.drain(), (d) => d.kind + ':' + (d.revision || ''));
    assert.deepEqual(got, ['snapshot:', 'performance:2', 'line:']);
});

test('an end and a new show that arrive while loading leave only the new show for the retry', async () => {
    const h = createHarness({ failOnce: '/static/theater/curtain/curtain.js' });
    h.stage({ kind: 'snapshot', sessionId: 'a' });
    h.stage({ kind: 'end' });
    h.stage({ kind: 'snapshot', sessionId: 'b' });
    await flush();
    h.stage({ kind: 'line', text: 'x' });
    await flush();
    assert.deepEqual(Array.from(h.window.nekoGalLoader.drain(), (d) => d.kind + ':' + (d.sessionId || '')),
        ['snapshot:b', 'line:']);
});

test("an end of another session does not clear this show's kept context", async () => {
    const h = createHarness({ failOnce: '/static/theater/curtain/curtain.js' });
    h.stage({ kind: 'snapshot', sessionId: 'a' });
    h.stage({ kind: 'end', sessionId: 'b' });
    await flush();
    h.stage({ kind: 'line', sessionId: 'a', text: 'x' });
    await flush();
    assert.deepEqual(Array.from(h.window.nekoGalLoader.drain(), (d) => d.kind + ':' + (d.sessionId || '')),
        ['snapshot:a', 'line:a']);
});

test('a module that keeps failing is not re-requested on every line', async () => {
    const h = createHarness({ failAlways: '/static/theater/curtain/curtain.js' });
    h.stage({ kind: 'snapshot', sessionId: 'a' });
    await flush();
    for (let i = 0; i < 6; i += 1) { h.stage({ kind: 'line', sessionId: 'a', text: 'x' + i }); await flush(); }
    const curtainLoads = () => h.scripts().filter((s) => s.startsWith('/static/theater/curtain/curtain.js')).length;
    assert.equal(curtainLoads(), 3, 'lines retry a limited number of times');
    h.stage({ kind: 'performance', sessionId: 'a' });
    await flush();
    assert.equal(curtainLoads(), 4, 'a new act still tries again');
});
