'use strict';

const assert = require('node:assert/strict');
const test = require('node:test');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { setTimeout: wait } = require('node:timers/promises');
const vm = require('node:vm');
const { JSDOM } = require('jsdom');

const bridge = new vm.Script(readFileSync(join(__dirname, '../../static/tutorial/yui15/chat.js'), 'utf8'));
const layout = 'neko:idle-chat-compact-surface-state';
const changed = 'neko:compact-interaction-geometry-change';
const bounds = { left: 20, top: 70, width: 100, height: 30 };
const sample = { visualRect: bounds, hitRect: { ...bounds, height: 90 }, label: 'do not relay' };

function windowFor(t, role) {
    const chat = role === 'compact-chat';
    const dom = new JSDOM('<body><div id="react-chat-window-overlay"><div id="react-chat-window-root"></div></div></body>',
        { url: 'http://localhost/' + (chat ? 'chat' : ''), runScripts: 'outside-only' });
    const w = dom.window;
    t.after(() => w.close());
    if (chat) {
        w.document.body.className = 'neko-electron-runtime';
        w.document.body.dataset.chatHostKind = 'compact';
    }
    w.__NEKO_IS_ELECTRON_PET__ = role === 'pet';
    w.appChatAvatarState = { getIdentity: () => ({ uid: 'actor' }) };
    w.reactChatWindowHost = { openWindow() {}, getChatSurfaceMode: () => 'compact' };
    w.emit = (type, detail) => w.dispatchEvent(new w.CustomEvent(type, { detail }));
    w.start = () => bridge.runInContext(dom.getInternalVMContext());
    w.boxes = () => structuredClone(w.NekoYui15Chat.obstacles());
    return w;
}

test('web uses visible CSS rectangles only, folds contained items and drops hidden controls', t => {
    const w = windowFor(t, 'web');
    w.start();
    const nested = { visualRect: { ...bounds, width: 40 } };
    w.__nekoCompactInteractionGeometry = { surfaceItems: [nested, sample, sample] };
    assert.deepEqual(w.boxes(), [{ left: 20, right: 120, top: 70, bottom: 100 }]);
    w.document.getElementById('react-chat-window-overlay').hidden = true;
    assert.deepEqual(w.boxes(), []);
});

test('on a small screen the transparent history carrier cannot send the card across the face', t => {
    const w = windowFor(t, 'web');
    w.start();
    const carrier = {
        id:'history:native', kind:'history', interactive:false, hitRect:null,
        visualRect:{left:534,top:129,width:430,height:548}
    };
    const bubble = {kind:'history', interactive:true, visualRect:{left:591,top:597,width:142,height:64}};
    const bar = {kind:'input', visualRect:{left:534,top:683,width:430,height:54}};
    w.__nekoCompactInteractionGeometry = {surfaceItems:[carrier,bubble,bar]};
    const whole = [{left:534,top:129,right:964,bottom:677},{left:534,top:683,right:964,bottom:737}];
    assert.deepEqual(w.boxes(),whole);
    w.document.documentElement.setAttribute('data-yui15-placed','');
    assert.deepEqual(w.boxes(),[{left:591,top:597,right:733,bottom:661},whole[1]]);
    carrier.interactive = true;
    assert.deepEqual(w.boxes(),whole);
});

test('seat captions follow existing idle layout, including negative screen origins and expiry', t => {
    const w = windowFor(t, 'pet');
    let now = 100000;
    w.Date.now = () => now;
    w.screenX = -200;
    w.screenY = 50;
    w.start();
    const show = { available: true, visible: true, screenRect: bounds };
    w.emit(layout, show);
    assert.deepEqual(w.boxes(), [{ left: 220, right: 320, top: 20, bottom: 50 }]);
    w.emit(layout, { available: false });
    w.emit(layout, { ...show, timestamp: now - 1 });
    assert.deepEqual(w.boxes(), []);
    w.emit(layout, show);
    w.emit('neko:idle-chat-minimized-state', { minimized: true });
    assert.deepEqual(w.boxes(), []);
    w.emit(layout, show);
    now += 11000;
    assert.deepEqual(w.boxes(), []);
    w.emit(layout, show);
    w.appChatAvatarState = { getIdentity: () => ({ uid: 'different' }) };
    assert.deepEqual(w.boxes(), []);
});

