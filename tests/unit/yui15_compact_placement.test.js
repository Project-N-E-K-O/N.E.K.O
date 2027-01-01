'use strict';

const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const { JSDOM } = require('jsdom');

const source = new vm.Script(readFileSync(join(__dirname, '../../static/tutorial/yui15/chat.js'), 'utf8'),
    { filename: 'tutorial/yui15/chat.js' });
const start = 'neko:tutorial-started';
const end = 'neko:tutorial-completed';
const changed = 'neko:desktop-compact-layout-change';
const key = 'neko.reactChatWindow.desktopCompactSurfacePosition';

function setup(t, { web = false, saved = false, left = 1100, mode = 'compact', directed = false, screen } = {}) {
    function page(path) {
        const dom = new JSDOM('<!doctype html><body>', {url: 'http://localhost' + path, runScripts: 'outside-only'});
        t.after(() => dom.window.close());
        const w = dom.window;
        w.innerWidth = 1600;
        w.appChatAvatarState = { getIdentity: () => ({uid:'actor'}) };
        w.reactChatWindowHost = { getChatSurfaceMode: () => mode };
        w.load = () => source.runInContext(dom.getInternalVMContext());
        w.emit = (type, detail) => w.dispatchEvent(new w.CustomEvent(type, { detail }));
        return w;
    }
    const pet = page('/'), chat = page('/chat');
    const packets = [], moves = [];
    pet.__NEKO_IS_ELECTRON_PET__ = !web;
    if (screen) pet.electronScreen = screen;
    pet.actor = { left: 960, right: 1550, top: 180, bottom: 900, centerX: 1255 };
    pet.live2dManager = { getModelScreenBounds: () => pet.actor };
    const screenRect = { left, top: 610, width: 410, height: 58 };
    pet.document.body.innerHTML = '<div id="react-chat-window-overlay"></div>';
    pet.__nekoCompactInteractionGeometry = { surfaceItems: [{ visualRect: screenRect }] };

    chat.document.body.className = 'neko-electron-runtime';
    chat.document.body.dataset.chatHostKind = 'compact';
    if (saved) chat.localStorage.setItem(key, JSON.stringify({ left, top:610, height:58 }));
    // Non-zero viewport and work-area origins catch any mixing of page,
    // frame and screen coordinates on an external display.
    const layout = chat.__nekoDesktopCompactLayout = {
        windowBounds: { x: 1920, y: 100, width: 1600, height: 900 },
        workArea: { x: 1920, y: 100, width: 1600, height: 900 },
        surfaceScreenRect: { left: 1920 + left, top: 710, width: 410, height: 58 },
    };
    chat.addEventListener('resize', () => {
        if (directed) return;
        const sheet = chat.document.querySelector('style');
        const x = parseInt(sheet.sheet.cssRules[0].style.getPropertyValue('--desktop-compact-surface-left'), 10);
        moves.push(x);
        layout.surfaceScreenRect = { ...layout.surfaceScreenRect, left: layout.windowBounds.x + x };
        chat.emit(changed, layout);
    });
    let receive;
    chat.nekoCrossWindowBus = { subscribe(topic, callback) {
        assert.equal(topic, 'interpage');
        receive = callback;
    } };
    pet.nekoCrossWindowBus = { publish(topic, payload, opts) {
        packets.push({topic, scope:opts.targetScope, ...structuredClone(payload)});
        receive({senderRole:'pet', senderId:7, payload});
        return {ok:true};
    } };
    chat.load();
    chat.document.dispatchEvent(new chat.Event('DOMContentLoaded'));
    pet.load();
    const publishBar = visible => pet.emit('neko:idle-chat-compact-surface-state', { visible, screenRect });
    if (!web) publishBar(true);
    return { pet, chat, packets, moves, receive, layout, publishBar };
}

