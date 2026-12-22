'use strict';
const { flatDomainScript } = require('../helpers/flat-domain-source.cjs');

const assert = require('node:assert/strict');
const { expandInitDomains } = require('../support/shell-template.cjs');
const { foundationScript } = require('../frontend/foundation-source.cjs');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const REPO_ROOT = path.resolve(__dirname, '../..');
const {
    domainSourcePaths,
    runMigratedPartInContext,
} = require(path.join(REPO_ROOT, 'static/app-part-test-utils.cjs'));
const BUS_SRC = foundationScript('cross-window-bus');
const MIRROR_SRC = foundationScript('cross-window-chat-mirror');
const THEATER_TRANSPORT_SRC = fs.readFileSync(path.join(REPO_ROOT, 'static/js/theater_transport.js'), 'utf8');
const THEATER_RUNTIME_SRC = flatDomainScript('static/app/app-theater-runtime.js');
const CURTAIN_MIRROR_SRC = fs.readFileSync(path.join(REPO_ROOT, 'static/theater/curtain/mirror.js'), 'utf8');

function mountInterpageCore(peer, { runRelay = true } = {}) {
    const bootstrapMod = runMigratedPartInContext(
        'static/app/app-interpage/bootstrap-resources-and-model-reload.js',
        peer.sandbox,
        { repoRoot: REPO_ROOT },
    );
    const rt = bootstrapMod.createInterpageRuntime();
    bootstrapMod.initBootstrapResourcesAndModelReload(rt);
    const bridgeMod = runMigratedPartInContext(
        'static/app/app-interpage/cross-window-broadcast-and-bridge.js',
        peer.sandbox,
        { repoRoot: REPO_ROOT },
    );
    bridgeMod.initCrossWindowBroadcastAndBridge(rt);
    rt.getCurrentCharacterName = () => 'Neko';
    rt.isYuiGuideLifecycleStartAction = () => false;
    rt.isYuiGuideLifecycleScopedAction = () => false;
    rt.isYuiGuideMessageForCurrentLifecycle = () => true;
    rt.resolveCanonicalYuiGuideBridgeRunId = () => '';
    rt.clearYuiGuidePcOverlayBridgeState = () => {};
    if (runRelay) {
        mountInterpageRelay(peer, rt);
    }
    return rt;
}

function mountInterpageRelay(peer, rt, { bindOnMessage = true } = {}) {
    const relayMod = runMigratedPartInContext(
        'static/app/app-interpage/guide-message-relay.js',
        peer.sandbox,
        { repoRoot: REPO_ROOT },
    );
    relayMod.initGuideMessageRelay(rt);
    if (bindOnMessage) {
        rt.nekoBroadcastChannel.onmessage = rt.handleNekoBroadcastMessage;
    }
    return rt;
}

const MAX_BYTES = 512 * 1024;

function createCustomEventClass() {
    return class CustomEvent {
        constructor(type, init) {
            this.type = type;
            this.detail = init ? init.detail : undefined;
        }
    };
}

function createFakeBroadcastHub({ echoToSender = false } = {}) {
    const channels = new Set();
    const opened = [];

    class FakeBroadcastChannel {
        constructor(name) {
            this.name = name;
            this.onmessage = null;
            this.listeners = new Set();
            this.closed = false;
            channels.add(this);
            opened.push(this);
        }
        addEventListener(type, fn) {
            if (type === 'message' && typeof fn === 'function') {
                this.listeners.add(fn);
            }
        }
        removeEventListener(type, fn) {
            if (type === 'message') {
                this.listeners.delete(fn);
            }
        }
        postMessage(data) {
            const copy = structuredClone(data);
            for (const peer of [...channels]) {
                if (peer.closed || peer.name !== this.name) continue;
                if (!echoToSender && peer === this) continue;
                const ev = { data: structuredClone(copy) };
                if (typeof peer.onmessage === 'function') peer.onmessage(ev);
                for (const fn of [...peer.listeners]) fn(ev);
            }
        }
        close() {
            this.closed = true;
            channels.delete(this);
        }
    }

    return { FakeBroadcastChannel, channels, opened };
}

/**
 * Simulates PC-PR-3 main-process ipc-router + common-bridges.js `window.nekoDesktopHost.bus`
 * across Pet (/), Compact (/chat), and isolated-partition Full Chat (/chat_full).
 */
function createPcPr3HostRelay({ origin = 'http://127.0.0.1:48911' } = {}) {
    let msgSeq = 0;
    const peers = new Map(); // senderId (numeric webContents.id) -> { role, origin, subscribers: Set, published: [], delivered: [] }
    const publishCalls = [];

    function registerPeer(webContentsId, role, peerOrigin = origin) {
        const state = {
            webContentsId,
            role,
            origin: peerOrigin,
            subscribers: new Set(),
            published: [],
            delivered: [],
            unsubCount: 0,
        };
        peers.set(webContentsId, state);

        const hostBus = {
            publish(topic, payload, options) {
                const opts = options && typeof options === 'object' ? options : {};
                const targetScope = opts.targetScope || 'others';
                publishCalls.push({
                    senderId: webContentsId,
                    senderRole: role,
                    topic,
                    targetScope,
                    payload: structuredClone(payload),
                });
                state.published.push({ topic, targetScope, payload: structuredClone(payload) });

                const serialized = JSON.stringify({ topic, targetScope, payload });
                const byteLength = Buffer.byteLength(serialized, 'utf8');
                if (byteLength > MAX_BYTES) {
                    return Promise.resolve({ ok: false, reason: 'payload-too-large', byteLength, maxBytes: MAX_BYTES });
                }

                msgSeq += 1;
                const envelope = {
                    protocolVersion: 1,
                    msgId: msgSeq,
                    topic,
                    targetScope,
                    senderRole: role,
                    senderId: webContentsId,
                    origin: peerOrigin,
                    timestamp: Date.now(),
                    payload: JSON.parse(serialized).payload,
                };

                const deliveredRoles = [];
                for (const [peerId, peer] of peers.entries()) {
                    if (peerId === webContentsId) continue;
                    if (peer.origin !== peerOrigin) continue;
                    if (targetScope === 'pet' && peer.role !== 'pet') continue;
                    if (targetScope === 'chat' && peer.role !== 'compact-chat' && peer.role !== 'full-chat') continue;
                    peer.delivered.push(structuredClone(envelope));
                    deliveredRoles.push(peer.role);
                    for (const sub of [...peer.subscribers]) {
                        if (sub.topic && sub.topic !== topic) continue;
                        sub.listener(structuredClone(envelope));
                    }
                }
                return Promise.resolve({
                    ok: true,
                    msgId: msgSeq,
                    deliveredCount: deliveredRoles.length,
                    deliveredRoles,
                    byteLength,
                });
            },
            subscribe(topicOrListener, maybeListener) {
                let entry = null;
                if (typeof topicOrListener === 'function') {
                    entry = { topic: null, listener: topicOrListener };
                } else if (typeof topicOrListener === 'string' && typeof maybeListener === 'function') {
                    entry = { topic: topicOrListener, listener: maybeListener };
                }
                if (!entry) return () => {};
                state.subscribers.add(entry);
                return () => {
                    if (state.subscribers.delete(entry)) {
                        state.unsubCount += 1;
                    }
                };
            },
        };

        return { hostBus, state };
    }

    return { registerPeer, publishCalls, peers };
}

function createWindowSandbox({
    pathname = '/',
    origin = 'http://127.0.0.1:48911',
    BroadcastChannelCtor = undefined,
    hostBus = undefined,
    opener = null,
    isElectronPet = false,
} = {}) {
    const CustomEvent = createCustomEventClass();
    const listeners = new Map();
    const domEvents = [];
    const localStorageWrites = [];
    const localStorageStore = new Map();

    const win = {
        location: { pathname, origin },
        opener,
        __NEKO_IS_ELECTRON_PET__: isElectronPet,
        CustomEvent,
        addEventListener(type, fn, opts) {
            if (!listeners.has(type)) listeners.set(type, new Map());
            listeners.get(type).set(fn, !!(opts && opts.once));
        },
        removeEventListener(type, fn) {
            listeners.get(type)?.delete(fn);
        },
        dispatchEvent(ev) {
            domEvents.push(ev);
            const map = listeners.get(ev.type);
            if (!map) return true;
            for (const [fn, once] of [...map.entries()]) {
                if (once) map.delete(fn);
                fn(ev);
            }
            return true;
        },
        postMessage(data, targetOrigin, sourceOverride) {
            if (targetOrigin && targetOrigin !== '*' && targetOrigin !== origin) return;
            win.dispatchEvent({ type: 'message', origin, source: sourceOverride || null, data: structuredClone(data) });
        },
        setTimeout(fn) {
            return setTimeout(fn, 0);
        },
        clearTimeout(id) {
            clearTimeout(id);
        },
        setInterval() {
            return 1;
        },
        clearInterval() {},
        console: { log() {}, warn() {}, error() {} },
        document: {
            readyState: 'complete',
            body: {
                classList: {
                    _set: new Set(),
                    add(c) { this._set.add(c); },
                    remove(c) { this._set.delete(c); },
                    contains(c) { return this._set.has(c); },
                    toggle(c, force) { if (force) this._set.add(c); else this._set.delete(c); },
                },
                getAttribute() { return null; },
                appendChild() {},
            },
            head: { appendChild() {} },
            documentElement: { getAttribute() { return null; } },
            getElementById() { return null; },
            querySelector() { return null; },
            querySelectorAll() { return []; },
            createElement() { return { style: {}, setAttribute() {}, addEventListener() {}, appendChild() {} }; },
            addEventListener() {},
        },
        localStorage: {
            getItem(key) { return localStorageStore.has(key) ? localStorageStore.get(key) : null; },
            setItem(key, value) { localStorageWrites.push({ key, value }); localStorageStore.set(key, String(value)); },
            removeItem(key) { localStorageStore.delete(key); },
        },
        sessionStorage: {
            getItem() { return null; },
            setItem() {},
            removeItem() {},
        },
    };
    if (hostBus) {
        win.nekoDesktopHost = { bus: hostBus };
    }
    if (BroadcastChannelCtor !== undefined) {
        win.BroadcastChannel = BroadcastChannelCtor;
    }
    win.window = win;

    const sandbox = {
        window: win,
        globalThis: win,
        document: win.document,
        localStorage: win.localStorage,
        sessionStorage: win.sessionStorage,
        CustomEvent,
        console: win.console,
        setTimeout: win.setTimeout,
        clearTimeout: win.clearTimeout,
        setInterval: win.setInterval,
        clearInterval: win.clearInterval,
        Buffer,
        TextEncoder,
        Date,
        Math,
        Object,
        Array,
        Set,
        Map,
        WeakSet,
        WeakMap,
        Promise,
        RegExp,
        Error,
        ArrayBuffer,
        Uint8Array,
        DataView,
    };
    if (BroadcastChannelCtor !== undefined) {
        sandbox.BroadcastChannel = BroadcastChannelCtor;
    }
    vm.createContext(sandbox);

    return {
        win,
        sandbox,
        domEvents,
        localStorageWrites,
        localStorageStore,
        run(source, filename) {
            vm.runInContext(source, sandbox, { filename });
        },
        firePageHide(persisted = false) {
            win.dispatchEvent({ type: 'pagehide', persisted });
        },
        async fireNativePageHide(persisted = false) {
            const ev = { type: 'pagehide', persisted };
            domEvents.push(ev);
            const map = listeners.get('pagehide');
            if (!map) return;
            for (const [fn, once] of [...map.entries()]) {
                if (once) map.delete(fn);
                fn(ev);
                // Simulate HTML event loop microtask checkpoint draining between native listeners.
                await Promise.resolve();
                await Promise.resolve();
            }
        },
        fireUnload() {
            win.dispatchEvent({ type: 'unload' });
        },
    };
}

function collectDataUrls(value, pathPrefix = '', found = []) {
    if (typeof value === 'string') {
        if (/^\s*data:/i.test(value)) {
            found.push({ path: pathPrefix, length: value.length });
        }
        return found;
    }
    if (!value || typeof value !== 'object') return found;
    if (Array.isArray(value)) {
        value.forEach((item, idx) => collectDataUrls(item, `${pathPrefix}[${idx}]`, found));
        return found;
    }
    for (const [k, v] of Object.entries(value)) {
        collectDataUrls(v, pathPrefix ? `${pathPrefix}.${k}` : k, found);
    }
    return found;
}

test('CrossWindowBus Electron IPC mode aligns with PC-PR-3 across Pet, Compact, and isolated /chat_full with zero self-loopback', async () => {
    const relay = createPcPr3HostRelay();
    const bcHub = createFakeBroadcastHub();
    const petReg = relay.registerPeer(1, 'pet');
    const compactReg = relay.registerPeer(2, 'compact-chat');
    const fullReg = relay.registerPeer(3, 'full-chat');

    const pet = createWindowSandbox({ pathname: '/', hostBus: petReg.hostBus, BroadcastChannelCtor: bcHub.FakeBroadcastChannel, isElectronPet: true });
    const compact = createWindowSandbox({ pathname: '/chat', hostBus: compactReg.hostBus, BroadcastChannelCtor: bcHub.FakeBroadcastChannel });
    const full = createWindowSandbox({ pathname: '/chat_full', hostBus: fullReg.hostBus, BroadcastChannelCtor: bcHub.FakeBroadcastChannel });

    pet.run(BUS_SRC, 'cross-window-bus.js');
    compact.run(BUS_SRC, 'cross-window-bus.js');
    full.run(BUS_SRC, 'cross-window-bus.js');

    assert.equal(pet.win.nekoCrossWindowBus.getTransportMode(), 'electron-ipc');
    assert.equal(compact.win.nekoCrossWindowBus.getTransportMode(), 'electron-ipc');
    assert.equal(full.win.nekoCrossWindowBus.getTransportMode(), 'electron-ipc');
    assert.equal(bcHub.opened.length, 0, 'Electron IPC mode must never open redundant BroadcastChannel');

    const petInbox = [];
    const compactInbox = [];
    const fullInbox = [];
    const wildcardInbox = [];

    pet.win.nekoCrossWindowBus.subscribe('chat-mirror', (env) => petInbox.push(env));
    compact.win.nekoCrossWindowBus.subscribe('chat-mirror', (env) => compactInbox.push(env));
    const unsubFull = full.win.nekoCrossWindowBus.subscribe('chat-mirror', (env) => fullInbox.push(env));
    full.win.nekoCrossWindowBus.subscribe((env) => wildcardInbox.push(env));

    // 1. Pet publishes to targetScope: 'chat' -> reaches Compact AND isolated /chat_full, NEVER Pet.
    const r1 = pet.win.nekoCrossWindowBus.publish('chat-mirror', { text: 'hello full chat' }, { targetScope: 'chat' });
    assert.equal(r1.ok, true);
    assert.equal(r1.transport, 'electron-ipc');
    const ack1 = await r1.ack;
    assert.equal(ack1.ok, true);
    assert.equal(ack1.msgId, 1);
    assert.deepEqual(ack1.deliveredRoles, ['compact-chat', 'full-chat']);
    assert.equal(petInbox.length, 0, 'Pet must never receive its own message');
    assert.equal(compactInbox.length, 1);
    assert.equal(fullInbox.length, 1);
    assert.equal(fullInbox[0].msgId, 1);
    assert.equal(fullInbox[0].topic, 'chat-mirror');
    assert.equal(fullInbox[0].senderRole, 'pet');
    assert.equal(fullInbox[0].payload.text, 'hello full chat');
    assert.equal(wildcardInbox.length, 1);

    // 2. FullChat publishes to targetScope: 'all' -> reaches Pet & Compact, NEVER self-loops!
    const petTheater = [];
    pet.win.nekoCrossWindowBus.subscribe('theater-runtime', (env) => petTheater.push(env));
    const r2 = full.win.nekoCrossWindowBus.publish('theater-runtime', { action: 'ping' }, { targetScope: 'all' });
    assert.equal(r2.ok, true);
    const ack2 = await r2.ack;
    assert.equal(ack2.msgId, 2);
    assert.deepEqual(ack2.deliveredRoles, ['pet', 'compact-chat']);
    assert.equal(petTheater.length, 1);
    assert.equal(wildcardInbox.length, 1, 'FullChat must not self-loop on targetScope=all');

    // 3. Unsubscribe works idempotently.
    unsubFull();
    unsubFull();
    pet.win.nekoCrossWindowBus.publish('chat-mirror', { text: 'after unsub' }, { targetScope: 'chat' });
    assert.equal(fullInbox.length, 1, 'unsubscribed topic handler stops receiving');
    assert.equal(wildcardInbox.length, 2, 'other subscribers continue receiving');

    // 4. Persisted pagehide keeps bus alive; non-persisted pagehide destroys on unload / macrotask.
    full.firePageHide(true);
    await new Promise((resolve) => setTimeout(resolve, 15));
    assert.equal(full.win.nekoCrossWindowBus.getTransportMode(), 'electron-ipc');
    full.firePageHide(false);
    await new Promise((resolve) => setTimeout(resolve, 15));
    assert.equal(full.win.nekoCrossWindowBus.getTransportMode(), 'none');
    assert.equal(fullReg.state.unsubCount, 1);
    const afterDestroy = full.win.nekoCrossWindowBus.publish('chat-mirror', { text: 'x' });
    assert.equal(afterDestroy.ok, false);
    assert.equal(afterDestroy.reason, 'bus-destroyed');
});

test('CrossWindowBus enforces strict 512 KiB UTF-8 ceiling and pure-JSON validation BEFORE touching Electron IPC', () => {
    const relay = createPcPr3HostRelay();
    const petReg = relay.registerPeer(1, 'pet');
    const pet = createWindowSandbox({ pathname: '/', hostBus: petReg.hostBus, isElectronPet: true });
    pet.run(BUS_SRC, 'cross-window-bus.js');

    const bus = pet.win.nekoCrossWindowBus;
    assert.equal(bus.MAX_BYTES, 512 * 1024);

    // Exact 512 KiB boundary matches PC-PR-3 overhead formula: {"topic":"t","targetScope":"others","payload":""}
    const overhead = Buffer.byteLength(JSON.stringify({ topic: 't', targetScope: 'others', payload: '' }), 'utf8');
    const exactMax = 'a'.repeat(MAX_BYTES - overhead);
    const okRes = bus.publish('t', exactMax, { targetScope: 'others' });
    assert.equal(okRes.ok, true);
    assert.equal(okRes.byteLength, MAX_BYTES);
    assert.equal(relay.publishCalls.length, 1);

    // +1 byte over 512 KiB MUST fail synchronously with ZERO Electron IPC calls!
    relay.publishCalls.length = 0;
    const overByOne = 'a'.repeat(MAX_BYTES - overhead + 1);
    const failRes = bus.publish('t', overByOne, { targetScope: 'others' });
    assert.equal(failRes.ok, false);
    assert.equal(failRes.reason, 'payload-too-large');
    assert.equal(failRes.byteLength, MAX_BYTES + 1);
    assert.equal(failRes.maxBytes, MAX_BYTES);
    assert.equal(relay.publishCalls.length, 0, 'oversized payload must never enter Electron IPC');

    // Multi-byte UTF-8 (< 512K chars, > 512 KiB bytes) MUST also fail synchronously!
    const multiByteOver = '猫'.repeat(200_000);
    const failUtf8 = bus.publish('t', multiByteOver);
    assert.equal(failUtf8.ok, false);
    assert.equal(failUtf8.reason, 'payload-too-large');
    assert.equal(relay.publishCalls.length, 0);

    // Non-JSON structured-clone bypass types MUST fail synchronously with ZERO IPC calls!
    const unsupportedPayloads = [
        new ArrayBuffer(8 * 1024 * 1024),
        { nested: new Uint8Array(1024 * 1024) },
        new Map([['big', 'x'.repeat(600_000)]]),
        new Set(['x'.repeat(600_000)]),
        /abc/,
        new Date(),
        new Error('boom'),
        Promise.resolve(1),
        { fn: () => 1 },
        { sym: Symbol('s') },
        { big: 123n },
    ];
    for (const bad of unsupportedPayloads) {
        const res = bus.publish('chat-mirror', bad);
        assert.equal(res.ok, false);
        assert.equal(res.reason, 'unsupported-payload-type');
    }

    // Circular and over-depth objects fail with unserializable-payload.
    const circular = {};
    circular.self = circular;
    assert.equal(bus.publish('chat-mirror', circular).reason, 'unserializable-payload');

    let deep = { leaf: 1 };
    for (let i = 0; i < 70; i += 1) deep = { child: deep };
    assert.equal(bus.publish('chat-mirror', deep).reason, 'unserializable-payload');

    // Invalid topic & targetScope.
    assert.equal(bus.publish('', {}).reason, 'invalid-topic');
    assert.equal(bus.publish('bad\ntopic', {}).reason, 'invalid-topic');
    assert.equal(bus.publish('x'.repeat(129), {}).reason, 'invalid-topic');
    assert.equal(bus.publish('ok', {}, { targetScope: 'invalid' }).reason, 'invalid-target-scope');

    assert.equal(relay.publishCalls.length, 0, 'zero invalid payloads may ever reach main-process IPC');
});

test('CrossWindowBus Web fallback multiplexes topics over single BroadcastChannel and prevents self-loopback even on echoing channel', () => {
    const hub = createFakeBroadcastHub({ echoToSender: true });
    const pet = createWindowSandbox({ pathname: '/', BroadcastChannelCtor: hub.FakeBroadcastChannel });
    const chat = createWindowSandbox({ pathname: '/chat', BroadcastChannelCtor: hub.FakeBroadcastChannel });
    const full = createWindowSandbox({ pathname: '/chat_full', BroadcastChannelCtor: hub.FakeBroadcastChannel });

    pet.run(BUS_SRC, 'cross-window-bus.js');
    chat.run(BUS_SRC, 'cross-window-bus.js');
    full.run(BUS_SRC, 'cross-window-bus.js');

    assert.equal(pet.win.nekoCrossWindowBus.getTransportMode(), 'broadcast-channel');
    assert.equal(hub.opened.length, 3, 'one BroadcastChannel per window');
    assert.ok(hub.opened.every((c) => c.name === 'neko:cross-window-bus-v1'));

    const petMirror = [];
    const chatMirror = [];
    const fullMirror = [];
    const chatTheater = [];
    pet.win.nekoCrossWindowBus.subscribe('chat-mirror', (env) => petMirror.push(env));
    chat.win.nekoCrossWindowBus.subscribe('chat-mirror', (env) => chatMirror.push(env));
    full.win.nekoCrossWindowBus.subscribe('chat-mirror', (env) => fullMirror.push(env));
    chat.win.nekoCrossWindowBus.subscribe('theater-runtime', (env) => chatTheater.push(env));

    // Even with echoToSender=true and targetScope='all', sender MUST NEVER receive its own message!
    const r1 = pet.win.nekoCrossWindowBus.publish('chat-mirror', { id: 'm1' }, { targetScope: 'all' });
    assert.equal(r1.ok, true);
    assert.equal(r1.msgId, 1);
    assert.equal(petMirror.length, 0, 'sender self-loopback must be blocked');
    assert.equal(chatMirror.length, 1);
    assert.equal(fullMirror.length, 1);
    assert.equal(chatTheater.length, 0, 'topics stay isolated on multiplexed channel');

    // targetScope: 'pet' reaches ONLY pet.
    const r2 = chat.win.nekoCrossWindowBus.publish('chat-mirror', { id: 'm2' }, { targetScope: 'pet' });
    assert.equal(r2.ok, true);
    assert.equal(r2.msgId, 1);
    assert.equal(petMirror.length, 1);
    assert.equal(fullMirror.length, 1, 'targetScope=pet must not deliver to full-chat');

    // Monotonic msgId per sender.
    const r3 = chat.win.nekoCrossWindowBus.publish('theater-runtime', { step: 2 }, { targetScope: 'others' });
    assert.equal(r3.msgId, 2);

    // Web mode also dispatches DOM event neko:cross-window-bus-message.
    assert.ok(pet.domEvents.some((ev) => ev.type === 'neko:cross-window-bus-message' && ev.detail.payload.id === 'm2'));
});

test('CrossWindowBus degrades to bidirectional same-origin postMessage when BroadcastChannel is unavailable', () => {
    const origin = 'http://127.0.0.1:48911';
    const parent = createWindowSandbox({ pathname: '/', origin, BroadcastChannelCtor: undefined });
    const child = createWindowSandbox({ pathname: '/chat', origin, BroadcastChannelCtor: undefined, opener: parent.win });

    // Wire realistic event.source when child posts to parent.
    const origParentPost = parent.win.postMessage;
    parent.win.postMessage = (data, targetOrigin) => origParentPost(data, targetOrigin, child.win);

    parent.run(BUS_SRC, 'cross-window-bus.js');
    child.run(BUS_SRC, 'cross-window-bus.js');

    assert.equal(child.win.nekoCrossWindowBus.getTransportMode(), 'post-message');

    const parentReceived = [];
    const childReceived = [];
    parent.win.nekoCrossWindowBus.subscribe('interpage', (env) => parentReceived.push(env));
    child.win.nekoCrossWindowBus.subscribe('interpage', (env) => childReceived.push(env));

    // 1. Child -> parent via window.opener.postMessage (parent auto-registers event.source).
    const res = child.win.nekoCrossWindowBus.publish('interpage', { action: 'idle_activity' }, { targetScope: 'pet' });
    assert.equal(res.ok, true);
    assert.equal(res.transport, 'post-message');
    assert.equal(parentReceived.length, 1);
    assert.equal(parentReceived[0].payload.action, 'idle_activity');

    // 2. Parent -> child without explicit targetWindow routes back to registered child peer.
    const replyRes = parent.win.nekoCrossWindowBus.publish('interpage', { action: 'yui_guide_append_chat_message' }, { targetScope: 'chat' });
    assert.equal(replyRes.ok, true);
    assert.equal(replyRes.transport, 'post-message');
    assert.equal(childReceived.length, 1);
    assert.equal(childReceived[0].payload.action, 'yui_guide_append_chat_message');

    // 3. Closed peer is pruned cleanly.
    child.win.closed = true;
    const afterCloseRes = parent.win.nekoCrossWindowBus.publish('interpage', { action: 'after_close' }, { targetScope: 'chat' });
    assert.equal(afterCloseRes.ok, false);
    assert.equal(afterCloseRes.reason, 'transport-unavailable');
    child.win.closed = false;

    // 4. Cross-origin postMessage is rejected and does NOT register untrusted source.
    parent.win.dispatchEvent({
        type: 'message',
        origin: 'https://evil.example',
        source: { postMessage() { throw new Error('must never post to evil source'); } },
        data: {
            __nekoCrossWindowBusV1: true,
            envelope: { protocolVersion: 1, msgId: 99, topic: 'interpage', targetScope: 'pet', senderId: 'evil', payload: { hacked: true } },
        },
    });
    assert.equal(parentReceived.length, 1);
});

