'use strict';

const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');
const { JSDOM } = require('jsdom');

const source = new vm.Script(readFileSync(join(__dirname, '../../static/tutorial/yui15/chat.js'), 'utf8'));
const flush = () => new Promise(resolve => setImmediate(resolve));
const start = 'neko:tutorial-started';
const end = 'neko:tutorial-completed';
const geometry = 'yui15-chat-geometry';
const snapshot = 'neko:chat-surface-state-snapshot';

function renderer(t, role = 'web') {
    const chat = role.endsWith('-chat');
    const kind = role === 'full-chat' ? 'full' : 'compact';
    const path = !chat ? '/' : kind === 'full' ? '/chat_full' : '/chat';
    const dom = new JSDOM('<!doctype html><body>' +
        '<div id="react-chat-window-overlay"><div id="react-chat-window-shell">' +
        '<div id="react-chat-window-root"><div class="compact-chat-surface-frame"></div></div>' +
        '</div></div></body>', { url: 'http://localhost' + path, runScripts: 'outside-only', pretendToBeVisual: true });
    const w = dom.window;
    t.after(() => w.close());
    if (chat) {
        w.document.body.className = 'neko-electron-runtime';
        w.document.body.dataset.chatHostKind = kind;
    }
    const root = w.document.querySelector('.compact-chat-surface-frame');
    const overlay = w.document.getElementById('react-chat-window-overlay');
    const state = { surfaceMode: kind, visible: true, compactPresentation: kind === 'full' ? 'hidden' : 'expanded' };
    w.__NEKO_IS_ELECTRON_PET__ = role === 'pet';
    w.appChatAvatarState = { getIdentity: () => ({ uid: 'actor' }) };
    w.nekoChatSurfaceProtocol = { getLatestSnapshot: () => state };
    w.reactChatWindowHost = { getChatSurfaceMode: () => kind };
    function input() {
        const el = w.document.createElement('textarea');
        el.className = 'composer-input';
        el.value = 'private example never sent';
        el.getBoundingClientRect = () => ({ left: 45, top: 300, right: 475, bottom: 354, width: 430, height: 54 });
        root.replaceChildren(el);
        return el;
    }
    const changes = [];
    const visible = () => w.NekoYui15Chat.inputVisible();
    w.addEventListener(geometry, () => changes.push(visible()));
    return { w, role, root, overlay, state, changes, input, visible, listeners: new Set(),
        load: () => source.runInContext(dom.getInternalVMContext()),
        emit: (type, detail) => w.dispatchEvent(new w.CustomEvent(type, { detail })) };
}

test('web tracks fixed drafts but ignores detached messages and zero-size controls', async t => {
    const home = renderer(t);
    home.load();
    home.emit(start, { yui15: true });
    home.root.innerHTML = '<div class="compact-message">demo</div><button class="compact-chat-capsule-button"></button>';
    home.w.__nekoCompactInteractionGeometry = {
        surfaceItems: [{ visualRect: { left: 10, top: 70, width: 480, height: 200 } }]
    };
    await flush();
    assert.ok(home.w.NekoYui15Chat.obstacles().length > 0);
    assert.equal(home.visible(), false);
    const input = home.input();
    input.readOnly = true;
    await flush();
    assert.equal(home.visible(), true);
    home.overlay.hidden = true;
    await flush();
    assert.deepEqual(home.changes, [true, false]);
    home.overlay.hidden = false;
    await flush();
    home.root.dataset.compactVoice = 'true';
    await flush();
    assert.deepEqual(home.changes, [true, false, true, false]);
    home.emit(end);
});

