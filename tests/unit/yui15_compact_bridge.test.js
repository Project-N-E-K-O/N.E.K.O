'use strict';

const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');
const { JSDOM } = require('jsdom');

const source = new vm.Script(readFileSync(join(__dirname, '../../static/tutorial/yui15/chat.js'), 'utf8'),
    { filename: 'tutorial/yui15/chat.js' });
const settle = () => new Promise(resolve => setImmediate(resolve));
const clone = value => structuredClone(value);
const send = { runId: 'lesson', stepId: 'first', action: 'send', draft: 'demo' };
const choice = { runId: 'lesson', stepId: 'second', action: 'choice',
    choices: [{ id: 'a', text: 'one' }, { id: 'b', text: 'two' }] };

// Only the bridge uses virtual time. Flush both VMs' microtasks between deadlines
// so a ready reply can stop the next probe before a long clock advance.
function clock() {
    let now = 100000, serial = 0;
    const tasks = new Map();
    const schedule = (fn, ms = 0, repeat = false) => {
        tasks.set(++serial, { fn, at: now + ms, interval: repeat ? ms : 0 });
        return serial;
    };
    const clear = id => tasks.delete(id);
    return {
        install(w) {
            w.setTimeout = (fn, ms) => schedule(fn, ms);
            w.setInterval = (fn, ms) => schedule(fn, ms, true);
            w.clearInterval = w.clearTimeout = clear;
            w.Date.now = () => now;
            w.performance.now = () => now;
        },
        async advance(ms) {
            await settle();
            const end = now + ms;
            for (;;) {
                const next = [...tasks].sort((a, b) => a[1].at - b[1].at)[0];
                if (!next || next[1].at > end) break;
                const [key, task] = next;
                now = task.at;
                if (task.interval) task.at += task.interval;
                else tasks.delete(key);
                task.fn();
                await settle();
            }
            now = end;
            await settle();
        },
    };
}

async function pair(t, { lateBus = false, native = true } = {}) {
    const time = clock();
    const traffic = [], commands = [], opened = [], closed = [];
    const hold = new Set();
    function renderer(role, path, body) {
        const dom = new JSDOM('<!doctype html>' + body, { url: 'http://localhost' + path, runScripts: 'outside-only' });
        t.after(() => dom.window.close());
        const w = dom.window;
        time.install(w);
        const side = { w, role, id: role + '-window', uid: 'fixture', cancels: 0, listeners: new Set(),
            load: () => source.runInContext(dom.getInternalVMContext()),
            emit: (name, detail) => w.dispatchEvent(new w.CustomEvent(name, { detail })) };
        w.appState = {};
        w.appChatAvatarState = { getIdentity: () => ({ uid: side.uid }) };
        w.NekoYui15 = { day: 1, cancel: () => side.cancels++ };
        return side;
    }
    const pet = renderer('pet', '/', '<body></body>');
    const chat = renderer('compact-chat', '/chat',
        '<body class="neko-electron-runtime" data-chat-host-kind="compact">' +
        '<div id="react-chat-window-overlay"><div id="react-chat-window-root"></div></div></body>');
    // The actual pet renderer has this marker and no chat bootstrap class.
    pet.w.__NEKO_IS_ELECTRON_PET__ = true;
    if (native) pet.w.nekoTutorialOverlay = { relayToChat: message => commands.push(clone(message)) };
    const root = chat.w.document.getElementById('react-chat-window-root');
    chat.w.reactChatWindowHost = {
        ensureBundleLoaded: async () => {},
        openWindow: async () => ({ opened: true }),
        getChatSurfaceMode: () => 'compact',
    };
    // Stand in for the React boundary only. The two controllers, timers, event
    // subscriptions, ownership checks and message serialization are production.
    chat.w.NekoChatWindow = { practice: {
        open(node, step, done) {
            assert.equal(node, root);
            opened.push({ ...clone(step), done });
            const input = chat.w.document.createElement('textarea');
            input.className = 'composer-input';
            input.dataset.yui15Step = step.stepId;
            node.replaceChildren(input);
            return true;
        },
        close(node, runId, restoreFocus) {
            assert.equal(node, root);
            closed.push({ runId, restoreFocus });
            node.replaceChildren();
        },
    } };
    function deliver(to, envelope, fields = {}, sender = {}) {
        const copy = clone(envelope);
        Object.assign(copy.payload, fields);
        for (const listener of [...to.listeners]) listener({ ...copy, ...sender });
    }
    function attach(side, target) {
        side.w.nekoCrossWindowBus = {
            subscribe(topic, handler) {
                assert.equal(topic, 'interpage');
                side.listeners.add(handler);
                return () => side.listeners.delete(handler);
            },
            publish(topic, payload, { targetScope }) {
                assert.equal(topic, 'interpage');
                assert.equal(payload.action, 'yui15_practice');
                assert.equal(targetScope, target === pet ? 'pet' : 'chat');
                const envelope = { senderRole: side.role, senderId: side.id, payload: clone(payload) };
                traffic.push(envelope);
                if (!hold.has(payload.kind)) queueMicrotask(() => deliver(target, envelope));
                return { ok: true };
            },
        };
    }
    attach(pet, chat);
    if (!lateBus) attach(chat, pet);
    pet.load();
    chat.load();
    await settle();
    assert.equal(chat.w.NekoYui15Chat, undefined);
    const packets = kind => traffic.filter(entry => entry.payload.kind === kind);
    const last = kind => {
        assert.ok(packets(kind).length, 'Expected bridge message ' + kind);
        return packets(kind).at(-1);
    };
    const relays = suffix => commands.filter(c => c.action === 'yui_guide_' + suffix);
    function prepare(patch = {}) {
        const request = relays('prepare_compact_chat').at(-1);
        assert.ok(request, 'Expected native compact preparation');
        pet.emit('neko:yui-guide:compact-chat-ready', {
            requestId: request.requestId, tutorialRunId: request.tutorialRunId,
            ready: true, wasCollapsed: true, ownerHeartbeat: true, ...patch,
        });
    }
    function open(step = send) {
        const replies = [];
        pet.w.NekoYui15Chat.open(step).then(value => replies.push(clone(value)));
        return replies;
    }
    const close = (runId = send.runId) => pet.w.NekoYui15Chat.close(runId);
    async function begin(step) {
        const replies = open(step);
        if (native) {
            await settle();
            prepare();
        }
        await time.advance(220);
        assert.equal(opened.length, 1);
        return replies;
    }
    return { pet, chat, root, traffic, hold, opened, closed, commands, last, packets, relays, deliver,
        open, close, prepare, begin, advance: time.advance, connect: () => attach(chat, pet) };
}

