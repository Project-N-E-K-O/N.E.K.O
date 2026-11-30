const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');
const root = path.resolve(__dirname, '../..');
const UID_A = 'a'.repeat(32);
const UID_B = 'b'.repeat(32);

function deferred() {
    let resolve, reject;
    const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
    return { promise, resolve, reject };
}

function harness() {
    const listeners = new Map();
    const timers = new Map();
    let timerId = 0;
    const window = {
        appState: { incomingAudioEpoch: 0 },
        lanlan_config: { lanlan_name: 'A', model_type: 'live2d' },
        location: { pathname: '/chat' },
        invalidatePendingMusicSearch() {},
        connectWebSocket() {},
        showStatusToast() {},
        addEventListener(type, listener) {
            if (!listeners.has(type)) listeners.set(type, []);
            listeners.get(type).push(listener);
        },
        removeEventListener(type, listener) {
            listeners.set(type, (listeners.get(type) || []).filter(value => value !== listener));
        },
        dispatchEvent(event) {
            for (const listener of listeners.get(event.type) || []) listener(event);
        }
    };
    const document = {
        readyState: 'loading',
        body: { classList: { add() {} } },
        getElementById() { return null; },
        querySelectorAll() { return []; },
        addEventListener() {}
    };
    const context = vm.createContext({
        window, document, console: { log() {}, info() {}, warn() {}, error() {} },
        Event: class { constructor(type) { this.type = type; } },
        CustomEvent: class { constructor(type, options = {}) { this.type = type; this.detail = options.detail; } },
        WebSocket: { OPEN: 1, CLOSING: 2, CLOSED: 3 },
        setTimeout(callback, delay) {
            const id = ++timerId;
            if (delay === 100) queueMicrotask(callback);
            else timers.set(id, { callback, delay });
            return id;
        },
        clearTimeout(id) { timers.delete(id); },
        clearInterval() {},
        cancelAnimationFrame() {},
        fetch: async () => ({ ok: true, json: async () => ({ '猫娘': {
            A: { model_type: 'live2d', _reserved: { character_uid: UID_A } },
            B: { model_type: 'live2d', _reserved: { character_uid: UID_B } }
        } }) })
    });
    return {
        window, context, listeners, timers,
        load(relative) { vm.runInContext(fs.readFileSync(path.join(root, relative), 'utf8'), context, { filename: relative }); }
    };
}

function avatarCalls(h) {
    const calls = [];
    h.window.appChatAvatarState = {
        beginCharacterSwitch(id) { calls.push(['begin', id]); },
        commitCharacterSwitch(id, identity) { calls.push(['commit', id, { ...identity }]); },
        rollbackCharacterSwitch(id) { calls.push(['rollback', id]); }
    };
    return calls;
}

for (const action of ['cancel', 'replace']) {
    test('real editor ' + action + ' retires a save awaiting credentials', async () => {
        const h = harness(); const headers = deferred(); const writes = [];
        h.context.AbortController = AbortController;
        h.context.FormData = FormData;
        h.context.Blob = Blob;
        h.window.crypto = { randomUUID: () => 'review-operation' };
        h.window.setTimeout = setTimeout; h.window.clearTimeout = clearTimeout;
        h.window.nekoLocalMutationSecurity = { getMutationHeaders: () => headers.promise };
        h.window.appChatAvatar = {
            refreshDisplayedAvatar() {}, cancelModelPreviewCapture() {}, closeUploadCropper() {},
            openUploadCropper: async () => ({ cropRect: { size: 1 } }),
            normalizeUploadCrop: async () => 'data:image/png;base64,YQ=='
        };
        h.window.appChatAvatarImage = {
            decodeFile: async () => ({ url: 'blob:review', width: 1, height: 1, release() {} }),
            pngBlob: () => new Blob(['png'])
        };
        h.context.fetch = async (_url, options) => {
            if (options.method) writes.push(options.method);
            return { ok: true, json: async () => ({
                character_uid: UID_A, revision: '0', data_url: null,
                limits: { normalized_size: 320, normalized_max_bytes: 1048576 }
            }) };
        };
        h.load('static/app/app-chat-avatar-state.js');
        h.load('static/app/app-chat-avatar-editor.js');
        await h.window.appChatAvatarState.setIdentity({ uid: UID_A });
        const editor = h.window.appChatAvatarEditor;
        await editor.chooseFile(new Blob(['first']));
        const saving = editor.save();
        if (action === 'cancel') editor.cancel();
        else await editor.chooseFile(new Blob(['replacement']));
        headers.resolve({}); await saving;
        assert.deepEqual(writes, []);
        assert.equal(editor.getState().ready, action === 'replace');
        assert.equal(h.window.appChatAvatarState.getRecord().revision, '0');
    });
}

test('same-model character switch commits authoritative UID after switch succeeds', async () => {
    const h = harness(); const calls = avatarCalls(h);
    h.load('static/app/app-character.js');
    await h.window.handleCatgirlSwitch('B', 'A');
    assert.deepEqual(calls, [['begin', 1], ['commit', 1, { uid: UID_B, name: 'B' }]]);
    assert.equal(h.window.lanlan_config.lanlan_name, 'B');
});

test('failed role fetch restores previous avatar ownership', async () => {
    const h = harness(); const calls = avatarCalls(h);
    h.context.fetch = async () => { throw new Error('offline'); };
    h.load('static/app/app-character.js');
    await h.window.handleCatgirlSwitch('B', 'A');
    assert.deepEqual(calls, [['begin', 1], ['rollback', 1]]);
    assert.equal(h.window.lanlan_config.lanlan_name, 'A');
});

test('watchdog retires pending switch and late response cannot reclaim avatar identity', async () => {
    const h = harness(); const calls = avatarCalls(h); const pending = deferred();
    h.context.fetch = () => pending.promise;
    h.load('static/app/app-character.js');
    const first = h.window.handleCatgirlSwitch('B', 'A');
    const watchdog = [...h.timers.values()].find(timer => timer.delay === 45000);
    assert.ok(watchdog); watchdog.callback();
    assert.deepEqual(calls, [['begin', 1], ['rollback', 1]]);
    h.context.fetch = async () => ({ ok: true, json: async () => ({ '猫娘': {
        B: { model_type: 'live2d', _reserved: { character_uid: UID_B } }
    } }) });
    await h.window.handleCatgirlSwitch('B', 'A');
    pending.resolve({ ok: true, json: async () => { throw new Error('stale body must not be consumed'); } });
    await first;
    assert.deepEqual(calls, [['begin', 1], ['rollback', 1], ['begin', 2], ['commit', 2, { uid: UID_B, name: 'B' }]]);
});



test('same-current VRM event recovers when the configured VRM instance is missing', async () => {
    const h = harness(); const calls = avatarCalls(h);
    h.window.location.pathname = '/';
    h.window.lanlan_config = {
        lanlan_name: 'A',
        model_type: 'live3d',
        live3d_sub_type: 'vrm'
    };
    h.window.vrmManager = { currentModel: null };
    h.context.fetch = async () => { throw new Error('stop after dedupe gate'); };
    h.load('static/app/app-character.js');

    await h.window.handleCatgirlSwitch('A', 'B');

    assert.deepEqual(calls, [
        ['begin', 1],
        ['rollback', 1]
    ], 'missing VRM must bypass same-current dedupe and enter recovery flow');
});