test('cross-window-chat-mirror strips inline data: URLs to HTTP refs/keys under 512 KiB and hydrates locally on /chat_full', () => {
    const relay = createPcPr3HostRelay();
    const bcHub = createFakeBroadcastHub();
    const petReg = relay.registerPeer(1, 'pet');
    const fullReg = relay.registerPeer(3, 'full-chat');

    const pet = createWindowSandbox({ pathname: '/', hostBus: petReg.hostBus, BroadcastChannelCtor: bcHub.FakeBroadcastChannel, isElectronPet: true });
    const full = createWindowSandbox({ pathname: '/chat_full', hostBus: fullReg.hostBus, BroadcastChannelCtor: bcHub.FakeBroadcastChannel });

    const uid = '0123456789abcdef0123456789abcdef';
    const bigAvatarDataUrl = 'data:image/png;base64,' + 'A'.repeat(700_000);
    const bigImageDataUrl = 'data:image/jpeg;base64,' + 'B'.repeat(800_000);
    const localHydratedAvatar = 'data:image/png;base64,LOCAL_CACHED_AVATAR';

    pet.win.appChatAvatarState = {
        getIdentity: () => ({ uid, name: 'Neko', identityEpoch: 1 }),
        getRecord: () => ({ revision: 'rev-42' }),
    };
    full.win.appChatAvatarState = {
        getIdentity: () => ({ uid, name: 'Neko', identityEpoch: 1 }),
        getDataUrl: () => localHydratedAvatar,
    };

    const petLocalAppends = [];
    const fullLocalAppends = [];
    pet.win.reactChatWindowHost = { appendMessage(m) { petLocalAppends.push(m); }, updateMessage() {} };
    full.win.reactChatWindowHost = { appendMessage(m) { fullLocalAppends.push(m); }, updateMessage() {} };

    // Legacy bridge present on both — must NOT be used when PC-PR-3 Electron bus is active!
    let legacyBridgeCalls = 0;
    pet.win.nekoElectronMusicBridge = { send() { legacyBridgeCalls += 1; } };
    full.win.nekoElectronMusicBridge = { send() { legacyBridgeCalls += 1; } };

    pet.run(BUS_SRC, 'cross-window-bus.js');
    pet.run(MIRROR_SRC, 'cross-window-chat-mirror.js');
    full.run(BUS_SRC, 'cross-window-bus.js');
    full.run(MIRROR_SRC, 'cross-window-chat-mirror.js');

    const originalMessage = {
        id: 'proactive-img-1',
        role: 'assistant',
        author: 'Neko',
        avatarUrl: bigAvatarDataUrl,
        baseAvatarUrl: bigAvatarDataUrl,
        blocks: [
            { type: 'text', text: 'Hi!' },
            { type: 'image', id: 'img-inline', url: bigImageDataUrl, alt: 'screenshot' },
            { type: 'image', id: 'img-with-proxy', url: bigImageDataUrl, proxyUrl: '/api/meme/proxy-image?url=abc', alt: 'meme' },
            { type: 'image', id: 'img-http', url: '/api/meme/proxy-image?url=direct', alt: 'direct' },
        ],
    };

    pet.win.__nekoMirrorChatAppend(pet.win.reactChatWindowHost, originalMessage);

    // 1. Sender's local copy is NOT mutated and retains inline data URLs.
    assert.equal(petLocalAppends.length, 1);
    assert.equal(petLocalAppends[0].avatarUrl, bigAvatarDataUrl);
    assert.equal(petLocalAppends[0].blocks[1].url, bigImageDataUrl);

    // 2. Wire payload went over PC-PR-3 CrossWindowBus topic 'chat-mirror' (zero legacy bridge, zero BroadcastChannel).
    assert.equal(legacyBridgeCalls, 0);
    assert.equal(bcHub.opened.length, 0);
    assert.equal(relay.publishCalls.length, 1);
    assert.equal(relay.publishCalls[0].topic, 'chat-mirror');

    const wirePayload = relay.publishCalls[0].payload;
    assert.deepEqual(collectDataUrls(wirePayload), [], 'wire payload must contain ZERO inline data: URLs');
    const wireBytes = Buffer.byteLength(JSON.stringify(wirePayload), 'utf8');
    assert.ok(wireBytes < 4096, `stripped wire payload should be compact, got ${wireBytes} bytes`);

    // 3. Avatar was rewritten to same-origin HTTP endpoint reference, proxy image promoted to HTTP URL, raw inline image stripped to attachmentRef.
    assert.equal(wirePayload.message.avatarUrl, undefined);
    assert.equal(wirePayload.message.avatarRef.kind, 'character-chat-avatar');
    assert.equal(wirePayload.message.avatarRef.url, `/api/characters/by-uid/${uid}/chat-avatar?rev=rev-42`);
    assert.equal(wirePayload.message.blocks[1].url, undefined);
    assert.equal(wirePayload.message.blocks[1].attachmentRef.key, 'img-inline');
    assert.equal(wirePayload.message.blocks[1].attachmentRef.mimeType, 'image/jpeg');
    assert.equal(wirePayload.message.blocks[2].url, '/api/meme/proxy-image?url=abc');
    assert.equal(wirePayload.message.blocks[3].url, '/api/meme/proxy-image?url=direct');

    // 4. Isolated /chat_full window hydrated avatar locally, stripped internal avatarRef,
    //    preserved HTTP-backed image blocks, and degraded unresolved inline-only image block
    //    into a schema-valid text placeholder (never passing a url-less image block to React Zod).
    assert.equal(fullLocalAppends.length, 1);
    assert.equal(fullLocalAppends[0].avatarUrl, localHydratedAvatar);
    assert.equal(fullLocalAppends[0].avatarRef, undefined);
    assert.equal(fullLocalAppends[0].blocks[1].type, 'text');
    assert.equal(fullLocalAppends[0].blocks[1].text, '[screenshot]');
    assert.equal(fullLocalAppends[0].blocks[1].attachmentRef, undefined);
    assert.equal(fullLocalAppends[0].blocks[2].type, 'image');
    assert.equal(fullLocalAppends[0].blocks[2].url, '/api/meme/proxy-image?url=abc');
    assert.equal(fullLocalAppends[0].blocks[3].type, 'image');
    assert.equal(fullLocalAppends[0].blocks[3].url, '/api/meme/proxy-image?url=direct');
    assert.ok(full.domEvents.some((ev) => ev.type === 'neko:chat-mirror' && ev.detail.type === 'append'));

    // 5. When a resolver IS registered, attachmentRef restores a usable image url on receiver.
    full.win.__nekoResolveMirrorAttachment = (ref) => (ref && ref.key === 'img-resolved' ? '/api/attachments/resolved-1' : '');
    pet.win.__nekoMirrorChatAppend(null, {
        id: 'proactive-img-2',
        role: 'assistant',
        author: 'Neko',
        blocks: [{ type: 'image', id: 'img-resolved', url: bigImageDataUrl, alt: 'resolved' }],
    });
    assert.equal(fullLocalAppends.length, 2);
    assert.equal(fullLocalAppends[1].blocks[0].type, 'image');
    assert.equal(fullLocalAppends[1].blocks[0].url, '/api/attachments/resolved-1');
    assert.equal(fullLocalAppends[1].blocks[0].attachmentRef, undefined);
});

test('cross-window-chat-mirror preserves legacy nekoElectronMusicBridge fallback on old desktop without nekoDesktopHost.bus', () => {
    const bcHub = createFakeBroadcastHub();
    const pet = createWindowSandbox({ pathname: '/', BroadcastChannelCtor: bcHub.FakeBroadcastChannel });
    const full = createWindowSandbox({ pathname: '/chat_full', BroadcastChannelCtor: bcHub.FakeBroadcastChannel });

    const bridgeSent = [];
    pet.win.nekoElectronMusicBridge = {
        send(evt) {
            bridgeSent.push(structuredClone(evt));
            full.win.dispatchEvent(new full.win.CustomEvent('neko:electron-music-bridge', { detail: structuredClone(evt) }));
        },
    };
    full.win.nekoElectronMusicBridge = { send() {} };
    const fullAppends = [];
    full.win.reactChatWindowHost = { appendMessage(m) { fullAppends.push(m); }, updateMessage() {} };

    pet.run(BUS_SRC, 'cross-window-bus.js');
    pet.run(MIRROR_SRC, 'cross-window-chat-mirror.js');
    full.run(BUS_SRC, 'cross-window-bus.js');
    full.run(MIRROR_SRC, 'cross-window-chat-mirror.js');

    assert.equal(pet.win.nekoCrossWindowBus.getTransportMode(), 'broadcast-channel');
    pet.win.__nekoMirrorChatAppend(null, {
        id: 'legacy-1',
        role: 'assistant',
        avatarUrl: 'data:image/png;base64,' + 'Z'.repeat(600_000),
        blocks: [{ type: 'text', text: 'old desktop compat' }],
    });

    assert.equal(bridgeSent.length, 1);
    assert.equal(bridgeSent[0].type, 'chat_mirror');
    assert.deepEqual(collectDataUrls(bridgeSent[0]), [], 'legacy fallback also strips inline data: URLs');
    assert.equal(fullAppends.length, 1);
    assert.equal(fullAppends[0].id, 'legacy-1');
});

test('app-interpage delivers tutorial & icebreaker messages to /chat_full via CrossWindowBus with ZERO localStorage queue writes', async () => {
    const relay = createPcPr3HostRelay();
    const petReg = relay.registerPeer(1, 'pet');
    const fullReg = relay.registerPeer(3, 'full-chat');

    const pet = createWindowSandbox({ pathname: '/', hostBus: petReg.hostBus, isElectronPet: true });
    const full = createWindowSandbox({ pathname: '/chat_full', hostBus: fullReg.hostBus });

    pet.win.appState = { lanlan_name: 'Neko' };
    pet.win.lanlan_config = { lanlan_name: 'Neko' };
    full.win.appState = { lanlan_name: 'Neko' };
    full.win.lanlan_config = { lanlan_name: 'Neko' };
    const fullHostAppends = [];
    full.win.reactChatWindowHost = {
        appendMessage(msg) { fullHostAppends.push(msg); return true; },
        openWindow() {},
        isMounted: () => true,
    };

    const electronIcebreakerMessages = [];
    pet.win.nekoElectronIcebreakerBridge = {
        send(msg) {
            electronIcebreakerMessages.push(msg);
            // Simulate main-process stateful replay fan-out to verify receiver dedupes (no double render).
            if (msg && msg.action && msg.action !== 'icebreaker_page_ready') {
                full.win.dispatchEvent(new full.win.CustomEvent('neko:electron-icebreaker-bridge', { detail: structuredClone(msg) }));
            }
        },
    };

    for (const peer of [pet, full]) {
        peer.run(BUS_SRC, 'cross-window-bus.js');
        peer.rt = mountInterpageCore(peer);
    }

    // Startup hydration handshake may notify icebreaker_page_ready; clear before publish checks.
    electronIcebreakerMessages.length = 0;

    // 1. Yui guide message reaches /chat_full via CrossWindowBus without any localStorage writes.
    const guidePosted = pet.rt.postYuiGuideMessageToChat('yui_guide_append_chat_message', {
        message: { id: 'g-1', role: 'assistant', blocks: [{ type: 'text', text: 'guide hello' }] },
    });
    assert.equal(guidePosted, true);
    assert.equal(pet.localStorageWrites.length, 0, 'must not write to localStorage queue');

    // 2. Icebreaker publishes via CrossWindowBus AND notifies stateful nekoElectronIcebreakerBridge
    //    (keeping Electron main-process icebreakerReplayState populated), with ZERO localStorage writes
    //    and receiver-side deduplication preventing duplicate append.
    pet.rt.postIcebreakerBridgeEvent('icebreaker_append_chat_message', {
        message: { id: 'ib-1', role: 'assistant', blocks: [{ type: 'text', text: 'icebreaker hello' }] },
    });
    assert.deepEqual(
        electronIcebreakerMessages.map((m) => m && m.action),
        ['icebreaker_append_chat_message'],
        'electron-ipc mode must still report icebreaker events to stateful nekoElectronIcebreakerBridge',
    );
    assert.equal(pet.localStorageWrites.length, 0, 'must not write icebreaker to localStorage when CrossWindowBus or bridge delivered');

    assert.equal(relay.publishCalls.filter((c) => c.topic === 'interpage').length, 2);
    assert.equal(relay.publishCalls[0].targetScope, 'chat');

    // Wait for queued chat host flush on /chat_full and verify both messages rendered exactly once.
    await new Promise((resolve) => setTimeout(resolve, 25));
    assert.deepEqual(fullHostAppends.map((m) => m.id), ['g-1', 'ib-1']);

    // 3. When CrossWindowBus returns { ok: false } (e.g. bus-destroyed), postIcebreakerBridgeEvent must NOT swallow it:
    //    it falls back to nekoElectronIcebreakerBridge, and if bridge is also absent, falls back to localStorage.
    electronIcebreakerMessages.length = 0;
    const origPostMessage = pet.rt.nekoBroadcastChannel.postMessage;
    pet.rt.nekoBroadcastChannel.postMessage = () => ({ ok: false, reason: 'bus-destroyed' });
    pet.rt.postIcebreakerBridgeEvent('icebreaker_append_chat_message', {
        message: { id: 'ib-fallback-bridge', role: 'assistant', blocks: [{ type: 'text', text: 'via bridge' }] },
    });
    assert.deepEqual(electronIcebreakerMessages.map((m) => m && m.action), ['icebreaker_append_chat_message']);
    assert.equal(pet.localStorageWrites.length, 0);

    delete pet.win.nekoElectronIcebreakerBridge;
    pet.rt.postIcebreakerBridgeEvent('icebreaker_append_chat_message', {
        message: { id: 'ib-fallback-storage', role: 'assistant', blocks: [{ type: 'text', text: 'via storage' }] },
    });
    assert.equal(pet.localStorageWrites.length, 1, 'must fall back to localStorage when both bus and bridge fail');
    pet.rt.nekoBroadcastChannel.postMessage = origPostMessage;
});

test('app-theater-runtime and theater/curtain/mirror communicate over CrossWindowBus without BroadcastChannel', () => {
    const relay = createPcPr3HostRelay();
    const petReg = relay.registerPeer(1, 'pet');
    const chatReg = relay.registerPeer(2, 'compact-chat');

    const pet = createWindowSandbox({ pathname: '/', hostBus: petReg.hostBus, isElectronPet: true });
    const chat = createWindowSandbox({ pathname: '/chat', hostBus: chatReg.hostBus });

    const mirrorShown = [];
    let mirrorSubmit = null;
    pet.win.nekoGalCurtain = { enabled: () => true, state: () => ({ active: true, sessionId: 'sess-1' }) };
    pet.win.reactChatWindowHost = {
        setViewProps(p) { mirrorShown.push(p); },
        openWindow() {},
        closeWindow() {},
        setOnTheaterSubmit(fn) { mirrorSubmit = fn; },
        setOnTheaterSuggestedInputSelect() {},
        setOnTheaterEnd() {},
    };
    const fakeOverlay = { style: {} };
    pet.win.document.getElementById = (id) => (id === 'react-chat-window-overlay' ? fakeOverlay : null);

    pet.run(BUS_SRC, 'cross-window-bus.js');
    pet.run(CURTAIN_MIRROR_SRC, 'static/theater/curtain/mirror.js');

    chat.run(BUS_SRC, 'cross-window-bus.js');
    chat.run(THEATER_TRANSPORT_SRC, 'theater_transport.js');
    chat.run(THEATER_RUNTIME_SRC, 'app-theater-runtime.js');

    // Curtain mirror published 'alive' + 'sync' over topic 'theater-mirror' to targetScope 'chat'.
    const mirrorCalls = relay.publishCalls.filter((c) => c.topic === 'theater-mirror');
    assert.ok(mirrorCalls.length >= 2);
    assert.equal(mirrorCalls[0].targetScope, 'chat');
    assert.equal(mirrorCalls[0].payload.t, 'alive');

    // Sending props from compact chat to pet over CrossWindowBus activates the mirror box.
    chat.win.nekoCrossWindowBus.publish(
        'theater-mirror',
        { t: 'props', sessionId: 'sess-1', props: { theaterPresentation: { active: true, storyTitle: 'Star' } } },
        { targetScope: 'pet' },
    );
    assert.equal(pet.win.nekoGalMirror.active(), true);
    assert.ok(mirrorShown.some((p) => p.theaterPresentation && p.theaterPresentation.storyTitle === 'Star'));

    // Submitting from mirror box sends 'submit' back over topic 'theater-mirror' with sessionId.
    const chatReceivedMirror = [];
    chat.win.nekoCrossWindowBus.subscribe('theater-mirror', (env) => chatReceivedMirror.push(env.payload));
    mirrorSubmit('hello stage');
    assert.ok(chatReceivedMirror.some((m) => m.t === 'submit' && m.text === 'hello stage' && m.sessionId === 'sess-1'));
});

test('static guards: zero YUI_GUIDE_CHAT_BRIDGE_QUEUE_KEY in app-interpage, script order in templates, pages_router registration', () => {
    const interpageFiles = domainSourcePaths('static/app/app-interpage', { repoRoot: REPO_ROOT });
    assert.ok(interpageFiles.length > 0, 'interpage domain must declare source files');
    for (const filePath of interpageFiles) {
        const src = fs.readFileSync(filePath, 'utf8');
        const file = path.relative(REPO_ROOT, filePath);
        assert.equal(
            src.includes('YUI_GUIDE_CHAT_BRIDGE_QUEUE_KEY'),
            false,
            `${file} must not reference YUI_GUIDE_CHAT_BRIDGE_QUEUE_KEY`,
        );
        assert.equal(
            src.includes('neko_yui_guide_chat_bridge_queue_v1'),
            false,
            `${file} must not reference neko_yui_guide_chat_bridge_queue_v1`,
        );
    }

    // Both templates load cross-window-bus.js BEFORE cross-window-chat-mirror.js and app-shell interpage activation.
    const busTag = '<script src="/static/dist/app-shell/init.js?v={{ static_asset_version }}" data-init-domain="cross-window-bus"></script>';
    const mirrorTag = '<script src="/static/dist/app-shell/init.js?v={{ static_asset_version }}" data-init-domain="cross-window-chat-mirror"></script>';
    const interpageTag = '<script src="/static/dist/app-shell/init.js?v={{ static_asset_version }}" data-init-domain="interpage"></script>';
    for (const tplName of ['templates/index.html', 'templates/chat.html']) {
        const tpl = expandInitDomains(fs.readFileSync(path.join(REPO_ROOT, tplName), 'utf8'));
        assert.ok(tpl.includes(busTag), `${tplName} must load cross-window-bus.js`);
        assert.ok(tpl.includes(interpageTag), `${tplName} must activate interpage via app-shell init.js`);
        assert.ok(tpl.indexOf(busTag) < tpl.indexOf(mirrorTag), `${tplName}: bus must load before chat-mirror`);
        assert.ok(tpl.indexOf(busTag) < tpl.indexOf(interpageTag), `${tplName}: bus must load before app-interpage`);
    }

    // The app-shell bundle containing the bus is included in the page version.
    const pagesRouter = fs.readFileSync(path.join(REPO_ROOT, 'main_routers/pages_router.py'), 'utf8');
    assert.ok(pagesRouter.includes('*_APP_SHELL_ASSET_VERSION_PATHS,'));
});

test('native pagehide draining microtasks between listeners keeps bus open for teardown publishers until unload/macrotask, and postMessage rejects empty/cross origins', async () => {
    const relay = createPcPr3HostRelay();
    const petReg = relay.registerPeer(1, 'pet');
    const chatReg = relay.registerPeer(2, 'compact-chat');

    // Electron IPC mode trusts authoritative main-process routing even if pathname is custom.
    const pet = createWindowSandbox({ pathname: '/', hostBus: petReg.hostBus });
    const chat = createWindowSandbox({ pathname: '/custom-chat-route', hostBus: chatReg.hostBus });
    pet.run(BUS_SRC, 'cross-window-bus.js');
    chat.run(BUS_SRC, 'cross-window-bus.js');

    const chatReceived = [];
    chat.win.nekoCrossWindowBus.subscribe('interpage', (env) => chatReceived.push(env.payload));
    pet.win.nekoCrossWindowBus.publish('interpage', { action: 'ping' }, { targetScope: 'chat' });
    assert.equal(chatReceived.length, 1);
    assert.equal(chatReceived[0].action, 'ping');

    // Register a later pagehide listener (just like listeners-and-api.js / app-theater-runtime.js).
    let terminalResult = null;
    chat.win.addEventListener('pagehide', () => {
        terminalResult = chat.win.nekoCrossWindowBus.publish('interpage', { action: 'terminal_cleanup' }, { targetScope: 'pet' });
    });

    const petReceived = [];
    pet.win.nekoCrossWindowBus.subscribe('interpage', (env) => petReceived.push(env.payload));

    // Simulate native browser-fired pagehide that drains microtasks after each listener returns.
    await chat.fireNativePageHide(false);
    assert.equal(terminalResult && terminalResult.ok, true, 'later pagehide listener must still publish even after inter-listener microtask drain');
    assert.equal(petReceived.length, 1);
    assert.equal(petReceived[0].action, 'terminal_cleanup');

    // On unload (or macrotask tick), bus is destroyed cleanly.
    chat.fireUnload();
    assert.equal(chat.win.nekoCrossWindowBus.getTransportMode(), 'none');
    assert.equal(chat.win.nekoCrossWindowBus.publish('interpage', { action: 'late' }).reason, 'bus-destroyed');

    // postMessage mode rejects empty origin and cross-origin packets.
    const webPeer = createWindowSandbox({ pathname: '/', origin: 'http://127.0.0.1:48911' });
    webPeer.run(BUS_SRC, 'cross-window-bus.js');
    const pmReceived = [];
    webPeer.win.nekoCrossWindowBus.subscribe('interpage', (env) => pmReceived.push(env.payload));
    const forgedEnvelope = {
        protocolVersion: 1,
        msgId: 1,
        topic: 'interpage',
        targetScope: 'others',
        senderRole: 'compact-chat',
        senderId: 'other',
        origin: 'http://127.0.0.1:48911',
        timestamp: Date.now(),
        payload: { action: 'forged' },
    };
    webPeer.win.dispatchEvent({ type: 'message', origin: '', data: { __nekoCrossWindowBusV1: true, envelope: forgedEnvelope } });
    webPeer.win.dispatchEvent({ type: 'message', origin: 'https://evil.example', data: { __nekoCrossWindowBusV1: true, envelope: forgedEnvelope } });
    assert.equal(pmReceived.length, 0);
    webPeer.win.dispatchEvent({ type: 'message', origin: 'http://127.0.0.1:48911', data: { __nekoCrossWindowBusV1: true, envelope: forgedEnvelope } });
    assert.equal(pmReceived.length, 1);
});

test('cross-window-chat-mirror never pollutes user or other-character inline data: avatars with current catgirl custom avatar', () => {
    const relay = createPcPr3HostRelay();
    const petReg = relay.registerPeer(1, 'pet');
    const fullReg = relay.registerPeer(3, 'full-chat');

    const pet = createWindowSandbox({ pathname: '/', hostBus: petReg.hostBus, isElectronPet: true });
    const full = createWindowSandbox({ pathname: '/chat_full', hostBus: fullReg.hostBus });

    const uid = 'uid-neko-main';
    const catgirlCustomAvatar = 'data:image/png;base64,CATGIRL_CUSTOM_AVATAR';
    for (const peer of [pet, full]) {
        peer.win.lanlan_config = { lanlan_name: 'Neko' };
        peer.win.appChatAvatarState = {
            getIdentity: () => ({ uid, name: 'Neko', identityEpoch: 1 }),
            getRecord: () => ({ revision: 'rev-7' }),
            getDataUrl: () => catgirlCustomAvatar,
        };
        peer.win.appChatAvatar = { getCurrentAvatarDataUrl: () => catgirlCustomAvatar };
    }

    const fullAppends = [];
    full.win.reactChatWindowHost = { appendMessage(m) { fullAppends.push(m); }, updateMessage() {} };

    pet.run(BUS_SRC, 'cross-window-bus.js');
    pet.run(MIRROR_SRC, 'cross-window-chat-mirror.js');
    full.run(BUS_SRC, 'cross-window-bus.js');
    full.run(MIRROR_SRC, 'cross-window-chat-mirror.js');

    // 1. User message carrying inline data: avatar must not bind to catgirl avatar on wire or receiver.
    pet.win.__nekoMirrorChatAppend(null, {
        id: 'u-1',
        role: 'user',
        author: 'Master',
        avatarUrl: 'data:image/png;base64,' + 'U'.repeat(20_000),
        blocks: [{ type: 'text', text: 'hi from user' }],
    });

    // 2. Foreign-character assistant message carrying inline data: avatar must not bind to current catgirl avatar.
    pet.win.__nekoMirrorChatAppend(null, {
        id: 'visit-1',
        role: 'assistant',
        author: 'VisitingCat',
        avatarUrl: 'data:image/png;base64,' + 'V'.repeat(20_000),
        blocks: [{ type: 'text', text: 'hi from visiting cat' }],
    });

    assert.equal(relay.publishCalls.length, 2);
    assert.deepEqual(collectDataUrls(relay.publishCalls[0].payload), []);
    assert.deepEqual(collectDataUrls(relay.publishCalls[1].payload), []);
    assert.equal(relay.publishCalls[0].payload.message.avatarRef.kind, 'user-avatar-ref');
    assert.equal(relay.publishCalls[1].payload.message.avatarRef.kind, 'local-avatar-cache');
    assert.equal(relay.publishCalls[1].payload.message.avatarRef.author, 'VisitingCat');

    assert.equal(fullAppends.length, 2);
    assert.equal(fullAppends[0].id, 'u-1');
    assert.equal(fullAppends[0].avatarUrl, undefined, 'user message must never receive catgirl avatar');
    assert.equal(fullAppends[0].avatarRef, undefined);
    assert.equal(fullAppends[1].id, 'visit-1');
    assert.equal(fullAppends[1].avatarUrl, undefined, 'foreign-character message must never receive current catgirl avatar');
    assert.equal(fullAppends[1].avatarRef, undefined);
});

test('app-theater-runtime mirrors theater:start-failed to neko_page_channel for selector and closes state.channel on pagehide', async () => {
    const relay = createPcPr3HostRelay();
    const chatReg = relay.registerPeer(2, 'compact-chat');
    const bcHub = createFakeBroadcastHub();

    const closedChannels = [];
    class TrackingBroadcastChannel extends bcHub.FakeBroadcastChannel {
        close() {
            closedChannels.push(this.name);
            super.close();
        }
    }

    const chat = createWindowSandbox({
        pathname: '/chat',
        hostBus: chatReg.hostBus,
        BroadcastChannelCtor: TrackingBroadcastChannel,
    });
    // Force performStart to fail so real theater:start-failed emission runs.
    chat.win.fetch = async () => { throw new Error('simulated network failure'); };
    chat.win.reactChatWindowHost = {
        setViewProps() {},
        openWindow() {},
        closeWindow() {},
        setOnTheaterSubmit() {},
        setOnTheaterSuggestedInputSelect() {},
        setOnTheaterEnd() {},
    };

    const selectorPeer = new TrackingBroadcastChannel('neko_page_channel');
    const selectorInbox = [];
    selectorPeer.addEventListener('message', (ev) => selectorInbox.push(ev.data));

    chat.run(BUS_SRC, 'cross-window-bus.js');
    chat.run(THEATER_TRANSPORT_SRC, 'theater_transport.js');
    chat.run(THEATER_RUNTIME_SRC, 'app-theater-runtime.js');

    // Trigger real theater:start-request from selector over neko_page_channel -> fails -> emits theater:start-failed.
    selectorPeer.postMessage(chat.win.nekoTheaterTransport.createMessage('theater-selector', {
        action: 'theater:start-request',
        launch_id: 'launch-fail-42',
        story_id: 'story-x',
        session_id: 'sess-fail-42',
    }));

    // Wait for async start promise chain to settle.
    await new Promise((resolve) => setTimeout(resolve, 30));

    const startAcceptedMirror = selectorInbox.find(
        (m) => m && m.action === 'theater:start-accepted' && m.launch_id === 'launch-fail-42',
    );
    const startFailedMirror = selectorInbox.find(
        (m) => m && m.action === 'theater:start-failed' && m.launch_id === 'launch-fail-42',
    );
    assert.ok(startAcceptedMirror, 'theater:start-accepted must be mirrored to neko_page_channel');
    assert.ok(startFailedMirror, 'theater:start-failed must be mirrored to neko_page_channel for theater_selector.js');
    assert.equal(startFailedMirror.__nekoBusMirrored, true);

    // Persisted pagehide must keep state.channel open; non-persisted pagehide must close neko_page_channel.
    chat.firePageHide(true);
    assert.equal(closedChannels.filter((n) => n === 'neko_page_channel').length, 0);
    chat.firePageHide(false);
    assert.ok(
        closedChannels.filter((n) => n === 'neko_page_channel').length >= 1,
        'non-persisted pagehide must close state.channel (neko_page_channel)',
    );
    selectorPeer.close();
});