const passive = {runId:send.runId, stepId:'intro', action:'view', onlyIfExpanded:true, messages:[]};
const expanded = {visible:true, surfaceMode:'compact', compactPresentation:'expanded',
    basePresentation:'expanded', suppressions:[], ownerLease:null};

const ball = {...expanded, hostKind:'pet', basePresentation:'minimized',
    compactPresentation:'minimized-self-ball', minimizedImplementation:'same-window-page-ball'};
const fixedLayout = 'set_compact_chat_fixed_layout';
function nativeSurface(f, snapshot) {
    f.pet.w.nekoChatSurfaceProtocol = {dispatchCommand: async command => {
        assert.equal(command.kind, 'get-snapshot');
        return {accepted:true, snapshot:clone(snapshot)};
    }};
}

test('the native ball expands under a layout guard that ends before the first interactive probe', async t => {
    const f = await pair(t);
    nativeSurface(f, ball);
    f.open(send);
    await settle();
    assert.deepEqual(f.commands.map(c => c.action), [
        'yui_guide_tutorial_lifecycle_started', 'yui_guide_' + fixedLayout, 'yui_guide_prepare_compact_chat'
    ]);
    const visit = f.commands[0].tutorialRunId;
    const fixed = () => f.relays(fixedLayout).map(c => c.fixed);
    assert.deepEqual(fixed(), [true]);
    f.prepare({requestId:'obsolete'});
    f.prepare({tutorialRunId:'obsolete'});
    await f.advance(300);
    assert.deepEqual(fixed(), [true]);
    assert.deepEqual(f.traffic, []);
    f.prepare();
    assert.deepEqual(fixed(), [true,false]);
    assert.equal(f.packets('probe').length, 0);
    f.prepare();
    await f.advance(220);
    assert.equal(f.opened.length, 1);
    f.opened[0].done({method:'button'});
    await settle();
    f.open(choice);
    await f.advance(220);
    assert.equal(f.opened.length, 2);
    f.close();
    assert.deepEqual(fixed(), [true,false]);
    assert.ok(f.commands.every(c => c.tutorialRunId === visit && c.requestId === visit));
    assert.equal(f.relays('restore_compact_chat')[0].wasCollapsed, true);
});