test('same-current VRM event remains deduped when the VRM instance is healthy', async () => {
    const h = harness(); const calls = avatarCalls(h);
    h.window.location.pathname = '/';
    h.window.lanlan_config = {
        lanlan_name: 'A',
        model_type: 'live3d',
        live3d_sub_type: 'vrm'
    };
    h.window.vrmManager = { currentModel: { vrm: {} } };
    h.load('static/app/app-character.js');

    await h.window.handleCatgirlSwitch('A', 'B');

    assert.deepEqual(calls, [], 'healthy VRM duplicate must keep BC/WS dedupe behavior');
});

test('rapid switch back queues latest target and force-reloads it after the in-flight switch fails', async () => {
    const h = harness(); const calls = avatarCalls(h); const firstFetch = deferred();
    let fetchCount = 0;
    h.context.fetch = async () => {
        fetchCount += 1;
        if (fetchCount === 1) return firstFetch.promise;
        return { ok: true, json: async () => ({ '猫娘': {
            A: { model_type: 'live2d', _reserved: { character_uid: UID_A } },
            B: { model_type: 'live2d', _reserved: { character_uid: UID_B } }
        } }) };
    };
    h.load('static/app/app-character.js');

    const first = h.window.handleCatgirlSwitch('B', 'A');
    await Promise.resolve();
    assert.equal(h.window.appState.isSwitchingCatgirl, true);

    await h.window.handleCatgirlSwitch('A', 'B');
    assert.equal(h.window.appState._pendingCatgirlSwitch?.newCatgirl, 'A');
    assert.equal(h.window.appState._pendingCatgirlSwitch?.oldCatgirl, 'B');

    firstFetch.reject(new Error('B model/config unavailable'));
    await first;
    await new Promise(resolve => setImmediate(resolve));
    await new Promise(resolve => setImmediate(resolve));

    assert.ok(fetchCount >= 2, 'queued switch-back must replay instead of being dropped');
    assert.equal(h.window.lanlan_config.lanlan_name, 'A');
    assert.equal(h.window.appState.isSwitchingCatgirl, false);
    assert.equal(h.window.appState._pendingCatgirlSwitch, null);
    assert.deepEqual(calls, [
        ['begin', 1],
        ['rollback', 1],
        ['begin', 2],
        ['commit', 2, { uid: UID_A, name: 'A' }]
    ]);
});

test('older switch revision cannot overwrite a newer pending target while a switch is active', async () => {
    const h = harness(); const firstFetch = deferred();
    let fetchCount = 0;
    h.context.fetch = async () => {
        fetchCount += 1;
        if (fetchCount === 1) return firstFetch.promise;
        return { ok: true, json: async () => ({ ['\u732b\u5a18']: {
            A: { model_type: 'live2d', _reserved: { character_uid: UID_A } },
            B: { model_type: 'live2d', _reserved: { character_uid: UID_B } }
        } }) };
    };
    h.load('static/app/app-character.js');

    const first = h.window.handleCatgirlSwitch('B', 'A', { switchRevision: 100 });
    await Promise.resolve();
    await h.window.handleCatgirlSwitch('A', 'B', { switchRevision: 101 });
    assert.equal(h.window.appState._pendingCatgirlSwitch?.newCatgirl, 'A');
    assert.equal(h.window.appState._pendingCatgirlSwitch?.switchRevision, 101);

    await h.window.handleCatgirlSwitch('B', 'A', { switchRevision: 100 });
    assert.equal(h.window.appState._pendingCatgirlSwitch?.newCatgirl, 'A',
        'late older server commit must not replace newer A intent');
    assert.equal(h.window.appState._pendingCatgirlSwitch?.switchRevision, 101);

    firstFetch.reject(new Error('B load failed'));
    await first;
    await new Promise(resolve => setImmediate(resolve));
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(h.window.lanlan_config.lanlan_name, 'A');
});

test('older switch revision stays ignored after a newer BC-only switch has completed', async () => {
    const h = harness(); const calls = avatarCalls(h);
    h.load('static/app/app-character.js');

    await h.window.handleCatgirlSwitch('B', 'A', { switchRevision: 200 });
    await h.window.handleCatgirlSwitch('A', 'B', { switchRevision: 201 });
    await h.window.handleCatgirlSwitch('B', 'A', { switchRevision: 200 });

    assert.equal(h.window.lanlan_config.lanlan_name, 'A');
    assert.deepEqual(calls, [
        ['begin', 1], ['commit', 1, { uid: UID_B, name: 'B' }],
        ['begin', 2], ['commit', 2, { uid: UID_A, name: 'A' }]
    ], 'late response-derived BC for revision 200 must not undo revision 201');
});

test('same revision duplicate queued during an active attempt becomes retry only if that attempt fails', async () => {
    const h = harness(); const calls = avatarCalls(h); const firstFetch = deferred();
    let fetchCount = 0;
    h.context.fetch = async () => {
        fetchCount += 1;
        if (fetchCount === 1) return firstFetch.promise;
        return { ok: true, json: async () => ({ ['\u732b\u5a18']: {
            A: { model_type: 'live2d', _reserved: { character_uid: UID_A } },
            B: { model_type: 'live2d', _reserved: { character_uid: UID_B } }
        } }) };
    };
    h.load('static/app/app-character.js');

    const first = h.window.handleCatgirlSwitch('B', 'A', { switchRevision: 250 });
    await Promise.resolve();
    await h.window.handleCatgirlSwitch('B', 'A', { switchRevision: 250 });
    assert.equal(h.window.appState._pendingCatgirlSwitch?.newCatgirl, 'B');
    assert.equal(h.window.appState._pendingCatgirlSwitch?.switchRevision, 250);

    firstFetch.reject(new Error('first B attempt failed'));
    await first;
    await new Promise(resolve => setImmediate(resolve));
    await new Promise(resolve => setImmediate(resolve));

    assert.equal(h.window.lanlan_config.lanlan_name, 'B');
    assert.deepEqual(calls, [
        ['begin', 1], ['rollback', 1],
        ['begin', 2], ['commit', 2, { uid: UID_B, name: 'B' }]
    ]);
});

test('same switch revision may retry after its previous frontend attempt failed', async () => {
    const h = harness(); const calls = avatarCalls(h);
    let failOnce = true;
    h.context.fetch = async () => {
        if (failOnce) {
            failOnce = false;
            throw new Error('temporary frontend config read failure');
        }
        return { ok: true, json: async () => ({ ['\u732b\u5a18']: {
            A: { model_type: 'live2d', _reserved: { character_uid: UID_A } },
            B: { model_type: 'live2d', _reserved: { character_uid: UID_B } }
        } }) };
    };
    h.load('static/app/app-character.js');

    await h.window.handleCatgirlSwitch('B', 'A', { switchRevision: 300 });
    assert.equal(h.window.lanlan_config.lanlan_name, 'A');
    await h.window.handleCatgirlSwitch('B', 'A', { switchRevision: 300 });

    assert.equal(h.window.lanlan_config.lanlan_name, 'B');
    assert.deepEqual(calls, [
        ['begin', 1], ['rollback', 1],
        ['begin', 2], ['commit', 2, { uid: UID_B, name: 'B' }]
    ], 'same authoritative revision remains a valid recovery after a failed frontend attempt');
});