function framed(t, web = false, screen) {
    const f = setup(t, { web, saved:true, directed:true, screen });
    const w = web ? f.pet : f.chat;
    const doc = w.document;
    w.innerHeight = 900;
    w.requestAnimationFrame = cb => w.setTimeout(cb, 16);
    w.cancelAnimationFrame = w.clearTimeout;
    const root = doc.createElement('div');
    root.id = 'react-chat-window-root';
    root.innerHTML = '<div class="compact-chat-surface-shell"><div class="compact-chat-surface-frame"></div></div>';
    doc.body.append(root);
    root.firstChild.getBoundingClientRect = () => ({left:1100,top:610,width:410,height:58});
    root.firstChild.firstChild.getBoundingClientRect = () => ({left:1100,top:614,width:410,height:54});
    const stored = web ? 'neko.reactChatWindow.compactSurfacePosition' : key;
    const saved = JSON.stringify({ left:1100, top:610, width:410, height:58 });
    w.localStorage.setItem(stored, saved);
    const sheet = () => doc.querySelector('style');
    function clean() {
        assert.equal(sheet(), null);
        assert.equal(doc.documentElement.hasAttribute('data-yui15-placed'), false);
        assert.equal(w.localStorage.getItem(stored), saved);
        assert.equal(w.localStorage.length, 1);
    }
    return { ...f, w, place:f.pet.NekoYui15Chat.place, clean, sheet };
}

for (const web of [false,true]) {
    const mode = web ? 'Web' : 'desktop';
    test(mode + ' places the real bar before the lesson and changes centres without saving a position', t => {
        const {pet, w, packets, place, clean, sheet} = framed(t, web);
        assert.equal(place({x:.536,y:.79}), true);
        pet.emit(start,{yui15:true});
        assert.equal(w.document.querySelectorAll('style').length, 1);
        // 1600 x 900, desktop viewport starts at (1920,100) on monitor two.
        // The 410 x 58 bar's D anchor is (653,682).
        assert.match(sheet().textContent, /--compact-choice-surface-left:653px/);
        assert.match(sheet().textContent, /--compact-choice-surface-top:682px/);
        if (!web) assert.match(sheet().textContent, /translate:-447px 72px/);
        const original = sheet();
        assert.equal(place({x:.647,y:.729}), true);
        assert.equal(sheet(), original);
        assert.match(sheet().textContent, /--compact-choice-surface-left:830px/);
        assert.match(sheet().textContent, /--compact-choice-surface-top:627px/);
        assert.equal(place(null), true);
        pet.emit('yui15-chat-geometry');
        clean();
        pet.emit(end);
        clean();
        if (!web) assert.deepEqual(packets.map(p => p.fixed), [true,true,false]);
    });

    test(mode + ' gives manual movement priority and cleans up seat cancellation', t => {
        const {pet,w,place,clean,sheet} = framed(t, web);
        const seat = new pet.AbortController();
        place({x:.647,y:.729});
        pet.emit('neko:yui15-seat-start', {signal:seat.signal});
        assert.ok(sheet());
        w.emit('neko:compact-surface-layout-change',{dragging:true});
        place({x:.536,y:.79});
        clean();
        seat.abort();
        clean();
        place({x:.536,y:.79});
        assert.ok(sheet());
        pet.emit('neko:tutorial-skipped');
        clean();
    });
}

function viewportFixture(t) {
    let snapshot, reads = 0;
    const f = framed(t, false, {getDesktopCoordinateSnapshot:async () => { reads++; return snapshot; }});
    const {pet, chat, layout, sheet} = f;
    const bar = chat.document.querySelector('.compact-chat-surface-frame');
    Object.defineProperties(bar, {
        offsetParent:{value:bar.parentElement}, offsetTop:{value:4}, offsetHeight:{value:54}
    });
    layout.workArea = {x:0, y:0, width:1920, height:1080};
    layout.windowBounds = {...layout.workArea};
    let scale = 1;
    chat.nekoChatSurfaceProtocol = {getGeometry:() => ({zoomFactor:scale})};
    async function move(bounds, zoom = 1, change = {}) {
        pet.innerWidth = Math.round(bounds.width / zoom);
        pet.innerHeight = Math.round(bounds.height / zoom);
        snapshot = {
            version:2, renderer:{screenOrigin:{x:bounds.x, y:bounds.y}},
            window:{actualBounds:bounds}, ...change
        };
        pet.emit('electron-display-changed');
        await new Promise(resolve => setImmediate(resolve));
    }
    function center() {
        const style = sheet().sheet.cssRules[2].style;
        const left = parseFloat(style.getPropertyValue('--compact-choice-surface-left'));
        const top = parseFloat(style.getPropertyValue('--compact-choice-surface-top'));
        return [layout.windowBounds.x + (left + 205) * scale, layout.windowBounds.y + (top + 31) * scale];
    }
    return {...f, move, center, reads:() => reads, zoom:z => {scale=z;}};
}