test('negative ready, timeout, cancellation and a failed native prepare release the ball guard once', async t => {
    for (const event of ['denied','timeout','cancel','prepare-error','pagehide']) {
        const f = await pair(t);
        nativeSurface(f, ball);
        if (event === 'prepare-error') {
            const native = f.pet.w.nekoTutorialOverlay.relayToChat;
            f.pet.w.nekoTutorialOverlay.relayToChat = data => {
                if (data.action === 'yui_guide_prepare_compact_chat') throw Error('gone');
                native(data);
            };
        }
        const replies = f.open();
        await settle();
        if (event === 'denied') f.prepare({ready:false});
        if (event === 'timeout') await f.advance(13000);
        if (event === 'cancel') f.close();
        if (event === 'pagehide') f.pet.emit('pagehide');
        if (event !== 'prepare-error') f.prepare();
        f.close();
        await settle();
        assert.equal(replies.length, 1, event);
        assert.equal(replies[0].ok, false);
        assert.deepEqual(f.relays(fixedLayout).map(c => c.fixed), [true,false], event);
        assert.equal(f.relays('tutorial_lifecycle_ended').length, 1);
        assert.deepEqual(f.traffic, []);
    }
});

test('guarding a ball never changes the ordinary, closed, standalone or occupied presentation', async t => {
    for (const patch of [
        expanded, {surfaceMode:'full'}, {hostKind:'standalone'}, {visible:false},
        {compactPresentation:'minimized-external-ball'}, {suppressions:['user-closed']},
        {ownerLease:{owner:'game'}}, {activeGameRoute:{active:true}}, {hostDragActive:true},
    ]) {
        const f = await pair(t);
        nativeSurface(f, {...ball,...patch});
        f.open();
        await settle();
        assert.equal(f.relays('prepare_compact_chat').length, 1);
        f.close();
        assert.equal(f.relays(fixedLayout).length, 0, JSON.stringify(patch));
    }
});

function observeCues(f) {
    const seen = [];
    f.chat.w.NekoChatWindow.practice.setCue = (node, data) => {
        assert.equal(node, f.root);
        seen.push(clone(data));
        return true;
    };
    return seen;
}

test('a passive opening uses the already expanded visit and the next active step keeps that lease', async t => {
    const f = await pair(t);
    const reads = [], seen = observeCues(f);
    f.pet.w.nekoChatSurfaceProtocol = {dispatchCommand: async command => {
        reads.push(clone(command));
        return {accepted:true, snapshot:expanded};
    }};
    const replies = f.open(passive);
    await settle();
    assert.deepEqual(reads, [{kind:'get-snapshot'}]);
    f.prepare();
    await f.advance(230);
    assert.equal(replies[0].ok, true);
    assert.equal(f.last('open').payload.step.onlyIfExpanded, true);
    assert.equal(f.pet.w.NekoYui15Chat.cue(send.runId,'hello'), true);
    await settle();
    assert.deepEqual(seen, [{runId:'lesson', stepId:'intro', text:'hello'}]);
    const next = f.open(send);
    assert.equal(f.pet.w.NekoYui15Chat.cue(send.runId,'too early'), false);
    await f.advance(230);
    f.opened.at(-1).done({method:'enter'});
    await settle();
    assert.equal(next[0].ok, true);
    f.open({...passive, stepId:'after'});
    await f.advance(230);
    assert.equal(f.opened.length, 3);
    assert.equal(f.relays('prepare_compact_chat').length, 1);
    assert.equal(reads.length, 1);
    f.close();
});

test('a passive visit cannot switch, revive or displace another native window or its owner', async t => {
    const f = await pair(t);
    for (const [patch, reason] of [
        [{surfaceMode:'full'}, 'inactive'],
        [{basePresentation:'minimized'}, 'inactive'],
        [{compactPresentation:'minimized-self-ball'}, 'inactive'],
        [{compactPresentation:'minimized-external-ball'}, 'inactive'],
        [{ownerLease:{owner:'tutorial'}}, 'inactive'],
        [{ownerLease:{owner:'audio-message'}}, 'inactive'],
        [{activeGameRoute:{active:true}}, 'inactive'],
        [{hostDragActive:true}, 'inactive'],
        [{suppressions:['user-closed']}, 'inactive'],
        [{visible:false,compactPresentation:'hidden'}, 'unavailable'],
    ]) {
        f.pet.w.nekoChatSurfaceProtocol = {dispatchCommand:async () => ({
            accepted:true, snapshot:{...expanded,...patch}
        })};
        const replies = f.open(passive);
        await settle();
        assert.equal(replies[0]?.reason, reason);
        assert.equal(f.pet.w.NekoYui15Chat.cue(passive.runId,'ignored'), false);
    }
    assert.deepEqual(f.commands, []);
    assert.deepEqual(f.traffic, []);
    await f.begin(send);
    assert.equal(f.opened.length, 1);
    f.close();
});