test('app-interpage replays buffered tutorial chat messages to reloaded or late-opened /chat_full on yui_guide_chat_ready with ZERO localStorage', async () => {
    const relay = createPcPr3HostRelay();
    const petReg = relay.registerPeer(1, 'pet');
    const compactReg = relay.registerPeer(2, 'compact-chat');

    const initInterpage = (peer) => {
        peer.win.appState = { lanlan_name: 'Neko' };
        peer.win.lanlan_config = { lanlan_name: 'Neko' };
        peer.run(BUS_SRC, 'cross-window-bus.js');
        peer.rt = mountInterpageCore(peer);
    };

    const pet = createWindowSandbox({ pathname: '/', hostBus: petReg.hostBus, isElectronPet: true });
    const compact = createWindowSandbox({ pathname: '/chat', hostBus: compactReg.hostBus });
    const compactAppends = [];
    const compactUpdates = [];
    compact.win.reactChatWindowHost = {
        appendMessage(msg) { compactAppends.push(msg); return true; },
        updateMessage(id, patch) { compactUpdates.push({ id, patch }); return true; },
        openWindow() {},
    };
    initInterpage(pet);
    initInterpage(compact);

    // 1. Pet posts TWO same-millisecond tutorial appends + streaming updates via nekoBroadcastChannel
    //    (same entry point as director) while /chat_full has NOT opened yet.
    pet.rt.nekoBroadcastChannel.postMessage({
        action: 'yui_guide_append_chat_message',
        message: { id: 'tut-1', role: 'assistant', blocks: [{ type: 'text', text: 'initial' }] },
        timestamp: 1001,
    });
    pet.rt.nekoBroadcastChannel.postMessage({
        action: 'yui_guide_append_chat_message',
        message: { id: 'tut-2', role: 'assistant', blocks: [{ type: 'text', text: 'same-ms-second' }] },
        timestamp: 1001,
        bypassDedup: true,
    });
    pet.rt.nekoBroadcastChannel.postMessage({
        action: 'yui_guide_update_chat_message',
        messageId: 'tut-1',
        patch: {
            status: 'sent',
            actions: [{ id: 'act-1', label: 'Continue' }],
            blocks: [{ type: 'text', text: 'streamed-v1' }],
        },
        timestamp: 1002,
    });
    pet.rt.nekoBroadcastChannel.postMessage({
        action: 'yui_guide_update_chat_message',
        messageId: 'tut-1',
        patch: { blocks: [{ type: 'text', text: 'streamed-final' }] },
        timestamp: 1003,
    });
    assert.equal(pet.localStorageWrites.length, 0, 'replay buffer must stay strictly in memory with zero localStorage writes');

    await new Promise((resolve) => setTimeout(resolve, 25));
    assert.deepEqual(compactAppends.map((m) => m.id), ['tut-1', 'tut-2']);

    // 2. Isolated /chat_full boots later (or reloads) and sends yui_guide_chat_ready to Pet.
    const fullReg = relay.registerPeer(3, 'full-chat');
    const full = createWindowSandbox({ pathname: '/chat_full', hostBus: fullReg.hostBus });
    const fullAppends = [];
    const fullUpdates = [];
    full.win.reactChatWindowHost = {
        appendMessage(msg) { fullAppends.push(msg); return true; },
        updateMessage(id, patch) { fullUpdates.push({ id, patch }); return true; },
        openWindow() {},
    };
    initInterpage(full);
    full.rt.postYuiGuideMessageToPet('yui_guide_chat_ready');

    await new Promise((resolve) => setTimeout(resolve, 25));

    // /chat_full recovered BOTH same-ms appends + merged partial update patches (preserving status & actions + latest blocks)!
    assert.deepEqual(fullAppends.map((m) => m.id), ['tut-1', 'tut-2'], 'late-opened /chat_full must recover all same-ms tutorial appends');
    assert.equal(fullUpdates.length, 1);
    assert.equal(fullUpdates[0].patch.status, 'sent', 'earlier patch status field must be preserved when merged');
    assert.equal(fullUpdates[0].patch.actions?.[0]?.id, 'act-1', 'earlier patch actions field must be preserved when merged');
    assert.equal(fullUpdates[0].patch.blocks?.[0]?.text, 'streamed-final', 'later patch blocks field must override cleanly');

    // Already-synced compact window deduplicated replay via _appliedYuiGuideChatMessageIds (zero duplicate append).
    assert.deepEqual(compactAppends.map((m) => m.id), ['tut-1', 'tut-2'], 'already-synced chat window must not duplicate replayed tutorial messages');

    // 3. yui_guide_tutorial_lifecycle_ended resets applied IDs so a restarted tutorial reusing tut-1 renders cleanly.
    full.rt.clearYuiGuidePcOverlayBridgeState = () => {};
    pet.rt.postYuiGuideMessageToChat('yui_guide_tutorial_lifecycle_ended', { reason: 'done' });
    assert.equal(pet.rt.replayPendingYuiGuideChatMessages(), 0);
    pet.rt.postYuiGuideMessageToChat('yui_guide_append_chat_message', {
        message: { id: 'tut-1', role: 'assistant', blocks: [{ type: 'text', text: 'restarted' }] },
        timestamp: 2001,
    });
    await new Promise((resolve) => setTimeout(resolve, 25));
    assert.deepEqual(fullAppends.map((m) => m.id), ['tut-1', 'tut-2', 'tut-1']);
});

test('request_avatar_capture preserves >512 KiB sourceDataUrl in pure Web via local BC fallback and fails fast on oversized manual crop in Electron IPC', async () => {
    const bigSourceDataUrl = 'data:image/png;base64,' + 'S'.repeat(620_000);
    const compactAvatarDataUrl = 'data:image/png;base64,' + 'C'.repeat(4_000);

    // --- Part A: Pure Web / legacy Electron (BroadcastChannel mode, even WITH nekoTutorialOverlay.relayToChat) ---
    const bcHub = createFakeBroadcastHub();
    const webPet = createWindowSandbox({ pathname: '/', BroadcastChannelCtor: bcHub.FakeBroadcastChannel });
    const webChat = createWindowSandbox({ pathname: '/chat', BroadcastChannelCtor: bcHub.FakeBroadcastChannel });
    const legacyOverlayRelays = [];
    webPet.win.nekoTutorialOverlay = {
        relayToChat(msg) { legacyOverlayRelays.push(msg && msg.action); },
    };
    for (const peer of [webPet, webChat]) {
        peer.win.appState = { lanlan_name: 'Neko' };
        peer.win.lanlan_config = { lanlan_name: 'Neko' };
        peer.run(BUS_SRC, 'cross-window-bus.js');
        peer.rt = mountInterpageCore(peer);
    }
    webPet.win.avatarPortrait = {
        capture: async () => ({
            dataUrl: compactAvatarDataUrl,
            sourceDataUrl: bigSourceDataUrl,
            modelType: 'live2d',
            cropRectPixels: { x: 1, y: 2, w: 3, h: 4 },
        }),
    };

    const webResults = [];
    webChat.rt.nekoBroadcastChannel.addEventListener('message', (ev) => {
        if (ev.data && ev.data.action === 'avatar_capture_result') webResults.push(ev.data);
    });
    webChat.rt.nekoBroadcastChannel.postMessage({
        action: 'request_avatar_capture',
        requestId: 'cap-web-1',
        includeSourceDataUrl: true,
        lanlan_name: 'Neko',
        timestamp: Date.now(),
    });
    await new Promise((resolve) => setTimeout(resolve, 25));

    assert.deepEqual(legacyOverlayRelays, [], 'avatar_capture_result must not be swallowed by nekoTutorialOverlay.relayToChat');
    assert.equal(webResults.length, 1, 'pure Web / legacy Electron oversized avatar_capture_result must be delivered without timing out');
    assert.equal(webResults[0].requestId, 'cap-web-1');
    assert.equal(webResults[0].sourceDataUrl, bigSourceDataUrl);
    assert.equal(webResults[0].dataUrl, compactAvatarDataUrl);

    // --- Part B: Electron IPC mode (/chat_full isolated partition) ---
    const relay = createPcPr3HostRelay();
    const petReg = relay.registerPeer(1, 'pet');
    const fullReg = relay.registerPeer(3, 'full-chat');
    const ipcPet = createWindowSandbox({ pathname: '/', hostBus: petReg.hostBus, isElectronPet: true });
    const ipcFull = createWindowSandbox({ pathname: '/chat_full', hostBus: fullReg.hostBus });
    for (const peer of [ipcPet, ipcFull]) {
        peer.win.appState = { lanlan_name: 'Neko' };
        peer.win.lanlan_config = { lanlan_name: 'Neko' };
        peer.run(BUS_SRC, 'cross-window-bus.js');
        peer.rt = mountInterpageCore(peer);
    }
    ipcPet.win.avatarPortrait = {
        capture: async () => ({
            dataUrl: compactAvatarDataUrl,
            sourceDataUrl: bigSourceDataUrl,
            modelType: 'vrm',
            cropRectPixels: { x: 0, y: 0, w: 10, h: 10 },
        }),
    };

    const ipcResults = [];
    ipcFull.rt.nekoBroadcastChannel.addEventListener('message', (ev) => {
        if (ev.data && ev.data.action === 'avatar_capture_result') ipcResults.push(ev.data);
    });
    ipcFull.rt.nekoBroadcastChannel.postMessage({
        action: 'request_avatar_capture',
        requestId: 'cap-ipc-1',
        includeSourceDataUrl: true,
        lanlan_name: 'Neko',
        timestamp: Date.now(),
    });
    await new Promise((resolve) => setTimeout(resolve, 25));

    assert.equal(ipcResults.length, 1, 'Electron IPC must fail fast on oversized manual crop instead of silently stripping sourceDataUrl or hanging 15s');
    assert.equal(ipcResults[0].requestId, 'cap-ipc-1');
    assert.equal(ipcResults[0].error, true);
    assert.equal(ipcResults[0].reason, 'source-payload-too-large');
    assert.equal(ipcResults[0].dataUrl, undefined);
    // Verify Electron IPC relay NEVER received any >512 KiB message!
    assert.ok(relay.publishCalls.every((c) => Buffer.byteLength(JSON.stringify(c.payload), 'utf8') <= 512 * 1024));
});

test('app-theater-runtime trims oversized >512 KiB mirror history to stay live and restores local chat window if still unpublishable', async () => {
    const relay = createPcPr3HostRelay();
    const petReg = relay.registerPeer(1, 'pet');
    const chatReg = relay.registerPeer(2, 'compact-chat');

    const pet = createWindowSandbox({ pathname: '/', hostBus: petReg.hostBus, isElectronPet: true });
    const chat = createWindowSandbox({ pathname: '/chat', hostBus: chatReg.hostBus });

    // Configure compact desktop chat host with curtain mirror enabled.
    chat.win.document.body.classList.add('neko-electron-runtime');
    chat.win.document.body.classList.add('electron-chat-window');
    chat.win.document.body.getAttribute = (attr) => (attr === 'data-chat-host-kind' ? 'compact' : null);
    chat.win.lanlan_config = { lanlan_name: 'Neko' };
    chat.win.nekoGalCurtain = { enabled: () => true };

    let hideCalls = 0;
    let showCalls = 0;
    chat.win.nekoChatWindow = {
        hide() { hideCalls += 1; },
        show() { showCalls += 1; },
    };
    chat.win.reactChatWindowHost = {
        setViewProps() {},
        openWindow() {},
        closeWindow() {},
        setOnTheaterSubmit() {},
        setOnTheaterSuggestedInputSelect() {},
        setOnTheaterEnd() {},
    };

    const bigPerformanceHistory = Array.from({ length: 300 }, (_, i) => ({
        revision: i + 1,
        input_text: `第${i}轮：` + '猫'.repeat(600),
    }));
    let currentPerformanceHistory = bigPerformanceHistory;

    pet.run(BUS_SRC, 'cross-window-bus.js');
    chat.run(BUS_SRC, 'cross-window-bus.js');
    chat.run(THEATER_TRANSPORT_SRC, 'theater_transport.js');
    chat.win.nekoTheaterTransport = Object.assign({}, chat.win.nekoTheaterTransport, {
        requestJson: async () => ({
            ok: true,
            story_title: 'Long Theater',
            participants: { catgirl_name: 'Neko', player_name: 'Player' },
            session: {
                session_id: 'sess-long-1',
                story_id: 'story-long',
                status: 'active',
                revision: 1,
                performance_history: currentPerformanceHistory,
            },
        }),
    });
    chat.run(THEATER_RUNTIME_SRC, 'app-theater-runtime.js');

    const petMirrorInbox = [];
    pet.win.nekoCrossWindowBus.subscribe('theater-mirror', (env) => petMirrorInbox.push(env.payload));

    // Launch the 300-entry (>550 KiB UTF-8) theater session on compact chat.
    pet.win.nekoCrossWindowBus.publish(
        'theater-runtime',
        chat.win.nekoTheaterTransport.createMessage('theater-selector', {
            action: 'theater:launch-request',
            launch_id: 'launch-long-1',
            story_id: 'story-long',
            session_id: 'sess-long-1',
            revision: 1,
        }),
        { targetScope: 'chat' },
    );
    await new Promise((resolve) => setTimeout(resolve, 40));
    assert.equal(chat.win.nekoTheaterRuntime.isActive(), true);

    // Part A: Pet curtain announces alive -> mirrorProps trims older history entries so snapshot fits <= 512 KiB and delivers!
    pet.win.nekoCrossWindowBus.publish(
        'theater-mirror',
        { t: 'alive', sessionId: 'sess-long-1', on: false },
        { targetScope: 'chat' },
    );
    await new Promise((resolve) => setTimeout(resolve, 15));

    const deliveredProps = petMirrorInbox.filter((m) => m && m.t === 'props');
    assert.equal(deliveredProps.length, 1, 'oversized 300-entry history must be tail-trimmed to fit <= 512 KiB and publish');
    const mirroredHistory = deliveredProps[0].props.theaterPresentation.history;
    assert.ok(mirroredHistory.length > 0 && mirroredHistory.length < 300, `expected trimmed tail history, got ${mirroredHistory.length}`);
    assert.equal(mirroredHistory[mirroredHistory.length - 1].id, 'player-300', 'newest turn must be preserved in trimmed mirror');
    assert.equal(hideCalls, 1, 'compact chat window hides only after mirror publication succeeds');
    assert.equal(chat.win.__nekoGalChatHidden, true);

    // Part B: If even a single entry exceeds 512 KiB (or bus rejects), mirrorProps must NOT stay hidden:
    // it propagates failure and calls releaseMirror() to restore the local compact chat window + send 'stop'.
    currentPerformanceHistory = [{ revision: 1, input_text: '巨'.repeat(200_000) }];
    pet.win.nekoCrossWindowBus.publish(
        'theater-runtime',
        chat.win.nekoTheaterTransport.createMessage('theater-selector', {
            action: 'theater:launch-request',
            launch_id: 'launch-giant-2',
            story_id: 'story-long',
            session_id: 'sess-long-1',
            revision: 1,
        }),
        { targetScope: 'chat' },
    );
    await new Promise((resolve) => setTimeout(resolve, 40));

    assert.equal(chat.win.__nekoGalChatHidden, false, 'unpublishable snapshot must restore local compact chat window');
    assert.ok(showCalls >= 1, 'nekoChatWindow.show() must be called to recover from failed mirror publish');
    assert.ok(petMirrorInbox.some((m) => m && m.t === 'stop'), 'releaseMirror must send stop to pet curtain');
});

test('cross-window-chat-mirror preserves ordinary text/title fields starting with data: while stripping genuine media data URLs', () => {
    const relay = createPcPr3HostRelay();
    const compactReg = relay.registerPeer(2, 'compact-chat');
    const fullReg = relay.registerPeer(3, 'full-chat');

    const compact = createWindowSandbox({ pathname: '/chat', hostBus: compactReg.hostBus });
    const full = createWindowSandbox({ pathname: '/chat_full', hostBus: fullReg.hostBus });

    const fullAppends = [];
    compact.win.reactChatWindowHost = { appendMessage() {}, updateMessage() {} };
    full.win.reactChatWindowHost = { appendMessage(m) { fullAppends.push(m); }, updateMessage() {} };

    for (const peer of [compact, full]) {
        peer.run(BUS_SRC, 'cross-window-bus.js');
        peer.run(MIRROR_SRC, 'cross-window-chat-mirror.js');
    }

    const mediaInline = 'data:image/png;base64,' + 'Q'.repeat(4000);
    compact.win.__nekoMirrorChatAppend(compact.win.reactChatWindowHost, {
        id: 'msg-data-text-1',
        role: 'assistant',
        author: 'Neko',
        title: 'Data: A Collection',
        name: 'data:foo,bar',
        text: 'Data: 本周数据如下……',
        tags: ['Data: weekly', 'data:foo,bar'],
        content: {
            title: 'Data: Weekly Picks',
            subtitle: 'data: 1, 2, 3',
        },
        blocks: [
            { type: 'text', text: 'Data: 本周数据如下……' },
            { type: 'text', text: 'data:image/png;base64,example-in-plain-text' },
            { type: 'image', url: mediaInline, alt: 'Preview' },
        ],
    });

    assert.equal(relay.publishCalls.length, 1);
    const wireMsg = relay.publishCalls[0].payload.message;
    assert.equal(wireMsg.title, 'Data: A Collection');
    assert.equal(wireMsg.titleRef, undefined);
    assert.equal(wireMsg.name, 'data:foo,bar');
    assert.equal(wireMsg.text, 'Data: 本周数据如下……');
    assert.equal(wireMsg.textRef, undefined);
    assert.deepEqual(JSON.parse(JSON.stringify(wireMsg.tags)), ['Data: weekly', 'data:foo,bar']);
    assert.equal(wireMsg.content.title, 'Data: Weekly Picks');
    assert.equal(wireMsg.content.subtitle, 'data: 1, 2, 3');
    assert.equal(wireMsg.blocks[0].text, 'Data: 本周数据如下……');
    assert.equal(wireMsg.blocks[1].text, 'data:image/png;base64,example-in-plain-text');
    assert.equal(wireMsg.blocks[2].url, undefined, 'genuine inline media data URL on url field must still be stripped');
    assert.equal(wireMsg.blocks[2].attachmentRef.mimeType, 'image/png');

    assert.equal(fullAppends.length, 1);
    assert.equal(fullAppends[0].title, 'Data: A Collection');
    assert.equal(fullAppends[0].blocks[0].text, 'Data: 本周数据如下……');
    assert.equal(fullAppends[0].blocks[1].text, 'data:image/png;base64,example-in-plain-text');
    assert.equal(fullAppends[0].blocks[2].type, 'text');
    assert.equal(fullAppends[0].blocks[2].text, '[Preview]');
});

test('CrossWindowBus builds pure JSON snapshots without invoking non-enumerable toJSON or re-reading getters and rejects oversized raw topics in O(1)', () => {
    const relay = createPcPr3HostRelay();
    const petReg = relay.registerPeer(1, 'pet');
    const chatReg = relay.registerPeer(2, 'compact-chat');
    const pet = createWindowSandbox({ pathname: '/', hostBus: petReg.hostBus, isElectronPet: true });
    const chat = createWindowSandbox({ pathname: '/chat', hostBus: chatReg.hostBus });
    pet.run(BUS_SRC, 'cross-window-bus.js');
    chat.run(BUS_SRC, 'cross-window-bus.js');

    const received = [];
    chat.win.nekoCrossWindowBus.subscribe('safe-json', (env) => received.push(env.payload));

    let arrayToJsonCalled = false;
    const trickyArray = [1, 2];
    Object.defineProperty(trickyArray, 'toJSON', {
        enumerable: false,
        value() {
            arrayToJsonCalled = true;
            return { replaced: true };
        },
    });

    let objToJsonCalled = false;
    const trickyObj = { ok: true };
    Object.defineProperty(trickyObj, 'toJSON', {
        enumerable: false,
        value() {
            objToJsonCalled = true;
            return { hijacked: true };
        },
    });

    let getterReads = 0;
    const getterHost = {};
    Object.defineProperty(getterHost, 'value', {
        enumerable: true,
        get() {
            getterReads += 1;
            return getterReads === 1 ? 'first-read' : 'mutated-second-read';
        },
    });

    const pubRes = pet.win.nekoCrossWindowBus.publish(
        'safe-json',
        { arr: trickyArray, obj: trickyObj, getter: getterHost },
        { targetScope: 'chat' },
    );
    assert.equal(pubRes.ok, true);
    assert.equal(arrayToJsonCalled, false, 'non-enumerable Array.toJSON must never execute');
    assert.equal(objToJsonCalled, false, 'non-enumerable Object.toJSON must never execute');
    assert.equal(getterReads, 1, 'getter must only be evaluated once during snapshot validation');
    assert.deepEqual(received, [{
        arr: [1, 2],
        obj: { ok: true },
        getter: { value: 'first-read' },
    }]);

    // Oversized whitespace-padded topic must be rejected BEFORE trim() in O(1).
    const paddedTopic = ' '.repeat(200) + 'chat-mirror';
    const topicRes = pet.win.nekoCrossWindowBus.publish(paddedTopic, { a: 1 }, { targetScope: 'chat' });
    assert.equal(topicRes.ok, false);
    assert.equal(topicRes.reason, 'invalid-topic');
});

test('tutorial replay keeps append+update atomic beyond 60s and slow chat host drop does not poison applied IDs', async () => {
    const relay = createPcPr3HostRelay();
    const petReg = relay.registerPeer(1, 'pet');
    const chatReg = relay.registerPeer(3, 'full-chat');

    const pet = createWindowSandbox({ pathname: '/', hostBus: petReg.hostBus, isElectronPet: true });
    const chat = createWindowSandbox({ pathname: '/chat_full', hostBus: chatReg.hostBus });

    let fakeNow = 1_700_000_000_000;
    const FakeDate = class extends Date {
        static now() { return fakeNow; }
    };
    for (const peer of [pet, chat]) {
        peer.win.Date = FakeDate;
        peer.sandbox.Date = FakeDate;
    }

    for (const peer of [pet, chat]) {
        peer.win.appState = { lanlan_name: 'Neko' };
        peer.win.lanlan_config = { lanlan_name: 'Neko' };
        peer.run(BUS_SRC, 'cross-window-bus.js');
        peer.rt = mountInterpageCore(peer, { runRelay: false });
    }
    mountInterpageRelay(pet, pet.rt);

    // 1. Pet appends at t=0, updates at t=59s and t=125s (well past legacy 60s TTL).
    pet.rt.nekoBroadcastChannel.postMessage({
        action: 'yui_guide_append_chat_message',
        message: { id: 'tut-long-1', role: 'assistant', text: 'initial', status: 'streaming' },
        timestamp: fakeNow,
    });
    fakeNow += 59_000;
    pet.rt.nekoBroadcastChannel.postMessage({
        action: 'yui_guide_update_chat_message',
        messageId: 'tut-long-1',
        patch: { text: 'updated-at-59s' },
        timestamp: fakeNow,
    });
    fakeNow += 66_000; // t = 125s (> 60s since append!)
    pet.rt.nekoBroadcastChannel.postMessage({
        action: 'yui_guide_update_chat_message',
        messageId: 'tut-long-1',
        patch: { status: 'done' },
        timestamp: fakeNow,
    });

    // 2. Chat window mounts at t=180s (3 minutes after append) WITHOUT reactChatWindowHost ready yet.
    fakeNow += 55_000;
    const fastTimers = [];
    chat.rt.yuiGuideInterpageResources.setTimeout = (fn) => {
        fastTimers.push(fn);
        return fastTimers.length;
    };
    mountInterpageRelay(chat, chat.rt);

    // Trigger replay while reactChatWindowHost is absent; exhaust all 50 flush retries so batch drops.
    chat.rt.postYuiGuideMessageToPet('yui_guide_chat_ready');
    for (let i = 0; i < 60 && fastTimers.length > 0; i += 1) {
        const fn = fastTimers.shift();
        fn();
    }
    assert.equal(fastTimers.length, 0, 'slow host retry loop should have dropped the pending batch');

    // 3. Now reactChatWindowHost finishes mounting (and first rejects once with null, then accepts).
    const chatAppends = [];
    const chatUpdates = [];
    let rejectFirst = true;
    chat.win.reactChatWindowHost = {
        appendMessage(msg) {
            if (rejectFirst) {
                rejectFirst = false;
                return null;
            }
            chatAppends.push(msg);
            return msg;
        },
        updateMessage(id, patch) {
            chatUpdates.push({ id, patch });
            return true;
        },
        openWindow() {},
    };

    // First replay hits null rejection from host -> ID must still NOT be poisoned.
    fakeNow += 1_000;
    chat.rt.postYuiGuideMessageToPet('yui_guide_chat_ready');
    while (fastTimers.length > 0) fastTimers.shift()();
    assert.equal(chatAppends.length, 0, 'rejected append must not be counted as applied');

    // Second replay succeeds -> both append and merged patch (from t=59s + t=125s) arrive!
    fakeNow += 1_000;
    chat.rt.postYuiGuideMessageToPet('yui_guide_chat_ready');
    while (fastTimers.length > 0) fastTimers.shift()();
    assert.equal(chatAppends.length, 1, 'append must survive >60s alongside its update and recover after slow-host drop');
    assert.equal(chatAppends[0].id, 'tut-long-1');
    assert.equal(chatUpdates.length >= 1, true);
    const lastUpdate = chatUpdates[chatUpdates.length - 1];
    assert.equal(lastUpdate.id, 'tut-long-1');
    assert.equal(lastUpdate.patch.text, 'updated-at-59s');
    assert.equal(lastUpdate.patch.status, 'done');

    // 4. Advance to 29 minutes after update #2 (31 minutes after initial append!):
    //    Because append + update share one atomic unit refreshed by update #2, BOTH
    //    are still replayed to a newly opened chat window!
    fakeNow = 1_700_000_000_000 + 125_000 + (29 * 60 * 1000);
    const lateReg = relay.registerPeer(4, 'compact-chat');
    const lateChat = createWindowSandbox({ pathname: '/chat', hostBus: lateReg.hostBus });
    lateChat.win.Date = FakeDate;
    lateChat.sandbox.Date = FakeDate;
    const lateAppends = [];
    const lateUpdates = [];
    lateChat.win.appState = { lanlan_name: 'Neko' };
    lateChat.win.lanlan_config = { lanlan_name: 'Neko' };
    lateChat.win.reactChatWindowHost = {
        appendMessage(msg) { lateAppends.push(msg); return msg; },
        updateMessage(id, patch) { lateUpdates.push({ id, patch }); return true; },
        openWindow() {},
    };
    lateChat.run(BUS_SRC, 'cross-window-bus.js');
    lateChat.rt = mountInterpageCore(lateChat);
    lateChat.rt.postYuiGuideMessageToPet('yui_guide_chat_ready');
    await new Promise((resolve) => setTimeout(resolve, 25));
    assert.equal(lateAppends.length, 1, 'shared unit must keep append alive alongside update past 30m from initial append');
    assert.equal(lateAppends[0].id, 'tut-long-1');
    assert.equal(lateUpdates.length, 1);
    assert.equal(lateUpdates[0].patch.text, 'updated-at-59s');
    assert.equal(lateUpdates[0].patch.status, 'done');
});