test('a small Pet supplies its own center even when browser screenX is zero, with no per-frame IPC', async t => {
    const {place, pet, clean, packets, move, center, reads} = viewportFixture(t);
    const d = {x:.536, y:.79};
    place(d);
    const small = {x:280, y:145, width:1360, height:790};
    await move(small);
    assert.deepEqual(center(), [1009, 769]);
    assert.deepEqual(packets.at(-1).viewport, [280,145,1640,935]);
    assert.deepEqual(Object.keys(packets.at(-1)).sort(), ['action','center','fixed','reason','scope','timestamp',
        'topic','tutorialRunId','uid','viewport']);
    for (let i = 0; i < 90; i++) {
        pet.emit('yui15-chat-geometry');
        place(d);
    }
    assert.equal(reads(), 1);
    assert.equal(packets.length, 2);
    await move(small);
    assert.equal(packets.length, 2);
    place({x:1,y:1});
    assert.deepEqual(center(), [1423,896]);
    pet.emit(end);
    clean();
    assert.equal(packets.at(-1).fixed, false);
    assert.equal(packets.at(-1).viewport, undefined);
});

test('a fullscreen Pet keeps both approved centers, then follows independent zoom on a negative display', async t => {
    const {place, layout, move, center, zoom, clean} = viewportFixture(t);
    const d = {x:.536,y:.79}, b = {x:.647,y:.729};
    await move({x:1,y:1,width:1919,height:1079});
    layout.windowBounds = {x:1,y:1,width:1919,height:1079};
    for (const target of [d,b]) {
        place(target);
        const [x,y] = center();
        assert.ok(Math.abs(x-1920*target.x) <= 2 && Math.abs(y-1080*target.y) <= 2);
    }
    layout.workArea = {x:-1920,y:-260,width:1920,height:1040};
    layout.windowBounds = {x:-1680,y:-185,width:1200,height:800};
    zoom(1.25);
    const bounds = {x:-1700,y:-240,width:1500,height:900};
    await move(bounds,1.5);
    const [x,y] = center();
    assert.ok(Math.abs(x - (bounds.x + b.x * bounds.width)) <= 1);
    assert.ok(Math.abs(y - (bounds.y + b.y * bounds.height)) <= 1);
    place(null);
    clean();
});

test('only the fixed native page constrains the bar and open tools, never the moving hit frame', async t => {
    const {chat, layout, move, place, center, clean, sheet} = viewportFixture(t);
    const small = {x:280,y:145,width:1360,height:790};
    const page = {x:0,y:0,width:1920,height:782};
    const geometry = {bounds:page, zoomFactor:1, frame:{x:16,y:706,width:430,height:54}};
    chat.nekoChatSurfaceProtocol.getGeometry = () => geometry;
    layout.windowBounds = page;
    const shell = chat.document.querySelector('.compact-chat-surface-shell');
    const reserve = '--compact-tool-hang-below-reserve';
    chat.document.documentElement.style.setProperty(reserve,'128px');
    shell.dataset.compactToolLayerOpen = 'true';
    await move(small);
    const d = {x:.536,y:.79};
    place(d);
    // The initial standalone page can grow to show its contents.
    assert.deepEqual(center(), [1009,769]);
    assert.match(sheet().textContent, /calc\(1009px - var\(--desktop-compact-surface-left,1100px\) - var\(--compact-surface-active-width,410px\) \/ 2\)/);
    geometry.fullView = true;
    chat.emit(changed);
    await new Promise(resolve => setTimeout(resolve, 32));
    assert.deepEqual(center(), [1009,615]);
    assert.equal(center()[1] + 27 + 128 + 12, page.height);
    shell.dataset.compactToolLayerOpen = 'false';
    chat.emit('neko:compact-interaction-geometry-change');
    await new Promise(resolve => setTimeout(resolve, 32));
    assert.deepEqual(center(), [1009,743]);
    // On a full-size host both the requested bar and drawer already fit.
    shell.dataset.compactToolLayerOpen = 'true';
    page.height = 1071;
    await move({x:1,y:1,width:1919,height:1079});
    assert.deepEqual(center(), [Math.round(1 + 1919 * d.x), Math.round(1 + 1079 * d.y)]);
    place(null);
    clean();
});