test('cancelling or replacing the desktop host during the preview read cannot prepare chat', async t => {
    for (const replace of [false, true]) {
        const f = await pair(t);
        let resolve;
        f.pet.w.nekoChatSurfaceProtocol = {dispatchCommand:() => new Promise(done => { resolve = done; })};
        const replies = f.open(passive);
        if (replace) f.pet.w.nekoChatSurfaceProtocol = {};
        else f.close();
        resolve({accepted:true, snapshot:expanded});
        await f.advance(15000);
        assert.equal(replies[0]?.ok, false);
        assert.deepEqual(f.commands, []);
        assert.deepEqual(f.traffic, []);
    }
});

test('a line never resets the pending tool, sends a draft, or repeats on animation frames', async t => {
    const f = await pair(t);
    const seen = observeCues(f);
    const {cue} = f.pet.w.NekoYui15Chat;
    f.hold.add('ready');
    const replies = await f.begin({...send, action:'drop'});
    const ready = f.last('ready');
    assert.equal(cue(send.runId,'not ready'), false);
    f.deliver(f.pet, ready);
    assert.equal(cue('other','wrong lesson'), false);
    assert.equal(cue(send.runId,{}), false);
    assert.equal(cue(send.runId,'x'.repeat(2049)), false);
    for (let i = 0; i < 120; ++i) assert.equal(cue(send.runId,'first bite'), true);
    f.deliver(f.pet, ready);
    assert.equal(cue(send.runId,'next phrase'), true);
    assert.equal(cue(send.runId,''), true);
    await settle();
    assert.deepEqual(seen.map(o => o.text), ['first bite','next phrase','']);
    assert.deepEqual(f.packets('cue').map(({payload}) => payload.seq), [1,2,3]);
    for (const {payload} of f.packets('cue')) {
        assert.deepEqual(Object.keys(payload).sort(),
            ['action','kind','runId','seq','stepId','text','ticket','uid','visit']);
        assert.equal(payload.ticket, ready.payload.ticket);
    }
    assert.deepEqual(replies, []);
    assert.equal(f.opened.length, 1);
    f.opened[0].done({method:'button'});
    await settle();
    assert.equal(replies[0]?.ok, true);
    assert.equal(cue(send.runId,'after the tool'), true);
    await settle();
    assert.equal(seen.at(-1).text, 'after the tool');
    f.close();
    assert.equal(cue(send.runId,'after closing'), false);
});

test('only the latest cue for this exact sender, step, ticket, visit and avatar can paint', async t => {
    const f = await pair(t);
    const seen = observeCues(f);
    const {cue} = f.pet.w.NekoYui15Chat;
    await f.begin();
    f.hold.add('cue');
    cue(send.runId,'first');
    const stale = f.last('cue');
    cue(send.runId,'second');
    const newest = f.last('cue');
    for (const change of [{uid:'wrong'},{visit:'wrong'},{runId:'wrong'},{stepId:'wrong'},
        {ticket:'wrong'},{seq:0},{seq:1.5},{seq:Number.MAX_SAFE_INTEGER+1},{text:{}},{text:'x'.repeat(2049)}]) {
        f.deliver(f.chat, newest, change);
    }
    f.deliver(f.chat, newest, {}, {senderId:'other'});
    f.deliver(f.chat, newest, {}, {senderRole:'compact-chat'});
    assert.deepEqual(seen, []);
    f.deliver(f.chat, newest);
    f.deliver(f.chat, stale);
    f.deliver(f.chat, newest);
    assert.deepEqual(seen.map(o => o.text), ['second']);
    f.open(send); // same step id, different ticket
    await f.advance(250);
    f.deliver(f.chat, stale, {seq:3});
    assert.equal(seen.length, 1);
    f.chat.uid = 'another';
    cue(send.runId,'wrong avatar');
    f.deliver(f.chat, f.last('cue'));
    f.pet.uid = 'another';
    assert.equal(cue(send.runId,'new owner'), false);
    f.chat.uid = f.pet.uid = 'fixture';
    f.close();
    await settle();
    f.deliver(f.chat, stale, {seq:4});
    assert.equal(seen.length, 1);
});