test('latest intent matching a successful in-flight target cancels an older pending target without replay', async () => {
    const h = harness(); const calls = avatarCalls(h); const audioClear = deferred();
    h.window.clearAudioQueue = () => audioClear.promise;
    h.load('static/app/app-character.js');

    const first = h.window.handleCatgirlSwitch('B', 'A');
    await Promise.resolve();
    await Promise.resolve();
    assert.equal(h.window.appState.isSwitchingCatgirl, true);

    await h.window.handleCatgirlSwitch('C', 'B');
    assert.equal(h.window.appState._pendingCatgirlSwitch?.newCatgirl, 'C');
    await h.window.handleCatgirlSwitch('B', 'C');
    assert.equal(h.window.appState._pendingCatgirlSwitch?.newCatgirl, 'B');

    audioClear.resolve();
    await first;
    await new Promise(resolve => setImmediate(resolve));

    assert.equal(h.window.lanlan_config.lanlan_name, 'B');
    assert.equal(h.window.appState._pendingCatgirlSwitch, null);
    assert.deepEqual(calls, [
        ['begin', 1],
        ['commit', 1, { uid: UID_B, name: 'B' }]
    ], 'successful in-flight B already satisfies the latest B intent without a second attempt');
});

test('legacy receipt cannot replace a newer versioned pending target', async () => {
    const h = harness(); const firstFetch = deferred();
    let fetchCount = 0;
    h.context.fetch = async () => {
        fetchCount += 1;
        if (fetchCount === 1) return firstFetch.promise;
        return { ok: true, json: async () => ({ ['\u732b\u5a18']: {
            A: { model_type: 'live2d', _reserved: { character_uid: UID_A } },
            B: { model_type: 'live2d', _reserved: { character_uid: UID_B } }
        } }) };
    };
    h.load('static/app/app-character.js');

    const first = h.window.handleCatgirlSwitch('B', 'A', { switchRevision: 11 });
    await Promise.resolve();
    await h.window.handleCatgirlSwitch('A', 'B', { switchRevision: 12 });
    assert.deepEqual(
        [h.window.appState._pendingCatgirlSwitch?.newCatgirl, h.window.appState._pendingCatgirlSwitch?.switchRevision],
        ['A', 12]
    );

    await h.window.handleCatgirlSwitch('B', 'A');
    assert.deepEqual(
        [h.window.appState._pendingCatgirlSwitch?.newCatgirl, h.window.appState._pendingCatgirlSwitch?.switchRevision],
        ['A', 12],
        'an unversioned compatibility receipt must not downgrade the queued committed intent'
    );

    firstFetch.reject(new Error('B load failed'));
    await first;
    await new Promise(resolve => setImmediate(resolve));
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(h.window.lanlan_config.lanlan_name, 'A');
});

test('BroadcastChannel dedupe distinguishes same-millisecond character commits by switch revision', async () => {
    const h = harness(); const forwarded = [];
    h.window.handleCatgirlSwitch = (next, previous, options) => {
        forwarded.push([next, previous, options?.switchRevision || 0]);
    };
    h.load('static/app/app-interpage/bootstrap-resources-and-model-reload.js');
    Object.assign(h.window.__appInterpageParts, {
        isIcebreakerBridgeAction: () => false,
        shouldBypassYuiGuideMessageDedup: () => false,
        isYuiGuideLifecycleStartAction: () => false,
        isYuiGuideLifecycleScopedAction: () => false,
        isYuiGuideMessageForCurrentLifecycle: () => true,
        isYuiGuidePcOverlayRunEnded: () => false,
        clearYuiGuidePcOverlayBridgeState() {},
        isHighVolumeBroadcastChannelAction: () => false,
        drainPendingYuiGuideChatBridgeQueue() {}
    });
    h.context.BroadcastChannel = class {
        constructor(name) { this.name = name; }
        postMessage() {}
        close() {}
    };
    h.load('static/app/app-interpage/guide-message-relay.js');

    const parts = h.window.__appInterpageParts;
    const timestamp = 1700000000000;
    await parts.handleNekoBroadcastMessage({ data: {
        action: 'catgirl_switched', new_catgirl: 'B', old_catgirl: 'A',
        switch_revision: 600, timestamp
    } });
    await parts.handleNekoBroadcastMessage({ data: {
        action: 'catgirl_switched', new_catgirl: 'C', old_catgirl: 'B',
        switch_revision: 601, timestamp
    } });
    assert.deepEqual(forwarded, [
        ['B', 'A', 600],
        ['C', 'B', 601]
    ], 'distinct revisions sharing one millisecond must both pass; duplicate revision must be absorbed');
});

test('BroadcastChannel catgirl_switched forwards same-name targets to the central switch handler', async () => {
    const h = harness(); const forwarded = [];
    h.window.handleCatgirlSwitch = (next, previous, options) => forwarded.push([next, previous, options?.switchRevision || 0]);
    h.window.__appInterpageParts = {
        isIcebreakerBridgeAction: () => false,
        shouldBypassYuiGuideMessageDedup: () => false,
        isDuplicateMessage: () => false,
        isYuiGuideLifecycleStartAction: () => false,
        isYuiGuideLifecycleScopedAction: () => false,
        isYuiGuideMessageForCurrentLifecycle: () => true,
        isYuiGuidePcOverlayRunEnded: () => false,
        clearYuiGuidePcOverlayBridgeState() {},
        isHighVolumeBroadcastChannelAction: () => false,
        drainPendingYuiGuideChatBridgeQueue() {}
    };
    h.context.BroadcastChannel = class {
        constructor(name) { this.name = name; }
        postMessage() {}
        close() {}
    };
    h.load('static/app/app-interpage/guide-message-relay.js');

    const parts = h.window.__appInterpageParts;
    await parts.handleNekoBroadcastMessage({ data: {
        action: 'catgirl_switched',
        new_catgirl: 'A',
        old_catgirl: 'B',
        switch_revision: 400,
        timestamp: Date.now()
    } });

    h.window.lanlan_config.lanlan_name = 'B';
    await parts.handleNekoBroadcastMessage({ data: {
        action: 'catgirl_switched', new_catgirl: 'C', old_catgirl: 'B', switch_revision: 401, timestamp: Date.now() + 1
    } });
    await parts.handleNekoBroadcastMessage({ data: {
        action: 'catgirl_switched', new_catgirl: 'B', old_catgirl: 'C', switch_revision: 402, timestamp: Date.now() + 2
    } });

    assert.deepEqual(forwarded, [['A', 'B', 400], ['C', 'B', 401], ['B', 'C', 402]],
        'BC must forward same-name recovery and latest-target cancellation events to central arbitration');
});

test('WebSocket catgirl_switched forwards authoritative switch revision', () => {
    const h = harness(); const forwarded = [];
    h.window.t = key => key;
    h.window.location.protocol = 'http:'; h.window.location.host = 'fixture.test';
    h.window.appConst = { HEARTBEAT_INTERVAL: 30000 };
    h.window.handleCatgirlSwitch = (next, previous, options) => {
        forwarded.push([next, previous, options?.switchRevision || 0]);
    };
    h.context.Blob = Blob;
    h.context.WebSocket = class {
        static OPEN = 1; static CLOSING = 2; static CLOSED = 3;
        constructor(url) { this.url = url; this.readyState = 0; }
        send() {}
        close() { this.readyState = 3; }
    };
    h.load('static/app/app-websocket.js');
    h.window.connectWebSocket();
    h.window.appState.socket.onmessage({ data: JSON.stringify({
        type: 'catgirl_switched', new_catgirl: 'B', old_catgirl: 'A', switch_revision: 500
    }) });
    assert.deepEqual(forwarded, [['B', 'A', 500]]);
});