test('the pet reuses the peek origin and refreshes once per lesson or resize burst, never per frame', async t => {
    const w = windowFor(t, 'pet');
    let reads = 0;
    const snapshot = {renderer:{screenOrigin:{x:280,y:145}}};
    w.electronScreen = { getDesktopCoordinateSnapshot: async () => { ++reads; return snapshot; } };
    w.refreshLive2DPeekDisplayContext = async () => ({screenX:280, screenY:145});
    w.NekoYui15 = { active: true };
    w.start();
    await wait(0);
    w.emit(layout, { visible:true, screenRect:{left:16,top:219,width:408,height:481} });
    const adjusted = [{left:-264,top:74,right:144,bottom:555}];
    assert.deepEqual(w.boxes(), adjusted);
    assert.equal(reads, 0);
    w.emit('neko:tutorial-started', {yui15:true});
    await wait(0);
    for (let i = 0; i < 180; i++) assert.deepEqual(w.boxes(), adjusted);
    assert.equal(reads, 1);
    snapshot.renderer.screenOrigin = {x:-500, y:120};
    for (let i = 0; i < 15; i++) w.emit('resize');
    await wait(170);
    assert.equal(reads, 2);
    assert.deepEqual(w.boxes(), [{left:516,top:99,right:924,bottom:580}]);
    // A physical crop already projects into the virtual viewport.
    w.__nekoNiriPetPhysicalCrop = { getState: () => ({enabled:true, virtualBounds:{x:0,y:0}}) };
    assert.deepEqual(w.boxes(), [{left:16,top:219,right:424,bottom:700}]);
});

test('late origin responses cannot replace a newer display or reappear after pagehide', async t => {
    const w = windowFor(t, 'pet'), requests = [];
    w.screenX = 12;
    w.screenY = 5;
    w.electronScreen = { getDesktopCoordinateSnapshot: () => new Promise(resolve => requests.push(resolve)) };
    w.start();
    w.emit(layout, {visible:true, screenRect:bounds});
    w.emit('neko:yui15-seat-start');
    w.emit('electron-display-changed');
    await wait(0);
    requests[1]({renderer:{screenOrigin:{x:-70,y:50}}});
    requests[0]({renderer:{screenOrigin:{x:150,y:200}}});
    await wait(0);
    assert.deepEqual(w.boxes(), [{left:90,right:190,top:20,bottom:50}]);
    w.emit('neko:yui15-seat-start');
    w.emit('pagehide');
    requests[2]({renderer:{screenOrigin:{x:0,y:0}}});
    await wait(0);
    w.emit(layout, {visible:true, screenRect:bounds});
    const fallback = [{left:8,right:108,top:65,bottom:95}];
    assert.deepEqual(w.boxes(), fallback);
    w.electronScreen.getDesktopCoordinateSnapshot = async () => { throw Error('unavailable'); };
    w.emit('neko:yui15-seat-start');
    await wait(0);
    assert.deepEqual(w.boxes(), fallback);
});