test('Web preview preserves full chat, updates in place, and respects a close during bundle loading', async t => {
    const dom = new JSDOM('<div id="react-chat-window-overlay"><div id="react-chat-window-root"></div></div>',
        {url:'http://localhost/',runScripts:'outside-only'});
    const w = dom.window, doc = w.document;
    t.after(() => w.close());
    const root = doc.getElementById('react-chat-window-root');
    const drawn = [];
    let mode = 'full', opens = 0, mounted = 0, resume;
    w.reactChatWindowHost = {
        getChatSurfaceMode: () => mode,
        openWindow: () => { opens++; },
        ensureBundleLoaded: () => new Promise(done => { resume = done; }),
    };
    w.NekoChatWindow = {practice:{
        open(node, step) {
            assert.equal(node, root);
            mounted++;
            const el = doc.createElement('div');
            el.dataset.yui15Step = step.stepId;
            node.replaceChildren(el);
            return true;
        },
        setCue(node, data) {
            assert.equal(node, root);
            drawn.push(clone(data));
            return true;
        },
        close() { root.replaceChildren(); },
    }};
    source.runInContext(dom.getInternalVMContext());
    const api = w.NekoYui15Chat;
    const view = api.open(passive);
    resume();
    assert.equal((await view).ok, true);
    assert.equal(api.cue(send.runId,'preview'), true);
    assert.equal(api.cue(send.runId,''), true);
    assert.deepEqual(drawn.map(d => d.text), ['preview','']);
    assert.equal(mode, 'full');
    api.close(send.runId);
    assert.equal(api.cue(send.runId,'late'), false);
    const again = api.open(passive);
    root.parentElement.hidden = true;
    resume();
    assert.equal((await again).reason, 'inactive');
    root.parentElement.hidden = false;
    mode = 'minimized';
    assert.equal((await api.open(passive)).reason, 'inactive');
    assert.equal(opens, 0);
    assert.equal(mounted, 1);
});

test('the pet waits for identity, matching native readiness and a late compact bus without replaying a step', async t => {
    const f = await pair(t, { lateBus: true });
    assert.equal(f.pet.w.document.body.className, '');
    f.pet.uid = '';
    const replies = f.open({ ...send, fixedDraft: true, callback: 'ignore',
        messages: [{ role: 'assistant', text: 'hello', blocks: ['ignore'] }] });
    await f.advance(550);
    assert.equal(f.commands.length, 0);
    f.pet.uid = 'fixture';
    await f.advance(200);
    assert.equal(f.relays('tutorial_lifecycle_started').length, 1);
    assert.equal(f.relays('prepare_compact_chat').length, 1);
    assert.equal(f.relays('prepare_compact_chat')[0].ownerHeartbeat, true);
    f.prepare({ requestId: 'old' });
    f.prepare({ tutorialRunId: 'old' });
    await f.advance(720);
    assert.deepEqual(f.traffic, []);
    f.prepare();
    f.prepare();
    await f.advance(720);
    assert.ok(f.packets('probe').length >= 2);
    assert.equal(f.packets('open').length, 0);
    f.connect();
    await f.advance(2500);
    assert.equal(f.opened.length, 1);
    assert.equal(f.packets('open').length, 1);
    const request = f.last('open').payload;
    assert.deepEqual(request.step, { ...send, fixedDraft: true, messages: [{ role: 'assistant', text: 'hello', time: '' }] });
    assert.ok(f.packets('probe').every(({ payload }) => !payload.step && payload.ticket === request.ticket));
    assert.equal(f.chat.w.document.activeElement, f.root.querySelector('textarea'));
    f.opened[0].done({ method: 'enter', matched: true, text: 'never relay typed input' });
    await settle();
    assert.deepEqual(replies, [{ ok: true, action: 'send', runId: 'lesson', stepId: 'first', method: 'enter', matched: true }]);
    assert.equal(JSON.stringify(f.traffic).includes('never relay typed input'), false);
    f.close();
});