for (const pathname of ['/chat', '/chat/', '/chat_full', '/chat_full/']) {
    test(`${pathname} repeated same-current VRM WebSocket notifications stay deduped without model-side effects`, async () => {
        const h = harness(); const calls = avatarCalls(h);
        h.window.location.pathname = pathname;
        h.window.location.protocol = 'http:';
        h.window.location.host = 'fixture.test';
        h.window.t = key => key;
        h.window.appConst = { HEARTBEAT_INTERVAL: 30000 };
        h.window.lanlan_config = {
            lanlan_name: 'A',
            model_type: 'live3d',
            live3d_sub_type: 'vrm'
        };
        h.window.vrmManager = undefined;
        let clearCount = 0;
        h.window.clearAudioQueue = async () => { clearCount += 1; };
        h.context.Blob = Blob;
        let socketCount = 0;
        h.context.WebSocket = class {
            static OPEN = 1; static CLOSING = 2; static CLOSED = 3;
            constructor(url) { this.url = url; this.readyState = 0; socketCount += 1; }
            send() {}
            close() { this.readyState = 3; }
        };

        h.load('static/app/app-character.js');
        h.load('static/app/app-websocket.js');
        h.window.connectWebSocket();
        const socket = h.window.appState.socket;
        const initialSocketCount = socketCount;
        const message = JSON.stringify({ type: 'catgirl_switched', new_catgirl: 'A', old_catgirl: 'B' });
        socket.onmessage({ data: message });
        socket.onmessage({ data: message });
        await new Promise(resolve => setImmediate(resolve));

        assert.deepEqual(calls, [], 'chat-only surfaces must not interpret absent VRM runtime as model loss');
        assert.equal(clearCount, 0, 'same-current WS notifications must not clear chat audio on chat-only surfaces');
        assert.equal(socketCount, initialSocketCount, 'same-current WS notifications must not reconnect on chat-only surfaces');
    });
}

test('character-card switch producer republishes the backend switch revision to local and BC paths', () => {
    const source = fs.readFileSync(path.join(root,
        'static/js/character_card_manager/card-form-and-actions.js'), 'utf8');
    assert.match(source, /const switchRevision = Number\.isSafeInteger\(result\.switch_revision\)/);
    assert.match(source, /handleCatgirlSwitch\(targetName, oldCatgirl, \{ switchRevision \}\)/);
    assert.match(source, /_broadcastCatgirlSwitched\(targetName, oldCatgirl, switchRevision\)/);
    assert.match(source, /message\.switch_revision = switchRevision/);
});

test('display update refreshes existing assistant avatars without changing user messages', () => {
    const h = harness(); const updates = [];
    let current = 'data:image/png;base64,CUSTOM';
    h.window.appChatAvatar = { getCurrentAvatarDataUrl: () => current };
    h.window.reactChatWindowHost = {
        getState: () => ({ messages: [{ id: 'assistant', role: 'assistant' }, { id: 'user', role: 'user' }] }),
        updateMessage: (id, patch) => updates.push([id, { ...patch }])
    };
    h.load('static/app/app-chat-adapter.js');
    h.window.dispatchEvent({ type: 'chat-avatar-display-updated' });
    assert.equal(updates.length, 1);
    assert.equal(updates[0][0], 'assistant');
    assert.equal(updates[0][1].avatarUrl, current);
    current = '';
    h.window.dispatchEvent({ type: 'chat-avatar-display-updated' });
    assert.equal(updates[1][1].avatarUrl, undefined);
});

for (const pathname of ['/chat', '/chat_full']) {
    for (const scenario of ['matching portrait', 'different model', 'custom avatar']) {
        test(pathname + ': late named model lookup updates an existing reply only for a newly visible portrait (' + scenario + ')', async () => {
            const h = harness(); const config = deferred(); const writes = []; const updates = [];
            h.window.location.pathname = pathname;
            h.window.__NEKO_MULTI_WINDOW__ = true;
            h.window.lanlan_config.switch_revision = 90;
            const stored = 'data:image/png;base64,U1RPUkVE';
            const custom = scenario === 'custom avatar' ? 'data:image/png;base64,Q1VTVE9N' : '';
            h.window.appChatAvatarState = { getDataUrl: () => custom };
            const storageValue = JSON.stringify({
                dataUrl: stored, modelType: 'live2d', capturedAt: 1,
                cacheKey: scenario === 'different model' ? 'live2d:/other.json' : 'live2d:/current.json'
            });
            h.context.localStorage = {
                getItem: name => name === 'neko_avatar:A' ? storageValue : null,
                setItem(...args) { writes.push(args); }
            };
            h.context.fetch = async (url, options) => {
                assert.equal(url, '/api/config/page_config?lanlan_name=A');
                assert.equal(options.cache, 'no-store');
                return { ok: true, json: () => config.promise };
            };
            h.load('static/app/app-chat-avatar.js');
            const avatar = h.window.appChatAvatar;
            h.load('static/app/app-chat-adapter.js');
            const messages = [];
            h.window.reactChatWindowHost = {
                getState: () => ({ messages }),
                updateMessage(id, patch) {
                    updates.push(id);
                    Object.assign(messages.find(message => message.id === id), patch);
                }
            };
            const resolution = avatar.onCharacterScopeCommitted('A', 90, true);
            messages.push({ id: 'reply', role: 'assistant', avatarUrl: avatar.getCurrentAvatarDataUrl() || undefined });
            messages.push({ id: 'user', role: 'user', avatarUrl: custom || undefined });
            assert.equal(messages[0].avatarUrl, custom || undefined);
            assert.equal(avatar.hasCurrentModelAvatar(), false);
            config.resolve({ success: true, lanlan_name: 'A', model_type: 'live2d', model_path: '/current.json' });
            await resolution;
            assert.equal(avatar.hasCurrentModelAvatar(), scenario !== 'different model');
            assert.deepEqual(updates, scenario === 'matching portrait' ? ['reply'] : []);
            assert.equal(messages[0].avatarUrl, scenario === 'matching portrait' ? stored : (custom || undefined));
            assert.equal(messages[1].avatarUrl, custom || undefined);
            assert.deepEqual(writes, []);
        });
    }
}

test('restore leaves no custom image behind as an assistant message fallback', () => {
    const custom = 'data:image/png;base64,CUSTOM';
    let display = custom; let model = '';
    const I = { _sortKeySeq: 0, state: { messages: [] }, renderWindow() {} };
    const window = {
        __appReactChatWindowParts: I,
        appState: {},
        appChatAvatarState: { isCustomDataUrl: url => url === custom },
        appChatAvatar: { getCurrentAvatarDataUrl: () => display, getModelAvatarDataUrl: () => model }
    };
    vm.runInContext(fs.readFileSync(path.join(root, 'static/app/app-react-chat-window/geometry-and-messages.js'), 'utf8'),
        vm.createContext({ window, console, Date, setTimeout() {}, clearTimeout() {} }));
    // Created while the custom avatar shows and no model capture exists yet.
    const created = I.normalizeMessage({ id: 'assistant', role: 'assistant', avatarUrl: custom }, 1);
    I.state.messages = [created, I.normalizeMessage({ id: 'user', role: 'user', avatarUrl: custom }, 2)];
    assert.equal(I.state.messages[0].avatarUrl, custom);

    display = '';
    I.refreshAssistantAvatarUrls();
    assert.equal(I.state.messages[0].avatarUrl, undefined);
    assert.equal(I.state.messages[1].avatarUrl, custom, 'user messages are left alone');
    // The adapter's own refresh patches avatarUrl through updateMessage's normalizer.
    assert.equal(I.normalizeMessage(Object.assign({}, created, { avatarUrl: undefined }), 1).avatarUrl, undefined);

    // A model capture that existed at creation is what the message falls back to instead.
    model = 'data:image/png;base64,MODEL'; display = custom;
    const withModel = I.normalizeMessage({ id: 'later', role: 'assistant', avatarUrl: custom }, 3);
    assert.equal(withModel.baseAvatarUrl, model);
    display = '';
    I.state.messages = [withModel];
    I.refreshAssistantAvatarUrls();
    assert.equal(I.state.messages[0].avatarUrl, model);
});