test('indeterminate crops, stale or mismatched displays and tiny intersections retain the work-area fallback', async t => {
    const {place, move, center, packets} = viewportFixture(t);
    const small = {x:280,y:145,width:1360,height:790};
    place({x:.536,y:.79});
    const fallback = center();
    for (const [bounds, extra] of [
        [{...small,x:-1920},{}], [{...small,x:1800},{}],
        [small,{renderer:{screenOrigin:{x:20,y:30}}}],
        [small,{window:{actualBounds:{...small,height:1024}}}],
        [small,{crop:{enabled:true,geometryVerified:false,virtualBounds:small}}],
    ]) {
        await move(bounds,1,extra);
        assert.deepEqual(center(),fallback);
    }
    await move(small,1,{crop:{enabled:true,geometryVerified:true,virtualBounds:small}});
    assert.deepEqual(center(),[1009,769]);
    assert.ok(packets.at(-1).viewport);
    place(null);
});

test('invalid targets and stale layout messages never move the chat window', t => {
    const {place,receive,packets,clean} = framed(t);
    for (const target of [{x:1.1,y:0},{x:0,y:-.1},{x:'.3',y:1},{x:NaN,y:.7},{}]) {
        assert.equal(place(target), false);
    }
    assert.deepEqual(packets, []);
    const payload = {action:'yui_guide_set_compact_chat_fixed_layout', reason:'yui15-position',
        uid:'other', tutorialRunId:'not-ours', fixed:true, center:{x:.5,y:.7}};
    receive({senderRole:'pet', senderId:7, payload});
    receive({senderRole:'pet', senderId:7, payload:{...payload,uid:'actor',center:{x:0,y:8}}});
    clean();
});

test('a lesson moves the overlapping desktop bar once and restores exactly on exit', t => {
    const { pet, chat, packets, moves, layout } = setup(t);
    const before = structuredClone(layout);
    pet.emit(start, { yui15: true });
    for (const type of ['yui15-chat-geometry', 'neko:idle-chat-compact-surface-state']) pet.emit(type);
    assert.deepEqual(moves, [72]);
    assert.equal(chat.document.querySelector('style'), null);
    pet.emit(end);
    pet.emit('pagehide');
    assert.deepEqual(moves, [72, 1100]);
    assert.deepEqual(layout, before);
    assert.equal(chat.localStorage.length, 0);
    assert.equal(pet.localStorage.length, 0);
    assert.deepEqual(packets.map(p => p.fixed), [true, false]);
    assert.equal(packets[0].tutorialRunId, packets[1].tutorialRunId);
    assert(packets.every(p => p.scope === 'chat' && p.topic === 'interpage' &&
        p.action === 'yui_guide_set_compact_chat_fixed_layout'));
});

test('a centred first-run bar clears the pillow for the meeting only', t => {
    for (const saved of [true,false]) {
        const { pet, moves, layout } = setup(t, {left:595, saved});
        const before = structuredClone(layout);
        pet.emit(start, { yui15:true });
        pet.emit(end);
        assert.deepEqual(moves, []);
        const owner = new pet.AbortController();
        pet.emit('neko:yui15-seat-start', {signal:owner.signal});
        assert.deepEqual(moves, saved ? [] : [72]);
        owner.abort();
        assert.deepEqual(moves, saved ? [] : [72,595]);
        assert.deepEqual(layout, before);
    }
});

test('only current Pet can release a seat layout, including when geometry arrives late', t => {
    const { pet, packets, moves, receive, publishBar } = setup(t);
    const seat = new pet.AbortController();
    publishBar(false);
    pet.emit('neko:yui15-seat-start', { signal: seat.signal });
    assert.deepEqual(packets, []);
    publishBar(true);
    const payload = { ...packets[0], fixed:false };
    receive({senderRole:'pet', senderId:8, payload});
    receive({senderRole:'pet', senderId:7, payload:{...payload, tutorialRunId:'unrelated'}});
    assert.deepEqual(moves, [72]);
    seat.abort();
    assert.deepEqual(moves, [72, 1100]);
});