test('Electron IPC async ack failure retries compact-surface unavailable state and restores theater mirror window', async () => {
    // --- Part A: idle_chat_compact_surface_state available:false async ack failure retries ---
    let publishAttempt = 0;
    const deliveredToPet = [];
    const flakyHostBus = {
        protocolVersion: 1,
        maxBytes: 512 * 1024,
        publish(topic, payload, options) {
            publishAttempt += 1;
            if (publishAttempt === 1) {
                return Promise.resolve({ ok: false, reason: 'ipc-router-busy' });
            }
            deliveredToPet.push({ topic, payload, options });
            return Promise.resolve({ ok: true, deliveredCount: 1 });
        },
        subscribe() {
            return () => {};
        },
    };
    const chat = createWindowSandbox({ pathname: '/chat', hostBus: flakyHostBus });
    chat.win.appState = { lanlan_name: 'Neko' };
    chat.win.lanlan_config = { lanlan_name: 'Neko' };
    chat.run(BUS_SRC, 'cross-window-bus.js');
    chat.rt = mountInterpageCore(chat, { runRelay: false });
    const retryCallbacks = [];
    chat.rt.yuiGuideInterpageResources.setTimeout = (fn) => {
        retryCallbacks.push(fn);
        return retryCallbacks.length;
    };
    chat.rt.yuiGuideInterpageResources.clearTimeout = () => {};
    mountInterpageRelay(chat, chat.rt, { bindOnMessage: false });

    chat.rt.postIdleChatCompactSurfaceState({
        available: false,
        screenRect: null,
        reason: 'window-hidden',
    });
    // Wait for async ack microtask to settle and schedule retry.
    await new Promise((resolve) => setTimeout(resolve, 10));
    assert.equal(retryCallbacks.length, 1, 'async IPC ack failure for available:false must schedule a retry');
    retryCallbacks.shift()();
    await new Promise((resolve) => setTimeout(resolve, 10));
    assert.equal(deliveredToPet.length, 1, 'scheduled retry must re-deliver available:false to Pet');
    assert.equal(deliveredToPet[0].payload.available, false);

    // --- Part B: theater mirrorProps async IPC ack failure restores local compact chat window ---
    // --- Part C: stale empty theater:speech-allowlist async ack failure never overwrites newer non-empty allowlist ---
    const tRelay = createPcPr3HostRelay();
    const tPetReg = tRelay.registerPeer(1, 'pet');
    const tChatReg = tRelay.registerPeer(2, 'compact-chat');
    const allowlistPublishes = [];
    let resolveStaleEmptyAllowlistAck = null;
    let failLatestEmptyAllowlistOnce = false;
    const wrappedChatHostBus = Object.assign({}, tChatReg.hostBus, {
        publish(topic, payload, options) {
            if (topic === 'theater-mirror' && payload && payload.t === 'props') {
                return Promise.resolve({ ok: false, reason: 'ipc-router-error' });
            }
            if (topic === 'theater-runtime' && payload && payload.action === 'theater:speech-allowlist') {
                allowlistPublishes.push(payload.request_ids.slice());
                if (payload.request_ids.length === 0 && !resolveStaleEmptyAllowlistAck) {
                    return new Promise((resolve) => {
                        resolveStaleEmptyAllowlistAck = resolve;
                    });
                }
                if (payload.request_ids.length === 0 && failLatestEmptyAllowlistOnce) {
                    failLatestEmptyAllowlistOnce = false;
                    return Promise.resolve({ ok: false, reason: 'ipc-transient-fail' });
                }
            }
            return tChatReg.hostBus.publish(topic, payload, options);
        },
    });
    const tPet = createWindowSandbox({ pathname: '/', hostBus: tPetReg.hostBus, isElectronPet: true });
    const tChat = createWindowSandbox({ pathname: '/chat', hostBus: wrappedChatHostBus });
    tChat.win.document.body.classList.add('neko-electron-runtime');
    tChat.win.document.body.classList.add('electron-chat-window');
    tChat.win.document.body.getAttribute = (attr) => (attr === 'data-chat-host-kind' ? 'compact' : null);
    tChat.win.lanlan_config = { lanlan_name: 'Neko' };
    tChat.win.nekoGalCurtain = { enabled: () => true };

    let tHideCalls = 0;
    let tShowCalls = 0;
    tChat.win.nekoChatWindow = {
        hide() { tHideCalls += 1; },
        show() { tShowCalls += 1; },
    };
    tChat.win.reactChatWindowHost = {
        setViewProps() {},
        openWindow() {},
        closeWindow() {},
        setOnTheaterSubmit() {},
        setOnTheaterSuggestedInputSelect() {},
        setOnTheaterEnd() {},
    };
    tPet.run(BUS_SRC, 'cross-window-bus.js');
    tChat.run(BUS_SRC, 'cross-window-bus.js');
    tChat.run(THEATER_TRANSPORT_SRC, 'theater_transport.js');
    let speakRelease = null;
    let launchPhase = 1;
    tChat.win.nekoTheaterTransport = Object.assign({}, tChat.win.nekoTheaterTransport, {
        requestJson: async (url) => {
            if (String(url || '').includes('speak')) {
                await new Promise((resolve) => { speakRelease = resolve; });
                return { ok: true };
            }
            if (launchPhase === 2) {
                return {
                    ok: true,
                    story_title: 'Async Ack Theater 2',
                    participants: { catgirl_name: 'Neko', player_name: 'Player' },
                    session: {
                        session_id: 'sess-ack-2',
                        story_id: 'story-ack',
                        status: 'active',
                        revision: 2,
                        opening_performance: {
                            content: [{ type: 'dialogue', speaker_id: 'active_catgirl', text: 'Meow' }],
                        },
                        performance_history: [],
                    },
                };
            }
            return {
                ok: true,
                story_title: 'Async Ack Theater',
                participants: { catgirl_name: 'Neko', player_name: 'Player' },
                session: {
                    session_id: 'sess-ack-1',
                    story_id: 'story-ack',
                    status: 'active',
                    revision: 1,
                    performance_history: [{ revision: 1, input_text: 'hello' }],
                },
            };
        },
    });
    tChat.run(THEATER_RUNTIME_SRC, 'app-theater-runtime.js');

    // Deliver launch request 1 -> publishes initial empty theater:speech-allowlist (ack held pending).
    tPet.win.nekoCrossWindowBus.publish(
        'theater-runtime',
        tChat.win.nekoTheaterTransport.createMessage('theater-selector', {
            action: 'theater:launch-request',
            launch_id: 'launch-ack-1',
            story_id: 'story-ack',
            session_id: 'sess-ack-1',
            revision: 1,
        }),
        { targetScope: 'chat' },
    );
    await new Promise((resolve) => setTimeout(resolve, 40));
    assert.equal(tChat.win.nekoTheaterRuntime.isActive(), true);

    // Pet announces curtain alive -> compact sends props -> async IPC ack rejects -> releaseMirror restores compact window!
    tPet.win.nekoCrossWindowBus.publish(
        'theater-mirror',
        { t: 'alive', sessionId: 'sess-ack-1', on: false },
        { targetScope: 'chat' },
    );
    await new Promise((resolve) => setTimeout(resolve, 25));

    assert.equal(tHideCalls, 1);
    assert.equal(tShowCalls >= 1, true, 'async IPC ack failure on theater mirror props must restore local compact chat window');
    assert.equal(tChat.win.__nekoGalChatHidden, false);

    // Deliver launch request 2 with launch_action='start' and an opening dialogue block -> publishes a NEWER non-empty theater:speech-allowlist.
    launchPhase = 2;
    tPet.win.nekoCrossWindowBus.publish(
        'theater-runtime',
        tChat.win.nekoTheaterTransport.createMessage('theater-selector', {
            action: 'theater:launch-request',
            launch_id: 'launch-ack-2',
            launch_action: 'start',
            story_id: 'story-ack',
            session_id: 'sess-ack-2',
            revision: 2,
        }),
        { targetScope: 'chat' },
    );
    await new Promise((resolve) => setTimeout(resolve, 50));
    assert.ok(
        allowlistPublishes.some((ids) => ids.length > 0),
        'newer scene dialogue must publish a non-empty speech allowlist',
    );
    assert.equal(typeof resolveStaleEmptyAllowlistAck, 'function', 'first empty allowlist ack must be captured');

    // Now fail the STALE empty allowlist ack from scene 1 -> must NOT retry and overwrite scene 2's non-empty allowlist!
    const countBeforeStaleFail = allowlistPublishes.length;
    resolveStaleEmptyAllowlistAck({ ok: false, reason: 'stale-ipc-error' });
    await new Promise((resolve) => setTimeout(resolve, 20));
    assert.equal(
        allowlistPublishes.length,
        countBeforeStaleFail,
        'stale empty speech-allowlist ack failure must not retry over a newer non-empty allowlist',
    );

    // Meanwhile, when the LATEST empty allowlist (unload withdrawal) fails async ack, it MUST retry once.
    failLatestEmptyAllowlistOnce = true;
    const countBeforeUnload = allowlistPublishes.length;
    tChat.win.dispatchEvent({ type: 'beforeunload' });
    await new Promise((resolve) => setTimeout(resolve, 20));
    assert.equal(
        allowlistPublishes.length,
        countBeforeUnload + 2,
        'latest empty speech-allowlist withdrawal must retry once on async IPC ack failure',
    );
    assert.equal(allowlistPublishes[allowlistPublishes.length - 1].length, 0);
    if (speakRelease) speakRelease();
});

test('1B-B1c chat.html loads app-settings-store.js after cross-window-bus.js and pages_router.py tracks its asset version', () => {
    const chatHtml = expandInitDomains(fs.readFileSync(path.join(REPO_ROOT, 'templates/chat.html'), 'utf8'));
    const pagesRouter = fs.readFileSync(path.join(REPO_ROOT, 'main_routers/pages_router.py'), 'utf8');

    const busIdx = chatHtml.indexOf('data-init-domain="cross-window-bus"');
    const storeIdx = chatHtml.indexOf('/static/dist/app-shell/init.js?v={{ static_asset_version }}" data-init-domain="app-settings-store"');
    const subtitleIdx = chatHtml.indexOf('/static/subtitle/subtitle-shared.js');
    const stateIdx = chatHtml.indexOf('data-init-domain="app-state"');
    const settingsIdx = chatHtml.indexOf('data-init-domain="app-settings"');

    assert.ok(busIdx >= 0, 'chat.html must include cross-window-bus.js');
    assert.ok(storeIdx > busIdx, 'chat.html must load app-settings-store.js after cross-window-bus.js');
    assert.ok(subtitleIdx > storeIdx, 'chat.html must load app-settings-store.js before subtitle-shared.js');
    assert.ok(stateIdx > storeIdx, 'chat.html must load app-settings-store.js before app-state.js');
    assert.ok(settingsIdx > storeIdx, 'chat.html must load app-settings-store.js before app-settings.js');
    const assetVersionTupleMatch = pagesRouter.match(/_YUI_GUIDE_ASSET_VERSION_PATHS\s*=\s*\(([\s\S]*?)\r?\n\)/);
    assert.ok(assetVersionTupleMatch, 'pages_router.py must define _YUI_GUIDE_ASSET_VERSION_PATHS tuple');
    const shellPaths = pagesRouter.match(/_APP_SHELL_ASSET_VERSION_PATHS\s*=\s*\(([\s\S]*?)\r?\n\)/);
    assert.ok(shellPaths && assetVersionTupleMatch[1].includes('*_APP_SHELL_ASSET_VERSION_PATHS'));
    assert.ok(
        shellPaths[1].includes('"static/dist/app-shell/neko-chat-shell.iife.js"'),
        'pages_router.py must track the chat shell providing app-settings-store inside _YUI_GUIDE_ASSET_VERSION_PATHS',
    );
});

test('1B-B1c C6 bridge-command-bus & foundation stop writing deprecated localStorage queue and reject { ok: false } publish results', () => {
    const BRIDGE_CMD_BUS_SRC = fs.readFileSync(path.join(REPO_ROOT, 'static/tutorial/core/bridge-command-bus.js'), 'utf8');
    const FOUNDATION_SRC = fs.readFileSync(path.join(REPO_ROOT, 'static/tutorial/yui-guide/director/foundation.js'), 'utf8');
    const QUEUE_KEY = 'neko_yui_guide_chat_bridge_queue_v1';

    const relay = createPcPr3HostRelay();
    const petPeer = relay.registerPeer(301, 'pet');
    const chatPeer = relay.registerPeer(302, 'full-chat');

    const pet = createWindowSandbox({ pathname: '/', hostBus: petPeer.hostBus, isElectronPet: true });
    const chat = createWindowSandbox({ pathname: '/chat_full', hostBus: chatPeer.hostBus });
    pet.run(BUS_SRC, 'cross-window-bus.js');
    chat.run(BUS_SRC, 'cross-window-bus.js');
    pet.run(BRIDGE_CMD_BUS_SRC, 'bridge-command-bus.js');
    pet.win.__YuiGuideDirector = {};
    pet.win.NekoGuideCore = runMigratedPartInContext('frontend/app-shell/src/entries/guide-core.ts', pet.sandbox);
    pet.run(FOUNDATION_SRC, 'foundation.js');

    const received = [];
    chat.win.nekoCrossWindowBus.subscribe('yui-guide-bridge', (env) => {
        received.push(env.payload);
    });

    const foundation = pet.win.__YuiGuideDirector;
    // Pre-seed legacy key to verify readQueue returns [] and clearQueue still cleans legacy residue.
    pet.win.localStorage.setItem(QUEUE_KEY, JSON.stringify([{ action: 'legacy' }]));
    pet.localStorageWrites.length = 0;

    assert.deepEqual(JSON.parse(JSON.stringify(foundation.readYuiGuideChatBridgeQueue())), []);
    foundation.enqueueYuiGuideChatBridgeMessage({ action: 'yui_guide_append_chat_message', text: 'noop' });
    assert.equal(
        pet.localStorageWrites.filter((w) => w.key === QUEUE_KEY).length,
        0,
        'foundation enqueue must never write deprecated localStorage queue',
    );

    // Normal send goes through CrossWindowBus channel adapter with zero localStorage queue writes.
    const busChannel = {
        postMessage: (msg) => pet.win.nekoCrossWindowBus.publish('yui-guide-bridge', msg, { targetScope: 'chat' }),
    };
    const okSent = foundation.postYuiGuideChatBridgeMessage(busChannel, {
        action: 'yui_guide_append_chat_message',
        text: 'hello-bus',
    });
    assert.equal(okSent, true);
    assert.equal(received.length, 1);
    assert.equal(received[0].text, 'hello-bus');
    assert.equal(
        pet.localStorageWrites.filter((w) => w.key === QUEUE_KEY).length,
        0,
        'postYuiGuideChatBridgeMessage must not write deprecated localStorage queue',
    );

    // clearQueue via TutorialBridgeCommandBus still removes legacy residue.
    const cleanupBus = pet.win.TutorialBridgeCommandBus.createTutorialBridgeCommandBus({
        window: pet.win,
        channelProvider: () => busChannel,
    });
    cleanupBus.clearQueue();
    assert.equal(pet.win.localStorage.getItem(QUEUE_KEY), null);

    // Sync { ok: false } or false returned by channel.postMessage must cause post()/postToPet() to return false.
    const failingBus = pet.win.TutorialBridgeCommandBus.createTutorialBridgeCommandBus({
        window: pet.win,
        channelProvider: () => ({
            postMessage: () => ({ ok: false, reason: 'payload-too-large' }),
        }),
    });
    assert.equal(
        failingBus.post({ action: 'yui_guide_append_chat_message', text: 'oversized' }),
        false,
        'bridge-command-bus post() must return false when channel.postMessage returns { ok: false }',
    );
    assert.equal(
        failingBus.postToPet('yui_guide_user_ready', { ok: 1 }),
        false,
        'bridge-command-bus postToPet() must return false when channel.postMessage returns { ok: false }',
    );

    // Also verify foundation.postYuiGuideChatBridgeMessage and fallback command bus reject synchronous { ok: false }.
    const rejectingChannel = {
        postMessage: () => ({ ok: false, reason: 'rejected' }),
    };
    const failedFoundationSend = foundation.postYuiGuideChatBridgeMessage(rejectingChannel, {
        action: 'yui_guide_append_chat_message',
        text: 'should-fail',
    });
    assert.equal(
        failedFoundationSend,
        false,
        'foundation.postYuiGuideChatBridgeMessage must return false when publish returns { ok: false }',
    );
    const fallbackBus = foundation.createYuiGuideChatBridgeCommandBus({
        channelProvider: () => rejectingChannel,
    });
    assert.equal(
        fallbackBus.post({ action: 'yui_guide_append_chat_message', text: 'should-fail-fallback' }),
        false,
        'foundation fallback bus post() must return false when publish returns { ok: false }',
    );
});

test('1B-B1c subtitle-shared.js syncs across isolated /chat_full partition via CrossWindowBus with zero echo loop and notifies NekoSettingsStore', () => {
    const STORE_SRC = flatDomainScript('static/app/app-settings-store.js');
    const SUBTITLE_SHARED_SRC = fs.readFileSync(path.join(REPO_ROOT, 'static/subtitle/subtitle-shared.js'), 'utf8');

    const relay = createPcPr3HostRelay();
    const petPeer = relay.registerPeer(401, 'pet');
    const chatFullPeer = relay.registerPeer(402, 'full-chat');

    const pet = createWindowSandbox({ pathname: '/', hostBus: petPeer.hostBus, isElectronPet: true });
    const chatFull = createWindowSandbox({ pathname: '/chat_full', hostBus: chatFullPeer.hostBus });
    pet.sandbox.navigator = { language: 'zh-CN' };
    chatFull.sandbox.navigator = { language: 'zh-CN' };

    pet.run(BUS_SRC, 'cross-window-bus.js');
    pet.run(STORE_SRC, 'app-settings-store.js');
    pet.run(SUBTITLE_SHARED_SRC, 'subtitle-shared.js');

    chatFull.run(BUS_SRC, 'cross-window-bus.js');
    chatFull.run(STORE_SRC, 'app-settings-store.js');
    chatFull.run(SUBTITLE_SHARED_SRC, 'subtitle-shared.js');

    const storeChanges = [];
    chatFull.win.NekoSettingsStore.subscribe((d) => storeChanges.push(JSON.parse(JSON.stringify(d))));

    const publishesBefore = relay.publishCalls.length;
    pet.win.nekoSubtitleShared.updateSettings({ subtitleEnabled: true, subtitleFontSize: 34 });

    assert.equal(chatFull.win.nekoSubtitleShared.getSettings().subtitleEnabled, true, 'isolated /chat_full must receive subtitleEnabled=true via CrossWindowBus');
    assert.equal(chatFull.win.nekoSubtitleShared.getSettings().subtitleFontSize, 34);
    assert.ok(
        storeChanges.some((d) => d.key === 'subtitleEnabled' && d.value === true && d.external === true),
        'subtitle-shared bus sync must notify NekoSettingsStore subscribers for subtitleEnabled',
    );
    assert.ok(
        storeChanges.some((d) => d.key === 'subtitleFontSize' && d.value === 34 && d.external === true),
        'subtitle-shared bus sync must notify NekoSettingsStore subscribers for subtitleFontSize',
    );
    assert.equal(
        chatFull.win.localStorage.getItem('subtitleEnabled'),
        'true',
        'isolated /chat_full must persist received subtitleEnabled patch into its localStorage',
    );
    assert.equal(
        relay.publishCalls.length,
        publishesBefore + 1,
        'subtitle-shared receiver must NOT echo subtitle-settings back over CrossWindowBus',
    );
});

test('1B-B1c app-proactive reads NekoSettingsStore + sharedSwitchRevokedElsewhere instead of stale isolated localStorage', () => {
    const PROACTIVE_SRC = flatDomainScript('static/app/app-proactive.js');

    const box = createWindowSandbox({ pathname: '/chat_full' });
    box.win.localStorage.setItem('project_neko_settings', JSON.stringify({
        proactiveChatEnabled: false,
        proactiveVisionEnabled: false,
        proactiveVisionChatEnabled: false,
        proactivePersonalChatEnabled: false,
    }));
    let storeValues = {
        proactiveChatEnabled: true,
        proactiveVisionEnabled: true,
        proactiveVisionChatEnabled: true,
        proactivePersonalChatEnabled: true,
    };
    let revokedKeys = new Set();
    box.win.appState = Object.assign({ settingsHydrated: true }, storeValues);
    box.win.NekoSettingsStore = {
        get(key) { return storeValues[key]; },
    };
    box.win.appSettings = {
        sharedSwitchRevokedElsewhere(key) { return revokedKeys.has(key); },
    };
    box.run(PROACTIVE_SRC, 'app-proactive.js');

    assert.equal(
        box.win.appProactive.isProactiveVisionEnabledNow(),
        true,
        'app-proactive must trust NekoSettingsStore=true over stale isolated localStorage=false when not revoked',
    );
    assert.equal(box.win.appProactive.canProactiveVisionRunDuringSpeech(), true);

    // Flipping NekoSettingsStore (e.g. via CrossWindowBus) turns the switch off immediately.
    storeValues.proactiveVisionEnabled = false;
    assert.equal(box.win.appProactive.isProactiveVisionEnabledNow(), false);

    // Revocation flag also blocks immediately.
    storeValues.proactiveVisionEnabled = true;
    revokedKeys.add('proactiveVisionEnabled');
    assert.equal(box.win.appProactive.isProactiveVisionEnabledNow(), false);
});

test('1B-B1c tutorial settings-tour-flow & director-core prefer [data-neko-setting] selectors with legacy ID fallback', () => {
    const TOUR_FLOW_SRC = fs.readFileSync(path.join(REPO_ROOT, 'static/tutorial/core/settings-tour-flow.js'), 'utf8');
    const DIRECTOR_CORE_SRC = fs.readFileSync(path.join(REPO_ROOT, 'static/tutorial/yui-guide/director/director-core.js'), 'utf8');

    // 1) settings-tour-flow readToggleChecked discovers nested [data-neko-setting] checkbox.
    const tourBox = createWindowSandbox({ pathname: '/' });
    tourBox.run(TOUR_FLOW_SRC, 'settings-tour-flow.js');
    const flow = new tourBox.win.TutorialSettingsTourFlow.SettingsTourFlow({});
    const container = {
        tagName: 'DIV',
        querySelector(sel) {
            if (sel === 'input[type="checkbox"]') {
                return { tagName: 'INPUT', type: 'checkbox', checked: true };
            }
            return null;
        },
    };
    assert.equal(flow.readToggleChecked(container), true);

    // 2) director-core Day4 mouse-tracking & privacy-mode target resolution prefers [data-neko-setting] inside panel and falls back to legacy IDs.
    const declGazeEl = { id: 'decl-gaze' };
    const legacyGazeEl = { id: 'live2d-mouse-tracking-toggle' };
    const declPrivacyEl = { id: 'decl-privacy' };
    const legacyPrivacyEl = { id: 'live2d-privacy-mode-button' };
    let enableDeclarative = true;

    const fakeAnimPanel = {
        querySelectorAll(sel) {
            if (enableDeclarative && sel === '[data-neko-setting="mouseTrackingEnabled"]') return [declGazeEl];
            return [];
        },
    };
    const fakePrivacyPanel = {
        querySelectorAll(sel) {
            if (enableDeclarative && sel === '[data-neko-setting="privacyMode"]') return [declPrivacyEl];
            return [];
        },
    };
    const dirBox = createWindowSandbox({ pathname: '/' });
    dirBox.win.document.querySelector = (sel) => {
        if (sel === '#live2d-mouse-tracking-toggle') return legacyGazeEl;
        if (sel === '#live2d-toggle-proactive-vision') return legacyPrivacyEl;
        return null;
    };
    dirBox.win.document.querySelectorAll = (sel) => {
        if (enableDeclarative && sel === '[data-neko-setting="mouseTrackingEnabled"]') return [declGazeEl];
        if (enableDeclarative && sel === '[data-neko-setting="privacyMode"]') return [declPrivacyEl];
        return [];
    };
    dirBox.win.YuiGuideOverlay = class {};
    const directorFactory = new Function('window', 'document', 'namespace', `${DIRECTOR_CORE_SRC.replace(/^\(function\s*\(namespace\)\s*\{/, '').replace(/\}\)\([^)]*\);?\s*$/, '')}`);
    const ns = {
        YuiGuideVoiceQueue: class {},
        YuiGuideEmotionBridge: class {},
        CursorAnchorStore: class {},
    };
    directorFactory(dirBox.win, dirBox.win.document, ns);
    const proto = ns.YuiGuideDirector.prototype;
    const fakeDirector = Object.assign(Object.create(proto), {
        isElementVisible: () => true,
        resolveElement: (sel) => {
            if (sel === '#${p}-mouse-tracking-toggle') return legacyGazeEl;
            if (sel === '#${p}-toggle-proactive-vision') return legacyPrivacyEl;
            return null;
        },
        getAvatarFloatingSidePanel: (panelId) => {
            if (panelId === 'animation-settings') return fakeAnimPanel;
            if (panelId === 'interval-proactive-vision') return fakePrivacyPanel;
            return null;
        },
    });

    assert.equal(proto.getDay4MouseTrackingTarget.call(fakeDirector), declGazeEl, 'must prefer [data-neko-setting="mouseTrackingEnabled"]');
    assert.equal(proto.getDay4PrivacyModeButtonTarget.call(fakeDirector), declPrivacyEl, 'must prefer [data-neko-setting="privacyMode"]');

    enableDeclarative = false;
    assert.equal(proto.getDay4MouseTrackingTarget.call(fakeDirector), legacyGazeEl, 'must fall back to #live2d-mouse-tracking-toggle');
    assert.equal(proto.getDay4PrivacyModeButtonTarget.call(fakeDirector), legacyPrivacyEl, 'must fall back to #live2d-toggle-proactive-vision');
});