test('direct model capture fallback broadcasts only model preview cache', () => {
    const h = harness(); const events = [];
    h.window.__NEKO_MULTI_WINDOW__ = true;
    h.window.__nekoRequestAvatarPreview = () => { throw new Error('cache should avoid IPC'); };
    // The Electron chat window renders no model: its only model avatar is the one injected over IPC.
    h.window.appChatAvatar = {
        getCurrentAvatarDataUrl: () => 'data:image/png;base64,CUSTOM',
        getCachedPreview: () => null,
        getModelAvatarDataUrl: () => 'data:image/png;base64,MODEL'
    };
    const parts = h.window.__appReactChatWindowParts = {
        showToast() {}, getI18nText: (_, fallback) => fallback, dispatchHostEvent() {}
    };
    h.window.addEventListener('chat-avatar-preview-updated', event => events.push(event.detail));
    h.load('static/app/app-react-chat-window/message-bundle-actions-and-prompts.js');
    parts.handleAvatarGeneratorClick();
    assert.equal(events.length, 1);
    assert.equal(events[0].dataUrl, 'data:image/png;base64,MODEL');
});


test('raw socket invalidation is independent of assistant stream gating and ignores retired sockets', () => {
    const h = harness(); const changes = [];
    h.window.t = key => key;
    h.window.location.protocol = 'http:'; h.window.location.host = 'fixture.test';
    h.window.appConst = { HEARTBEAT_INTERVAL: 30000 };
    h.window.appChatAvatarState = { onBackendChanged: message => changes.push({ ...message }) };
    h.window.appState.suppressAssistantStreamUntilNextSession = true;
    h.context.Blob = Blob;
    h.context.WebSocket = class {
        static OPEN = 1; static CLOSING = 2; static CLOSED = 3;
        constructor(url) { this.url = url; this.readyState = 0; }
        send() {}
        close() { this.readyState = 3; }
    };
    h.load('static/app/app-websocket.js');
    h.window.connectWebSocket();
    const original = h.window.appState.socket;
    const message = { type: 'chat_avatar_changed', character_uid: UID_A, revision: 'rev1' };
    original.onmessage({ data: JSON.stringify(message) });
    assert.deepEqual(changes, [message]);
    h.window.connectWebSocket();
    original.onmessage({ data: JSON.stringify({ ...message, revision: 'stale' }) });
    assert.equal(changes.length, 1);
    h.window.appState.socket.onmessage({ data: JSON.stringify({ ...message, revision: 'rev2' }) });
    assert.equal(changes[1].revision, 'rev2');
});


test('session-end suppression still renders authenticated visit assistant messages', () => {
    const h = harness(); const appended = [];
    h.window.t = key => key;
    h.window.location.protocol = 'http:'; h.window.location.host = 'fixture.test';
    h.window.appConst = { HEARTBEAT_INTERVAL: 30000 };
    h.window.appState.suppressAssistantStreamUntilNextSession = true;
    h.window.appendMessage = (text, role, isNewMessage) => {
        appended.push({ text, role, isNewMessage });
        return true;
    };
    h.context.Blob = Blob;
    h.context.WebSocket = class {
        static OPEN = 1; static CLOSING = 2; static CLOSED = 3;
        constructor(url) { this.url = url; this.readyState = 0; }
        send() {}
        close() { this.readyState = 3; }
    };
    h.load('static/app/app-websocket.js');
    h.window.connectWebSocket();
    const socket = h.window.appState.socket;
    const send = response => socket.onmessage({ data: JSON.stringify(response) });
    const visitResponse = (kind, text) => ({
        type: 'gemini_response', text, isNewMessage: true,
        turn_id: `${kind}:visit-1`, request_id: `${kind}:visit-1`,
        metadata: {
            source: 'neko_visit', kind, session_id: 'visit-1',
            mirror: { kind, session_id: 'visit-1', event: { memory_enabled: false } }
        }
    });

    send({ type: 'gemini_response', text: '迟到的普通回复', isNewMessage: true });
    send(visitResponse('visit_line', '迟到的串门过程台词'));
    send({ ...visitResponse('visit_ritual', '伪造的不完整身份'), metadata: {
        source: 'neko_visit', kind: 'visit_ritual', session_id: 'visit-1',
        mirror: { kind: 'visit_ritual', session_id: 'another-visit' }
    } });
    assert.deepEqual(appended.map(item => item.text), ['迟到的串门过程台词']);

    send(visitResponse('visit_direct_invite_question', '要去串门吗？'));
    send(visitResponse('visit_ritual', '我回来啦。'));
    send(visitResponse('visit_debrief', '这次串门很开心。'));
    assert.deepEqual(appended.map(item => item.text), [
        '迟到的串门过程台词', '要去串门吗？', '我回来啦。', '这次串门很开心。'
    ]);
    assert.ok(appended.every(item => item.role === 'gemini' && item.isNewMessage === true));
    assert.equal(h.window.appState.suppressAssistantStreamUntilNextSession, true,
        'allowing homecoming messages must not reopen the ended voice session');
});


test('socket reopen re-reads persistent avatars after missed notifications', async () => {
    const h = harness(); const reasons = [];
    h.window.t = key => key;
    h.window.location.protocol = 'http:'; h.window.location.host = 'fixture.test';
    h.window.appConst = { HEARTBEAT_INTERVAL: 30000 };
    h.window.appChatAvatarState = { refresh: reason => {
        reasons.push(reason);
        return reasons.length === 1 ? Promise.reject(new Error('read unavailable')) : Promise.resolve();
    } };
    h.context.setInterval = () => 42;
    h.context.navigator = {};
    h.context.Blob = Blob;
    h.context.WebSocket = class {
        static OPEN = 1; static CLOSING = 2; static CLOSED = 3;
        constructor(url) { this.url = url; this.readyState = 0; }
        send() {}
        close() { this.readyState = 3; }
    };
    h.load('static/app/app-websocket.js');
    h.window.connectWebSocket();
    const original = h.window.appState.socket;
    original.readyState = 1;
    original.onopen();
    original.readyState = 3;
    h.window.connectWebSocket();
    const reopened = h.window.appState.socket;
    reopened.readyState = 1;
    reopened.onopen();
    original.onopen();
    await new Promise(setImmediate);
    assert.deepEqual(reasons, ['reconnect', 'reconnect']);
});


test('postcommit UI failure cannot roll back character and avatar ownership', async () => {
    const h = harness(); const calls = avatarCalls(h);
    h.window.showStatusToast = message => { if (message.startsWith('已切换到')) throw new Error('toast unavailable'); };
    h.load('static/app/app-character.js');
    await h.window.handleCatgirlSwitch('B', 'A');
    assert.deepEqual(calls, [['begin', 1], ['commit', 1, { uid: UID_B, name: 'B' }]]);
    assert.equal(h.window.lanlan_config.lanlan_name, 'B');
});


