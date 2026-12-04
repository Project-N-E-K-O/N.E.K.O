// The trimmed stage effects: vn-director keeps inferEmotion / sceneEnv only, presets.json keeps
// the filter / particle ids sceneEnv can produce, and vn-stage-fx.js fetches the catalog with the
// asset version instead of cache:'no-store'.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const projectRoot = path.resolve(__dirname, '..', '..');
const stageDir = path.join(projectRoot, 'static', 'theater', 'curtain', 'vn');
const director = require(path.join(stageDir, 'vn-director.js'));
const presetsText = fs.readFileSync(path.join(stageDir, 'presets.json'), 'utf8');
const presets = JSON.parse(presetsText);
const fxSource = fs.readFileSync(path.join(stageDir, 'vn-stage-fx.js'), 'utf8');

test('director exports only what the stage uses', () => {
    assert.deepEqual(Object.keys(director).sort(), ['inferEmotion', 'sceneEnv']);
    const env = director.sceneEnv({ setting: '天台', time: '深夜', weather: '雪', mood: '寂寞' });
    assert.equal(env.why, undefined);
    assert.equal(env.filter, 'night');
    assert.equal(env.particles, 'snow');
});

test('presets cover every filter / particle id sceneEnv can produce', () => {
    const filters = new Set(presets.categories.filter.map((p) => p.id));
    const particles = new Set(presets.categories.particles.map((p) => p.id));
    assert.deepEqual(Object.keys(presets.categories).sort(), ['filter', 'particles']);
    const settings = ['教室', '天台', '车站屋檐下', '家里', '公园', 'classroom', '屋上', 'bedroom', 'street', ''];
    const times = ['夜', '黄昏', '早上', 'dusk', 'night', ''];
    const weathers = ['雨', '大雨', '雪', '樱花', '落叶', '萤火虫', '晴', 'rain', 'snow', ''];
    const moods = ['回忆', '梦', '紧张', '伤感', '告白', '日常', 'tense', 'date', ''];
    let n = 0;
    for (const setting of settings) for (const time of times) for (const weather of weathers) for (const mood of moods) {
        const env = director.sceneEnv({ setting, time, weather, mood });
        assert.ok(filters.has(env.filter), 'filter ' + env.filter);
        assert.ok(particles.has(env.particles), 'particles ' + env.particles);
        n++;
    }
    assert.ok(n > 1000);
    assert.ok(filters.has('none') && particles.has('none'));
});