test('1B-B1c #709 #1 & #706 #5b: subtitle-shared persist:false skips Bus broadcast, monotonic writeId blocks same-partition rollback, and incoming normalization avoids redundant storage writes', () => {
    const SUBTITLE_SHARED_SRC = fs.readFileSync(path.join(REPO_ROOT, 'static/subtitle/subtitle-shared.js'), 'utf8');
    const STORE_SRC = flatDomainScript('static/app/app-settings-store.js');

    // (1) persist: false must NOT broadcast over Bus or dirty peer localStorage; inbound persist: false is also ignored.
    {
        const relay = createPcPr3HostRelay();
        const petPeer = relay.registerPeer(501, 'pet');
        const chatPeer = relay.registerPeer(502, 'full-chat');
        const pet = createWindowSandbox({ pathname: '/', hostBus: petPeer.hostBus, isElectronPet: true });
        const chat = createWindowSandbox({ pathname: '/chat_full', hostBus: chatPeer.hostBus });
        pet.sandbox.navigator = { language: 'zh-CN' };
        chat.sandbox.navigator = { language: 'zh-CN' };
        pet.run(BUS_SRC, 'cross-window-bus.js');
        pet.run(STORE_SRC, 'app-settings-store.js');
        pet.run(SUBTITLE_SHARED_SRC, 'subtitle-shared.js');
        chat.run(BUS_SRC, 'cross-window-bus.js');
        chat.run(STORE_SRC, 'app-settings-store.js');
        chat.run(SUBTITLE_SHARED_SRC, 'subtitle-shared.js');

        const pubsBefore = relay.publishCalls.length;
        pet.win.nekoSubtitleShared.updateSettings(
            { subtitleOpacity: 0, subtitlePanelLocked: true },
            { persist: false, source: 'danmaku-runtime' },
        );
        assert.equal(relay.publishCalls.length, pubsBefore, 'persist:false must NOT publish subtitle-settings over CrossWindowBus');
        assert.equal(chat.win.localStorage.getItem('subtitleOpacity'), null, 'peer localStorage must not be dirtied by persist:false');
        assert.equal(chat.win.localStorage.getItem('subtitlePanelLocked'), null);
        assert.equal(chat.win.nekoSubtitleShared.getSettings().subtitlePanelLocked, false);

        // Defense-in-depth: direct Bus payload with persist:false is ignored by receiver.
        pet.win.nekoCrossWindowBus.publish('settings-sync', {
            kind: 'subtitle-settings',
            persist: false,
            meta: {
                writerId: 'rogue-peer',
                writeId: Date.now() + 5000,
            },
            patch: { subtitleOpacity: 0, subtitlePanelLocked: true },
        }, { targetScope: 'others' });
        assert.equal(chat.win.localStorage.getItem('subtitleOpacity'), null, 'receiver must ignore persist:false Bus payload');
        assert.equal(chat.win.nekoSubtitleShared.getSettings().subtitlePanelLocked, false);
    }

    // (2) Same-partition fast writes (50 -> 60): delayed Bus #1 (50) must NOT roll back shared localStorage (60) or trigger setItem.
    // (3) Unnormalized incoming Bus values (subtitleOpacity: 150 -> 100, subtitleFontSize: '34' -> 34) matching storage trigger 0 redundant setItem writes.
    {
        const sharedStorage = new Map();
        const writtenKeys = [];
        const sharedLocalStorage = {
            getItem(k) { return sharedStorage.has(k) ? sharedStorage.get(k) : null; },
            setItem(k, v) { writtenKeys.push(String(k)); sharedStorage.set(k, String(v)); },
            removeItem(k) { sharedStorage.delete(k); },
        };
        const relay = createPcPr3HostRelay();
        const winAPeer = relay.registerPeer(503, 'pet');
        const winBPeer = relay.registerPeer(504, 'chat');
        const winA = createWindowSandbox({ pathname: '/', hostBus: winAPeer.hostBus });
        const winB = createWindowSandbox({ pathname: '/chat', hostBus: winBPeer.hostBus });
        winA.sandbox.navigator = { language: 'zh-CN' };
        winB.sandbox.navigator = { language: 'zh-CN' };
        winA.win.localStorage = sharedLocalStorage;
        winA.sandbox.localStorage = sharedLocalStorage;
        winB.win.localStorage = sharedLocalStorage;
        winB.sandbox.localStorage = sharedLocalStorage;

        winA.run(BUS_SRC, 'cross-window-bus.js');
        winA.run(SUBTITLE_SHARED_SRC, 'subtitle-shared.js');
        winB.run(BUS_SRC, 'cross-window-bus.js');
        winB.run(SUBTITLE_SHARED_SRC, 'subtitle-shared.js');

        // WinA writes 50 then immediately 60. Capture Bus #1 envelope to replay late against WinB.
        winA.win.nekoSubtitleShared.updateSettings({ subtitleOpacity: 50 });
        const firstBusCall = relay.publishCalls.at(-1);
        winA.win.nekoSubtitleShared.updateSettings({ subtitleOpacity: 60 });
        assert.equal(sharedStorage.get('subtitleOpacity'), '60');
        assert.equal(winB.win.nekoSubtitleShared.getSettings().subtitleOpacity, 60);

        // Replay delayed Bus #1 (opacity 50, older writeId) from WinA to WinB.
        const writesBeforeReplay = writtenKeys.length;
        winA.win.nekoCrossWindowBus.publish(firstBusCall.topic, firstBusCall.payload, { targetScope: 'others' });
        assert.equal(sharedStorage.get('subtitleOpacity'), '60', 'delayed Bus #1 (50) must NOT roll back shared localStorage (60)');
        assert.equal(winB.win.nekoSubtitleShared.getSettings().subtitleOpacity, 60, 'delayed Bus #1 must NOT roll back runtime state');
        assert.equal(writtenKeys.length, writesBeforeReplay, 'stale Bus #1 must emit 0 redundant localStorage.setItem calls');

        // Incoming Bus payload with unnormalized values matching normalized storage ('100', '34') and a newer writeId
        // must emit 0 value-key writes while advancing neko_subtitle_sync_meta_v1 monotonically (pc=4952635882).
        sharedStorage.set('subtitleOpacity', '100');
        sharedStorage.set('subtitleFontSize', '34');
        const writesBeforeNorm = writtenKeys.length;
        const normWriteId = Date.now() + 9000;
        winA.win.nekoCrossWindowBus.publish('settings-sync', {
            kind: 'subtitle-settings',
            meta: {
                writerId: 'peer-norm',
                writeId: normWriteId,
            },
            patch: { subtitleOpacity: 150, subtitleFontSize: '34' },
        }, { targetScope: 'others' });
        const normWrites = writtenKeys.slice(writesBeforeNorm);
        const normValueWrites = normWrites.filter((k) => !k.startsWith('neko_subtitle_sync_meta_v1:'));
        assert.deepEqual(normValueWrites, [], 'unnormalized incoming patch equal to normalized storage must not rewrite value keys');
        assert.deepEqual(
            normWrites,
            ['neko_subtitle_sync_meta_v1:subtitleOpacity', 'neko_subtitle_sync_meta_v1:subtitleFontSize'],
            'matching-value newer token must advance each per-key disk meta monotonically once',
        );
        const normOpacityMeta = JSON.parse(sharedStorage.get('neko_subtitle_sync_meta_v1:subtitleOpacity') || '{}');
        const normFontMeta = JSON.parse(sharedStorage.get('neko_subtitle_sync_meta_v1:subtitleFontSize') || '{}');
        assert.deepEqual(normOpacityMeta.token, { writeId: normWriteId, writerId: 'peer-norm' });
        assert.deepEqual(normFontMeta.token, { writeId: normWriteId, writerId: 'peer-norm' });
        assert.equal(winB.win.nekoSubtitleShared.getSettings().subtitleOpacity, 100);
        assert.equal(winB.win.nekoSubtitleShared.getSettings().subtitleFontSize, 34);
    }

    // (4) #731 #2b: after persist:false sets memory to true while localStorage stays null,
    // an incoming persistent Bus write with the SAME value true (changedKeys === []) must still persist to localStorage and sync meta.
    {
        const relay = createPcPr3HostRelay();
        const petPeer = relay.registerPeer(505, 'pet');
        const chatPeer = relay.registerPeer(506, 'full-chat');
        const pet = createWindowSandbox({ pathname: '/', hostBus: petPeer.hostBus, isElectronPet: true });
        const chat = createWindowSandbox({ pathname: '/chat_full', hostBus: chatPeer.hostBus });
        pet.sandbox.navigator = { language: 'zh-CN' };
        chat.sandbox.navigator = { language: 'zh-CN' };
        pet.run(BUS_SRC, 'cross-window-bus.js');
        pet.run(SUBTITLE_SHARED_SRC, 'subtitle-shared.js');
        chat.run(BUS_SRC, 'cross-window-bus.js');
        chat.run(SUBTITLE_SHARED_SRC, 'subtitle-shared.js');

        chat.win.nekoSubtitleShared.updateSettings(
            { subtitleDanmakuMode: true },
            { persist: false, source: 'danmaku-runtime' },
        );
        assert.equal(chat.win.nekoSubtitleShared.getSettings().subtitleDanmakuMode, true);
        assert.equal(chat.win.localStorage.getItem('subtitleDanmakuMode'), null, 'persist:false must leave localStorage untouched');

        pet.win.nekoSubtitleShared.updateSettings({ subtitleDanmakuMode: true });
        assert.equal(
            chat.win.localStorage.getItem('subtitleDanmakuMode'),
            'true',
            'incoming persistent subtitle-bus-sync matching memory value must still write localStorage when disk differs',
        );
        const chatMeta = JSON.parse(chat.win.localStorage.getItem('neko_subtitle_sync_meta_v1:subtitleDanmakuMode') || '{}');
        assert.ok(
            chatMeta.token && typeof chatMeta.token.writeId === 'number',
            'persisted same-value subtitle-bus-sync must also write per-key neko_subtitle_sync_meta_v1:subtitleDanmakuMode',
        );
    }
});

test('1B-B1c #706 #6: transition selectors skip hidden legacy fallback, read checkbox nested in [data-neko-setting] wrapper, and isolate avatar prefixes in document scope', () => {
    const TOUR_FLOW_SRC = fs.readFileSync(path.join(REPO_ROOT, 'static/tutorial/core/settings-tour-flow.js'), 'utf8');
    const DIRECTOR_CORE_SRC = fs.readFileSync(path.join(REPO_ROOT, 'static/tutorial/yui-guide/director/director-core.js'), 'utf8');
    const POPUP_CONFIG_SRC = fs.readFileSync(path.join(REPO_ROOT, 'static/avatar/avatar-ui-popup-config.js'), 'utf8');

    // (a) settings-tour-flow: outer non-checkbox [data-neko-setting] wrapper contains inner <input type="checkbox" checked>.
    {
        const tourBox = createWindowSandbox({ pathname: '/' });
        tourBox.run(TOUR_FLOW_SRC, 'settings-tour-flow.js');
        const flow = new tourBox.win.TutorialSettingsTourFlow.SettingsTourFlow({});
        const innerCheckbox = { tagName: 'INPUT', type: 'checkbox', checked: true };
        const outerWrapper = {
            tagName: 'DIV',
            querySelector(sel) {
                if (sel === 'input[type="checkbox"]') return innerCheckbox;
                if (sel === '[data-neko-setting]') return { tagName: 'SPAN', getAttribute: () => null };
                return null;
            },
        };
        assert.equal(flow.readToggleChecked(outerWrapper), true, 'readToggleChecked must inspect inner checkbox instead of stopping at non-checkbox [data-neko-setting] wrapper');
    }

    // (b) director-core: hidden legacy fallback ID must NOT outrank visible [data-neko-setting] control in document.
    {
        const hiddenLegacyEl = { id: 'live2d-mouse-tracking-toggle', visible: false };
        const visibleDeclEl = { id: 'decl-gaze-visible', visible: true };
        const dirBox = createWindowSandbox({ pathname: '/' });
        dirBox.win.document.querySelectorAll = (sel) => {
            if (sel === '[data-neko-setting="mouseTrackingEnabled"]') return [visibleDeclEl];
            return [];
        };
        dirBox.win.YuiGuideOverlay = class {};
        const directorFactory = new Function('window', 'document', 'namespace', `${DIRECTOR_CORE_SRC.replace(/^\(function\s*\(namespace\)\s*\{/, '').replace(/\}\)\([^)]*\);?\s*$/, '')}`);
        const ns = {
            YuiGuideVoiceQueue: class {},
            YuiGuideEmotionBridge: class {},
            CursorAnchorStore: class {},
        };
        directorFactory(dirBox.win, dirBox.win.document, ns);
        const proto = ns.YuiGuideDirector.prototype;
        const fakeDirector = Object.assign(Object.create(proto), {
            isElementVisible: (el) => Boolean(el && el.visible),
            resolveElement: (sel) => (sel === '#${p}-mouse-tracking-toggle' ? hiddenLegacyEl : null),
            getAvatarFloatingSidePanel: () => null,
        });
        assert.equal(
            proto.getDay4MouseTrackingTarget.call(fakeDirector),
            visibleDeclEl,
            'director-core must prefer visible [data-neko-setting] in document over hidden legacy fallback ID',
        );
    }

    // (c) avatar-ui-popup-config: document-scoped [data-neko-setting] sync for mmd must NOT hit live2d-prefixed control.
    {
        const live2dMergeCb = { id: 'live2d-merge-messages-toggle', checked: true, parentElement: null };
        const mmdMergeCb = { id: 'mmd-merge-messages-toggle', checked: true, parentElement: null };
        let includeMmdToggle = false;
        const cfgBox = createWindowSandbox({ pathname: '/' });
        cfgBox.win.NekoSettingsStore = {
            has: (k) => k === 'mergeMessagesEnabled',
            getDisplayState: () => ({ value: false }),
            get: () => false,
            subscribe: () => () => {},
        };
        cfgBox.win.document.querySelectorAll = (sel) => {
            if (sel === '[data-neko-setting="mergeMessagesEnabled"]') {
                return includeMmdToggle ? [live2dMergeCb, mmdMergeCb] : [live2dMergeCb];
            }
            return [];
        };
        cfgBox.win.document.querySelector = (sel) => {
            if (sel === '#mmd-merge-messages-toggle' && includeMmdToggle) return mmdMergeCb;
            if (sel === '#live2d-merge-messages-toggle') return live2dMergeCb;
            return null;
        };
        const fnStart = POPUP_CONFIG_SRC.indexOf('function createSettingsPopupShowSync(prefix)');
        const fnEnd = POPUP_CONFIG_SRC.indexOf('if (typeof Live2DManager', fnStart);
        assert.ok(fnStart >= 0 && fnEnd > fnStart);
        const factory = new Function('window', 'document', `${POPUP_CONFIG_SRC.slice(fnStart, fnEnd)}; return createSettingsPopupShowSync;`);
        const createSync = factory(cfgBox.win, cfgBox.win.document);
        const mmdSync = createSync('mmd');
        const dummyPopup = {
            querySelector: () => null,
            querySelectorAll: () => [],
            isConnected: true,
        };

        mmdSync(dummyPopup, 'settings');
        assert.equal(live2dMergeCb.checked, true, 'mmd document-scope sync must NOT mutate live2d-prefixed [data-neko-setting] control');

        includeMmdToggle = true;
        mmdSync(dummyPopup, 'settings');
        assert.equal(live2dMergeCb.checked, true, 'live2d control must stay untouched when mmd control exists');
        assert.equal(mmdMergeCb.checked, false, 'mmd document-scope sync must update mmd-prefixed [data-neko-setting] control');
    }
});

test('1B-B1c subtitle-shared rejects stale queued storage events after newer CrossWindowBus updates', () => {
    const BUS_SRC = foundationScript('cross-window-bus');
    const SUBTITLE_SHARED_SRC = fs.readFileSync(path.join(REPO_ROOT, 'static/subtitle/subtitle-shared.js'), 'utf8');

    // (1) Shared partition: WinA writes opacity 50 then 60; WinB receives Bus #2 (60),
    // then delayed storage event #1 ('50') arrives -> WinB must stay at 60 and emit 0 change events.
    {
        const relay = createPcPr3HostRelay();
        const winAPeer = relay.registerPeer(601, 'pet');
        const winBPeer = relay.registerPeer(602, 'chat');
        const sharedStorage = new Map();
        const sharedLocalStorage = {
            getItem: (k) => (sharedStorage.has(k) ? sharedStorage.get(k) : null),
            setItem: (k, v) => { sharedStorage.set(String(k), String(v)); },
            removeItem: (k) => { sharedStorage.delete(String(k)); },
        };
        const winA = createWindowSandbox({ pathname: '/', hostBus: winAPeer.hostBus });
        const winB = createWindowSandbox({ pathname: '/chat', hostBus: winBPeer.hostBus });
        winA.sandbox.navigator = { language: 'zh-CN' };
        winB.sandbox.navigator = { language: 'zh-CN' };
        winA.win.localStorage = sharedLocalStorage;
        winA.sandbox.localStorage = sharedLocalStorage;
        winB.win.localStorage = sharedLocalStorage;
        winB.sandbox.localStorage = sharedLocalStorage;

        winA.run(BUS_SRC, 'cross-window-bus.js');
        winA.run(SUBTITLE_SHARED_SRC, 'subtitle-shared.js');
        winB.run(BUS_SRC, 'cross-window-bus.js');
        winB.run(SUBTITLE_SHARED_SRC, 'subtitle-shared.js');

        winA.win.nekoSubtitleShared.updateSettings({ subtitleOpacity: 50 });
        winA.win.nekoSubtitleShared.updateSettings({ subtitleOpacity: 60 });
        assert.equal(sharedStorage.get('subtitleOpacity'), '60');
        assert.equal(winB.win.nekoSubtitleShared.getSettings().subtitleOpacity, 60);

        let changeEvents = 0;
        winB.win.addEventListener('neko-subtitle-settings-change', () => { changeEvents += 1; });

        // Delayed storage event carrying older '50' arrives on WinB.
        winB.win.dispatchEvent({
            type: 'storage',
            key: 'subtitleOpacity',
            newValue: '50',
            storageArea: sharedLocalStorage,
        });
        assert.equal(winB.win.nekoSubtitleShared.getSettings().subtitleOpacity, 60, 'stale storage event must NOT roll back newer Bus opacity');
        assert.equal(sharedStorage.get('subtitleOpacity'), '60');
        assert.equal(changeEvents, 0, 'stale storage event must emit 0 subtitle-settings-change events');
    }

    // (2) Isolated /chat_full sender delivers Bus (60) after shared WinA wrote 50 -> WinB persists 60,
    // then delayed storage event #1 ('50') from WinA arrives -> WinB must remain 60 (never stuck at 50).
    {
        const relay = createPcPr3HostRelay();
        const petPeer = relay.registerPeer(603, 'pet');
        const chatFullPeer = relay.registerPeer(604, 'full-chat');
        const petStorage = new Map();
        const petLocalStorage = {
            getItem: (k) => (petStorage.has(k) ? petStorage.get(k) : null),
            setItem: (k, v) => { petStorage.set(String(k), String(v)); },
            removeItem: (k) => { petStorage.delete(String(k)); },
        };
        const pet = createWindowSandbox({ pathname: '/', hostBus: petPeer.hostBus });
        const chatFull = createWindowSandbox({ pathname: '/chat_full', hostBus: chatFullPeer.hostBus });
        pet.sandbox.navigator = { language: 'zh-CN' };
        chatFull.sandbox.navigator = { language: 'zh-CN' };
        pet.win.localStorage = petLocalStorage;
        pet.sandbox.localStorage = petLocalStorage;

        pet.run(BUS_SRC, 'cross-window-bus.js');
        pet.run(SUBTITLE_SHARED_SRC, 'subtitle-shared.js');
        chatFull.run(BUS_SRC, 'cross-window-bus.js');
        chatFull.run(SUBTITLE_SHARED_SRC, 'subtitle-shared.js');

        // Simulate older peer write on shared partition leaving '50', then isolated /chat_full sends newer Bus (60).
        petStorage.set('subtitleOpacity', '50');
        chatFull.win.nekoSubtitleShared.updateSettings({ subtitleOpacity: 60 });
        assert.equal(pet.win.nekoSubtitleShared.getSettings().subtitleOpacity, 60);
        assert.equal(petStorage.get('subtitleOpacity'), '60');

        // Delayed storage event carrying older '50' arrives on pet.
        pet.win.dispatchEvent({
            type: 'storage',
            key: 'subtitleOpacity',
            newValue: '50',
            storageArea: petLocalStorage,
        });
        assert.equal(pet.win.nekoSubtitleShared.getSettings().subtitleOpacity, 60, 'delayed storage event must NOT overwrite isolated /chat_full Bus update');
        assert.equal(petStorage.get('subtitleOpacity'), '60');
    }

    // (3) Delayed storage event ('50') arrives BEFORE Bus #2 while disk ALREADY moved to '60' + newer disk token ->
    // syncSettingsFromStorage must adopt live disk value ('60'), never pairing stale '50' with the newer disk token.
    {
        const winB = createWindowSandbox({ pathname: '/chat' });
        winB.sandbox.navigator = { language: 'zh-CN' };
        const sharedStorage = new Map();
        const sharedLocalStorage = {
            getItem: (k) => (sharedStorage.has(k) ? sharedStorage.get(k) : null),
            setItem: (k, v) => { sharedStorage.set(String(k), String(v)); },
            removeItem: (k) => { sharedStorage.delete(String(k)); },
        };
        winB.win.localStorage = sharedLocalStorage;
        winB.sandbox.localStorage = sharedLocalStorage;
        winB.run(SUBTITLE_SHARED_SRC, 'subtitle-shared.js');

        // Peer wrote '50' then '60' with newer token T2; disk already has '60' + T2 when storage event #1 ('50') fires.
        sharedStorage.set('subtitleOpacity', '60');
        sharedStorage.set('neko_subtitle_sync_meta_v1', JSON.stringify({
            keyWrites: {
                subtitleOpacity: { writeId: Date.now() + 8000, writerId: 'remote-peer-w1' },
            },
        }));
        winB.win.dispatchEvent({
            type: 'storage',
            key: 'subtitleOpacity',
            newValue: '50',
            storageArea: sharedLocalStorage,
        });
        assert.equal(winB.win.nekoSubtitleShared.getSettings().subtitleOpacity, 60, 'stale storage event with newer disk state must read live disk value 60');
    }
});

test('1B-B1c pc=4952635882, pc=4952635861 & CR Architecture #1: matching-value meta reload guard, per-key storage failure isolation, and rejected guide append never enters replay buffer', async () => {
    const SUBTITLE_SHARED_SRC = fs.readFileSync(path.join(REPO_ROOT, 'static/subtitle/subtitle-shared.js'), 'utf8');

    // (1) pc=4952635882: disk holds 50 at v1 -> Bus delivers 50 at v3 (matching value, newer token) ->
    // disk meta advances to v3 without rewriting value key; after reload, delayed intermediate 60 at v2 is rejected!
    {
        const storage = new Map([
            ['subtitleOpacity', '50'],
            ['neko_subtitle_sync_meta_v1', JSON.stringify({
                keyWrites: { subtitleOpacity: { writeId: 1000, writerId: 'peer-a' } },
            })],
        ]);
        const writtenKeys = [];
        const localStorageObj = {
            getItem: (k) => (storage.has(k) ? storage.get(k) : null),
            setItem: (k, v) => { writtenKeys.push(String(k)); storage.set(String(k), String(v)); },
            removeItem: (k) => { storage.delete(String(k)); },
        };
        const relay = createPcPr3HostRelay();
        const senderPeer = relay.registerPeer(701, 'pet');
        const recvPeer = relay.registerPeer(702, 'full-chat');
        const sender = createWindowSandbox({ pathname: '/', hostBus: senderPeer.hostBus });
        const recv1 = createWindowSandbox({ pathname: '/chat_full', hostBus: recvPeer.hostBus });
        sender.sandbox.navigator = { language: 'zh-CN' };
        recv1.sandbox.navigator = { language: 'zh-CN' };
        recv1.win.localStorage = localStorageObj;
        recv1.sandbox.localStorage = localStorageObj;
        sender.run(BUS_SRC, 'cross-window-bus.js');
        recv1.run(BUS_SRC, 'cross-window-bus.js');
        recv1.run(SUBTITLE_SHARED_SRC, 'subtitle-shared.js');

        const writesBefore = writtenKeys.length;
        sender.win.nekoCrossWindowBus.publish('settings-sync', {
            kind: 'subtitle-settings',
            persist: true,
            meta: { writeId: 3000, writerId: 'peer-a' },
            patch: { subtitleOpacity: 50 },
        }, { targetScope: 'others' });
        assert.deepEqual(
            writtenKeys.slice(writesBefore),
            ['neko_subtitle_sync_meta_v1:subtitleOpacity'],
            '50/v3 matching disk 50/v1 must write ONLY per-key meta key, zero value-key writes',
        );

        // Simulate reload of recv window on the same localStorage partition -> delayed 60/v2 must be rejected!
        const recvReloadedPeer = relay.registerPeer(703, 'full-chat');
        const recvReloaded = createWindowSandbox({ pathname: '/chat_full', hostBus: recvReloadedPeer.hostBus });
        recvReloaded.sandbox.navigator = { language: 'zh-CN' };
        recvReloaded.win.localStorage = localStorageObj;
        recvReloaded.sandbox.localStorage = localStorageObj;
        recvReloaded.run(BUS_SRC, 'cross-window-bus.js');
        recvReloaded.run(SUBTITLE_SHARED_SRC, 'subtitle-shared.js');
        assert.equal(recvReloaded.win.nekoSubtitleShared.getSettings().subtitleOpacity, 50);

        sender.win.nekoCrossWindowBus.publish('settings-sync', {
            kind: 'subtitle-settings',
            persist: true,
            meta: { writeId: 2000, writerId: 'peer-a' },
            patch: { subtitleOpacity: 60 },
        }, { targetScope: 'others' });
        assert.equal(recvReloaded.win.nekoSubtitleShared.getSettings().subtitleOpacity, 50, 'reloaded window must reject delayed 60/v2 using persisted v3 meta');
        assert.equal(storage.get('subtitleOpacity'), '50');
    }

    // (2) pc=4952635861: per-key storage failure isolation across subtitle-bus-sync, app-settings-sync, app-settings-save, and local updateSettings.
    // When setItem throws on subtitleOpacity while subtitleFontSize succeeds, disk meta commits ONLY subtitleFontSize (never subtitleOpacity).
    for (const mode of ['subtitle-bus-sync', 'app-settings-sync', 'app-settings-save', 'local']) {
        const storage = new Map([
            ['subtitleOpacity', '25'],
            ['subtitleFontSize', '26'],
            ['neko_subtitle_sync_meta_v1', JSON.stringify({
                keyWrites: {
                    subtitleOpacity: { writeId: 100, writerId: 'init' },
                    subtitleFontSize: { writeId: 100, writerId: 'init' },
                },
            })],
        ]);
        const flakyStorage = {
            getItem: (k) => (storage.has(k) ? storage.get(k) : null),
            setItem: (k, v) => {
                if (k === 'subtitleOpacity') {
                    throw new Error('QuotaExceededError');
                }
                storage.set(String(k), String(v));
            },
            removeItem: (k) => { storage.delete(String(k)); },
        };
        const box = createWindowSandbox({ pathname: '/chat_full' });
        box.sandbox.navigator = { language: 'zh-CN' };
        box.win.localStorage = flakyStorage;
        box.sandbox.localStorage = flakyStorage;
        box.run(SUBTITLE_SHARED_SRC, 'subtitle-shared.js');

        if (mode === 'subtitle-bus-sync') {
            box.win.nekoSubtitleShared.updateSettings(
                { subtitleOpacity: 80, subtitleFontSize: 34 },
                {
                    source: 'subtitle-bus-sync',
                    persist: true,
                    persistKeys: ['subtitleOpacity', 'subtitleFontSize'],
                    syncWriteToken: { writeId: 500, writerId: 'peer-bus' },
                },
            );
        } else if (mode === 'app-settings-sync') {
            box.win.nekoSubtitleShared.updateSettings(
                { subtitleOpacity: 80, subtitleFontSize: 34 },
                {
                    source: 'app-settings-sync',
                    persist: true,
                    syncWriteTokens: {
                        subtitleOpacity: { writeId: 500, writerId: 'peer-app' },
                        subtitleFontSize: { writeId: 500, writerId: 'peer-app' },
                    },
                },
            );
        } else if (mode === 'app-settings-save') {
            box.win.nekoSubtitleShared.updateSettings(
                { subtitleOpacity: 80, subtitleFontSize: 34 },
                {
                    source: 'app-settings-save',
                    persist: true,
                    syncWriteToken: { writeId: 500, writerId: 'peer-save' },
                },
            );
        } else {
            box.win.nekoSubtitleShared.updateSettings({ subtitleOpacity: 80, subtitleFontSize: 34 });
        }

        assert.equal(storage.get('subtitleOpacity'), '25', `${mode}: failed subtitleOpacity write must leave old disk value`);
        assert.equal(storage.get('subtitleFontSize'), '34', `${mode}: sibling subtitleFontSize write must still succeed`);
        assert.equal(
            storage.has('neko_subtitle_sync_meta_v1:subtitleOpacity'),
            false,
            `${mode}: failed subtitleOpacity write must NOT commit per-key disk meta past legacy 100`,
        );
        const fontMetaAfter = JSON.parse(storage.get('neko_subtitle_sync_meta_v1:subtitleFontSize') || '{}');
        assert.ok(
            fontMetaAfter.token && fontMetaAfter.token.writeId > 100,
            `${mode}: succeeded subtitleFontSize write must advance per-key disk meta`,
        );
    }

    // (3) CR Architecture Finding #1: when bus.publish rejects a streaming first frame ({ ok: false }),
    // Pet must NOT record it in _pendingYuiGuideChatReplay so late /chat ready replays 0 orphaned frames;
    // while yui_guide_clear_chat_messages still clears previously accepted frames even if transport returns false.
    {
        const relay = createPcPr3HostRelay();
        const petPeer = relay.registerPeer(710, 'pet');
        const chatPeer = relay.registerPeer(711, 'compact-chat');
        const pet = createWindowSandbox({ pathname: '/', hostBus: petPeer.hostBus, isElectronPet: true });
        const chat = createWindowSandbox({ pathname: '/chat', hostBus: chatPeer.hostBus });
        for (const peer of [pet, chat]) {
            peer.run(BUS_SRC, 'cross-window-bus.js');
            peer.rt = mountInterpageCore(peer, { runRelay: false });
        }
        mountInterpageRelay(pet, pet.rt);

        const flushAsync = async () => {
            for (let i = 0; i < 3; i += 1) {
                await new Promise((r) => setImmediate(r));
                await new Promise((r) => setTimeout(r, 15));
            }
        };
        const readyTsBase = Date.now() + 1000;

        // Force Pet's bus.publish to reject the first append frame with { ok: false }.
        const origPublish = pet.win.nekoCrossWindowBus.publish;
        let rejectNext = true;
        pet.win.nekoCrossWindowBus.publish = function (...args) {
            if (rejectNext) {
                rejectNext = false;
                return { ok: false, reason: 'payload-too-large' };
            }
            return origPublish.apply(this, args);
        };

        const appendRejected = pet.rt.nekoBroadcastChannel.postMessage({
            action: 'yui_guide_append_chat_message',
            message: { id: 'orphan-frame-1', role: 'assistant', text: 'oversized-first-frame', status: 'streaming' },
        });
        assert.equal(appendRejected && appendRejected.ok, false, 'rejected publish must return { ok: false }');

        // Also test postYuiGuideMessageToChat direct path when transport rejects.
        rejectNext = true;
        const postRejected = pet.rt.postYuiGuideMessageToChat('yui_guide_append_chat_message', {
            message: { id: 'orphan-frame-2', role: 'assistant', text: 'oversized-direct', status: 'streaming' },
        });
        assert.equal(postRejected, false, 'postYuiGuideMessageToChat must return false when transport rejects');

        // Now late /chat mounts and sends yui_guide_chat_ready -> wait for async hostBus delivery & assert 0 orphaned frames!
        const chatAppends = [];
        chat.win.reactChatWindowHost = {
            appendMessage(msg) { chatAppends.push(msg); return msg; },
            updateMessage() { return true; },
            openWindow() {},
        };
        mountInterpageRelay(chat, chat.rt);
        chat.rt.postYuiGuideMessageToPet('yui_guide_chat_ready', { timestamp: readyTsBase + 10 });
        await flushAsync();
        assert.equal(chatAppends.length, 0, 'rejected append frames must NOT be replayed to late-joining /chat');

        // Positive control: accept one valid frame and verify a fresh late /chat DOES receive it on yui_guide_chat_ready.
        const accepted = pet.rt.postYuiGuideMessageToChat('yui_guide_append_chat_message', {
            message: { id: 'valid-frame-1', role: 'assistant', text: 'hello', status: 'done' },
        });
        assert.equal(accepted, true);
        await flushAsync();

        const chatPositiveAppends = [];
        const chatPosPeer = relay.registerPeer(712, 'full-chat');
        const chatPos = createWindowSandbox({ pathname: '/chat', hostBus: chatPosPeer.hostBus });
        chatPos.run(BUS_SRC, 'cross-window-bus.js');
        chatPos.rt = mountInterpageCore(chatPos, { runRelay: false });
        chatPos.win.reactChatWindowHost = {
            appendMessage(msg) { chatPositiveAppends.push(msg); return msg; },
            updateMessage() { return true; },
            openWindow() {},
        };
        mountInterpageRelay(chatPos, chatPos.rt);
        chatPos.rt.postYuiGuideMessageToPet('yui_guide_chat_ready', { timestamp: readyTsBase + 20 });
        await flushAsync();
        assert.equal(chatPositiveAppends.length, 1, 'accepted frame must replay to late /chat');
        assert.equal(chatPositiveAppends[0].id, 'valid-frame-1');

        // Clear buffer EVEN when transport rejects clear -> next late /chat must receive 0 frames!
        rejectNext = true;
        pet.rt.nekoBroadcastChannel.postMessage({
            action: 'yui_guide_clear_chat_messages',
        });
        const chatAppendsAfterClear = [];
        const chat2Peer = relay.registerPeer(713, 'full-chat');
        const chat2 = createWindowSandbox({ pathname: '/chat', hostBus: chat2Peer.hostBus });
        chat2.run(BUS_SRC, 'cross-window-bus.js');
        chat2.rt = mountInterpageCore(chat2, { runRelay: false });
        chat2.win.reactChatWindowHost = {
            appendMessage(msg) { chatAppendsAfterClear.push(msg); return msg; },
            updateMessage() { return true; },
            openWindow() {},
        };
        mountInterpageRelay(chat2, chat2.rt);
        chat2.rt.postYuiGuideMessageToPet('yui_guide_chat_ready', { timestamp: readyTsBase + 30 });
        await flushAsync();
        assert.equal(chatAppendsAfterClear.length, 0, 'yui_guide_clear_chat_messages must clear replay buffer even when transport rejects');
    }
});