test('leave saved positions, non-overlapping bars, minimized windows and full chat untouched', t => {
    for (const options of [{saved:true}, {left:80}, {mode:'minimized'}, {mode:'full'}]) {
        const { pet, chat, moves } = setup(t, options);
        const initial = chat.localStorage.getItem(key);
        pet.emit(start, { yui15: true });
        pet.emit('neko:tutorial-skipped');
        assert.deepEqual(moves, []);
        assert.equal(chat.localStorage.getItem(key), initial);
    }
});

test('a user move during the visit supersedes the temporary placement', t => {
    const { pet, chat, moves } = setup(t);
    pet.emit(start, { yui15:true });
    const chosen = JSON.stringify({ left:520, top:310, height:58 });
    chat.localStorage.setItem(key, chosen);
    pet.emit('neko:theater-before-draft');
    pet.emit(end);
    assert.deepEqual(moves, [72]);
    assert.equal(chat.localStorage.getItem(key), chosen);
});

test('a temporary native close preserves an unsaved bar origin until the matching Pet release', t => {
    const { chat, layout, moves, receive } = setup(t, { left:580 });
    const payload = { action:'yui_guide_set_compact_chat_fixed_layout', reason:'yui15-cover',
        uid:'actor', tutorialRunId:'tray', fixed:true, restore:false };
    const session = { senderRole:'pet', senderId:7, payload };
    receive(session);
    // The PC preload loses its measured bar while hidden and uses the avatar.
    layout.surfaceScreenRect.left = 1920 + 1100;
    receive(session);
    const release = { ...payload, fixed:false, restore:true };
    receive({ ...session, senderId:8, payload:release });
    for (const patch of [{uid:'other'}, {tutorialRunId:'old'}]) {
        receive({ ...session, payload:{ ...release, ...patch } });
    }
    assert.deepEqual(moves, []);
    receive({ ...session, payload:release });
    receive({ ...session, payload:release });
    assert.deepEqual(moves, [580]);
    assert.equal(chat.localStorage.length, 0);
});

for (const lessonEndsFirst of [false, true]) {
    test('a cover entered during a lesson keeps its real origin when ' +
        (lessonEndsFirst ? 'the lesson ends first' : 'chat reopens first'), t => {
        const { pet, chat, receive, moves, layout } = setup(t, { left:1100 });
        const before = structuredClone(layout);
        const cover = fixed => receive({ senderRole:'pet', senderId:7, payload:{
            action:'yui_guide_set_compact_chat_fixed_layout', reason:'yui15-cover',
            uid:'actor', tutorialRunId:'panel', fixed, restore:!fixed,
        } });
        pet.emit(start, { yui15:true });
        assert.deepEqual(moves, [72]);
        cover(true);
        layout.surfaceScreenRect.left = layout.windowBounds.x + 950;
        if (lessonEndsFirst) pet.emit(end);
        cover(false);
        if (!lessonEndsFirst) {
            assert.deepEqual(moves, [72,72]);
            pet.emit(end);
        }
        assert.deepEqual(layout, before);
        assert.deepEqual(moves, lessonEndsFirst ? [72,1100] : [72,72,1100]);
        assert.equal(chat.localStorage.length, 0);
    });
}

test('the user can move the bar during a nested cover without the lesson undoing the move', t => {
    const { pet, chat, receive, moves, layout } = setup(t);
    const cover = fixed => receive({ senderRole:'pet', senderId:7, payload:{
        action:'yui_guide_set_compact_chat_fixed_layout', reason:'yui15-cover',
        uid:'actor', tutorialRunId:'panel', fixed, restore:!fixed,
    } });
    pet.emit(start, { yui15:true });
    cover(true);
    const chosen = JSON.stringify({left:2250, top:710, height:58});
    chat.localStorage.setItem(key, chosen);
    layout.surfaceScreenRect.left = 2250;
    cover(false);
    pet.emit(end);
    assert.deepEqual(moves, [72]);
    assert.equal(layout.surfaceScreenRect.left, 2250);
    assert.equal(chat.localStorage.getItem(key), chosen);
});