test('only the correct visit, identity, ticket, role and pinned compact window can advance a choice', async t => {
    const f = await pair(t);
    // Native IPC may use a numeric webContents id instead of a browser bus string.
    f.pet.id = 12;
    f.chat.id = 17;
    f.hold.add('available');
    const replies = f.open(choice);
    f.prepare();
    await f.advance(200);
    const offer = f.last('available');
    for (const change of [{ uid: 'other' }, { ticket: 'stale' }, { visit: 'old' }, { runId: 'old' }]) {
        f.deliver(f.pet, offer, change);
    }
    f.deliver(f.pet, offer, {}, { senderRole: 'pet' });
    f.deliver(f.pet, offer, {}, { senderId: 0 });
    f.deliver(f.pet, offer, {}, { senderId: undefined });
    assert.equal(f.packets('open').length, 0);
    f.deliver(f.pet, offer);
    await settle();
    assert.equal(f.opened.length, 1);
    const ready = f.last('ready');
    const result = { runId: 'lesson', stepId: 'second', action: 'choice', ok: true, choiceId: 'b' };
    for (const change of [{ ticket: 'wrong' }, { uid: 'other' }, { visit: 'old' }, { runId: 'other' }]) {
        f.deliver(f.pet, ready, { kind: 'result', result, ...change });
    }
    for (const change of [{ stepId: 'first' }, { action: 'send' }, { runId: 'other' }, { choiceId: 'unknown' }]) {
        f.deliver(f.pet, ready, { kind: 'result', result: { ...result, ...change } });
    }
    f.deliver(f.pet, ready, { kind: 'result', result }, { senderId: 'different-chat' });
    f.deliver(f.pet, ready, { kind: 'left' }, { senderId: 'different-chat' });
    await settle();
    assert.deepEqual(replies, []);
    assert.equal(f.pet.cancels, 0);
    f.opened[0].done({ choiceId: 'a' });
    await settle();
    assert.deepEqual(replies, [{ ...result, choiceId: 'a' }]);
    f.close();
});

test('the pet requires ready from the selected compact window before accepting a successful reply', async t => {
    const f = await pair(t);
    f.hold.add('ready');
    const replies = await f.begin();
    const ready = f.last('ready');
    const result = { runId: 'lesson', stepId: 'first', action: 'send', ok: true, method: 'button' };
    f.deliver(f.pet, ready, {}, { senderId: 'old-chat' });
    f.deliver(f.pet, ready, { kind: 'result', result });
    await settle();
    assert.deepEqual(replies, []);
    f.deliver(f.pet, ready);
    f.opened[0].done({ method: 'enter' });
    await settle();
    assert.deepEqual(replies, [{ ...result, method: 'enter' }]);
    f.close();
});

// React may accept a click as soon as the overlay appears, while the
// asynchronous host is still waiting for its expanded window bounds.
function deferExpansion(f) {
    const overlay = f.chat.w.document.getElementById('react-chat-window-overlay');
    overlay.hidden = true;
    let expanded;
    f.chat.w.reactChatWindowHost.openWindow = () => new Promise(resolve => {
        overlay.hidden = false;
        expanded = resolve;
    });
    return () => expanded({ opened: true });
}

test('a click during window expansion is delivered exactly once after ready', async t => {
    const f = await pair(t);
    const expand = deferExpansion(f);
    const replies = await f.begin();
    f.opened[0].done({ method: 'button' });
    await settle();
    assert.equal(f.packets('result').length, 0);
    expand();
    await f.advance(300);
    assert.deepEqual(f.traffic.slice(-2).map(e => e.payload.kind), ['ready', 'result']);
    assert.equal(f.packets('result').length, 1);
    assert.deepEqual(replies, [{ runId: 'lesson', stepId: 'first', action: 'send', ok: true, method: 'button' }]);
    f.close();
});

test('cancelling during expansion discards an early click even if the host later opens', async t => {
    const f = await pair(t);
    const expand = deferExpansion(f);
    const replies = await f.begin();
    f.opened[0].done({ method: 'button' });
    await settle();
    f.close();
    await settle();
    expand();
    await f.advance(500);
    assert.deepEqual(replies.map(r => r.reason), ['cancelled']);
    assert.equal(f.packets('ready').length, 0);
    assert.equal(f.packets('result').some(e => e.payload.result.ok), false);
    assert.equal(f.closed.length, 1);
});