test('a wide prompt, message or choice bar suppresses captions until only the ball or history remains', async t => {
    const home = renderer(t);
    home.load();
    home.emit(start, { yui15: true });
    const frame = home.root;
    frame.dataset.compactChatState = 'capsule';
    frame.innerHTML = '<button class="compact-input-tool-toggle">+</button>';
    const bar = { left: 50, top: 510, right: 480, bottom: 564, width: 430, height: 54 };
    frame.getBoundingClientRect = () => bar;
    await flush();
    assert.equal(home.visible(), true, 'wide prompt without textarea');
    frame.innerHTML = '<div class="compact-message">demo</div>';
    await flush();
    assert.equal(home.visible(), true, 'message in the wide glass');
    frame.innerHTML = '<button data-compact-hit-region-id="capsule:text"></button>';
    const button = frame.firstElementChild;
    button.getBoundingClientRect = () => ({ ...bar, width: 316, left: 106, right: 422 });
    frame.getBoundingClientRect = () => ({ width: 0, height: 0 });
    await flush();
    assert.equal(home.visible(), true, 'text hit region alone');
    frame.replaceChildren();
    frame.getBoundingClientRect = () => ({ ...bar, width: 54, right: 104 });
    await flush();
    assert.equal(home.visible(), false, 'folded ball');
    frame.className = 'compact-chat-surface-shell';
    frame.getBoundingClientRect = () => bar;
    frame.innerHTML = '<div class="compact-export-history-anchor">history</div>';
    await flush();
    assert.equal(home.visible(), false, 'transparent shell and history');
    assert.deepEqual(home.changes, [true, false]);
    home.emit(end);
});

test('a late web finale masks the draft while the modal is playing and reports it again on return', async t => {
    const home = renderer(t);
    home.input();
    home.load();
    home.emit('neko:yui15-finale-started', { yui15: true });
    const modal = home.w.document.createElement('dialog');
    modal.id = 'neko-encounter';
    modal.open = true;
    home.w.document.body.append(modal);
    await flush();
    modal.className = 'playing';
    await flush();
    assert.equal(home.visible(), false);
    modal.remove();
    await flush();
    assert.deepEqual(home.changes, [true, false, true]);
    home.emit(end);
});

test('a positioned toolbar keeps only the painted frame and ignores the previous shell bounds', t => {
    const home = renderer(t);
    home.load();
    const items = [{ kind: 'surfaceShell', visualRect: bounds(10) }, { kind: 'input', visualRect: bounds(310) }];
    function bounds(top) { return { left: 5, top, width: 350, height: 55 }; }
    home.w.__nekoCompactInteractionGeometry = { surfaceItems: items };
    home.w.document.documentElement.setAttribute('data-yui15-placed', '');
    const boxes = structuredClone(home.w.NekoYui15Chat.obstacles());
    assert.deepEqual(boxes, [{ left: 5, top: 310, right: 355, bottom: 365 }]);
    assert.equal(home.visible(), false);
});

async function desktop(t, ...roles) {
    const pet = renderer(t, 'pet');
    const windows = [pet, ...roles.map(role => renderer(t, role))];
    const packets = [];
    for (const side of windows) {
        side.w.nekoCrossWindowBus = {
            subscribe(topic, fn) {
                assert.equal(topic, 'interpage');
                side.listeners.add(fn);
                return () => side.listeners.delete(fn);
            },
            publish(topic, payload, { targetScope }) {
                assert.equal(topic, 'interpage');
                const packet = { payload: structuredClone(payload), senderRole: side.role, senderId: side.role + '-1' };
                packets.push(packet);
                queueMicrotask(() => {
                    for (const to of windows) if ((to === pet) === (targetScope === 'pet')) {
                        for (const callback of to.listeners) callback(packet);
                    }
                });
                return { ok: true };
            }
        };
        side.load();
    }
    await flush();
    return { pet, compact: windows[1], full: windows[2], packets };
}

test('compact and full windows report the active visible composer, never a parked or hidden draft', async t => {
    const { pet, compact, full, packets } = await desktop(t, 'compact-chat', 'full-chat');
    full.input();
    full.state.surfaceMode = 'compact';
    compact.root.innerHTML = '<aside class="compact-export-preview-region">story</aside>';
    pet.emit(start, { yui15: true });
    await flush();
    assert.equal(pet.visible(), false);
    await new Promise(resolve => setTimeout(resolve, 220));
    assert.equal(packets.filter(p => p.senderRole === 'pet').length, 1, 'hidden reply should stop startup retries');
    compact.input();
    await flush();
    assert.equal(pet.visible(), true);
    compact.state.compactPresentation = 'minimized-external-ball';
    compact.emit(snapshot);
    await flush();
    assert.equal(pet.visible(), false);
    full.state.surfaceMode = 'full';
    full.emit(snapshot);
    await flush();
    assert.equal(pet.visible(), true);
    full.state.visible = false;
    full.emit(snapshot);
    await flush();
    assert.deepEqual(pet.changes, [true, false, true, false]);
    pet.emit(end);
    await flush();
    assert.equal(pet.listeners.size, 0);
    assert.ok(!JSON.stringify(packets).includes('private example'));
});