test('late switch failure restores character name before publishing rollback avatar', async () => {
    const h = harness(); const calls = avatarCalls(h);
    const rollback = h.window.appChatAvatarState.rollbackCharacterSwitch;
    h.window.appChatAvatarState.rollbackCharacterSwitch = id => {
        assert.equal(h.window.lanlan_config.lanlan_name, 'A');
        rollback(id);
    };
    h.window.connectWebSocket = () => {
        assert.equal(h.window.lanlan_config.lanlan_name, 'B');
        throw new Error('reconnect failed');
    };
    h.load('static/app/app-character.js');
    await h.window.handleCatgirlSwitch('B', 'A');
    assert.deepEqual(calls, [['begin', 1], ['rollback', 1]]);
    assert.equal(h.window.lanlan_config.lanlan_name, 'A');
});

function popupHarness() {
    const h = harness();
    const elements = new Map();
    for (const id of ['chat-avatar-upload', 'chat-avatar-file-input', 'chat-avatar-save', 'chat-avatar-cancel-edit',
        'chat-avatar-restore', 'chat-avatar-custom-status', 'chatAvatarPreviewRefreshButton']) {
        elements.set(id, { hidden: false, disabled: false, textContent: '', focus() {}, click() {}, addEventListener() {} });
    }
    h.window.appState.dom = {
        chatAvatarPreviewImage: { hidden: true, removeAttribute(key) { delete this[key]; } },
        chatAvatarPreviewImageShell: { classList: { add() {}, remove() {} } },
        chatAvatarPreviewPlaceholder: { hidden: false },
        chatAvatarPreviewNote: { textContent: '', hidden: false },
        chatAvatarPreviewStatus: { textContent: '' }
    };
    h.context.document.getElementById = id => elements.get(id);
    h.context.Blob = Blob;
    h.window.safeT = key => key;
    h.window.avatarPortrait = { capture: async () => { throw new Error('model render unavailable'); } };
    let custom = '';
    const identity = { uid: UID_A, identityEpoch: 1 };
    h.window.appChatAvatarState = {
        getDataUrl: () => custom,
        getIdentity: () => identity,
        getRecord: () => ({ revision: '0', data_url: custom || null }),
        getError: () => null,
        refresh: async () => null,
        getLimits: () => ({ normalized_size: 320, normalized_max_bytes: 1048576 }),
        isCurrent: () => true,
        cancelEdit() {},
        captureEdit: () => ({ ...identity, operationId: 'edit', baseRevision: '0' }),
        save: async () => { throw new Error('disk full'); }
    };
    h.load('static/app/app-chat-avatar.js');
    return { ...h, elements, dom: h.window.appState.dom, setCustom(value) { custom = value; } };
}

test('custom popup hides model errors and restores their latest status after clearing the override', async () => {
    const h = popupHarness(); const core = h.window.appChatAvatar;
    await core.showPopup();
    assert.equal(h.dom.chatAvatarPreviewNote.textContent, 'model render unavailable');
    assert.equal(h.dom.chatAvatarPreviewStatus.textContent, 'chat.avatarPreviewFailed');
    h.setCustom('data:image/png;base64,CUSTOM'); core.refreshDisplayedAvatar();
    assert.equal(h.dom.chatAvatarPreviewImage.src, 'data:image/png;base64,CUSTOM');
    assert.equal(h.dom.chatAvatarPreviewNote.hidden, true);
    assert.equal(h.dom.chatAvatarPreviewStatus.textContent, 'chatAvatar.custom.custom');
    await core.showPopup(null, { forceRefresh: true });
    assert.equal(h.dom.chatAvatarPreviewNote.hidden, true);
    assert.equal(h.dom.chatAvatarPreviewStatus.textContent, 'chatAvatar.custom.custom');
    h.setCustom(''); core.refreshDisplayedAvatar();
    assert.equal(h.dom.chatAvatarPreviewNote.hidden, false);
    assert.equal(h.dom.chatAvatarPreviewNote.textContent, 'model render unavailable');
    assert.equal(h.dom.chatAvatarPreviewStatus.textContent, 'chat.avatarPreviewFailed');
});

test('candidate popup suppresses model notes but keeps backend save errors and restores model status on cancel', async () => {
    const h = popupHarness(); const core = h.window.appChatAvatar;
    await core.showPopup();
    h.window.appChatAvatarImage = {
        decodeFile: async () => ({ url: 'blob:source', width: 32, height: 32, release() {} }),
        pngBlob: () => new Blob(['png'])
    };
    core.openUploadCropper = async () => ({ cropRect: { x: 0, y: 0, size: 32 } });
    core.normalizeUploadCrop = async () => 'data:image/png;base64,CANDIDATE';
    h.load('static/app/app-chat-avatar-editor.js');
    const editor = h.window.appChatAvatarEditor; editor.initialize();
    await editor.chooseFile(new Blob(['source']));
    assert.equal(h.dom.chatAvatarPreviewNote.hidden, true);
    assert.equal(h.dom.chatAvatarPreviewStatus.textContent, 'chatAvatar.custom.ready');
    await editor.save();
    assert.equal(h.elements.get('chat-avatar-custom-status').textContent, 'chatAvatar.custom.saveFailed');
    assert.equal(h.elements.get('chat-avatar-custom-status').hidden, false);
    assert.equal(h.dom.chatAvatarPreviewImage.src, 'data:image/png;base64,CANDIDATE');
    assert.equal(h.dom.chatAvatarPreviewNote.hidden, true);
    editor.cancel();
    assert.equal(h.dom.chatAvatarPreviewNote.hidden, false);
    assert.equal(h.dom.chatAvatarPreviewNote.textContent, 'model render unavailable');
    assert.equal(h.dom.chatAvatarPreviewStatus.textContent, 'chat.avatarPreviewFailed');
});

test('model IPC feedback preserves custom title and becomes visible after restore', async () => {
    const h = popupHarness(); const core = h.window.appChatAvatar;
    await core.showPopup();
    h.setCustom('data:image/png;base64,CUSTOM'); core.refreshDisplayedAvatar();
    delete h.window.avatarPortrait;
    h.dom.chatAvatarPreviewCard = { hidden: false };
    core.setExternalAvatar('data:image/png;base64,MODEL', 'vrm');
    assert.equal(h.dom.chatAvatarPreviewImage.src, 'data:image/png;base64,CUSTOM');
    assert.equal(h.dom.chatAvatarPreviewNote.hidden, true);
    assert.equal(h.dom.chatAvatarPreviewStatus.textContent, 'chatAvatar.custom.custom');
    h.setCustom(''); core.refreshDisplayedAvatar();
    assert.equal(h.dom.chatAvatarPreviewImage.src, 'data:image/png;base64,MODEL');
    assert.equal(h.dom.chatAvatarPreviewNote.hidden, false);
    assert.equal(h.dom.chatAvatarPreviewNote.textContent, 'chat.avatarPreviewReadyHint');
    assert.equal(h.dom.chatAvatarPreviewStatus.textContent, 'chat.avatarPreviewReady · VRM');
});

