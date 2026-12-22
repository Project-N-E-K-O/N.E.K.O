'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const ROOT = fs.existsSync(path.join(process.cwd(), 'frontend/app-shell/src/foundation/cross-window-chat-mirror.ts'))
    ? process.cwd()
    : path.resolve(__dirname, '../..');
const { foundationScript } = require(path.join(ROOT, 'tests/frontend/foundation-source.cjs'));
const MIRROR_SRC = foundationScript('cross-window-chat-mirror');
const APP_SRC = foundationScript('app');

function createMirrorPeer({ mode = 'bc', hub = null, relay = null, binding = null } = {}) {
    const listeners = new Map();
    const sent = [];
    const openedChannels = [];
    const events = [];
    const listeningEvents = [];
    const orderLog = [];
    const messages = new Map();

    class CustomEvent {
        constructor(type, init) {
            this.type = type;
            this.detail = init ? init.detail : undefined;
        }
    }

    const win = {
        CustomEvent,
        addEventListener(type, fn) {
            if (!listeners.has(type)) listeners.set(type, new Set());
            listeners.get(type).add(fn);
        },
        removeEventListener(type, fn) {
            listeners.get(type)?.delete(fn);
        },
        dispatchEvent(ev) {
            if (ev.type === 'neko:chat-mirror') {
                events.push(ev.detail);
                orderLog.push(`event:${ev.detail.type}`);
            } else if (ev.type === 'neko:listening-context') {
                listeningEvents.push(ev.detail);
            }
            for (const fn of [...(listeners.get(ev.type) || [])]) fn(ev);
            return true;
        },
        reactChatWindowHost: {
            appendMessage(msg) {
                messages.set(msg.id, structuredClone(msg));
                orderLog.push(`host:append:${msg.id}`);
            },
            updateMessage(id, patch) {
                const existing = messages.get(id) || { id };
                Object.assign(existing, structuredClone(patch));
                messages.set(id, existing);
                orderLog.push(`host:update:${id}`);
            },
        },
        console: { log() {}, warn() {}, error() {} },
    };

    if (binding) {
        win.document = { documentElement: { getAttribute: key => key === 'data-neko-role-runtime' ? '1' : null } };
        win.appState = {};
        win.lanlan_config = { lanlan_name: binding.name };
        win.nekoWindowRole = { pinnedName: binding.pin };
        win.appChatAvatarState = { getIdentity: () => binding.identity };
    }
    if (mode === 'ipc') {
        win.nekoElectronMusicBridge = {
            send(evt) {
                sent.push(structuredClone(evt));
                if (relay) relay(structuredClone(evt));
            },
        };
    }

    class FakeBroadcastChannel {
        constructor(name) {
            this.name = name;
            this.onmessage = null;
            this.closed = false;
            openedChannels.push(this);
            if (hub) hub.add(this);
        }
        postMessage(data) {
            const copy = structuredClone(data);
            sent.push(copy);
            if (!hub) return;
            for (const peer of [...hub]) {
                if (peer !== this && !peer.closed && peer.name === this.name && peer.onmessage) {
                    peer.onmessage({ data: structuredClone(copy) });
                }
            }
        }
        close() {
            this.closed = true;
            if (hub) hub.delete(this);
        }
    }

    const sandbox = {
        window: win,
        globalThis: win,
        CustomEvent,
        BroadcastChannel: FakeBroadcastChannel,
        console: win.console,
        Date,
        Math,
        Object,
    };
    win.window = win;
    vm.createContext(sandbox);
    vm.runInContext(MIRROR_SRC, sandbox, { filename: 'cross-window-chat-mirror.js' });

    return {
        win,
        sandbox,
        sent,
        openedChannels,
        events,
        listeningEvents,
        orderLog,
        messages,
        evalAgain() {
            vm.runInContext(MIRROR_SRC, sandbox, { filename: 'cross-window-chat-mirror.js' });
        },
        receiveIpc(evt) {
            win.dispatchEvent(new CustomEvent('neko:electron-music-bridge', { detail: structuredClone(evt) }));
        },
        pagehide(persisted = false) {
            win.dispatchEvent({ type: 'pagehide', persisted });
        },
    };
}