test('1B-B1c Round 7 regressions (#828 P1-1 & #829 P1-3/P1-4): subtitle two-step storage meta sync, mixed app-settings-save unchanged meta commit, and tokenless bus rejection', () => {
    const subtitleSrc = fs.readFileSync(path.join(REPO_ROOT, 'static/subtitle/subtitle-shared.js'), 'utf8');

    // (1) #828 P1-1: Two-step localStorage write (value key fires BEFORE neko_subtitle_sync_meta_v1 commits)
    // must converge standalone /subtitle window (no cross-window-bus.js) in BOTH Scenario A (shared boot meta)
    // and Scenario B (subtitle wrote 50, then index wrote 80), while normal async order emits only 1 event.
    {
        const sharedStorage = new Map();
        const peers = [];
        const createSharedStoragePeer = (pathname) => {
            const listeners = new Map();
            const peer = { win: null, events: [] };
            const storageApi = {
                getItem(k) { return sharedStorage.has(k) ? sharedStorage.get(k) : null; },
                setItem(k, v) {
                    const oldVal = sharedStorage.has(k) ? sharedStorage.get(k) : null;
                    const nextVal = String(v);
                    sharedStorage.set(k, nextVal);
                    // Synchronous cross-window storage dispatch simulates value-key event firing BEFORE meta commits.
                    for (const other of peers) {
                        if (other === peer) continue;
                        other.win.dispatchEvent({
                            type: 'storage',
                            key: k,
                            oldValue: oldVal,
                            newValue: nextVal,
                            storageArea: other.win.localStorage,
                        });
                    }
                },
                removeItem(k) {
                    const oldVal = sharedStorage.has(k) ? sharedStorage.get(k) : null;
                    sharedStorage.delete(k);
                    for (const other of peers) {
                        if (other === peer) continue;
                        other.win.dispatchEvent({
                            type: 'storage',
                            key: k,
                            oldValue: oldVal,
                            newValue: null,
                            storageArea: other.win.localStorage,
                        });
                    }
                },
            };
            const win = {
                location: { pathname, origin: 'http://127.0.0.1:48911' },
                localStorage: storageApi,
                CustomEvent: createCustomEventClass(),
                addEventListener(t, fn) { if (!listeners.has(t)) listeners.set(t, []); listeners.get(t).push(fn); },
                removeEventListener(t, fn) {
                    const list = listeners.get(t);
                    if (!list) return;
                    const idx = list.indexOf(fn);
                    if (idx !== -1) list.splice(idx, 1);
                },
                dispatchEvent(ev) {
                    for (const fn of [...(listeners.get(ev.type) || [])]) fn(ev);
                    return true;
                },
                console: { log() {}, warn() {}, error() {} },
                document: { documentElement: { lang: 'zh-CN' } },
                navigator: { language: 'zh-CN' },
            };
            peer.win = win;
            const ctx = {
                window: win,
                localStorage: storageApi,
                document: win.document,
                navigator: win.navigator,
                CustomEvent: win.CustomEvent,
                console: win.console,
                Date,
                Math,
            };
            vm.createContext(ctx);
            vm.runInContext(subtitleSrc, ctx, { filename: 'subtitle-shared.js' });
            win.addEventListener('neko-subtitle-settings-change', (ev) => peer.events.push(ev.detail));
            peers.push(peer);
            return peer;
        };

        // Scenario A: both index and /subtitle boot with opacity=50 + initial meta, then index writes 80.
        sharedStorage.set('subtitleOpacity', '50');
        sharedStorage.set('neko_subtitle_sync_meta_v1', JSON.stringify({
            keyWrites: { subtitleOpacity: { writeId: 100, writerId: 'seed-writer' } },
        }));
        const indexWin = createSharedStoragePeer('/');
        const subtitleWin = createSharedStoragePeer('/subtitle');
        assert.equal(indexWin.win.nekoSubtitleShared.getSettings().subtitleOpacity, 50);
        assert.equal(subtitleWin.win.nekoSubtitleShared.getSettings().subtitleOpacity, 50);

        indexWin.win.nekoSubtitleShared.updateSettings({ subtitleOpacity: 80 });
        assert.equal(subtitleWin.win.nekoSubtitleShared.getSettings().subtitleOpacity, 80, 'Scenario A: /subtitle must sync opacity=80 via meta storage event');
        assert.equal(subtitleWin.events.length, 1, 'Scenario A: exactly 1 change event on /subtitle');
        assert.ok(subtitleWin.events[0].keyWriteTokens && subtitleWin.events[0].keyWriteTokens.subtitleOpacity, 'Scenario A: meta storage sync must forward keyWriteTokens');

        // Scenario B: /subtitle writes 50 (now disk meta has /subtitle's own writerId), then index writes 80.
        subtitleWin.events.length = 0;
        subtitleWin.win.nekoSubtitleShared.updateSettings({ subtitleOpacity: 50 });
        assert.equal(indexWin.win.nekoSubtitleShared.getSettings().subtitleOpacity, 50);
        subtitleWin.events.length = 0;

        indexWin.win.nekoSubtitleShared.updateSettings({ subtitleOpacity: 80 });
        assert.equal(subtitleWin.win.nekoSubtitleShared.getSettings().subtitleOpacity, 80, 'Scenario B: /subtitle must sync opacity=80 even after its own prior write');
        assert.equal(subtitleWin.events.length, 1, 'Scenario B: exactly 1 change event on /subtitle');

        // Normal async order (meta already committed before value-key event, followed by meta event): 0 duplicate events!
        subtitleWin.events.length = 0;
        const metaNow = JSON.parse(sharedStorage.get('neko_subtitle_sync_meta_v1:subtitleOpacity'));
        const nextWriteId = metaNow.token.writeId + 50;
        sharedStorage.set('subtitleOpacity', '65');
        sharedStorage.set('neko_subtitle_sync_meta_v1:subtitleOpacity', JSON.stringify({
            token: { writeId: nextWriteId, writerId: 'async-peer' },
            value: '65',
        }));
        subtitleWin.win.dispatchEvent({
            type: 'storage',
            key: 'subtitleOpacity',
            newValue: '65',
            storageArea: subtitleWin.win.localStorage,
        });
        subtitleWin.win.dispatchEvent({
            type: 'storage',
            key: 'neko_subtitle_sync_meta_v1:subtitleOpacity',
            newValue: sharedStorage.get('neko_subtitle_sync_meta_v1:subtitleOpacity'),
            storageArea: subtitleWin.win.localStorage,
        });
        assert.equal(subtitleWin.win.nekoSubtitleShared.getSettings().subtitleOpacity, 65);
        assert.equal(subtitleWin.events.length, 1, 'normal async order (value then meta) must emit only 1 change event (0 duplicates)');
    }

    // (2) #829 P1-3: Mixed source='app-settings-save' (changed userLanguage + unchanged subtitleEnabled)
    // must commit disk meta for BOTH changed and matching unchanged keys, while still skipping quota-failed changed keys.
    {
        const storage = new Map([
            ['subtitleEnabled', 'true'],
            ['userLanguage', 'en'],
            ['neko_subtitle_sync_meta_v1', JSON.stringify({
                keyWrites: {
                    subtitleEnabled: { writeId: 100, writerId: 'app-A' },
                    userLanguage: { writeId: 100, writerId: 'app-A' },
                },
            })],
        ]);
        let failKey = null;
        const loadPeer = () => {
            const storageApi = {
                getItem(k) { return storage.has(k) ? storage.get(k) : null; },
                setItem(k, v) {
                    if (failKey && k === failKey) throw new Error('QuotaExceededError');
                    storage.set(k, String(v));
                },
                removeItem(k) { storage.delete(k); },
            };
            const relay = createPcPr3HostRelay();
            const p = relay.registerPeer(750, 'full-chat');
            const win = {
                location: { pathname: '/chat_full', origin: 'http://127.0.0.1:48911' },
                nekoDesktopHost: { bus: p.hostBus },
                localStorage: storageApi,
                CustomEvent: createCustomEventClass(),
                addEventListener() {},
                removeEventListener() {},
                dispatchEvent() { return true; },
                console: { log() {}, warn() {}, error() {} },
                document: { documentElement: { lang: 'zh-CN' } },
                navigator: { language: 'zh-CN' },
            };
            const ctx = {
                window: win,
                localStorage: storageApi,
                document: win.document,
                navigator: win.navigator,
                CustomEvent: win.CustomEvent,
                console: win.console,
                Date,
                Math,
            };
            vm.createContext(ctx);
            vm.runInContext(BUS_SRC, ctx, { filename: 'cross-window-bus.js' });
            vm.runInContext(subtitleSrc, ctx, { filename: 'subtitle-shared.js' });
            return { win, p, relay };
        };

        const peer1 = loadPeer();
        assert.equal(peer1.win.nekoSubtitleShared.getSettings().subtitleEnabled, true);
        assert.equal(peer1.win.nekoSubtitleShared.getSettings().userLanguage, 'en');

        // Mixed save: subtitleEnabled unchanged (true), userLanguage changed ('en' -> 'ja'), both @ writeId 300.
        peer1.win.nekoSubtitleShared.updateSettings(
            { subtitleEnabled: true, userLanguage: 'ja' },
            {
                source: 'app-settings-save',
                persist: true,
                syncWriteTokens: {
                    subtitleEnabled: { writeId: 300, writerId: 'app-A' },
                    userLanguage: { writeId: 300, writerId: 'app-A' },
                },
            },
        );
        const userLangMetaAfterMixed = JSON.parse(storage.get('neko_subtitle_sync_meta_v1:userLanguage'));
        const subEnabledMetaAfterMixed = JSON.parse(storage.get('neko_subtitle_sync_meta_v1:subtitleEnabled'));
        assert.equal(userLangMetaAfterMixed.token.writeId, 300);
        assert.equal(subEnabledMetaAfterMixed.token.writeId, 300, 'mixed app-settings-save must also advance per-key disk meta for unchanged matching key subtitleEnabled');

        // Reloaded window must reject delayed intermediate subtitleEnabled=false @ writeId 200.
        // Include unversioned subtitleOpacity=77 as positive control proving handleCrossWindowSubtitleSync actually ran!
        const reloaded = loadPeer();
        assert.equal(reloaded.win.nekoSubtitleShared.getSettings().subtitleEnabled, true);
        const sender = reloaded.relay.registerPeer(751, 'pet');
        sender.hostBus.publish('settings-sync', {
            kind: 'subtitle-settings',
            persist: true,
            patch: { subtitleEnabled: false, subtitleOpacity: 77 },
            meta: { writeId: 200, writerId: 'sub-delayed' },
        }, { targetScope: 'others' });
        assert.equal(reloaded.win.nekoSubtitleShared.getSettings().subtitleOpacity, 77, 'positive control: unversioned key in same Bus message must apply');
        assert.equal(reloaded.win.nekoSubtitleShared.getSettings().subtitleEnabled, true, 'reloaded window must reject delayed writeId=200 after mixed app-settings-save @ 300');
        assert.equal(storage.get('subtitleEnabled'), 'true');

        // Quota-failed changed key must STILL NOT advance disk meta, while unchanged matching sibling DOES advance!
        failKey = 'userLanguage';
        reloaded.win.nekoSubtitleShared.updateSettings(
            { subtitleEnabled: true, userLanguage: 'ko' },
            {
                source: 'app-settings-save',
                persist: true,
                syncWriteTokens: {
                    subtitleEnabled: { writeId: 400, writerId: 'app-A' },
                    userLanguage: { writeId: 400, writerId: 'app-A' },
                },
            },
        );
        failKey = null;
        const userLangMetaAfterQuota = JSON.parse(storage.get('neko_subtitle_sync_meta_v1:userLanguage'));
        const subEnabledMetaAfterQuota = JSON.parse(storage.get('neko_subtitle_sync_meta_v1:subtitleEnabled'));
        assert.equal(userLangMetaAfterQuota.token.writeId, 300, 'quota-failed changed key must NOT advance per-key disk meta past 300');
        assert.equal(subEnabledMetaAfterQuota.token.writeId, 400, 'unchanged matching sibling must still advance per-key disk meta to 400');
    }

    // (3) #829 P1-4 (subtitle-shared side): tokenless subtitle-bus-sync must be rejected once memToken or diskToken exists,
    // and buildEventKeyWriteTokens must NEVER forge an older knownSubtitleKeyWrites token onto a tokenless event.
    {
        const relay = createPcPr3HostRelay();
        const recvPeer = relay.registerPeer(760, 'full-chat');
        const senderPeer = relay.registerPeer(761, 'pet');
        const recv = createWindowSandbox({ pathname: '/chat_full', hostBus: recvPeer.hostBus });
        recv.win.navigator = { language: 'zh-CN' };
        recv.sandbox.navigator = recv.win.navigator;
        recv.run(BUS_SRC, 'cross-window-bus.js');
        recv.run(subtitleSrc, 'subtitle-shared.js');

        recv.win.nekoSubtitleShared.updateSettings(
            { userLanguage: 'ja' },
            { source: 'app-settings-save', persist: true, syncWriteToken: { writeId: 500, writerId: 'app-A' } },
        );
        assert.equal(recv.win.nekoSubtitleShared.getSettings().userLanguage, 'ja');

        const emittedEvents = [];
        recv.win.addEventListener('neko-subtitle-settings-change', (ev) => emittedEvents.push(ev.detail));

        // Send tokenless (no meta) subtitle-bus-sync trying to revert versioned userLanguage to 'en',
        // alongside an unversioned subtitleOpacity change as positive control proving the Bus handler ran!
        senderPeer.hostBus.publish('settings-sync', {
            kind: 'subtitle-settings',
            persist: true,
            patch: { userLanguage: 'en', subtitleOpacity: 60 },
        }, { targetScope: 'others' });

        assert.equal(recv.win.nekoSubtitleShared.getSettings().userLanguage, 'ja', 'tokenless subtitle-bus-sync must NOT overwrite versioned userLanguage');
        assert.equal(recv.localStorageStore.get('userLanguage'), 'ja', 'tokenless subtitle-bus-sync must NOT overwrite disk userLanguage');
        assert.equal(recv.win.nekoSubtitleShared.getSettings().subtitleOpacity, 60, 'positive control: unversioned key in same tokenless Bus sync must apply');
        assert.equal(emittedEvents.length, 1, 'only the unversioned key should emit a change event');
        assert.deepEqual(Array.from(emittedEvents[0].changedKeys), ['subtitleOpacity'], 'rejected versioned key must not appear in changedKeys');

        // Also verify direct tokenless updateSettings(source='subtitle-bus-sync') does NOT forge writeId:500 in detail.keyWriteTokens!
        emittedEvents.length = 0;
        recv.win.nekoSubtitleShared.updateSettings(
            { userLanguage: 'ko' },
            { persist: false, source: 'subtitle-bus-sync' },
        );
        assert.equal(emittedEvents.length, 1);
        assert.equal(emittedEvents[0].keyWriteTokens, undefined, 'tokenless subtitle-bus-sync event must NOT forge prior knownSubtitleKeyWrites token');
    }
});