test('a pending owner learns the real origin when it first yields during a cover', t => {
    const { pet, chat, receive, moves, layout } = setup(t);
    const cover = fixed => receive({ senderRole:'pet', senderId:7, payload:{
        action:'yui_guide_set_compact_chat_fixed_layout', reason:'yui15-cover',
        uid:'actor', tutorialRunId:'panel', fixed, restore:!fixed,
    } });
    // The Pet still sees a previous position. The bar is already in the
    // middle when the command arrives and does not need to move yet.
    layout.surfaceScreenRect.left = layout.windowBounds.x + 580;
    pet.emit(start, { yui15:true });
    assert.deepEqual(moves, []);
    cover(true);
    layout.surfaceScreenRect.left = layout.windowBounds.x + 950;
    // The desktop driver publishes its avatar fallback before the reopen reply.
    chat.emit(changed, layout);
    cover(false);
    pet.emit(end);
    assert.deepEqual(moves, [72,580]);
});

test('a late native reopen preserves the earlier tray origin until the seat releases its layout', t => {
    const { pet, chat, receive, layout, moves } = setup(t, { left:580 });
    const cover = fixed => receive({ senderRole:'pet', senderId:7, payload:{
        action:'yui_guide_set_compact_chat_fixed_layout', reason:'yui15-cover',
        uid:'actor', tutorialRunId:'tray', fixed, restore:!fixed,
    } });
    cover(true);
    layout.surfaceScreenRect.left = 1920 + 1100;
    pet.emit('neko:idle-chat-compact-surface-state', {
        visible:true, screenRect:{ left:1100, top:610, width:410, height:58 },
    });
    const seat = new pet.AbortController();
    pet.emit('neko:yui15-seat-start', { signal:seat.signal });
    cover(false);
    assert.deepEqual(moves, [72]);
    seat.abort();
    assert.deepEqual(moves, [72, 580]);
    assert.equal(chat.localStorage.length, 0);
});

test('a stale release cannot override a moved, saved or interrupted surface', t => {
    for (const reason of ['saved', 'moved', 'screen', 'theater', 'rejected']) {
        const { chat, layout, moves, receive } = setup(t, { left:580, saved:reason === 'saved' });
        const payload = { action:'yui_guide_set_compact_chat_fixed_layout', reason:'yui15-cover',
            uid:'actor', tutorialRunId:'tray', fixed:true };
        const send = fields => receive({ senderRole:'pet', senderId:7, payload:{ ...payload, ...fields } });
        send({});
        layout.surfaceScreenRect.left = 1920 + 1100;
        if (reason === 'moved') chat.localStorage.setItem(key, JSON.stringify({left:3020, top:710}));
        if (reason === 'screen') layout.workArea = { x:0, width:1600 };
        if (reason === 'theater') chat.emit('neko:theater-before-draft');
        send({fixed:false, restore:reason !== 'rejected'});
        assert.deepEqual(moves, [], reason);
    }
});

test('Web leaves a user-positioned bar alone and preserves the host anchor during resize', t => {
    const storageKey = 'neko.reactChatWindow.compactSurfacePosition';
    const { pet } = setup(t, { web:true });
    const root = pet.document.documentElement;
    root.style.setProperty('--compact-surface-left', '1100px');
    const saved = JSON.stringify({left:1100, top:610, width:410});
    pet.localStorage.setItem(storageKey, saved);
    pet.emit(start, { yui15:true });
    assert.equal(pet.document.querySelector('style'), null);
    pet.emit(end);
    assert.equal(pet.localStorage.getItem(storageKey), saved);

    pet.localStorage.removeItem(storageKey);
    for (const gesture of ['resize', 'drag']) {
        pet.emit(start, { yui15:true });
        assert.ok(pet.document.querySelector('style'));
        if (gesture === 'resize') {
            pet.emit('neko:compact-surface-resize-request', {phase:'start'});
            assert.equal(pet.getComputedStyle(root).getPropertyValue('--compact-surface-left'), '1100px');
            pet.emit('neko:compact-surface-resize-request', {phase:'end'});
        } else {
            pet.emit('neko:compact-surface-layout-change', {dragging:true});
        }
        pet.emit('neko:compact-interaction-geometry-change');
        assert.equal(pet.document.querySelector('style'), null);
        pet.emit(end);
        assert.equal(pet.localStorage.length, 0);
    }
});