test('upload crop title remains temporary and cancel restores the model failure snapshot', async () => {
    const h = popupHarness(); const core = h.window.appChatAvatar;
    await core.showPopup();
    function element() {
        return {
            style: {}, offsetWidth: 200, offsetHeight: 40, hidden: false,
            classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
            addEventListener() {}, removeEventListener() {}, setAttribute() {}, removeAttribute() {}, contains: () => false
        };
    }
    const controls = element(); const popup = element(); popup.querySelector = () => controls;
    h.dom.chatAvatarPreviewCard = popup;
    for (const id of ['avatar-cropper-wrap', 'avatar-cropper-img', 'avatar-cropper-mask', 'avatar-cropper-box',
        'avatar-cropper-retake', 'avatar-cropper-cancel', 'avatar-cropper-save']) h.elements.set(id, element());
    h.context.document.removeEventListener = () => {};
    h.context.requestAnimationFrame = () => 1;
    h.window.innerWidth = 1024; h.window.innerHeight = 768;
    let editing = true;
    h.window.appChatAvatarEditor = { getState: () => ({ editing }), getCandidateDataUrl: () => '' };
    const cropping = core.openUploadCropper({ url: 'blob:upload', width: 32, height: 32 });
    assert.equal(h.dom.chatAvatarPreviewStatus.textContent, 'chat.avatarCropperTitle');
    core.closeUploadCropper();
    assert.equal(await cropping, null);
    editing = false; core.refreshDisplayedAvatar();
    assert.equal(h.dom.chatAvatarPreviewNote.hidden, false);
    assert.equal(h.dom.chatAvatarPreviewNote.textContent, 'model render unavailable');
    assert.equal(h.dom.chatAvatarPreviewStatus.textContent, 'chat.avatarPreviewFailed');
});

const MODEL_AVATAR = 'data:image/png;base64,MODEL';

function captureHarness() {
    const h = popupHarness(); const capture = deferred();
    h.window.cubism4Model = 'model-a';
    h.window.avatarPortrait = { capture: () => capture.promise };
    // A silent background capture, as scheduled after a model loads.
    const running = h.window.appChatAvatar.showPopup(null, { showCard: false, silent: true, forceRefresh: true });
    async function finish() {
        capture.resolve({ dataUrl: MODEL_AVATAR, modelType: 'live2d' });
        await running;
    }
    return { ...h, core: h.window.appChatAvatar, finish };
}

test('closing the popup lets a running model capture finish and cache', async () => {
    const h = captureHarness();
    h.dom.chatAvatarPreviewCard = { hidden: true };
    h.core.hidePopup();
    await h.finish();
    assert.equal(h.core.getModelAvatarDataUrl(), MODEL_AVATAR);
});

test('identity changes close a cropper but keep the running model capture', async () => {
    const h = captureHarness();
    h.load('static/app/app-chat-avatar-editor.js'); h.window.appChatAvatarEditor.initialize();
    let closed = 0; const close = h.core.closeUploadCropper;
    h.core.closeUploadCropper = () => { ++closed; close(); };
    for (const reason of ['switch-start', 'identity', 'switch-rollback']) {
        h.window.dispatchEvent({ type: 'chat-avatar-display-updated', detail: { reason } });
    }
    assert.equal(closed, 3);
    await h.finish();
    assert.equal(h.core.getModelAvatarDataUrl(), MODEL_AVATAR);
});

test('a model capture retired for a custom upload is captured again silently', async () => {
    const h = captureHarness();
    const autoCaptures = () => [...h.timers.values()].filter(timer => timer.delay === 180).length;
    const before = autoCaptures();
    h.core.cancelModelPreviewCapture();
    assert.equal(autoCaptures(), before + 1);
    await h.finish();
    assert.equal(h.core.getModelAvatarDataUrl(), '', 'the retired result itself is never cached');
    h.core.cancelModelPreviewCapture();
    assert.equal(autoCaptures(), before + 1, 'nothing to recapture when no capture was running');
});

test('opening the popup re-reads the avatar record, whether or not the last read failed', async () => {
    const h = popupHarness(); const reads = [];
    let error = { code: 'chat_avatar_network_error' };
    Object.assign(h.window.appChatAvatarState, {
        getError: () => error,
        refresh: reason => { reads.push(reason); return Promise.reject(new Error('offline')); }
    });
    h.setCustom('data:image/png;base64,CUSTOM');
    await h.window.appChatAvatar.showPopup();
    assert.deepEqual(reads, ['popup-open']);
    // An uncertain save whose confirmation read succeeded with the old revision leaves no error.
    error = null;
    await h.window.appChatAvatar.showPopup();
    assert.deepEqual(reads, ['popup-open', 'popup-open']);
    await h.window.appChatAvatar.showPopup(null, { showCard: false, silent: true });
    assert.deepEqual(reads, ['popup-open', 'popup-open'], 'background captures do not read');
});

test('Escape closes the popup but only keeps a key aimed at it from other handlers', () => {
    const h = popupHarness(); const keydown = [];
    const inside = { id: 'inside' }; const outside = { id: 'outside' };
    const popup = { hidden: false, contains: node => node === inside, classList: { add() {}, remove() {}, contains() { return false; } },
        addEventListener() {}, removeEventListener() {} };
    const stub = () => ({ hidden: false, disabled: false, addEventListener() {}, classList: { add() {}, remove() {} } });
    const dom = new Map([['chat-avatar-preview-popup', popup], ['chatAvatarPreviewRefreshButton', stub()],
        ['chatAvatarPreviewCloseButton', stub()]]);
    h.context.document.getElementById = id => dom.get(id) || h.elements.get(id);
    h.context.document.addEventListener = (type, listener) => { if (type === 'keydown') keydown.push(listener); };
    h.context.document.activeElement = outside;
    h.window.appChatAvatarState.initialize = () => {};
    h.window.setTimeout = h.context.setTimeout; h.window.clearTimeout = h.context.clearTimeout;
    h.window.appChatAvatar.init();
    assert.equal(keydown.length, 1);
    const press = target => {
        const event = { key: 'Escape', target, prevented: false, stopped: false,
            preventDefault() { this.prevented = true; }, stopImmediatePropagation() { this.stopped = true; } };
        popup.hidden = false;
        keydown[0](event);
        return event;
    };
    const aimed = press(inside);
    assert.equal(aimed.prevented, true); assert.equal(aimed.stopped, true);
    const elsewhere = press(outside);
    assert.equal(elsewhere.prevented, true); assert.equal(elsewhere.stopped, false);
    h.context.document.activeElement = inside;
    assert.equal(press(outside).stopped, true, 'focus inside the popup also counts');
});

test('a background model capture keeps the upload cropper title and its status shows afterwards', async () => {
    const h = popupHarness(); const core = h.window.appChatAvatar; const capture = deferred();
    const node = () => ({
        hidden: false, disabled: false, style: {}, dataset: {},
        classList: { add() {}, remove() {}, contains() { return false; } },
        addEventListener() {}, removeEventListener() {}, setAttribute() {}, getAttribute() { return null; },
        querySelector() { return null; }, querySelectorAll() { return []; }, focus() {},
        getBoundingClientRect() { return { left: 0, top: 0, right: 100, bottom: 100, width: 100, height: 100 }; }
    });
    const cropperDom = new Map(['avatar-cropper-wrap', 'avatar-cropper-img', 'avatar-cropper-mask', 'avatar-cropper-box',
        'avatar-cropper-retake', 'avatar-cropper-cancel', 'avatar-cropper-save'].map(id => [id, node()]));
    h.context.document.getElementById = id => cropperDom.get(id) || h.elements.get(id);
    h.context.document.removeEventListener = () => {};
    h.dom.chatAvatarPreviewCard = node();
    h.window.requestAnimationFrame = h.context.requestAnimationFrame = () => 0;
    h.window.cubism4Model = 'model-a';
    h.window.avatarPortrait = { capture: () => capture.promise };

    const cropping = core.openUploadCropper({ url: 'blob:upload', width: 64, height: 64 });
    assert.equal(h.dom.chatAvatarPreviewStatus.textContent, 'chat.avatarCropperTitle');
    const running = core.showPopup(null, { showCard: false, silent: true, forceRefresh: true });
    assert.equal(h.dom.chatAvatarPreviewStatus.textContent, 'chat.avatarCropperTitle');
    capture.resolve({ dataUrl: MODEL_AVATAR, modelType: 'live2d' }); await running;
    assert.equal(h.dom.chatAvatarPreviewStatus.textContent, 'chat.avatarCropperTitle');
    assert.equal(core.getModelAvatarDataUrl(), MODEL_AVATAR);

    core.closeUploadCropper(); assert.equal(await cropping, null);
    core.refreshDisplayedAvatar();
    assert.match(h.dom.chatAvatarPreviewStatus.textContent, /^chat\.avatarPreviewReady/);
});

