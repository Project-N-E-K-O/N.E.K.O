const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const projectRoot = path.resolve(__dirname, '..', '..');
const curtainSource = fs.readFileSync(path.join(projectRoot, 'static', 'theater', 'curtain', 'curtain.js'), 'utf8');

// The character's window (curtain host) with a fake theater transport behind
// /api/theater-numeric/stage (window.nekoTheaterTransport.requestJson): consent dialog,
// sources panel, picture failures and the non-Live2D fallback.
function fakeElement(tag) {
    const classes = new Set();
    const handlers = {};
    const el = {
        tag, style: {}, children: [], textContent: '', id: '', type: '', checked: false, disabled: false,
        classList: {
            add: (c) => classes.add(c), remove: (c) => classes.delete(c),
            contains: (c) => classes.has(c), toggle: (c, on) => { const v = on === undefined ? !classes.has(c) : on; if (v) classes.add(c); else classes.delete(c); return v; },
        },
        get className() { return Array.from(classes).join(' '); },
        set className(v) { classes.clear(); String(v).split(/\s+/).filter(Boolean).forEach((c) => classes.add(c)); },
        set innerHTML(v) { if (v === '') el.children = []; },
        get innerHTML() { return ''; },
        appendChild(n) { el.children.push(n); return n; },
        addEventListener(type, fn) { (handlers[type] = handlers[type] || []).push(fn); },
        fire(type, ev) { (handlers[type] || []).forEach((fn) => fn(Object.assign({ stopPropagation() {} }, ev || {}))); },
        setAttribute() {}, remove() {},
    };
    return el;
}

function createHost({ sources, avatar = 'live2d', confirmAnswer = true, badImages = [], library = [], postReply, mediaJob } = {}) {
    const listeners = {};
    const byId = {};
    const body = fakeElement('body');
    byId['live2d-container'] = fakeElement('div');
    ['vrm', 'mmd', 'pngtuber'].forEach((k) => {
        byId[k + '-container'] = fakeElement('div');
        byId[k + '-container'].style.display = avatar === k ? '' : 'none';
    });
    const document = {
        body,
        head: fakeElement('head'),
        getElementById: (id) => byId[id] || null,
        createElement: (tag) => fakeElement(tag),
        addEventListener() {},
    };
    body.appendChild = (n) => { body.children.push(n); if (n.id) byId[n.id] = n; return n; };
    const requests = [];
    const confirms = [];
    let current = JSON.parse(JSON.stringify(sources));
    // requestJson resolves to the parsed JSON body plus _status.
    const json = (b, status = 200) => Promise.resolve(Object.assign(JSON.parse(JSON.stringify(b)), { _status: status }));
    const window = {
        document,
        localStorage: { getItem: () => null, setItem() {} },
        BroadcastChannel: class { postMessage() {} close() {} },
        location: { pathname: '/' },
        addEventListener(type, fn) { (listeners[type] = listeners[type] || []).push(fn); },
        dispatchEvent(ev) { (listeners[ev.type] || []).forEach((fn) => fn(ev)); },
        CustomEvent: function CustomEvent(type, init) { this.type = type; this.detail = init && init.detail; },
        setInterval: () => 0, clearInterval() {},
        setTimeout: (fn, ms) => setTimeout(fn, Math.min(ms, 5)), clearTimeout: (id) => clearTimeout(id),
        Audio: function Audio() { this.play = () => Promise.resolve(); this.pause = () => {}; },
        Image: function Image() {
            const img = this;
            Object.defineProperty(img, 'src', { set(u) { setTimeout(() => (badImages.includes(u) ? img.onerror() : img.onload()), 0); } });
        },
        showConfirm(message, title, opts) { confirms.push({ message, title, opts }); return Promise.resolve(confirmAnswer); },
        // The curtain must not call fetch for backend requests (only the transport adds CSRF headers).
        fetch(url) { requests.push({ method: 'FETCH', url, body: null }); return Promise.reject(new Error('unexpected fetch ' + url)); },
        nekoTheaterTransport: { requestJson(url, opts) {
            const method = (opts && opts.method) || 'GET';
            const sent = opts && opts.body !== undefined ? JSON.parse(JSON.stringify(opts.body)) : null;
            requests.push({ method, url, body: sent });
            if (url === '/api/theater-numeric/stage/sources' && method === 'GET') return json(current);
            if (url === '/api/theater-numeric/stage/sources' && method === 'POST') {
                if (postReply) return json(postReply(sent));
                Object.assign(current, sent);
                current.effective = { image: current.image === 'api', music: current.music === 'plugin' };
                return json(current);
            }
            if (url === '/api/theater-numeric/stage/media' && method === 'GET') return json({ items: library });
            if (url === '/api/theater-numeric/stage/media' && method === 'POST') return json(mediaJob ? { ok: true, media_id: 'md-1' } : { ok: false });
            if (mediaJob && url === '/api/theater-numeric/stage/media/md-1') return json(mediaJob());
            if (url === '/api/theater-numeric/stage/cg') return json({ ok: true, cached: true, result: { cg: { url: '/bad-cg.png' } } });
            return json({ ok: false }, 404);
        } },
    };
    window.window = window;
    vm.createContext(window);
    vm.runInContext(curtainSource, window);
    const stageEvents = [];
    window.addEventListener('neko:gal-stage', (ev) => stageEvents.push(ev.detail));
    return {
        window, body, byId, requests, confirms, stageEvents,
        curtain: window.nekoGalCurtain,
        stage(detail) { window.dispatchEvent(new window.CustomEvent('neko:theater-stage', { detail })); },
        posts() { return requests.filter((r) => r.method === 'POST' && r.url === '/api/theater-numeric/stage/sources').map((r) => r.body); },
    };
}