test('1B-B1c Round 10 (#4950 CodeRabbit R2 #7/#8/Arch #2/Arch #3): partial-persist Bus filtering, bounded value-checked meta retry, torn same-partition disk healing, and adopted-stream update replay preservation', async () => {
    const subtitleSrc = fs.readFileSync(path.join(__dirname, '../../static/subtitle/subtitle-shared.js'), 'utf8');

    // (1) CR R2 #7 (4954019531): sender partial localStorage failure publishes ONLY succeededLocalKeys over Bus with persist:true.
    {
        const relay = createPcPr3HostRelay();
        const senderPeer = relay.registerPeer(801, 'pet');
        const recvPeer = relay.registerPeer(802, 'full-chat');
        const storage = new Map([
            ['subtitleOpacity', '25'],
            ['subtitleFontSize', '26'],
            ['neko_subtitle_sync_meta_v1', JSON.stringify({
                keyWrites: {
                    subtitleOpacity: { writeId: 100, writerId: 'init' },
                    subtitleFontSize: { writeId: 100, writerId: 'init' },
                },
            })],
        ]);
        let failAll = false;
        const flakyStorage = {
            getItem: (k) => (storage.has(k) ? storage.get(k) : null),
            setItem: (k, v) => {
                if (failAll || k === 'subtitleOpacity') {
                    throw new Error('QuotaExceededError');
                }
                storage.set(String(k), String(v));
            },
            removeItem: (k) => { storage.delete(String(k)); },
        };
        const sender = createWindowSandbox({ pathname: '/', hostBus: senderPeer.hostBus });
        const recv = createWindowSandbox({ pathname: '/chat_full', hostBus: recvPeer.hostBus });
        sender.win.navigator = { language: 'zh-CN' };
        sender.sandbox.navigator = sender.win.navigator;
        sender.win.localStorage = flakyStorage;
        sender.sandbox.localStorage = flakyStorage;
        recv.win.navigator = { language: 'zh-CN' };
        recv.sandbox.navigator = recv.win.navigator;
        sender.run(BUS_SRC, 'cross-window-bus.js');
        sender.run(subtitleSrc, 'subtitle-shared.js');
        recv.run(BUS_SRC, 'cross-window-bus.js');
        recv.run(subtitleSrc, 'subtitle-shared.js');

        const pubsBefore = relay.publishCalls.length;
        sender.win.nekoSubtitleShared.updateSettings({ subtitleOpacity: 80, subtitleFontSize: 34 });
        assert.equal(relay.publishCalls.length, pubsBefore + 1, 'succeeded key must still publish over Bus');
        const publishedPatch = relay.publishCalls[relay.publishCalls.length - 1].payload.patch;
        assert.equal(Object.prototype.hasOwnProperty.call(publishedPatch, 'subtitleOpacity'), false, 'failed-persist subtitleOpacity must NOT be broadcast with persist:true');
        assert.equal(publishedPatch.subtitleFontSize, 34, 'succeeded subtitleFontSize must be broadcast');
        assert.equal(recv.win.nekoSubtitleShared.getSettings().subtitleOpacity, 25, 'peer must not receive failed-persist subtitleOpacity');
        assert.equal(recv.win.nekoSubtitleShared.getSettings().subtitleFontSize, 34, 'peer must adopt succeeded subtitleFontSize');

        // When ALL keys fail localStorage.setItem, Bus must emit 0 messages!
        failAll = true;
        const pubsBeforeAllFail = relay.publishCalls.length;
        sender.win.nekoSubtitleShared.updateSettings({ subtitleOpacity: 90, subtitleFontSize: 44 });
        assert.equal(relay.publishCalls.length, pubsBeforeAllFail, 'when every key fails localStorage.setItem, Bus must publish 0 messages');
    }

    // (2) CR R2 #8 (4954019542): meta write failure logs warning + schedules bounded value-checked retry;
    // retry commits when value still matches, skips if superseded by newer value, and stops cleanly on exhaustion.
    {
        // (2a) Recovery on retry + (2b) value-change guard skips stale meta retry.
        const storage = new Map([
            ['subtitleOpacity', '25'],
            ['subtitleFontSize', '26'],
            ['neko_subtitle_sync_meta_v1', JSON.stringify({
                keyWrites: {
                    subtitleOpacity: { writeId: 100, writerId: 'init' },
                    subtitleFontSize: { writeId: 100, writerId: 'init' },
                },
            })],
        ]);
        let failMeta = true;
        const flakyStorage = {
            getItem: (k) => (storage.has(k) ? storage.get(k) : null),
            setItem: (k, v) => {
                if (failMeta && k.startsWith('neko_subtitle_sync_meta_v1:')) {
                    throw new Error('QuotaExceededError');
                }
                storage.set(String(k), String(v));
            },
            removeItem: (k) => { storage.delete(String(k)); },
        };
        const timers = new Map();
        let nextTimerId = 1;
        const warns = [];
        const box = createWindowSandbox({ pathname: '/chat_full' });
        box.win.navigator = { language: 'zh-CN' };
        box.sandbox.navigator = box.win.navigator;
        box.win.localStorage = flakyStorage;
        box.sandbox.localStorage = flakyStorage;
        box.sandbox.console = { log() {}, warn: (...a) => warns.push(a), error() {} };
        box.sandbox.setTimeout = (fn, ms) => { const id = nextTimerId++; timers.set(id, { fn, ms }); return id; };
        box.sandbox.clearTimeout = (id) => { timers.delete(id); };
        box.run(subtitleSrc, 'subtitle-shared.js');

        // Meta setItem fails on initial write of subtitleOpacity=70 & subtitleFontSize=34.
        box.win.nekoSubtitleShared.updateSettings({ subtitleOpacity: 70, subtitleFontSize: 34 });
        assert.equal(storage.get('subtitleOpacity'), '70');
        assert.equal(storage.get('subtitleFontSize'), '34');
        assert.equal(storage.has('neko_subtitle_sync_meta_v1:subtitleOpacity'), false, 'initial per-key meta write failed');
        assert.equal(storage.has('neko_subtitle_sync_meta_v1:subtitleFontSize'), false, 'initial per-key meta write failed');
        assert.ok(warns.length >= 1, 'meta write failure must log warning');
        assert.equal(timers.size, 1, 'meta write failure must arm bounded retry timer');
        assert.equal(Array.from(timers.values())[0].ms, 100);

        // Before retry runs, subtitleFontSize is changed in memory (persist:false) so pending meta for 34 MUST NOT commit!
        // Meanwhile subtitleOpacity still matches 70 (both runtime & disk), so its meta MUST commit on retry!
        box.win.nekoSubtitleShared.updateSettings({ subtitleFontSize: 44 }, { persist: false });
        failMeta = false;
        const [[tId, tObj]] = Array.from(timers.entries());
        timers.delete(tId);
        tObj.fn();

        const recoveredOpacityMeta = JSON.parse(storage.get('neko_subtitle_sync_meta_v1:subtitleOpacity') || '{}');
        assert.ok(recoveredOpacityMeta.token && recoveredOpacityMeta.token.writeId > 100, 'retry must commit per-key meta for unchanged value subtitleOpacity=70');
        assert.equal(recoveredOpacityMeta.value, '70', 'retry must atomically commit canonical value 70');
        assert.equal(storage.has('neko_subtitle_sync_meta_v1:subtitleFontSize'), false, 'retry must SKIP committing stale meta when runtime value changed to 44');
        assert.equal(timers.size, 0, 'all retries resolved cleanly with 0 remaining timers');

        // (2c) Exhaustion: persistent meta failure exhausts 3 bounded retry slots [100, 500, 1500], warns, and stops!
        failMeta = true;
        warns.length = 0;
        box.win.nekoSubtitleShared.updateSettings({ subtitleOpacity: 85 });
        const observedDelays = [];
        for (let step = 0; step < 5 && timers.size > 0; step += 1) {
            const [[id, entry]] = Array.from(timers.entries());
            observedDelays.push(entry.ms);
            timers.delete(id);
            entry.fn();
        }
        assert.deepEqual(observedDelays, [100, 500, 1500], 'meta retry must follow bounded backoff [100, 500, 1500]');
        assert.equal(timers.size, 0, 'retry loop must terminate cleanly after exhaustion');
        assert.ok(warns.length >= 2, 'must warn on initial failure AND on retry exhaustion');

        // (2d) Partial per-key meta quota failure: failing ONLY subtitleOpacity meta still commits sibling subtitleFontSize immediately,
        // and retries ONLY subtitleOpacity cleanly!
        let failOnlyOpacityMeta = true;
        const partialStorage = new Map([
            ['subtitleOpacity', '25'],
            ['subtitleFontSize', '26'],
        ]);
        const partialLocalStorage = {
            getItem: (k) => (partialStorage.has(k) ? partialStorage.get(k) : null),
            setItem: (k, v) => {
                if (failOnlyOpacityMeta && k === 'neko_subtitle_sync_meta_v1:subtitleOpacity') {
                    throw new Error('QuotaExceededError');
                }
                partialStorage.set(String(k), String(v));
            },
            removeItem: (k) => { partialStorage.delete(String(k)); },
        };
        const partialTimers = new Map();
        let nextPartialTimer = 1;
        const pBox = createWindowSandbox({ pathname: '/chat_full' });
        pBox.win.navigator = { language: 'zh-CN' };
        pBox.sandbox.navigator = pBox.win.navigator;
        pBox.win.localStorage = partialLocalStorage;
        pBox.sandbox.localStorage = partialLocalStorage;
        pBox.sandbox.console = { log() {}, warn() {}, error() {} };
        pBox.sandbox.setTimeout = (fn, ms) => { const id = nextPartialTimer++; partialTimers.set(id, { fn, ms }); return id; };
        pBox.sandbox.clearTimeout = (id) => { partialTimers.delete(id); };
        pBox.run(subtitleSrc, 'subtitle-shared.js');

        pBox.win.nekoSubtitleShared.updateSettings({ subtitleOpacity: 60, subtitleFontSize: 34 });
        assert.equal(partialStorage.has('neko_subtitle_sync_meta_v1:subtitleOpacity'), false, 'failed opacity meta must stay uncommitted until retry');
        const immediateFontEntry = JSON.parse(partialStorage.get('neko_subtitle_sync_meta_v1:subtitleFontSize') || '{}');
        assert.equal(immediateFontEntry.value, '34', 'sibling fontSize meta must commit immediately despite opacity meta failure');
        assert.equal(partialTimers.size, 1, 'only failed opacity meta arms retry timer');

        failOnlyOpacityMeta = false;
        const [[ptId, ptEntry]] = Array.from(partialTimers.entries());
        partialTimers.delete(ptId);
        ptEntry.fn();
        const retriedOpacityEntry = JSON.parse(partialStorage.get('neko_subtitle_sync_meta_v1:subtitleOpacity') || '{}');
        assert.equal(retriedOpacityEntry.value, '60', 'opacity meta commits cleanly on retry');
        assert.equal(partialTimers.size, 0);
    }

    // (3) Greptile P1 (pc=4954700983) + CR R2 Arch #2: atomic { keyWrites, keyValues } in
    // neko_subtitle_sync_meta_v1 prevents equal-token Bus overwrite of an in-progress standalone /subtitle
    // write (Case A), recovers cleanly from a strictly-newer Bus race mid-write (Case B), and boots new
    // windows directly to the winning value on torn legacy disk with zero Bus messages.
    {
        const relay = createPcPr3HostRelay();
        const peerA = relay.registerPeer(811, 'pet');
        const peerB = relay.registerPeer(812, 'full-chat');
        const sharedDisk = new Map([
            ['subtitleOpacity', '80'],
            ['neko_subtitle_sync_meta_v1', JSON.stringify({
                keyWrites: { subtitleOpacity: { writeId: 2000, writerId: 'WIN-B' } },
                keyValues: { subtitleOpacity: '80' },
            })],
        ]);
        const diskWrites = [];
        const sharedStorage = {
            getItem: (k) => (sharedDisk.has(k) ? sharedDisk.get(k) : null),
            setItem: (k, v) => { diskWrites.push({ k: String(k), v: String(v) }); sharedDisk.set(String(k), String(v)); },
            removeItem: (k) => { sharedDisk.delete(String(k)); },
        };
        const makeSharedWin = (pathname, hostBus, customStorage = sharedStorage) => {
            const box = createWindowSandbox({ pathname, hostBus });
            box.win.navigator = { language: 'zh-CN' };
            box.sandbox.navigator = box.win.navigator;
            box.win.localStorage = customStorage;
            box.sandbox.localStorage = customStorage;
            if (hostBus) {
                box.run(BUS_SRC, 'cross-window-bus.js');
            }
            box.run(subtitleSrc, 'subtitle-shared.js');
            return box;
        };

        // --- Case A (Greptile P1 pc=4954700983 equal-token race): ---
        // Boot winA with older memToken=1000 before WIN-B committed (2000, '80') to sharedDisk.
        const initialMeta = new Map([
            ['subtitleOpacity', '50'],
            ['neko_subtitle_sync_meta_v1', JSON.stringify({
                keyWrites: { subtitleOpacity: { writeId: 1000, writerId: 'WIN-A' } },
                keyValues: { subtitleOpacity: '50' },
            })],
        ]);
        let useShared = false;
        const switchingStorage = {
            getItem: (k) => (useShared ? sharedStorage.getItem(k) : (initialMeta.has(k) ? initialMeta.get(k) : null)),
            setItem: (k, v) => sharedStorage.setItem(k, v),
            removeItem: (k) => sharedStorage.removeItem(k),
        };
        const winA = makeSharedWin('/', peerA.hostBus, switchingStorage);
        assert.equal(winA.win.nekoSubtitleShared.getSettings().subtitleOpacity, 50);

        // Standalone /subtitle (NO CrossWindowBus!) starts writing 90 @ writeId=2001:
        // Step-1 writes legacy subtitleOpacity='90' while meta on disk is still (2000, '80').
        useShared = true;
        sharedDisk.set('subtitleOpacity', '90');
        diskWrites.length = 0;

        // Before /subtitle runs Step-2, earlier Bus 80 @ 2000 arrives at winA (memToken=1000 < 2000 === diskToken):
        // winA adopts 80 in memory, MUST perform 0 disk writes, and MUST NOT overwrite /subtitle's in-progress '90'!
        peerB.hostBus.publish('settings-sync', {
            kind: 'subtitle-settings',
            persist: true,
            patch: { subtitleOpacity: 80 },
            meta: { writeId: 2000, writerId: 'WIN-B' },
        }, { targetScope: 'others' });

        assert.equal(winA.win.nekoSubtitleShared.getSettings().subtitleOpacity, 80, 'runtime adopts Bus 80 @ 2000');
        assert.equal(sharedDisk.get('subtitleOpacity'), '90', 'Greptile P1 Case A: equal-token Bus must NOT clobber standalone /subtitle Step-1 value 90');
        assert.equal(diskWrites.length, 0, 'equal-token Bus must perform 0 localStorage writes');

        // Standalone /subtitle completes Step-2 committing atomic per-key entry (2001, '90') -> storage event converges winA to 90!
        const meta2001 = JSON.stringify({
            token: { writeId: 2001, writerId: 'STANDALONE-SUB' },
            value: '90',
        });
        sharedDisk.set('neko_subtitle_sync_meta_v1:subtitleOpacity', meta2001);
        winA.win.dispatchEvent({
            type: 'storage',
            key: 'neko_subtitle_sync_meta_v1:subtitleOpacity',
            newValue: meta2001,
            storageArea: winA.win.localStorage,
        });
        assert.equal(winA.win.nekoSubtitleShared.getSettings().subtitleOpacity, 90, 'winA converges to standalone /subtitle 90 after Step-2');
        assert.equal(sharedDisk.get('subtitleOpacity'), '90');

        // --- Case B (Greptile P1 strictly-newer Bus race mid-write) + CR R2 Arch #2 (torn legacy disk cold start): ---
        // Simulate standalone /subtitle (no Bus) interleaved with a strictly-newer Bus (writeId=2500 > 2001) that
        // overwrote legacy subtitleOpacity='70' while /subtitle was between Step-1 ('95') and Step-2 (writeId=3000, '95').
        // When /subtitle's Step-2 commits atomic per-key { token: 3000, value: '95' }, legacy key remains torn at '70'.
        const subOnly = makeSharedWin('/subtitle', null);
        // Pause subOnly between Step-1 and Step-2 by intercepting the per-key meta setItem once and injecting Bus 70 @ 2500!
        let injectedMidWrite = false;
        const interleaveStorage = {
            getItem: (k) => sharedStorage.getItem(k),
            setItem: (k, v) => {
                if (!injectedMidWrite && k === 'neko_subtitle_sync_meta_v1:subtitleOpacity') {
                    injectedMidWrite = true;
                    // Strictly-newer Bus (writeId=2500 > 2001) arrives while /subtitle is between Step-1 and Step-2!
                    peerB.hostBus.publish('settings-sync', {
                        kind: 'subtitle-settings',
                        persist: true,
                        patch: { subtitleOpacity: 70 },
                        meta: { writeId: 2500, writerId: 'WIN-B' },
                    }, { targetScope: 'others' });
                    assert.equal(sharedDisk.get('subtitleOpacity'), '70', 'strictly-newer Bus overwrote legacy key mid-write');
                }
                sharedStorage.setItem(k, v);
            },
            removeItem: (k) => sharedStorage.removeItem(k),
        };
        subOnly.win.localStorage = interleaveStorage;
        subOnly.sandbox.localStorage = interleaveStorage;
        // Advance subOnly's clock/floor above 2500 so its write gets writeId > 2500 (out-ranking Bus 2500).
        const origNow = subOnly.sandbox.Date.now;
        subOnly.sandbox.Date = class extends Date { static now() { return 3000; } };
        subOnly.win.Date = subOnly.sandbox.Date;
        subOnly.win.nekoSubtitleShared.updateSettings({ subtitleOpacity: 95 });
        subOnly.sandbox.Date.now = origNow;

        const tornEntry = JSON.parse(sharedDisk.get('neko_subtitle_sync_meta_v1:subtitleOpacity'));
        assert.equal(sharedDisk.get('subtitleOpacity'), '70', 'legacy key is torn at 70');
        assert.equal(tornEntry.token.writeId, 3000, 'Step-2 won token ordering (3000 > 2500)');
        assert.equal(tornEntry.value, '95', 'Step-2 atomically paired per-key value=95 with writeId=3000');

        // Deliver the Step-2 per-key meta storage event to winA -> winA MUST read atomic value='95' (NOT torn legacy '70')!
        winA.win.dispatchEvent({
            type: 'storage',
            key: 'neko_subtitle_sync_meta_v1:subtitleOpacity',
            newValue: sharedDisk.get('neko_subtitle_sync_meta_v1:subtitleOpacity'),
            storageArea: winA.win.localStorage,
        });
        assert.equal(winA.win.nekoSubtitleShared.getSettings().subtitleOpacity, 95, 'Case B: per-key meta storage event delivers atomic value=95 despite torn legacy 70');

        // Value-key storage event arriving on a peer (memToken=1000) while atomic per-key meta holds (3000, '95') and legacy is torn '70'
        // must ALSO adopt canonical 95 (not torn evt.newValue='70')!
        let winValEvtSwitched = false;
        const winValEvtStorage = {
            getItem: (k) => (winValEvtSwitched ? sharedStorage.getItem(k) : (initialMeta.has(k) ? initialMeta.get(k) : null)),
            setItem: (k, v) => sharedStorage.setItem(k, v),
            removeItem: (k) => sharedStorage.removeItem(k),
        };
        const winValEvt = makeSharedWin('/chat', null, winValEvtStorage);
        assert.equal(winValEvt.win.nekoSubtitleShared.getSettings().subtitleOpacity, 50);
        winValEvtSwitched = true;
        winValEvt.win.dispatchEvent({
            type: 'storage',
            key: 'subtitleOpacity',
            newValue: '70',
            storageArea: winValEvt.win.localStorage,
        });
        assert.equal(winValEvt.win.nekoSubtitleShared.getSettings().subtitleOpacity, 95, 'value-key storage event must read canonical atomic value=95 instead of torn legacy 70');
        // Brand-new cold-start window booting from torn disk (legacy='70', per-key meta=(3000, '95')) with ZERO Bus messages
        // MUST boot directly to 95!
        const coldBootWin = makeSharedWin('/subtitle', null);
        assert.equal(coldBootWin.win.nekoSubtitleShared.getSettings().subtitleOpacity, 95, 'CR R2 Arch #2: cold-start window boots canonical 95 from atomic per-key entry despite torn legacy 70');

        // Normal non-torn case: fresh winC receiving Bus 95 @ 3000 while disk already has meta 3000 -> 0 writes!
        sharedDisk.set('subtitleOpacity', '95');
        diskWrites.length = 0;
        const peerC = relay.registerPeer(813, 'chat');
        const winC = makeSharedWin('/chat', peerC.hostBus);
        peerB.hostBus.publish('settings-sync', {
            kind: 'subtitle-settings',
            persist: true,
            patch: { subtitleOpacity: 95 },
            meta: { writeId: 3000, writerId: tornEntry.token.writerId },
        }, { targetScope: 'others' });
        assert.equal(winC.win.nekoSubtitleShared.getSettings().subtitleOpacity, 95, 'winC stays synced at 95 on equal-token Bus');
        assert.equal(diskWrites.length, 0, 'normal non-torn disk matching Bus 95 @ 3000 must trigger 0 setItem writes');

        // --- Case C (Greptile P1 pc=4955067598): Concurrent cross-window saves to DIFFERENT settings ---
        // Window 1 saves subtitleOpacity=80 while Window 2 concurrently saves subtitleFontSize=34 (interleaved
        // after Window 2 already started its save). Per-key atomic entries ensure NEITHER clobbers the other,
        // legacy shared neko_subtitle_sync_meta_v1 is never rewritten, and cold-start Window 3 loads BOTH 80 & 34!
        {
            const concDisk = new Map([
                ['subtitleOpacity', '25'],
                ['subtitleFontSize', '26'],
                ['neko_subtitle_sync_meta_v1:subtitleOpacity', JSON.stringify({
                    token: { writeId: 100, writerId: 'INIT' },
                    value: '25',
                })],
                ['neko_subtitle_sync_meta_v1:subtitleFontSize', JSON.stringify({
                    token: { writeId: 100, writerId: 'INIT' },
                    value: '26',
                })],
            ]);
            const concWriteLog = [];
            const concStorage = {
                getItem: (k) => (concDisk.has(k) ? concDisk.get(k) : null),
                setItem: (k, v) => { concWriteLog.push(String(k)); concDisk.set(String(k), String(v)); },
                removeItem: (k) => { concDisk.delete(String(k)); },
            };
            const winOp = makeSharedWin('/subtitle', null, concStorage);
            // Interleave winOp saving opacity=80 right after winFont reads storage and writes legacy subtitleFontSize='34'!
            let interleavedOpSave = false;
            const fontStorage = {
                getItem: (k) => concStorage.getItem(k),
                setItem: (k, v) => {
                    if (!interleavedOpSave && k === 'neko_subtitle_sync_meta_v1:subtitleFontSize') {
                        interleavedOpSave = true;
                        winOp.win.nekoSubtitleShared.updateSettings({ subtitleOpacity: 80 });
                    }
                    concStorage.setItem(k, v);
                },
                removeItem: (k) => concStorage.removeItem(k),
            };
            const winFont = makeSharedWin('/chat', null, fontStorage);
            assert.equal(winOp.win.nekoSubtitleShared.getSettings().subtitleOpacity, 25);
            assert.equal(winFont.win.nekoSubtitleShared.getSettings().subtitleFontSize, 26);

            winFont.win.nekoSubtitleShared.updateSettings({ subtitleFontSize: 34 });
            assert.equal(interleavedOpSave, true, 'interleaved concurrent opacity save must have executed mid-fontSize save');
            assert.equal(concWriteLog.includes('neko_subtitle_sync_meta_v1'), false, 'per-key storage must NEVER rewrite legacy shared neko_subtitle_sync_meta_v1 map');

            const opEntry = JSON.parse(concDisk.get('neko_subtitle_sync_meta_v1:subtitleOpacity'));
            const fontEntry = JSON.parse(concDisk.get('neko_subtitle_sync_meta_v1:subtitleFontSize'));
            assert.equal(opEntry.value, '80', 'concurrent fontSize save must NOT restore opacity back to 25');
            assert.equal(fontEntry.value, '34', 'fontSize per-key entry must hold 34');
            assert.ok(opEntry.token.writeId > 100 && fontEntry.token.writeId > 100);

            const freshWin = makeSharedWin('/subtitle', null, concStorage);
            assert.equal(freshWin.win.nekoSubtitleShared.getSettings().subtitleOpacity, 80, 'new window must load saved opacity 80');
            assert.equal(freshWin.win.nekoSubtitleShared.getSettings().subtitleFontSize, 34, 'new window must load saved fontSize 34');

            // --- Case D: Same-key concurrent RMW overwrite self-heals via storage event without leaking persist:false preview ---
            // Suppose winOp also holds a memory-only persist:false preview (opacity=55) after persisting 80,
            // and a stale window overwrites neko_subtitle_sync_meta_v1:subtitleOpacity with an older token (101, '20').
            // Delivering that storage event to winOp MUST restore persisted (opEntry.token, '80') — NOT preview '55' —
            // and MUST NOT rewrite legacy subtitleOpacity key!
            winOp.win.nekoSubtitleShared.updateSettings({ subtitleOpacity: 55 }, { persist: false });
            assert.equal(winOp.win.nekoSubtitleShared.getSettings().subtitleOpacity, 55);
            concDisk.set('subtitleOpacity', '99'); // Simulate concurrent Step-1 on legacy key
            const stalePayload = JSON.stringify({
                token: { writeId: opEntry.token.writeId - 1, writerId: 'STALE-WIN' },
                value: '20',
            });
            concDisk.set('neko_subtitle_sync_meta_v1:subtitleOpacity', stalePayload);
            concWriteLog.length = 0;
            winOp.win.dispatchEvent({
                type: 'storage',
                key: 'neko_subtitle_sync_meta_v1:subtitleOpacity',
                newValue: stalePayload,
                storageArea: winOp.win.localStorage,
            });
            assert.deepEqual(
                concWriteLog,
                ['neko_subtitle_sync_meta_v1:subtitleOpacity'],
                'same-key stale overwrite must self-heal ONLY per-key atomic entry (never touching legacy key)',
            );
            const healedEntry = JSON.parse(concDisk.get('neko_subtitle_sync_meta_v1:subtitleOpacity'));
            assert.deepEqual(healedEntry.token, opEntry.token, 'healed entry restores higher persisted token');
            assert.equal(healedEntry.value, '80', 'healed entry restores persisted 80 and never leaks persist:false preview 55');
            assert.equal(concDisk.get('subtitleOpacity'), '99', 'self-heal must NOT overwrite legacy value key');
        }

        // --- Case E (#1020 P2 + Nit): Legacy shared map leftover on disk must NEVER cause removeItem or racy delete ---
        // to resurrect deleted per-key entries or roll back non-writing peers to legacy shared-map values;
        // and self-heal QuotaExceededError (scheduleRetry:false) must log non-retry warning and schedule 0 timers.
        {
            const legacyDisk = new Map([
                ['subtitleOpacity', '25'],
                ['neko_subtitle_sync_meta_v1', JSON.stringify({
                    version: 1,
                    keyWrites: { subtitleOpacity: { writeId: 100, writerId: 'OLD-APP' } },
                    keyValues: { subtitleOpacity: '25' },
                })],
            ]);
            const legacyWriteLog = [];
            let throwOnNextPerKeySet = false;
            const legacyStorage = {
                getItem: (k) => (legacyDisk.has(k) ? legacyDisk.get(k) : null),
                setItem: (k, v) => {
                    if (throwOnNextPerKeySet && k === 'neko_subtitle_sync_meta_v1:subtitleOpacity') {
                        throwOnNextPerKeySet = false;
                        const qErr = new Error('QuotaExceededError');
                        qErr.name = 'QuotaExceededError';
                        throw qErr;
                    }
                    legacyWriteLog.push(String(k));
                    legacyDisk.set(String(k), String(v));
                },
                removeItem: (k) => { legacyDisk.delete(String(k)); },
            };

            // Writer window A upgrades and persists subtitleOpacity=80 while legacy neko_subtitle_sync_meta_v1 remains on disk.
            const winLegacyA = makeSharedWin('/subtitle', null, legacyStorage);
            winLegacyA.win.nekoSubtitleShared.updateSettings({ subtitleOpacity: 80 });
            const opMetaA = JSON.parse(legacyDisk.get('neko_subtitle_sync_meta_v1:subtitleOpacity'));
            assert.equal(opMetaA.value, '80');
            assert.ok(legacyDisk.has('neko_subtitle_sync_meta_v1'), 'legacy shared map remains on disk after upgrade');

            // Non-writing peer window B booted with opacity=80 and NO memToken, then observes the same storage.
            let peerBUsesLiveStorage = false;
            const peerBBootDisk = new Map([['subtitleOpacity', '80']]);
            const peerBStorage = {
                getItem: (k) => (peerBUsesLiveStorage
                    ? legacyStorage.getItem(k)
                    : (peerBBootDisk.has(k) ? peerBBootDisk.get(k) : null)),
                setItem: (k, v) => legacyStorage.setItem(k, v),
                removeItem: (k) => legacyStorage.removeItem(k),
            };
            const winLegacyB = makeSharedWin('/chat', null, peerBStorage);
            assert.equal(winLegacyB.win.nekoSubtitleShared.getSettings().subtitleOpacity, 80);
            peerBUsesLiveStorage = true;

            // E1: External removeItem('neko_subtitle_sync_meta_v1:subtitleOpacity') (newValue: null)
            // must NOT resurrect the deleted key on writer A and must NOT roll back peer B to legacy '25'.
            legacyDisk.delete('neko_subtitle_sync_meta_v1:subtitleOpacity');
            legacyWriteLog.length = 0;
            winLegacyA.win.dispatchEvent({
                type: 'storage',
                key: 'neko_subtitle_sync_meta_v1:subtitleOpacity',
                newValue: null,
                storageArea: winLegacyA.win.localStorage,
            });
            assert.deepEqual(legacyWriteLog, [], 'E1: removeItem must trigger 0 writes on writer A despite legacy map on disk');
            assert.equal(legacyDisk.has('neko_subtitle_sync_meta_v1:subtitleOpacity'), false, 'E1: deleted per-key entry must stay deleted');

            winLegacyB.win.dispatchEvent({
                type: 'storage',
                key: 'neko_subtitle_sync_meta_v1:subtitleOpacity',
                newValue: null,
                storageArea: winLegacyB.win.localStorage,
            });
            assert.equal(winLegacyB.win.nekoSubtitleShared.getSettings().subtitleOpacity, 80, 'E1: removeItem must NOT roll back peer B to legacy 25');
            assert.deepEqual(legacyWriteLog, [], 'E1: peer B must trigger 0 writes on removeItem');

            // E2: Racy stale setItem followed by removeItem before async storage event fires (evt.newValue is non-null,
            // but per-key entry is absent on disk while legacy map 100/'25' still exists) -> 0 resurrection & 0 rollback!
            const staleRacePayload = JSON.stringify({
                token: { writeId: opMetaA.token.writeId - 1, writerId: 'STALE-RACE' },
                value: '20',
            });
            winLegacyA.win.dispatchEvent({
                type: 'storage',
                key: 'neko_subtitle_sync_meta_v1:subtitleOpacity',
                newValue: staleRacePayload,
                storageArea: winLegacyA.win.localStorage,
            });
            assert.deepEqual(legacyWriteLog, [], 'E2: racy setItem+removeItem must trigger 0 resurrection writes on writer A');
            assert.equal(legacyDisk.has('neko_subtitle_sync_meta_v1:subtitleOpacity'), false, 'E2: deleted per-key entry must stay deleted on racy event');

            winLegacyB.win.dispatchEvent({
                type: 'storage',
                key: 'neko_subtitle_sync_meta_v1:subtitleOpacity',
                newValue: staleRacePayload,
                storageArea: winLegacyB.win.localStorage,
            });
            assert.equal(winLegacyB.win.nekoSubtitleShared.getSettings().subtitleOpacity, 80, 'E2: racy setItem+removeItem must NOT roll back peer B to legacy 25');

            // E3: Self-heal QuotaExceededError (scheduleRetry: false) logs accurate non-retry warning and schedules 0 timers.
            legacyDisk.set('neko_subtitle_sync_meta_v1:subtitleOpacity', staleRacePayload);
            const warnCalls = [];
            const origWarn = winLegacyA.sandbox.console.warn;
            const origSetTimeout = winLegacyA.sandbox.setTimeout;
            let scheduledTimers = 0;
            winLegacyA.sandbox.console.warn = (...args) => { warnCalls.push(args.map(String).join(' ')); };
            winLegacyA.sandbox.setTimeout = (...args) => { scheduledTimers += 1; return origSetTimeout(...args); };
            throwOnNextPerKeySet = true;
            try {
                winLegacyA.win.dispatchEvent({
                    type: 'storage',
                    key: 'neko_subtitle_sync_meta_v1:subtitleOpacity',
                    newValue: staleRacePayload,
                    storageArea: winLegacyA.win.localStorage,
                });
            } finally {
                winLegacyA.sandbox.console.warn = origWarn;
                winLegacyA.sandbox.setTimeout = origSetTimeout;
            }
            assert.equal(scheduledTimers, 0, 'E3: self-heal failure with scheduleRetry:false must schedule 0 retry timers');
            assert.equal(warnCalls.length, 1, 'E3: self-heal failure should emit exactly one console.warn');
            assert.ok(warnCalls[0].includes('跳过重试'), `E3: warning should state 跳过重试, got: ${warnCalls[0]}`);
            assert.ok(!warnCalls[0].includes('已安排有界重试'), `E3: warning must NOT claim 已安排有界重试, got: ${warnCalls[0]}`);
        }
    }

    // (4) CR R2 Arch #3: accepted first frame + transiently rejected final update still updates Pet's replay entry
    // so recovering /chat replays the finalized message; unadopted rejected first frame & its update still record nothing!
    {
        const relay = createPcPr3HostRelay();
        const petPeer = relay.registerPeer(820, 'pet');
        const chatPeer = relay.registerPeer(821, 'full-chat');
        const pet = createWindowSandbox({ pathname: '/', hostBus: petPeer.hostBus });
        const chat = createWindowSandbox({ pathname: '/chat', hostBus: chatPeer.hostBus });
        for (const peer of [pet, chat]) {
            peer.run(BUS_SRC, 'cross-window-bus.js');
            peer.rt = mountInterpageCore(peer, { runRelay: false });
        }
        mountInterpageRelay(pet, pet.rt);

        const flushAsync = async () => {
            for (let i = 0; i < 3; i += 1) {
                await new Promise((r) => setImmediate(r));
                await new Promise((r) => setTimeout(r, 15));
            }
        };

        // Step 1: First frame of stream-adopted is ACCEPTED.
        const appendOk = pet.rt.postYuiGuideMessageToChat('yui_guide_append_chat_message', {
            message: { id: 'stream-adopted', role: 'assistant', text: '你', status: 'streaming' },
        });
        assert.equal(appendOk, true);

        // Step 2: Transient transport failure rejects both the final update of stream-adopted AND a new unadopted stream!
        const origPublish = pet.win.nekoCrossWindowBus.publish;
        let forceReject = true;
        pet.win.nekoCrossWindowBus.publish = function (...args) {
            if (forceReject) {
                return { ok: false, reason: 'transport-unavailable' };
            }
            return origPublish.apply(this, args);
        };

        const finalRejected = pet.rt.postYuiGuideMessageToChat('yui_guide_update_chat_message', {
            messageId: 'stream-adopted',
            patch: { text: '你好喵，欢迎回来！', status: 'done' },
        });
        assert.equal(finalRejected, false, 'transient failure returns false');

        const unadoptedAppend = pet.rt.postYuiGuideMessageToChat('yui_guide_append_chat_message', {
            message: { id: 'stream-unadopted', role: 'assistant', text: '未接管', status: 'streaming' },
        });
        assert.equal(unadoptedAppend, false);
        const unadoptedUpdate = pet.rt.postYuiGuideMessageToChat('yui_guide_update_chat_message', {
            messageId: 'stream-unadopted',
            patch: { text: '未接管终帧', status: 'done' },
        });
        assert.equal(unadoptedUpdate, false);

        // Step 3: Transport recovers and /chat sends yui_guide_chat_ready -> replays stream-adopted WITH finalized update,
        // and replays NOTHING for stream-unadopted!
        forceReject = false;
        const chatBubbles = new Map();
        const chatUpdates = [];
        chat.win.reactChatWindowHost = {
            appendMessage(msg) {
                const copy = Object.assign({}, msg);
                chatBubbles.set(copy.id, copy);
                return copy;
            },
            updateMessage(id, patch) {
                const existing = chatBubbles.get(id);
                if (!existing) return null;
                Object.assign(existing, patch);
                chatUpdates.push({ id, patch: Object.assign({}, patch) });
                return existing;
            },
            openWindow() {},
        };
        mountInterpageRelay(chat, chat.rt);
        chat.rt.postYuiGuideMessageToPet('yui_guide_chat_ready', { timestamp: Date.now() + 2000 });
        await flushAsync();

        assert.deepEqual(Array.from(chatBubbles.keys()), ['stream-adopted'], 'only adopted stream should be replayed');
        assert.equal(chatBubbles.has('stream-unadopted'), false, 'unadopted stream must NOT be replayed');
        const adoptedBubble = chatBubbles.get('stream-adopted');
        assert.ok(adoptedBubble, 'CR R2 Arch #3: adopted stream bubble must exist after replay');
        assert.equal(adoptedBubble.id, 'stream-adopted');
        assert.equal(adoptedBubble.text, '你好喵，欢迎回来！', 'CR R2 Arch #3: rejected final update text must be preserved in replayed bubble');
        assert.equal(adoptedBubble.status, 'done', 'CR R2 Arch #3: rejected final update status must be preserved in replayed bubble');

        // Sub-path A (guide-message-relay adapter.postMessage directly): rejected final update via direct adapter call
        // must still record into replay buffer so direct adapter callers don't lose finalized state.
        const appendDirect = pet.rt.postYuiGuideMessageToChat('yui_guide_append_chat_message', {
            message: { id: 'stream-direct-adapter', role: 'assistant', text: '直', status: 'streaming' },
        });
        assert.equal(appendDirect, true);
        forceReject = true;
        const directRes = pet.rt.nekoBroadcastChannel.postMessage({
            action: 'yui_guide_update_chat_message',
            messageId: 'stream-direct-adapter',
            patch: { text: '直连适配器终帧', status: 'done' },
        });
        assert.equal(directRes && directRes.ok, false);
        forceReject = false;

        // Sub-path B (cross-window-broadcast-and-bridge postYuiGuideMessageToChat without adapter):
        // when nekoBroadcastChannel is unavailable (e.g. non-adapter/null transport), rejected update still records replay.
        const appendNoAdapter = pet.rt.postYuiGuideMessageToChat('yui_guide_append_chat_message', {
            message: { id: 'stream-bridge-only', role: 'assistant', text: '桥', status: 'streaming' },
        });
        assert.equal(appendNoAdapter, true);
        const savedChannel = pet.rt.nekoBroadcastChannel;
        pet.rt.nekoBroadcastChannel = {
            postMessage() {
                return { ok: false, reason: 'ipc-publish-failed' };
            },
        };
        const bridgeOnlyRes = pet.rt.postYuiGuideMessageToChat('yui_guide_update_chat_message', {
            messageId: 'stream-bridge-only',
            patch: { text: '仅桥接层终帧', status: 'done' },
        }, { skipNativeRelay: true });
        pet.rt.nekoBroadcastChannel = savedChannel;
        assert.equal(bridgeOnlyRes, false);

        // Fresh chat window requests replay -> verifies both direct-adapter and bridge-only finalized updates replayed!
        const chatAppends2 = [];
        const chatUpdates2 = [];
        chat.win.reactChatWindowHost = {
            appendMessage(msg) { chatAppends2.push(msg); return msg; },
            updateMessage(id, patch) { chatUpdates2.push({ id, patch }); return true; },
            openWindow() {},
        };
        chat.rt.postYuiGuideMessageToPet('yui_guide_chat_ready', { timestamp: Date.now() + 4000 });
        await flushAsync();
        const updDirect = chatUpdates2.find((u) => u.id === 'stream-direct-adapter');
        const updBridge = chatUpdates2.find((u) => u.id === 'stream-bridge-only');
        assert.ok(updDirect && updDirect.patch.text === '直连适配器终帧' && updDirect.patch.status === 'done', 'direct adapter rejected update must replay');
        assert.ok(updBridge && updBridge.patch.text === '仅桥接层终帧' && updBridge.patch.status === 'done', 'bridge-only rejected update must replay');

        // Sub-path C (#920 permanent CrossWindowBus validation rejection must NEVER poison replay buffer):
        // Verify BOTH postYuiGuideMessageToChat (adapter + non-adapter channel) AND direct adapter.postMessage
        // reject payload-too-large and unserializable-payload WITHOUT polluting existing valid updatePayload!
        const appendPerm = pet.rt.postYuiGuideMessageToChat('yui_guide_append_chat_message', {
            message: { id: 'stream-perm-guard', role: 'assistant', text: '起', status: 'streaming' },
        });
        assert.equal(appendPerm, true);
        const validPartial = pet.rt.postYuiGuideMessageToChat('yui_guide_update_chat_message', {
            messageId: 'stream-perm-guard',
            patch: { text: '合法正文', status: 'streaming' },
        });
        assert.equal(validPartial, true);

        const oversizedText = 'X'.repeat(600 * 1024);
        const oversizedPost = pet.rt.postYuiGuideMessageToChat('yui_guide_update_chat_message', {
            messageId: 'stream-perm-guard',
            patch: { oversizedField: oversizedText, status: 'streaming' },
        }, { skipNativeRelay: true });
        assert.equal(oversizedPost, false, 'oversized update must be rejected by real CrossWindowBus');

        const circularObj = {};
        circularObj.self = circularObj;
        const unserializablePost = pet.rt.postYuiGuideMessageToChat('yui_guide_update_chat_message', {
            messageId: 'stream-perm-guard',
            patch: { badCircular: circularObj },
        }, { skipNativeRelay: true });
        assert.equal(unserializablePost, false, 'unserializable update must be rejected by real CrossWindowBus');

        // Direct adapter.postMessage permanent rejection (tests guide-message-relay.js directly):
        const directOversizedRes = pet.rt.nekoBroadcastChannel.postMessage({
            action: 'yui_guide_update_chat_message',
            messageId: 'stream-perm-guard',
            patch: { directOversizedField: oversizedText },
        });
        assert.equal(directOversizedRes && directOversizedRes.ok, false);
        assert.equal(directOversizedRes && directOversizedRes.reason, 'payload-too-large');

        // Bridge-only non-adapter permanent rejection + unknown validation reason fail-closed
        // (tests cross-window-broadcast-and-bridge.js directly):
        const savedChanForPerm = pet.rt.nekoBroadcastChannel;
        pet.rt.nekoBroadcastChannel = {
            postMessage() {
                return { ok: false, reason: 'payload-too-large' };
            },
        };
        const bridgeOversizedRes = pet.rt.postYuiGuideMessageToChat('yui_guide_update_chat_message', {
            messageId: 'stream-perm-guard',
            patch: { bridgeOversizedField: oversizedText },
        }, { skipNativeRelay: true });
        pet.rt.nekoBroadcastChannel = {
            postMessage() {
                return { ok: false, reason: 'unknown-future-validation-error' };
            },
        };
        const bridgeUnknownRes = pet.rt.postYuiGuideMessageToChat('yui_guide_update_chat_message', {
            messageId: 'stream-perm-guard',
            patch: { unknownValidationField: 'must-not-poison' },
        }, { skipNativeRelay: true });
        pet.rt.nekoBroadcastChannel = savedChanForPerm;
        assert.equal(bridgeOversizedRes, false);
        assert.equal(bridgeUnknownRes, false);

        // Subsequent valid final update succeeds and merges cleanly with validPartial -> /chat replays BOTH append & update!
        const validFinal = pet.rt.postYuiGuideMessageToChat('yui_guide_update_chat_message', {
            messageId: 'stream-perm-guard',
            patch: { status: 'done' },
        });
        assert.equal(validFinal, true);

        const chatAppends3 = [];
        const chatUpdates3 = [];
        chat.win.reactChatWindowHost = {
            appendMessage(msg) { chatAppends3.push(msg); return msg; },
            updateMessage(id, patch) { chatUpdates3.push({ id, patch }); return true; },
            openWindow() {},
        };
        chat.rt.postYuiGuideMessageToPet('yui_guide_chat_ready', { timestamp: Date.now() + 6000 });
        await flushAsync();

        assert.ok(chatAppends3.some((m) => m.id === 'stream-perm-guard'), 'stream-perm-guard append must replay');
        const updPerm = chatUpdates3.find((u) => u.id === 'stream-perm-guard');
        assert.ok(updPerm, 'valid prior + final updates must replay without being poisoned by permanent Bus rejections');
        assert.equal(updPerm.patch.text, '合法正文');
        assert.equal(updPerm.patch.status, 'done');
        assert.equal(updPerm.patch.oversizedField, undefined);
        assert.equal(updPerm.patch.badCircular, undefined);
        assert.equal(updPerm.patch.directOversizedField, undefined);
        assert.equal(updPerm.patch.bridgeOversizedField, undefined);
        assert.equal(updPerm.patch.unknownValidationField, undefined);
    }
});