test('cross-window-chat-mirror (Web BroadcastChannel): standalone append/update ordering, target routing, listening-context, pagehide, and idempotency', () => {
    const hub = new Set();
    const a = createMirrorPeer({ mode: 'bc', hub });
    const b = createMirrorPeer({ mode: 'bc', hub });
    const c = createMirrorPeer({ mode: 'bc', hub });

    assert.equal(a.openedChannels.length, 1);
    assert.equal(a.openedChannels[0].name, 'neko_chat_ui_mirror');

    // Double evaluation must be idempotent (no duplicate BroadcastChannel or double handlers).
    b.evalAgain();
    assert.equal(b.openedChannels.length, 1);

    // Local append + broadcast reaches peers, updates host BEFORE dispatching neko:chat-mirror, no echo back to sender.
    const msg = { id: 'm1', blocks: [{ type: 'text', text: 'hello' }] };
    a.win.__nekoMirrorChatAppend(a.win.reactChatWindowHost, msg);
    assert.equal(a.messages.get('m1').blocks[0].text, 'hello');
    assert.equal(a.events.length, 0, 'sender does not echo back to itself');
    assert.equal(b.messages.get('m1').blocks[0].text, 'hello');
    assert.deepEqual(b.orderLog, ['host:append:m1', 'event:append']);

    a.win.__nekoMirrorChatUpdate(a.win.reactChatWindowHost, 'm1', { blocks: [{ type: 'text', text: 'updated' }] });
    assert.equal(b.messages.get('m1').blocks[0].text, 'updated');
    assert.deepEqual(b.orderLog.slice(-2), ['host:update:m1', 'event:update']);

    // Targeted recommendation_snapshot reaches ONLY the requesting peer.
    b.win.__nekoBroadcastChatMirror({ type: 'recommendation_request', requestId: 'req-1' });
    assert.equal(a.events.length, 1);
    const requesterSenderId = a.events[0].sender;
    assert.ok(requesterSenderId);
    b.events.length = 0;
    c.events.length = 0;
    a.win.__nekoBroadcastChatMirror({
        type: 'recommendation_snapshot',
        target: requesterSenderId,
        messages: [msg],
    });
    assert.equal(b.events.length, 1, 'targeted snapshot reaches requester');
    assert.equal(b.events[0].type, 'recommendation_snapshot');
    assert.equal(c.events.length, 0, 'targeted snapshot is dropped by unrelated peers');

    // listening_context_* dispatches neko:listening-context without touching reactChatWindowHost or neko:chat-mirror.
    const bHostOpsBefore = b.orderLog.length;
    const bMirrorEventsBefore = b.events.length;
    a.win.__nekoBroadcastChatMirror({ type: 'listening_context_request', requestId: 'lc-1' });
    assert.equal(b.listeningEvents.length, 1);
    assert.equal(b.listeningEvents[0].requestId, 'lc-1');
    assert.equal(b.orderLog.length, bHostOpsBefore);
    assert.equal(b.events.length, bMirrorEventsBefore);

    // Persisted pagehide (bfcache) keeps channel open; non-persisted pagehide closes it.
    b.pagehide(true);
    assert.equal(b.openedChannels[0].closed, false);
    b.pagehide(false);
    assert.equal(b.openedChannels[0].closed, true);
    assert.equal(hub.has(b.openedChannels[0]), false);
});

test('cross-window-chat-mirror (Electron IPC): skips BroadcastChannel, relays chat_mirror, filters non-chat_mirror and cleans up on pagehide', () => {
    const peers = [];
    const relayFrom = (src) => (evt) => {
        for (const p of peers) {
            if (p !== src) p.receiveIpc(evt);
        }
    };
    const owner = createMirrorPeer({ mode: 'ipc', relay: (e) => relayFrom(owner)(e) });
    const follower = createMirrorPeer({ mode: 'ipc', relay: (e) => relayFrom(follower)(e) });
    peers.push(owner, follower);

    assert.equal(owner.openedChannels.length, 0, 'Electron IPC mode does not open redundant BroadcastChannel');
    assert.equal(follower.openedChannels.length, 0);

    // Append/update over IPC mirrors cleanly and preserves sender + type='chat_mirror'.
    owner.win.__nekoMirrorChatAppend(null, { id: 'ipc-1', blocks: [{ type: 'text', text: 'hi' }] });
    assert.equal(owner.sent.length, 1);
    assert.equal(owner.sent[0].type, 'chat_mirror');
    assert.equal(follower.messages.get('ipc-1').blocks[0].text, 'hi');
    assert.deepEqual(follower.orderLog, ['host:append:ipc-1', 'event:append']);

    // Self-echo over IPC is ignored; non-chat_mirror events (e.g. bar_state/coord) are ignored.
    owner.receiveIpc(owner.sent[0]);
    assert.equal(owner.events.length, 0);
    follower.receiveIpc({ sender: 'remote-music', type: 'bar_state', payload: { track: {} } });
    assert.equal(follower.events.length, 1);

    // Targeted recommendation_snapshot works over IPC.
    follower.win.__nekoBroadcastChatMirror({ type: 'recommendation_request', requestId: 'ipc-req' });
    const followerSenderId = owner.events[0].sender;
    owner.win.__nekoBroadcastChatMirror({ type: 'recommendation_snapshot', target: followerSenderId, messages: [] });
    assert.equal(follower.events.length, 2);
    assert.equal(follower.events[1].type, 'recommendation_snapshot');

    // Non-persisted pagehide unregisters the Electron bridge listener.
    follower.pagehide(false);
    owner.win.__nekoMirrorChatUpdate(null, 'ipc-1', { blocks: [{ type: 'text', text: 'after-hide' }] });
    assert.equal(follower.messages.get('ipc-1').blocks[0].text, 'hi', 'no updates processed after pagehide');
});