test('two steps reuse one native preparation and one heartbeat, never an old ticket or pending callback', async t => {
    const f = await pair(t);
    const first = await f.begin();
    const previous = f.last('ready'), probe = f.last('probe'), request = f.last('open');
    const second = f.open(choice);
    await f.advance(500);
    assert.equal(first[0].reason, 'cancelled');
    const tickets = f.packets('open').map(e => e.payload.ticket);
    assert.equal(new Set(tickets).size, 2);
    assert.equal(f.relays('prepare_compact_chat').length, 1);
    assert.equal(f.opened.length, 2);
    f.deliver(f.chat, probe);
    f.deliver(f.chat, request);
    await settle();
    assert.equal(f.opened.length, 2);
    f.opened[0].done({ method: 'button' });
    f.deliver(f.pet, previous, { kind: 'result', result: { ...choice, ok: true, choiceId: 'a' } });
    f.close('wrong-lesson');
    await f.advance(19000);
    assert.deepEqual(second, []);
    assert.ok(f.root.hasAttribute('data-yui15-practice'));
    assert.deepEqual(f.relays('compact_chat_heartbeat').map(c => c.sequence), [1, 2, 3, 4, 5, 6]);
    assert.equal(f.packets('alive').length, 6);
    f.opened[1].done({ choiceId: 'b' });
    await settle();
    assert.equal(second[0].choiceId, 'b');
    f.close();
    f.close();
    await f.advance(18000);
    assert.equal(f.packets('ping').length, 6);
    assert.equal(f.closed.length, 1);
    assert.equal(f.pet.listeners.size, 0);
    assert.equal(f.relays('restore_compact_chat').length, 1);
    const restore = f.relays('restore_compact_chat')[0];
    assert.equal(restore.requestId, f.relays('prepare_compact_chat')[0].requestId);
    assert.equal(restore.wasCollapsed, true);
    assert.equal(restore.restoreFromPrepareSnapshot, true);
    assert.equal(f.relays('tutorial_lifecycle_ended').length, 1);
});

test('the compact offer belongs to its exact pet, run and uid; another owner cannot consume or revoke it', async t => {
    const f = await pair(t);
    f.hold.add('open');
    f.open();
    f.prepare();
    await f.advance(250);
    const request = f.last('open');
    f.deliver(f.chat, request, {}, { senderId: 'past-pet' });
    f.deliver(f.chat, request, { ticket: 'wrong' });
    f.deliver(f.chat, request, { runId: 'other', step: { ...send, runId: 'other' } });
    f.chat.uid = 'changed';
    f.deliver(f.chat, request, { uid: 'changed' });
    f.chat.uid = 'fixture';
    await settle();
    assert.equal(f.opened.length, 0);
    f.deliver(f.chat, request, { kind: 'close' }, { senderId: 'past-pet' });
    f.deliver(f.chat, request);
    f.deliver(f.chat, request);
    await settle();
    assert.equal(f.opened.length, 1);
    f.deliver(f.chat, request, { kind: 'close' }, { senderId: 'past-pet' });
    assert.equal(f.closed.length, 0);
    f.close();
    await settle();
    assert.equal(f.closed.length, 1);
});

test('a delayed probe and open cannot restart a visit after cancellation or replace a fresh visit', async t => {
    const f = await pair(t);
    const pending = await f.begin();
    const probe = f.last('probe'), request = f.last('open'), ready = f.last('ready');
    f.close();
    await settle();
    assert.equal(pending[0].reason, 'cancelled');
    const close = f.last('close');
    f.deliver(f.chat, probe);
    f.deliver(f.chat, request);
    await settle();
    assert.equal(f.opened.length, 1);
    assert.equal(f.root.hasAttribute('data-yui15-practice'), false);
    const next = f.open();
    assert.equal(f.relays('prepare_compact_chat').length, 2);
    f.prepare({ requestId: probe.payload.visit, tutorialRunId: probe.payload.visit });
    await f.advance(400);
    assert.equal(f.opened.length, 1);
    f.prepare();
    await f.advance(400);
    assert.equal(f.opened.length, 2);
    assert.notEqual(f.last('open').payload.visit, request.payload.visit);
    f.deliver(f.chat, close);
    f.deliver(f.pet, ready, { kind: 'left' });
    f.opened[0].done({ method: 'enter' });
    await settle();
    assert.deepEqual(next, []);
    assert.equal(f.closed.length, 1);
    f.opened[1].done({ method: 'button' });
    await settle();
    assert.equal(next[0].method, 'button');
    f.close();
});

test('a native refusal, a startup timeout and closing before ready all stop polling and restore once', async t => {
    const f = await pair(t);
    for (const [index, reason] of ['unavailable', 'unavailable', 'cancelled'].entries()) {
        const replies = f.open();
        if (index === 0) f.prepare({ ready: false });
        if (index === 1) await f.advance(13000);
        if (index === 2) f.pet.emit('neko:tutorial-skipped');
        f.prepare();
        await f.advance(2000);
        assert.equal(replies[0]?.reason, reason);
        assert.equal(f.relays('restore_compact_chat').length, index + 1);
        assert.equal(f.pet.listeners.size, 0);
        assert.equal(f.packets('probe').length, 0);
    }
    assert.equal(f.opened.length, 0);
});