test('Web full chat docks opposite the rail only for the lesson and restores its own geometry', t => {
    const { pet } = setup(t, {web:true, mode:'full'});
    const doc = pet.document;
    const shell = doc.createElement('div');
    shell.id = 'react-chat-window-shell';
    shell.dataset.chatSurfaceMode = 'full';
    shell.style.cssText = 'left:585px;top:20px;width:430px;height:860px';
    const saved = shell.style.cssText;
    shell.getBoundingClientRect = () => ({left:1154, top:72, width:430, height:812});
    doc.getElementById('react-chat-window-overlay').append(shell);
    const rail = doc.createElement('div');
    rail.id = 'live2d-floating-buttons';
    rail.dataset.nkSide = 'left';
    doc.body.append(rail);
    pet.emit(start,{yui15:true});
    const guide = doc.createElement('section');
    guide.id = 'yui15-guide';
    guide.dataset.frame = 'left';
    doc.body.append(guide);
    const rule = doc.querySelector('style').sheet.cssRules;
    assert.ok(!shell.matches(rule[2].selectorText));
    assert.ok(shell.matches(rule[0].selectorText));
    assert.ok(!shell.matches(rule[1].selectorText));
    assert.match(rule[0].cssText, /32vw/);
    assert.deepEqual(structuredClone(pet.NekoYui15Chat.obstacles()), [
        {left:1154,top:72,right:1584,bottom:884}
    ]);
    // The wheel step restores the original right-hand model even though
    // its toolbar stays on the left. The full panel must move off the model.
    delete guide.dataset.frame;
    assert.ok(shell.matches(rule[2].selectorText));
    assert.equal(rule[2].style.getPropertyValue('left'), '16px');
    assert.equal(rule[2].style.getPropertyValue('right'), 'auto');
    guide.dataset.frame = 'right';
    rail.dataset.nkSide = 'right';
    assert.ok(shell.matches(rule[1].selectorText));
    assert.ok(!shell.matches(rule[2].selectorText));
    shell.dataset.chatSurfaceMode = 'compact';
    assert.ok(!shell.matches(rule[0].selectorText));
    assert.ok(!shell.matches(rule[1].selectorText));
    pet.emit('neko:tutorial-skipped');
    assert.equal(doc.querySelector('style'), null);
    assert.equal(shell.style.cssText, saved);
    assert.equal(pet.localStorage.length, 0);

    // A replay with the character on the left mirrors both stages.
    pet.actor.centerX = 240;
    shell.dataset.chatSurfaceMode = 'full';
    pet.emit(start, {yui15:true});
    const replay = doc.querySelector('style').sheet.cssRules;
    assert.ok(shell.matches(replay[1].selectorText));
    assert.ok(!shell.matches(replay[2].selectorText));
    delete guide.dataset.frame;
    assert.ok(shell.matches(replay[2].selectorText));
    assert.equal(replay[2].style.getPropertyValue('left'), 'auto');
    assert.equal(replay[2].style.getPropertyValue('right'), '16px');
    pet.emit(end);
    assert.equal(doc.querySelector('style'), null);
    assert.equal(shell.style.cssText, saved);
    assert.equal(pet.localStorage.length, 0);
});

test('Web uses only temporary layout variables for both the chat bar and its choice portal', t => {
    const { pet, packets } = setup(t, { web:true });
    const sheet = () => pet.document.querySelector('style');
    pet.emit(start, { yui15:false });
    assert.equal(sheet(), null);
    pet.emit(start, { yui15:true });
    assert.match(sheet().textContent, /--compact-surface-left:/);
    assert.match(sheet().textContent, /--compact-choice-surface-left:/);
    pet.emit('neko:tutorial-ended-without-completion');
    assert.equal(sheet(), null);
    assert.deepEqual(packets, []);
    assert.equal(pet.localStorage.length, 0);
});