function boundRole(name, uid, epoch = 1, pin = name) {
    return { name, pin, identity: { name, uid, identityEpoch: epoch } };
}

for (const mode of ['bc', 'ipc']) {
    test('cross-window-chat-mirror ' + mode + ': same role only, including cards, images and targeted snapshots', () => {
        const hub = new Set();
        const same = createMirrorPeer({ mode, hub, binding: boundRole('A', 'a', 7, null) });
        const other = createMirrorPeer({ mode, hub, binding: boundRole('B', 'b') });
        const reused = createMirrorPeer({ mode, hub, binding: boundRole('A', 'new-a') });
        const old = createMirrorPeer({ mode, hub, binding: boundRole('old-A', 'a') });
        const peers = [same, other, reused, old];
        const owner = createMirrorPeer({ mode, hub, binding: boundRole('A', 'a'),
            relay: event => peers.forEach(peer => peer.receiveIpc(event)) });
        const host = owner.win.reactChatWindowHost;
        for (const type of ['link', 'image']) {
            owner.win.__nekoMirrorChatAppend(host, { id: type, author: 'A', role: 'assistant', blocks: [{ type }] });
            owner.win.__nekoMirrorChatUpdate(host, type, { status: 'ready' });
            assert.equal(same.messages.get(type).status, 'ready');
            assert.deepEqual(same.messages.get(type).blocks, [{ type }]);
            assert.equal(owner.messages.get(type).status, 'ready');
        }
        same.win.__nekoBroadcastChatMirror({ type: 'recommendation_request', character: 'A' });
        const target = same.sent[0].sender;
        owner.win.__nekoBroadcastChatMirror({ type: 'recommendation_snapshot', character: 'A',
            target: 'another-window', messages: [] });
        assert.equal(same.events.at(-1).type, 'update', 'matching the role cannot override target');
        owner.win.__nekoBroadcastChatMirror({ type: 'recommendation_snapshot', character: 'A', target, messages: [] });
        assert.equal(same.events.at(-1).type, 'recommendation_snapshot');
        assert.equal(same.events.at(-1).target, target);
        for (const peer of [other, reused, old]) {
            assert.equal(peer.messages.size, 0);
            assert.deepEqual(peer.events, []);
        }
    });

    test('cross-window-chat-mirror ' + mode + ': rollback keeps peer updates for retained cards, not old callbacks', () => {
        const binding = boundRole('A', 'a', 1, null);
        const recipient = createMirrorPeer({ mode, binding });
        const sender = createMirrorPeer({ mode, binding: boundRole('A', 'a', 8) });
        const send = patch => sender.win.__nekoMirrorChatUpdate(sender.win.reactChatWindowHost, 'card', patch);
        const deliver = event => mode === 'bc'
            ? recipient.openedChannels[0].onmessage({ data: structuredClone(event) })
            : recipient.receiveIpc(event);
        const win = recipient.win;
        const settle = (name, uid, epoch, reason) => {
            win.lanlan_config.lanlan_name = name;
            binding.identity = boundRole(name, uid, epoch).identity;
            win.dispatchEvent({ type: 'chat-avatar-display-updated',
                detail: { character_uid: uid, identityEpoch: epoch, reason } });
            win.appState.isSwitchingCatgirl = false;
            win.dispatchEvent({ type: 'neko-character-switch-settled' });
        };
        sender.win.__nekoMirrorChatAppend(sender.win.reactChatWindowHost,
            { id: 'card', author: 'A', status: 'pending' });
        deliver(sender.sent[0]);
        send({ status: 'queued' });
        const queued = structuredClone(sender.sent.at(-1));
        (mode === 'bc' ? queued : queued.payload).mirrorRole.at = 1;
        win.appState.isSwitchingCatgirl = true;
        binding.identity = null;
        deliver(sender.sent.at(-1));
        assert.equal(recipient.messages.get('card').status, 'pending');
        settle('A', 'a', 3, 'switch-rollback');
        deliver(queued);
        assert.equal(recipient.messages.get('card').status, 'pending');
        send({ status: 'ready' });
        deliver(sender.sent.at(-1));
        assert.equal(recipient.messages.get('card').status, 'ready');
        win.__nekoMirrorChatUpdate(win.reactChatWindowHost, 'card', { status: 'old callback' });
        assert.equal(recipient.messages.get('card').status, 'ready');
        assert.equal(recipient.sent.length, 0);

        settle('B', 'b', 5, 'identity');
        settle('A', 'a', 7, 'identity');
        send({ status: 'obsolete card' });
        deliver(sender.sent.at(-1));
        assert.equal(recipient.messages.get('card').status, 'ready', 'a committed switch retires the old card');
    });

    test('cross-window-chat-mirror ' + mode + ': unbound, mismatched or changing pages cannot deliver stale UI', () => {
        const binding = boundRole('A', 'a');
        const sender = createMirrorPeer({ mode, binding });
        const recipient = createMirrorPeer({ mode, binding: boundRole('A', 'a') });
        const host = sender.win.reactChatWindowHost;
        const send = () => sender.win.__nekoMirrorChatAppend(host, { id: 'first', author: 'A' });
        const receive = event => mode === 'bc'
            ? recipient.openedChannels[0].onmessage({ data: structuredClone(event) })
            : recipient.receiveIpc(event);
        binding.identity = null;
        send();
        sender.win.__nekoMirrorChatUpdate(host, 'first', { status: 'local' });
        assert.equal(sender.messages.get('first').status, 'local');
        assert.equal(sender.sent.length, 0, 'local rendering does not need a mirror identity');
        binding.identity = boundRole('A', 'a').identity;
        sender.win.__nekoMirrorChatUpdate(host, 'first', { status: 'ready' });
        assert.equal(sender.messages.get('first').status, 'ready');
        assert.equal(sender.sent.length, 0, 'do not send a patch for a local-only card');
        sender.win.appState.isSwitchingCatgirl = true;
        send();
        sender.win.appState.isSwitchingCatgirl = false;
        sender.win.nekoWindowRole.pinnedName = 'B';
        send();
        sender.win.nekoWindowRole.pinnedName = 'A';
        sender.win.__nekoMirrorChatAppend(host, { id: 'wrong', author: 'B', role: 'assistant' });
        assert.equal(sender.sent.length, 0);
        send();
        assert.equal(sender.sent.length, 1);
        const queued = structuredClone(sender.sent[0]);
        const body = mode === 'bc' ? queued : queued.payload;
        body.mirrorRole.at = 1;
        recipient.win.dispatchEvent({ type: 'neko-character-switch-settled' });
        receive(queued);
        assert.equal(recipient.messages.size, 0, 'returning to A cannot revive an old queued card');
        recipient.win.appState.isSwitchingCatgirl = true;
        receive(sender.sent[0]);
        recipient.win.appState.isSwitchingCatgirl = false;
        recipient.win.lanlan_config.lanlan_name = 'B';
        receive(sender.sent[0]);
        assert.equal(recipient.messages.size, 0);
        binding.identity = null;
        sender.win.nekoWindowRole.pinnedName = sender.win.lanlan_config.lanlan_name = 'B';
        sender.win.__nekoMirrorChatUpdate(host, 'first', { status: 'late' });
        assert.notEqual(sender.messages.get('first').status, 'late', 'B is known before its UID is ready');
        binding.identity = boundRole('B', 'b', 2).identity;
        sender.win.__nekoMirrorChatUpdate(host, 'first', { status: 'late' });
        assert.equal(sender.sent.length, 1, 'do not re-label an old patch under B');
        assert.notEqual(sender.messages.get('first').status, 'late');
    });
}

