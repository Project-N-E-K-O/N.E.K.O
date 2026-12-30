'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { JSDOM } = require('jsdom');

const folder = join(__dirname, '../../static/tutorial/yui15');
const read = file => readFileSync(join(folder, file), 'utf8');
const rect = (left, top, width, height) => ({ left, top, right: left + width, bottom: top + height, width, height });
function clearOf(a, b) {
    assert.ok(a.right <= b.left || a.left >= b.right || a.top >= b.bottom || a.bottom <= b.top,
        'overlap ' + JSON.stringify({ a, b }));
}

function fixture(t, { width = 1360, height = 790, reduced = false } = {}) {
    const dom = new JSDOM('<body><div id="live2d-container"><canvas></canvas></div></body>',
        { url: 'http://localhost/', runScripts: 'outside-only' });
    const w = dom.window, doc = w.document;
    const controller = new w.AbortController();
    t.after(() => {
        controller.abort();
        // End the chat adapter's observers before JSDOM discards document.
        w.dispatchEvent(new w.Event('pagehide'));
        w.close();
    });
    Object.defineProperty(doc, 'currentScript', { value: { src: '/static/tutorial/yui15/scene.js?v=45' } });
    const pending = new Map();
    let now = 0, serial = 0;
    w.innerWidth = width;
    w.innerHeight = height;
    w.matchMedia = () => ({ matches: reduced });
    w.performance.now = () => now;
    w.requestAnimationFrame = fn => { pending.set(++serial, fn); return serial; };
    w.cancelAnimationFrame = id => pending.delete(id);
    function tick(ms = 16) {
        now += ms;
        for (const [id, fn] of [...pending]) if (pending.delete(id)) fn(now);
    }
    const canvas = doc.querySelector('canvas');
    canvas.getBoundingClientRect = () => rect(0, 0, width, height);
    const head = rect(630, 130, 100, 100);
    w.live2dManager = {
        currentModel: {},
        pixi_app: { view: canvas, renderer: { screen: { width, height } } },
        getBubbleAnchorGeometryInfo: () => ({ bubbleHeadRect: head })
    };
    w.eval(read('scene.js'));
    return { w, doc, scene: w.Yui15Scene, controller, head, canvas, pending, tick };
}

test('the room fades from its actual opacity without exposing desktop clicks early', async t => {
    const {w, doc, controller, scene} = fixture(t);
    Object.defineProperty(doc, 'hidden', {value: false});
    w.nekoChatSurfaceProtocol = {};
    const img = scene.room(controller.signal);
    img.style.opacity = '.71';
    let done, options;
    img.animate = (frames, timing) => {
        options = {frames, timing};
        return {finished: new Promise(resolve => { done = resolve; })};
    };
    const exit = scene.leave(img, 560, controller.signal);
    assert.equal(options.frames[0].opacity, '0.71');
    assert.equal(options.frames[1].opacity, 0);
    assert.equal(options.timing.duration, 560);
    assert.equal(options.timing.fill, 'forwards');
    assert.ok(doc.querySelector('.y15-room-input'));
    done();
    await exit;
    assert.ok(doc.querySelector('.y15-room-input'));
    controller.abort();
    assert.equal(doc.querySelector('.y15-room-input,.y15-room'), null);
});

test('reduced motion, a missing room or a suspended desktop never delays teardown', async t => {
    for (const mode of ['reduced', 'hidden', 'missing', 'cancelled', 'stalled']) {
        const {w, doc, controller, scene} = fixture(t, {reduced: mode === 'reduced'});
        Object.defineProperty(doc, 'hidden', {value: mode === 'hidden'});
        const image = scene.room(controller.signal);
        let pending, paints = 0;
        w.setTimeout = (fn, ms) => { assert.ok(ms <= 700); pending = fn; return 42; };
        w.clearTimeout = id => { assert.equal(id, 42); pending = undefined; };
        image.animate = () => {
            paints++;
            return {finished: new Promise(() => {})};
        };
        const exit = scene.leave(mode === 'missing' ? null : image, 560, controller.signal);
        if (mode === 'cancelled') controller.abort();
        if (mode === 'stalled') pending();
        await exit;
        assert.equal(paints, ['cancelled','stalled'].includes(mode) ? 1 : 0, mode);
        assert.equal(pending, undefined, mode);
    }
});