test('the hosted message capsule reports its actual visibility, including native folding and hiding', async t => {
    const { pet, compact } = await desktop(t, 'compact-chat');
    compact.w.document.body.classList.add('neko-same-window-chat');
    compact.root.dataset.compactChatState = 'capsule';
    compact.root.getBoundingClientRect = () => ({ left: 5, top: 55, right: 355, bottom: 109, width: 350, height: 54 });
    compact.root.innerHTML = '<div class="compact-message">demo</div>';
    pet.emit(start, { yui15: true });
    await flush();
    assert.equal(pet.visible(), true);
    compact.state.compactPresentation = 'minimized-self-ball';
    compact.emit(snapshot);
    await flush();
    assert.equal(pet.visible(), false);
    compact.state.compactPresentation = 'expanded';
    compact.emit(snapshot);
    await flush();
    compact.root.checkVisibility = () => false;
    compact.emit('neko:compact-interaction-geometry-change');
    await flush();
    assert.deepEqual(pet.changes, [true, false, true, false]);
    pet.emit(end);
});

test('a seat can follow a hosted input without practice, and late replies cannot revive it', async t => {
    const { pet, compact, packets } = await desktop(t, 'compact-chat');
    compact.w.document.body.classList.add('neko-same-window-chat');
    compact.input();
    const seat = new pet.w.AbortController();
    pet.emit('neko:yui15-seat-start', { signal: seat.signal });
    await flush();
    const old = packets.find(p => p.payload.visible === true);
    assert.ok(old);
    assert.equal(pet.visible(), true);
    compact.overlay.hidden = true;
    await flush();
    assert.equal(pet.visible(), false);
    seat.abort();
    pet.emit('neko:yui15-finale-started', { yui15: true });
    await flush();
    for (const receive of pet.listeners) {
        receive(old);
        const response = packets.filter(p => p.payload.visible === false).at(-1);
        receive({ ...response, senderRole: 'pet', payload: { ...response.payload, visible: true } });
        receive({ ...response, payload: { ...response.payload, visible: true, uid: 'other' } });
        receive({ ...response, payload: { ...response.payload, visible: 1 } });
    }
    assert.equal(pet.visible(), false);
    compact.overlay.hidden = false;
    await flush();
    assert.equal(pet.visible(), true);
    compact.emit('pagehide');
    await flush();
    assert.equal(pet.visible(), false);
    pet.emit(end);
});

function returningBar(side) {
    const {w, root} = side;
    const shell = w.document.getElementById('react-chat-window-shell');
    const frames = [];
    side.input();
    shell.dataset.chatSurfaceMode = 'compact';
    shell.style.opacity = '.88';
    const holder = w.document.createElement('div');
    holder.className = 'compact-chat-surface-shell';
    root.before(holder);
    holder.append(root);
    const rect = () => {
        const placed = w.document.documentElement.hasAttribute('data-yui15-placed');
        const left = placed ? 88 : 472, top = placed ? 160 : 385;
        return {left, top, width:420, height:60, right:left+420, bottom:top+60};
    };
    shell.getBoundingClientRect = holder.getBoundingClientRect = root.getBoundingClientRect = rect;
    w.__nekoDesktopCompactLayout = {
        windowBounds:{x:0, y:0, width:1024, height:768},
        workArea:{x:0, y:0, width:1024, height:768}
    };
    shell.animate = (keys, options) => {
        const item = {keys, options, cancel() { this.cancelled = true; }, finish() { this.onfinish?.(); }};
        frames.push(item);
        return item;
    };
    return {shell, frames, placed:() => w.document.documentElement.hasAttribute('data-yui15-placed')};
}