test('1B-B1c Round 15 (#4950 CodeRabbit R3 pc=4955564264 & pc=4955564282): app-settings-save repairs failed per-key subtitle record with higher token AND remote subtitlePanelLocked sync does not synthesize subtitleInteractionPassthrough', () => {
    const SUBTITLE_SHARED_SRC = fs.readFileSync(path.join(REPO_ROOT, 'static/subtitle/subtitle-shared.js'), 'utf8');
    const createSubtitleR15Window = ({ pathname = '/', hostBus = undefined, storage = new Map(), onSetItem = null } = {}) => {
        const w = createWindowSandbox({ pathname, hostBus });
        w.win.navigator = { language: 'zh-CN' };
        w.sandbox.navigator = w.win.navigator;
        const backingStorage = {
            getItem: (k) => (storage.has(k) ? storage.get(k) : null),
            setItem: (k, v) => {
                if (typeof onSetItem === 'function') onSetItem(k, v);
                storage.set(String(k), String(v));
            },
            removeItem: (k) => { storage.delete(String(k)); },
        };
        w.win.localStorage = backingStorage;
        w.sandbox.localStorage = backingStorage;
        return w;
    };

    // (1) pc=4955564264: when an earlier per-key atomic write failed quota (leaving disk at en/v0 while
    // legacy key userLanguage='ja' succeeded), a subsequent higher-token app-settings-save MUST repair
    // neko_subtitle_sync_meta_v1:userLanguage in BOTH the unchanged-keys branch AND the mixed changed+unchanged
    // branch, while lower/stale tokens MUST NOT overwrite newer records!
    for (const mixedBranch of [false, true]) {
        const sharedStorage = new Map([
            ['userLanguage', 'en'],
            ['subtitleEnabled', 'false'],
            ['neko_subtitle_sync_meta_v1:userLanguage', JSON.stringify({
                token: { writeId: 10, writerId: 'BOOT-SEED' },
                value: 'en',
            })],
        ]);
        let failPerKeyLangOnce = false;
        const winA = createSubtitleR15Window({
            pathname: '/',
            storage: sharedStorage,
            onSetItem: (k) => {
                if (failPerKeyLangOnce && k === 'neko_subtitle_sync_meta_v1:userLanguage') {
                    failPerKeyLangOnce = false;
                    throw new Error('QuotaExceededError');
                }
            },
        });
        winA.run(SUBTITLE_SHARED_SRC, 'subtitle-shared.js');
        assert.equal(winA.win.nekoSubtitleShared.getSettings().userLanguage, 'en');

        // Local update writes legacy 'userLanguage'='ja', but per-key atomic record throws QuotaExceededError once!
        failPerKeyLangOnce = true;
        winA.win.nekoSubtitleShared.updateSettings({ userLanguage: 'ja' }, { source: 'subtitle-ui-lang' });
        assert.equal(sharedStorage.get('userLanguage'), 'ja', 'legacy key wrote ja');
        const beforeRepair = JSON.parse(sharedStorage.get('neko_subtitle_sync_meta_v1:userLanguage'));
        assert.equal(beforeRepair.value, 'en', 'per-key record still holds stale en after quota failure');
        const failedMemWid = winA.win.nekoSubtitleShared.getLatestWriteId();

        // Negative control 1: lower token than disk (writeId=5 < 10) must NOT overwrite disk record.
        winA.win.nekoSubtitleShared.updateSettings(
            { userLanguage: 'ja' },
            {
                source: 'app-settings-save',
                syncWriteTokens: { userLanguage: { writeId: 5, writerId: 'APP-OLDER-THAN-DISK' } },
            },
        );
        assert.equal(JSON.parse(sharedStorage.get('neko_subtitle_sync_meta_v1:userLanguage')).value, 'en');

        // Negative control 2: token higher than disk (10) but older than knownSubtitleKeyWrites (failedMemWid)
        // must NOT downgrade disk to a stale intermediate token.
        if (failedMemWid > 15) {
            winA.win.nekoSubtitleShared.updateSettings(
                { userLanguage: 'ja' },
                {
                    source: 'app-settings-save',
                    syncWriteTokens: { userLanguage: { writeId: 15, writerId: 'APP-STALE-INTERMEDIATE' } },
                },
            );
            assert.equal(JSON.parse(sharedStorage.get('neko_subtitle_sync_meta_v1:userLanguage')).value, 'en');
        }

        // Higher-token app-settings-save (unchanged-only OR mixed changed+unchanged) MUST repair per-key record to 'ja'!
        const repairWid = failedMemWid + 100;
        const patch = mixedBranch
            ? { userLanguage: 'ja', subtitleEnabled: true }
            : { userLanguage: 'ja' };
        const tokens = mixedBranch
            ? {
                userLanguage: { writeId: repairWid, writerId: 'APP-REPAIR' },
                subtitleEnabled: { writeId: repairWid, writerId: 'APP-REPAIR' },
            }
            : { userLanguage: { writeId: repairWid, writerId: 'APP-REPAIR' } };
        winA.win.nekoSubtitleShared.updateSettings(patch, {
            source: 'app-settings-save',
            syncWriteTokens: tokens,
        });

        const repaired = JSON.parse(sharedStorage.get('neko_subtitle_sync_meta_v1:userLanguage'));
        assert.equal(repaired.value, 'ja', `mixedBranch=${mixedBranch}: higher-token app-settings-save must repair per-key record value to ja`);
        assert.equal(repaired.token.writeId, repairWid);
        if (mixedBranch) {
            const enabledRec = JSON.parse(sharedStorage.get('neko_subtitle_sync_meta_v1:subtitleEnabled'));
            assert.equal(enabledRec.value, 'true');
        }

        // Cold-boot reload in a brand-new window reads 'ja' instead of stale 'en'!
        const winCold = createSubtitleR15Window({ pathname: '/subtitle', storage: sharedStorage });
        winCold.run(SUBTITLE_SHARED_SRC, 'subtitle-shared.js');
        assert.equal(
            winCold.win.nekoSubtitleShared.getSettings().userLanguage,
            'ja',
            `mixedBranch=${mixedBranch}: cold-boot reload must observe repaired ja`,
        );
    }

    // (2) pc=4955564282: remote sync carrying subtitlePanelLocked MUST NOT synthesize or overwrite
    // subtitleInteractionPassthrough (neither when omitted nor when outranked), while local
    // updateSettings({ subtitlePanelLocked: true }) continues to couple them!
    {
        const relay = createPcPr3HostRelay();
        const senderPeer = relay.registerPeer(401, 'pet');
        const receiverPeer = relay.registerPeer(402, 'subtitle');

        const receiverStorage = new Map([
            ['subtitlePanelLocked', 'false'],
            ['subtitleInteractionPassthrough', 'false'],
            ['neko_subtitle_sync_meta_v1:subtitleInteractionPassthrough', JSON.stringify({
                token: { writeId: 300, writerId: 'RECEIVER-LOCAL' },
                value: 'false',
            })],
        ]);
        const receiver = createSubtitleR15Window({
            pathname: '/subtitle',
            hostBus: receiverPeer.hostBus,
            storage: receiverStorage,
        });
        receiver.run(BUS_SRC, 'cross-window-bus.js');
        receiver.run(SUBTITLE_SHARED_SRC, 'subtitle-shared.js');

        const sender = createSubtitleR15Window({
            pathname: '/',
            hostBus: senderPeer.hostBus,
            storage: new Map(),
        });
        sender.run(BUS_SRC, 'cross-window-bus.js');

        assert.equal(receiver.win.nekoSubtitleShared.getSettings().subtitlePanelLocked, false);
        assert.equal(receiver.win.nekoSubtitleShared.getSettings().subtitleInteractionPassthrough, false);

        // (a) Remote Bus patch has ONLY subtitlePanelLocked: true (omits subtitleInteractionPassthrough) ->
        // receiver MUST set subtitlePanelLocked: true while leaving subtitleInteractionPassthrough: false!
        sender.win.nekoCrossWindowBus.publish('settings-sync', {
            kind: 'subtitle-settings',
            persist: true,
            patch: { subtitlePanelLocked: true },
            meta: { writeId: 500, writerId: 'SENDER-REMOTE' },
        }, { targetScope: 'others' });

        assert.equal(receiver.win.nekoSubtitleShared.getSettings().subtitlePanelLocked, true);
        assert.equal(
            receiver.win.nekoSubtitleShared.getSettings().subtitleInteractionPassthrough,
            false,
            'pc=4955564282: remote subtitlePanelLocked patch omitting passthrough must NOT flip subtitleInteractionPassthrough',
        );
        assert.equal(receiverStorage.get('subtitleInteractionPassthrough'), 'false');

        // pc=4956134854: cold boot must preserve explicit subtitleInteractionPassthrough='false' even when subtitlePanelLocked='true'!
        const coldReload = createSubtitleR15Window({ pathname: '/subtitle', storage: receiverStorage });
        coldReload.run(SUBTITLE_SHARED_SRC, 'subtitle-shared.js');
        assert.equal(coldReload.win.nekoSubtitleShared.getSettings().subtitlePanelLocked, true);
        assert.equal(
            coldReload.win.nekoSubtitleShared.getSettings().subtitleInteractionPassthrough,
            false,
            'pc=4956134854: cold boot must keep explicit subtitleInteractionPassthrough=false when locked=true',
        );
        // Positive control: when subtitleInteractionPassthrough is absent, cold boot still derives it from subtitlePanelLocked.
        const derivedOnlyStorage = new Map([['subtitlePanelLocked', 'true']]);
        const derivedReload = createSubtitleR15Window({ pathname: '/subtitle', storage: derivedOnlyStorage });
        derivedReload.run(SUBTITLE_SHARED_SRC, 'subtitle-shared.js');
        assert.equal(derivedReload.win.nekoSubtitleShared.getSettings().subtitleInteractionPassthrough, true);

        // Reset lock back to false via remote Bus @ 510.
        sender.win.nekoCrossWindowBus.publish('settings-sync', {
            kind: 'subtitle-settings',
            persist: true,
            patch: { subtitlePanelLocked: false },
            meta: { writeId: 510, writerId: 'SENDER-REMOTE' },
        }, { targetScope: 'others' });
        assert.equal(receiver.win.nekoSubtitleShared.getSettings().subtitlePanelLocked, false);

        // (b) Remote Bus patch carries BOTH { subtitlePanelLocked: true, subtitleInteractionPassthrough: true }
        // at writeId=600 while receiver has newer passthrough token 700 > 600 > panelLocked 510!
        receiver.win.nekoSubtitleShared.updateSettings(
            { subtitleInteractionPassthrough: false },
            { source: 'app-settings-save', syncWriteTokens: { subtitleInteractionPassthrough: { writeId: 700, writerId: 'RECEIVER-NEWER-PT' } } },
        );
        sender.win.nekoCrossWindowBus.publish('settings-sync', {
            kind: 'subtitle-settings',
            persist: true,
            patch: { subtitlePanelLocked: true, subtitleInteractionPassthrough: true },
            meta: { writeId: 600, writerId: 'SENDER-OLDER-PT' },
        }, { targetScope: 'others' });

        assert.equal(receiver.win.nekoSubtitleShared.getSettings().subtitlePanelLocked, true, 'newer panelLocked @ 600 applies');
        assert.equal(
            receiver.win.nekoSubtitleShared.getSettings().subtitleInteractionPassthrough,
            false,
            'pc=4955564282: outranked subtitleInteractionPassthrough @ 600 must NOT be re-derived from accepted subtitlePanelLocked @ 600',
        );
        assert.equal(receiverStorage.get('subtitleInteractionPassthrough'), 'false');

        // (c) Positive control: local updateSettings({ subtitlePanelLocked: true }) still couples passthrough -> true!
        const localWin = createSubtitleR15Window({ pathname: '/subtitle', storage: new Map() });
        localWin.run(SUBTITLE_SHARED_SRC, 'subtitle-shared.js');
        localWin.win.nekoSubtitleShared.updateSettings({ subtitleInteractionPassthrough: false }, { source: 'subtitle-ui-pt' });
        assert.equal(localWin.win.nekoSubtitleShared.getSettings().subtitleInteractionPassthrough, false);
        localWin.win.nekoSubtitleShared.updateSettings({ subtitlePanelLocked: true }, { source: 'subtitle-ui-lock' });
        assert.equal(localWin.win.nekoSubtitleShared.getSettings().subtitlePanelLocked, true);
        assert.equal(
            localWin.win.nekoSubtitleShared.getSettings().subtitleInteractionPassthrough,
            true,
            'positive control: local lock toggle must still couple subtitleInteractionPassthrough',
        );
    }

    // (3) pc=4956134863: danmaku persist:false preview MUST NOT cancel pending subtitleOpacity atomic meta retry!
    {
        const storage = new Map([
            ['subtitleOpacity', '50'],
            ['neko_subtitle_sync_meta_v1:subtitleOpacity', JSON.stringify({
                version: 1,
                token: { writeId: 100, writerId: 'INITIAL' },
                value: '50',
            })],
        ]);
        const timers = [];
        let failOpacityMetaOnce = true;
        let failAllOpacity = false;
        const winBox = createSubtitleR15Window({ pathname: '/subtitle', storage });
        const origSetItem = winBox.win.localStorage.setItem;
        winBox.win.localStorage.setItem = (k, v) => {
            if (failAllOpacity && (k === 'subtitleOpacity' || k === 'neko_subtitle_sync_meta_v1:subtitleOpacity')) {
                throw new Error('QuotaExceededError');
            }
            if (k === 'neko_subtitle_sync_meta_v1:subtitleOpacity' && failOpacityMetaOnce) {
                failOpacityMetaOnce = false;
                throw new Error('QuotaExceededError');
            }
            return origSetItem(k, v);
        };
        winBox.sandbox.localStorage = winBox.win.localStorage;
        winBox.sandbox.setTimeout = (fn) => { timers.push(fn); return timers.length; };
        winBox.sandbox.clearTimeout = () => {};
        winBox.sandbox.console = { log() {}, warn() {}, error() {} };
        winBox.run(SUBTITLE_SHARED_SRC, 'subtitle-shared.js');

        // User changes opacity 50 -> 80: legacy writes '80', atomic meta fails transiently and queues retry.
        winBox.win.nekoSubtitleShared.updateSettings({ subtitleOpacity: 80 }, { source: 'subtitle-ui' });
        assert.equal(storage.get('subtitleOpacity'), '80');
        assert.equal(JSON.parse(storage.get('neko_subtitle_sync_meta_v1:subtitleOpacity')).value, '50');
        assert.equal(timers.length, 1, 'failed atomic meta write must schedule retry');

        // Danmaku preview temporarily sets in-memory opacity to 0 with persist:false before retry fires.
        winBox.win.nekoSubtitleShared.updateSettings(
            { subtitleOpacity: 0 },
            { persist: false, source: 'subtitle-web-danmaku-maintain' },
        );
        assert.equal(winBox.win.nekoSubtitleShared.getSettings().subtitleOpacity, 0);
        assert.equal(storage.get('subtitleOpacity'), '80');

        // Storage recovers -> retry runs during danmaku preview and MUST commit '80' into atomic meta!
        timers.shift()();
        assert.equal(
            JSON.parse(storage.get('neko_subtitle_sync_meta_v1:subtitleOpacity')).value,
            '80',
            'pc=4956134863: danmaku persist:false preview must not cancel pending opacity meta retry',
        );

        // Close danmaku (persist:false restore) + cold reload -> reads committed 80!
        winBox.win.nekoSubtitleShared.updateSettings(
            { subtitleOpacity: 80 },
            { persist: false, source: 'subtitle-web-danmaku-restore' },
        );
        const reloaded = createSubtitleR15Window({ pathname: '/subtitle', storage });
        reloaded.run(SUBTITLE_SHARED_SRC, 'subtitle-shared.js');
        assert.equal(reloaded.win.nekoSubtitleShared.getSettings().subtitleOpacity, 80);

        // Negative control: a newer committed write (persist:true) that fails disk write must STILL cancel stale retry!
        failOpacityMetaOnce = true;
        winBox.win.nekoSubtitleShared.updateSettings({ subtitleOpacity: 90 }, { source: 'subtitle-ui' });
        assert.equal(timers.length, 1);
        failAllOpacity = true;
        winBox.win.nekoSubtitleShared.updateSettings({ subtitleOpacity: 60 }, { source: 'subtitle-ui' });
        failAllOpacity = false;
        timers.shift()();
        assert.equal(
            JSON.parse(storage.get('neko_subtitle_sync_meta_v1:subtitleOpacity')).value,
            '80',
            'negative control: newer committed write must cancel stale retry for 90 instead of overwriting with stale token',
        );
    }
});