const settle = () => new Promise((resolve) => setTimeout(resolve, 40));
const IMAGE_OFF = { ok: true, image: 'off', music: 'none', status: { image: { available: true }, music: { available: false } }, effective: { image: false, music: false } };
const snapshot = (sessionId = 'a') => ({ kind: 'snapshot', storyId: 's1', sessionId, revision: 1, scene: { summary: '放学后的教室，夕阳' } });

test('image API available but off: one dialog; accepting stores image:"api" and draws the scene', async () => {
    const h = createHost({ sources: IMAGE_OFF });
    h.stage(snapshot());
    await settle();
    assert.equal(h.confirms.length, 1);
    assert.match(h.confirms[0].message, /image service/);
    assert.match(h.confirms[0].message, /at most two requests/, 'the request bound is stated');
    // Turning on pictures also calls the chat model, so the dialog has to say so.
    assert.match(h.confirms[0].message, /chat model also writes a short scene description/,
        'the scene-card call is disclosed');
    assert.match(h.confirms[0].message, /one prompt per illustration/,
        'the per-illustration call is disclosed');
    assert.doesNotMatch(h.confirms[0].message, /Scene music/, 'music is not available: not asked');
    assert.deepEqual(h.posts(), [{ image: 'api' }]);
    assert.ok(h.requests.some((r) => r.method === 'POST' && r.url === '/api/theater-numeric/stage/media' && r.body.want.includes('bg')),
        'the current scene is requested once allowed');
    assert.ok(!h.requests.some((r) => r.method === 'FETCH'), 'backend requests go through nekoTheaterTransport');
});

test('declining stores nothing and does not ask again on this page', async () => {
    const h = createHost({ sources: IMAGE_OFF, confirmAnswer: false });
    h.stage(snapshot());
    await settle();
    assert.equal(h.confirms.length, 1);
    h.stage({ kind: 'line', type: 'narration', text: '她牵起你的手，眼泪掉了下来。' });
    h.stage({ kind: 'performance', groups: [{ type: 'narration', text: '雨夜的车站' }] });
    await settle();
    h.stage({ kind: 'end', reason: 't' });
    h.stage(snapshot('b'));
    await settle();
    assert.equal(h.confirms.length, 1, 'no second dialog');
    assert.deepEqual(h.posts(), []);
    // With images off the curtain still asks, but only for what is already cached: the request
    // must never be able to start a paid illustration without consent.
    const cg = h.requests.filter((r) => r.url === '/api/theater-numeric/stage/cg');
    assert.ok(cg.every((r) => r.body && r.body.cache_only === true), 'cache-only while images are off');
});

test('image already allowed: no dialog', async () => {
    const h = createHost({ sources: { ...IMAGE_OFF, image: 'api', effective: { image: true, music: false } } });
    h.stage(snapshot());
    await settle();
    assert.equal(h.confirms.length, 0);
});

