'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const REPO_ROOT = path.resolve(__dirname, '../..');
const BUS_SRC = fs.readFileSync(path.join(REPO_ROOT, 'static/app/cross-window-bus.js'), 'utf8');
const MIRROR_SRC = fs.readFileSync(path.join(REPO_ROOT, 'static/app/cross-window-chat-mirror.js'), 'utf8');
const INTERPAGE_BOOTSTRAP_SRC = fs.readFileSync(
    path.join(REPO_ROOT, 'static/app/app-interpage/bootstrap-resources-and-model-reload.js'),
    'utf8',
);
const INTERPAGE_BRIDGE_SRC = fs.readFileSync(
    path.join(REPO_ROOT, 'static/app/app-interpage/cross-window-broadcast-and-bridge.js'),
    'utf8',
);
const INTERPAGE_RELAY_SRC = fs.readFileSync(
    path.join(REPO_ROOT, 'static/app/app-interpage/guide-message-relay.js'),
    'utf8',
);
const THEATER_TRANSPORT_SRC = fs.readFileSync(path.join(REPO_ROOT, 'static/js/theater_transport.js'), 'utf8');
const THEATER_RUNTIME_SRC = fs.readFileSync(path.join(REPO_ROOT, 'static/app/app-theater-runtime.js'), 'utf8');
const CURTAIN_MIRROR_SRC = fs.readFileSync(path.join(REPO_ROOT, 'static/theater/curtain/mirror.js'), 'utf8');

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
        __LANLAN_IS_ELECTRON_PET__: isElectronPet,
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
        peer.run(INTERPAGE_BOOTSTRAP_SRC, 'bootstrap-resources-and-model-reload.js');
        peer.run(INTERPAGE_BRIDGE_SRC, 'cross-window-broadcast-and-bridge.js');
        peer.win.__appInterpageParts.getCurrentLanlanName = () => 'Neko';
        peer.win.__appInterpageParts.isYuiGuideLifecycleStartAction = () => false;
        peer.win.__appInterpageParts.isYuiGuideLifecycleScopedAction = () => false;
        peer.win.__appInterpageParts.isYuiGuideMessageForCurrentLifecycle = () => true;
        peer.win.__appInterpageParts.resolveCanonicalYuiGuideBridgeRunId = () => '';
        peer.win.__appInterpageParts.clearYuiGuidePcOverlayBridgeState = () => {};
        peer.run(INTERPAGE_RELAY_SRC, 'guide-message-relay.js');
        peer.win.__appInterpageParts.nekoBroadcastChannel.onmessage = peer.win.__appInterpageParts.handleNekoBroadcastMessage;
    }

    // Startup hydration handshake may notify icebreaker_page_ready; clear before publish checks.
    electronIcebreakerMessages.length = 0;

    // 1. Yui guide message reaches /chat_full via CrossWindowBus without any localStorage writes.
    const guidePosted = pet.win.__appInterpageParts.postYuiGuideMessageToChat('yui_guide_append_chat_message', {
        message: { id: 'g-1', role: 'assistant', blocks: [{ type: 'text', text: 'guide hello' }] },
    });
    assert.equal(guidePosted, true);
    assert.equal(pet.localStorageWrites.length, 0, 'must not write to localStorage queue');

    // 2. Icebreaker publishes via CrossWindowBus AND notifies stateful nekoElectronIcebreakerBridge
    //    (keeping Electron main-process icebreakerReplayState populated), with ZERO localStorage writes
    //    and receiver-side deduplication preventing duplicate append.
    pet.win.__appInterpageParts.postIcebreakerBridgeEvent('icebreaker_append_chat_message', {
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
    const origPostMessage = pet.win.__appInterpageParts.nekoBroadcastChannel.postMessage;
    pet.win.__appInterpageParts.nekoBroadcastChannel.postMessage = () => ({ ok: false, reason: 'bus-destroyed' });
    pet.win.__appInterpageParts.postIcebreakerBridgeEvent('icebreaker_append_chat_message', {
        message: { id: 'ib-fallback-bridge', role: 'assistant', blocks: [{ type: 'text', text: 'via bridge' }] },
    });
    assert.deepEqual(electronIcebreakerMessages.map((m) => m && m.action), ['icebreaker_append_chat_message']);
    assert.equal(pet.localStorageWrites.length, 0);

    delete pet.win.nekoElectronIcebreakerBridge;
    pet.win.__appInterpageParts.postIcebreakerBridgeEvent('icebreaker_append_chat_message', {
        message: { id: 'ib-fallback-storage', role: 'assistant', blocks: [{ type: 'text', text: 'via storage' }] },
    });
    assert.equal(pet.localStorageWrites.length, 1, 'must fall back to localStorage when both bus and bridge fail');
    pet.win.__appInterpageParts.nekoBroadcastChannel.postMessage = origPostMessage;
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
    const interpageDir = path.join(REPO_ROOT, 'static/app/app-interpage');
    for (const file of fs.readdirSync(interpageDir)) {
        if (!file.endsWith('.js')) continue;
        const src = fs.readFileSync(path.join(interpageDir, file), 'utf8');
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

    // Both templates load cross-window-bus.js BEFORE cross-window-chat-mirror.js and app-interpage/.
    const busTag = '<script src="/static/app/cross-window-bus.js?v={{ static_asset_version }}"></script>';
    const mirrorTag = '<script src="/static/app/cross-window-chat-mirror.js?v={{ static_asset_version }}"></script>';
    const interpageTag = '<script src="/static/app/app-interpage/bootstrap-resources-and-model-reload.js?v={{ static_asset_version }}"></script>';
    for (const tplName of ['templates/index.html', 'templates/chat.html']) {
        const tpl = fs.readFileSync(path.join(REPO_ROOT, tplName), 'utf8');
        assert.ok(tpl.includes(busTag), `${tplName} must load cross-window-bus.js`);
        assert.ok(tpl.indexOf(busTag) < tpl.indexOf(mirrorTag), `${tplName}: bus must load before chat-mirror`);
        assert.ok(tpl.indexOf(busTag) < tpl.indexOf(interpageTag), `${tplName}: bus must load before app-interpage`);
    }

    // pages_router.py registers cross-window-bus.js in _YUI_GUIDE_ASSET_VERSION_PATHS.
    const pagesRouter = fs.readFileSync(path.join(REPO_ROOT, 'main_routers/pages_router.py'), 'utf8');
    assert.ok(pagesRouter.includes('_PROJECT_ROOT / "static/app/cross-window-bus.js"'));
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
        peer.run(INTERPAGE_BOOTSTRAP_SRC, 'bootstrap-resources-and-model-reload.js');
        peer.run(INTERPAGE_BRIDGE_SRC, 'cross-window-broadcast-and-bridge.js');
        peer.win.__appInterpageParts.getCurrentLanlanName = () => 'Neko';
        peer.win.__appInterpageParts.isYuiGuideLifecycleStartAction = () => false;
        peer.win.__appInterpageParts.isYuiGuideLifecycleScopedAction = () => false;
        peer.win.__appInterpageParts.isYuiGuideMessageForCurrentLifecycle = () => true;
        peer.win.__appInterpageParts.resolveCanonicalYuiGuideBridgeRunId = () => '';
        peer.win.__appInterpageParts.clearYuiGuidePcOverlayBridgeState = () => {};
        peer.run(INTERPAGE_RELAY_SRC, 'guide-message-relay.js');
        peer.win.__appInterpageParts.nekoBroadcastChannel.onmessage = peer.win.__appInterpageParts.handleNekoBroadcastMessage;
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
    pet.win.__appInterpageParts.nekoBroadcastChannel.postMessage({
        action: 'yui_guide_append_chat_message',
        message: { id: 'tut-1', role: 'assistant', blocks: [{ type: 'text', text: 'initial' }] },
        timestamp: 1001,
    });
    pet.win.__appInterpageParts.nekoBroadcastChannel.postMessage({
        action: 'yui_guide_append_chat_message',
        message: { id: 'tut-2', role: 'assistant', blocks: [{ type: 'text', text: 'same-ms-second' }] },
        timestamp: 1001,
        bypassDedup: true,
    });
    pet.win.__appInterpageParts.nekoBroadcastChannel.postMessage({
        action: 'yui_guide_update_chat_message',
        messageId: 'tut-1',
        patch: {
            status: 'sent',
            actions: [{ id: 'act-1', label: 'Continue' }],
            blocks: [{ type: 'text', text: 'streamed-v1' }],
        },
        timestamp: 1002,
    });
    pet.win.__appInterpageParts.nekoBroadcastChannel.postMessage({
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
    full.win.__appInterpageParts.postYuiGuideMessageToPet('yui_guide_chat_ready');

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
    full.win.__appInterpageParts.clearYuiGuidePcOverlayBridgeState = () => {};
    pet.win.__appInterpageParts.postYuiGuideMessageToChat('yui_guide_tutorial_lifecycle_ended', { reason: 'done' });
    assert.equal(pet.win.__appInterpageParts.replayPendingYuiGuideChatMessages(), 0);
    pet.win.__appInterpageParts.postYuiGuideMessageToChat('yui_guide_append_chat_message', {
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
        peer.run(INTERPAGE_BOOTSTRAP_SRC, 'bootstrap-resources-and-model-reload.js');
        peer.run(INTERPAGE_BRIDGE_SRC, 'cross-window-broadcast-and-bridge.js');
        peer.win.__appInterpageParts.getCurrentLanlanName = () => 'Neko';
        peer.win.__appInterpageParts.isYuiGuideLifecycleStartAction = () => false;
        peer.win.__appInterpageParts.isYuiGuideLifecycleScopedAction = () => false;
        peer.win.__appInterpageParts.isYuiGuideMessageForCurrentLifecycle = () => true;
        peer.win.__appInterpageParts.resolveCanonicalYuiGuideBridgeRunId = () => '';
        peer.win.__appInterpageParts.clearYuiGuidePcOverlayBridgeState = () => {};
        peer.run(INTERPAGE_RELAY_SRC, 'guide-message-relay.js');
        peer.win.__appInterpageParts.nekoBroadcastChannel.onmessage = peer.win.__appInterpageParts.handleNekoBroadcastMessage;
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
    webChat.win.__appInterpageParts.nekoBroadcastChannel.addEventListener('message', (ev) => {
        if (ev.data && ev.data.action === 'avatar_capture_result') webResults.push(ev.data);
    });
    webChat.win.__appInterpageParts.nekoBroadcastChannel.postMessage({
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
        peer.run(INTERPAGE_BOOTSTRAP_SRC, 'bootstrap-resources-and-model-reload.js');
        peer.run(INTERPAGE_BRIDGE_SRC, 'cross-window-broadcast-and-bridge.js');
        peer.win.__appInterpageParts.getCurrentLanlanName = () => 'Neko';
        peer.win.__appInterpageParts.isYuiGuideLifecycleStartAction = () => false;
        peer.win.__appInterpageParts.isYuiGuideLifecycleScopedAction = () => false;
        peer.win.__appInterpageParts.isYuiGuideMessageForCurrentLifecycle = () => true;
        peer.win.__appInterpageParts.resolveCanonicalYuiGuideBridgeRunId = () => '';
        peer.win.__appInterpageParts.clearYuiGuidePcOverlayBridgeState = () => {};
        peer.run(INTERPAGE_RELAY_SRC, 'guide-message-relay.js');
        peer.win.__appInterpageParts.nekoBroadcastChannel.onmessage = peer.win.__appInterpageParts.handleNekoBroadcastMessage;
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
    ipcFull.win.__appInterpageParts.nekoBroadcastChannel.addEventListener('message', (ev) => {
        if (ev.data && ev.data.action === 'avatar_capture_result') ipcResults.push(ev.data);
    });
    ipcFull.win.__appInterpageParts.nekoBroadcastChannel.postMessage({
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
        peer.run(INTERPAGE_BOOTSTRAP_SRC, 'bootstrap-resources-and-model-reload.js');
        peer.run(INTERPAGE_BRIDGE_SRC, 'cross-window-broadcast-and-bridge.js');
        peer.win.__appInterpageParts.getCurrentLanlanName = () => 'Neko';
        peer.win.__appInterpageParts.isYuiGuideLifecycleStartAction = () => false;
        peer.win.__appInterpageParts.isYuiGuideLifecycleScopedAction = () => false;
        peer.win.__appInterpageParts.isYuiGuideMessageForCurrentLifecycle = () => true;
        peer.win.__appInterpageParts.resolveCanonicalYuiGuideBridgeRunId = () => '';
        peer.win.__appInterpageParts.clearYuiGuidePcOverlayBridgeState = () => {};
    }
    pet.run(INTERPAGE_RELAY_SRC, 'guide-message-relay.js');
    pet.win.__appInterpageParts.nekoBroadcastChannel.onmessage = pet.win.__appInterpageParts.handleNekoBroadcastMessage;

    // 1. Pet appends at t=0, updates at t=59s and t=125s (well past legacy 60s TTL).
    pet.win.__appInterpageParts.nekoBroadcastChannel.postMessage({
        action: 'yui_guide_append_chat_message',
        message: { id: 'tut-long-1', role: 'assistant', text: 'initial', status: 'streaming' },
        timestamp: fakeNow,
    });
    fakeNow += 59_000;
    pet.win.__appInterpageParts.nekoBroadcastChannel.postMessage({
        action: 'yui_guide_update_chat_message',
        messageId: 'tut-long-1',
        patch: { text: 'updated-at-59s' },
        timestamp: fakeNow,
    });
    fakeNow += 66_000; // t = 125s (> 60s since append!)
    pet.win.__appInterpageParts.nekoBroadcastChannel.postMessage({
        action: 'yui_guide_update_chat_message',
        messageId: 'tut-long-1',
        patch: { status: 'done' },
        timestamp: fakeNow,
    });

    // 2. Chat window mounts at t=180s (3 minutes after append) WITHOUT reactChatWindowHost ready yet.
    fakeNow += 55_000;
    const fastTimers = [];
    chat.win.__appInterpageParts.yuiGuideInterpageResources.setTimeout = (fn) => {
        fastTimers.push(fn);
        return fastTimers.length;
    };
    chat.run(INTERPAGE_RELAY_SRC, 'guide-message-relay.js');
    chat.win.__appInterpageParts.nekoBroadcastChannel.onmessage = chat.win.__appInterpageParts.handleNekoBroadcastMessage;

    // Trigger replay while reactChatWindowHost is absent; exhaust all 50 flush retries so batch drops.
    chat.win.__appInterpageParts.postYuiGuideMessageToPet('yui_guide_chat_ready');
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
    chat.win.__appInterpageParts.postYuiGuideMessageToPet('yui_guide_chat_ready');
    while (fastTimers.length > 0) fastTimers.shift()();
    assert.equal(chatAppends.length, 0, 'rejected append must not be counted as applied');

    // Second replay succeeds -> both append and merged patch (from t=59s + t=125s) arrive!
    fakeNow += 1_000;
    chat.win.__appInterpageParts.postYuiGuideMessageToPet('yui_guide_chat_ready');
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
    lateChat.run(INTERPAGE_BOOTSTRAP_SRC, 'bootstrap-resources-and-model-reload.js');
    lateChat.run(INTERPAGE_BRIDGE_SRC, 'cross-window-broadcast-and-bridge.js');
    lateChat.win.__appInterpageParts.getCurrentLanlanName = () => 'Neko';
    lateChat.win.__appInterpageParts.isYuiGuideLifecycleStartAction = () => false;
    lateChat.win.__appInterpageParts.isYuiGuideLifecycleScopedAction = () => false;
    lateChat.win.__appInterpageParts.isYuiGuideMessageForCurrentLifecycle = () => true;
    lateChat.win.__appInterpageParts.resolveCanonicalYuiGuideBridgeRunId = () => '';
    lateChat.win.__appInterpageParts.clearYuiGuidePcOverlayBridgeState = () => {};
    lateChat.run(INTERPAGE_RELAY_SRC, 'guide-message-relay.js');
    lateChat.win.__appInterpageParts.nekoBroadcastChannel.onmessage = lateChat.win.__appInterpageParts.handleNekoBroadcastMessage;
    lateChat.win.__appInterpageParts.postYuiGuideMessageToPet('yui_guide_chat_ready');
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
    chat.run(INTERPAGE_BOOTSTRAP_SRC, 'bootstrap-resources-and-model-reload.js');
    chat.run(INTERPAGE_BRIDGE_SRC, 'cross-window-broadcast-and-bridge.js');
    chat.win.__appInterpageParts.getCurrentLanlanName = () => 'Neko';
    const retryCallbacks = [];
    chat.win.__appInterpageParts.yuiGuideInterpageResources.setTimeout = (fn) => {
        retryCallbacks.push(fn);
        return retryCallbacks.length;
    };
    chat.win.__appInterpageParts.yuiGuideInterpageResources.clearTimeout = () => {};
    chat.run(INTERPAGE_RELAY_SRC, 'guide-message-relay.js');

    chat.win.__appInterpageParts.postIdleChatCompactSurfaceState({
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