function createAppTutorialSandbox({ readyState = 'loading', barrier = null, initFn = null } = {}) {
    const docListeners = new Map();
    const winListeners = new Map();
    const timers = [];

    const doc = {
        readyState,
        addEventListener(type, fn) {
            if (!docListeners.has(type)) docListeners.set(type, new Set());
            docListeners.get(type).add(fn);
        },
        getElementById() { return null; },
        querySelector() { return null; },
    };

    const win = {
        location: { pathname: '/' },
        appState: { dom: {} },
        addEventListener(type, fn) {
            if (!winListeners.has(type)) winListeners.set(type, new Set());
            winListeners.get(type).add(fn);
        },
        removeEventListener(type, fn) {
            winListeners.get(type)?.delete(fn);
        },
        setTimeout(fn) {
            timers.push(fn);
            return timers.length;
        },
        clearTimeout() {},
        setInterval() { return 1; },
        clearInterval() {},
        console: { log() {}, warn() {}, error() {} },
    };
    if (barrier) {
        win.waitForStorageLocationStartupBarrier = barrier;
    }
    if (initFn) {
        win.initUniversalTutorialManager = initFn;
    }
    win.window = win;
    win.document = doc;

    const sandbox = {
        window: win,
        document: doc,
        localStorage: { getItem() { return null; }, setItem() {}, removeItem() {} },
        setTimeout: win.setTimeout,
        clearTimeout: win.clearTimeout,
        setInterval: win.setInterval,
        clearInterval: win.clearInterval,
        console: win.console,
        Promise,
        Object,
        Date,
        Symbol,
    };
    if (initFn) {
        sandbox.initUniversalTutorialManager = initFn;
    }

    vm.createContext(sandbox);
    vm.runInContext(APP_SRC, sandbox, { filename: 'static/app/app.js' });

    return {
        win,
        sandbox,
        timers,
        fireDomContentLoaded() {
            for (const fn of [...(docListeners.get('DOMContentLoaded') || [])]) fn();
        },
    };
}