test('desktop practice relays bounded numbers only, tied to the active view, visit and step', async t => {
    const pet = windowFor(t, 'pet'), chat = windowFor(t, 'compact-chat');
    const messages = [];
    function connect(from, to, role) {
        from.nekoCrossWindowBus = {
            subscribe(_topic, fn) { from.receive = fn; return () => { from.receive = null; }; },
            publish(_topic, data) {
                const envelope = { senderId: role + '1', senderRole: role, payload: structuredClone(data) };
                if (data.kind === 'geometry') messages.push(envelope);
                queueMicrotask(() => to.receive?.(envelope));
                return { ok: true };
            }
        };
    }
    connect(pet, chat, 'pet');
    connect(chat, pet, 'compact-chat');
    pet.screenX = 100;
    pet.screenY = -50;
    chat.screenX = pet.screenX;
    chat.__nekoSameWindowChat = { getGeometry: () => ({ bounds: { x: 180, y: 10 }, zoomFactor: 1.5 }) };
    chat.__nekoCompactInteractionGeometry = { surfaceItems: [sample] };
    chat.NekoChatWindow = { practice: {
        open(root, step) {
            const node = chat.document.createElement('div');
            node.dataset.yui15Step = step.stepId;
            root.replaceChildren(node);
            return true;
        },
        close(root) { root.replaceChildren(); },
    } };
    pet.start();
    chat.start();
    const changes = [];
    pet.addEventListener('yui15-chat-geometry', () => changes.push(pet.boxes()));
    await wait(0);
    const visit = async stepId => {
        const result = await pet.NekoYui15Chat.open({ runId: 'lesson', stepId, action: 'view' });
        assert.equal(result.ok, true);
        await wait(130);
    };
    await visit('one');
    assert.deepEqual(pet.boxes(), [{ left: 110, right: 260, top: 165, bottom: 210 }]);
    const first = messages[0];
    pet.receive(first);
    assert.deepEqual(changes, [pet.boxes()]);
    assert.deepEqual(first.payload.rects, [[210, 115, 360, 160]]);
    assert.ok(!JSON.stringify(messages).includes(sample.label));
    for (let i = 0; i < 20; i++) chat.emit(changed);
    await wait(130);
    assert.equal(messages.length, 1);
    delete chat.__nekoSameWindowChat;
    chat.__nekoDesktopCompactLayout = { windowBounds: { x: 210, y: -20 } };
    chat.emit('neko:desktop-compact-layout-change');
    await wait(130);
    const standalone = [{ left: 130, right: 230, top: 100, bottom: 130 }];
    assert.deepEqual(pet.boxes(), standalone);
    await visit('two');
    pet.receive(first);
    const current = messages.at(-1);
    for (const patch of [{ uid: 'other' }, { visit: 'old' }, { ticket: 'old' }, { runId: 'old' },
        { rects: [[0, 0, Infinity, 10]] }, { rects: [[0, 0, '55', 60]] }, { rects: Array(80).fill([0, 0, 1, 1]) }]) {
        pet.receive({ ...current, payload: { ...current.payload, rects: [], ...patch } });
        assert.deepEqual(pet.boxes(), standalone);
    }
    pet.receive({ ...current, senderId: 'other', payload: { ...current.payload, rects: [] } });
    assert.deepEqual(pet.boxes(), standalone);
    assert.equal(changes.length, 2);
    assert.deepEqual(changes.at(-1), standalone);
    // Export can replace the history panel without a new host layout.
    // The next coalesced sample must use the fresh renderer snapshot.
    let reads = 0;
    chat.__nekoGetCompactInteractionGeometry = () => {
        ++reads;
        return { surfaceItems: [{visualRect:{...bounds, top:110}}] };
    };
    for (let i = 0; i < 12; i++) chat.emit(changed);
    await wait(130);
    assert.equal(reads, 1);
    assert.deepEqual(pet.boxes(), [{ left:130, top:140, right:230, bottom:170 }]);
    assert.equal(reads, 1);
    chat.document.getElementById('react-chat-window-overlay').hidden = true;
    chat.emit(changed);
    await wait(130);
    assert.deepEqual(pet.boxes(), []);
    assert.equal(changes.length, 4);
    assert.deepEqual(changes.at(-1), []);
    const count = messages.length;
    pet.NekoYui15Chat.close('lesson');
    chat.emit(changed);
    await wait(130);
    assert.equal(messages.length, count);
    assert.deepEqual(pet.boxes(), []);
});