test('same-name backend re-selection retries the frontend rollback', async () => {
    const h = harness(), calls = avatarCalls(h), fetch = h.context.fetch;
    h.load('static/app/app-character.js');
    h.context.fetch = async () => { throw new Error('temporary role failure'); };
    await h.window.handleCatgirlSwitch('B', 'A', { switchRevision: 10 });
    assert.equal(h.window.lanlan_config.lanlan_name, 'A');
    h.context.fetch = fetch;
    await h.window.handleCatgirlSwitch('B', 'B', { switchRevision: 11 });
    await h.window.handleCatgirlSwitch('B', 'B', { switchRevision: 11 });
    assert.deepEqual(calls.map(c => c[0]), ['begin', 'rollback', 'begin', 'commit']);
    assert.equal(h.window.lanlan_config.lanlan_name, 'B');
});

test('retired websocket still forwards stamped character-switch control frames', () => {
    const h = harness(); const forwarded = [];
    h.window.t = key => key;
    h.window.location.protocol = 'http:'; h.window.location.host = 'fixture.test';
    h.window.appConst = { HEARTBEAT_INTERVAL: 30000 };
    h.window.handleCatgirlSwitch = (next, old, options) => {
        forwarded.push([next, old, options?.switchRevision || 0]);
    };
    h.context.Blob = Blob;
    h.context.WebSocket = class {
        static OPEN = 1; static CLOSING = 2; static CLOSED = 3;
        constructor(url) { this.url = url; this.readyState = 0; }
        send() {}
        close() { this.readyState = 3; }
    };
    h.load('static/app/app-websocket.js');
    h.window.connectWebSocket();
    const retired = h.window.appState.socket;
    h.window.connectWebSocket();

    retired.onmessage({ data: JSON.stringify({
        type: 'catgirl_switched', new_catgirl: 'C', old_catgirl: 'B', switch_revision: 77
    }) });
    retired.onmessage({ data: JSON.stringify({
        type: 'catgirl_switched', new_catgirl: 'D', old_catgirl: 'C'
    }) });

    assert.deepEqual(forwarded, [['C', 'B', 77]]);
});


// This suite is loaded by the existing pytest integration gate.
require("./chat_avatar_bc_scope.test.cjs");
require("./chat_avatar_follower_storage.test.cjs");

for (const outcome of ['save retake', 'save original', 'cancel', 'reload during encoding']) {
    test('Pet manual crop handles a model reload and ' + outcome, async () => {
        const h = popupHarness(), pet = h.window, core = pet.appChatAvatar;
        const first = 'data:image/png;base64,OLD', fresh = 'data:image/png;base64,NEW';
        const values = new Map([['neko_avatar:A', JSON.stringify({
            dataUrl:first, modelType:'live2d', cacheKey:'live2d:model-a',
        })]]);
        let input, captures = 0;
        const encode = deferred();
        const methods = {
            hidden:true, style:{}, classList:{add(){},remove(){},contains(){return false;}},
            querySelector:() => null, addEventListener(){}, focus(){},
        };
        function element() {
            const ls = new Map();
            return Object.assign({},methods,{
                style:{}, disabled:false, addEventListener(k,f) { ls.set(k,f); },
                removeEventListener(k) { ls.delete(k); }, setAttribute(){},
                click() { return ls.get('click')?.(); },
            });
        }
        const ids = ['chat-avatar-preview-popup','avatar-cropper-wrap','avatar-cropper-img','avatar-cropper-mask',
            'avatar-cropper-box','avatar-cropper-retake','avatar-cropper-cancel','avatar-cropper-save',
            'chat-avatar-preview-status','chat-avatar-preview-note','chat-avatar-preview-image',
            'chat-avatar-preview-image-shell','chat-avatar-preview-placeholder'];
        for (const id of ids) h.elements.set(id,element());
        h.elements.get('chat-avatar-preview-image').removeAttribute = () => {};
        h.context.document.removeEventListener = () => {};
        h.context.getComputedStyle = () => ({gap:'0'});
        h.context.localStorage = {
            getItem:k => values.get(k) ?? null, setItem:(k,v) => values.set(k,v), removeItem:k => values.delete(k),
        };
        h.context.Image = class {
            naturalWidth = 120;
            naturalHeight = 120;
            set src(value) {
                input = value;
                const duringSave = outcome === 'reload during encoding' && ++this.constructor.reads === 3;
                (duringSave ? encode.promise : Promise.resolve()).then(() => this.onload());
            }
            static reads = 0;
        };
        h.context.document.createElement = tag => {
            assert.equal(tag,'canvas');
            return {
                getContext:() => ({beginPath(){},roundRect(){},closePath(){},clip(){},fillRect(){},drawImage(){},moveTo(){},lineTo(){},arcTo(){},quadraticCurveTo(){}}),
                toDataURL:() => input + '-cropped',
            };
        };
        pet.location.pathname = '/';
        pet.innerWidth = 1024; pet.innerHeight = 768;
        pet.requestAnimationFrame = h.context.requestAnimationFrame = f => { f(); return 1; };
        pet.cubism4Model = 'model-a';
        pet.avatarPortrait.capture = async () => {
            const img = ++captures === 1 ? first : fresh;
            return {dataUrl:img,sourceDataUrl:img,modelType:'live2d'};
        };
        pet.appChatAvatarState.initialize = () => {};
        core.init();
        const startingTimers = [...h.timers.values()].filter(t => t.delay === 180).length;
        const showing = core.showPopup(null,{forceRefresh:true,manualCrop:true,showCard:false});
        await new Promise(setImmediate);
        assert.equal(h.dom.chatAvatarPreviewStatus.textContent,'chat.avatarCropperTitle');
        pet.dispatchEvent({type:'vrm-model-loaded'});
        if (outcome === 'save retake' || outcome === 'reload during encoding') {
            await h.elements.get('avatar-cropper-retake').click();
            assert.equal(h.elements.get('avatar-cropper-img').src,fresh);
        }
        h.elements.get(outcome === 'cancel' ? 'avatar-cropper-cancel' : 'avatar-cropper-save').click();
        if (outcome === 'reload during encoding') {
            await new Promise(setImmediate);
            pet.dispatchEvent({type:'vrm-model-loaded'});
            encode.resolve();
        }
        await showing;
        const disk = JSON.parse(values.get('neko_avatar:A'));
        const retryCount = [...h.timers.values()].filter(t => t.delay === 180).length - startingTimers;
        assert.equal(disk.dataUrl,outcome === 'save retake' ? fresh + '-cropped' : first);
        assert.equal(retryCount,outcome === 'cancel' ? 1 : 0,'cancel clears the cache and retries; saved portraits never need an extra capture');
        if (outcome === 'cancel') assert.equal(h.dom.chatAvatarPreviewNote.textContent,'chat.avatarPreviewCropCancelled');
    });
}