test('a negative native ready after preparation revokes the visit and ignores a late submit', async t => {
    const f = await pair(t);
    const replies = await f.begin();
    f.prepare({ ready: false });
    await settle();
    f.opened[0].done({ method: 'enter' });
    await f.advance(5000);
    assert.deepEqual(replies.map(r => r.reason), ['unavailable']);
    assert.equal(f.pet.cancels, 1);
    assert.equal(f.closed.length, 1);
    assert.equal(f.relays('compact_chat_heartbeat').length, 0);
});

test('closing during bundle load removes listeners and cannot mount the delayed step', async t => {
    const f = await pair(t);
    let resume;
    f.chat.w.reactChatWindowHost.ensureBundleLoaded = () => new Promise(resolve => { resume = resolve; });
    const replies = f.open();
    f.prepare();
    await f.advance(600);
    assert.ok(f.root.hasAttribute('data-yui15-practice'));
    f.close();
    await settle();
    resume();
    await f.advance(500);
    assert.equal(replies[0].reason, 'cancelled');
    assert.equal(f.root.hasAttribute('data-yui15-practice'), false);
    assert.equal(f.opened.length, 0);
    assert.equal(f.packets('ready').length, 0);
});

test('a lost pair expires on both sides; foreign liveness cannot keep a stale renderer alive', async t => {
    const f = await pair(t);
    const replies = await f.begin();
    f.hold.add('ping');
    f.hold.add('close');
    const old = f.last('ready');
    for (let i = 0; i < 7; i++) {
        f.deliver(f.pet, old, { kind: 'alive' }, { senderId: 'different-chat' });
        await f.advance(3000);
    }
    assert.equal(f.pet.cancels, 1);
    assert.equal(replies[0]?.reason, 'unavailable');
    assert.equal(f.closed.length, 1);
    assert.equal(f.pet.listeners.size, 0);
    assert.equal(f.root.hasAttribute('data-yui15-practice'), false);
});

test('a completed step retains its lease until close and notices a departed chat', async t => {
    const f = await pair(t, { native: false });
    const replies = await f.begin({ ...send, action: 'view' });
    assert.equal(replies[0].ok, true);
    f.chat.emit('pagehide');
    await f.advance(4000);
    assert.equal(f.pet.cancels, 1);
    assert.equal(f.closed.length, 1);
    assert.equal(f.pet.listeners.size, 0);
    assert.deepEqual(f.commands, []);
});

test('a restored chat page listens again only once and starts with a new visit', async t => {
    const f = await pair(t);
    await f.begin();
    const old = f.last('open');
    assert.equal(f.chat.listeners.size, 1);
    f.chat.w.dispatchEvent(new f.chat.w.PageTransitionEvent('pagehide', { persisted: true }));
    await settle();
    assert.equal(f.chat.listeners.size, 0);
    f.chat.w.dispatchEvent(new f.chat.w.PageTransitionEvent('pageshow', { persisted: true }));
    assert.equal(f.chat.listeners.size, 1);
    const next = f.open();
    f.prepare();
    await f.advance(450);
    assert.notEqual(f.last('open').payload.visit, old.payload.visit);
    assert.equal(f.opened.length, 2);
    f.opened[1].done({ method: 'button' });
    await settle();
    assert.equal(next[0]?.ok, true);
    assert.equal(f.packets('available').length, 2);
    f.close();
});

test('character replacement closes the old lesson and cannot display its draft on the new owner', async t => {
    const f = await pair(t);
    const replies = await f.begin();
    const request = f.last('open');
    f.pet.uid = f.chat.uid = 'replacement';
    f.chat.emit('chat-avatar-display-updated');
    f.pet.emit('chat-avatar-display-updated');
    await f.advance(600);
    f.deliver(f.chat, request);
    assert.equal(f.opened.length, 1);
    assert.equal(f.closed.length, 1);
    assert.equal(f.pet.cancels, 1);
    assert.equal(replies[0]?.ok, false);
    const next = f.open();
    f.prepare();
    await f.advance(400);
    assert.equal(f.last('open').payload.uid, 'replacement');
    assert.equal(f.opened.length, 2);
    f.opened[1].done({ method: 'button' });
    await settle();
    assert.equal(next[0].ok, true);
    f.close();
});

test('theater takeover removes the local practice surface synchronously without refocusing it', async t => {
    const f = await pair(t);
    const replies = await f.begin();
    f.chat.emit('neko:theater-before-draft');
    assert.deepEqual(f.closed, [{ runId: send.runId, restoreFocus: false }]);
    assert.equal(f.root.hasAttribute('data-yui15-practice'), false);
    await settle();
    assert.equal(replies[0].ok, false);
    assert.equal(f.pet.cancels, 1);
    assert.equal(f.relays('restore_compact_chat').length, 1);
});