test('images and music both available and off: one dialog covers both', async () => {
    const h = createHost({ sources: { ok: true, image: 'off', music: 'off', status: { image: { available: true }, music: { available: true } }, effective: { image: false, music: false } } });
    h.stage(snapshot());
    await settle();
    assert.equal(h.confirms.length, 1);
    assert.match(h.confirms[0].message, /image service/);
    assert.match(h.confirms[0].message, /Scene music/);
    assert.deepEqual(h.posts(), [{ image: 'api', music: 'plugin' }]);
});

test('only music available: the dialog asks for music only', async () => {
    const h = createHost({ sources: { ok: true, image: 'off', music: 'off', status: { image: { available: false } , music: { available: true } }, effective: { image: false, music: false } } });
    h.stage(snapshot());
    await settle();
    assert.equal(h.confirms.length, 1);
    assert.doesNotMatch(h.confirms[0].message, /image service/);
    assert.deepEqual(h.posts(), [{ music: 'plugin' }]);
});

test('the choice can be changed later: setSources() and the panel next to the close button', async () => {
    const h = createHost({ sources: { ...IMAGE_OFF, image: 'api', music: 'off', status: { image: { available: true }, music: { available: true } }, effective: { image: true, music: false } } });
    h.stage(snapshot());
    await settle();
    await h.curtain.setSources({ image: false });
    assert.deepEqual(h.posts().at(-1), { image: 'off' });
    // Panel: the button sits next to the close button; one switch per source.
    const btn = h.byId['neko-gal-sources-btn'];
    assert.ok(btn, 'settings button exists');
    btn.fire('click');
    const panel = h.byId['neko-gal-sources'];
    assert.equal(panel.classList.contains('show'), true);
    await settle();
    const boxes = panel.children.map((label) => label.children[0]);
    assert.equal(boxes.length, 2);
    assert.equal(boxes[0].checked, false, 'images now off');
    boxes[1].checked = true;
    boxes[1].fire('change');
    await settle();
    assert.deepEqual(h.posts().at(-1), { music: 'plugin' });
    h.stage({ kind: 'end', reason: 't' });
    assert.equal(panel.classList.contains('show'), false, 'the panel closes with the show');
});

test('a picture that fails to load keeps the previous backdrop; a failed illustration is dropped', async () => {
    const h = createHost({ sources: { ...IMAGE_OFF, image: 'api', effective: { image: true, music: false } }, badImages: ['/bg-bad.png', '/bad-cg.png'] });
    h.stage(snapshot());
    await settle();
    const dbg = h.curtain._debug;
    dbg.setBg('/bg-good.png');
    await settle();
    const layers = h.byId['neko-gal-curtain'] || h.body.children.find((n) => n.id === 'neko-gal-curtain');
    const shownBg = () => layers.children.slice(0, 2).filter((b) => b.classList.contains('show')).map((b) => b.style.backgroundImage);
    assert.deepEqual(shownBg(), ['url("/bg-good.png")']);
    assert.doesNotThrow(() => dbg.setBg('/bg-bad.png'));
    await settle();
    assert.deepEqual(shownBg(), ['url("/bg-good.png")'], 'old backdrop kept');
    // Illustration whose image fails: no full-screen CG, she is not hidden.
    h.stage({ kind: 'line', type: 'narration', text: '她紧紧地拥抱了你。' });
    await settle();
    assert.equal(h.body.classList.contains('neko-gal-cg-full'), false);
    assert.equal(h.curtain.state().cg, null);
    assert.equal(h.curtain.state().active, true);
});

test('non-Live2D avatar: no staging, and illustrations use the corner frame', async () => {
    const h = createHost({ avatar: 'vrm', sources: { ...IMAGE_OFF, image: 'api', effective: { image: true, music: false } } });
    assert.equal(h.curtain._debug.avatarKind(), 'vrm');
    h.stage(snapshot());
    await settle();
    const begin = h.stageEvents.find((e) => e.kind === 'begin');
    assert.equal(begin.live2d, false);
    h.window.nekoTheaterTransport = ((orig) => ({ requestJson: (url, opts) => (url === '/api/theater-numeric/stage/cg'
        ? Promise.resolve({ ok: true, cached: true, result: { cg: { url: '/cg-ok.png' } }, _status: 200 })
        : orig.requestJson(url, opts)) }))(h.window.nekoTheaterTransport);
    h.stage({ kind: 'line', type: 'narration', text: '她紧紧地拥抱了你。' });
    await settle();
    assert.equal(h.body.classList.contains('neko-gal-cg-full'), false, 'the model is not hidden behind a full-screen picture');
    assert.ok(!h.stageEvents.some((e) => e.kind === 'cg'));
    const layers = h.body.children.find((n) => n.id === 'neko-gal-curtain');
    const cut = layers.children[3];
    assert.equal(cut.classList.contains('show'), true);
    assert.equal(cut.style.backgroundImage, 'url("/cg-ok.png")');
});