test('app.js tutorial bootstrap: awaits storage barrier, respects canContinue=false, sets pending/initialized idempotently, and handles mobile false', async () => {
    // 1. Waits for storage barrier before calling initUniversalTutorialManager, then sets __universalTutorialManagerInitialized = true.
    let resolveBarrier;
    let barrierCalls = 0;
    let initCalls = 0;
    const sb1 = createAppTutorialSandbox({
        readyState: 'loading',
        barrier: () => {
            barrierCalls += 1;
            return new Promise((r) => { resolveBarrier = r; });
        },
        initFn: async () => {
            initCalls += 1;
            sb1.win.isNekoHomeTutorialPending = true;
            return true;
        },
    });
    sb1.fireDomContentLoaded();
    await Promise.resolve();
    assert.equal(barrierCalls, 1);
    assert.equal(initCalls, 0, 'must not init tutorial before storage barrier resolves');

    // Re-entrant duplicate call while awaiting barrier does not double-invoke init.
    const dupPromise = sb1.win.initUniversalTutorialManagerAfterStorageBarrier();
    resolveBarrier({ canContinue: true });
    await dupPromise;
    await Promise.resolve();
    assert.equal(initCalls, 1, 'concurrent triggers deduplicate to a single init');
    assert.equal(sb1.win.__universalTutorialManagerInitialized, true);
    assert.equal(sb1.win.isNekoHomeTutorialPending, true);

    // Subsequent call after initialized=true is a no-op.
    await sb1.win.initUniversalTutorialManagerAfterStorageBarrier();
    assert.equal(initCalls, 1);

    // 2. Respects storage barrier canContinue === false (e.g. storage migration/restart screen).
    let blockedInitCalls = 0;
    const sb2 = createAppTutorialSandbox({
        readyState: 'loading',
        barrier: async () => ({ canContinue: false }),
        initFn: async () => { blockedInitCalls += 1; return true; },
    });
    sb2.fireDomContentLoaded();
    await new Promise((r) => setImmediate(r));
    assert.equal(blockedInitCalls, 0, 'tutorial must not start when storage barrier denies continuation');
    assert.notEqual(sb2.win.__universalTutorialManagerInitialized, true);

    // 3. When initUniversalTutorialManager returns false (mobile viewport), __universalTutorialManagerInitialized stays falsy for resize retry.
    let mobileCalls = 0;
    const sb3 = createAppTutorialSandbox({
        readyState: 'loading',
        barrier: async () => ({ canContinue: true }),
        initFn: async () => { mobileCalls += 1; return false; },
    });
    sb3.fireDomContentLoaded();
    await new Promise((r) => setImmediate(r));
    assert.equal(mobileCalls, 1);
    assert.notEqual(sb3.win.__universalTutorialManagerInitialized, true);

    // 4. On pages without universal-manager.js (e.g. chat.html), early-returns without even awaiting barrier.
    let chatBarrierCalls = 0;
    const sb4 = createAppTutorialSandbox({
        readyState: 'loading',
        barrier: async () => { chatBarrierCalls += 1; return { canContinue: true }; },
        initFn: null,
    });
    sb4.fireDomContentLoaded();
    await new Promise((r) => setImmediate(r));
    assert.equal(chatBarrierCalls, 0);
});