test('stage fx fetches the catalog with the asset version and applies presets', async () => {
    const fetches = [];
    const nodes = {};
    const classes = () => { const c = new Set(); return { toggle(k, on) { if (on === undefined ? !c.has(k) : on) c.add(k); else c.delete(k); }, add(k) { c.add(k); }, remove(k) { c.delete(k); }, contains: (k) => c.has(k) }; };
    const el = (id) => ({ id, style: { setProperty() {} }, classList: classes(),
        setAttribute() {}, removeAttribute() {}, getAttribute: () => null,
        getContext: () => ({ setTransform() {}, clearRect() {} }) });
    const window = {
        addEventListener() {}, dispatchEvent() {}, innerWidth: 800, innerHeight: 600, devicePixelRatio: 1,
    };
    const context = vm.createContext({
        window,
        document: {
            currentScript: { src: 'http://127.0.0.1/static/theater/curtain/vn/vn-stage-fx.js?v=abc123' },
            getElementById: (id) => nodes[id] || null,
            querySelectorAll: (sel) => (sel === '#neko-gal-curtain .ngc-bg' ? [nodes.bgA, nodes.bgB] : []),
            createElement: () => el(),
            body: { appendChild(n) { if (n.id) nodes[n.id] = n; } },
        },
        CustomEvent: function CustomEvent() {},
        requestAnimationFrame: () => 1,
        cancelAnimationFrame() {},
        fetch(url, opts) { fetches.push({ url, opts }); return Promise.resolve({ ok: true, json: async () => JSON.parse(presetsText) }); },
    });
    nodes['live2d-container'] = el('live2d-container');
    nodes.bgA = el('bgA'); nodes.bgB = el('bgB');   // the curtain's two backdrop buffers
    nodes.bgA.classList.add('ngc-bg'); nodes.bgB.classList.add('ngc-bg');
    vm.runInContext(fxSource, context);
    await window.DemoVNStageFX.ready;
    assert.deepEqual(fetches.map((f) => f.url), ['/static/theater/curtain/vn/presets.json?v=abc123']);
    assert.equal(fetches[0].opts, undefined);
    const fx = window.DemoVNStageFX;
    assert.equal(fx.filter('night', 0), true);
    assert.equal(nodes['live2d-container'].style.filter, 'brightness(0.9) saturate(0.92)');
    // The background part of the filter reaches both curtain buffers (it survives a crossfade).
    assert.ok(nodes.bgA.style.filter && nodes.bgA.style.filter === nodes.bgB.style.filter, nodes.bgA.style.filter);
    assert.match(nodes.bgA.style.transition, /opacity/, 'the backdrop crossfade keeps its opacity transition');
    assert.equal(fx.particles('rain', 'back'), true);
    assert.equal(fx.state().particles, 'rain');
    // Back-layer weather sits above the curtain's opaque backdrop (5) and below her (10).
    assert.equal(nodes['vnfx-particles'].style.zIndex, '6');
    // ...and is marked, so a full-screen illustration (inside the curtain) can hide it.
    assert.equal(nodes['vnfx-particles'].classList.contains('vnfx-back'), true);
    assert.match(fs.readFileSync(path.join(stageDir, 'vn-stage-fx.css'), 'utf8'),
        /body\.neko-gal-cg-full #vnfx-particles\.vnfx-back\s*\{[^}]*opacity:\s*0/);
    assert.equal(fx.particles('rain'), true);
    assert.equal(nodes['vnfx-particles'].style.zIndex, '', 'front layer: the stylesheet decides');
    assert.equal(nodes['vnfx-particles'].classList.contains('vnfx-back'), false);
    assert.equal(fx.particles('missing', 'back'), false);
    assert.equal(nodes['vnfx-particles'].style.zIndex, '', 'an unknown id leaves the running layer where it is');
    assert.equal(fx.filter('horror'), false);
    assert.equal(fx.state().lastError, 'unknown filter: horror');
    fx.clear();
    assert.deepEqual([fx.state().filter, fx.state().particles], ['none', 'none']);
});

test('effect layers stack against the curtain: backdrop < tint < her < overlay / weather < next marker', () => {
    const css = fs.readFileSync(path.join(stageDir, 'vn-stage-fx.css'), 'utf8');
    const curtain = fs.readFileSync(path.join(projectRoot, 'static', 'theater', 'curtain', 'curtain.js'), 'utf8');
    const z = (re, text) => Number((re.exec(text) || [])[1]);
    const backdrop = z(/#neko-gal-curtain\{[^}]*z-index:(\d+)/, curtain);
    const next = z(/#neko-gal-next\{[^}]*z-index:(\d+)/, curtain);
    const her = 10;   // #live2d-container in static/css/index.css
    const indexCss = fs.readFileSync(path.join(projectRoot, 'static', 'css', 'index.css'), 'utf8');
    assert.match(indexCss, /#live2d-container\s*\{[^}]*z-index:\s*10;/);
    const tint = z(/#vnfx-bgtint\s*\{[^}]*z-index:\s*(\d+)/, css);
    const overlay = z(/#vnfx-overlay\s*\{[^}]*z-index:\s*(\d+)/, css);
    const particles = z(/#vnfx-particles\s*\{[^}]*z-index:\s*(\d+)/, css);
    assert.equal(backdrop, 5);
    assert.ok(backdrop < tint && tint < her, 'tint between the backdrop and her: ' + tint);
    assert.ok(her < overlay && overlay < next, 'overlay above her: ' + overlay);
    assert.ok(her < particles && particles < next, 'front weather above her: ' + particles);
});

test('rain named only by the place is dropped when the place says it stopped', () => {
    const env = director.sceneEnv({ id: 'x', setting: '雨后的公园', time: '', weather: '晴', mood: '' }, null);
    assert.equal(env.particles === 'rain' || env.particles === 'heavy_rain', false);
    const wet = director.sceneEnv({ id: 'x', setting: '雨中的车站', time: '', weather: '阴天', mood: '' }, null);
    assert.ok(/rain/.test(wet.particles), 'a place that is still rainy keeps its rain: ' + wet.particles);
});