test('visible Web bar travels from its former location without overwriting the host transform', t => {
    const home = renderer(t);
    home.load();
    const {shell, frames, placed} = returningBar(home);
    const style = shell.style.cssText;
    home.emit(start, {yui15:true});
    home.w.NekoYui15Chat.place({x:.42,y:.74});
    assert.ok(placed());
    home.w.NekoYui15Chat.returning(560);
    assert.equal(placed(), false);
    assert.equal(frames.length, 1);
    assert.equal(frames[0].keys[0].translate, '-384px -225px');
    assert.equal(frames[0].options.duration, 560);
    shell.dispatchEvent(new home.w.Event('input'));
    assert.equal(frames[0].cancelled, true);
    assert.equal(shell.style.cssText, style);
    home.emit(end);
});

test('fixed compact fades off its borrowed anchor only for this pet, watch and UID', async t => {
    const {pet, compact, packets} = await desktop(t,'compact-chat');
    const {shell, frames, placed} = returningBar(compact);
    const seat = new pet.w.AbortController();
    pet.emit('neko:yui15-seat-start',{signal:seat.signal});
    pet.w.NekoYui15Chat.place({x:.57,y:.65});
    await flush();
    assert.ok(placed());
    const probe = packets.find(p => p.payload.watch && p.senderRole === 'pet');
    const payload = {...probe.payload, returnMs:560};
    for (const fn of compact.listeners) {
        fn({...probe, senderId:'other', payload});
        fn({...probe, senderRole:'full-chat', payload});
        fn({...probe, payload:{...payload, uid:'old'}});
        fn({...probe, payload:{...payload, watch:'old'}});
        fn({...probe, payload:{...payload, returnMs:-5}});
    }
    assert.equal(frames.length,0);
    pet.w.NekoYui15Chat.returning();
    pet.w.NekoYui15Chat.returning();
    await flush();
    assert.equal(packets.filter(p => p.payload.returnMs).length,1);
    assert.equal(frames.length,1);
    assert.equal(frames[0].keys[1].opacity,0);
    assert.ok(placed());
    frames[0].finish();
    assert.equal(placed(),false);
    assert.equal(frames[1].keys[0].opacity,0);
    frames[1].finish();
    assert.ok(frames.every(item => item.cancelled));
    assert.equal(shell.style.opacity,'0.88');
    assert.equal(compact.w.localStorage.length,0);
    assert.ok(!JSON.stringify(packets).includes('private example'));
    seat.abort();
});

test('the curtain only arms a soft entrance when the real composer reopens', async t => {
    const {pet,compact,full} = await desktop(t,'compact-chat','full-chat');
    const {frames, shell} = returningBar(compact);
    const parked = returningBar(full);
    compact.state.visible = full.state.visible = false;
    compact.overlay.hidden = full.overlay.hidden = true;
    pet.emit('neko:yui15-finale-started',{yui15:true});
    await flush();
    pet.w.NekoYui15Chat.returning();
    pet.emit(end);
    await flush();
    assert.equal(compact.overlay.hidden,true);
    assert.equal(frames.length,0);
    compact.state.visible = true;
    compact.overlay.hidden = false;
    compact.emit(snapshot);
    assert.equal(frames.length,1);
    assert.equal(frames[0].keys[0].opacity,0);
    assert.equal(parked.frames.length,0);
    shell.dispatchEvent(new compact.w.Event('pointerdown'));
    assert.equal(frames[0].cancelled,true);
    compact.emit(snapshot);
    assert.equal(frames.length,1);
});

test('manual gestures, a host change and reduced motion win over a pending chat return', async t => {
    for (const reason of ['drag','identity','reduce']) {
        const {pet,compact} = await desktop(t,'compact-chat');
        const {frames} = returningBar(compact);
        pet.emit(start,{yui15:true});
        pet.w.NekoYui15Chat.place({x:.45,y:.7});
        await flush();
        compact.w.matchMedia = () => ({matches:reason === 'reduce'});
        pet.w.NekoYui15Chat.returning(560);
        await flush();
        if (reason === 'reduce') assert.equal(frames.length,0);
        else {
            if (reason === 'drag') compact.emit('neko:compact-surface-drag-grab');
            else {
                compact.w.appChatAvatarState.getIdentity = () => ({uid:'new'});
                compact.emit('chat-avatar-display-updated');
            }
            assert.equal(frames[0].cancelled,true);
            frames[0].finish();
            assert.equal(frames.length,1);
        }
        pet.emit(end);
    }
});
