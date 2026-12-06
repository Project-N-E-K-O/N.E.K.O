// vn-staging bg(): two overlapping calls whose images load out of order. The older call must
// not put its picture back over the newer one once its image finally arrives.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '..', '..', 'static', 'theater', 'curtain', 'vn', 'vn-staging.js'), 'utf8');

function harness() {
    const images = [];
    const node = () => ({
        style: {}, parentNode: null, id: '',
        cloneNode() { const c = node(); c.parentNode = layer.parentNode; return c; },
        animate: () => ({ cancel() {} }),
        removeChild() {}, insertBefore() {}, appendChild() {},
    });
    const parent = { insertBefore() {}, removeChild() {} };
    const layer = node();
    layer.id = 'demovn-bg';
    layer.parentNode = parent;
    const window = {
        addEventListener() {}, dispatchEvent() {},
        localStorage: { getItem: () => null, setItem() {} },
    };
    const ctx = vm.createContext({
        window,
        document: { getElementById: (id) => (id === 'demovn-bg' ? layer : null), createElement: node, body: node(), head: node() },
        Image: function Image() { images.push(this); },
        setTimeout: (fn) => { fn(); return 0; }, clearTimeout() {},
        localStorage: window.localStorage,
    });
    vm.runInContext(source, ctx);
    return { api: window.DemoVNStaging, layer, images };
}

test('a slow older background does not overwrite a newer one', async () => {
    const h = harness();
    const older = h.api.bg('/old.jpg', 'dissolve');
    const newer = h.api.bg('/new.jpg', 'dissolve');
    assert.equal(h.images.length, 2);
    h.images[1].onload();            // the newer image arrives first and goes up
    assert.equal(await newer, true);
    assert.equal(h.layer.style.backgroundImage, 'url("/new.jpg")');
    h.images[0].onload();            // then the older one
    assert.equal(await older, false);
    assert.equal(h.layer.style.backgroundImage, 'url("/new.jpg")', 'the newer picture stays');
});

test('an entrance stops writing the stage once its show is over', async () => {
    const rafs = [];
    const writes = [];
    const st = {
        position: { x: 100, y: 50, set(x, y) { writes.push(['pos', x, y]); } },
        scale: { x: 1, y: 1, set() { writes.push(['scale']); } },
        rotation: 0, alpha: 1,
    };
    const window = {
        addEventListener() {}, dispatchEvent() {}, innerWidth: 800, innerHeight: 600,
        localStorage: { getItem: () => null, setItem() {} },
        live2dManager: { pixi_app: { stage: st } },
        DemoVNMotion: { enter: () => Promise.resolve(true) },
    };
    let clock = 0;
    const ctx = vm.createContext({
        window,
        document: { getElementById: () => null, createElement: () => ({ style: {}, classList: { add() {}, remove() {} } }), body: { appendChild() {} } },
        requestAnimationFrame: (fn) => { rafs.push(fn); return rafs.length; },
        performance: { now: () => clock },
        setTimeout: (fn) => { fn(); return 0; }, clearTimeout() {},
        localStorage: window.localStorage,
    });
    vm.runInContext(source, ctx);
    let live = true;
    const done = window.DemoVNStaging.enter('slide_right', { alive: () => live });
    await new Promise((r) => setImmediate(r));
    clock = 100; rafs.shift()(clock);   // one frame while the show runs
    const during = writes.length;
    assert.ok(during > 0);
    live = false;                      // the show ends mid-entrance
    clock = 200; if (rafs.length) rafs.shift()(clock);
    assert.equal(writes.length, during, 'no more writes after the show ended');
    assert.equal(await done, false);
});
