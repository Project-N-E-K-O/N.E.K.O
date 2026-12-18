const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const projectRoot = path.resolve(__dirname, '..', '..');
const curtainSource = fs.readFileSync(path.join(projectRoot, 'static', 'theater', 'curtain', 'curtain.js'), 'utf8');
const directorSource = fs.readFileSync(path.join(projectRoot, 'static', 'theater', 'curtain', 'vn', 'vn-director.js'), 'utf8');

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

function createHost({ sources, avatar = 'live2d', confirmAnswer = true, badImages = [], library = [], postReply, mediaJob, director = false, heldPosts = null } = {}) {
    const listeners = {};
    const docListeners = {};
    const channelPosts = [];   // everything posted on a BroadcastChannel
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
        addEventListener(type, fn) { (docListeners[type] = docListeners[type] || []).push(fn); },
    };
    body.appendChild = (n) => { body.children.push(n); if (n.id) byId[n.id] = n; return n; };
    const requests = [];
    const confirms = [];
    const plays = [];   // src of every Audio.play() call
    let current = JSON.parse(JSON.stringify(sources));
    // requestJson resolves to the parsed JSON body plus _status.
    const json = (b, status = 200) => Promise.resolve(Object.assign(JSON.parse(JSON.stringify(b)), { _status: status }));
    const window = {
        document,
        localStorage: { getItem: () => null, setItem() {} },
        BroadcastChannel: class { postMessage(m) { channelPosts.push(JSON.parse(JSON.stringify(m))); } close() {} },
        location: { pathname: '/' },
        addEventListener(type, fn) { (listeners[type] = listeners[type] || []).push(fn); },
        dispatchEvent(ev) { (listeners[ev.type] || []).forEach((fn) => fn(ev)); },
        CustomEvent: function CustomEvent(type, init) { this.type = type; this.detail = init && init.detail; },
        setInterval: () => 0, clearInterval() {},
        setTimeout: (fn, ms) => setTimeout(fn, Math.min(ms, 5)), clearTimeout: (id) => clearTimeout(id),
        Audio: function Audio() { const a = this; a.play = () => { plays.push(a.src); return Promise.resolve(); }; a.pause = () => {}; },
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
                if (heldPosts) {
                    // The test answers each write itself: ok() stores it and answers the stored
                    // state, fail() stores nothing.
                    return new Promise((resolve) => heldPosts.push({
                        body: sent,
                        ok: () => {
                            Object.assign(current, sent);
                            current.effective = { image: current.image === 'api', music: current.music === 'plugin' };
                            resolve(json(current));
                        },
                        fail: () => resolve(json({ ok: false }, 500)),
                        // Stored, but the answer is lost on the way back.
                        lost: () => { Object.assign(current, sent); resolve(json({ ok: false }, 502)); },
                    }));
                }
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
    if (director) vm.runInContext(directorSource, window);   // the real place rule (vn-director.js)
    vm.runInContext(curtainSource, window);
    const stageEvents = [];
    window.addEventListener('neko:gal-stage', (ev) => stageEvents.push(ev.detail));
    return {
        window, body, byId, requests, confirms, stageEvents, plays, channelPosts,
        // A click on the furball box's conversation (inside #react-chat-window-root).
        clickBox() {
            const target = { closest: (sel) => (sel === '#react-chat-window-root' ? {} : null) };
            (docListeners.click || []).forEach((fn) => fn({ target }));
        },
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
    assert.ok(!h.requests.some((r) => r.method === 'POST' && r.url === '/api/theater-numeric/stage/media'),
        'no scene media is requested (no scene card, no picture) without consent');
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

test('a finished background goes up while the music for the scene is still being made', async (t) => {
    // Let the transport settle before each 5 ms host timer step. The first
    // image must paint within the same 40 ms window even on a busy runner.
    t.mock.timers.enable({ apis: ['setTimeout'] });
    const advanceMedia = async () => {
        await new Promise(setImmediate);
        for (let elapsed = 0; elapsed < 40; elapsed += 5) {
            t.mock.timers.tick(5);
            await new Promise(setImmediate);
        }
    };
    const IMAGE_AND_MUSIC = { ok: true, image: 'api', music: 'plugin', status: { image: { available: true }, music: { available: true } }, effective: { image: true, music: true } };
    let polls = 0;
    const h = createHost({
        sources: IMAGE_AND_MUSIC,
        // The service drew the background and is now in the music stage (which may wait minutes).
        mediaJob: () => { polls += 1; return { ok: true, state: 'bgm', result: { bg: { url: '/bg-ready.jpg' } } }; },
    });
    h.stage(snapshot());
    await advanceMedia();
    assert.ok(h.requests.some((r) => r.method === 'POST' && r.url === '/api/theater-numeric/stage/media'
        && r.body.want.includes('bg') && r.body.want.includes('bgm')));
    assert.ok(polls >= 1);
    assert.equal(h.curtain.state().bg, '/bg-ready.jpg', 'shown before the job is done');
    const root = h.byId['neko-gal-curtain'];
    const shownLayer = root.children.find((c) => c.classList.contains('show') && /bg-ready\.jpg/.test(c.style.backgroundImage || ''));
    assert.ok(shownLayer, 'a backdrop layer is up with the picture, not only the target URL');
    h.stage({ kind: 'end', reason: 't' });   // the show ends: the page stops polling
    await advanceMedia();
    const after = polls;
    await advanceMedia();
    assert.equal(polls, after, 'no polling once the show is over');
});

test('scene music that takes longer than 90 polls is still fetched and played', async () => {
    const MUSIC_ONLY = { ok: true, image: 'off', music: 'plugin', status: { image: { available: false }, music: { available: true } }, effective: { image: false, music: true } };
    let polls = 0;
    const h = createHost({
        sources: MUSIC_ONLY,
        // Composing waits for memory and then runs: well past the old 90-poll (about 6 min) limit.
        mediaJob: () => { polls += 1; return polls < 120 ? { ok: true, state: 'bgm', result: {} }
            : { ok: true, state: 'done', result: { bgm: { url: '/late.ogg' } } }; },
    });
    h.stage(snapshot());
    for (let i = 0; i < 80 && !h.plays.includes('/late.ogg'); i += 1) await settle();
    assert.ok(polls >= 120, 'kept polling while the job was still running');
    assert.equal(h.curtain.state().bgm, '/late.ogg');
    assert.ok(h.plays.includes('/late.ogg'), 'the late track really starts playing');
    h.stage({ kind: 'end', reason: 't' });
});

test('a source read that started before a save does not undo the save', async () => {
    const h = createHost({ sources: { ...IMAGE_OFF, image: 'api', effective: { image: true, music: false } } });
    h.stage(snapshot());
    await settle();
    const orig = h.window.nekoTheaterTransport;
    let releaseGet = null;
    h.window.nekoTheaterTransport = { requestJson(url, opts) {
        const method = (opts && opts.method) || 'GET';
        if (url === '/api/theater-numeric/stage/sources' && method === 'GET') {
            // A slow read that still carries the old "on" value.
            const stale = { ...IMAGE_OFF, image: 'api', effective: { image: true, music: false }, _status: 200 };
            return new Promise((resolve) => { releaseGet = () => resolve(stale); });
        }
        return orig.requestJson(url, opts);
    } };
    h.curtain._debug.toggleSourcesPanel(true);       // starts a fresh read
    await h.curtain.setSources({ image: false });    // the save answers first
    assert.equal(h.curtain.state().sources, true);
    releaseGet();
    await settle();
    const panel = h.byId['neko-gal-sources'];
    const box = panel.children[0].children[0];
    assert.equal(box.checked, false, 'the switch stays off after the late read');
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

test('a cache-only miss forgets the line, so it can still be drawn once images are on', async () => {
    const sent = [];
    const h = imageOffWithCg((body) => {
        sent.push(body);
        return Promise.resolve(body.cache_only ? { ok: false, reason: 'source_disabled', _status: 409 }
            : { ok: true, cached: true, result: { cg: { url: '/cg-new.png' } }, _status: 200 });
    });
    h.stage(snapshot());
    await settle();
    // The same line again (a replay): a different index, so it is not taken for a duplicate event.
    const line = (index) => ({ kind: 'line', type: 'narration', revision: 2, index, text: '她牵起你的手，眼泪掉了下来。' });
    h.stage(line(0));
    await settle();
    assert.equal(sent.length, 1);
    await h.curtain.setSources({ image: true });
    h.stage(line(1));
    await settle();
    assert.equal(sent.length, 2, 'the same line is asked for again');
    assert.equal(sent[1].cache_only, undefined, 'now as a real request');
    h.stage({ kind: 'end', reason: 't' });
});

test('after 8 drawn illustrations a show still shows cached ones (cache-only), and draws no more', async () => {
    const IMAGE_ON = { ...IMAGE_OFF, image: 'api', effective: { image: true, music: false } };
    const sent = [];
    const h = createHost({ sources: IMAGE_ON });
    const orig = h.window.nekoTheaterTransport;
    h.window.nekoTheaterTransport = { requestJson(url, opts) {
        if (url === '/api/theater-numeric/stage/cg') {
            const body = opts && opts.body;
            sent.push(body);
            // Drawn requests are accepted and then fail (so the next line is free); the ninth is in the cache.
            return Promise.resolve(body.cache_only ? { ok: true, cached: true, result: { cg: { url: '/cg-old.png' } }, _status: 200 }
                : { ok: true, cached: false, media_id: 'cg-' + sent.length, _status: 202 });
        }
        if (url.indexOf('/api/theater-numeric/stage/media/cg-') === 0) return Promise.resolve({ ok: true, state: 'failed', result: null, _status: 200 });
        return orig.requestJson(url, opts);
    } };
    h.stage(snapshot());
    await settle();
    for (let i = 0; i < 9; i += 1) {
        h.stage({ kind: 'line', type: 'dialogue', text: i + '号：她牵起你的手。' });
        await settle();
    }
    assert.equal(sent.length, 9);
    assert.ok(sent.slice(0, 8).every((b) => b.cache_only === undefined), 'eight real requests');
    assert.equal(sent[8].cache_only, true, 'the ninth only asks the cache');
    assert.equal(h.curtain.state().cgCount, 8);
    assert.equal(h.body.classList.contains('neko-gal-cg-full'), true, 'the cached one is shown');
    h.stage({ kind: 'end', reason: 't' });
});


test('a cache hit with images on does not use up the drawing cap', async () => {
    const IMAGE_ON = { ...IMAGE_OFF, image: 'api', effective: { image: true, music: false } };
    const h = createHost({ sources: IMAGE_ON });
    h.stage(snapshot());
    await settle();
    h.stage({ kind: 'line', type: 'dialogue', text: '她牵起你的手。' });   // the default fake answers cached
    await settle();
    assert.equal(h.curtain.state().cgCount, 0);
    h.stage({ kind: 'end', reason: 't' });
});

test('an illustration given up while drawn stops being polled', async () => {
    const IMAGE_ON = { ...IMAGE_OFF, image: 'api', effective: { image: true, music: false } };
    let polls = 0;
    const h = createHost({ sources: IMAGE_ON });
    const orig = h.window.nekoTheaterTransport;
    h.window.nekoTheaterTransport = { requestJson(url, opts) {
        if (url === '/api/theater-numeric/stage/cg') return Promise.resolve({ ok: true, cached: false, media_id: 'cg-1', _status: 202 });
        if (url === '/api/theater-numeric/stage/media/cg-1') { polls += 1; return Promise.resolve({ ok: true, state: 'cg', result: {}, _status: 200 }); }
        return orig.requestJson(url, opts);
    } };
    h.stage(snapshot());
    await settle();
    h.stage({ kind: 'line', type: 'dialogue', text: '她牵起你的手。' });
    await settle();
    assert.ok(polls >= 1);
    h.stage({ kind: 'end', reason: 't' });
    await settle();
    const after = polls;
    await settle();
    assert.ok(polls <= after + 1, 'polling stops once the show ended');
});

test('an end request belongs to the show it was asked for', async () => {
    const h = createHost({ sources: IMAGE_OFF, confirmAnswer: true });
    let resolveConfirm = null;
    h.window.showConfirm = () => new Promise((r) => { resolveConfirm = r; });
    const ends = [];
    // A runtime that cannot name its session: only the curtain's own check protects show b.
    h.window.nekoTheaterRuntime = { isActive: () => true, requestEnd: (o) => ends.push(o) };
    h.stage(snapshot('a'));
    await settle();
    h.curtain.requestEnd();                 // asked about show a
    h.stage(snapshot('b'));                 // show b replaces it while the dialog is open
    await settle();
    resolveConfirm(true);
    await settle();
    assert.deepEqual(ends, [], 'b is not ended by the answer about a');
});

test("another session's end does not close this show; an end without a session still does", async () => {
    const h = createHost({ sources: IMAGE_OFF, confirmAnswer: false });
    h.stage(snapshot('a'));
    await settle();
    h.stage({ kind: 'end', reason: 'x', sessionId: 'other' });
    assert.equal(h.curtain.state().active, true);
    h.stage({ kind: 'end', reason: 'y', sessionId: 'a' });
    assert.equal(h.curtain.state().active, false);
});

test('a track that shares no words with the scene is a stand-in: new music is still asked for', async () => {
    const MUSIC_ON = { ok: true, image: 'off', music: 'plugin', status: { image: { available: false }, music: { available: true } }, effective: { image: false, music: true } };
    const h = createHost({ sources: MUSIC_ON, library: [{ text: 'zzzz', bgm: { url: '/other.ogg', mood: '' } }] });
    h.stage(snapshot());
    await settle();
    assert.equal(h.curtain.state().bgm, '/other.ogg', 'plays while nothing else does');
    assert.ok(h.requests.some((r) => r.method === 'POST' && r.url === '/api/theater-numeric/stage/media' && r.body.want.includes('bgm')));
    h.stage({ kind: 'end', reason: 't' });
});

test('a background that failed to load can be asked for again', async () => {
    const h = createHost({ sources: IMAGE_OFF, confirmAnswer: false, badImages: ['/bad.jpg'] });
    h.stage(snapshot());
    await settle();
    h.curtain._debug.setBg('/bad.jpg');
    await settle();
    assert.notEqual(h.curtain.state().bg, '/bad.jpg', 'the failed picture is forgotten');
    h.stage({ kind: 'end', reason: 't' });
});

test('a drawing slot is taken when the request is sent, so an in-flight one cannot let a ninth through', async () => {
    const IMAGE_ON = { ...IMAGE_OFF, image: 'api', effective: { image: true, music: false } };
    const sent = [];
    const h = createHost({ sources: IMAGE_ON });
    const orig = h.window.nekoTheaterTransport;
    h.window.nekoTheaterTransport = { requestJson(url, opts) {
        if (url === '/api/theater-numeric/stage/cg') { sent.push(opts.body); return new Promise(() => {}); }   // never answers
        return orig.requestJson(url, opts);
    } };
    h.stage(snapshot());
    await settle();
    let n = 0;
    for (let i = 0; i < 9; i += 1) {
        h.stage({ kind: 'line', type: 'dialogue', revision: 9, index: n++, text: i + '号：她牵起你的手。' });
        // Seven short lines give the unanswered request up (hideCg) and free the next one.
        for (let k = 0; k < 7; k += 1) h.stage({ kind: 'line', type: 'dialogue', revision: 9, index: n++, text: '嗯' + k });
        await settle();
    }
    assert.equal(sent.length, 9);
    assert.ok(sent.slice(0, 8).every((b) => b.cache_only === undefined));
    assert.equal(sent[8].cache_only, true, 'the ninth only asks the cache');
    h.stage({ kind: 'end', reason: 't' });
});

test("an answer for the previous show's illustration does not touch the next show's count", async () => {
    const IMAGE_ON = { ...IMAGE_OFF, image: 'api', effective: { image: true, music: false } };
    const answers = [];
    const h = createHost({ sources: IMAGE_ON });
    const orig = h.window.nekoTheaterTransport;
    h.window.nekoTheaterTransport = { requestJson(url, opts) {
        if (url === '/api/theater-numeric/stage/cg') return new Promise((r) => answers.push(r));
        return orig.requestJson(url, opts);
    } };
    h.stage(snapshot('a'));
    await settle();
    h.stage({ kind: 'line', type: 'dialogue', text: '她牵起你的手。' });   // show a reserves a slot
    await settle();
    h.stage({ kind: 'end', reason: 't', sessionId: 'a' });
    h.stage(snapshot('b'));
    await settle();
    h.stage({ kind: 'line', type: 'dialogue', text: '他牵起我的手。' });   // show b reserves its own
    await settle();
    assert.equal(h.curtain.state().cgCount, 1);
    answers[0]({ ok: true, cached: true, result: { cg: { url: '/a.png' } }, _status: 200 });   // a's late cache hit
    await settle();
    assert.equal(h.curtain.state().cgCount, 1, "a's slot is not given back out of b's count");
    h.stage({ kind: 'end', reason: 't' });
});

test('a 503 while polling is retried; only a job that is gone ends the wait', async () => {
    const MUSIC_ONLY = { ok: true, image: 'off', music: 'plugin', status: { image: { available: false }, music: { available: true } }, effective: { image: false, music: true } };
    let polls = 0;
    const h = createHost({
        sources: MUSIC_ONLY,
        mediaJob: () => { polls += 1; return polls < 3 ? { ok: false, reason: 'stage_unavailable', _status: 503 }
            : { ok: true, state: 'done', result: { bgm: { url: '/after-restart.ogg' } } }; },
    });
    h.stage(snapshot());
    for (let i = 0; i < 20 && h.curtain.state().bgm !== '/after-restart.ogg'; i += 1) await settle();
    assert.equal(h.curtain.state().bgm, '/after-restart.ogg');
    h.stage({ kind: 'end', reason: 't' });
});

test('a drawing slot is kept after an unreadable answer, and given back after an explicit refusal', async () => {
    const IMAGE_ON = { ...IMAGE_OFF, image: 'api', effective: { image: true, music: false } };
    const replies = [{ _status: 502 }, { ok: false, reason: 'source_disabled', _status: 409 }];
    const h = createHost({ sources: IMAGE_ON });
    const orig = h.window.nekoTheaterTransport;
    h.window.nekoTheaterTransport = { requestJson(url, opts) {
        if (url === '/api/theater-numeric/stage/cg') return Promise.resolve(replies.shift());
        return orig.requestJson(url, opts);
    } };
    h.stage(snapshot());
    await settle();
    h.stage({ kind: 'line', type: 'dialogue', revision: 3, index: 0, text: '她牵起你的手。' });
    await settle();
    assert.equal(h.curtain.state().cgCount, 1, 'a job may exist behind an unreadable answer: the slot stays taken');
    h.stage({ kind: 'line', type: 'dialogue', revision: 3, index: 1, text: '他牵起我的手。' });
    await settle();
    assert.equal(h.curtain.state().cgCount, 1, 'the refused request gave its slot back');
    h.stage({ kind: 'end', reason: 't' });
});

test('the description labels alone do not make a cached track a match', async () => {
    const MUSIC_ON = { ok: true, image: 'off', music: 'plugin', status: { image: { available: false }, music: { available: true } }, effective: { image: false, music: true } };
    // A warm classroom track; the new scene shares only the labels (地点 / 时间 / 氛围) with it.
    const h = createHost({ sources: MUSIC_ON, library: [{ text: '地点：教室；时间：下午；氛围：温暖', bgm: { url: '/warm.ogg', mood: '温暖日常' } }] });
    h.stage({ kind: 'snapshot', storyId: 's1', sessionId: 'a', revision: 1, scene: { summary: '深夜的车站，紧张' } });
    await settle();
    assert.ok(h.requests.some((r) => r.method === 'POST' && r.url === '/api/theater-numeric/stage/media' && r.body.want.includes('bgm')),
        'new music is asked for');
    h.stage({ kind: 'end', reason: 't' });
});

test('a network error after the request may have reached the backend keeps the drawing slot', async () => {
    const IMAGE_ON = { ...IMAGE_OFF, image: 'api', effective: { image: true, music: false } };
    const h = createHost({ sources: IMAGE_ON });
    const orig = h.window.nekoTheaterTransport;
    h.window.nekoTheaterTransport = { requestJson(url, opts) {
        if (url === '/api/theater-numeric/stage/cg') return Promise.reject(new Error('network'));   // the job may exist
        return orig.requestJson(url, opts);
    } };
    h.stage(snapshot());
    await settle();
    h.stage({ kind: 'line', type: 'dialogue', text: '她牵起你的手。' });
    await settle();
    assert.equal(h.curtain.state().cgCount, 1);
    assert.equal(h.curtain.state().cg, null, 'the illustration is given up, the slot is not');
    h.stage({ kind: 'end', reason: 't' });
});

test("a home page pinned to one character ignores another character's show", async () => {
    const h = createHost({ sources: IMAGE_OFF, confirmAnswer: false });
    h.window.explicitPageCharacterName = () => 'Alice';
    h.stage({ kind: 'snapshot', storyId: 's1', sessionId: 'bob-1', catgirlName: 'Bob', revision: 1, scene: { summary: '教室' } });
    await settle();
    assert.equal(h.curtain.state().active, false, "Bob's show does not open Alice's curtain");
    h.stage({ kind: 'performance', sessionId: 'bob-1', revision: 2, groups: [{ type: 'narration', text: '车站' }] });
    await settle();
    assert.equal(h.curtain.state().active, false, 'nor do its later messages');
    h.stage({ kind: 'snapshot', storyId: 's2', sessionId: 'alice-1', catgirlName: 'Alice', revision: 1, scene: { summary: '教室' } });
    await settle();
    assert.equal(h.curtain.state().active, true, "Alice's own show does");
    h.stage({ kind: 'end', reason: 't', sessionId: 'alice-1' });
});

test("a pinned page does not keep another show's waiting marker for its own next show", async () => {
    const h = createHost({ sources: IMAGE_OFF, confirmAnswer: false });
    h.window.explicitPageCharacterName = () => 'Alice';
    // Bob's show is waiting for a click; this page never opened for it (no snapshot, no name).
    h.stage({ kind: 'waiting', on: true, sessionId: 'bob-1' });
    assert.equal(h.body.classList.contains('neko-gal-waiting'), false, 'no curtain up: no marker');
    // A marker left over by any other path is cleared when a show starts.
    h.body.classList.add('neko-gal-waiting');
    h.stage({ kind: 'snapshot', storyId: 's2', sessionId: 'alice-1', catgirlName: 'Alice', revision: 1, scene: { summary: '教室' } });
    await settle();
    assert.equal(h.curtain.state().active, true);
    assert.equal(h.body.classList.contains('neko-gal-waiting'), false, "Alice's show waits for its own 'waiting'");
    h.stage({ kind: 'waiting', on: true, sessionId: 'alice-1' });
    assert.equal(h.body.classList.contains('neko-gal-waiting'), true);
    h.stage({ kind: 'end', reason: 't', sessionId: 'alice-1' });
});

test('a page that missed the snapshot learns the show from its performance, and never sends an unnamed click', async () => {
    const h = createHost({ sources: IMAGE_OFF, confirmAnswer: false });
    // Opened mid-show: the first message is a performance.
    h.stage({ kind: 'performance', storyId: 's1', sessionId: 'bob-1', catgirlName: 'Bob', revision: 3,
              groups: [{ type: 'narration', text: '车站' }] });
    await settle();
    assert.equal(h.curtain.state().active, true);
    assert.equal(h.curtain.state().sessionId, 'bob-1');
    h.clickBox();
    assert.deepEqual(h.channelPosts.filter((m) => m.kind === 'advance').map((m) => m.sessionId), ['bob-1']);
    // Another session's end leaves it up; its own closes it.
    h.stage({ kind: 'end', reason: 't', sessionId: 'alice-1' });
    assert.equal(h.curtain.state().active, true);
    h.stage({ kind: 'end', reason: 't', sessionId: 'bob-1' });
    assert.equal(h.curtain.state().active, false);
    // A show whose messages name no session: a click would reach every theater window, so none is sent.
    h.stage({ kind: 'performance', revision: 1, groups: [{ type: 'narration', text: '教室' }] });
    await settle();
    assert.equal(h.curtain.state().active, true);
    h.clickBox();
    assert.equal(h.channelPosts.filter((m) => m.kind === 'advance').length, 1, 'no unnamed advance');
    h.stage({ kind: 'end', reason: 't' });
});

test("the curtain keeps the running show's begin and latest scene for a staging module that loads late", async () => {
    const h = createHost({ sources: IMAGE_OFF, confirmAnswer: false });
    assert.equal(h.curtain.stageReplay().length, 0, 'no show: nothing');
    h.stage(Object.assign(snapshot('a'), { userLaunch: true }));
    await settle();
    const replay = JSON.parse(JSON.stringify(h.curtain.stageReplay()));
    assert.deepEqual(replay[0], { kind: 'begin', live2d: true, userLaunch: true });
    assert.equal(replay[1].kind, 'scene');
    assert.deepEqual(replay[1].scene, JSON.parse(JSON.stringify(h.stageEvents.filter((e) => e.kind === 'scene').pop().scene)));
    assert.equal(replay[0].onStage, undefined, 'no line yet: she enters with the first one');
    h.stage({ kind: 'line', sessionId: 'a', type: 'narration', text: '放学后。' });
    assert.equal(h.curtain.stageReplay()[0].onStage, undefined, 'narration does not bring her in');
    h.stage({ kind: 'line', sessionId: 'a', type: 'dialogue', text: '你来了。' });
    assert.equal(h.curtain.stageReplay()[0].onStage, true, 'a dialogue line did');
    // Still known after more narration than the curtain keeps lines for.
    for (let i = 0; i < 45; i += 1) h.stage({ kind: 'line', sessionId: 'a', type: 'narration', text: '雨还在下，第' + i + '段。' });
    assert.equal(h.curtain.stageReplay()[0].onStage, true, 'after 45 narration lines');
    h.stage({ kind: 'end', reason: 't', sessionId: 'a' });
    assert.equal(h.curtain.stageReplay().length, 0, 'cleared with the show');
});

test('a scene in another place takes her off stage for the replay, as stage.js does; the same place does not', async () => {
    const h = createHost({ sources: IMAGE_OFF, confirmAnswer: false, director: true });
    h.stage(Object.assign(snapshot('a'), { scene: { summary: '放学后的教室，夕阳' } }));
    await settle();
    h.stage({ kind: 'line', sessionId: 'a', type: 'dialogue', text: '你来了。' });
    assert.equal(h.curtain.stageReplay()[0].onStage, true);
    // Same place, later: she stays.
    h.stage({ kind: 'performance', sessionId: 'a', revision: 2, scene: { summary: '教室里，天黑了', chapter: 'c2' }, groups: [] });
    await settle();
    assert.equal(h.curtain.stageReplay()[0].onStage, true, 'same place: still on stage');
    // Another place: stage.js would send her off; narration alone does not bring her back.
    h.stage({ kind: 'performance', sessionId: 'a', revision: 3, scene: { summary: '雨夜的车站', chapter: 'c3' }, groups: [] });
    await settle();
    h.stage({ kind: 'line', sessionId: 'a', type: 'narration', text: '雨还在下。' });
    assert.equal(h.curtain.stageReplay()[0].onStage, undefined, 'another place: off stage');
    h.stage({ kind: 'line', sessionId: 'a', type: 'dialogue', text: '等很久了吗？' });
    assert.equal(h.curtain.stageReplay()[0].onStage, true, 'the next dialogue brings her back');
    h.stage({ kind: 'end', reason: 't', sessionId: 'a' });
});

test("with the page's own theater on another show, the curtain's choices go to the show on the curtain", async () => {
    const h = createHost({ sources: IMAGE_OFF, confirmAnswer: false });
    const local = [];
    let runtimeSession = 'b';
    h.window.nekoTheaterRuntime = { isActive: () => true, getState: () => ({ sessionId: runtimeSession }) };
    h.window.addEventListener('neko:gal-stage-input', (ev) => local.push(ev.detail));
    h.stage(snapshot('b'));
    await settle();
    const choose = () => h.byId['neko-gal-choices'].children[0].fire('click');
    h.stage({ kind: 'choices', sessionId: 'b', options: ['left'] });
    choose();
    assert.deepEqual(local.map((m) => [m.kind, m.sessionId]), [['choose', 'b']], 'its own show: the page event');
    // This page's theater moves on to show A while the curtain stays on B (another window's show).
    runtimeSession = 'a';
    h.stage({ kind: 'choices', sessionId: 'b', options: ['right'] });
    choose();
    assert.equal(local.length, 1, 'not handed to the runtime that would drop it');
    // A runtime with no session yet does not take a named input of the show on the curtain either.
    runtimeSession = '';
    h.stage({ kind: 'choices', sessionId: 'b', options: ['up'] });
    choose();
    assert.equal(local.length, 1);
    assert.deepEqual(h.channelPosts.filter((m) => m.kind === 'choose').map((m) => [m.text, m.sessionId]), [['right', 'b'], ['up', 'b']]);
    h.stage({ kind: 'end', reason: 't', sessionId: 'b' });
});

test('quick source writes go one at a time, and a failed last write reads back what the server holds', async () => {
    const held = [];
    const h = createHost({ sources: IMAGE_OFF, confirmAnswer: false, heldPosts: held });
    await h.curtain.setSources({});   // nothing to write: just loads the stored state
    const first = h.curtain.setSources({ image: true });
    const second = h.curtain.setSources({ music: true });
    await settle();
    assert.equal(held.length, 1, 'the second write waits for the first');
    held[0].ok();
    await first;
    await settle();
    assert.equal(held.length, 2, 'then it is sent');
    assert.deepEqual(JSON.parse(JSON.stringify(held[1].body)), { music: 'plugin' });
    held[1].ok();
    await second;
    let now = JSON.parse(JSON.stringify(await h.curtain.setSources({})));
    assert.equal(now.image, 'api');
    assert.equal(now.music, 'plugin');
    // Images off (stored, but its answer is lost), then music off (fails): the panel shows what
    // the server holds.
    const third = h.curtain.setSources({ image: false });
    const fourth = h.curtain.setSources({ music: false });
    await settle();
    held[2].lost();
    assert.notEqual(await third, null, 'not the last write: the next one settles the state');
    await settle();
    held[3].fail();
    assert.equal(await fourth, null, 'the failed write reports its failure');
    now = JSON.parse(JSON.stringify(await h.curtain.setSources({})));
    assert.equal(now.image, 'off', 'the earlier write that landed is shown');
    assert.equal(now.music, 'plugin', 'the failed one changed nothing');
});

test('a show seen while the curtain was off leaves no session behind', async () => {
    const h = createHost({ sources: IMAGE_OFF, confirmAnswer: false });
    const store = {};
    h.window.localStorage = { getItem: (k) => (k in store ? store[k] : null), setItem: (k, v) => { store[k] = String(v); } };
    h.curtain.setEnabled(false);
    h.stage({ kind: 'performance', storyId: 's1', sessionId: 'a', revision: 1, groups: [{ type: 'narration', text: '车站' }] });
    await settle();
    assert.equal(h.curtain.state().active, false);
    assert.equal(h.curtain.state().sessionId, '', 'nothing started: no session kept');
    // Switched on in the middle of show B (no snapshot): B's next message opens it.
    h.curtain.setEnabled(true);
    h.stage({ kind: 'performance', storyId: 's2', sessionId: 'b', revision: 4, groups: [{ type: 'narration', text: '教室' }] });
    await settle();
    assert.equal(h.curtain.state().active, true);
    assert.equal(h.curtain.state().sessionId, 'b');
    h.stage({ kind: 'end', reason: 't', sessionId: 'b' });
});

test('a click on the box in the pet window goes to the theater also while the line is still typing', async () => {
    // Desktop: the theater runs in the chat window, so the click has to travel. Before 'waiting'
    // (the line still typing or playing) the runtime speeds the text up, as in its own page.
    const h = createHost({ sources: IMAGE_OFF, confirmAnswer: false });
    h.stage(snapshot('a'));
    await settle();
    assert.equal(h.body.classList.contains('neko-gal-waiting'), false);
    h.clickBox();
    const advances = h.channelPosts.filter((m) => m.kind === 'advance');
    assert.equal(advances.length, 1, 'one click, one advance');
    assert.equal(advances[0].sessionId, 'a');
    h.stage({ kind: 'end', reason: 't', sessionId: 'a' });
    h.clickBox();
    assert.equal(h.channelPosts.filter((m) => m.kind === 'advance').length, 1, 'no show: nothing sent');
});

test("a pinned home page opened in the middle of another character's show does not take it over", async () => {
    // It missed Bob's snapshot (reload or late open): his next performance alone must not open it.
    const h = createHost({ sources: IMAGE_OFF, confirmAnswer: false });
    h.window.explicitPageCharacterName = () => 'Alice';
    h.stage({ kind: 'performance', storyId: 's1', sessionId: 'bob-1', catgirlName: 'Bob', revision: 3,
              scene: { summary: '车站' }, groups: [{ type: 'narration', text: '车站' }] });
    await settle();
    assert.equal(h.curtain.state().active, false, "Bob's performance does not open Alice's curtain");
    h.stage({ kind: 'line', sessionId: 'bob-1', type: 'narration', text: '车站' });
    await settle();
    assert.equal(h.curtain.state().active, false);
    h.stage({ kind: 'snapshot', storyId: 's2', sessionId: 'alice-1', catgirlName: 'Alice', revision: 1, scene: { summary: '教室' } });
    await settle();
    assert.equal(h.curtain.state().active, true, "Alice's own show still does");
    h.stage({ kind: 'end', reason: 't', sessionId: 'alice-1' });
});