test('Live2D avatar: begin says so, and a user launch is passed to the stage', async () => {
    const h = createHost({ sources: IMAGE_OFF, confirmAnswer: false });
    h.stage({ ...snapshot(), userLaunch: true });
    await settle();
    const begin = h.stageEvents.find((e) => e.kind === 'begin');
    assert.equal(begin.live2d, true);
    assert.equal(begin.userLaunch, true);
});

test('a finished background goes up while the music for the scene is still being made', async () => {
    const IMAGE_AND_MUSIC = { ok: true, image: 'api', music: 'plugin', status: { image: { available: true }, music: { available: true } }, effective: { image: true, music: true } };
    let polls = 0;
    const h = createHost({
        sources: IMAGE_AND_MUSIC,
        // The service drew the background and is now in the music stage (which may wait minutes).
        mediaJob: () => { polls += 1; return { ok: true, state: 'bgm', result: { bg: { url: '/bg-ready.jpg' } } }; },
    });
    h.stage(snapshot());
    await settle();
    assert.ok(h.requests.some((r) => r.method === 'POST' && r.url === '/api/theater-numeric/stage/media'
        && r.body.want.includes('bg') && r.body.want.includes('bgm')));
    assert.ok(polls >= 1);
    assert.equal(h.curtain.state().bg, '/bg-ready.jpg', 'shown before the job is done');
});

// ---------------------------------------------------------------- illustrations with images off

function imageOffWithCg(cgReply) {
    const state = { ok: true, image: 'off', music: 'none', status: { image: { available: true } , music: { available: false } },
                    effective: { image: false, music: false } };
    const h = createHost({ sources: state, confirmAnswer: false });
    const orig = h.window.nekoTheaterTransport;
    h.window.nekoTheaterTransport = { requestJson(url, opts) {
        if (url === '/api/theater-numeric/stage/cg') return cgReply(opts && opts.body);
        return orig.requestJson(url, opts);
    } };
    return h;
}

test('images off: an illustration already in the index is shown without asking again', async () => {
    // The image source is off, but a paid illustration for this line exists; asking only for the
    // cache keeps it visible the way a background already in the index stays visible.
    let sent = null;
    const h = imageOffWithCg((body) => {
        sent = body;
        return Promise.resolve({ ok: true, cached: true, result: { cg: { url: '/cg-cached.png' } }, _status: 200 });
    });
    h.stage(snapshot());
    await settle();
    const confirmsAfterSnapshot = h.confirms.length;
    h.stage({ kind: 'line', type: 'narration', text: '她牵起你的手，眼泪掉了下来。' });
    await settle();
    assert.ok(sent, 'the curtain asks the backend even with images off');
    assert.equal(sent.cache_only, true, 'it only asks for what already exists');
    assert.equal(h.body.classList.contains('neko-gal-cg-full'), true, 'the cached illustration is on screen');
    assert.equal(h.curtain.state().cgCount, 0, 'a cached illustration is not charged to this show\'s cap');
    assert.equal(h.confirms.length, confirmsAfterSnapshot, 'no extra dialog for an already-paid illustration');
});

test('images off: a cache miss asks about enabling images once, and does not count against the cap', async () => {
    const h = imageOffWithCg(() => Promise.resolve({ ok: false, reason: 'source_disabled', _status: 409 }));
    h.stage(snapshot());
    await settle();
    const confirmsAfterSnapshot = h.confirms.length;   // the snapshot asks once (images available but off)
    h.stage({ kind: 'line', type: 'narration', text: '她牵起你的手，眼泪掉了下来。' });
    await settle();
    // The miss goes through askConsent, but that dialog is shown at most once per page, so the
    // snapshot's dialog is all the user sees: never two consent boxes for one turn.
    assert.equal(h.confirms.length, confirmsAfterSnapshot, 'no second consent dialog');
    assert.ok(confirmsAfterSnapshot >= 1, 'the user was asked at least once');
    assert.equal(h.curtain.state().cg, null);
    assert.equal(h.curtain.state().cgCount, 0, 'a refused cache-only request must not use up the cap');
});