// JSDOM has no layout engine. Use native one/two-line measurements and let
// the production width budget choose which measurement the follow loop sees.
function follow(f, natural = 290, single = 43, wrapped = 70, text = '…') {
    const el = f.doc.createElement('div');
    el.className = 'y15-caption';
    el.textContent = text;
    f.doc.body.append(el);
    Object.defineProperties(el, {
        offsetWidth: { get() {
            const px = el.style.maxWidth.match(/([\d.]+)px/);
            return px ? Math.min(natural, Number(px[1])) : natural;
        } },
        offsetHeight: { get() { return el.offsetWidth < natural ? wrapped : single; } }
    });
    function bounds() {
        const values = el.style.transform.match(/translate3d\((-?[\d.]+)px,\s*(-?[\d.]+)px,/);
        assert.ok(values, 'missing caption transform');
        return rect(Number(values[1]), Number(values[2]), el.offsetWidth, el.offsetHeight);
    }
    const update = f.scene.follow(el, f.controller.signal);
    update();
    return { el, update, bounds };
}

function lesson(f, card) {
    const { w, doc } = f;
    doc.head.appendChild(doc.createElement('style')).textContent = read('guide.css');
    w.ResizeObserver = class { observe() {} disconnect() {} };
    w.eval(read('view.js'));
    return w.Yui15View.create({
        day: 1, tr: key => key, signal: f.controller.signal, framing: { layout: { card } }
    });
}

function composer(f, visible) {
    f.w.NekoYui15Chat = { inputVisible: () => visible, obstacles: () => [] };
    return next => {
        visible = next;
        f.w.dispatchEvent(new f.w.Event('yui15-chat-geometry'));
    };
}

test('an input hides only the live caption, keeping instructions and the compact header intact', t => {
    const f = fixture(t), setInput = composer(f, true), view = lesson(f);
    const caption = view.layer.querySelector('.y15-caption');
    const body = view.panel.querySelector('.nk-popup__body');
    const compact = () => f.w.getComputedStyle(body).display === 'none';
    view.paint('', '');
    view.sub('First');
    assert.ok(caption.hidden && compact());
    f.tick();
    assert.equal(f.pending.size, 0);
    setInput(false);
    assert.equal(caption.hidden, false, 'no extra frame needed');
    assert.equal(caption.textContent, 'First');
    assert.ok(compact());
    setInput(true);
    assert.ok(caption.hidden && compact());
    view.sub('Second');
    assert.ok(caption.hidden);
    view.paint('feed', 'Offer candy');
    const skip = view.action('skip-step', () => {});
    assert.ok(!compact() && skip.isConnected);
    setInput(false);
    assert.equal(caption.textContent, 'Second');
    assert.ok(!caption.hidden && skip.isConnected);
    setInput(true);
    view.sub('');
    setInput(false);
    assert.ok(caption.hidden && !caption.textContent);
    assert.equal(view.panel.querySelector('h2').textContent, 'Offer candy');
    view.paint('', '');
    assert.ok(compact(), 'silent gaps have no blank instruction body');
    f.controller.abort();
    setInput(false);
    assert.equal(f.pending.size, 0);
});

test('the web adapter hides captions with either a wide capsule or a draft, never with just a bubble', async t => {
    const f = fixture(t), { w, doc } = f;
    doc.body.insertAdjacentHTML('beforeend',
        '<div id="react-chat-window-overlay"><div id="react-chat-window-shell" data-chat-surface-mode="compact">' +
        '<div id="react-chat-window-root"><div class="compact-chat-surface-frame">Message</div>' +
        '<textarea readonly class="composer-input">Draft</textarea></div></div></div>');
    const frame = doc.querySelector('.compact-chat-surface-frame');
    const field = doc.querySelector('textarea');
    const shell = doc.getElementById('react-chat-window-shell');
    frame.getBoundingClientRect = () => rect(220, 502, 420, 96);
    field.getBoundingClientRect = () => rect(240, 566, 360, 28);
    w.reactChatWindowHost = { getChatSurfaceMode: () => shell.dataset.chatSurfaceMode };
    w.eval(read('chat.js'));
    w.dispatchEvent(new w.CustomEvent('neko:tutorial-started', {detail: {yui15: true, day: 1}}));
    const {el} = follow(f);
    assert.equal(el.hidden, true, 'a locked practice draft is still visible');
    field.hidden = true;
    await Promise.resolve();
    assert.equal(el.hidden, true, 'the wide bar is still painted without its textarea');
    frame.className = 'compact-export-history-bubble';
    await Promise.resolve();
    assert.equal(el.hidden, false, 'a bubble alone should not hide a caption');
    shell.dataset.chatSurfaceMode = 'minimized';
    field.hidden = false;
    await Promise.resolve();
    assert.equal(el.hidden, false);
    shell.dataset.chatSurfaceMode = 'compact';
    await Promise.resolve();
    assert.equal(el.hidden, true);
    assert.equal(f.pending.size, 0);
    assert.equal(frame.textContent, 'Message');
    assert.equal(field.value, 'Draft');
    assert.equal(field.readOnly, true);
});

test('the seated speaker follows the same visibility rule across cue changes and a cancelled question', t => {
    const f = fixture(t), { w, doc } = f;
    const setInput = composer(f, false);
    w.eval(read('sofa.js'));
    w.Yui15Sofa = { ...w.Yui15Sofa, create: () => ({canvas: doc.createElement('canvas'), draw() {}, destroy() {}}) };
    w.eval(read('seat.js'));
    const seat = w.Yui15Seat.create({signal: f.controller.signal}, 'en');
    const line = new w.AbortController();
    const tick = seat.begin('0-1601', {duration: 2, cues: [[0, 'First'], [1, 'Second']]}, line.signal);
    const caption = doc.querySelector('.y15-seat-caption');
    tick(0);
    assert.equal(caption.hidden, false);
    setInput(true);
    assert.equal(f.pending.size, 0);
    tick(1.1);
    assert.equal(caption.hidden, true);
    setInput(false);
    assert.equal(caption.textContent, 'Second');
    assert.equal(caption.hidden, false);
    setInput(true);
    line.abort();
    setInput(false);
    tick(1.4);
    assert.ok(caption.hidden && !caption.textContent);
    assert.equal(f.pending.size, 0);
});

test('a clear caption sits on the chest and avoids a task row inside a zero-size HUD', t => {
    const f = fixture(t, {reduced: true});
    Object.assign(f.head, rect(530, 50, 300, 300));
    const {bounds} = follow(f);
    const resting = bounds();
    assert.equal(resting.top, Math.round(f.head.bottom + .145 * f.head.height));
    assert.equal((resting.left + resting.right) / 2, 680);
    const host = f.doc.body.appendChild(f.doc.createElement('div'));
    host.className = 'yui15-d06-practice';
    const row = host.appendChild(f.doc.createElement('div'));
    row.className = 'nkh-row';
    row.getBoundingClientRect = () => resting;
    f.tick(130);
    clearOf(bounds(), resting);
    clearOf(bounds(), f.head);
});

test('a framed card holds its centre across widths and moves just enough for a real operation', t => {
    const f = fixture(t, {width: 1920, height: 1080});
    const { w, doc } = f;
    const card = {x: .719, y: .165};
    Object.assign(f.head, rect(890, 225, 210, 215));
    // The dress can extend below the card. The head and actual targets cannot.
    w.live2dManager.getModelScreenBounds = () => ({centerX: 1280});
    const view = lesson(f, card);
    let width = 388;
    Object.defineProperties(view.panel, {offsetWidth: {get: () => width}, offsetHeight: {value: 228}});
    const panel = () => rect(parseFloat(view.panel.style.left), parseFloat(view.panel.style.top), width, 228);
    view.paint('feed', 'Offer candy');
    f.tick();
    assert.deepEqual(panel(), rect(1186, 178, 388, 228));
    width = 266;
    view.move();
    f.tick();
    assert.deepEqual(panel(), rect(1247, 178, 266, 228));
    const host = doc.createElement('div');
    host.className = 'yui15-d06-practice';
    const row = host.appendChild(doc.createElement('div'));
    row.className = 'nkh-row';
    const operation = rect(1320, 370, 120, 50);
    row.getBoundingClientRect = () => operation;
    const remove = view.prop(host);
    f.tick();
    const clear = panel();
    clearOf(clear, operation);
    assert.equal(clear.left, 1247);
    assert.ok(clear.top >= 120 && clear.top < 178);
    remove();
    f.tick();
    assert.deepEqual(panel(), clear, 'the same step stays put when the menu closes');
    card.x = .36;
    view.move();
    f.tick();
    assert.equal(panel().left, Math.round(.36 * w.innerWidth - width / 2));
    const target = doc.body.appendChild(doc.createElement('button'));
    const box = panel();
    target.getBoundingClientRect = () => box;
    view.point(target);
    f.tick();
    clearOf(panel(), box);
    clearOf(panel(), f.head);
});

test('a peek caption stays by the visible cheek rather than the bottom of the reveal path', t => {
    const f = fixture(t, {width:1920, height:1080});
    const manager = f.w.live2dManager;
    manager.isLive2DPeekActive = () => true;
    for (const right of [true,false]) {
        manager.getLive2DPeekHostStageInfo = () => ({visibleBounds:rect(right ? 1566 : 0,99,354,956)});
        const head = rect(right ? 1800 : -26,405,146,160);
        manager.getHeadScreenRectInfo = () => ({rect:head});
        manager.getBubbleAnchorGeometryInfo = () => ({bubbleHeadRect:rect(right ? 1703 : 128,150,84,159)});
        const box = follow(f,258,56).bounds();
        clearOf(box,head);
        assert.ok(Math.abs((box.top + box.bottom) / 2 - 485) < 6);
        assert.ok(Math.abs(right ? box.right - head.left : box.left - head.right) < 40);
    }
});

test('the real return button is the speaker after the change of form', t => {
    const f = fixture(t);
    f.w.NekoYui15 = {day:4};
    f.w.live2dManager.currentModel.visible = false;
    const icon = f.doc.createElement('button');
    icon.id = 'live2d-btn-return';
    const cat = rect(1054,500,84,87);
    icon.getBoundingClientRect = () => cat;
    f.doc.body.append(icon);
    const box = follow(f,86).bounds();
    clearOf(box,cat);
    assert.ok(Math.abs((box.top + box.bottom) / 2 - 543) < 6);
    assert.ok(Math.abs(box.right - cat.left) < 36);
    icon.hidden = true;
    assert.equal(f.scene.actor(),null);
});

test('a desktop room owns temporary input regions only for its lifetime', t => {
    const { w, doc, scene, controller } = fixture(t);
    const host = doc.getElementById('live2d-container');
    w.nekoChatSurfaceProtocol = {};
    const image = scene.room(controller.signal);
    assert.equal(image.getAttribute('src'), '/static/assets/tutorial/yui15/morning.webp?v=45');
    assert.equal(image.getAttribute('aria-hidden'), 'true');
    assert.ok(doc.querySelector('.y15-room-input.neko-dialog'));
    assert.ok(host.matches('.neko-dialog.y15-room-host'));
    controller.abort();
    assert.equal(doc.querySelector('.y15-room,.y15-room-input,.y15-room-host,.neko-dialog'), null);
    assert.equal(scene.room(controller.signal), undefined);
    host.classList.add('neko-dialog');
    const owner = new w.AbortController();
    const failed = scene.room(owner.signal);
    failed.dispatchEvent(new w.Event('error'));
    owner.abort();
    assert.equal(doc.querySelector('.y15-room,.y15-room-input,.y15-room-host'), null);
    assert.ok(host.classList.contains('neko-dialog'), 'the host had its own input marker');
});

test('a late room image failure cannot detach the next desktop input owner', t => {
    for (const first of ['abort', 'error']) {
        const { w, doc, scene, controller } = fixture(t);
        w.nekoChatSurfaceProtocol = {};
        const old = new w.AbortController();
        const image = scene.room(old.signal);
        if (first === 'abort') old.abort();
        else image.dispatchEvent(new w.Event('error'));
        const active = scene.room(controller.signal);
        // Either ordering is possible for cancellation and an image error.
        if (first === 'abort') image.dispatchEvent(new w.Event('error'));
        else old.abort();
        assert.ok(active.isConnected);
        assert.equal(doc.querySelectorAll('.y15-room-input.neko-dialog').length, 1);
        assert.ok(doc.querySelector('#live2d-container.neko-dialog.y15-room-host'));
        controller.abort();
        assert.equal(doc.querySelector('.y15-room,.y15-room-input,.y15-room-host,.neko-dialog'), null);
    }
});

test('a hidden, retired or aborted caption has no pending frame; web rooms never claim native input', t => {
    const f = fixture(t);
    const image = f.scene.room(f.controller.signal);
    assert.equal(f.doc.querySelector('.y15-room-input,.y15-room-host'), null);
    const { el, update } = follow(f);
    update();
    assert.equal(f.pending.size, 1);
    el.hidden = true;
    update();
    assert.equal(f.pending.size, 0);
    el.hidden = false;
    update();
    el.remove();
    f.tick();
    assert.equal(f.pending.size, 0);
    f.doc.body.append(el);
    update();
    const stale = [...f.pending.values()][0];
    f.controller.abort();
    stale(100);
    update();
    assert.equal(f.pending.size, 0);
    assert.equal(image.isConnected, false);
});

test('project the last drawn Live2D frame through the canvas bounds, including a negative origin', t => {
    const { w, scene, canvas, head } = fixture(t, { width: 1360, height: 800 });
    canvas.getBoundingClientRect = () => rect(-120, 35, 680, 600);
    w.devicePixelRatio = 2;
    w.eval(read('../../live2d/live2d-presence-motion.js'));
    const identity = { a: 1, b: 0, c: 0, d: 1, tx: 0, ty: 0 };
    const manager = w.live2dManager;
    const model = manager.currentModel;
    const internal = model.internalModel = {
        drawingMatrix: { ...identity },
        draw() { return { ...this.drawingMatrix }; }
    };
    manager.pixi_app.renderer.globalUniforms = { uniforms: { projectionMatrix: identity } };
    manager.getHeadScreenRectInfo = () => ({ rect: head });
    manager.getModelScreenBounds = () => rect(520, 80, 320, 670);
    const camera = w.NekoLive2DPresenceMotion.create(manager);
    t.after(() => camera.destroy());
    const original = { left: 195, top: 132.5, right: 245, bottom: 207.5 };
    assert.deepEqual({ ...scene.actor() }, original);
    assert.ok(camera.apply({ near: 1, side: .6, bob: .2 }));
    assert.deepEqual({ ...scene.actor() }, original, 'pending camera has not painted yet');
    const drawn = internal.draw();
    assert.ok(drawn.a > 1);
    const x = p => -120 + (p * drawn.a + drawn.tx) / 2;
    const y = p => 35 + (p * drawn.d + drawn.ty) * .75;
    assert.deepEqual({ ...scene.actor() }, {
        left: x(head.left), top: y(head.top), right: x(head.right), bottom: y(head.bottom)
    });
    assert.deepEqual(internal.drawingMatrix, identity);
    canvas.dispatchEvent(new w.Event('wheel'));
    assert.deepEqual({ ...scene.actor() }, original);
    manager.isLive2DPeekActive = () => true;
    manager.getLive2DPeekHostStageInfo = () => ({ visibleBounds: rect(240, 200, 60, 90) });
    assert.deepEqual({ ...scene.actor() }, { left: 0, top: 185, right: 30, bottom: 252.5, edge: true });
});

test('a late native chat origin and an overlapping guide panel both move the caption out of the way', async t => {
    const f = fixture(t, { reduced: true });
    const { w, doc, head } = f;
    // The offscreen renderer reports screenX/Y = 0 even though the native
    // window starts at (280,145). The real chat adapter converts screen DIPs.
    w.__NEKO_IS_ELECTRON_PET__ = true;
    w.electronScreen = { getDesktopCoordinateSnapshot: async () => ({
        version: 2, renderer: { screenOrigin: { x: 280, y: 145 } }
    }) };
    w.eval(read('chat.js'));
    const { bounds } = follow(f);
    const first = bounds();
    const input = rect(first.left - 12, first.top - 10, first.width + 24, first.height + 30);
    const screenRect = rect(input.left + 280, input.top + 145, input.width, input.height);
    w.dispatchEvent(new w.CustomEvent('neko:idle-chat-compact-surface-state', {detail: { visible: true, screenRect }}));
    w.dispatchEvent(new w.CustomEvent('neko:yui15-seat-start', {detail: { signal: f.controller.signal }}));
    await new Promise(resolve => setImmediate(resolve));
    f.tick();
    const second = bounds();
    clearOf(second, input);
    const panel = doc.createElement('aside');
    panel.className = 'y15-panel';
    panel.getBoundingClientRect = () => second;
    doc.body.append(panel);
    f.tick(130);
    const third = bounds();
    for (const other of [head, second, input]) clearOf(third, other);
});

test('missing or retired models fall back inside the viewport and reduced motion tracks without easing', t => {
    const f = fixture(t, { reduced: true });
    const manager = f.w.live2dManager;
    assert.equal(f.scene.actor(null), null);
    manager.currentModel.destroyed = true;
    assert.equal(f.scene.actor(), null);
    const { bounds } = follow(f);
    const fallback = bounds();
    assert.ok(fallback.left >= 0 && fallback.right <= f.w.innerWidth &&
        fallback.top >= 0 && fallback.bottom <= f.w.innerHeight);
    manager.currentModel = {};
    f.tick();
    const origin = bounds();
    Object.assign(f.head, rect(672, 140, 100, 100));
    f.tick();
    assert.equal(bounds().left - origin.left, 42);
    assert.equal(bounds().top - origin.top, 10);
});

// Real Electron measurements before and during the push-in. At 1360px the
// old layout jumped 499px between the top and bottom of the tool column.
for (const [lang, key, cue, natural, first, last] of [
    ['pt', '2-1303', 0, 388, [1099, 227, 101, 100], [1080, 210, 123, 123]],
    ['ru', '2-1302', 1, 383, [1100, 227, 99, 100], [1024, 173, 194, 194]],
    ['en', '1-105', 0, 495, [1562, 310, 134, 135], [1484, 257, 225, 224]],
]) {
    test(lang + ' long cue wraps below the face without jumping across five div buttons', t => {
        const large = lang === 'en';
        const f = fixture(t, large ? { width: 1919, height: 1079 } : {});
        const rail = f.doc.createElement('div');
        rail.id = 'live2d-floating-buttons';
        f.doc.body.append(rail);
        const tools = Array.from({ length: 5 }, (_, i) => {
            const button = f.doc.createElement('div');
            button.setAttribute('role', 'button');
            rail.append(button);
            const r = rect(large ? 1397 : 965, (large ? 537 : 357) + i * 60, 48, 48);
            button.getBoundingClientRect = () => r;
            return r;
        });
        const text = JSON.parse(read('dialogue/' + lang + '.json'))[key].cues[cue][1];
        Object.assign(f.head, rect(...first));
        const twoLines = large ? 90 : 70;
        const { el, bounds } = follow(f, natural, large ? 56 : 43, twoLines, text);
        let previous = bounds();
        for (let i = 0; i <= 20; i++) {
            const amount = 1 - Math.abs(10 - i) / 10;
            Object.assign(f.head, rect(...first.map((n, j) => n + (last[j] - n) * amount)));
            f.tick(32);
            const current = bounds();
            assert.equal(current.height, twoLines);
            assert.equal(el.textContent, text);
            assert.ok(current.left >= 0 && current.right <= f.w.innerWidth);
            assert.ok(current.top > f.head.bottom && current.top < f.head.bottom + 100);
            for (const tool of tools) clearOf(current, tool);
            assert.ok(Math.abs(current.top - previous.top) < 30);
            previous = current;
        }
    });
}
