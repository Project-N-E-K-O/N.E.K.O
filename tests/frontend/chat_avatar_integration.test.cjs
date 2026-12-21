const { initWebSocketInContext } = require('../support/websocket-source.cjs');
const { flatDomainScript } = require('../helpers/flat-domain-source.cjs');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');
const root = path.resolve(__dirname, '../..');
const { chatHostContext, runMigratedPartInContext } = require(path.join(root, 'static/app-part-test-utils.cjs'));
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
        WebSocket: { CONNECTING: 0, OPEN: 1, CLOSING: 2, CLOSED: 3 },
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
        load(relative) {
            const source = ['static/app/app-prompt-shared.js', 'static/app/app-character.js'].includes(relative) || /^static\/app\/app-chat-(?:avatar(?:-(?:image|state|editor))?|adapter)\.js$/.test(relative)
                ? flatDomainScript(relative)
                : fs.readFileSync(path.join(root, relative), 'utf8');
            vm.runInContext(source, context, { filename: relative });
        }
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

test('same-current receipt does not restart an active cold VRM load, but retries after it fails', async () => {
    const h = harness(), calls = avatarCalls(h);
    h.window.location.pathname = '/';
    h.window.lanlan_config = { lanlan_name: 'A', model_type: 'live3d', live3d_sub_type: 'vrm' };
    h.window.vrmManager = { currentModel: null, _isLoadingModel: true };
    h.context.fetch = async () => { throw new Error('stop after dedupe gate'); };
    h.load('static/app/app-character.js');
    await h.window.handleCatgirlSwitch('A', 'B', { switchRevision: 10 });
    assert.deepEqual(calls, []);
    h.window.vrmManager._isLoadingModel = false;
    await h.window.handleCatgirlSwitch('A', 'B', { switchRevision: 10 });
    assert.deepEqual(calls, [['begin', 1], ['rollback', 1]]);
});

for (const incoming of ['A', 'B']) {
    test('VRM startup awaiting metadata yields only to a different committed character: ' + incoming, async () => {
        const h = harness(), w = h.window, calls = avatarCalls(h), entered = deferred(), release = deferred();
        w.location.pathname = '/'; w.location.href = 'https://example.test/'; h.context.document.querySelector = () => null;
        h.context.requestAnimationFrame = () => 0; h.context.URL = URL; w.vrmModuleLoaded = true; w.VRMCore = {};
        w.lanlan_config = { lanlan_name: 'A', model_type: 'live3d', live3d_sub_type: 'vrm', switch_revision: 810 };
        w.vrmModel = '/static/vrm/A.vrm';
        const role = n => ({ model_type: 'live3d', live3d_sub_type: 'vrm', vrm: '/static/vrm/' + n + '.vrm',
            _reserved: { character_uid: n === 'A' ? UID_A : UID_B } });
        h.context.fetch = async url => {
            if (url.startsWith('/api/model/vrm/config')) { entered.resolve(); await release.promise; }
            return { ok: true, json: async () => url === '/api/characters' ? { '猫娘': { A: role('A'), B: role('B') } } : {} };
        };
        h.load('static/vrm/vrm-manager.js'); h.load('static/vrm/vrm-init.js');
        const manager = Object.create(w.VRMManager.prototype), loads = [];
        Object.assign(manager, { currentModel: null, _pendingModelLoadCount: 0, _activeLoadToken: 0,
            initThreeJS: async () => {}, pauseRendering() {}, resumeRendering() {}, cleanupUI() {},
            async _loadModelInternal(url, options, token) {
                loads.push(url.split('/').pop());
                if (this._isLoadTokenActive(token)) this.currentModel = { url, vrm: { name: loads.at(-1) } };
                return this.currentModel;
            } });
        w.vrmManager = manager; h.load('static/app/app-character.js');
        const boot = w.initVRMModel(); await entered.promise;
        await w.handleCatgirlSwitch(incoming, 'A', { switchRevision: incoming === 'A' ? 810 : 811 });
        release.resolve(); await boot;
        assert.deepEqual(loads, [incoming + '.vrm']);
        assert.equal(w.lanlan_config.lanlan_name, incoming);
        assert.equal(w.vrmManager.currentModel.vrm.name, incoming + '.vrm');
        assert.equal(calls.filter(c => c[0] === 'begin').length, incoming === 'A' ? 0 : 1);
    });
}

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

test('legacy receipt cannot replace a newer versioned pending target', async () => {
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
    assert.ok(calls.some(call => call[0] === 'commit' && call[2]?.name === 'A'),
        'the queued A/12 intent must actually replay and commit A');
});

test('owner replays a newer same-name revision queued after commit', {timeout:5000}, async () => {
    const h = harness(); const calls = avatarCalls(h); const unlock = deferred(), unlockEntered = deferred();
    h.window.location.pathname = '/';
    h.window.PNGTuberManager = function PNGTuberManager() {};
    h.window.loadPNGTuberAvatar = async () => {};
    h.context.fetch = async () => ({ ok: true, json: async () => ({ ['猫娘']: {
        A: { model_type: 'live2d', _reserved: { character_uid: UID_A } },
        B: { model_type: 'pngtuber', pngtuber: { idle_image: '/B.png' }, _reserved: { character_uid: UID_B } }
    } }) });
    h.window.unlockAchievement = async () => {
        unlockEntered.resolve();
        await unlock.promise;
    };
    h.load('static/app/app-character.js');

    const first = h.window.handleCatgirlSwitch('B', 'A', { switchRevision: 82 });
    await unlockEntered.promise;
    assert.deepEqual(calls.map(call => call[0]), ['begin', 'commit'], 'B/82 has crossed its real commit point');

    assert.equal(await h.window.handleCatgirlSwitch('B', 'B', { switchRevision: 83 }), false);
    assert.deepEqual(
        [h.window.appState._pendingCatgirlSwitch?.newCatgirl, h.window.appState._pendingCatgirlSwitch?.switchRevision],
        ['B', 83]
    );

    unlock.resolve();
    assert.equal(await first, false, 'B/82 committed but its caller is superseded by queued B/83');
    for (let turn = 0; turn < 12 && calls.filter(call => call[0] === 'commit').length < 2; turn++) {
        await new Promise(setImmediate);
    }

    assert.equal(h.window.lanlan_config.lanlan_name, 'B');
    assert.equal(h.window.appState._latestCatgirlSwitchRevision, 83);
    assert.deepEqual(calls.map(call => call[0]), ['begin', 'commit', 'begin', 'commit'],
        'B/83 must replay after B/82 commits instead of being deduped by name alone');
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

function loadSwitchRelay(h) {
    const bootstrapMod = runMigratedPartInContext(
        'static/app/app-interpage/bootstrap-resources-and-model-reload.js',
        h.context,
        { repoRoot: root }
    );
    const rt = bootstrapMod.createInterpageRuntime();
    bootstrapMod.initBootstrapResourcesAndModelReload(rt);
    Object.assign(rt, {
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
    const relayMod = runMigratedPartInContext(
        'static/app/app-interpage/guide-message-relay.js',
        h.context,
        { repoRoot: root }
    );
    relayMod.initGuideMessageRelay(rt);

    return rt.handleNekoBroadcastMessage;
}

test('BroadcastChannel forwards distinct commits even when they share a timestamp', async () => {
    const h = harness(); const forwarded = [];
    h.window.handleCatgirlSwitch = (next, previous, options) => {
        forwarded.push([next, previous, options?.switchRevision || 0]);
    };
    const deliver = loadSwitchRelay(h);
    const timestamp = 1700000000000;
    await deliver({ data: {
        action: 'catgirl_switched', new_catgirl: 'B', old_catgirl: 'A',
        switch_revision: 600, timestamp
    } });
    await deliver({ data: {
        action: 'catgirl_switched', new_catgirl: 'C', old_catgirl: 'B',
        switch_revision: 601, timestamp
    } });
    assert.deepEqual(forwarded, [
        ['B', 'A', 600],
        ['C', 'B', 601]
    ], 'distinct revisions sharing one millisecond must both pass');
});

test('page-config switch revision seeds central ordering before any live switch event', async () => {
    const h = harness(); const calls = avatarCalls(h);
    h.window.location.pathname = '/';
    h.window.lanlan_config = {
        lanlan_name: 'C', model_type: 'live2d', switch_revision: 701
    };
    h.load('static/app/app-character.js');

    await h.window.handleCatgirlSwitch('B', 'A', { switchRevision: 700 });

    assert.deepEqual(calls, [], 'new page snapshot must reject an older delayed switch before starting an attempt');
    assert.equal(h.window.lanlan_config.lanlan_name, 'C');
    assert.equal(h.window.appState._latestCatgirlSwitchRevision, 701);
});

function pinnedBoot(pathname, uid, profiles, snapshot) {
    const h = harness(), redirects = [], notices = [], reads = [];
    const search = '?lanlan_name=Old&pin_role=1&layout=compact' + (uid ? '&character_uid=' + uid : '');
    h.context.URLSearchParams = URLSearchParams;
    h.window.location = { pathname, search, hash: '#keep', replace(url) { redirects.push(url); } };
    h.window.document = h.context.document;
    h.window.document.documentElement = { dataset: { nekoRoleRuntime: '1' } };
    h.window.showAlert = async message => notices.push(message);
    h.window.t = key => key;
    h.context.fetch = async url => {
        reads.push(url);
        return { ok: true, json: async () => url === '/api/characters' ? { '猫娘': profiles } : snapshot };
    };
    h.load('static/js/index.js');
    return { ...h, redirects, notices, reads };
}

const oldOwner = { _reserved: { character_uid: UID_A } };
const newOwner = { _reserved: { character_uid: UID_B } };
const replacement = { success: true, lanlan_name: 'Old', character_uid: UID_B, model_type: 'live2d', model_path: '' };

for (const pathname of ['/', '/Old', '/chat', '/chat_full']) {
    test('pinned boot recovers a missed rename even when the old name was reused on ' + pathname, async () => {
        for (const snapshot of [replacement, { success: false }]) {
            const h = pinnedBoot(pathname, UID_A, { Old: newOwner, 'New + 猫': oldOwner }, snapshot);
            assert.equal(await h.window.startPageConfigLoad(), false);
            assert.equal(h.window.lanlan_config.lanlan_name, '');
            assert.equal(h.redirects.length, 1);
            const next = new URL(h.redirects[0], 'https://neko.invalid');
            assert.equal(next.pathname, pathname === '/Old' ? '/' : pathname);
            assert.equal(next.hash, '#keep');
            assert.deepEqual(Object.fromEntries(next.searchParams), {
                lanlan_name: 'New + 猫', pin_role: '1', layout: 'compact', character_uid: UID_A,
            });
        }
    });
}

test('unverified pinned links prompt for a fresh choice and never adopt a same-name replacement', async () => {
    for (const [uid, profiles] of [
        ['', { Old: newOwner }], ['bad', { Old: newOwner }], [UID_A, { Old: newOwner }],
        [UID_A, { A: oldOwner, B: oldOwner }],
    ]) {
        const h = pinnedBoot('/chat', uid, profiles, replacement);
        assert.equal(await h.window.startPageConfigLoad(), false);
        assert.equal(h.window.lanlan_config.lanlan_name, '');
        assert.equal(h.notices.length, 1);
        assert.notEqual(h.notices[0], 'character.pinnedRoleUnavailable', 'cold i18n must not show a raw key');
        assert.deepEqual(h.redirects, ['/character_card_manager']);
    }
});

test('a pinned page checks the snapshot UID before publishing even when desktop IPC sends the same name', async () => {
    const h = pinnedBoot('/chat', UID_A, { Old: newOwner }, replacement);
    h.window.__NEKO_MULTI_WINDOW__ = true;
    h.window.__nekoInjectedConfig = { lanlan_name: 'Old', switch_revision: 1 };
    assert.equal(await h.window.startPageConfigLoad(), false);
    assert.equal(h.window.lanlan_config.lanlan_name, '');
    assert.deepEqual(h.redirects, ['/character_card_manager']);
});

test('a late registry read cannot navigate after another socket replaced the rejected one', async () => {
    const h = pinnedBoot('/chat', UID_A, { New: oldOwner }, replacement);
    let current = true;
    const recovery = h.window.nekoWindowRole.recover(() => current);
    current = false;
    await recovery;
    assert.deepEqual(h.notices, []);
    assert.deepEqual(h.redirects, []);
});

async function firePinnedTimer(h, delay) {
    await new Promise(setImmediate);
    const timer = [...h.timers.entries()].find(([, value]) => value.delay === delay);
    assert.ok(timer, 'expected a pending timer at ' + delay);
    h.timers.delete(timer[0]);
    timer[1].callback();
}

for (const pathname of ['/chat', '/chat_full']) {
    test('pinned bootstrap reconnects after transient config failure past the UI deadline on ' + pathname, async () => {
        const h = pinnedBoot(pathname, UID_A, { Old: oldOwner }, { success: false });
        const w = h.window, sockets = [], snapshot = deferred();
        const fetch = h.context.fetch;
        let attempts = 0;
        h.context.fetch = async url => {
            if (url.startsWith('/api/config/page_config') && ++attempts > 1) return snapshot.promise;
            if (url === '/api/characters' && pathname === '/chat_full') throw new Error('registry busy');
            return fetch(url);
        };
        w.location.protocol = 'http:'; w.location.host = 'fixture.test';
        w.appConst = { HEARTBEAT_INTERVAL: 30000 };
        h.context.Blob = Blob;
        h.context.WebSocket = class {
            static OPEN = 1;
            constructor(url) { this.url = url; this.readyState = 0; sockets.push(url); }
            send() {}
        };
        initWebSocketInContext(h.context);
        const loading = w.startPageConfigLoad();
        assert.equal(w.startPageConfigLoad(), loading);
        await firePinnedTimer(h, 600);
        // app.ts initializes the socket once after 3s even if the retry is still pending.
        await new Promise(setImmediate);
        assert.equal(attempts, 2);
        w.connectWebSocket();
        assert.deepEqual(sockets, []);
        const concurrent = w.reloadPageConfig();
        snapshot.resolve({ ok: true, json: async () => ({ ...replacement, character_uid: UID_A }) });
        assert.equal(await loading, true);
        assert.equal(await concurrent, true);
        assert.equal(await w.pageConfigReady, true);
        assert.equal(attempts, 2);
        await firePinnedTimer(h, 750);
        assert.equal(sockets.length, 1);
        assert.equal(new URL(sockets[0]).pathname, '/ws/Old');
        assert.equal(new URL(sockets[0]).searchParams.get('character_uid'), UID_A);
        assert.deepEqual(h.redirects, []);
    });
}

test('pinned bootstrap stops waiting for a socket on a permanent read error or pending reselection', async () => {
    const failed = pinnedBoot('/chat', UID_A, {}, replacement);
    failed.context.fetch = async () => ({ ok: false, status: 404 });
    assert.equal(await failed.window.startPageConfigLoad(), false);
    assert.equal(failed.window.lanlan_config.lanlan_name, '');
    assert.equal(failed.window.__nekoPageModelConfigPending, null);

    const missing = pinnedBoot('/chat', UID_A, { Old: newOwner }, replacement);
    const alert = deferred();
    missing.window.showAlert = () => alert.promise;
    const loading = missing.window.startPageConfigLoad();
    await new Promise(setImmediate);
    assert.equal(missing.window.nekoWindowRole.leaving, true);
    assert.equal(missing.window.lanlan_config.lanlan_name, '');
    alert.resolve();
    assert.equal(await loading, false);
    assert.deepEqual(missing.redirects, ['/character_card_manager']);
});

test('pinned bootstrap stops at the existing retry limit and never publishes a conflicting UID', async () => {
    const h = pinnedBoot('/chat_full', UID_A, { Old: oldOwner }, replacement);
    const loading = h.window.startPageConfigLoad();
    for (const delay of [600, 1200, 1800, 2400, 3000, 3600]) {
        await firePinnedTimer(h, delay);
        assert.ok(!h.window.lanlan_config.lanlan_name);
    }
    assert.equal(await loading, false);
    assert.equal(h.window.lanlan_config.lanlan_name, '');
    assert.equal(h.window.__nekoPageModelConfigPending, null);
    assert.equal(h.reads.filter(url => url.startsWith('/api/config/page_config')).length, 7);
    assert.deepEqual(h.redirects, []);
});

test('a matching pinned snapshot needs no extra registry read on the ordinary path', async () => {
    const h = pinnedBoot('/', UID_B, { Old: newOwner }, replacement);
    assert.equal(await h.window.startPageConfigLoad(), true);
    assert.equal(h.window.lanlan_config.lanlan_name, 'Old');
    assert.equal(h.reads.length, 1);
    assert.deepEqual(h.redirects, []);
});

test('page bootstrap retains the authoritative positive switch revision from page_config', async () => {
    const h = harness(); h.context.URLSearchParams = URLSearchParams;
    h.context.fetch = async () => ({ json: async () => ({
        success: true, lanlan_name: 'A', switch_revision: 701, model_type: 'live2d'
    }) });
    h.load('static/js/index.js');
    assert.equal(await h.window.startPageConfigLoad(), true);
    assert.equal(h.window.lanlan_config.switch_revision, 701);
});

test('BroadcastChannel catgirl_switched forwards same-name targets to the central switch handler', async () => {
    const h = harness(); const forwarded = [];
    h.window.handleCatgirlSwitch = (next, previous, options) => forwarded.push([next, previous, options?.switchRevision || 0]);
    const parts = {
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
    const relayMod = runMigratedPartInContext(
        'static/app/app-interpage/guide-message-relay.js',
        h.context,
        { repoRoot: root }
    );
    relayMod.initGuideMessageRelay(parts);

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
    initWebSocketInContext(h.context);
    h.window.connectWebSocket();
    h.window.appState.socket.onmessage({ data: JSON.stringify({
        type: 'catgirl_switched', new_catgirl: 'B', old_catgirl: 'A', switch_revision: 500
    }) });
    assert.deepEqual(forwarded, [['B', 'A', 500]]);
});

test('WS-only newer B-to-B notification reaches a frontend still on A before delayed A-to-B', async () => {
    const h = harness(), w = h.window, calls = avatarCalls(h);
    w.location.protocol = 'http:'; w.location.host = 'fixture.test';
    w.t = key => key; w.appConst = { HEARTBEAT_INTERVAL: 30000 };
    h.context.Blob = Blob;
    h.context.WebSocket = class {
        static OPEN = 1; static CLOSING = 2; static CLOSED = 3;
        constructor(url) { this.url = url; this.readyState = 0; }
        send() {}
        close() { this.readyState = 3; }
    };
    h.load('static/app/app-character.js'); initWebSocketInContext(h.context);
    w.connectWebSocket();
    const original = w.appState.socket;
    const receipt = (socket, previous, revision) => socket.onmessage({ data: JSON.stringify({
        type: 'catgirl_switched', new_catgirl: 'B', old_catgirl: previous, switch_revision: revision,
    }) });
    receipt(original, 'B', 101); receipt(original, 'A', 100);
    await new Promise(setImmediate);
    receipt(w.appState.socket, 'B', 101);
    await new Promise(setImmediate);
    assert.deepEqual(calls.map(c => c[0]), ['begin', 'commit']);
    assert.equal(w.lanlan_config.lanlan_name, 'B');
    assert.equal(w.lanlan_config.switch_revision, 101);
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
        initWebSocketInContext(h.context);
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
        appState: {},
        appChatAvatarState: { isCustomDataUrl: url => url === custom },
        appChatAvatar: { getCurrentAvatarDataUrl: () => display, getModelAvatarDataUrl: () => model }
    };
    const { runMigratedPartInContext } = require(path.join(root, 'static/app-part-test-utils.cjs'));
    const sandbox = vm.createContext({ window, console, Date, setTimeout() {}, clearTimeout() {} });
    chatHostContext(sandbox, I);
    runMigratedPartInContext(
        'static/app/app-react-chat-window/geometry-and-messages.js',
        sandbox,
        { repoRoot: root },
    ).initGeometryAndMessages();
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

test('every line of the user shows the avatar from My Profile and follows its changes', () => {
    let current = null; let renders = 0;
    const I = { _sortKeySeq: 0, state: { messages: [] }, renderWindow() { renders += 1; } };
    const window = { appState: {}, appUserAvatar: { getUrl: () => current } };
    const { runMigratedPartInContext } = require(path.join(root, 'static/app-part-test-utils.cjs'));
    const sandbox = vm.createContext({ window, console, Date, setTimeout() {}, clearTimeout() {} });
    chatHostContext(sandbox, I);
    runMigratedPartInContext('static/app/app-react-chat-window/geometry-and-messages.js', sandbox, { repoRoot: root })
        .initGeometryAndMessages();
    const add = (id, role, avatarUrl) => I.state.messages.push(I.normalizeMessage({ id, role, avatarUrl }, I.state.messages.length));

    // Before the avatar is known a line keeps what it came with.
    add('mirrored', 'user', '/from-another-window.webp');
    add('mine', 'user');
    add('hers', 'assistant', '/her.png');
    add('guest', 'tool', '/guest.png');
    const shown = () => I.state.messages.map(message => message.avatarUrl);
    assert.deepEqual(shown(), ['/from-another-window.webp', undefined, '/her.png', '/guest.png']);

    current = '/static/assets/user-avatars/cartoon-boy.webp';
    I.refreshUserAvatarUrls();
    assert.deepEqual(shown(), [current, current, '/her.png', '/guest.png']);
    assert.equal(renders, 1);
    I.refreshUserAvatarUrls();
    assert.equal(renders, 1, 'nothing changed, nothing is drawn again');

    // The local cat chat keeps its lines elsewhere; a render rebuilds them with the new picture.
    const lines = I.state.messages;
    I.state.messages = [];
    I.refreshUserAvatarUrls();
    assert.equal(renders, 1, 'an empty chat has nothing to draw');
    I.getCatLocalDisplayMessages = () => [{ id: 'cat-local-1', role: 'user' }];
    I.refreshUserAvatarUrls();
    assert.equal(renders, 2);
    I.getCatLocalDisplayMessages = () => [];
    I.state.messages = lines;

    // Unset and unknowable: every line goes back to the letter, the mirrored one included.
    current = '';
    I.refreshUserAvatarUrls();
    assert.deepEqual(shown(), [undefined, undefined, '/her.png', '/guest.png']);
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
    const parts = {
        showToast() {}, getI18nText: (_, fallback) => fallback, dispatchHostEvent() {}
    };
    h.window.addEventListener('chat-avatar-preview-updated', event => events.push(event.detail));
    const { runMigratedPartInContext } = require(path.join(root, 'static/app-part-test-utils.cjs'));
    chatHostContext(h.context, parts);
    runMigratedPartInContext(
        'static/app/app-react-chat-window/message-bundle-actions-and-prompts.js',
        h.context,
        { repoRoot: root },
    ).initMessageBundleActionsAndPrompts();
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
    initWebSocketInContext(h.context);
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
    initWebSocketInContext(h.context);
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
    assert.ok(appended.every(item => item.role === 'assistant' && item.isNewMessage === true));
    assert.equal(h.window.appState.suppressAssistantStreamUntilNextSession, true,
        'allowing homecoming messages must not reopen the ended voice session');
});


test('assistant_response and the historical gemini_response share one reply handler', () => {
    const h = harness(); const appended = [];
    h.window.t = key => key;
    h.window.location.protocol = 'http:'; h.window.location.host = 'fixture.test';
    h.window.appConst = { HEARTBEAT_INTERVAL: 30000 };
    h.window.appendMessage = (text, role, isNewMessage, options) => {
        appended.push({ text, role, isNewMessage, turnId: options && options.turn_id });
        return true;
    };
    h.context.Blob = Blob;
    h.context.WebSocket = class {
        static OPEN = 1; static CLOSING = 2; static CLOSED = 3;
        constructor(url) { this.url = url; this.readyState = 0; }
        send() {}
        close() { this.readyState = 3; }
    };
    initWebSocketInContext(h.context);
    h.window.connectWebSocket();
    const socket = h.window.appState.socket;
    const send = response => socket.onmessage({ data: JSON.stringify(response) });

    send({ type: 'gemini_response', text: '旧名第一句', isNewMessage: true, turn_id: 'turn-old', ui_enabled: true });
    send({ type: 'assistant_response', text: '新名第一句', isNewMessage: true, turn_id: 'turn-new', ui_enabled: true });
    send({ type: 'assistant_response', text: '新名续写', isNewMessage: false, turn_id: 'turn-new', ui_enabled: true });
    send({ type: 'assistant_responses', text: '拼错的类型不该被认', isNewMessage: true });

    assert.deepEqual(appended, [
        { text: '旧名第一句', role: 'assistant', isNewMessage: true, turnId: 'turn-old' },
        { text: '新名第一句', role: 'assistant', isNewMessage: true, turnId: 'turn-new' },
        { text: '新名续写', role: 'assistant', isNewMessage: false, turnId: 'turn-new' },
    ]);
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
    initWebSocketInContext(h.context);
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

for (const lateResult of ['older', 'http-error', 'application-error', 'network-error']) {
    test('delayed page config cannot undo a completed character switch: ' + lateResult, async () => {
        const h = harness(); const calls = avatarCalls(h);
        h.context.URLSearchParams = URLSearchParams;
        h.load('static/js/index.js');
        h.load('static/app/app-character.js');
        const originalFetch = h.context.fetch;
        const getStarted = deferred(), reply = deferred();
        h.context.fetch = (url, ...args) => {
            if (String(url).startsWith('/api/config/page_config')) {
                getStarted.resolve();
                return reply.promise;
            }
            return originalFetch(url, ...args);
        };
        const loading = h.window.startPageConfigLoad();
        await getStarted.promise;
        await h.window.handleCatgirlSwitch('B', 'A', { switchRevision: 902 });
        assert.deepEqual(calls, [['begin', 1], ['commit', 1, { uid: UID_B, name: 'B' }]]);
        const snapshot = () => [h.window.lanlan_config.lanlan_name, h.window.lanlan_config.switch_revision,
            h.window.lanlan_config.model_type, h.window.cubism4Model, h.window.vrmModel];
        const committed = snapshot();
        assert.deepEqual(committed.slice(0, 2), ['B', 902]);
        let httpErrorBodyReads = 0;
        if (lateResult === 'network-error') reply.reject(new Error('late read failed'));
        else if (lateResult === 'http-error') reply.resolve({
            ok: false, status: 503,
            json: async () => { httpErrorBodyReads++; return { success: false }; },
        });
        else if (lateResult === 'application-error') reply.resolve({ ok: true, json: async () => ({ success: false }) });
        else reply.resolve({ json: async () => ({
            success: true, lanlan_name: 'A', switch_revision: 901,
            model_type: 'live2d', model_path: '/A/A.model3.json'
        }) });
        assert.equal(await loading, false);
        assert.equal(httpErrorBodyReads, 0, 'a failed HTTP response is rejected before reading its body');
        assert.deepEqual(snapshot(), committed);
        assert.equal(h.window.appState._latestCatgirlSwitchRevision, 902);
    });
}

test('page config still boots an explicit preview without a revision and refreshes an equal revision', async () => {
    const h = harness();
    h.context.URLSearchParams = URLSearchParams;
    h.window.location.pathname = '/preview-A';
    h.load('static/js/index.js');
    const fetchConfig = (name, revision, modelPath) => {
        h.context.fetch = async () => ({ json: async () => ({
            success: true, lanlan_name: name, switch_revision: revision, model_path: modelPath
        }) });
    };
    fetchConfig('preview-A', 0, '/preview.model3.json');
    assert.equal(await h.window.startPageConfigLoad(), true);
    assert.equal(h.window.lanlan_config.lanlan_name, 'preview-A');
    assert.equal(h.window.lanlan_config.switch_revision, 0);
    assert.equal(h.window.cubism4Model, '/preview.model3.json');
    h.window.location.pathname = '/';
    fetchConfig('B', 902, '/B.model3.json');
    assert.equal(await h.window.reloadPageConfig(), true);
    fetchConfig('B', 902, '/updated-B.model3.json');
    assert.equal(await h.window.reloadPageConfig(), true);
    assert.equal(h.window.lanlan_config.lanlan_name, 'B');
    assert.equal(h.window.cubism4Model, '/updated-B.model3.json');
});

test('explicit preview reload accepts revision 0 after current-character high-water advances', async () => {
    const h = harness();
    h.context.URLSearchParams = URLSearchParams;
    h.window.location.pathname = '/preview-A';
    h.load('static/js/index.js');
    h.context.fetch = async () => ({ json: async () => ({
        success: true, lanlan_name: 'preview-A', switch_revision: 0,
        model_type: 'live2d', model_path: '/preview-a.model3.json'
    }) });
    assert.equal(await h.window.startPageConfigLoad(), true);
    h.window.appState = { _latestCatgirlSwitchRevision: 1204 };
    h.context.fetch = async () => ({ json: async () => ({
        success: true, lanlan_name: 'preview-A', switch_revision: 0,
        model_type: 'live2d', model_path: '/preview-b.model3.json'
    }) });
    assert.equal(await h.window.reloadPageConfig(), true);
    assert.equal(h.window.lanlan_config.lanlan_name, 'preview-A');
    assert.equal(h.window.lanlan_config.switch_revision, 0);
    assert.equal(h.window.cubism4Model, '/preview-b.model3.json');
});

for (const versioned of [true, false]) {
    test('IPC current-character bootstrap rejects an older BC receipt (' + (versioned ? 'paired' : 'legacy') + ')', async () => {
        const h = harness(); const calls = avatarCalls(h);
        h.context.URLSearchParams = URLSearchParams;
        h.window.__NEKO_MULTI_WINDOW__ = true;
        h.window.__nekoInjectedConfig = {
            lanlan_name: 'A', model_type: 'live2d', ...(versioned ? { switch_revision: 923 } : {})
        };
        const originalFetch = h.context.fetch, lookups = [];
        h.context.fetch = (url, ...args) => {
            if (url !== '/api/characters/current_catgirl') return originalFetch(url, ...args);
            lookups.push(url);
            return Promise.resolve({ ok: true, json: async () => ({ current_catgirl: 'A', switch_revision: 923 }) });
        };
        h.load('static/js/index.js');
        h.load('static/app/app-character.js');
        assert.equal(await h.window.startPageConfigLoad(), true);
        await h.window.handleCatgirlSwitch('B', 'A', { switchRevision: 922 });
        assert.equal(h.window.lanlan_config.lanlan_name, 'A');
        assert.equal(h.window.lanlan_config.switch_revision, 923);
        assert.deepEqual(calls, []);
        assert.equal(lookups.length, versioned ? 0 : 1);
    });
}

for (const delay of ['headers', 'body']) {
    test('desktop legacy IPC remains usable when the identity lookup stalls at ' + delay, async () => {
        const h = harness(); const started = deferred(), slow = deferred();
        h.context.URLSearchParams = URLSearchParams;
        h.context.AbortController = AbortController;
        h.window.__NEKO_MULTI_WINDOW__ = true;
        h.window.__nekoInjectedConfig = { lanlan_name: 'A', model_type: 'live2d' };
        const originalFetch = h.context.fetch;
        h.context.fetch = async (url, ...args) => {
            if (url !== '/api/characters/current_catgirl') return originalFetch(url, ...args);
            if (delay === 'headers') { started.resolve(); await slow.promise; }
            return { ok: true, json: async () => {
                if (delay === 'body') { started.resolve(); await slow.promise; }
                return { current_catgirl: 'A', switch_revision: 999 };
            } };
        };
        h.load('static/js/index.js'); h.load('static/app/app-character.js');
        const loading = h.window.startPageConfigLoad();
        await started.promise;
        let ready = false;
        loading.then(() => { ready = true; });
        for (const timer of [...h.timers.values()]) if (timer.delay <= 5000) timer.callback();
        await new Promise(resolve => setImmediate(resolve));
        assert.equal(ready, true, 'IPC identity must not wait indefinitely for a stalled snapshot');
        assert.equal(h.window.lanlan_config.lanlan_name, 'A');
        await h.window.handleCatgirlSwitch('B', 'A', { switchRevision: 902 });
        slow.resolve(); await new Promise(resolve => setImmediate(resolve));
        assert.equal(h.window.lanlan_config.lanlan_name, 'B');
        assert.equal(h.window.lanlan_config.switch_revision, 902, 'abandoned reads must not mutate a later live switch');
    });
}

for (const explicit of [false, true]) for (const delay of ['headers', 'body']) {
    test('mismatched desktop IPC keeps verified identity and hydrates a slow ' + delay + ' (' + (explicit ? 'preview' : 'current') + ')', async () => {
        const h = harness(), started = deferred(), finish = deferred();
        const target = explicit ? 'Preview' : 'B', revision = explicit ? 0 : 82;
        h.context.URLSearchParams = URLSearchParams; h.window.__NEKO_MULTI_WINDOW__ = true;
        h.window.location.search = explicit ? '?lanlan_name=Preview' : '';
        h.window.__nekoInjectedConfig = { lanlan_name: 'A', lighting: { wrong: true }, avatarDataUrl: 'wrong-avatar' };
        h.context.fetch = async url => {
            if (url === '/api/characters/current_catgirl') return { json: async () => ({ current_catgirl: target, switch_revision: revision }) };
            if (delay === 'headers') { started.resolve(); await finish.promise; }
            return { json: async () => {
                if (delay === 'body') { started.resolve(); await finish.promise; }
                return { success: true, lanlan_name: target, switch_revision: revision, model_type: 'live2d', model_path: '/correct.model3.json' };
            } };
        };
        h.load('static/js/index.js'); h.load('static/app/app-character.js');
        const loading = h.window.startPageConfigLoad();
        await started.promise;
        let ready = 'pending';
        h.window.pageConfigReady.then(result => { ready = result; });
        for (const t of [...h.timers.values()]) if (t.delay === 1500) t.callback();
        await new Promise(resolve => setImmediate(resolve));
        assert.equal(ready, 'pending', 'paired identity is not verified page readiness');
        const cfg = h.window.lanlan_config;
        assert.deepEqual([cfg.lanlan_name, cfg.switch_revision], [target, revision]);
        assert.ok(!cfg.lighting && !h.window.__nekoPendingAvatar && !h.window.cubism4Model);
        finish.resolve();
        assert.equal(await loading, true);
        assert.equal(h.window.cubism4Model, '/correct.model3.json');
    });
}


function startDesktopAvatarBootstrap(h, injected, fetch, live2d = false, hooks = {}) {
    const w = h.window, c = h.context, loads = [];
    w.location = { pathname: '/web_chat_compact', search: '', href: 'https://example.test/web_chat_compact' };
    c.URL = URL; c.URLSearchParams = URLSearchParams; c.requestAnimationFrame = () => 0;
    c.document.querySelector = () => null;
    c.fetch = fetch;
    w.__NEKO_MULTI_WINDOW__ = true; w.__nekoInjectedConfig = injected;
    w.mmdModuleLoaded = w.vrmModuleLoaded = true;
    w.VRMCore = {};
    c.MMDManager = class {
        async init() {
            this.renderer = {}; this.scene = {}; this._activeLoadToken = 0; this._isDisposed = false;
            if (hooks.mmdInit) await hooks.mmdInit({ manager: this });
        }
        dispose() { this._isDisposed = true; this.currentModel = null; }
        async loadModel(url) {
            if (this._isDisposed) throw new Error('cannot load onto a disposed MMD manager');
            this._activeLoadToken++;
            loads.push(url);
            if (hooks.mmdLoadModel) {
                const hooked = await hooks.mmdLoadModel({ url, manager: this, loads });
                if (hooked !== undefined) return hooked;
            }
            return (this.currentModel = { url, mesh: {} });
        }
        async waitForRenderFrame() {}
    };
    const loadLive2D = () => {
        const getElementById = c.document.getElementById;
        c.document.getElementById = id => id === 'live2d-canvas' ? { style: {} } : getElementById(id);
        c.Live2DManager = class {
            currentModel = null; pixi_app = { renderer: {} };
            getCurrentModel() { return this.currentModel; }
            removeModel() { this.currentModel = null; }
            async ensurePIXIReady() {}
            async loadUserPreferences() {
                return hooks.live2dPreferences ? await hooks.live2dPreferences() : [];
            }
            async loadModel(input) {
                const url = typeof input === 'string' ? input : input.url;
                loads.push(url);
                return (this.currentModel = { url });
            }
        };
        h.load('static/live2d/live2d-init.js');
    };
    if (live2d === 'before-index') loadLive2D();
    h.load('static/js/index.js'); h.load('static/vrm/vrm-manager.js'); h.load('static/vrm/vrm-init.js');
    w.vrmManager = Object.assign(Object.create(w.VRMManager.prototype), {
        _activeLoadToken: 0, _pendingModelLoadCount: 0, initThreeJS: async () => {},
        pauseRendering() {}, resumeRendering() {}, cleanupUI() {},
        async _loadModelInternal(url, _options, token) {
            loads.push(url);
            if (this._isLoadTokenActive(token)) this.currentModel = { url, vrm: {} };
            return this.currentModel;
        }
    });
    h.load('static/mmd/mmd-init.js'); h.load('static/app/app-character.js');
    if (live2d && live2d !== 'before-index') loadLive2D();
    return { loads, ready: w.startPageConfigLoad(), vrmBoot: w.initVRMModel() };
}

function desktopAvatarConfig(name, kind, revision, modelPath) {
    return { success: true, lanlan_name: name, switch_revision: revision,
        model_type: kind === 'live2d' ? kind : 'live3d', live3d_sub_type: kind === 'live2d' ? '' : kind,
        model_path: modelPath, _reserved: { character_uid: name === 'C' ? 'c'.repeat(32) : UID_B } };
}

for (const kind of ['mmd', 'vrm']) {
    test('desktop ' + kind + ' boot waits for real model config instead of loading a guessed fallback', async () => {
        const h = harness(), slow = deferred(), started = deferred();
        const path = kind === 'mmd' ? '/static/mmd/B/B.pmx' : '/static/vrm/B.vrm';
        const model = desktopAvatarConfig('B', kind, 82, path);
        const startup = startDesktopAvatarBootstrap(h, { lanlan_name: 'A', model_type: 'live2d' }, async url => {
            if (url === '/api/characters/current_catgirl') return { json: async () => ({ current_catgirl: 'B', switch_revision: 82 }) };
            if (String(url).startsWith('/api/config/page_config')) { started.resolve(); await slow.promise; return { json: async () => model }; }
            return { ok: true, json: async () => ({}) };
        });
        await started.promise;
        for (const t of [...h.timers.values()]) if (t.delay === 1500) t.callback();
        await new Promise(resolve => setImmediate(resolve));
        assert.equal(h.window.lanlan_config.lanlan_name, 'B');
        assert.deepEqual(startup.loads, []);
        await h.window.handleCatgirlSwitch('B', 'A', { switchRevision: 82 });
        assert.deepEqual(startup.loads, [], 'a valid in-flight read still owns the renderer');
        slow.resolve();
        assert.equal(await startup.ready, true);
        await startup.vrmBoot;
        await new Promise(resolve => setImmediate(resolve));
        assert.deepEqual(startup.loads, [path]);
    });
}

test('matching desktop IPC still needs asset config on a local model host', async () => {
    const h = harness(), path = '/static/mmd/B/B.pmx';
    const startup = startDesktopAvatarBootstrap(h, { lanlan_name: 'B', switch_revision: 82, model_type: 'live3d', live3d_sub_type: 'mmd' }, async url => ({
        ok: true, json: async () => String(url).startsWith('/api/config/page_config') ? desktopAvatarConfig('B', 'mmd', 82, path) : {}
    }));
    assert.equal(await startup.ready, true);
    await startup.vrmBoot; await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(startup.loads, [path]);
});

test('a verified MMD role with no configured path may use the normal MMD default', async () => {
    const h = harness();
    const startup = startDesktopAvatarBootstrap(h, { lanlan_name: 'B', switch_revision: 82, model_type: 'live2d' }, async url => ({
        ok: true, json: async () => String(url).startsWith('/api/config/page_config') ? desktopAvatarConfig('B', 'mmd', 82, '') : {}
    }));
    h.window.mmdModel = '/A/stale.pmx';
    assert.equal(await startup.ready, true);
    await startup.vrmBoot; await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(startup.loads, ['/static/mmd/Miku/Miku.pmx']);
});

test('pinned multi-window preview rejects a successful config response for another character', async () => {
    const h = harness();
    h.context.URLSearchParams = URLSearchParams; h.window.__NEKO_MULTI_WINDOW__ = true;
    h.window.location.search = '?lanlan_name=Preview';
    h.window.__nekoInjectedConfig = { lanlan_name: 'A' };
    h.context.fetch = async () => ({ json: async () => desktopAvatarConfig('A', 'mmd', 0, '/A/wrong.pmx') });
    h.load('static/js/index.js');
    const loading = h.window.startPageConfigLoad();
    for (const delay of [600, 1200, 1800, 2400, 3000, 3600]) {
        for (let turn = 0; turn < 12 && ![...h.timers.values()].some(timer => timer.delay === delay); turn++) {
            await new Promise(setImmediate);
        }
        await advanceModelBootTimer(h, delay);
    }
    assert.equal(await loading, false);
    assert.equal(h.window.lanlan_config.lanlan_name, 'Preview');
    assert.ok(!h.window.mmdModel);
});

test('pinned preview accepts revision zero despite the current-character high-water mark', async () => {
    const h = harness();
    h.context.URLSearchParams = URLSearchParams; h.window.__NEKO_MULTI_WINDOW__ = true;
    h.window.location.pathname = '/';
    h.window.location.search = '?lanlan_name=Preview';
    h.window.__nekoInjectedConfig = { lanlan_name: 'Preview' };
    h.context.fetch = async () => ({ json: async () => desktopAvatarConfig('Preview', 'mmd', 0, '/Preview/model.pmx') });
    h.load('static/js/index.js');
    h.window.lanlan_config = { lanlan_name: 'C', switch_revision: 83, model_type: 'live2d' };
    assert.equal(await h.window.startPageConfigLoad(), true);
    assert.equal(h.window.lanlan_config.lanlan_name, 'Preview');
    assert.equal(h.window.lanlan_config.switch_revision, 0);
    assert.equal(h.window.mmdModel, '/Preview/model.pmx');
    assert.equal(h.context.latestPageSwitchRevision(), 83, 'preview must preserve current-character high-water');

    h.window.location.search = '';
    h.context.fetch = async () => ({ json: async () => desktopAvatarConfig('A', 'mmd', 82, '/A/stale.pmx') });
    assert.equal(await h.window.reloadPageConfig(), false, 'preview revision zero must not lower current-character high-water 83');
    assert.equal(h.window.lanlan_config.lanlan_name, 'Preview');
    assert.equal(h.window.mmdModel, '/Preview/model.pmx');
});

test('same-name positive IPC preview accepts a later revision-zero HTTP preview', async () => {
    const h = harness();
    h.context.URLSearchParams = URLSearchParams; h.window.__NEKO_MULTI_WINDOW__ = true;
    h.window.location.pathname = '/web_chat_compact'; h.window.location.search = '?lanlan_name=A';
    h.window.__nekoInjectedConfig = { lanlan_name: 'A', switch_revision: 82, model_type: 'live3d', live3d_sub_type: 'mmd' };
    h.context.fetch = async url => {
        assert.ok(String(url).includes('lanlan_name=A'));
        return { json: async () => desktopAvatarConfig('A', 'mmd', 0, '/A/preview.pmx') };
    };
    h.load('static/js/index.js');
    assert.equal(await h.window.startPageConfigLoad(), true);
    assert.equal(h.window.lanlan_config.lanlan_name, 'A');
    assert.equal(h.window.lanlan_config.switch_revision, 0);
    assert.equal(h.window.mmdModel, '/A/preview.pmx');
    assert.equal(h.context.latestPageSwitchRevision(), 82, 'preview revision zero must not lower the IPC high-water');
});

test('stale positive pinned HTTP snapshot is rejected after the request has started', async () => {
    const h = harness(), body = deferred(), started = deferred();
    h.context.URLSearchParams = URLSearchParams; h.window.__NEKO_MULTI_WINDOW__ = true;
    h.window.location.pathname = '/web_chat_compact'; h.window.location.search = '?lanlan_name=Preview';
    h.window.__nekoInjectedConfig = { lanlan_name: 'Preview', switch_revision: 82 };
    let reads = 0;
    h.context.fetch = async url => {
        assert.ok(String(url).includes('lanlan_name=Preview'));
        reads++;
        if (reads === 1) {
            started.resolve();
            return { ok: true, json: async () => body.promise };
        }
        return { ok: false, status: 404 };
    };
    h.load('static/js/index.js');
    const loading = h.window.startPageConfigLoad();
    await started.promise;
    const before = {
        name: h.window.lanlan_config.lanlan_name,
        revision: h.window.lanlan_config.switch_revision,
        model: h.window.mmdModel,
    };
    h.window.appState._latestCatgirlSwitchRevision = 83;
    body.resolve(desktopAvatarConfig('Preview', 'mmd', 82, '/Preview/stale-after-start.pmx'));
    for (let turn = 0; turn < 12 && ![...h.timers.values()].some(timer => timer.delay === 600); turn++) {
        await new Promise(setImmediate);
    }
    assert.deepEqual(
        [h.window.lanlan_config.lanlan_name, h.window.lanlan_config.switch_revision, h.window.mmdModel],
        [before.name, before.revision, before.model],
        'the stale positive HTTP response must not mutate identity, revision, or model path'
    );
    assert.equal(h.context.latestPageSwitchRevision(), 83);
    const retry = [...h.timers.entries()].find(([, timer]) => timer.delay === 600);
    assert.ok(retry);
    h.timers.delete(retry[0]); retry[1].callback();
    assert.equal(await loading, false);
    assert.equal(reads, 2);
});

test('positive pinned preview snapshot is still ordered against the current-character high-water', async () => {
    const h = harness();
    h.context.URLSearchParams = URLSearchParams; h.window.__NEKO_MULTI_WINDOW__ = true;
    h.window.location.pathname = '/'; h.window.location.search = '?lanlan_name=Preview';
    h.window.__nekoInjectedConfig = { lanlan_name: 'Preview', switch_revision: 82 };
    let configReads = 0;
    h.context.fetch = async () => { configReads++; return { json: async () => desktopAvatarConfig('Preview', 'mmd', 82, '/Preview/stale.pmx') }; };
    h.load('static/js/index.js');
    h.window.lanlan_config = { lanlan_name: 'C', switch_revision: 83, model_type: 'live2d' };
    assert.equal(await h.window.startPageConfigLoad(), false);
    assert.equal(configReads, 0, 'stale positive pinned receipt is rejected before model config is fetched');
    assert.equal(h.window.lanlan_config.lanlan_name, 'C');
    assert.equal(h.window.lanlan_config.switch_revision, 83);
});

test('path-form preview uses the same explicit-character parser for desktop IPC bootstrap', async () => {
    const h = harness();
    h.context.URLSearchParams = URLSearchParams; h.window.__NEKO_MULTI_WINDOW__ = true;
    h.window.location.pathname = '/Preview'; h.window.location.search = '';
    h.window.__nekoInjectedConfig = { lanlan_name: 'A', switch_revision: 83 };
    h.context.fetch = async url => {
        assert.ok(String(url).includes('lanlan_name=Preview'));
        return { json: async () => desktopAvatarConfig('Preview', 'mmd', 0, '/Preview/path.pmx') };
    };
    h.load('static/js/index.js');
    assert.equal(await h.window.startPageConfigLoad(), true);
    assert.equal(h.window.lanlan_config.lanlan_name, 'Preview');
    assert.equal(h.window.lanlan_config.switch_revision, 0);
    assert.equal(h.window.mmdModel, '/Preview/path.pmx');
});

test('permanent model bootstrap failure releases the renderer gate', async () => {
    const h = harness();
    h.context.URLSearchParams = URLSearchParams; h.window.__NEKO_MULTI_WINDOW__ = true;
    h.window.location.pathname = '/web_chat_compact'; h.window.location.search = '';
    h.window.__nekoInjectedConfig = { lanlan_name: 'B', switch_revision: 82, model_type: 'live3d', live3d_sub_type: 'vrm' };
    h.context.fetch = async url => {
        if (String(url).startsWith('/api/config/page_config')) return { ok: false, status: 404 };
        return { ok: true, json: async () => ({}) };
    };
    h.load('static/js/index.js');
    assert.equal(await h.window.startPageConfigLoad(), false);
    assert.equal(h.window.__nekoPageModelConfigPending, null, 'non-retryable bootstrap failure must unblock normal renderer recovery');
});

test('failed page-model handoff keeps bootstrap ownership and schedules a retry', async () => {
    const h = harness(); let pageReads = 0, handoffs = 0;
    h.context.URLSearchParams = URLSearchParams; h.window.__NEKO_MULTI_WINDOW__ = true;
    h.window.location.pathname = '/web_chat_compact'; h.window.location.search = '';
    h.window.__nekoInjectedConfig = { lanlan_name: 'B', switch_revision: 82, model_type: 'live2d' };
    const cfg = desktopAvatarConfig('B', 'live2d', 82, '/B.model3.json');
    h.context.fetch = async url => {
        if (String(url).startsWith('/api/config/page_config')) {
            pageReads++;
            return pageReads === 1 ? { ok: true, json: async () => cfg } : { ok: false, status: 404 };
        }
        return { ok: true, json: async () => ({}) };
    };
    h.load('static/js/index.js');
    h.window.lanlan_config = { lanlan_name: 'A', switch_revision: 81, model_type: 'live2d' };
    h.window.appState = { isSwitchingCatgirl: false, _latestCatgirlSwitchRevision: 81, _pendingCatgirlSwitch: null };
    h.window.handleCatgirlSwitch = async () => { handoffs++; return false; };
    const loading = h.window.startPageConfigLoad();
    for (let turn = 0; turn < 12 && ![...h.timers.values()].some(timer => timer.delay === 600); turn++) await new Promise(setImmediate);
    assert.equal(handoffs, 1);
    assert.ok(h.window.__nekoPageModelConfigPending, 'failed handoff must retain bootstrap ownership for retry');
    await advanceModelBootTimer(h, 600);
    assert.equal(await loading, false);
    assert.equal(pageReads, 2, 'temporary handoff failure must retry page_config');
    assert.equal(h.window.__nekoPageModelConfigPending, null, 'permanent retry failure releases the renderer gate');
});

test('queued page-model handoff waits for the central switch result without a competing retry', async () => {
    const h = harness();
    h.context.URLSearchParams = URLSearchParams; h.window.__NEKO_MULTI_WINDOW__ = true;
    h.window.location.pathname = '/web_chat_compact'; h.window.location.search = '';
    h.window.__nekoInjectedConfig = { lanlan_name: 'B', switch_revision: 82, model_type: 'live2d' };
    const cfg = desktopAvatarConfig('B', 'live2d', 82, '/B.model3.json');
    h.context.fetch = async url => String(url).startsWith('/api/config/page_config')
        ? { ok: true, json: async () => cfg } : { ok: true, json: async () => ({}) };
    h.load('static/js/index.js');
    h.window.lanlan_config = { lanlan_name: 'A', switch_revision: 81, model_type: 'live2d' };
    h.window.appState = { isSwitchingCatgirl: true, _latestCatgirlSwitchRevision: 81, _pendingCatgirlSwitch: null };
    h.window.handleCatgirlSwitch = async (name, _old, options) => {
        h.window.appState._pendingCatgirlSwitch = { newCatgirl: name, switchRevision: options.switchRevision };
        return false;
    };
    const loading = h.window.startPageConfigLoad();
    for (let turn = 0; turn < 12 && ![...h.timers.values()].some(timer => timer.delay === 50); turn++) {
        await new Promise(setImmediate);
    }
    assert.ok(h.window.__nekoPageModelConfigPending, 'queued central switch keeps renderer gate until it settles');
    assert.equal([...h.timers.values()].some(timer => timer.delay === 600), false,
        'queued handoff must not start a competing page-model retry');

    h.window.appState.isSwitchingCatgirl = false;
    h.window.appState._pendingCatgirlSwitch = null;
    h.window.appState._latestCatgirlSwitchRevision = 82;
    h.window.lanlan_config = { lanlan_name: 'B', switch_revision: 82, model_type: 'live2d' };
    // Model the central commit point, not just the incoming identity watermark.
    const boot = h.window.__nekoPageModelConfigPending;
    h.window.__nekoPageModelConfigPending = null;
    boot.retire();
    const settle = [...h.timers.entries()].find(([, timer]) => timer.delay === 50);
    assert.ok(settle);
    h.timers.delete(settle[0]); settle[1].callback();

    assert.equal(await loading, true);
    assert.equal(h.window.__nekoPageModelConfigPending, null);
    assert.equal([...h.timers.values()].some(timer => timer.delay === 600), false);
});

test('queued page-model handoff failure releases into the bounded bootstrap retry', async () => {
    const h = harness(); let pageReads = 0;
    h.context.URLSearchParams = URLSearchParams; h.window.__NEKO_MULTI_WINDOW__ = true;
    h.window.location.pathname = '/web_chat_compact'; h.window.location.search = '';
    h.window.__nekoInjectedConfig = { lanlan_name: 'B', switch_revision: 82, model_type: 'live2d' };
    const cfg = desktopAvatarConfig('B', 'live2d', 82, '/B.model3.json');
    h.context.fetch = async url => {
        if (String(url).startsWith('/api/config/page_config')) {
            pageReads++;
            return pageReads === 1 ? { ok: true, json: async () => cfg } : { ok: false, status: 404 };
        }
        return { ok: true, json: async () => ({}) };
    };
    h.load('static/js/index.js');
    h.window.lanlan_config = { lanlan_name: 'A', switch_revision: 81, model_type: 'live2d' };
    h.window.appState = { isSwitchingCatgirl: true, _latestCatgirlSwitchRevision: 81, _pendingCatgirlSwitch: null };
    h.window.handleCatgirlSwitch = async (name, _old, options) => {
        h.window.appState._pendingCatgirlSwitch = { newCatgirl: name, switchRevision: options.switchRevision };
        return false;
    };
    const loading = h.window.startPageConfigLoad();
    for (let turn = 0; turn < 12 && ![...h.timers.values()].some(timer => timer.delay === 50); turn++) {
        await new Promise(setImmediate);
    }
    h.window.appState.isSwitchingCatgirl = false;
    h.window.appState._pendingCatgirlSwitch = null;
    const settle = [...h.timers.entries()].find(([, timer]) => timer.delay === 50);
    assert.ok(settle);
    h.timers.delete(settle[0]); settle[1].callback();

    for (let turn = 0; turn < 12 && ![...h.timers.values()].some(timer => timer.delay === 600); turn++) {
        await new Promise(setImmediate);
    }
    const retry = [...h.timers.entries()].find(([, timer]) => timer.delay === 600);
    assert.ok(retry, 'failed queued replay must return bootstrap ownership to the bounded retry');
    h.timers.delete(retry[0]); retry[1].callback();
    assert.equal(await loading, false);
    assert.equal(pageReads, 2);
    assert.equal(h.window.__nekoPageModelConfigPending, null);
});

test('failed model bootstrap preserves identity and a real same-revision receipt recovers it', async () => {
    const h = harness();
    const path = '/static/vrm/B.vrm', model = desktopAvatarConfig('B', 'vrm', 82, path);
    const startup = startDesktopAvatarBootstrap(h, { lanlan_name: 'A', model_type: 'live2d' }, async url => {
        if (url === '/api/characters/current_catgirl') return { json: async () => ({ current_catgirl: 'B', switch_revision: 82 }) };
        if (String(url).startsWith('/api/config/page_config')) return { ok: false, status: 503 };
        return { ok: true, json: async () => url === '/api/characters' ? { '猫娘': { B: { ...model, vrm: path } } } : {} };
    });
    await new Promise(setImmediate);
    assert.equal(h.window.lanlan_config.lanlan_name, 'B');
    assert.deepEqual(startup.loads, []);
    assert.equal(await h.window.handleCatgirlSwitch('B', 'A', { switchRevision: 82 }), true);
    assert.equal(await startup.ready, false, 'the committed live switch retires the unused boot payload');
    await startup.vrmBoot;
    assert.equal(await h.window.handleCatgirlSwitch('B', 'A', { switchRevision: 82 }), true);
    assert.deepEqual(startup.loads, [path]);
});

async function advanceModelBootTimer(h, delay) {
    const entry = [...h.timers.entries()].find(([, timer]) => timer.delay === delay);
    assert.ok(entry, 'expected active model timer ' + delay);
    const [id, timer] = entry;
    h.timers.delete(id);
    timer.callback();
    await new Promise(setImmediate);
}

for (const [kind, path] of [['live2d', '/B.model3.json'], ['mmd', '/static/mmd/B/B.pmx'], ['vrm', '/static/vrm/B.vrm']]) {
    test('single model config authority recovers first 503 for ' + kind, async () => {
        const h = harness(); let reads = 0;
        const cfg = desktopAvatarConfig('B', kind, 82, path);
        const startup = startDesktopAvatarBootstrap(h, { lanlan_name: 'B', switch_revision: 82 }, async url => {
            if (String(url).startsWith('/api/config/page_config')) {
                return ++reads === 1 ? { ok: false, status: 503 } : { json: async () => cfg };
            }
            return { ok: true, json: async () => ({}) };
        }, kind === 'live2d');
        let readiness = 'pending';
        h.window.pageConfigReady.then(result => { readiness = result; });
        await new Promise(setImmediate);
        assert.equal(readiness, 'pending');
        assert.deepEqual(startup.loads, []);
        assert.equal(reads, 1);
        await advanceModelBootTimer(h, 600);
        assert.equal(await startup.ready, true);
        await startup.vrmBoot; await new Promise(setImmediate);
        assert.deepEqual(startup.loads, [path]);
        assert.equal(reads, 2);
    });
}

for (const [phase, early] of [['headers', false], ['body', true]]) {
    test('stalled model read yields to its signed same-current receipt (' + phase + ')', async () => {
        const h = harness(), entered = deferred(), complete = deferred(), calls = avatarCalls(h);
        h.context.AbortController = AbortController;
        const path = '/static/vrm/B.vrm', model = desktopAvatarConfig('B', 'vrm', 82, path);
        let signal, reads = 0;
        const startup = startDesktopAvatarBootstrap(h, { lanlan_name: 'B', switch_revision: 82 }, async (url, options) => {
            if (String(url).startsWith('/api/config/page_config')) {
                signal = options.signal; reads++;
                if (phase === 'headers') { entered.resolve(); await complete.promise; }
                return { json: async () => {
                    if (phase === 'body') { entered.resolve(); await complete.promise; }
                    return { ...model, model_path: '/stale/B.vrm' };
                } };
            }
            return { ok: true, json: async () => url === '/api/characters' ? { '猫娘': { B: { ...model, vrm: path } } } : {} };
        });
        await entered.promise;
        if (early) await h.window.handleCatgirlSwitch('B', 'A', { switchRevision: 82 });
        assert.deepEqual(calls, []);
        await advanceModelBootTimer(h, 32000);
        assert.equal(signal?.aborted, true);
        if (!early) await h.window.handleCatgirlSwitch('B', 'A', { switchRevision: 82 });
        assert.equal(await startup.ready, false);
        await startup.vrmBoot;
        complete.resolve(); await new Promise(setImmediate);
        assert.deepEqual(startup.loads, [path]);
        assert.deepEqual(calls.map(c => c[0]), ['begin', 'commit']);
        assert.equal(reads, 1, 'a live commit cancels the scheduled retry');
    });
}

test('newer C retires the held B page request before a stale body can mutate anything', async () => {
    const h = harness(), entered = deferred(), complete = deferred(), calls = avatarCalls(h);
    h.context.AbortController = AbortController;
    const path = '/static/mmd/C/C.pmx', model = desktopAvatarConfig('C', 'mmd', 83, path);
    let signal;
    const startup = startDesktopAvatarBootstrap(h, { lanlan_name: 'B', switch_revision: 82 }, async (url, options) => {
        if (String(url).startsWith('/api/config/page_config')) {
            signal = options.signal;
            return { json: async () => { entered.resolve(); await complete.promise; return desktopAvatarConfig('B', 'mmd', 82, '/wrong/B.pmx'); } };
        }
        return { ok: true, json: async () => url === '/api/characters' ? { '猫娘': { C: { ...model, mmd: path } } } : {} };
    });
    await entered.promise;
    await h.window.handleCatgirlSwitch('B', 'A', { switchRevision: 82 });
    assert.equal(await h.window.handleCatgirlSwitch('C', 'B', { switchRevision: 83 }), true);
    await new Promise(setImmediate);
    assert.equal(signal?.aborted, true);
    assert.equal(await startup.ready, false);
    complete.resolve(); await startup.vrmBoot; await new Promise(setImmediate);
    await h.window.handleCatgirlSwitch('C', 'B', { switchRevision: 83 });
    assert.deepEqual(startup.loads, [path]);
    assert.deepEqual(calls.map(c => c[0]), ['begin', 'commit']);
    assert.equal(h.window.lanlan_config.lanlan_name, 'C');
    assert.equal(h.window.lanlan_config.switch_revision, 83);
});

test('central model bootstrap preserves recovery through a fourth successful read', async () => {
    const h = harness(); let reads = 0;
    const path = '/B.model3.json', cfg = desktopAvatarConfig('B', 'live2d', 82, path);
    const startup = startDesktopAvatarBootstrap(h, { lanlan_name: 'B', switch_revision: 82 }, async url => {
        if (String(url).startsWith('/api/config/page_config')) {
            reads++;
            return reads <= 3 ? { ok: false, status: 503 } : { json: async () => cfg };
        }
        return { ok: true, json: async () => ({}) };
    }, true);
    await new Promise(setImmediate);
    await advanceModelBootTimer(h, 600);
    await advanceModelBootTimer(h, 1200);
    await advanceModelBootTimer(h, 1800);
    assert.equal(await startup.ready, true);
    await startup.vrmBoot; await new Promise(setImmediate);
    assert.equal(reads, 4);
    assert.deepEqual(startup.loads, [path]);
});
test('bootstrap exhaustion is finite and still permits an authoritative receipt', async () => {
    const h = harness(), calls = avatarCalls(h); let reads = 0;
    const path = '/static/mmd/B/B.pmx', model = desktopAvatarConfig('B', 'mmd', 82, path);
    const startup = startDesktopAvatarBootstrap(h, { lanlan_name: 'B', switch_revision: 82 }, async url => {
        if (String(url).startsWith('/api/config/page_config')) { reads++; return { ok: false, status: 503 }; }
        return { ok: true, json: async () => url === '/api/characters' ? { '猫娘': { B: { ...model, mmd: path } } } : {} };
    });
    await new Promise(setImmediate);
    for (const delay of [600, 1200, 1800, 2400, 3000, 3600]) {
        await advanceModelBootTimer(h, delay);
    }
    assert.equal(await startup.ready, false);
    await startup.vrmBoot;
    assert.equal(reads, 7);
    assert.deepEqual(startup.loads, []);
    assert.equal(await h.window.handleCatgirlSwitch('B', 'A', { switchRevision: 81 }), false);
    await h.window.handleCatgirlSwitch('B', 'A');
    assert.deepEqual(calls, [], 'a legacy unstamped message cannot take over a verified identity');
    assert.equal(await h.window.handleCatgirlSwitch('B', 'A', { switchRevision: 82 }), true);
    assert.deepEqual(startup.loads, [path]);
    assert.deepEqual(calls.map(c => c[0]), ['begin', 'commit']);
});

for (const kind of ['vrm', 'mmd']) {
    test('late legacy identity bootstrap recognizes a committed healthy ' + kind, async () => {
        const h = harness(), entered = deferred(), identity = deferred(), calls = avatarCalls(h);
        const path = kind === 'vrm' ? '/static/vrm/B.vrm' : '/static/mmd/B/B.pmx';
        const model = desktopAvatarConfig('B', kind, 82, path);
        let fullReads = 0;
        const startup = startDesktopAvatarBootstrap(h, { lanlan_name: 'A' }, async url => {
            if (url === '/api/characters/current_catgirl') {
                entered.resolve(); await identity.promise;
                return { json: async () => ({ current_catgirl: 'B', switch_revision: 82 }) };
            }
            if (String(url).startsWith('/api/config/page_config')) { fullReads++; return { ok: false, status: 503 }; }
            return { ok: true, json: async () => url === '/api/characters' ? { '猫娘': { B: { ...model, [kind]: path } } } : {} };
        });
        await entered.promise;
        assert.equal(await h.window.handleCatgirlSwitch('B', 'A', { switchRevision: 82 }), true);
        identity.resolve(); await new Promise(setImmediate);
        assert.equal(fullReads, 0, 'a healthy committed role must not get a second boot owner');
        assert.equal(await startup.ready, true);
        await startup.vrmBoot; await new Promise(setImmediate);
        await h.window.handleCatgirlSwitch('B', 'B', { switchRevision: 82 });
        assert.deepEqual(calls.map(c => c[0]), ['begin', 'commit']);
        assert.deepEqual(startup.loads, [path]);
    });
}

test('a truly missing previously committed model still permits verified bootstrap and receipt recovery', async () => {
    const h = harness(), entered = deferred(), identity = deferred(), calls = avatarCalls(h);
    const path = '/static/mmd/B/B.pmx', model = desktopAvatarConfig('B', 'mmd', 82, path);
    let fullReads = 0;
    const startup = startDesktopAvatarBootstrap(h, { lanlan_name: 'A' }, async url => {
        if (url === '/api/characters/current_catgirl') {
            entered.resolve(); await identity.promise;
            return { json: async () => ({ current_catgirl: 'B', switch_revision: 82 }) };
        }
        if (String(url).startsWith('/api/config/page_config')) { fullReads++; return { ok: false, status: 503 }; }
        return { ok: true, json: async () => url === '/api/characters' ? { '猫娘': { B: { ...model, mmd: path } } } : {} };
    });
    await entered.promise;
    assert.equal(await h.window.handleCatgirlSwitch('B', 'A', { switchRevision: 82 }), true);
    h.window.mmdManager.currentModel = null;
    identity.resolve(); await new Promise(setImmediate);
    assert.equal(fullReads, 1);
    assert.equal(await h.window.handleCatgirlSwitch('B', 'B', { switchRevision: 82 }), true);
    assert.equal(await startup.ready, false);
    await startup.vrmBoot;
    assert.deepEqual(calls.map(c => c[0]), ['begin', 'commit', 'begin', 'commit']);
    assert.deepEqual(startup.loads, [path, path], 'one original load plus one genuine recovery');
});

for (const alreadyLoading of [false, true]) {
    test('verified snapshot alone recovers a lost committed VRM, excluding a real load: ' + alreadyLoading, async () => {
        const h = harness(), entered = deferred(), identity = deferred(), calls = avatarCalls(h);
        const path = '/static/vrm/B.vrm', model = desktopAvatarConfig('B', 'vrm', 82, path);
        let reads = 0;
        const startup = startDesktopAvatarBootstrap(h, { lanlan_name: 'A' }, async url => {
            if (url === '/api/characters/current_catgirl') {
                entered.resolve(); await identity.promise;
                return { json: async () => ({ current_catgirl: 'B', switch_revision: 82 }) };
            }
            if (String(url).startsWith('/api/config/page_config')) {
                return ++reads === 1 ? { ok: false, status: 503 } : { json: async () => model };
            }
            return { ok: true, json: async () => url === '/api/characters' ? { '猫娘': { B: { ...model, vrm: path } } } : {} };
        });
        await entered.promise;
        assert.equal(await h.window.handleCatgirlSwitch('B', 'A', { switchRevision: 82 }), true);
        h.window.vrmManager.currentModel = null;
        h.window.vrmManager._isLoadingModel = alreadyLoading;
        identity.resolve(); await new Promise(setImmediate);
        await advanceModelBootTimer(h, 600);
        assert.equal(await startup.ready, true);
        await startup.vrmBoot;
        assert.equal(reads, 2);
        assert.deepEqual(startup.loads, alreadyLoading ? [path] : [path, path]);
        assert.deepEqual(calls.map(c => c[0]), alreadyLoading ? ['begin', 'commit'] : ['begin', 'commit', 'begin', 'commit']);
    });
}

test('pre-index Live2D startup does not refetch or reload after C has committed', async () => {
    const h = harness(), calls = avatarCalls(h); let reads = 0;
    const domReady = [];
    h.context.document.addEventListener = (event, listener) => {
        if (event === 'DOMContentLoaded') domReady.push(listener);
    };
    const path = '/C.model3.json', config = desktopAvatarConfig('C', 'live2d', 83, path);
    const startup = startDesktopAvatarBootstrap(h, { lanlan_name: 'B', switch_revision: 82 }, async url => {
        if (String(url).startsWith('/api/config/page_config')) { reads++; return { ok: false, status: 503 }; }
        if (url.includes('/current_live2d_model')) return { ok: true, json: async () => ({
            success: true, model_info: { path },
        }) };
        return { ok: true, json: async () => url === '/api/characters' ? { '猫娘': { C: config } } : {} };
    }, 'before-index');
    await new Promise(setImmediate);
    assert.equal(await h.window.handleCatgirlSwitch('C', 'B', { switchRevision: 83 }), true);
    assert.equal(await startup.ready, false);
    for (const ready of domReady) ready();
    if ([...h.timers.values()].some(timer => timer.delay === 1000)) await advanceModelBootTimer(h, 1000);
    for (const [, timer] of [...h.timers]) if (timer.delay <= 4000) timer.callback();
    await new Promise(setImmediate);
    assert.equal(reads, 1);
    assert.deepEqual(startup.loads, [path]);
    assert.deepEqual(calls.map(c => c[0]), ['begin', 'commit']);
});

test('initial Live2D startup rechecks ownership immediately before delayed model load', () => {
    const source = fs.readFileSync(path.join(root, 'static/live2d/live2d-init.js'), 'utf8');
    const ownership = source.match(/const stillOwnsInitialLive2DStartup = \(\) => \{[\s\S]*?^    \};/m)?.[0] || '';
    assert.match(ownership, /currentPath === targetModelPath[\s\S]*?\(!hasMountedLive2D\(\) \|\| recoveringSkippedTutorialBoot \|\| stillOwnsMountedReplacement\(\)\)/);
    assert.match(source, /hasMountedLive2D\(\) && !recoveringSkippedTutorialBoot/, 'tutorial recovery may replace the still-mounted Yui model');
    assert.doesNotMatch(ownership, /lanlan_config\?\.switch_revision/, 'receipt high-water mark is not renderer-commit ownership');
    assert.match(source, /const ownsInitialLive2DStartupAfterSwitchSettlement = async \(\) => \{[\s\S]*?isSwitchingCatgirl[\s\S]*?setTimeout\(resolve, 50\)/);
    const startup = source.slice(source.indexOf('async function _initLive2DModelInner('));
    const preferences = startup.indexOf('const preferences = await window.live2dManager.loadUserPreferences();');
    const firstLoad = startup.search(/(?:window\.live2dManager|startupManager)\.loadModel\(targetModelPath/);
    assert.ok(preferences >= 0 && firstLoad > preferences);
    assert.match(
        startup.slice(preferences, firstLoad),
        /if \(!await ownsInitialLive2DStartupAfterSwitchSettlement\(\)\) \{[\s\S]*?return;/,
        'the settlement-aware ownership check must stay between delayed preference work and the first load'
    );
    assert.match(source, /confirmRestoredRenderer\?\.\(startupName, 'live2d'/);
    const vrmSource = fs.readFileSync(path.join(root, 'static/vrm/vrm-init.js'), 'utf8');
    assert.match(vrmSource, /confirmRestoredRenderer\?\.\(startupName, 'vrm'/);
});

test('failed takeover may raise receipt revision without cancelling authoritative Live2D startup', async () => {
    const h = harness(), preferences = deferred(), preferencesStarted = deferred();
    const pathA = '/A.model3.json';
    const modelA = desktopAvatarConfig('A', 'live2d', 82, pathA);
    const startup = startDesktopAvatarBootstrap(
        h,
        { lanlan_name: 'A', switch_revision: 82, model_type: 'live2d' },
        async url => {
            if (String(url).startsWith('/api/config/page_config')) return { json: async () => modelA };
            if (url === '/api/characters') return { ok: false, status: 503, json: async () => ({}) };
            return { ok: true, json: async () => ({}) };
        },
        true,
        {
            live2dPreferences: async () => {
                preferencesStarted.resolve();
                await preferences.promise;
                return [];
            },
        }
    );
    assert.equal(await startup.ready, true);
    await preferencesStarted.promise;

    assert.equal(await h.window.handleCatgirlSwitch('B', 'A', { switchRevision: 83 }), false);
    assert.equal(h.window.lanlan_config.lanlan_name, 'A');
    assert.equal(h.window.lanlan_config.switch_revision, 83, 'receipt high-water mark remains newer after failed takeover');

    preferences.resolve();
    for (let turn = 0; turn < 12 && !startup.loads.includes(pathA); turn++) {
        await new Promise(setImmediate);
    }
    assert.ok(startup.loads.includes(pathA), 'A startup must continue because A name/path still own the renderer');
});


test('Live2D loaded ahead of index waits past the old 5-second local fallback for the shared retry', async () => {
    const h = harness(), delayed = deferred(), domReady = [];
    h.context.document.addEventListener = (event, listener) => {
        if (event === 'DOMContentLoaded') domReady.push(listener);
    };
    let reads = 0;
    const path = '/B.model3.json';
    const cfg = desktopAvatarConfig('B', 'live2d', 82, path);
    const startup = startDesktopAvatarBootstrap(h, { lanlan_name: 'B', switch_revision: 82 }, async url => {
        if (String(url).startsWith('/api/config/page_config')) {
            if (++reads === 1) return { ok: false, status: 503 };
            await delayed.promise;
            return { json: async () => cfg };
        }
        return { ok: true, json: async () => ({}) };
    }, 'before-index');
    for (const ready of domReady) ready();
    await new Promise(setImmediate);
    await advanceModelBootTimer(h, 600);
    if ([...h.timers.values()].some(timer => timer.delay === 1000)) await advanceModelBootTimer(h, 1000);
    for (const [id, timer] of [...h.timers]) if (timer.delay === 5000) {
        h.timers.delete(id);
        timer.callback();
    }
    await new Promise(setImmediate);
    assert.deepEqual(startup.loads, []);
    delayed.resolve();
    assert.equal(await startup.ready, true);
    await startup.vrmBoot; await new Promise(setImmediate);
    assert.deepEqual(startup.loads, [path]);
    assert.equal(reads, 2);
});

test('MMD startup waits for an in-flight switch to settle and resumes when takeover fails', async () => {
    const h = harness(), settings = deferred(), settingsStarted = deferred();
    const heldRoles = deferred(), rolesStarted = deferred();
    const canvas = { style: {}, dataset: {} };
    h.context.document.getElementById = id => id === 'mmd-canvas' ? canvas : null;
    const pathB = '/static/mmd/B/B.pmx';
    const modelB = desktopAvatarConfig('B', 'mmd', 82, pathB);
    let holdSwitchRead = false;
    const startup = startDesktopAvatarBootstrap(h, { lanlan_name: 'B', switch_revision: 82, model_type: 'live3d', live3d_sub_type: 'mmd' }, async url => {
        if (String(url).startsWith('/api/config/page_config')) return { json: async () => modelB };
        if (url.endsWith('/B/mmd_settings')) {
            settingsStarted.resolve();
            await settings.promise;
            return { ok: true, json: async () => ({ success: false }) };
        }
        if (url === '/api/characters' && holdSwitchRead) {
            rolesStarted.resolve();
            return heldRoles.promise;
        }
        if (url === '/api/characters') return { ok: true, json: async () => ({ ['\u732b\u5a18']: { B: modelB } }) };
        return { ok: true, json: async () => ({}) };
    });
    assert.equal(await startup.ready, true);

    await settingsStarted.promise;
    holdSwitchRead = true;
    const switching = h.window.handleCatgirlSwitch('C', 'B', { switchRevision: 83 });
    await rolesStarted.promise;

    settings.resolve();
    let settlementTimers = [];
    for (let turn = 0; turn < 8 && settlementTimers.length === 0; turn++) {
        await new Promise(setImmediate);
        settlementTimers = [...h.timers.entries()].filter(([, timer]) => timer.delay === 50);
    }
    assert.ok(settlementTimers.length > 0,
        'MMD startup should wait instead of abandoning A/B ownership while switch is active');

    heldRoles.resolve({ ok: false, status: 503, json: async () => ({}) });
    assert.equal(await switching, false);

    // VRM startup also uses a 50ms switch-settlement wait now. The harness can
    // therefore hold more than one legitimate settlement timer; advancing only
    // the first one makes this test depend on insertion order and can leave the
    // MMD waiter parked forever. After the switch has settled, drain every
    // settlement waiter while still requiring the MMD model to actually resume.
    for (let turn = 0; turn < 16 && canvas.style.visibility !== 'visible'; turn++) {
        for (const [id, timer] of [...h.timers.entries()]) {
            if (timer.delay !== 50) continue;
            h.timers.delete(id);
            timer.callback();
        }
        await new Promise(setImmediate);
    }

    assert.ok(startup.loads.includes(pathB), 'failed takeover leaves B current, so its startup must resume');
    assert.equal(canvas.style.visibility, 'visible');
});


test('MMD startup restarts when manager initialization loses ownership to a failed takeover', async () => {
    const h = harness(), firstInit = deferred(), initStarted = deferred();
    const pathB = '/static/mmd/B/B.pmx', pathC = '/static/mmd/C/C.pmx';
    const modelB = desktopAvatarConfig('B', 'mmd', 82, pathB);
    const modelC = desktopAvatarConfig('C', 'mmd', 83, pathC);
    let initCount = 0, bSettingsReads = 0;
    const startup = startDesktopAvatarBootstrap(
        h,
        { lanlan_name: 'B', switch_revision: 82, model_type: 'live3d', live3d_sub_type: 'mmd' },
        async url => {
            if (String(url).startsWith('/api/config/page_config')) return { json: async () => modelB };
            if (url.endsWith('/B/mmd_settings')) {
                bSettingsReads++;
                return { ok: true, json: async () => ({ success: false }) };
            }
            if (url.endsWith('/C/mmd_settings')) return { ok: true, json: async () => ({ success: false }) };
            if (url === '/api/characters') return { ok: true, json: async () => ({ ['猫娘']: {
                B: { ...modelB, mmd: pathB, _reserved: { character_uid: UID_B } },
                C: { ...modelC, mmd: pathC, _reserved: { character_uid: 'c'.repeat(32) } },
            } }) };
            return { ok: true, json: async () => ({}) };
        },
        false,
        {
            mmdInit: async ({ manager }) => {
                initCount++;
                if (initCount === 1) {
                    initStarted.resolve();
                    await firstInit.promise;
                }
                return manager;
            },
            mmdLoadModel: async ({ url }) => {
                if (url === pathC) {
                    throw new Error('C load failed before mounting a mesh after replacing B during B init');
                }
                return undefined;
            },
        }
    );
    assert.equal(await startup.ready, true);
    await initStarted.promise;
    const originalManager = h.window.mmdManager;

    assert.equal(await h.window.handleCatgirlSwitch('C', 'B', { switchRevision: 83 }), false);
    assert.ok(originalManager._isDisposed, 'takeover disposes the manager whose init is still suspended');
    assert.equal(h.window.lanlan_config.lanlan_name, 'B');

    firstInit.resolve();
    for (let turn = 0; turn < 24 && h.window.mmdManager?.currentModel?.url !== pathB; turn++) {
        await new Promise(setImmediate);
    }

    assert.equal(h.window.mmdManager?.currentModel?.url, pathB,
        'rollback must start B again even though its original init returned null');
    assert.ok(h.window.mmdManager?.currentModel?.mesh);
    assert.ok(initCount >= 3, 'B init, C takeover, and fresh B recovery must each own a manager');
    assert.ok(bSettingsReads >= 1);
});

test('MMD startup restarts from current config after an MMD-to-MMD takeover disposes its manager then fails', async () => {
    const h = harness(), firstSettings = deferred(), settingsStarted = deferred();
    const pathB = '/static/mmd/B/B.pmx', pathC = '/static/mmd/C/C.pmx';
    const modelB = desktopAvatarConfig('B', 'mmd', 82, pathB);
    const modelC = desktopAvatarConfig('C', 'mmd', 83, pathC);
    let bSettingsReads = 0;
    const startup = startDesktopAvatarBootstrap(
        h,
        { lanlan_name: 'B', switch_revision: 82, model_type: 'live3d', live3d_sub_type: 'mmd' },
        async url => {
            if (String(url).startsWith('/api/config/page_config')) return { json: async () => modelB };
            if (url.endsWith('/B/mmd_settings')) {
                bSettingsReads++;
                if (bSettingsReads === 1) {
                    settingsStarted.resolve();
                    await firstSettings.promise;
                }
                return { ok: true, json: async () => ({ success: false }) };
            }
            if (url.endsWith('/C/mmd_settings')) return { ok: true, json: async () => ({ success: false }) };
            if (url === '/api/characters') return { ok: true, json: async () => ({ ['猫娘']: {
                B: { ...modelB, mmd: pathB, _reserved: { character_uid: UID_B } },
                C: { ...modelC, mmd: pathC, _reserved: { character_uid: 'c'.repeat(32) } },
            } }) };
            return { ok: true, json: async () => ({}) };
        },
        false,
        {
            mmdLoadModel: async ({ url, manager }) => {
                if (url === pathC) {
                    manager.currentModel = { url, mesh: {} };
                    throw new Error('C load failed after MMD manager replacement');
                }
                return undefined;
            },
        }
    );
    assert.equal(await startup.ready, true);
    await settingsStarted.promise;
    const originalManager = h.window.mmdManager;

    assert.equal(await h.window.handleCatgirlSwitch('C', 'B', { switchRevision: 83 }), false);
    const failedManager = h.window.mmdManager, staleMesh = failedManager.currentModel.mesh;
    assert.ok(originalManager._isDisposed);
    assert.equal(h.window.lanlan_config.lanlan_name, 'B');
    firstSettings.resolve();

    for (let turn = 0; turn < 20 && h.window.mmdManager?.currentModel?.url !== pathB; turn++) {
        await new Promise(setImmediate);
    }
    const restoredManager = h.window.mmdManager;
    assert.ok(startup.loads.includes(pathC), 'the failed takeover reached the replacement MMD manager');
    assert.notEqual(restoredManager, originalManager);
    assert.equal(restoredManager, failedManager, 'a failed model can leave a healthy WebGL renderer');
    assert.equal(restoredManager?.currentModel?.url, pathB, 'the fresh manager must actually own the restored mesh');
    assert.notEqual(restoredManager.currentModel.mesh, staleMesh);
    assert.ok(bSettingsReads >= 2, 'recovery must re-read B settings rather than reuse the disposed startup instance');
});

for (const refresh of [false, true]) test('stale MMD startup respects the latest same-name path (HTTP refresh: ' + refresh + ')', async () => {
    const h = harness(), firstSettings = deferred(), settingsStarted = deferred();
    const oldPath = '/static/mmd/B/old.pmx', newPath = '/static/mmd/B/new.pmx', savedPath = '/static/mmd/B/saved.pmx';
    const model = path => desktopAvatarConfig('B', 'mmd', path === oldPath ? 82 : 83, path);
    let currentPath = oldPath, settingsReads = 0;
    const startup = startDesktopAvatarBootstrap(
        h,
        { lanlan_name: 'B', switch_revision: 82, model_type: 'live3d', live3d_sub_type: 'mmd' },
        async url => {
            if (String(url).startsWith('/api/config/page_config')) return { json: async () => model(currentPath) };
            if (url.endsWith('/B/mmd_settings')) {
                settingsReads++;
                if (settingsReads === 1) {
                    settingsStarted.resolve();
                    await firstSettings.promise;
                }
                return { ok: true, json: async () => ({ success: false }) };
            }
            if (url === '/api/characters') {
                return { ok: true, json: async () => ({ ['猫娘']: {
                    B: { ...model(currentPath), mmd: currentPath, _reserved: { character_uid: UID_B } },
                } }) };
            }
            return { ok: true, json: async () => ({}) };
        }
    );
    assert.equal(await startup.ready, true);
    await settingsStarted.promise;

    currentPath = newPath;
    assert.equal(await h.window.handleCatgirlSwitch('B', 'B', { switchRevision: 83, forceReload: true }), true);
    const committedManager = h.window.mmdManager;
    assert.equal(committedManager?.currentModel?.url, newPath);
    assert.equal(h.window.lanlan_config.switch_revision, 83);

    if (refresh) {
        // Saving avatar.mmd.model_path does not advance the character-switch revision.
        currentPath = savedPath;
        assert.equal(await h.window.reloadPageConfig(), true);
        assert.equal(h.window.mmdModel, savedPath);
        assert.equal(h.window.lanlan_config.switch_revision, 83);
    }
    firstSettings.resolve();
    for (let turn = 0; turn < 12; turn++) await new Promise(setImmediate);
    if (refresh) {
        assert.equal(h.window.mmdManager.currentModel?.url, savedPath);
        assert.equal(h.window.mmdModel, savedPath);
        assert.deepEqual(startup.loads, [newPath, savedPath]);
    } else {
        assert.equal(h.window.mmdManager, committedManager);
        assert.equal(committedManager._isDisposed, false);
        assert.equal(committedManager.currentModel.url, newPath);
        assert.equal(h.window.mmdModel, newPath);
    }
    assert.ok(!startup.loads.includes(oldPath));
});

test('same-name MMD path refresh retires the old startup and loads only the new path', async () => {
    const h = harness(), firstSettings = deferred(), settingsStarted = deferred();
    const oldPath = '/static/mmd/B/old.pmx', newPath = '/static/mmd/B/new.pmx';
    const modelB = desktopAvatarConfig('B', 'mmd', 82, oldPath);
    let settingsReads = 0;
    const startup = startDesktopAvatarBootstrap(
        h,
        { lanlan_name: 'B', switch_revision: 82, model_type: 'live3d', live3d_sub_type: 'mmd' },
        async url => {
            if (String(url).startsWith('/api/config/page_config')) return { json: async () => modelB };
            if (url.endsWith('/B/mmd_settings')) {
                settingsReads++;
                if (settingsReads === 1) {
                    settingsStarted.resolve();
                    await firstSettings.promise;
                }
                return { ok: true, json: async () => ({ success: false }) };
            }
            return { ok: true, json: async () => ({ ['猫娘']: { B: modelB } }) };
        }
    );
    assert.equal(await startup.ready, true);
    await settingsStarted.promise;

    h.window.mmdModel = newPath;
    firstSettings.resolve();
    for (let turn = 0; turn < 20 && !startup.loads.includes(newPath); turn++) {
        await new Promise(setImmediate);
    }

    assert.ok(!startup.loads.includes(oldPath), 'the stale startup must not load the old MMD path');
    assert.ok(startup.loads.includes(newPath), 'a fresh startup must pick up the new same-name MMD path');
});

for (const rejectBeforeTakeover of [false, true]) {
    test('late MMD settings respect the renderer owner (C succeeds: ' + !rejectBeforeTakeover + ')', async () => {
        const h = harness(), settings = deferred(), started = deferred(), canvas = { style: {}, dataset: {} };
        h.context.document.getElementById = id => id === 'mmd-canvas' ? canvas : null;
        const pathB = '/static/mmd/B/B.pmx', pathC = '/static/mmd/C/C.pmx';
        const modelB = desktopAvatarConfig('B', 'mmd', 82, pathB);
        const modelC = desktopAvatarConfig('C', 'mmd', 83, pathC);
        const startup = startDesktopAvatarBootstrap(h, { lanlan_name: 'A', model_type: 'live2d' }, async url => {
            if (url === '/api/characters/current_catgirl') return { json: async () => ({ current_catgirl: 'B', switch_revision: 82 }) };
            if (String(url).startsWith('/api/config/page_config')) return { json: async () => modelB };
            if (url.endsWith('/B/mmd_settings')) { started.resolve(); await settings.promise; }
            if (url === '/api/characters' && rejectBeforeTakeover) return { ok: false, status: 503 };
            return { ok: true, json: async () => url === '/api/characters' ? { '猫娘': { C: { ...modelC, mmd: pathC } } } : {} };
        });
        assert.equal(await startup.ready, true);
        await started.promise;
        assert.equal(await h.window.handleCatgirlSwitch('C', 'B', { switchRevision: 83 }), !rejectBeforeTakeover);
        settings.resolve();

        // The bootstrap harness launches VRM startup alongside MMD startup. VRM
        // now waits for switch settlement with the same fake 50ms timer used by
        // the MMD startup path. Advance those harness-only settlement waiters so
        // this MMD ownership test does not leave the unrelated VRM boot promise
        // parked after the switch has already settled.
        let vrmBootSettled = false;
        Promise.resolve(startup.vrmBoot).finally(() => { vrmBootSettled = true; });
        for (let turn = 0; turn < 16 && !vrmBootSettled; turn++) {
            for (const [id, timer] of [...h.timers.entries()]) {
                if (timer.delay !== 50) continue;
                h.timers.delete(id);
                timer.callback();
            }
            await new Promise(resolve => setImmediate(resolve));
        }
        assert.equal(vrmBootSettled, true, 'unrelated VRM bootstrap must settle after the switch does');
        await startup.vrmBoot;
        assert.equal(h.window.lanlan_config.lanlan_name, rejectBeforeTakeover ? 'B' : 'C');
        assert.deepEqual(startup.loads, [rejectBeforeTakeover ? pathB : pathC]);
        assert.equal(canvas.style.visibility, 'visible');
        assert.equal(canvas.style.pointerEvents, 'auto');
    });
}


test('unnamed VRM cold startup binds resolved identity before ownership check', async () => {
    const h = harness(), w = h.window, ready = deferred(), loads = [];
    w.location.pathname = '/'; w.location.href = 'https://example.test/';
    h.context.document.querySelector = () => null;
    h.context.requestAnimationFrame = () => 0;
    h.context.URL = URL;
    w.vrmModuleLoaded = true;
    w.VRMCore = {};
    w.lanlan_config = { lanlan_name: '', model_type: 'live3d', live3d_sub_type: 'vrm' };
    w.vrmModel = '/static/vrm/A.vrm';
    w.pageConfigReady = ready.promise;
    w.appState._switchAttemptCounter = 0;
    h.context.fetch = async url => ({ ok: true, json: async () => url === '/api/characters'
        ? { '猫娘': { A: { model_type: 'live3d', live3d_sub_type: 'vrm', vrm: '/static/vrm/A.vrm',
            _reserved: { character_uid: UID_A } } } }
        : {} });
    h.load('static/vrm/vrm-manager.js');
    h.load('static/vrm/vrm-init.js');
    const manager = Object.create(w.VRMManager.prototype);
    Object.assign(manager, {
        currentModel: null, _pendingModelLoadCount: 0, _activeLoadToken: 0,
        initThreeJS: async () => {}, pauseRendering() {}, resumeRendering() {}, cleanupUI() {},
        async _loadModelInternal(url, _options, token) {
            loads.push(url);
            if (this._isLoadTokenActive(token)) this.currentModel = { url, vrm: {} };
            return this.currentModel;
        }
    });
    w.vrmManager = manager;
    h.load('static/app/app-character.js');

    const boot = w.initVRMModel();
    await new Promise(setImmediate);
    w.lanlan_config.lanlan_name = 'A';
    w.lanlan_config.switch_revision = 84;
    w.appState._switchAttemptCounter = 1;
    ready.resolve(true);
    await boot;

    assert.deepEqual(loads, ['/static/vrm/A.vrm']);
    assert.equal(w.vrmManager.currentModel.url, '/static/vrm/A.vrm');
});

test('VRM startup waits for an in-flight switch to settle and resumes when takeover fails', async () => {
    const h = harness(), metadata = deferred(), metadataStarted = deferred();
    const heldRoles = deferred(), rolesStarted = deferred();
    const pathA = '/static/vrm/A.vrm';
    const modelA = desktopAvatarConfig('A', 'vrm', 82, pathA);
    let holdSwitchRead = false;
    const startup = startDesktopAvatarBootstrap(
        h,
        { lanlan_name: 'A', switch_revision: 82, model_type: 'live3d', live3d_sub_type: 'vrm' },
        async url => {
            if (String(url).startsWith('/api/config/page_config')) return { json: async () => modelA };
            if (url === '/api/model/vrm/config') {
                metadataStarted.resolve();
                await metadata.promise;
            }
            if (url === '/api/characters' && holdSwitchRead) {
                rolesStarted.resolve();
                return heldRoles.promise;
            }
            if (url === '/api/characters') {
                return { ok: true, json: async () => ({ ['猫娘']: { A: { ...modelA, vrm: pathA } } }) };
            }
            return { ok: true, json: async () => ({}) };
        }
    );
    const restored = [];
    const confirm = h.window.appCharacter.confirmRestoredRenderer;
    h.window.appCharacter.confirmRestoredRenderer = (...args) => { restored.push(args); return confirm(...args); };
    assert.equal(await startup.ready, true);
    await metadataStarted.promise;

    holdSwitchRead = true;
    const switching = h.window.handleCatgirlSwitch('B', 'A', { switchRevision: 83 });
    await rolesStarted.promise;

    metadata.resolve();
    let settleTimer;
    for (let turn = 0; turn < 8 && !settleTimer; turn++) {
        await new Promise(setImmediate);
        settleTimer = [...h.timers.entries()].find(([, timer]) => timer.delay === 50);
    }
    assert.ok(settleTimer, 'VRM startup should wait instead of abandoning A ownership while switch is active');

    heldRoles.resolve({ ok: false, status: 503, json: async () => ({}) });
    assert.equal(await switching, false);
    holdSwitchRead = false;
    h.timers.delete(settleTimer[0]);
    settleTimer[1].callback();

    await startup.vrmBoot;
    for (let turn = 0; turn < 12 && !startup.loads.includes(pathA); turn++) {
        await new Promise(setImmediate);
    }
    assert.equal(h.window.lanlan_config.lanlan_name, 'A');
    assert.equal(restored.length, 1);
    assert.equal(restored[0][2], h.window.vrmManager.currentModel.vrm, 'compare the actual mounted VRM object');
    assert.ok(startup.loads.includes(pathA), 'failed takeover leaves A current, so its VRM startup must resume');
});

test('VRM boot applies its own outline after a different switch fails before takeover', async () => {
    const h = harness(), metadata = deferred(), entered = deferred(), outlined = [];
    const path = '/static/vrm/B.vrm', model = desktopAvatarConfig('B', 'vrm', 82, path);
    const lighting = { outlineWidthScale: 1.75 };
    let failNextRoles = true;
    const startup = startDesktopAvatarBootstrap(h, { lanlan_name: 'A', model_type: 'live2d' }, async url => {
        if (url === '/api/characters/current_catgirl') return { json: async () => ({ current_catgirl: 'B', switch_revision: 82 }) };
        if (String(url).startsWith('/api/config/page_config')) return { json: async () => ({ ...model, lighting }) };
        if (url === '/api/model/vrm/config') { entered.resolve(); await metadata.promise; }
        if (url === '/api/characters' && failNextRoles) {
            failNextRoles = false;
            return { ok: false, status: 503 };
        }
        return { ok: true, json: async () => ({ '猫娘': { B: { ...model, lighting } } }) };
    });
    h.context.requestAnimationFrame = callback => { queueMicrotask(callback); return 0; };
    h.window.vrmManager.core = { applyOutlineWidth: value => outlined.push(value) };
    assert.equal(await startup.ready, true);
    await entered.promise;
    assert.equal(await h.window.handleCatgirlSwitch('C', 'B', { switchRevision: 83 }), false);
    metadata.resolve(); await startup.vrmBoot;
    assert.equal(h.window.lanlan_config.lanlan_name, 'B');
    assert.deepEqual(startup.loads, [path]);
    assert.deepEqual(outlined, [1.75]);
});

test('a newer page snapshot supersedes an older switch already loading', async () => {
    const h = harness(); const calls = avatarCalls(h);
    h.context.URLSearchParams = URLSearchParams;
    h.load('static/js/index.js'); h.load('static/app/app-character.js');
    const originalFetch = h.context.fetch;
    const pageStarted = deferred(), pageReply = deferred(), roleStarted = deferred(), roleReply = deferred();
    let held = false;
    h.context.fetch = async (url, ...args) => {
        if (String(url).startsWith('/api/config/page_config')) {
            pageStarted.resolve(); return pageReply.promise;
        }
        if (!held) { held = true; roleStarted.resolve(); await roleReply.promise; }
        return originalFetch(url, ...args);
    };
    const loading = h.window.startPageConfigLoad();
    await pageStarted.promise;
    const older = h.window.handleCatgirlSwitch('B', 'A', { switchRevision: 922 });
    await roleStarted.promise;
    pageReply.resolve({ json: async () => ({
        success: true, lanlan_name: 'A', switch_revision: 923, model_type: 'live2d'
    }) });
    assert.equal(await loading, false, 'a queued target is not yet applied');
    roleReply.resolve(); await older;
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(h.window.lanlan_config.lanlan_name, 'A');
    assert.equal(h.window.lanlan_config.switch_revision, 923);
    assert.equal(calls.filter(x => x[0] === 'commit').at(-1)[2].name, 'A');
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

for (const failFirst of [false, true]) {
    test('same revision BC duplicate after settlement: first attempt ' + (failFirst ? 'failed' : 'committed'), async () => {
        const h = harness(), calls = avatarCalls(h), fetch = h.context.fetch;
        h.load('static/app/app-character.js');
        const deliver = loadSwitchRelay(h);
        if (failFirst) h.context.fetch = async () => { throw new Error('offline'); };
        const send = async () => {
            await deliver({ data: { action: 'catgirl_switched', new_catgirl: 'B', old_catgirl: 'A',
                switch_revision: 20, timestamp: 123 } });
            await new Promise(setImmediate);
        };
        await send();
        h.context.fetch = fetch;
        await send(); await send();
        assert.equal(h.window.lanlan_config.lanlan_name, 'B');
        assert.deepEqual(calls.map(c => c[0]), failFirst ? ['begin', 'rollback', 'begin', 'commit'] : ['begin', 'commit']);
    });
}

for (const renderer of ['live2d', 'mmd']) {
    test('same-current ' + renderer + ' recovery after real cleanup and rollback, not during cold boot', async () => {
        const h = harness(), calls = avatarCalls(h);
        h.window.location.pathname = '/';
        h.window.lanlan_config = { lanlan_name: 'A', model_type: renderer };
        h.load('static/app/app-character.js');
        await h.window.handleCatgirlSwitch('A', 'A', { switchRevision: 30 });
        assert.deepEqual(calls, [], 'a cold renderer is not a failed switch');
        const manager = renderer === 'mmd'
            ? { currentModel: { mesh: {} }, dispose() { this.currentModel = null; } }
            : { currentModel: {}, async removeModel() { this.currentModel = null; } };
        h.window[renderer + 'Manager'] = manager;
        // Fetch the target B, then disconnect after cleanup but before its model is usable.
        h.context.fetch = async () => ({ ok: true, json: async () => ({ '猫娘': { B: { model_type: renderer } } }) });
        h.window.connectWebSocket = () => { throw new Error('disconnected after old renderer teardown'); };
        await h.window.handleCatgirlSwitch('B', 'A', { switchRevision: 31 });
        assert.equal(h.window.lanlan_config.lanlan_name, 'A');
        assert.equal(manager.currentModel, null);
        const before = calls.length;
        await h.window.handleCatgirlSwitch('A', 'B', { switchRevision: 32 });
        assert.equal(calls[before]?.[0], 'begin', 'the real lost model requires recovery');
    });
}

test('PNGTuber rollback makes a same-current authoritative receipt request avatar reload', async () => {
    const h = harness(), calls = avatarCalls(h);
    h.window.location.pathname = '/';
    h.window.lanlan_config = { lanlan_name: 'A', model_type: 'pngtuber', pngtuber: { idle_image: '/A.png' } };
    h.window.pngtuberManager = { image: {}, hidden: false, hide() { this.hidden = true; }, show() { this.hidden = false; } };
    h.window.PNGTuberManager = function PNGTuberManager() {};
    h.window.loadPNGTuberAvatar = async () => h.window.pngtuberManager;
    h.context.fetch = async () => ({ ok: true, json: async () => ({ ['\u732b\u5a18']: {
        A: { model_type: 'pngtuber', pngtuber: { idle_image: '/A.png' }, _reserved: { character_uid: UID_A } },
        B: { model_type: 'live2d', _reserved: { character_uid: UID_B } }
    } }) });
    h.window.connectWebSocket = () => { throw new Error('disconnect after PNGTuber teardown'); };
    h.load('static/app/app-character.js');

    await h.window.handleCatgirlSwitch('B', 'A', { switchRevision: 31 });
    assert.equal(h.window.lanlan_config.lanlan_name, 'A');
    assert.equal(h.window.pngtuberManager.hidden, true);
    const before = calls.length;

    h.window.connectWebSocket = () => {};
    await h.window.handleCatgirlSwitch('A', 'B', { switchRevision: 32 });
    assert.equal(calls[before]?.[0], 'begin', 'rollback evidence must bypass same-name dedupe for PNGTuber');
});

for (const path of ['cached', 'event']) {
    test('IPC ' + path + ' avatar error settles both readiness promises', async () => {
        const h = harness();
        h.context.URLSearchParams = URLSearchParams;
        h.window.__NEKO_MULTI_WINDOW__ = true;
        h.window.appChatAvatar = { setExternalAvatar() { throw new Error('avatar unavailable'); } };
        const detail = { lanlan_name: 'A', switch_revision: 40, avatarDataUrl: 'data:image/png;base64,YQ==' };
        if (path === 'cached') h.window.__nekoInjectedConfig = detail;
        h.load('static/js/index.js');
        const result = h.window.startPageConfigLoad();
        if (path === 'event') {
            await new Promise(setImmediate);
            h.window.dispatchEvent({ type: 'neko:config-injected', detail });
        }
        assert.equal(await result, false);
        assert.equal(await h.window.pageConfigReady, false);
    });
}

for (const route of ['HTTP', 'IPC']) {
    test(route + ' handoff reports an actual failed switch as not applied', async () => {
        const h = harness();
        h.context.URLSearchParams = URLSearchParams;
        h.load('static/js/index.js'); h.load('static/app/app-character.js');
        await h.window.handleCatgirlSwitch('B', 'A', { switchRevision: 50 });
        const detail = { success: true, lanlan_name: 'A', switch_revision: 51, model_type: 'live2d' };
        h.window.__NEKO_MULTI_WINDOW__ = route === 'IPC';
        h.window.__nekoInjectedConfig = detail;
        h.context.fetch = async url => {
            if (url.startsWith('/api/config/page_config')) return { ok: true, json: async () => detail };
            throw new Error('new role load failed');
        };
        assert.equal(await h.window.startPageConfigLoad(), false);
        assert.equal(h.window.lanlan_config.lanlan_name, 'B');
    });
}

for (const settlement of ['finally', 'watchdog']) {
    test(settlement + ' replay cannot replace a newer receipt already queued on the microtask queue', async () => {
        const h = harness(), calls = avatarCalls(h), firstRead = deferred();
        h.load('static/app/app-character.js');
        const config = { ok: true, json: async () => ({ '猫娘': {
            B: { model_type: 'live2d' }, C: { model_type: 'live2d' }, D: { model_type: 'live2d' }
        } }) };
        let first = true;
        h.context.fetch = () => {
            if (!first) return Promise.resolve(config);
            first = false;
            return firstRead.promise;
        };
        const send = (name, revision) => h.window.handleCatgirlSwitch(name, 'A', { switchRevision: revision });
        const firstAttempt = send('B', 31);
        await send('C', 32);
        const enqueueD = () => queueMicrotask(() => send('D', 33));
        if (settlement === 'watchdog') {
            enqueueD();
            [...h.timers.values()].find(t => t.delay === 45000).callback();
        } else {
            const commit = h.window.appChatAvatarState.commitCharacterSwitch;
            h.window.appChatAvatarState.commitCharacterSwitch = (id, info) => {
                commit(id, info);
                if (id === 1) enqueueD();
            };
        }
        firstRead.resolve(config);
        await firstAttempt;
        await new Promise(setImmediate);
        assert.equal(h.window.appState._latestCatgirlSwitchRevision, 33);
        assert.equal(h.window.lanlan_config.lanlan_name, 'D');
        assert.equal(calls.filter(c => c[0] === 'commit' && c[2].name === 'C').length, 0);
    });
}

for (const initiallyMounted of [true, false]) {
    test('rollback distinguishes an incoming MMD mesh from the original: mounted=' + initiallyMounted, async () => {
        const h = harness(), w = h.window, calls = avatarCalls(h), mountedB = deferred(), animation = deferred();
        w.location.pathname = '/';
        w.lanlan_config = { lanlan_name: 'A', model_type: 'live3d', live3d_sub_type: 'mmd' };
        const manager = name => ({
            currentModel: name ? { mesh: { name } } : null, scene: {}, renderer: {},
            dispose() { this.currentModel = null; },
            async loadModel(url) { this.currentModel = { mesh: { name: url.slice(1, -4) } }; },
            loadAnimation() { mountedB.resolve(); return animation.promise; }, playAnimation() {}
        });
        w.mmdManager = initiallyMounted ? manager('A') : null;
        w.initMMDModel = async () => (w.mmdManager = manager(''));
        h.context.fetch = async url => ({ ok: true, json: async () => url === '/api/characters'
            ? { '猫娘': { A: { model_type: 'mmd', mmd: '/A.pmx' },
                B: { model_type: 'mmd', mmd: '/B.pmx', mmd_idle_animation: '/B.vmd' } } }
            : { success: false } });
        h.load('static/app/app-character.js');
        // A failed lookup before teardown cannot displace a mounted A or take over a cold boot.
        const read = h.context.fetch;
        h.context.fetch = async () => { throw new Error('offline'); };
        await w.handleCatgirlSwitch('B', 'A', { switchRevision: 100 });
        const before = calls.length;
        await w.handleCatgirlSwitch('A', 'B', { switchRevision: 101 });
        assert.equal(calls.length, before);
        h.context.fetch = read;
        const first = w.handleCatgirlSwitch('B', 'A', { switchRevision: 102 });
        await mountedB.promise;
        [...h.timers.values()].find(t => t.delay === 45000).callback();
        assert.equal(w.lanlan_config.lanlan_name, 'A');
        assert.equal(w.mmdManager.currentModel.mesh.name, 'B');
        // Another failed attempt before teardown must not promote B to A's rollback identity.
        h.context.fetch = async () => { throw new Error('offline again'); };
        await w.handleCatgirlSwitch('A', 'B', { switchRevision: 103 });
        h.context.fetch = read;
        await w.handleCatgirlSwitch('A', 'B', { switchRevision: 103 });
        animation.resolve(); await first;
        assert.equal(w.mmdManager.currentModel.mesh.name, 'A');
        assert.equal(calls.filter(c => c[0] === 'commit' && c[2].name === 'A').length, 1);
    });
}

test('a cold MMD renderer is not treated as replaced if a failed switch never installs a model', async () => {
    const h = harness(), calls = avatarCalls(h), w = h.window;
    w.location.pathname = '/';
    w.lanlan_config = { lanlan_name: 'A', model_type: 'mmd' };
    h.context.fetch = async () => ({ ok: true, json: async () => ({ '猫娘': { B: { model_type: 'mmd' } } }) });
    w.clearAudioQueue = async () => { throw new Error('stopped after cleanup, before model load'); };
    h.load('static/app/app-character.js');
    await w.handleCatgirlSwitch('B', 'A', { switchRevision: 200 });
    await w.handleCatgirlSwitch('A', 'B', { switchRevision: 201 });
    assert.deepEqual(calls.map(c => c[0]), ['begin', 'rollback']);
});

for (const rolledBack of [false, true]) {
    test('Live2D self-healing reconciles the active socket, rolledBack=' + rolledBack, async () => {
        const h = harness(), w = h.window, calls = avatarCalls(h);
        h.context.URLSearchParams = URLSearchParams;
        w.location.pathname = '/';
        const socket = name => ({ name, url: 'ws://app/ws/' + encodeURIComponent(name), readyState: 1, close() { this.readyState = 3; } });
        w.appState.socket = socket('A');
        w.connectWebSocket = () => { w.appState.socket = socket(w.lanlan_config.lanlan_name); };
        let active = 'A', reads = 0, mounts = 0, revision = 701, failTargetB = false;
        h.context.fetch = async url => {
            if (url.startsWith('/api/config/page_config')) {
                reads++;
                return { ok: true, json: async () => ({ success: true, lanlan_name: active,
                    switch_revision: revision, model_type: 'live2d',
                    model_path: revision === 701 ? '' : '/' + active + '.model3.json' }) };
            }
            if (url === '/api/characters') return { ok: true, json: async () => ({
                '猫娘': { A: { model_type: 'live2d' }, B: { model_type: 'live2d' } }
            }) };
            if (url.includes('/current_live2d_model')) {
                if (failTargetB && url.endsWith('=B')) return { ok: false, status: 503 };
                return { ok: true, json: async () => ({ success: true, model_info: { path: '/' + active + '.model3.json' } }) };
            }
            return { ok: true, json: async () => ({}) };
        };
        h.context.Live2DManager = class {
            currentModel = null; pixi_app = { renderer: {} };
            getCurrentModel() { return this.currentModel; }
            getEmotionMapping() { return {}; }
            removeModel() { this.currentModel = null; }
            loadUserPreferences() { return []; }
            loadModel() { mounts++; this.currentModel = {}; }
        };
        h.load('static/js/index.js'); h.load('static/app/app-character.js');
        assert.equal(await w.startPageConfigLoad(), true);
        h.load('static/live2d/live2d-init.js');
        await new Promise(setImmediate);
        const retry = [...h.timers.values()].find(t => t.delay === 600);
        assert.ok(retry, 'the real boot entry scheduled a retry for the empty A model path');
        // Count attempts to start the bootstrap loader again, not the owned central loader.
        vm.runInContext('const originalInit = initLive2DModel; window.retryInits = 0; '
            + 'initLive2DModel = (...args) => { window.retryInits++; return originalInit(...args); }', h.context);
        if (rolledBack) {
            failTargetB = true;
            await w.handleCatgirlSwitch('B', 'A', { switchRevision: 702 });
            // Post-connection model failure rolls forward to B (matching the opened B socket)
            // and marks B's model as needing recovery, avoiding the A-name/B-socket split brain.
            assert.equal(w.lanlan_config.lanlan_name, 'B');
            assert.equal(w.appState.socket.name, 'B', 'the target socket already opened before the load failed');
            assert.equal(w.appCharacter.needsCurrentCharacterRecovery('B'), true);
            assert.equal(w.appCharacter.needsModelRecovery('B'), true);
            revision = 703;
        } else {
            active = 'B'; revision = 702;
        }
        await retry.callback(); await new Promise(setImmediate);
        assert.equal(w.appState.socket.name, active, 'the HTTP snapshot alone must repair the connection');
        await w.handleCatgirlSwitch(active, rolledBack ? 'B' : 'A', { switchRevision: revision });
        assert.equal(reads, 2);
        assert.deepEqual(calls.map(c => c[0]), rolledBack ? ['begin', 'commit', 'begin', 'commit'] : ['begin', 'commit']);
        assert.equal(w.appState.socket.name, active);
        assert.equal(w.lanlan_config.lanlan_name, active);
        assert.equal(w.appCharacter.needsModelRecovery('B'), false);
        assert.equal(mounts, 1);
        assert.equal(w.retryInits, 0, 'central already owns the mounted model; do not boot it again');
    });
}

test('healthy same-current chat socket is not replaced, including encoded names and non-character transports', async () => {
    for (const [url, readyState] of [['wss://example.test/ws/%E7%8C%AB', 1],
        ['ws://example.test/ws/%E7%8C%AB', 0], ['ws://example.test/bridge', 1], ['ws://example.test/ws/B', 3]]) {
        const h = harness(), calls = avatarCalls(h);
        h.window.lanlan_config.lanlan_name = '猫';
        h.window.appState.socket = { url, readyState };
        h.load('static/app/app-character.js');
        assert.equal(await h.window.handleCatgirlSwitch('猫', '猫', { switchRevision: 700 }), true);
        assert.deepEqual(calls, []);
    }
});

for (const sharedAsset of [false, true]) test('cold pinned MMD startup replaces a mesh left by the first timed-out switch (shared=' + sharedAsset + ')', {timeout: 5000}, async () => {
    const h = harness(), w = h.window, started = deferred(), page = deferred(), idle = deferred(), resume = deferred();
    const a = '/static/mmd/A/A.pmx', b = sharedAsset ? a : '/static/mmd/B/B.pmx';
    let failedMesh;
    const cfgA = desktopAvatarConfig('A', 'mmd', 0, a);
    const startup = startDesktopAvatarBootstrap(h, undefined, async url => {
        if (String(url).startsWith('/api/config/page_config')) {
            assert.equal(new URL(String(url), w.location.href).searchParams.get('lanlan_name'), 'A');
            started.resolve();
            await page.promise;
            return {ok: true, json: async () => cfgA};
        }
        if (url === '/api/characters') return {ok: true, json: async () => ({'猫娘': {
            A: {...cfgA, mmd: a},
            B: {model_type: 'mmd', mmd: b, mmd_idle_animation: '/B.vmd'},
        }})};
        return {ok: true, json: async () => ({})};
    }, false, {
        async mmdLoadModel({manager, loads}) {
            if (loads.length !== 1) return;
            manager.loadAnimation = async () => { idle.resolve(); await resume.promise; };
            manager.playAnimation = () => {};
        },
    });
    w.location = {pathname: '/A', search: '', href: 'https://example.test/A'};
    w.__NEKO_MULTI_WINDOW__ = false;
    Object.assign(w.lanlan_config, {lanlan_name: '', model_type: '', live3d_sub_type: ''});
    await started.promise;
    const switching = w.handleCatgirlSwitch('B', '', {switchRevision: 83});
    await idle.promise;
    assert.equal(w.mmdManager.currentModel.url, b);
    failedMesh = w.mmdManager.currentModel.mesh;
    await advanceModelBootTimer(h, 45000);
    assert.equal(w.appState.isSwitchingCatgirl, false);
    assert.equal(w.mmdManager.currentModel.url, b, 'watchdog leaves the failed mesh');
    page.resolve();
    try {
        assert.equal(await startup.ready, true);
        await startup.vrmBoot;
        await new Promise(setImmediate);
        assert.equal(w.mmdModel, a);
        assert.equal(w.mmdManager.currentModel.url, a, 'the mounted model must match the accepted named snapshot');
        assert.notEqual(w.mmdManager.currentModel.mesh, failedMesh, 'same asset does not prove same owner');
        assert.deepEqual(startup.loads, [b, a]);
    } finally {
        resume.resolve();
        assert.equal(await switching, false);
    }
    assert.equal(w.mmdManager.currentModel.url, a, 'retired B must not disturb A when it resumes');
    await w.autoInitMMDOnMainPage();
    assert.deepEqual(startup.loads, [b, a], 'do not reload the healthy A mesh');
});

test('MMD animation completion cannot change the reused manager for a new mesh', async () => {
    const h = harness(), release = deferred();
    h.load('static/mmd/mmd-manager.js');
    const manager = new h.window.MMDManager();
    manager.currentModel = { mesh: {} };
    const lateClip = {};
    manager.animationModule = { async loadAnimation() { await release.promise; return lateClip; } };
    const retired = manager.loadAnimation('/B.vmd');
    manager.currentModel = { mesh: {} };
    manager.animationModule = { async loadAnimation() { return {}; } };
    await manager.loadAnimation('/A.vmd');
    release.resolve();
    assert.equal(await retired, lateClip);
    assert.equal(manager.currentAnimationUrl, '/A.vmd');
});

for (const changePath of [true, false]) {
    test('cold VRM same-name same-revision snapshot respects the accepted asset (changed=' + changePath + ')', {timeout: 5000}, async () => {
        const h = setupReviewWindow('/'), w = h.window, started = deferred(), page = deferred();
        const old = '/static/vrm/A-old.vrm', desired = changePath ? '/static/vrm/A-new.vrm' : old;
        w.__NEKO_MULTI_WINDOW__ = false;
        h.context.fetch = async url => {
            if (String(url).startsWith('/api/config/page_config')) {
                started.resolve();
                await page.promise;
                return {ok: true, json: async () => desktopAvatarConfig('A', 'vrm', 83, desired)};
            }
            // Return the same old role-list asset, even after the finer-grained snapshot arrives.
            if (url === '/api/characters') return {ok: true, json: async () => ({'猫娘': {
                A: {model_type: 'vrm', vrm: old},
            }})};
            return {ok: true, json: async () => ({})};
        };
        const loads = reviewFbAttachVrm(h);
        Object.assign(w.lanlan_config, {lanlan_name: '', model_type: '', live3d_sub_type: ''});
        const ready = w.startPageConfigLoad(), boot = w.initVRMModel();
        await started.promise;
        assert.equal(await w.handleCatgirlSwitch('A', '', {switchRevision: 83}), true);
        assert.equal(w.vrmManager.currentModel.url, old);
        const owner = w.appCharacter.committedPageModelAttempt();
        assert.equal(w.appCharacter.hasCommittedPageModel('A', 83), true);
        page.resolve();
        assert.equal(await ready, true);
        await boot;
        assert.equal(w.vrmModel, desired);
        assert.equal(w.vrmManager.currentModel.url, desired, 'do not leave the old asset mounted beside the new path');
        assert.deepEqual(loads, changePath ? [old, desired] : [old]);
        assert.equal(w.appCharacter.hasCommittedPageModel('A', 83), true, 'the installed asset still belongs to A/83');
        assert.equal(w.appCharacter.committedPageModelAttempt(), owner);
    });
}

for (const [resaved, fails] of [[false, false], [false, true], [true, false], [true, true]]) {
    test(`same-revision MMD tracks its requested refresh (resave at frame=${resaved}, fallback=${fails})`,
        {timeout:5000}, async () => {
            const h = harness(), w = h.window, reading = deferred(), release = deferred();
            const old = '/static/mmd/A/old.pmx', next = '/static/mmd/A/saved.pmx',
                fallback = '/static/mmd/Miku/Miku.pmx';
            const latest = '/static/mmd/A/latest.pmx', atFrame = deferred(), releaseFrame = deferred();
            let accepted = next, reads = 0;
            const model = path => ({...desktopAvatarConfig('A','mmd',83,path),mmd:path});
            const boot = startDesktopAvatarBootstrap(h, undefined, async url => {
                if (String(url).startsWith('/api/config/page_config')) {
                    ++reads; reading.resolve(); await release.promise;
                    return {ok:true,json:async () => model(accepted)};
                }
                if (url === '/api/characters') return {ok:true,json:async () => ({'猫娘':{A:model(old)}})};
                return {ok:true,json:async () => ({})};
            }, false, {
                async mmdLoadModel({url,manager}) {
                    if (url===(resaved ? latest : next) && fails) return (manager.currentModel={url:fallback,mesh:{}});
                },
            });
            w.location={pathname:'/',search:'',href:'https://example.test/'};
            w.__NEKO_MULTI_WINDOW__=false;
            Object.assign(w.lanlan_config,{lanlan_name:'',model_type:'',live3d_sub_type:''});
            await reading.promise;
            assert.equal(await w.handleCatgirlSwitch('A','',{switchRevision:83}),true);
            const attempt=w.appCharacter.committedPageModelAttempt();
            assert.equal(w.appCharacter.hasCommittedPageModel('A',83),true);
            const frame = w._waitForMMDRenderFrame;
            if (resaved) w._waitForMMDRenderFrame = async manager => {
                if (manager.currentModel?.url === next) { atFrame.resolve(); await releaseFrame.promise; }
                return frame(manager);
            };
            release.resolve();
            assert.equal(await boot.ready,true);
            if (resaved) {
                await atFrame.promise;
                assert.equal(w.appCharacter.hasCommittedPageModel('A',83),false,
                    'a normal mount is not marked complete before its render frame');
                accepted = latest;
                assert.equal(await w.reloadPageConfig(),true);
                assert.equal(w.mmdModel,latest);
                releaseFrame.resolve();
            }
            await boot.vrmBoot;
            for (let i=0;i<8;i++) await new Promise(setImmediate);
            assert.equal(w.mmdManager.currentModel.url,fails?fallback:accepted);
            assert.equal(w.appCharacter.hasCommittedPageModel('A',83),!fails);
            assert.equal(w.appCharacter.committedPageModelAttempt(),attempt);
            if (!fails) {
                const before = reads, mounted = w.mmdManager.currentModel;
                w.__nekoInjectedConfig = {lanlan_name:'A',switch_revision:83,model_type:'live3d',live3d_sub_type:'mmd'};
                assert.equal(await vm.runInContext('startMultiWindowPageConfigLoad()',h.context),true);
                assert.equal(reads,before);
                assert.equal(w.mmdManager.currentModel,mounted);
            }
        });
}

for (const resave of [false, true]) test('same desktop IPC reuses a refreshed VRM and its avatar: resaved=' + resave, {timeout: 5000}, async () => {
    const h = setupReviewWindow('/'), w = h.window, pageRequested = deferred(), respond = deferred();
    const old = '/static/vrm/A-old.vrm', desired = '/static/vrm/A-saved.vrm';
    w.__NEKO_MULTI_WINDOW__ = false;
    Object.assign(w.lanlan_config, {lanlan_name: '', model_type: '', live3d_sub_type: ''});
    const latest = '/static/vrm/A-latest.vrm', downloading = deferred(), release = deferred();
    let accepted = desired, reads = 0;
    h.context.fetch = async url => {
        if (String(url).startsWith('/api/config/page_config')) {
            reads++;
            pageRequested.resolve();
            await respond.promise;
            return {ok:true, json:async () => desktopAvatarConfig('A','vrm',83,accepted)};
        }
        if (url === '/api/characters') return {ok:true,json:async () => ({'猫娘':{
            A:{model_type:'vrm',vrm:old,_reserved:{character_uid:UID_A}},
        }})};
        return {ok:true,json:async () => ({})};
    };
    const loads = reviewFbAttachVrm(h);
    if (resave) {
        const load = w.vrmManager._loadModelInternal;
        w.vrmManager._loadModelInternal = async function(url,...args) {
            if (url === desired) { downloading.resolve(); await release.promise; }
            return load.call(this,url,...args);
        };
    }
    const ready = w.startPageConfigLoad(), boot = w.initVRMModel();
    await pageRequested.promise;
    assert.equal(await w.handleCatgirlSwitch('A','',{switchRevision:83}),true);
    respond.resolve();
    assert.equal(await ready,true);
    if (resave) {
        await downloading.promise;
        accepted = latest;
        assert.equal(await w.reloadPageConfig(),true);
        assert.equal(w.vrmModel,latest);
        release.resolve();
    }
    await boot; await new Promise(setImmediate);
    const expected = resave ? [old,desired,latest] : [old,desired];
    assert.deepEqual(loads,expected);
    const before = reads, mounted = w.vrmManager.currentModel;
    assert.equal(mounted.url,accepted);
    const published = [];
    w.appChatAvatar = Object.assign(w.appChatAvatar || {}, {
        async setExternalAvatar(dataUrl, type, options) { published.push([dataUrl,type,options?.displayOnly]); },
    });
    w.__nekoInjectedConfig = {lanlan_name:'A', switch_revision:83,
        avatarDataUrl:'data:image/png;base64,fixture', avatarModelType:'vrm'};
    assert.equal(await vm.runInContext('startMultiWindowPageConfigLoad()',h.context),true);
    assert.deepEqual(published,[['data:image/png;base64,fixture','vrm',true]]);
    assert.equal(reads,before,'matching IPC reuses ownership instead of scheduling another full model read');
    assert.deepEqual(loads,expected);
    assert.equal(w.vrmManager.currentModel,mounted);
});

test('renderer refresh cannot register a stale manager, token, owner or unproven mount', {timeout: 5000}, async () => {
    const h = setupReviewWindow('/'), w = h.window;
    w.__NEKO_MULTI_WINDOW__ = false;
    Object.assign(w.lanlan_config, {lanlan_name: '', model_type: '', live3d_sub_type: ''});
    h.context.fetch = async url => url === '/api/characters'
        ? {ok:true,json:async () => ({'猫娘':{A:{model_type:'vrm',vrm:'/A.vrm'}}})}
        : {ok:true,json:async () => ({})};
    reviewFbAttachVrm(h);
    assert.equal(await w.handleCatgirlSwitch('A','',{switchRevision:83}),true);
    const manager = w.vrmManager, previous = manager.currentModel.vrm;
    const attempt = w.appCharacter.committedPageModelAttempt();
    const mounted = {};
    const token = ++manager._activeLoadToken;
    manager.currentModel = {url:'/new-A.vrm',vrm:mounted};
    const valid = {attempt,manager,token,previous,mounted};
    for (const stale of [
        {manager:{_activeLoadToken:token}}, {token:token-1}, {attempt:attempt+1},
        {previous:{}}, {mounted:{}},
    ]) {
        w.appCharacter.recordCommittedRendererRefresh('A','vrm',{...valid,...stale});
        assert.equal(w.appCharacter.hasCommittedPageModel('A',83),false);
    }
    w.appState.isSwitchingCatgirl = true;
    w.appCharacter.recordCommittedRendererRefresh('A','vrm',valid);
    w.appState.isSwitchingCatgirl = false;
    assert.equal(w.appCharacter.hasCommittedPageModel('A',83),false);
    // A new token invalidates the previously valid proof while it waits for settlement.
    ++manager._activeLoadToken;
    w.dispatchEvent(new h.context.Event('neko-character-switch-settled'));
    await new Promise(setImmediate);
    assert.equal(w.appCharacter.hasCommittedPageModel('A',83),false);
    w.appCharacter.recordCommittedRendererRefresh('A','vrm',{...valid,token:manager._activeLoadToken});
    assert.equal(w.appCharacter.hasCommittedPageModel('A',83),true);
    assert.equal(w.appCharacter.committedPageModelAttempt(),attempt);
    assert.equal(w.lanlan_config.switch_revision,83);
});

test('same-character HTTP refresh still fills a cold VRM model path without a switch attempt', async () => {
    const h = harness(), calls = avatarCalls(h);
    h.context.URLSearchParams = URLSearchParams;
    h.window.location.pathname = '/';
    let path = '';
    h.context.fetch = async () => ({ ok: true, json: async () => ({ success: true, lanlan_name: 'A',
        switch_revision: 710, model_type: 'live3d', live3d_sub_type: 'vrm', model_path: path }) });
    h.load('static/js/index.js'); h.load('static/app/app-character.js');
    assert.equal(await h.window.startPageConfigLoad(), true);
    path = '/A.vrm';
    assert.equal(await h.window.reloadPageConfig(), true);
    assert.equal(h.window.vrmModel, path);
    assert.deepEqual(calls, []);
});

test('MMD startup restores the original settings after watchdog rollback between roles sharing the same asset', async () => {
    const h = harness(), firstSettings = deferred(), earlyStarted = deferred();
    const waitingIdle = deferred(), idleStarted = deferred();
    const shared = '/static/mmd/shared/avatar.pmx';
    const cfgA = desktopAvatarConfig('A', 'mmd', 82, shared);
    const cfgB = desktopAvatarConfig('B', 'mmd', 83, shared);
    let settingsA = 0, failedManager, attempts = 0;
    const startup = startDesktopAvatarBootstrap(
        h,
        { lanlan_name: 'A', switch_revision: 82, model_type: 'live3d', live3d_sub_type: 'mmd' },
        async url => {
            if (String(url).startsWith('/api/config/page_config')) return { json: async () => cfgA };
            if (url.endsWith('/A/mmd_settings')) {
                settingsA++;
                if (settingsA === 1) {
                    earlyStarted.resolve();
                    await firstSettings.promise;
                }
                return { ok: true, json: async () => ({ success: true, settings: { physics: { enabled: false, strength: 0.4 } } }) };
            }
            if (url.endsWith('/B/mmd_settings')) {
                return { ok: true, json: async () => ({ success: true, settings: { physics: { enabled: true, strength: 1.8 } } }) };
            }
            if (url === '/api/characters') return { ok: true, json: async () => ({ ['猫娘']: {
                A: { ...cfgA, mmd: shared, _reserved: { character_uid: UID_A } },
                B: { ...cfgB, mmd: shared, mmd_idle_animation: '/B.vmd', _reserved: { character_uid: UID_B } },
            } }) };
            return { ok: true, json: async () => ({}) };
        },
        false,
        {
            mmdLoadModel: async ({ url, manager }) => {
                const character = (++attempts === 1) ? 'B' : 'A';
                manager.applySettings = settings => { manager.appliedPhysics = settings.physics ?? null; };
                manager.currentModel = { url, mesh: {}, character };
                manager.loadAnimation = async animation => {
                    assert.equal(animation, '/B.vmd');
                    idleStarted.resolve();
                    await waitingIdle.promise;
                };
                manager.playAnimation = () => {};
                if (character === 'B') failedManager = manager;
                return manager.currentModel;
            },
        },
    );
    assert.equal(await startup.ready, true);
    await earlyStarted.promise;
    const originalManager = h.window.mmdManager;
    const takeover = h.window.handleCatgirlSwitch('B', 'A', { switchRevision: 83 });
    await idleStarted.promise;
    assert.equal(failedManager.currentModel.character, 'B', 'the failed takeover already mounted its mesh');
    const staleMesh = failedManager.currentModel.mesh;
    assert.equal(failedManager.appliedPhysics.strength, 1.8);
    assert.ok(originalManager._isDisposed);
    const watchdog = [...h.timers.values()].find(x => x.delay === 45000);
    assert.ok(watchdog);
    watchdog.callback();
    assert.equal(h.window.lanlan_config.lanlan_name, 'A');
    assert.equal(h.window.appCharacter.needsCurrentCharacterRecovery('A', { fromSnapshot: true }), true);
    firstSettings.resolve();
    waitingIdle.resolve();
    assert.equal(await takeover, false);
    await new Promise(setImmediate);
    const restoredManager = h.window.mmdManager;
    assert.notEqual(restoredManager, originalManager);
    assert.equal(restoredManager, failedManager, 'reuse the live renderer, not its failed owner');
    assert.equal(restoredManager?.currentModel?.character, 'A');
    assert.equal(restoredManager.currentModel.url, shared);
    assert.notEqual(restoredManager.currentModel.mesh, staleMesh);
    assert.equal(restoredManager.physicsStrength, 0.4);
    assert.deepEqual([settingsA, attempts], [2, 2]);
    assert.equal(h.window.appCharacter.needsCurrentCharacterRecovery('A', { fromSnapshot: true }), false);
    assert.equal(await h.window.handleCatgirlSwitch('A', 'B', { switchRevision: 84 }), true);
    assert.equal(await h.window.handleCatgirlSwitch('A', 'A', { switchRevision: 84 }), true);
    assert.deepEqual([settingsA, attempts], [2, 2], 'healthy shared-file recovery absorbs repeated replay');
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
    initWebSocketInContext(h.context);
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



test('pinned preview keeps committed receipt ordering across a revision-zero projection', async () => {
    const h = harness(), w = h.window, calls = avatarCalls(h), originalFetch = h.context.fetch;
    h.context.URLSearchParams = URLSearchParams;
    w.location.pathname = '/web_chat_compact'; w.location.search = '?lanlan_name=A';
    // Cold HTTP learns the authoritative high-water before app-character is loaded.
    let revision = 902;
    h.context.fetch = async (url, options) => String(url).startsWith('/api/config/page_config')
        ? { json: async () => desktopAvatarConfig('A', 'live2d', revision, '/A.model3.json') }
        : originalFetch(url, options);
    h.load('static/js/index.js');
    assert.equal(await w.reloadPageConfig(), true);
    revision = 0;
    assert.equal(await w.reloadPageConfig(), true);
    assert.equal(w.lanlan_config.switch_revision, 0);
    h.load('static/app/app-character.js');
    const deliver = loadSwitchRelay(h);
    const receipt = revision => deliver({ data: { action: 'catgirl_switched', new_catgirl: 'B', old_catgirl: 'A',
        switch_revision: revision, timestamp: 2000 } });
    await receipt(901);
    await new Promise(setImmediate);
    assert.deepEqual(calls, [], 'a late delivery predating 902 must not start an attempt');
    assert.equal(w.lanlan_config.lanlan_name, 'A');
    await receipt(903);
    await new Promise(setImmediate);
    assert.equal(calls[0]?.[0], 'begin', 'a genuine later receipt is still actionable');
});


for (const [priorCommits, latest] of [[false, 'D'], [true, 'D'], [true, 'C']]) {
    test('queued page-model handoff recovers after replay rollback (prior committed: ' + priorCommits + ', latest: ' + latest + ')', async () => {
        const h = harness(), calls = avatarCalls(h), entered = deferred(), firstConfig = deferred(), firstSwitch = deferred();
        const path = '/static/vrm/' + latest + '-84.vrm', model = desktopAvatarConfig(latest, 'vrm', 84, path);
        let pageReads = 0, switchReads = 0;
        const startup = startDesktopAvatarBootstrap(h, { lanlan_name: 'B', switch_revision: 82 }, async url => {
            if (String(url).startsWith('/api/config/page_config')) {
                if (++pageReads === 1) { entered.resolve(); await firstConfig.promise; }
                return { ok: true, json: async () => model };
            }
            if (url === '/api/characters') {
                if (++switchReads === 1) {
                    await firstSwitch.promise;
                    if (priorCommits) {
                        const c = desktopAvatarConfig('C', 'vrm', 83, '/static/vrm/C.vrm');
                        return { ok: true, json: async () => ({ '猫娘': { C: { ...c, vrm: c.model_path } } }) };
                    }
                }
                if (switchReads <= 2) return { ok: false, status: 503, json: async () => ({}) };
                return { ok: true, json: async () => ({ '猫娘': { [latest]: { ...model, vrm: path } } }) };
            }
            return { ok: true, json: async () => ({}) };
        });
        await entered.promise;
        const prior = h.window.handleCatgirlSwitch('C', 'B', { switchRevision: 83 });
        await new Promise(setImmediate);
        assert.equal(switchReads, 1);
        firstConfig.resolve(); await new Promise(setImmediate);
        assert.equal(h.window.appState._pendingCatgirlSwitch?.newCatgirl, latest);
        assert.equal([...h.timers.values()].some(t => t.delay === 600), false);
        firstSwitch.resolve(); await prior; await new Promise(setImmediate);
        assert.deepEqual(calls.map(c => c[0]), ['begin', priorCommits ? 'commit' : 'rollback', 'begin', 'rollback']);
        assert.equal(h.window.appState.isSwitchingCatgirl, false);
        // The production handoff observes settlement on its 50ms wait tick.
        const observation = [...h.timers.entries()].find(([, t]) => t.delay === 50);
        if (observation) {
            h.timers.delete(observation[0]); observation[1].callback(); await new Promise(setImmediate);
        }
        assert.ok([...h.timers.values()].some(t => t.delay === 600), 'a failed replay must return ownership to the bounded bootstrap retry');
        await advanceModelBootTimer(h, 600);
        assert.equal(await startup.ready, true, 'the recovered bootstrap publishes readiness, not just a visible model');
        await startup.vrmBoot; await new Promise(setImmediate);
        assert.equal(pageReads, 2);
        assert.equal(h.window.__nekoPageModelConfigPending, null);
        assert.equal(h.window.lanlan_config.lanlan_name, latest);
        assert.deepEqual(startup.loads, priorCommits ? ['/static/vrm/C.vrm', path] : [path]);
    });
}


for (const succeeds of [false, true]) test('MMD startup rechecks immediately before load: takeover success=' + succeeds, async () => {
    const h = harness(), entered = deferred(), release = deferred(), releaseSwitch = deferred();
    const path = '/static/mmd/A.pmx', other = '/static/mmd/C.pmx';
    let armed = false, switching, collided = false;
    const startup = startDesktopAvatarBootstrap(h, { lanlan_name: 'A', switch_revision: 82 }, async url => {
        if (String(url).startsWith('/api/config/page_config')) return { json: async () => desktopAvatarConfig('A', 'mmd', 82, path) };
        if (url.endsWith('/A/mmd_settings')) { entered.resolve(); await release.promise; return {ok: false}; }
        if (url === '/api/characters') {
            await releaseSwitch.promise;
            if (!succeeds) return {ok: false};
            return {ok: true, json: async () => ({ '猫娘': { C: {model_type: 'mmd', mmd: other} } })};
        }
        return {ok: true, json: async () => ({})};
    }, false, { mmdLoadModel({url}) { if (url === path && h.window.appState.isSwitchingCatgirl) collided = true; } });
    await startup.ready; await entered.promise;
    // Interleave a real incoming switch between the async ownership helper and its caller.
    Object.defineProperty(h.window, 'mmdModel', {configurable: true, get() {
        if (armed) { armed = false; queueMicrotask(() => { switching = h.window.handleCatgirlSwitch('C', 'A', {switchRevision: 83}); }); }
        return path;
    }, set() {}});
    armed = true; release.resolve(); await new Promise(setImmediate);
    assert.ok(switching);
    releaseSwitch.resolve(); assert.equal(await switching, succeeds);
    const settle=[...h.timers.entries()].find(([,t])=>t.delay===50);
    if (settle) {h.timers.delete(settle[0]);settle[1].callback();await new Promise(setImmediate);}
    assert.deepEqual(startup.loads, [succeeds ? other : path], 'rollback must still resume the old current model');
    assert.equal(collided, false, 'a cold load must not start while the switch owns the renderer');
});

test('a VRM path refreshed during Three.js startup loads only the fresh asset at the same revision', async () => {
    const h = harness(), entered = deferred(), resume = deferred();
    const first = '/static/vrm/B-old.vrm', fresh = '/static/vrm/B-fresh.vrm';
    let path = first;
    const startup = startDesktopAvatarBootstrap(h, { lanlan_name: 'B', switch_revision: 82 }, async url => {
        if (String(url).startsWith('/api/config/page_config')) return { json: async () => desktopAvatarConfig('B', 'vrm', 82, path) };
        return { ok: true, json: async () => ({}) };
    });
    h.window.vrmManager.initThreeJS = async () => { entered.resolve(); await resume.promise; };
    await startup.ready; await entered.promise;
    path = fresh;
    assert.equal(await h.window.reloadPageConfig(), true);
    assert.equal(h.window.vrmModel, fresh);
    resume.resolve(); await startup.vrmBoot; await new Promise(setImmediate);
    assert.deepEqual(startup.loads, [fresh]);
    assert.equal(h.window.vrmManager.currentModel.url, fresh);
});

for (const takeover of [false, true]) test('late VRM load confirms only its own mounted model (takeover: ' + takeover + ')', async () => {
    const h = harness(), entered = deferred(), resume = deferred(), restored = [];
    const a = '/static/vrm/A.vrm', b = '/static/vrm/B.vrm';
    const startup = startDesktopAvatarBootstrap(h, { lanlan_name: 'A', switch_revision: 82 }, async url => {
        if (String(url).startsWith('/api/config/page_config')) return { json: async () => desktopAvatarConfig('A', 'vrm', 82, a) };
        return { ok: true, json: async () => url === '/api/characters' ? {'猫娘': {B: {model_type: 'vrm', vrm: b}}} : {} };
    });
    const w = h.window, manager = w.vrmManager;
    const load = manager._loadModelInternal;
    manager._loadModelInternal = async function (url, options, token) {
        if (url === a) { entered.resolve(); await resume.promise; }
        return load.call(this, url, options, token);
    };
    const confirm = w.appCharacter.confirmRestoredRenderer;
    w.appCharacter.confirmRestoredRenderer = (...args) => {restored.push(args); return confirm(...args);};
    await startup.ready; await entered.promise;
    if (takeover) assert.equal(await w.handleCatgirlSwitch('B', 'A', {switchRevision: 83}), true);
    resume.resolve(); await startup.vrmBoot;
    assert.equal(manager.currentModel.url, takeover ? b : a);
    assert.equal(restored.length, takeover ? 0 : 1);
    if (!takeover) assert.equal(restored[0][2], manager.currentModel.vrm);
});

for (const failFirstFresh of [false, true]) test('a B/83 central commit cannot retire the in-flight B/84 IPC model snapshot (fresh read fails initially: ' + failFirstFresh + ')', async () => {
    const h = harness(), olderStarted = deferred(), releaseOlder = deferred(), snapshotStarted = deferred(), releaseSnapshot = deferred();
    const older = '/static/vrm/B-rev83.vrm', fresh = '/static/vrm/B-rev84.vrm';
    const snapshotPath = '/static/vrm/B-snapshot-before-last-save.vrm';
    let roles = 0;
    const startup = startDesktopAvatarBootstrap(h, undefined, async url => {
        if (String(url).startsWith('/api/config/page_config')) {
            snapshotStarted.resolve();
            await releaseSnapshot.promise;
            return { json: async () => desktopAvatarConfig('B', 'vrm', 84, snapshotPath) };
        }
        if (url === '/api/characters') {
            if (++roles === 1) {
                olderStarted.resolve();
                await releaseOlder.promise;
            }
            if (roles === 2 && failFirstFresh) return { ok: false };
            const path = roles === 1 ? older : fresh;
            return { ok: true, json: async () => ({ '猫娘': { B: { model_type: 'vrm', vrm: path } } }) };
        }
        return { ok: true, json: async () => ({}) };
    });
    const w = h.window;
    Object.assign(w.lanlan_config, { lanlan_name: 'A', switch_revision: 82 });
    const oldSwitch = w.handleCatgirlSwitch('B', 'A', { switchRevision: 83 });
    await olderStarted.promise;
    w.dispatchEvent(new h.context.CustomEvent('neko:config-injected', { detail: {lanlan_name: 'B', switch_revision: 84} }));
    await snapshotStarted.promise;
    assert.equal(w.__nekoPageModelConfigPending.revision, 84);
    releaseOlder.resolve();
    assert.equal(await oldSwitch, true);
    const retained = w.__nekoPageModelConfigPending?.revision;
    assert.equal(w.vrmManager.currentModel.url, older);
    let ready = 'pending';
    startup.ready.then(result => { ready = result; });
    await new Promise(setImmediate);
    const stillWaiting = ready;
    releaseSnapshot.resolve();
    if (failFirstFresh) {
        await new Promise(setImmediate);
        assert.equal(ready, 'pending', 'a failed newer model load is not readiness');
        await advanceModelBootTimer(h, 600);
    }
    assert.equal(await startup.ready, true, 'the newer full snapshot must actually settle as successful');
    await startup.vrmBoot;
    assert.equal(retained, 84, 'B/83 may not retire the B/84 boot');
    assert.equal(stillWaiting, 'pending', 'B/83 is not B/84 page readiness');
    assert.deepEqual(startup.loads, [older, fresh]);
    assert.deepEqual([w.lanlan_config.lanlan_name, w.lanlan_config.switch_revision, w.vrmManager.currentModel.url],
        ['B', 84, fresh]);
    assert.equal(w.appCharacter.hasCommittedPageModel('B', 84), true);
    const published = w.vrmModel;
    // The same startup entrypoint is called again by tutorial-model recovery.
    // It must not fall back to the sample or the earlier HTTP snapshot.
    await w.initVRMModel();
    assert.equal(w.vrmManager.currentModel.url, fresh, 'later startup must load the committed B/84 asset');
    assert.equal(published, fresh, 'publish the actual mounted asset, not the earlier HTTP snapshot');
    assert.deepEqual(startup.loads, [older, fresh, fresh]);
});

for (const failStale of [false, true]) test('VRM startup follows an authoritative path change during the model load (old failure: ' + failStale + ')', async () => {
    const h = harness(), entered = deferred(), finish = deferred(), requested = [], confirmed = [];
    const first = '/static/vrm/B-old.vrm', fresh = '/static/vrm/B-fresh.vrm';
    let path = first;
    const startup = startDesktopAvatarBootstrap(h, { lanlan_name: 'B', switch_revision: 82 }, async url => {
        if (String(url).startsWith('/api/config/page_config')) return { json: async () => desktopAvatarConfig('B', 'vrm', 82, path) };
        return { ok: true, json: async () => ({}) };
    });
    const w = h.window, manager = w.vrmManager;
    const load = manager._loadModelInternal;
    manager._loadModelInternal = async function (url, options, token) {
        requested.push(url);
        if (url === first) {
            entered.resolve(); await finish.promise;
            if (failStale) throw new Error('saved path replaced the old asset');
        }
        return load.call(this, url, options, token);
    };
    const confirm = w.appCharacter.confirmRestoredRenderer;
    w.appCharacter.confirmRestoredRenderer = (...args) => {
        confirmed.push(manager.currentModel?.url);
        return confirm(...args);
    };
    await startup.ready;
    await entered.promise;
    path = fresh;
    assert.equal(await w.reloadPageConfig(), true);
    assert.deepEqual([w.lanlan_config.switch_revision, w.vrmModel], [82, fresh]);
    finish.resolve();
    await startup.vrmBoot; await new Promise(setImmediate);
    assert.deepEqual(requested, [first, fresh]);
    assert.equal(manager.currentModel.url, fresh);
    assert.deepEqual(confirmed, [fresh]);
    assert.equal(w._isVRMLoading, false);
});

for (const succeeds of [false, true]) test('VRM startup rechecks ownership in the actual load turn (takeover success: ' + succeeds + ')', async () => {
    const h = harness(), switchEntered = deferred(), switchReleased = deferred();
    const first = '/static/vrm/A.vrm', other = '/static/mmd/C.pmx';
    let armed = false, started, switching = false;
    const w = h.window;
    const startup = startDesktopAvatarBootstrap(h, { lanlan_name: 'A', switch_revision: 82 }, async url => {
        if (String(url).startsWith('/api/config/page_config')) return { json: async () => desktopAvatarConfig('A', 'vrm', 82, first) };
        if (url === '/api/characters' && switching) {
            switchEntered.resolve();
            await switchReleased.promise;
            if (!succeeds) return { ok: false };
            return { ok: true, json: async () => ({ '猫娘': { C: { model_type: 'mmd', mmd: other } } }) };
        }
        return { ok: true, json: async () => ({}) };
    });
    w.vrmManager.initThreeJS = async () => { armed = true; };
    // Run the real switch in the microtask between the async owner's
    // positive result and the caller resuming; hold its actual role read.
    Object.defineProperty(w.appState, 'isSwitchingCatgirl', { configurable: true,
        get() {
            if (armed) {
                armed = false;
                queueMicrotask(() => { started = w.handleCatgirlSwitch('C', 'A', { switchRevision: 83 }); });
            }
            return switching;
        },
        set(value) { switching = value; }
    });
    await startup.ready; await switchEntered.promise; await new Promise(setImmediate);
    const whileSwitchOwnsRenderer = startup.loads.slice();
    switchReleased.resolve(); assert.equal(await started, succeeds);
    const settle = [...h.timers.entries()].find(([,t]) => t.delay === 50);
    if (settle) { h.timers.delete(settle[0]); settle[1].callback(); }
    await startup.vrmBoot;
    assert.deepEqual(whileSwitchOwnsRenderer, [], 'stale startup must never call loadModel inside a live switch');
    assert.deepEqual(startup.loads, [succeeds ? other : first], 'a failed handoff must still resume the only cold VRM');
});

test('VRM startup path refresh has a bounded retry budget under continuous saves', async () => {
    const h = harness(), requested = [], confirmed = [];
    let sequence = 0;
    const path = () => '/static/vrm/current-' + sequence + '.vrm';
    const startup = startDesktopAvatarBootstrap(h, { lanlan_name: 'B', switch_revision: 82 }, async url => {
        if (String(url).startsWith('/api/config/page_config')) return { json: async () => desktopAvatarConfig('B', 'vrm', 82, path()) };
        return { ok: true, json: async () => ({}) };
    });
    const w = h.window, manager = w.vrmManager, load = manager._loadModelInternal;
    manager._loadModelInternal = async function (url, options, token) {
        requested.push(url);
        // Hard cap in the fixture only, so a broken unbounded retry cannot hang Node.
        if (requested.length > 6) throw new Error('unexpected retry loop');
        const result = await load.call(this, url, options, token);
        ++sequence;
        await w.reloadPageConfig();
        return result;
    };
    const confirm = w.appCharacter.confirmRestoredRenderer;
    w.appCharacter.confirmRestoredRenderer = (...args) => {
        confirmed.push(manager.currentModel?.url);
        return confirm(...args);
    };
    assert.equal(await startup.ready, true);
    await startup.vrmBoot; await new Promise(setImmediate);
    assert.ok(requested.length > 1 && requested.length <= 3, 'refreshes retry, but at most twice per startup chain');
    assert.deepEqual(confirmed, []);
    assert.equal(w._isVRMLoading, false);
});

test('same-name VRM replay retires the old loader through the real manager token', async () => {
    const h = harness(), entered = deferred(), release = deferred(), confirmed = [], requested = [];
    const oldPath = '/static/vrm/A-rev82.vrm', latest = '/static/vrm/A-rev84.vrm';
    const startup = startDesktopAvatarBootstrap(h, { lanlan_name: 'A', switch_revision: 82 }, async url => {
        if (String(url).startsWith('/api/config/page_config')) return { json: async () => desktopAvatarConfig('A', 'vrm', 82, oldPath) };
        return { ok: true, json: async () => ({'猫娘': { A: { model_type: 'vrm', vrm: latest } } }) };
    });
    const w = h.window, sameManager = w.vrmManager, load = sameManager._loadModelInternal;
    sameManager._loadModelInternal = async function (url, options, token) {
        requested.push(url);
        if (url === oldPath) { entered.resolve(); await release.promise; }
        return load.call(this, url, options, token);
    };
    const confirm = w.appCharacter.confirmRestoredRenderer;
    w.appCharacter.confirmRestoredRenderer = (...args) => { confirmed.push(args); return confirm(...args); };
    await startup.ready; await entered.promise;
    // Use the same public handler options as pending replay, retaining the same
    // name and manager so either check alone cannot catch the stale load.
    assert.equal(await w.handleCatgirlSwitch('A', 'A', { switchRevision: 84, forceReload: true }), true);
    assert.equal(w.vrmManager, sameManager);
    assert.equal(w.lanlan_config.lanlan_name, 'A');
    release.resolve();
    await startup.vrmBoot;
    assert.equal(sameManager.currentModel.url, latest);
    assert.deepEqual(confirmed, []);
    await new Promise(setImmediate);
    assert.deepEqual(requested, [oldPath, latest], 'retired startup may not schedule its own retry for the successor asset');
});

for (const takeoverSucceeds of [false, true]) test('post-load VRM path reconciliation survives only a failed takeover (' + takeoverSucceeds + ')', async () => {
    const h = harness(), oldEntered = deferred(), releaseOld = deferred(), switchEntered = deferred(), releaseSwitch = deferred();
    const older = '/static/vrm/A-old.vrm', fresh = '/static/vrm/A-fresh.vrm', other = '/static/vrm/C.vrm';
    const w = h.window, requested = [], confirmed = [];
    let snapshotPath = older, armed = false, switching = false, started;
    const startup = startDesktopAvatarBootstrap(h, {lanlan_name: 'A', switch_revision: 82}, async url => {
        if (String(url).startsWith('/api/config/page_config')) {
            return {json: async () => desktopAvatarConfig('A', 'vrm', 82, snapshotPath)};
        }
        if (url === '/api/characters' && switching) {
            switchEntered.resolve();
            await releaseSwitch.promise;
            if (!takeoverSucceeds) return {ok: false};
            return {ok: true, json: async () => ({'猫娘': {C: {model_type: 'vrm', vrm: other}}})};
        }
        return {ok: true, json: async () => ({})};
    });
    const manager = w.vrmManager, originalLoad = manager._loadModelInternal;
    manager._loadModelInternal = async function (url, options, token) {
        requested.push(url);
        if (url === older) { oldEntered.resolve(); await releaseOld.promise; }
        const result = await originalLoad.call(this, url, options, token);
        if (url === older) armed = true;
        return result;
    };
    const confirm = w.appCharacter.confirmRestoredRenderer;
    w.appCharacter.confirmRestoredRenderer = (...args) => {
        confirmed.push(manager.currentModel?.url); return confirm(...args);
    };
    // Deliver an actual central receipt in the microtask between the old
    // boot's post-load ownership observation and its continuation.
    Object.defineProperty(w.appState, 'isSwitchingCatgirl', {configurable: true,
        get() {
            if (armed) {
                armed = false;
                queueMicrotask(() => {started = w.handleCatgirlSwitch('C', 'A', {switchRevision: 83});});
            }
            return switching;
        },
        set(value) {switching = value;}
    });
    await startup.ready; await oldEntered.promise;
    snapshotPath = fresh;
    assert.equal(await w.reloadPageConfig(), true);
    assert.deepEqual([w.lanlan_config.switch_revision, w.vrmModel], [82, fresh]);
    releaseOld.resolve(); await switchEntered.promise; await new Promise(setImmediate);
    assert.deepEqual(requested, [older], 'do not interfere while central switch still owns the renderer');
    releaseSwitch.resolve(); assert.equal(await started, takeoverSucceeds);
    const tick = [...h.timers.entries()].find(([, t]) => t.delay === 50);
    if (tick) {h.timers.delete(tick[0]);tick[1].callback();}
    await startup.vrmBoot; await new Promise(setImmediate);
    assert.deepEqual(requested, [older, takeoverSucceeds ? other : fresh]);
    assert.equal(w.lanlan_config.lanlan_name, takeoverSucceeds ? 'C' : 'A');
    assert.equal(manager.currentModel.url, takeoverSucceeds ? other : fresh);
    assert.deepEqual(confirmed, takeoverSucceeds ? [] : [fresh]);
});

for (const [phase, outcome] of [
    ['scheduled', 'failure'], ['scheduled', 'new role'],
    ['started', 'failure'], ['started', 'same name, newer token'],
    ['started', 'same name, MMD']
]) test('saved VRM retry retains the same owner across a ' + phase + ' takeover (' + outcome + ')', async () => {
    const h = harness(), w = h.window, requested = [], confirmed = [];
    const p1 = '/static/vrm/A-before-save.vrm', p2 = '/static/vrm/A-saved.vrm';
    const changedRenderer = outcome === 'same name, MMD';
    const winner = changedRenderer ? '/static/mmd/A-successor.pmx' : '/static/vrm/successor.vrm';
    const oldEntered = deferred(), releaseOld = deferred(), switchEntered = deferred(), releaseSwitch = deferred();
    const releaseRetry = deferred();
    const target = outcome.startsWith('same name') ? 'A' : 'C';
    let configured = p1, threeCalls = 0, reachedRetry = false, switching, armed = false, loading = false;
    const startSwitch = () => {
        switching = w.handleCatgirlSwitch(target, 'A', { switchRevision: 83, forceReload: target === 'A' });
    };

    if (phase === 'scheduled') {
        Object.defineProperty(w, '_isVRMLoading', { configurable: true, get() { return loading; },
            set(value) {
                loading = value;
                if (!value && armed) { armed = false; queueMicrotask(startSwitch); }
            }
        });
    }
    const startup = startDesktopAvatarBootstrap(h, {lanlan_name: 'A', switch_revision: 82}, async url => {
        if (String(url).startsWith('/api/config/page_config')) {
            return {json: async () => desktopAvatarConfig('A', 'vrm', 82, configured)};
        }
        if (url === '/api/characters' && w.appState.isSwitchingCatgirl) {
            switchEntered.resolve(); await releaseSwitch.promise;
            if (outcome === 'failure') return {ok: false};
            const model = changedRenderer ? {model_type: 'mmd', mmd: winner} : {model_type: 'vrm', vrm: winner};
            return {ok: true, json: async () => ({'猫娘': {[target]: model}})};
        }
        return {ok: true, json: async () => ({})};
    });
    const manager = w.vrmManager, load = manager._loadModelInternal;
    if (phase === 'started') manager.initThreeJS = async () => {
        // The retry has already selected its renderer and path at this await.
        if (++threeCalls === 2) { reachedRetry = true; await releaseRetry.promise; }
    };
    manager._loadModelInternal = async function (url, options, token) {
        requested.push(url);
        if (url === p1) { oldEntered.resolve(); await releaseOld.promise; }
        return load.call(this, url, options, token);
    };
    const confirm = w.appCharacter.confirmRestoredRenderer;
    w.appCharacter.confirmRestoredRenderer = (...args) => {
        confirmed.push(manager.currentModel?.url); return confirm(...args);
    };

    assert.equal(await startup.ready, true);
    await oldEntered.promise;
    configured = p2;
    assert.equal(await w.reloadPageConfig(), true);
    assert.deepEqual([w.lanlan_config.switch_revision, w.vrmModel], [82, p2]);
    armed = phase === 'scheduled';
    releaseOld.resolve();
    if (phase === 'started') {
        await new Promise(setImmediate);
        assert.equal(reachedRetry, true, 'the second startup must reach its actual Three.js wait');
        startSwitch();
    }
    await switchEntered.promise; await new Promise(setImmediate);
    assert.deepEqual(requested, [p1], 'the saved path cannot start while the central switch owns the runtime');
    releaseSwitch.resolve(); assert.equal(await switching, outcome !== 'failure');
    if (phase === 'started') releaseRetry.resolve();
    for (const [id,timer] of [...h.timers.entries()]) {
        if (timer.delay === 50) { h.timers.delete(id); timer.callback(); }
    }
    await startup.vrmBoot; await new Promise(setImmediate);
    const final = outcome === 'failure' ? p2 : winner;
    assert.deepEqual(requested, changedRenderer ? [p1] : [p1, final]);
    assert.deepEqual(startup.loads, [p1, final]);
    assert.equal(w.lanlan_config.lanlan_name, outcome === 'failure' ? 'A' : target);
    assert.equal(w.vrmManager, manager);
    if (changedRenderer) assert.equal(w.mmdManager.currentModel.url, final);
    else assert.equal(manager.currentModel.url, final);
    assert.deepEqual(confirmed, outcome === 'failure' ? [p2] : []);
    assert.equal(w._isVRMLoading, false);
});

function setupReviewWindow(pathname, search = '') {
    const h = harness();
    h.context.URL = URL;
    h.context.URLSearchParams = URLSearchParams;
    h.context.AbortController = AbortController;
    h.window.__NEKO_MULTI_WINDOW__ = true;
    h.window.location = {pathname, search, href: 'https://example.test' + pathname + search};
    return h;
}

for (const [pathname, source, consumer, explicit] of [
    ['/web_chat_compact', 'cached', 'loaded', false],
    ['/focus', 'event', 'loaded', false],
    ['/toast', 'cached', 'pending', false],
    ['/web_chat_compact', 'cached', 'loaded', true],
]) test('review 070a restores same-role IPC avatar while the model waits (' + pathname + ', ' + source + ', ' + consumer + ', explicit=' + explicit + ')', {timeout: 5000}, async () => {
    const h = setupReviewWindow(pathname, explicit ? '?lanlan_name=A' : '');
    const w = h.window, began = deferred(), release = deferred();
    const detail = {lanlan_name: 'A', avatarDataUrl: 'data:image/png;base64,YWJj', avatarModelType: 'vrm',
        ...(!explicit ? {switch_revision: 82} : {})};
    const shown = [];
    if (consumer === 'loaded') w.appChatAvatar = {setExternalAvatar(...args) {shown.push(args);}};
    if (source === 'cached') w.__nekoInjectedConfig = detail;
    h.context.fetch = async url => {
        assert.ok(String(url).startsWith('/api/config/page_config?'));
        began.resolve(); await release.promise;
        return {ok: true,json: async () => desktopAvatarConfig('A','vrm',explicit ? 0 : 82,'/A/model.vrm')};
    };
    h.load('static/js/index.js');
    const loading = w.startPageConfigLoad();
    if(source==='event'){
        await new Promise(setImmediate);
        w.dispatchEvent(new h.context.CustomEvent('neko:config-injected',{detail}));
    }
    await began.promise;
    let ready = 'pending';
    w.pageConfigReady.then(v => {ready=v;});
    await new Promise(setImmediate);
    assert.equal(ready,'pending');
    assert.ok(!w.vrmModel, 'avatar receipt is not model configuration');
    if (consumer === 'loaded') {
        assert.deepEqual(shown.map(([url, type, options]) => [url, type, options?.displayOnly]),
            [[detail.avatarDataUrl, detail.avatarModelType, true]]);
    } else {
        assert.deepEqual([w.__nekoPendingAvatar?.dataUrl, w.__nekoPendingAvatar?.modelType,
            w.__nekoPendingAvatar?.displayOnly], [detail.avatarDataUrl, detail.avatarModelType, true]);
    }
    release.resolve();
    assert.equal(await loading,true);
    assert.equal(w.vrmModel,'/A/model.vrm');
    if(consumer==='loaded') assert.equal(shown.length,1);
});

for (const order of ['already-loaded', 'loads-late']) {
    test('review 070a injected IPC portrait stays in the local popup (' + order + ')', async () => {
        const h = setupReviewWindow('/web_chat_compact'), w = h.window;
        const release = deferred(), writes = [], saved = [];
        const dataUrl = 'data:image/png;base64,YQ==';
        w.__nekoInjectedConfig = {lanlan_name: 'A', switch_revision: 82, avatarModelType: 'vrm', avatarDataUrl: dataUrl};
        const dom = w.appState.dom = {
            chatAvatarPreviewCard: {hidden: false},
            chatAvatarPreviewImage: {hidden: true},
            chatAvatarPreviewPlaceholder: {hidden: false},
            chatAvatarPreviewImageShell: {classList: {add() {}, remove() {}}},
        };
        h.context.localStorage = {setItem(key) {saved.push(key);}};
        h.context.fetch = async (url, options) => {
            if (options?.method === 'POST') { writes.push(String(url)); return {ok: true}; }
            await release.promise;
            return {ok: true, json: async () => desktopAvatarConfig('A', 'vrm', 82, '/A/model.vrm')};
        };
        h.load('static/js/index.js');
        if (order === 'already-loaded') h.load('static/app/app-chat-avatar.js');
        const ready = w.startPageConfigLoad();
        await new Promise(setImmediate);
        if (order === 'loads-late') h.load('static/app/app-chat-avatar.js');
        assert.equal(dom.chatAvatarPreviewImage.src, dataUrl);
        assert.equal(dom.chatAvatarPreviewImage.hidden, false);
        assert.equal(w.__nekoPendingAvatar, undefined);
        assert.deepEqual(saved, [], 'a provisional portrait is not a durable model cache entry');
        assert.deepEqual(writes, [], 'a secondary window must not mirror the Pet window identity');
        release.resolve();
        assert.equal(await ready, true);
    });
}

test('review 070a does not import a stale stamped avatar on a non-chat window', async () => {
    const h = setupReviewWindow('/web_chat_compact'), w = h.window;
    w.appState._latestCatgirlSwitchRevision=90;
    w.__nekoInjectedConfig={lanlan_name:'A',switch_revision:82,avatarDataUrl:'data:image/png;base64,YQ=='};
    const calls=[];
    w.appChatAvatar = {setExternalAvatar(...args) {calls.push(args);}};
    h.context.fetch=async ()=>{throw new Error('stale receipt must not start a fetch');};
    h.load('static/js/index.js');
    assert.equal(await w.startPageConfigLoad(),false);
    assert.deepEqual(calls,[]);
    assert.equal(w.__nekoPendingAvatar,undefined);
});

test('review 070a a rejected local avatar import does not gate full model readiness', async () => {
    const h = setupReviewWindow('/focus'), w = h.window;
    w.__nekoInjectedConfig={lanlan_name:'A',switch_revision:82,avatarDataUrl:'data:image/png;base64,YQ=='};
    let avatarCalls=0;
    w.appChatAvatar={async setExternalAvatar(){++avatarCalls;throw new Error('fixture rejected avatar');}};
    h.context.fetch=async ()=>({ok:true,json:async()=>desktopAvatarConfig('A','mmd',82,'/A/model.pmx')});
    h.load('static/js/index.js');
    assert.equal(await w.startPageConfigLoad(),true);
    assert.equal(await w.pageConfigReady,true);
    assert.equal(avatarCalls,1);
    assert.equal(w.mmdModel,'/A/model.pmx');
});

for (const [pathname, search] of [['/Preview',''], ['/web_chat_compact','?lanlan_name=Preview']]) {
    test('review 070a explicit preview fetches immediately without an IPC producer (' + pathname + ')', {timeout: 5000}, async () => {
        const h = setupReviewWindow(pathname, search),w=h.window;
        const hit=[];
        h.context.fetch=async url=>{
            hit.push(new URL(String(url),'https://example.test'));
            return {ok:true,json:async()=>desktopAvatarConfig('Preview','vrm',0,'/Preview/model.vrm')};
        };
        h.load('static/js/index.js');
        w.appState._latestCatgirlSwitchRevision=92;
        const ready=w.startPageConfigLoad();
        await new Promise(setImmediate);
        assert.equal(hit.length,1,'do not wait 5s for an unadvertised provider');
        assert.equal(hit[0].searchParams.get('lanlan_name'),'Preview');
        assert.equal(await ready,true);
        assert.equal(w.vrmModel,'/Preview/model.vrm');
        assert.equal(w.lanlan_config.switch_revision,0);
        assert.equal(w.getPageSwitchRevision(),92,'preview does not erase the live watermark');
    });
}

test('review 070a producer-less explicit preview cannot apply another role snapshot', {timeout: 5000}, async () => {
    const h = setupReviewWindow('/Preview'),w=h.window;
    let fetches=0;
    h.context.fetch=async ()=>{
        if(++fetches===1)return {ok:true,json:async()=>desktopAvatarConfig('Other','vrm',0,'/Other/wrong.vrm')};
        return {ok:false,status:404};
    };
    h.load('static/js/index.js');
    const load=w.startPageConfigLoad();
    for(let n=0;n<6&&!Array.from(h.timers.values()).some(t=>t.delay===600);n++)await new Promise(setImmediate);
    assert.equal(fetches,1);
    assert.ok(!w.vrmModel);
    await advanceModelBootTimer(h,600);
    assert.equal(await load,false);
    assert.equal(w.lanlan_config.lanlan_name,'Preview');
    assert.ok(!w.vrmModel);
});

test('review 070a explicit preview still waits for a producer which advertises IPC', async () => {
    const h=setupReviewWindow('/Preview'),w=h.window;
    let dataReads=0,requests=0;
    w.__nekoRequestConfigInjection=()=>{
        ++requests;
        w.dispatchEvent(new h.context.CustomEvent('neko:config-injected',{detail:{lanlan_name:'Preview'}}));
    };
    h.context.fetch=async ()=>{
        ++dataReads;return {ok:true,json:async()=>desktopAvatarConfig('Preview','vrm',0,'/Preview/model.vrm')};
    };
    h.load('static/js/index.js');
    const ready=w.startPageConfigLoad();
    await new Promise(setImmediate);
    assert.equal(dataReads,0);
    const entry=[...h.timers.entries()].find(([,t])=>t.delay===0);
    assert.ok(entry);
    h.timers.delete(entry[0]);entry[1].callback();
    assert.equal(await ready,true);
    assert.equal(dataReads,1);
    assert.equal(requests,1);
});

for (const path of ['/web_chat_compact','/focus']) test('review 070a first local mutation gets CSRF while model config is held (' + path + ')', {timeout: 5000}, async () => {
    const h=setupReviewWindow(path), w=h.window, began=deferred(), release=deferred(), requested=[];
    w.__nekoInjectedConfig={lanlan_name:'A',switch_revision:82};
    h.context.fetch=async url=>{
        const parsed=new URL(String(url),'https://example.test');
        assert.equal(parsed.pathname,'/api/config/page_config');
        requested.push(parsed);
        if(parsed.searchParams.has('model_boot')){
            began.resolve();await release.promise;
            return {ok:true,json:async()=>desktopAvatarConfig('A','vrm',82,'/A/model.vrm')};
        }
        return {ok:true,json:async()=>({success:false,error:'fixture config still changing',autostart_csrf_token:'fixture-local-only'})};
    };
    h.load('static/js/index.js');
    h.load('static/app/app-prompt-shared.js');
    const loading=w.startPageConfigLoad();
    await began.promise;
    let ready='pending';
    w.pageConfigReady.then(value=>{ready=value;});
    const first=w.nekoLocalMutationSecurity.getMutationHeaders();
    const second=w.nekoLocalMutationSecurity.getMutationHeaders();
    await new Promise(setImmediate);
    assert.equal(requested.length,2,'the token fetch starts while renderer bootstrap is still held');
    assert.equal(requested[0].searchParams.get('model_boot'),'1');
    assert.equal(requested[1].searchParams.has('model_boot'),false);
    assert.equal((await first)['X-CSRF-Token'],'fixture-local-only');
    assert.equal((await second)['X-CSRF-Token'],'fixture-local-only');
    assert.equal(ready,'pending');
    assert.ok(!w.vrmModel);
    release.resolve();
    assert.equal(await loading,true);
    assert.equal(w.vrmModel,'/A/model.vrm');
});

test('review 070a model readiness cannot supply or delay the CSRF token', async () => {
    const h = setupReviewWindow('/'), w = h.window;
    w.pageConfigReady = Promise.resolve({autostart_csrf_token: 'fixture-stale-ready'});
    const requested = [];
    h.context.fetch = async url => {
        requested.push(String(url));
        return {ok: true, json: async () => ({autostart_csrf_token: 'fixture-direct'})};
    };
    h.load('static/app/app-prompt-shared.js');
    const security = w.nekoLocalMutationSecurity;
    for (let attempt = 0; attempt < 2; attempt++) {
        assert.equal((await security.getMutationHeaders())['X-CSRF-Token'], 'fixture-direct');
    }
    assert.deepEqual(requested, ['/api/config/page_config'],
        'only the plain config endpoint supplies the cached token');
});

test('review 403f a transient CSRF config failure is retried by the next header-only caller', async () => {
    const h = setupReviewWindow('/web_chat_compact'), w = h.window;
    w.pageConfigReady = Promise.resolve(true);
    let calls = 0;
    h.context.fetch = async () => ++calls === 1
        ? {ok: false, status: 503}
        : {ok: true, json: async () => ({autostart_csrf_token: 'fixture-recovered'})};
    h.load('static/app/app-prompt-shared.js');
    const sec = w.nekoLocalMutationSecurity;
    const failed = await Promise.all([sec.getMutationHeaders(), sec.getMutationHeaders()]);
    assert.deepEqual(failed.map(headers => headers['X-CSRF-Token']), [undefined, undefined]);
    assert.equal(calls, 1);
    const recovered = await Promise.all([sec.getMutationHeaders(), sec.getMutationHeaders()]);
    assert.deepEqual(recovered.map(headers => headers['X-CSRF-Token']), ['fixture-recovered', 'fixture-recovered']);
    assert.equal(calls, 2, 'parallel callers share the single retry');
    assert.equal((await sec.getMutationHeaders())['X-CSRF-Token'], 'fixture-recovered');
    assert.equal(calls, 2, 'a valid token is cached');
});

for (const stalled of ['headers', 'body']) {
    test('review 403f a hung CSRF ' + stalled + ' read aborts and late completion cannot replace the retry', async () => {
        const h = setupReviewWindow('/focus'), w = h.window;
        const oldReady = deferred(), retired = deferred();
        w.pageConfigReady = oldReady.promise;
        let calls = 0, firstSignal;
        h.context.fetch = async (url, options) => {
            assert.equal(String(url), '/api/config/page_config');
            if (++calls === 1) {
                firstSignal = options.signal;
                if (stalled === 'headers') return retired.promise;
                return {ok: true, json: () => retired.promise};
            }
            return {ok: true, json: async () => ({autostart_csrf_token: 'fixture-new'})};
        };
        h.load('static/app/app-prompt-shared.js');
        const sec = w.nekoLocalMutationSecurity;
        const first = sec.getMutationHeaders(), second = sec.getMutationHeaders();
        assert.equal(calls, 1, 'the direct token read starts once without waiting for model readiness');
        oldReady.resolve({autostart_csrf_token: 'fixture-retired-ready'});
        await advanceModelBootTimer(h, 10000);
        assert.equal(firstSignal?.aborted, true);
        assert.deepEqual((await Promise.all([first, second])).map(hdr => hdr['X-CSRF-Token']), [undefined, undefined]);
        const retry = await sec.getMutationHeaders();
        assert.equal(retry['X-CSRF-Token'], 'fixture-new');
        const old = {autostart_csrf_token: 'fixture-retired-fetch'};
        retired.resolve(stalled === 'headers' ? {ok: true, json: async () => old} : old);
        await new Promise(setImmediate);
        assert.equal(sec.peekCachedToken(), 'fixture-new');
        assert.equal(calls, 2);
    });
}

test('review 403f an initial readiness result cannot overwrite a completed explicit token refresh', async () => {
    const h = setupReviewWindow('/focus'), w = h.window;
    const oldReady = deferred(), recent = deferred();
    w.pageConfigReady = oldReady.promise;
    let calls = 0;
    h.context.fetch = async () => {
        ++calls;
        return {ok: true, json: () => recent.promise};
    };
    h.load('static/app/app-prompt-shared.js');
    const sec = w.nekoLocalMutationSecurity;
    const first = sec.getMutationHeaders();
    const explicit = sec.refreshToken();
    recent.resolve({autostart_csrf_token: 'fixture-fresh-refresh'});
    assert.equal(await explicit, 'fixture-fresh-refresh');
    oldReady.resolve({autostart_csrf_token: 'fixture-stale-ready'});
    assert.equal((await first)['X-CSRF-Token'], 'fixture-fresh-refresh');
    assert.equal(sec.peekCachedToken(), 'fixture-fresh-refresh');
    assert.equal(calls, 1);
});

test('review 403f an explicit refresh and the initial token request share one in-flight read', async () => {
    const h = setupReviewWindow('/focus'), w = h.window, response = deferred();
    w.pageConfigReady = new Promise(() => {});
    let calls = 0;
    h.context.fetch = async () => { ++calls; return response.promise; };
    h.load('static/app/app-prompt-shared.js');
    const sec = w.nekoLocalMutationSecurity;
    const first = sec.getMutationHeaders();
    const refresh = sec.refreshToken();
    assert.equal(calls, 1, 'a concurrent refresh must join the active fetch');
    response.resolve({ok: true, json: async () => ({autostart_csrf_token: 'fixture-singleflight'})});
    assert.equal(await refresh, 'fixture-singleflight');
    assert.equal((await first)['X-CSRF-Token'], 'fixture-singleflight');
});

function deskAvatarRace(pathname, configFetch) {
    const h = setupReviewWindow(pathname), w = h.window;
    const avatar = 'data:image/png;base64,YQ==';
    w.__nekoInjectedConfig = {lanlan_name: 'A', switch_revision: 82, avatarModelType: 'vrm', avatarDataUrl: avatar};
    w.appState.dom = {
        chatAvatarPreviewCard: {hidden: false},
        chatAvatarPreviewImage: {hidden: true},
        chatAvatarPreviewPlaceholder: {hidden: false},
        chatAvatarPreviewImageShell: {classList: {add() {}, remove() {}}},
    };
    const posts = [], modelReads = [];
    h.context.localStorage = {getItem: () => null, setItem() {}};
    h.context.fetch = async (url, options) => {
        if (options?.method === 'POST') { posts.push(String(url)); return {ok: true}; }
        if (String(url).startsWith('/api/config/page_config')) return {ok: true, json: async () => configFetch(modelReads)};
        if (url === '/api/characters') return {ok: true, json: async () => ({ ['\u732b\u5a18']: {
            A: {model_type: 'live2d', _reserved: {character_uid: UID_A}},
            B: {model_type: 'live2d', _reserved: {character_uid: UID_B}},
        } })};
        throw new Error('unexpected fixture request: ' + url);
    };
    h.load('static/js/index.js');
    return {h, w, avatar, posts};
}

for (const [name, revision] of [['B', 83], ['A', 83]]) {
    test('review 403f a late avatar module cannot re-key A/82 as ' + name + '/' + revision, async () => {
        const {h, w, avatar, posts} = deskAvatarRace('/web_chat_compact', reads => {
            const role = reads.length ? name : 'A', rev = reads.length ? revision : 82;
            reads.push(rev);
            return desktopAvatarConfig(role, 'vrm', rev, '/static/vrm/' + role + '.vrm');
        });
        assert.equal(await w.startPageConfigLoad(), true);
        assert.equal(w.__nekoPendingAvatar?.dataUrl, avatar);
        assert.equal(await w.reloadPageConfig(), true);
        assert.equal(w.lanlan_config.lanlan_name, name);
        assert.equal(w.lanlan_config.switch_revision, revision);
        h.load('static/app/app-chat-avatar.js');
        assert.equal(w.appChatAvatar.getExternalAvatar(), null, 'late consumption must re-check the active role and ordering evidence');
        assert.equal(w.appChatAvatar.getCachedPreview(), null);
        assert.equal(w.__nekoPendingAvatar, undefined);
        assert.deepEqual(posts, []);
    });
}

for (const supersede of [true, false]) {
    test('review 403f central switch ' + (supersede ? 'commit discards' : 'rollback preserves') + ' the old pending IPC portrait', async () => {
        const {h, w, avatar} = deskAvatarRace('/chat', () => {throw new Error('unnecessary page config');});
        assert.equal(await w.startPageConfigLoad(), true);
        assert.equal(w.__nekoPendingAvatar?.dataUrl, avatar);
        if (!supersede) w.connectWebSocket = () => {throw new Error('fixture switch failed');};
        h.load('static/app/app-character.js');
        assert.equal(await w.handleCatgirlSwitch('B', 'A', {switchRevision: 83}), supersede);
        assert.equal(w.lanlan_config.lanlan_name, supersede ? 'B' : 'A');
        if (supersede) assert.equal(w.__nekoPendingAvatar, undefined);
        else {
            assert.equal(w.getPageSwitchRevision(), 83, 'the failed receipt still advances ordering');
            assert.equal(w.__nekoPendingAvatar?.dataUrl, avatar);
        }
        h.load('static/app/app-chat-avatar.js');
        assert.equal(w.appChatAvatar.getExternalAvatar()?.dataUrl, supersede ? undefined : avatar);
    });
}

for (const outcome of ['changed', 'same', 'unnamed']) {
    test('review e9c5 guide broadcast pending portrait is bound to its actual role (' + outcome + ')', async () => {
        const {h, w, avatar} = deskAvatarRace('/chat', () => { throw new Error('unneeded page config'); });
        delete w.__nekoInjectedConfig.avatarDataUrl;
        assert.equal(await w.startPageConfigLoad(), true);
        const deliver = loadSwitchRelay(h);
        await deliver({data: {
            action: 'avatar_updated', lanlan_name: outcome === 'unnamed' ? '' : 'A',
            dataUrl: avatar, modelType: 'vrm',
        }});
        if (outcome !== 'unnamed') assert.equal(w.__nekoPendingAvatar?.dataUrl, avatar, 'the real relay must stage the portrait');
        if (outcome === 'changed') {
            h.load('static/app/app-character.js');
            assert.equal(await w.handleCatgirlSwitch('B', 'A', {switchRevision: 83}), true);
            assert.equal(w.lanlan_config.lanlan_name, 'B');
        }
        h.load('static/app/app-chat-avatar.js');
        assert.equal(w.appChatAvatar.getExternalAvatar()?.dataUrl, outcome === 'same' ? avatar : undefined);
        assert.equal(w.__nekoPendingAvatar, undefined);
    });
}

async function stagedDesktopPortraitReplay(beforeInjection, failNewer = false) {
    const h = setupReviewWindow('/web_chat_compact'), w = h.window;
    const a = deferred(), b = deferred(), releaseOlder = deferred(), releaseNewer = deferred(), committedNewer = deferred(), rolledBackNewer = deferred();
    const avatar = 'data:image/png;base64,Yg==';
    const manager = w.live2dManager = {
        currentModel: {url: '/B.model3.json'},
        pixi_app: {renderer: {}},
        getCurrentModel() { return this.currentModel; },
        async removeModel() { this.currentModel = null; },
        async loadUserPreferences() { return []; },
        async loadModel(p) { this.currentModel = {url: p.url}; },
    };
    w.appState.dom = {
        chatAvatarPreviewCard: {hidden: false},
        chatAvatarPreviewImage: {hidden: true},
        chatAvatarPreviewPlaceholder: {hidden: false},
        chatAvatarPreviewImageShell: {classList: {add() {}, remove() {}}},
    };
    h.context.localStorage = {getItem: () => null, setItem() {}};
    let gets = 0;
    h.context.fetch = async url => {
        if (String(url).startsWith('/api/config/page_config')) {
            return {ok: true, json: async () => desktopAvatarConfig('B', 'live2d', 84, '/B.model3.json')};
        }
        if (String(url).startsWith('/api/characters/current_live2d_model')) {
            const name = new URL(String(url), 'https://example.test').searchParams.get('catgirl_name');
            return {ok: true, json: async () => ({success: true, model_info: {path: '/' + name + '.model3.json'}})};
        }
        if (url === '/api/characters') {
            if (++gets === 1) { a.resolve(); await releaseOlder.promise; }
            else {
                b.resolve(); await releaseNewer.promise;
                if (failNewer) return {ok: false, status: 503, json: async () => ({})};
            }
            return {ok: true, json: async () => ({ ['\u732b\u5a18']: {
                B: {model_type: 'live2d', _reserved: {character_uid: UID_B}},
                C: {model_type: 'live2d', _reserved: {character_uid: 'c'.repeat(32)}},
            } })};
        }
        return {ok: true, json: async () => ({})};
    };
    const settled = [];
    w.appChatAvatarState = {
        beginCharacterSwitch() {},
        rollbackCharacterSwitch() { if (failNewer) rolledBackNewer.resolve(); },
        commitCharacterSwitch(_, who) {
            settled.push(who.name);
            if (who.name === 'B') committedNewer.resolve();
        },
    };
    h.load('static/js/index.js');
    Object.assign(w.lanlan_config, {lanlan_name: 'B', model_type: 'live2d', switch_revision: 82});
    h.load('static/app/app-character.js');
    const older = w.handleCatgirlSwitch('C', 'B', {switchRevision: 83});
    await a.promise;
    assert.equal(w.lanlan_config.lanlan_name, 'B', 'C is still waiting on the characters response');
    beforeInjection?.({h, w});
    w.__nekoInjectedConfig = {lanlan_name: 'B', switch_revision: 84, avatarDataUrl: avatar, avatarModelType: 'live2d'};
    const ready = w.startPageConfigLoad();
    for (let i = 0; i < 8 && w.appState._pendingCatgirlSwitch?.switchRevision !== 84; i++) await new Promise(setImmediate);
    if (!beforeInjection) assert.equal(w.__nekoPendingAvatar?.dataUrl, avatar);
    assert.equal(w.appState._pendingCatgirlSwitch?.switchRevision, 84, 'full config must queue a real newer central switch');
    return {h, w, manager, avatar, older, ready, settled, releaseOlder, releaseNewer, newerEntered: b.promise,
        newerCommitted: committedNewer.promise, newerRolledBack: rolledBackNewer.promise};
}

for (const loads of ['during C', 'after B']) {
    test('review e9c5 C/83 cannot consume or delete the queued B/84 portrait (module loads ' + loads + ')', {timeout: 6000}, async () => {
        const run = await stagedDesktopPortraitReplay(), {h, w, avatar} = run;
        run.releaseOlder.resolve();
        await run.older; // The return indicates latest intent, not whether the older attempt committed.
        await run.newerEntered;
        assert.deepEqual(run.settled, ['C']);
        assert.equal(w.lanlan_config.lanlan_name, 'C');
        assert.equal(run.manager.currentModel?.url, '/C.model3.json');
        assert.equal(w.__nekoPendingAvatar?.dataUrl, avatar, 'an older committed role cannot discard the future stamped portrait');
        if (loads === 'during C') {
            h.load('static/app/app-chat-avatar.js');
            assert.equal(w.appChatAvatar.getExternalAvatar(), null, 'do not show B as C');
            assert.equal(w.__nekoPendingAvatar?.dataUrl, avatar, 'the consumer must leave a genuinely queued future receipt alone');
        }
        run.releaseNewer.resolve();
        await run.newerCommitted;
        assert.equal(w.lanlan_config.lanlan_name, 'B');
        assert.equal(run.manager.currentModel?.url, '/B.model3.json');
        if (loads === 'after B') h.load('static/app/app-chat-avatar.js');
        assert.equal(w.appChatAvatar.getExternalAvatar()?.dataUrl, avatar);
        assert.equal(w.__nekoPendingAvatar, undefined);
        await advanceModelBootTimer(h, 50);
        assert.equal(await run.ready, true);
        assert.deepEqual(run.settled, ['C','B']);
    });
}

test('review e9c5 unstamped guide portrait cannot replace a staged stamped receipt', {timeout: 6000}, async () => {
    const run = await stagedDesktopPortraitReplay(), {h, w, avatar} = run;
    const relay = loadSwitchRelay(h);
    await relay({data: {
        action: 'avatar_updated', lanlan_name: 'B', dataUrl: 'data:image/png;base64,Mg==', modelType: 'live2d',
    }});
    assert.equal(w.__nekoPendingAvatar?.dataUrl, avatar);
    run.releaseOlder.resolve();
    await run.older;
    await run.newerEntered;
    run.releaseNewer.resolve();
    await run.newerCommitted;
    h.load('static/app/app-chat-avatar.js');
    assert.equal(w.appChatAvatar.getExternalAvatar()?.dataUrl, avatar);
    await advanceModelBootTimer(h, 50);
    assert.equal(await run.ready, true);
});

function portraitInitNodes(h) {
    const node = () => ({
        hidden: false,
        style: {},
        classList: {add() {}, remove() {}, contains() { return false; }},
        addEventListener() {},
    });
    const popup = node();
    const image = Object.assign(node(), {hidden: true});
    const shell = node(), placeholder = node();
    h.context.document.getElementById = id => ({
        'chat-avatar-preview-popup': popup,
        'chat-avatar-preview-image': image,
        'chat-avatar-preview-image-shell': shell,
        'chat-avatar-preview-placeholder': placeholder,
    }[id] || null);
    h.window.appState.dom = {
        chatAvatarPreviewCard: popup, chatAvatarPreviewImage: image,
        chatAvatarPreviewImageShell: shell, chatAvatarPreviewPlaceholder: placeholder,
    };
    return image;
}

for (const alreadyLoaded of [false, true]) {
    test('review e069 display-only IPC portrait stays memory-only through real init (' + (alreadyLoaded ? 'already loaded' : 'late module') + ')', async () => {
        const h = setupReviewWindow('/web_chat_compact'), w = h.window;
        const image = portraitInitNodes(h), saved = [], posts = [], recorded = [];
        const avatar = 'data:image/png;base64,YQ==', real = 'data:image/png;base64,Yg==';
        w.__nekoInjectedConfig = {lanlan_name: 'A', switch_revision: 82, avatarModelType: 'vrm', avatarDataUrl: avatar};
        h.context.localStorage = {
            getItem() { return null; },
            setItem(key, value) { saved.push([key, JSON.parse(value).dataUrl]); },
        };
        h.context.fetch = async (url, options) => {
            if (options?.method === 'POST') { posts.push(JSON.parse(options.body)); return {ok: true, json: async () => ({ok: true})}; }
            return {ok: true, json: async () => desktopAvatarConfig('A', 'vrm', 82, '/A/model.vrm')};
        };
        h.load('static/js/index.js');
        if (alreadyLoaded) h.load('static/app/app-chat-avatar.js');
        assert.equal(await w.startPageConfigLoad(), true);
        if (!alreadyLoaded) h.load('static/app/app-chat-avatar.js');
        assert.equal(w.appChatAvatar.getExternalAvatar()?.dataUrl, avatar);
        // Exercise the real init and the same model load observer; neither can promote an IPC sample.
        w.avatarPortrait = {async capture() { recorded.push('reference'); return {dataUrl: real}; }};
        w.appChatAvatar.init();
        w.dispatchEvent(new h.context.Event('vrm-model-loaded'));
        if ([...h.timers.values()].some(timer => timer.delay === 240)) await advanceModelBootTimer(h, 240);
        assert.equal(image.hidden, false);
        assert.equal(image.src, avatar);
        assert.deepEqual({saved, posts, recorded}, {saved: [], posts: [], recorded: []},
            'init/model-ready must not publish a display-only avatar to storage or Card Drop');
        // The marker belongs to one cached entry, not to the entire window.
        w.appChatAvatar.setExternalAvatar(real, 'vrm');
        assert.ok(saved.some(([key, value]) => key === 'neko_avatar:A' && value === real));
        assert.ok(posts.some(x => x.name === 'A' && x.dataUrl === real));
    });
}

for (const alreadyLoaded of [false, true]) {
    test('review e069 same-name B/84 portrait waits for its actual successful commit (' + (alreadyLoaded ? 'already loaded' : 'late module') + ')', {timeout: 6000}, async () => {
        const run = await stagedDesktopPortraitReplay(alreadyLoaded ? ({h}) => h.load('static/app/app-chat-avatar.js') : undefined);
        const {h, w, avatar} = run;
        try {
            assert.equal(w.lanlan_config.lanlan_name, 'B', 'newer B arrives while B is still the current display');
            assert.equal(w.getPageSwitchRevision(), 84, 'receipt high-water is already ahead');
            assert.deepEqual(run.settled, [], 'neither scheduled central switch has committed');
            if (!alreadyLoaded) h.load('static/app/app-chat-avatar.js');
            assert.equal(w.appChatAvatar.getExternalAvatar(), null, 'same name and observed high-water do not prove B/84 committed');
            assert.equal(w.__nekoPendingAvatar?.dataUrl, avatar, 'keep the future matching receipt queued');
        } finally {
            run.releaseOlder.resolve();
            await run.older;
            await run.newerEntered;
            assert.deepEqual(run.settled, ['C']);
            assert.equal(w.lanlan_config.lanlan_name, 'C');
            run.releaseNewer.resolve();
            await run.newerCommitted;
            await advanceModelBootTimer(h, 50);
            assert.equal(await run.ready, true);
        }
        assert.deepEqual(run.settled, ['C','B']);
        assert.equal(w.appChatAvatar.getExternalAvatar()?.dataUrl, avatar);
        assert.equal(w.__nekoPendingAvatar, undefined);
    });
}

test('review e069 failed B/84 attempt never publishes its retained portrait', {timeout: 6000}, async () => {
    const run = await stagedDesktopPortraitReplay(undefined, true);
    const {h, w, avatar} = run;
    h.load('static/app/app-chat-avatar.js');
    const initiallyShown = w.appChatAvatar.getExternalAvatar();
    run.releaseOlder.resolve();
    await run.older;
    await run.newerEntered;
    assert.deepEqual(run.settled, ['C']);
    run.releaseNewer.resolve();
    await run.newerRolledBack;
    assert.equal(w.lanlan_config.lanlan_name, 'C');
    assert.equal(w.getPageSwitchRevision(), 84, 'observed receipt remains diagnostic, not applied identity');
    assert.equal(initiallyShown, null);
    assert.equal(w.appChatAvatar.getExternalAvatar(), null);
    assert.equal(w.__nekoPendingAvatar?.dataUrl, avatar, 're-observe on a genuine successful B retry');
});

test('review e069 verified pinned role keeps its portrait through a revision-zero preview snapshot', async () => {
    const h = setupReviewWindow('/web_chat_compact', '?lanlan_name=A'), w = h.window;
    const avatar = 'data:image/png;base64,YQ==';
    w.__nekoInjectedConfig = {lanlan_name: 'A', switch_revision: 82, avatarModelType: 'vrm', avatarDataUrl: avatar};
    h.context.fetch = async () => ({ok: true, json: async () => desktopAvatarConfig('A', 'vrm', 0, '/A/model.vrm')});
    h.load('static/js/index.js');
    assert.equal(await w.startPageConfigLoad(), true);
    assert.equal(w.lanlan_config.switch_revision, 0);
    assert.equal(w.getPageSwitchRevision(), 82, 'pinned preview does not reset ordering high-water');
    assert.equal(w.__nekoPendingAvatar?.dataUrl, avatar);
    h.load('static/app/app-chat-avatar.js');
    assert.equal(w.appChatAvatar.getExternalAvatar()?.dataUrl, avatar);
    assert.equal(w.__nekoPendingAvatar, undefined);
});

for (const [route, desktop, outcome] of [
    ['/A', false, 'switched'], ['/web_chat_compact?lanlan_name=A', true, 'switched'],
    ['/A', false, 'cold B succeeds'], ['/A', false, 'cold B fails'],
    ['/A', false, 'failed takeover'], ['/A', false, 'no conflict'],
]) {
    test('review d8 explicit VRM preview keeps its named renderer (' + route + ', ' + outcome + ')', {timeout: 6000}, async () => {
        const page = new URL(route, 'https://example.test');
        const h = setupReviewWindow(page.pathname, page.search), w = h.window, c = h.context;
        w.__NEKO_MULTI_WINDOW__ = desktop;
        w.vrmModuleLoaded = true; w.VRMCore = {};
        c.document.querySelector = () => null;
        c.requestAnimationFrame = () => 0;
        const entered = deferred(), release = deferred(), loads = [], reads = [];
        const a = '/static/vrm/A.vrm', b = '/static/vrm/B.vrm';
        const cold = outcome.startsWith('cold B'), bEntered = deferred(), bRelease = deferred();
        let roles = 0;
        c.fetch = async url => {
            const u = new URL(String(url), 'https://example.test');
            reads.push(u);
            if (u.pathname === '/api/config/page_config') {
                entered.resolve();
                await release.promise;
                return {ok: true, json: async () => desktopAvatarConfig('A', 'vrm', 0, a)};
            }
            if (u.pathname === '/api/characters') {
                if (++roles === 1 && cold) {
                    bEntered.resolve(); await bRelease.promise;
                    if (outcome === 'cold B fails') return {ok: false, status: 503};
                }
                if (roles === 2 && outcome === 'failed takeover') {
                    return {ok: false, status: 503, json: async () => ({})};
                }
                return {ok: true, json: async () => ({['\u732b\u5a18']: {
                    A: {...desktopAvatarConfig('A', 'vrm', 0, a), vrm: a},
                    B: {...desktopAvatarConfig('B', 'vrm', 83, b), vrm: b},
                }})};
            }
            return {ok: true, json: async () => ({})};
        };
        h.load('static/js/index.js'); h.load('static/vrm/vrm-manager.js'); h.load('static/vrm/vrm-init.js');
        w.vrmManager = Object.assign(Object.create(w.VRMManager.prototype), {
            currentModel: null, _activeLoadToken: 0, _pendingModelLoadCount: 0,
            async initThreeJS() {}, pauseRendering() {}, resumeRendering() {}, cleanupUI() {},
            async _loadModelInternal(url, _options, token) {
                if (!this._isLoadTokenActive(token)) return null;
                loads.push(url);
                return (this.currentModel = {url, vrm: {}});
            },
        });
        h.load('static/app/app-character.js');
        const ready = w.startPageConfigLoad(), boot = w.initVRMModel();
        await entered.promise;
        assert.equal(reads[0].searchParams.get('lanlan_name'), 'A', 'actual startup asks for pinned A, not the current role');
        if (cold) {
            const switching = w.handleCatgirlSwitch('B', '', {switchRevision: 83});
            await bEntered.promise;
            let settled = false;
            w.pageConfigReady.then(() => { settled = true; });
            release.resolve(); await new Promise(setImmediate);
            try {
                assert.equal(settled, false, 'pinned A must not declare readiness during the first live switch');
                assert.equal(w.appState._pendingCatgirlSwitch?.newCatgirl, 'A');
            } finally { bRelease.resolve(); }
            assert.equal(await switching, outcome === 'cold B succeeds');
            for (let turn = 0; !settled && turn < 12; turn++) await advanceModelBootTimer(h, 50);
            assert.equal(settled, true, 'readiness settles after the queued A replay');
        } else if (outcome !== 'no conflict') {
            assert.equal(await w.handleCatgirlSwitch('B', 'A', {switchRevision: 83}), true);
            assert.equal(w.vrmManager.currentModel?.url, b, 'actual central receiver mounted B while A HTTP was blocked');
            assert.deepEqual(loads, [b]);
        }
        release.resolve();
        const readyResult = await ready;
        assert.equal(readyResult, outcome !== 'failed takeover', 'do not publish an unmounted preview as ready');
        assert.equal(await w.pageConfigReady, readyResult);
        await boot;
        if (outcome === 'failed takeover') {
            assert.equal(w.lanlan_config.lanlan_name, 'B');
            assert.equal(w.vrmManager.currentModel?.url, b);
            assert.deepEqual(loads, [b]);
            return;
        }
        assert.equal(w.lanlan_config.lanlan_name, 'A');
        assert.equal(w.vrmManager.currentModel?.url, a, 'commit the named A renderer, not just A config while B stays mounted');
        assert.equal(w.vrmModel, a);
        assert.equal(w.lanlan_config.switch_revision, 0, 'A/0 is a local preview, not the current-character revision');
        if (outcome === 'no conflict') {
            assert.deepEqual(loads, [a], 'normal cold named preview still boots directly once');
            return;
        }
        assert.equal(w.getPageSwitchRevision(), 83, 'the current-character ordering watermark remains B/83');
        const expectedLoads = outcome === 'cold B fails' ? [a] : [b, a];
        assert.deepEqual(loads, expectedLoads, 'exactly one B and one A, no guessed startup or duplicate reload');
        assert.equal(await w.handleCatgirlSwitch('B', 'A', {switchRevision: 82}), false);
        assert.deepEqual(loads, expectedLoads, 'the old live B receipt is still stale');
    });
}

for (const [route, source, alreadyLoaded, rollback] of [
    ['/chat', 'cached', false], ['/chat_full/', 'event', true], ['/chat', 'event', true, true],
]) {
    test('review d8 a cold chat handoff keeps the original IPC portrait (' + route + ', ' + (rollback ? 'rollback/retry' : source) + ')', {timeout: 6000}, async () => {
        const h = setupReviewWindow(route), w = h.window;
        const began = deferred(), release = deferred(), fetched = [], saved = [];
        const image = portraitInitNodes(h);
        const portrait = 'data:image/png;base64,Yg==';
        let roleReads = 0;
        const detail = {lanlan_name: 'B', switch_revision: 83, model_type: 'live3d',
            live3d_sub_type: 'vrm', avatarModelType: 'vrm', avatarDataUrl: portrait};
        h.context.localStorage = {
            getItem() { return null; },
            setItem(key, value) { saved.push([key, JSON.parse(value).dataUrl]); },
        };
        h.context.fetch = async (url, options) => {
            fetched.push([String(url), options?.method || 'GET']);
            if (url === '/api/characters') {
                const attempt = ++roleReads;
                began.resolve(); await release.promise;
                if (rollback && attempt <= 2) return {ok: false, status: 503, json: async () => ({})};
                return {ok: true, json: async () => ({['\u732b\u5a18']: {B: {_reserved: {character_uid: UID_B},
                    model_type: 'live3d', live3d_sub_type: 'vrm', vrm: '/static/vrm/B.vrm'}}})};
            }
            return {ok: true, json: async () => ({})};
        };
        h.load('static/js/index.js'); h.load('static/app/app-character.js');
        if (alreadyLoaded) h.load('static/app/app-chat-avatar.js');
        const switchB = w.handleCatgirlSwitch('B', '', {switchRevision: 83});
        await began.promise;
        if (source === 'cached') w.__nekoInjectedConfig = detail;
        const ready = w.startPageConfigLoad();
        if (source === 'event') {
            await new Promise(setImmediate);
            w.dispatchEvent(new h.context.CustomEvent('neko:config-injected',{detail}));
        }
        await ready;
        assert.equal(w.appState._pendingCatgirlSwitch?.switchRevision, 83, 'real IPC startup handed the receipt to the active switch');
        assert.equal(w.appChatAvatar?.getExternalAvatar() ?? null, null, 'no early display from an uncommitted receipt');
        assert.deepEqual(saved, []);
        release.resolve();
        assert.equal(await switchB, !rollback);
        if (rollback) {
            for (let turn = 0; turn < 12 && (roleReads < 2 || w.appState.isSwitchingCatgirl); turn++) {
                await new Promise(setImmediate);
            }
            assert.equal(roleReads, 2, 'watch the initial and queued matching attempts fail');
            assert.equal(w.lanlan_config.lanlan_name, '');
            assert.equal(w.appChatAvatar.getExternalAvatar(), null, 'a failed attempt cannot promote a portrait');
            assert.deepEqual(saved, []);
            assert.equal(await w.handleCatgirlSwitch('B', '', {switchRevision: 83}), true);
        }
        assert.equal(w.lanlan_config.lanlan_name, 'B');
        if (!alreadyLoaded) h.load('static/app/app-chat-avatar.js');
        assert.equal(w.appChatAvatar.getExternalAvatar()?.dataUrl, portrait, 'show the injected photo after the matching commit, without waiting for another receipt');
        assert.equal(image.src, portrait);
        assert.deepEqual(saved, [], 'chat handoff portraits are display-only, even after commit');
        assert.ok(!fetched.some(([path,method]) => path.startsWith('/api/model') || method === 'POST'));
    });
}


for (const [scenario, keep] of [
    ['new matching portrait', true],
    ['previous cache with no new portrait', false],
    ['different character sharing same model', false],
    ['same character on a newer committed revision', false],
    ['same character and revision on a different model', false],
    ['explicit crop failure', false],
]) {
    test('a delayed Pet popup IPC failure respects only a newer matching portrait: ' + scenario, async () => {
        const h = popupHarness(), w = h.window, core = w.appChatAvatar;
        w.location.pathname = '/';
        w.avatarPortrait = null;
        w.__NEKO_MULTI_WINDOW__ = true;
        w.lanlan_config = {lanlan_name: 'B', switch_revision: 83, model_type: 'vrm'};
        w.vrmModel = '/shared.vrm';
        w.requestAnimationFrame = () => 0;
        h.dom.chatAvatarPreviewCard = {hidden: false, style: {}, classList: {add() {}, remove() {}}};
        const shown = 'data:image/png;base64,cG9ydHJhaXQ=';
        let requests = 0;
        w.__nekoRequestAvatarPreview = () => { ++requests; };
        if (scenario === 'previous cache with no new portrait') core.setExternalAvatar(shown, 'vrm');
        const result = core.showPopup(null, {forceRefresh: true, manualCrop: scenario === 'explicit crop failure'});
        await new Promise(setImmediate);
        assert.equal(requests, 1, 'the actual IPC capture must be pending before delivering a receipt');
        if (scenario !== 'previous cache with no new portrait') core.setExternalAvatar(shown, 'vrm');
        assert.equal(h.dom.chatAvatarPreviewImage.src, shown, 'intermediate portrait reached the real popup');
        if (scenario === 'different character sharing same model') w.lanlan_config.lanlan_name = 'C';
        if (scenario === 'same character on a newer committed revision') w.lanlan_config.switch_revision = 84;
        if (scenario === 'same character and revision on a different model') w.vrmModel = '/different.vrm';
        w.dispatchEvent(new h.context.CustomEvent('neko:avatar-preview-ipc-result', {detail: {error: true}}));
        await result;
        assert.equal(h.dom.chatAvatarPreviewImage.src, keep ? shown : undefined);
        assert.equal(h.dom.chatAvatarPreviewImage.hidden, !keep);
        assert.equal(h.dom.chatAvatarPreviewStatus.textContent,
            keep ? 'chat.avatarPreviewReady · VRM' : 'chat.avatarPreviewFailed');
    });
}

function reviewFbAttachVrm(h) {
    const w = h.window, loaded = [];
    w.vrmModuleLoaded = true;
    w.VRMCore = {};
    h.context.document.querySelector = () => null;
    h.context.requestAnimationFrame = () => 0;
    h.load('static/js/index.js');
    h.load('static/vrm/vrm-manager.js');
    h.load('static/vrm/vrm-init.js');
    w.vrmManager = Object.assign(Object.create(w.VRMManager.prototype), {
        currentModel: null, _activeLoadToken: 0, _pendingModelLoadCount: 0,
        async initThreeJS() {}, pauseRendering() {}, resumeRendering() {}, cleanupUI() {},
        async _loadModelInternal(url, _options, token) {
            if (!this._isLoadTokenActive(token)) return null;
            loaded.push(url);
            return (this.currentModel = {url, vrm: {}});
        },
    });
    h.load('static/app/app-character.js');
    return loaded;
}

test('review fb projected zero still protects the accepted positive IPC portrait', async () => {
    const h = popupHarness(), w = h.window;
    h.context.URL = URL; h.context.URLSearchParams = URLSearchParams;
    h.context.AbortController = AbortController;
    w.location = {pathname: '/B', search: '', href: 'https://example.test/B'};
    w.__NEKO_MULTI_WINDOW__ = true;
    w.avatarPortrait = null;
    w.requestAnimationFrame = () => 0;
    h.dom.chatAvatarPreviewCard = {hidden: false, style: {}, classList: {add() {}, remove() {}}};
    let revision = 84, captures = 0;
    const photo = 'data:image/png;base64,cG9ydHJhaXQ=';
    h.context.fetch = async u => {
        assert.ok(String(u).startsWith('/api/config/page_config'));
        return {ok: true, json: async () => desktopAvatarConfig('B', 'vrm', revision, '/shared.vrm')};
    };
    w.__nekoRequestAvatarPreview = () => { ++captures; };
    h.load('static/js/index.js');
    assert.equal(await w.startPageConfigLoad(), true);
    assert.equal(w.lanlan_config.switch_revision, 84);
    const capture = w.appChatAvatar.showPopup();
    assert.equal(captures, 1);
    revision = 0;
    assert.equal(await w.reloadPageConfig(), true);
    assert.equal(w.lanlan_config.switch_revision, 0);
    w.__nekoPendingAvatar = {dataUrl: photo, modelType: 'vrm', displayOnly: true,
        identity: {name: 'B', revision: 84}};
    await w.restorePendingIpcAvatar();
    assert.equal(h.dom.chatAvatarPreviewImage.src, photo, 'B/84 was already accepted under the B/0 projection');
    revision = 84;
    assert.equal(await w.reloadPageConfig(), true);
    w.dispatchEvent(new h.context.CustomEvent('neko:avatar-preview-ipc-result', {detail: {error: true}}));
    await capture;
    assert.equal(h.dom.chatAvatarPreviewImage.src, photo,
        'a late failure cannot erase the actual accepted B/84 portrait');
});

for (const selection of ['positive already queued', 'positive replaces queued zero', 'zero really commits']) {
    test('review fb named configuration follows actual queued renderer ownership: ' + selection, {timeout: 5000}, async () => {
        const h = setupReviewWindow('/web_chat_compact', '?lanlan_name=A'), w = h.window;
        const enteredPage = deferred(), releasePage = deferred(), enteredC = deferred(), releaseC = deferred();
        const a='/static/vrm/A.vrm', b='/static/vrm/B.vrm', c='/static/vrm/C.vrm';
        let calls = 0, pageReads = 0;
        h.context.fetch = async u => {
            const p = new URL(String(u), 'https://example.test');
            if (p.pathname === '/api/config/page_config') {
                assert.equal(p.searchParams.get('lanlan_name'), 'A');
                ++pageReads; enteredPage.resolve(); await releasePage.promise;
                return {ok: true, json: async () => desktopAvatarConfig('A', 'vrm', 0, a)};
            }
            if (p.pathname === '/api/characters') {
                if (++calls === 2) { enteredC.resolve(); await releaseC.promise; }
                return {ok: true, json: async () => ({'猫娘': Object.fromEntries(
                    [['A',a],['B',b],['C',c]].map(([n,url]) => [n,{...desktopAvatarConfig(n,'vrm',0,url),vrm:url}]))})};
            }
            return {ok: true, json: async () => ({})};
        };
        const loads = reviewFbAttachVrm(h);
        assert.equal(await w.handleCatgirlSwitch('B', '', {switchRevision: 82}), true);
        const startup = w.startPageConfigLoad();
        await enteredPage.promise;
        const switchingC = w.handleCatgirlSwitch('C', 'B', {switchRevision: 83});
        await enteredC.promise;
        if (selection === 'positive already queued') {
            assert.equal(await w.handleCatgirlSwitch('A', 'C', {switchRevision:84}), false);
        }
        releasePage.resolve();
        for (let turn=0;turn<24 && !w.__nekoPageModelConfigPending?.handoffQueued;turn++) await new Promise(setImmediate);
        assert.ok(w.__nekoPageModelConfigPending?.handoffQueued, 'held request entered existing queued bootstrap');
        if (selection === 'positive replaces queued zero') {
            assert.equal(w.appState._pendingCatgirlSwitch?.switchRevision, 0);
            await w.handleCatgirlSwitch('A', 'C', {switchRevision: 84});
        }
        releaseC.resolve();
        await switchingC;
        for (let i=0;i<24 && (w.appState.isSwitchingCatgirl || w.__nekoPageModelConfigPending);i++) {
            await new Promise(setImmediate);
            if ([...h.timers.values()].some(timer => timer.delay===50)) await advanceModelBootTimer(h,50);
        }
        if ([...h.timers.values()].some(timer => timer.delay===50)) await advanceModelBootTimer(h,50);
        assert.equal(await startup, true, 'already-mounted authoritative A can close the named wait');
        const positive = selection !== 'zero really commits';
        assert.equal(w.lanlan_config.switch_revision, positive ? 84 : 0);
        assert.equal(w.getPageSwitchRevision(), positive ? 84 : 83);
        if (positive) assert.equal(w.appCharacter.hasCommittedPageModel('A',84),true);
        assert.equal(w.vrmManager.currentModel.url,a);
        assert.deepEqual(loads,[b,c,a]);
        assert.equal(pageReads,1);
    });
}

for (const [configured, actual] of [
    ['https://assets.example.test/a%20b.vrm?stamp=ok:84', 'https://assets.example.test/a%20b.vrm?stamp=ok:84'],
    ['http://assets.example.test/a.vrm', 'http://assets.example.test/a.vrm'],
    ['D:\\models\\a b.vrm', '/user_vrm/a%20b.vrm'],
]) test('review fb named VRM takeover preserves intended path: ' + configured, async () => {
    const h = setupReviewWindow('/A'), w = h.window, began=deferred(), release=deferred();
    w.__NEKO_MULTI_WINDOW__ = false;
    const b='/static/vrm/B.vrm';
    h.context.fetch=async u=>{
        if(String(u).startsWith('/api/config/page_config')){
            began.resolve();await release.promise;
            return {ok:true,json:async()=>desktopAvatarConfig('A','vrm',0,configured)};
        }
        if(u==='/api/characters') return {ok:true,json:async()=>({'猫娘':{
            A:{...desktopAvatarConfig('A','vrm',0,configured),vrm:configured},
            B:{...desktopAvatarConfig('B','vrm',83,b),vrm:b},
        }})};
        return {ok:true,json:async()=>({})};
    };
    const loads = reviewFbAttachVrm(h);
    const ready = w.startPageConfigLoad();
    await began.promise;
    assert.equal(await w.handleCatgirlSwitch('B','A',{switchRevision:83}),true);
    release.resolve();
    assert.equal(await ready,true);
    assert.deepEqual(loads,[b,actual]);
    assert.equal(w.vrmManager.currentModel.url,actual);
});

for (const [label, replayA, failC] of [
    ['C succeeds after direct A/0', false, false],
    ['C fails after direct A/0', false, true],
    ['C succeeds after replayed A/0', true, false],
]) {
    test('review 3daa terminal pinned boot follows actual successor: ' + label, {timeout: 5000}, async () => {
        const h = setupReviewWindow('/A'), w = h.window;
        const a='/static/vrm/A.vrm', b='/static/vrm/B.vrm', c='/static/vrm/C.vrm', d='/static/vrm/D.vrm';
        const aEntered=deferred(), aRelease=deferred();
        let hit=0, nextRoleHold=null;
        h.context.fetch=async url=>{
            if(String(url).startsWith('/api/config/page_config')){
                hit++;
                assert.equal(new URL(String(url),'https://example.test').searchParams.get('lanlan_name'),'A');
                return {ok:true,json:async()=>desktopAvatarConfig('A','vrm',0,a)};
            }
            if(url==='/api/characters'){
                const hold=nextRoleHold; nextRoleHold=null;
                if(hold){hold.entered.resolve();await hold.release.promise;if(hold.fail)return {ok:false,status:503};}
                return {ok:true,json:async()=>({'猫娘':Object.fromEntries([['A',a],['B',b],['C',c],['D',d]]
                    .map(([name,path])=>[name,{...desktopAvatarConfig(name,'vrm',0,path),vrm:path}]))})};
            }
            return {ok:true,json:async()=>({})};
        };
        const loads=reviewFbAttachVrm(h);
        const actualLoad=w.vrmManager._loadModelInternal;
        w.vrmManager._loadModelInternal=async function(url,...args){
            if(url===a){aEntered.resolve();await aRelease.promise;}
            return actualLoad.call(this,url,...args);
        };
        assert.equal(await w.handleCatgirlSwitch('B','',{switchRevision:82}),true);
        let switchingD, holdD;
        if(replayA){
            holdD={entered:deferred(),release:deferred()};nextRoleHold=holdD;
            switchingD=w.handleCatgirlSwitch('D','B',{switchRevision:83});
            await holdD.entered.promise;
        }
        const start=w.startPageConfigLoad();
        let settled='pending';
        start.then(result=>{settled=result;});
        if(replayA){
            for(let i=0;i<24&&!w.__nekoPageModelConfigPending?.handoffQueued;i++)await new Promise(setImmediate);
            assert.equal(w.__nekoPageModelConfigPending?.handoffQueued?.revision,0);
            holdD.release.resolve();await switchingD;
        }
        await aEntered.promise;
        const holdC={entered:deferred(),release:deferred(),fail:failC};
        nextRoleHold=holdC;
        assert.equal(await w.handleCatgirlSwitch('C','A',{switchRevision:84}),false);
        assert.equal(w.appState._pendingCatgirlSwitch?.switchRevision,84);
        aRelease.resolve();await holdC.entered.promise;
        await new Promise(setImmediate);
        const early=settled;
        holdC.release.resolve();
        for(let i=0;i<32&&(settled==='pending'||w.appState.isSwitchingCatgirl);i++){
            await new Promise(setImmediate);
            if([...h.timers.values()].some(timer=>timer.delay===50))await advanceModelBootTimer(h,50);
        }
        assert.equal(early,'pending','do not declare A ready before actual successor settles');
        assert.equal(settled,failC,'successful C supersedes A; early C failure keeps the proven A mount');
        assert.equal(w.lanlan_config.lanlan_name,failC?'A':'C');
        assert.equal(w.lanlan_config.switch_revision,failC?0:84);
        assert.equal(w.vrmManager.currentModel.url,failC?a:c);
        assert.deepEqual(loads,[b,...(replayA?[d]:[]),a,...(failC?[]:[c])]);
        assert.equal(w.getPageSwitchRevision(),84,'unversioned local output must not lower the ordering watermark');
        assert.equal(w.__nekoPageModelConfigPending,null,'a terminal boot may no longer own the gate');
        assert.equal(w.__nekoPageModelConfigFailed??null,null,'being superseded is not a bootstrap failure');
        assert.equal(hit,1,'do not refetch or replay a finished named request over the successor');
    });
}

for(const [path,source,avatarLate] of [
    ['/chat','cached',false],['/chat/','event',true],
    ['/chat_full','cached',true],['/chat_full/','event',false],
]) test('review 3daa ordinary cold IPC chat portrait is memory-only: '+path, {timeout:5000}, async ()=>{
    const h=setupReviewWindow(path),w=h.window;
    const image=portraitInitNodes(h), saved=[], requests=[];
    const picture='data:image/png;base64,cG9ydHJhaXQ=';
    const incoming={lanlan_name:'B',switch_revision:83,model_type:'vrm',avatarModelType:'vrm',avatarDataUrl:picture};
    h.context.localStorage={getItem(){return null;},setItem(key){saved.push(key);}};
    h.context.fetch=async (url,options)=>{requests.push([String(url),options?.method||'GET']);return {ok:true,json:async()=>({})};};
    if(source==='cached')w.__nekoInjectedConfig=incoming;
    h.load('static/js/index.js');
    if(!avatarLate)h.load('static/app/app-chat-avatar.js');
    const startup=w.startPageConfigLoad();
    if(source==='event'){
        await new Promise(setImmediate);
        w.dispatchEvent(new h.context.CustomEvent('neko:config-injected',{detail:incoming}));
    }
    assert.equal(await startup,true);
    if(avatarLate)h.load('static/app/app-chat-avatar.js');
    assert.equal(w.lanlan_config.lanlan_name,'B');
    assert.equal(w.appChatAvatar.getExternalAvatar()?.dataUrl,picture);
    assert.equal(image.src,picture);
    assert.deepEqual(saved,[]);
    assert.ok(!requests.some(([p,method])=>p.startsWith('/api/model')||method==='POST'));
});

// The non-IPC cold boot can accept a changed asset after a same-revision switch mounts.
for (const scenario of ['changed asset', 'same asset', 'newer committed role', 'replacement asset fails', 'newer role during preferences']) {
    test('r4726393607 cold non-IPC Live2D follows the accepted mounted asset: ' + scenario, {timeout: 5000}, async () => {
        const h = setupReviewWindow('/'), w = h.window, c = h.context;
        const requested = deferred(), release = deferred(), domReady = [], loads = [];
        const replacementOptions = [];
        const preferencesStarted = deferred(), releasePreferences = deferred();
        const old = '/static/mao_pro/old.model3.json';
        const desired = scenario === 'same asset' ? old : '/static/mao_pro/new.model3.json';
        const other = '/static/mao_pro/B.model3.json';
        w.__NEKO_MULTI_WINDOW__ = false;
        w.requestAnimationFrame = () => 0;
        c.document.querySelector = () => null;
        c.document.getElementById = id => id === 'live2d-canvas' ? {style:{}} : null;
        c.document.addEventListener = (event, fn) => { if (event === 'DOMContentLoaded') domReady.push(fn); };
        c.Live2DManager = class {
            currentModel = null; pixi_app = {renderer:{}}; _activeLoadToken = 0;
            getCurrentModel() { return this.currentModel; }
            removeModel() { this.currentModel = null; this._lastLoadedModelPath = null; }
            async ensurePIXIReady() {}
            async loadUserPreferences() {
                if (scenario === 'newer role during preferences' && w.cubism4Model === desired && !w.appState.isSwitchingCatgirl) {
                    preferencesStarted.resolve();
                    await releasePreferences.promise;
                }
                return [];
            }
            getEmotionMapping() { return {}; }
            setupUnloadCleanup() {}
            async loadModel(input, options) {
                this._activeLoadToken++;
                const url = typeof input === 'string' ? input : input.url;
                loads.push(url);
                if (url === desired && desired !== old) {
                    replacementOptions.push([options?.preservePreviousUntilLoaded, options?.skipCloseWindows]);
                    if (scenario === 'replacement asset fails') throw new Error('fixture replacement asset 503');
                }
                this._lastLoadedModelPath = url;
                return (this.currentModel = {url});
            }
        };
        c.fetch = async (url) => {
            const value = new URL(String(url),w.location.href);
            if (value.pathname === '/api/config/page_config') {
                assert.equal(value.searchParams.get('lanlan_name'), null);
                requested.resolve();
                await release.promise;
                return {ok:true,json:async()=>desktopAvatarConfig('A','live2d',83,desired)};
            }
            if (value.pathname === '/api/characters') return {ok:true,json:async()=>({'猫娘': {
                A: {model_type:'live2d',_reserved:{character_uid:UID_A}},
                B: {model_type:'live2d',_reserved:{character_uid:UID_B}},
            }})};
            if (value.pathname === '/api/characters/current_live2d_model') return {ok:true,json:async()=>({
                success:true, model_info:{path: value.searchParams.get('catgirl_name') === 'B' ? other : old}
            })};
            return {ok:true,json:async()=>({})};
        };
        // Preserve the actual page order: live2d-init.js evaluates before index.js.
        h.load('static/live2d/live2d-init.js');
        h.load('static/js/index.js');
        h.load('static/app/app-character.js');
        const ready = w.startPageConfigLoad();
        for (const fn of domReady) fn();
        await requested.promise;
        assert.equal(await w.handleCatgirlSwitch('A','',{switchRevision:83}),true);
        assert.equal(w.live2dManager.currentModel.url,old,'initial switch actually mounted the old asset');
        const originalAttempt = w.appCharacter.committedPageModelAttempt();
        assert.equal(w.appCharacter.hasCommittedPageModel('A',83),true);
        if (scenario === 'newer committed role') {
            assert.equal(await w.handleCatgirlSwitch('B','A',{switchRevision:84}),true);
            assert.equal(w.live2dManager.currentModel.url,other,'higher receipt actually mounted its replacement');
        }
        release.resolve();
        const accepted = await ready;
        if (scenario === 'newer role during preferences') {
            await preferencesStarted.promise;
            try {
                assert.equal(await w.handleCatgirlSwitch('B','A',{switchRevision:84}),true);
                assert.equal(w.live2dManager.currentModel.url,other);
            } finally {
                releasePreferences.resolve();
            }
        }
        for(let turn=0;turn<8;turn++) await new Promise(setImmediate);
        assert.deepEqual(replacementOptions, loads.includes(desired) && desired !== old ? [[true, true]] : [],
            'a replacement keeps the old model and dialogs until its asset loads, even on rejection');
        if (scenario === 'newer committed role' || scenario === 'newer role during preferences') {
            assert.equal(w.lanlan_config.lanlan_name,'B');
            assert.equal(w.live2dManager.currentModel.url,other,'stale A bootstrap cannot touch the newer mounted B');
            assert.deepEqual(loads,[old,other]);
        } else {
            assert.equal(accepted,true);
            assert.equal(await w.pageConfigReady,true);
            assert.equal(w.cubism4Model,desired);
            const expected = scenario === 'replacement asset fails' ? old : desired;
            assert.equal(w.live2dManager.currentModel.url,expected,'on success mount the accepted asset; on a fetch error keep the prior renderer');
            assert.deepEqual(loads,scenario === 'same asset' ? [old] : [old,desired]);
            assert.equal(w.appCharacter.hasCommittedPageModel('A',83),true, 'retain original owner after an accepted refresh');
            assert.equal(w.appCharacter.committedPageModelAttempt(),originalAttempt);
            if (scenario === 'changed asset') {
                assert.equal(await w.handleCatgirlSwitch('A','A',{switchRevision:83}),true);
                assert.deepEqual(loads,[old,desired],'a same-revision replay does not restore the superseded asset');
            }
        }
    });
}

for (const outcome of ['rollback', 'download finishes before rollback', 'already mounted while B rolls back', 'B commits', 'C commits', 'a newer load owns the token', 'the token changes during settlement']) {
    test('an accepted Live2D download follows its committed startup owner: ' + outcome, {timeout: 5000}, async () => {
        const h = setupReviewWindow('/'), w = h.window, c = h.context;
        const pageRequested = deferred(), pageReply = deferred(), modelRequested = deferred();
        const modelReply = deferred(), bRequested = deferred(), bReply = deferred();
        const old = '/static/mao_pro/old.model3.json', newPath = '/static/mao_pro/accepted.model3.json';
        const requests = [], mounts = [], released = [], domReady = [];
        const alreadyMounted = outcome === 'already mounted while B rolls back';
        let reads = 0;
        w.__NEKO_MULTI_WINDOW__ = false;
        w.requestAnimationFrame = () => 0;
        c.document.body.classList.contains = () => false;
        c.document.querySelector = () => null;
        c.document.getElementById = id => id === 'live2d-canvas' ? {style:{}} : null;
        c.document.addEventListener = (event, fn) => { if (event === 'DOMContentLoaded') domReady.push(fn); };
        c.Live2DManager = class {
            _activeLoadToken = 0;
            currentModel = null;
            pixi_app = {renderer:{}};
            async ensurePIXIReady() {}
            async loadUserPreferences() { return []; }
            getEmotionMapping() { return {}; }
            setupUnloadCleanup() {}
        };
        c.Live2DModel = {
            async from(input) {
                const url = typeof input === 'string' ? input : input.url;
                requests.push(url);
                if (url === newPath && !alreadyMounted) {
                    modelRequested.resolve();
                    await modelReply.promise;
                }
                return {url, destroy() { this.destroyed = true; released.push(url); }};
            }
        };
        w.PNGTuberManager = function PNGTuberManager() {};
        w.loadPNGTuberAvatar = async () => {};
        const supersededDuringSettlement = outcome === 'the token changes during settlement';
        let holdB = false;
        c.fetch = async url => {
            const uri = new URL(String(url),w.location.href);
            if (uri.pathname === '/api/config/page_config') {
                assert.equal(uri.searchParams.get('lanlan_name'), null);
                ++reads; pageRequested.resolve();
                await pageReply.promise;
                return {ok:true,json:async()=>desktopAvatarConfig('A','live2d',83,newPath)};
            }
            if (uri.pathname === '/api/characters') {
                if (holdB) {
                    bRequested.resolve();
                    await bReply.promise;
                    if (outcome !== 'B commits') return {ok:false,status:503};
                }
                return {ok:true,json:async()=>({'猫娘': {
                    A:{model_type:'live2d',_reserved:{character_uid:UID_A}},
                    B:{model_type:'pngtuber',pngtuber:{idle_image:'/B.png'},_reserved:{character_uid:UID_B}},
                    C:{model_type:'pngtuber',pngtuber:{idle_image:'/C.png'},_reserved:{character_uid:'c'.repeat(32)}},
                }})};
            }
            if (uri.pathname === '/api/characters/current_live2d_model') {
                return {ok:true,json:async()=>({success:true,model_info:{path:old}})};
            }
            return {ok:true,json:async()=>({})};
        };
        h.load('static/live2d/live2d-model.js');
        // Only stub renderer cleanup/configuration. Use production loadModel, its
        // real token and rejection path, plus the actual initializer and switches.
        Object.assign(c.Live2DManager.prototype,{
            async removeModel() {
                this.currentModel?.destroy();
                this.currentModel = null;
                this._lastLoadedModelPath = null;
            },
            _invalidateParameterReloadTickets() {},
            _resetDerivedModelMetadata() {},
            async _configureLoadedModel(model,input) {
                this._lastLoadedModelPath = typeof input === 'string' ? input : input.url;
                this._modelLoadState = 'ready';
                mounts.push(model.url);
                if (model.url === newPath && alreadyMounted) {
                    modelRequested.resolve(); await modelReply.promise;
                }
            },
        });
        h.load('static/live2d/live2d-init.js');
        h.load('static/js/index.js');
        h.load('static/app/app-character.js');
        const ready = w.startPageConfigLoad();
        for (const fn of domReady) fn();
        await pageRequested.promise;
        assert.equal(await w.handleCatgirlSwitch('A','',{switchRevision:83}),true);
        const manager = w.live2dManager, original = manager.currentModel;
        assert.equal(original?.url,old);
        const owner = w.appCharacter.committedPageModelAttempt();
        pageReply.resolve();
        assert.equal(await ready,true);
        await modelRequested.promise;
        assert.equal(w.cubism4Model,newPath);
        if (alreadyMounted) {
            // The loader has installed the object but is still waiting for visual settling.
            assert.equal(manager.currentModel.url,newPath);
            const mounted = manager.currentModel;
            holdB = true;
            const switching = w.handleCatgirlSwitch('B','A',{});
            try {
                await bRequested.promise;
                modelReply.resolve();
                await new Promise(setImmediate);
                assert.equal(w.appState.isSwitchingCatgirl,true);
            } finally { modelReply.resolve(); bReply.resolve(); }
            assert.equal(await switching,false);
            holdB = false;
            await new Promise(setImmediate);
            assert.equal(w.appCharacter.committedPageModelAttempt(),owner);
            w.__nekoInjectedConfig = {lanlan_name:'A',switch_revision:83,model_type:'live2d'};
            assert.equal(await vm.runInContext('startMultiWindowPageConfigLoad()',h.context),true);
            assert.equal(reads,1);
            assert.equal(manager.currentModel,mounted);
            assert.deepEqual(requests,[old,newPath]);
            return;
        }
        assert.equal(manager.currentModel,original,'old A is kept until the replacement is ready');
        const loadToken = manager._activeLoadToken;

        holdB = true;
        const switching = w.handleCatgirlSwitch('B','A',{switchRevision:84});
        try {
            await bRequested.promise;
            if (outcome === 'download finishes before rollback' || supersededDuringSettlement) {
                modelReply.resolve();
                await new Promise(setImmediate);
                assert.equal(w.appState.isSwitchingCatgirl,true);
                assert.equal(manager.currentModel,original,'the replacement must not mount while B is pending');
                assert.deepEqual(mounts,[old]);
                if (supersededDuringSettlement) {
                    assert.deepEqual(released,[newPath], 'the real loader has rejected the decoded candidate');
                    assert.ok([...h.timers.values()].some(timer => timer.delay === 50),
                        'the initializer entered its post-rejection settlement wait');
                    assert.equal(manager._activeLoadToken,loadToken);
                    manager._activeLoadToken++;
                }
            }
            bReply.resolve();
            assert.equal(await switching,outcome === 'B commits');
            holdB = false;
            if (outcome === 'C commits') {
                assert.equal(await w.handleCatgirlSwitch('C','A',{switchRevision:85}),true);
            }
            if (!outcome.endsWith('commits')) {
                assert.equal(w.appCharacter.committedPageModelAttempt(),owner);
                assert.equal(manager._activeLoadToken,loadToken + Number(supersededDuringSettlement));
                assert.equal(manager.currentModel,original);
                if (outcome === 'a newer load owns the token') manager._activeLoadToken++;
            }
        } finally {
            bReply.resolve(); modelReply.resolve();
        }
        for (let i=0;i<12;i++) {
            for (const [id,timer] of [...h.timers.entries()]) {
                if (timer.delay !== 50) continue;
                h.timers.delete(id);
                timer.callback();
            }
            await new Promise(setImmediate);
        }
        const commit = outcome.endsWith('commits');
        assert.equal(w.lanlan_config.lanlan_name,commit ? outcome[0] : 'A');
        const recover = !commit && outcome !== 'a newer load owns the token' && !supersededDuringSettlement;
        assert.deepEqual(mounts,recover ? [old,newPath] : [old]);
        assert.deepEqual(requests,recover ? [old,newPath,newPath] : [old,newPath],
            'retry the retired candidate once only while its original owner survives');
        if (commit) {
            assert.equal(manager.currentModel,null);
            assert.equal(w.appCharacter.hasCommittedPageModel('A',84,{olderThan:true}),false);
        } else {
            assert.equal(w.live2dManager.currentModel?.url,recover ? newPath : old);
            assert.equal(w.appCharacter.committedPageModelAttempt(),owner);
            assert.equal(w.appCharacter.hasCommittedPageModel('A',84,{olderThan:true}),true,
                'accepted retry retains A/83 even though the failed B receipt raised the high-water mark');
        }
        assert.equal(released.filter(value => value===newPath).length,1,'discard the stale decoded candidate');
    });
}

for (const scenario of ['rollback', 'stale refresh then fresh authority', 'B commits', 'C commits', 'navigation leaves', 'authority remains unavailable']) {
    test('last Live2D config refresh fences settlement and uses current authority: ' + scenario,
        {timeout: 5000}, async () => {
        const h = setupReviewWindow('/'), w = h.window, c = h.context;
        const lastEntered = deferred(), lastRelease = deferred(), bEntered = deferred(), bRelease = deferred();
        const domReady = [], loads = [], png = [];
        const asset = '/static/mao_pro/accepted.model3.json';
        let reads = 0, switchReads = 0;
        w.__NEKO_MULTI_WINDOW__ = false;
        w.requestAnimationFrame = () => 0;
        c.document.querySelector = () => null;
        c.document.getElementById = id => id === 'live2d-canvas' ? {style:{}} : null;
        c.document.addEventListener = (event, fn) => { if (event === 'DOMContentLoaded') domReady.push(fn); };
        c.Live2DManager = class {
            currentModel = null; pixi_app = {renderer:{}};
            getCurrentModel() { return this.currentModel; }
            async ensurePIXIReady() {}
            async loadUserPreferences() { return []; }
            getEmotionMapping() { return {}; }
            setupUnloadCleanup() {}
            loadModel(path) { loads.push(path); this.currentModel = {path}; }
        };
        w.PNGTuberManager = function PNGTuberManager() {};
        w.loadPNGTuberAvatar = async config => png.push(config.idle_image);
        const acceptsA85 = scenario === 'rollback' || scenario === 'authority remains unavailable';
        c.fetch = async url => {
            const uri = new URL(String(url), w.location.href);
            if (uri.pathname === '/api/config/page_config') {
                reads++;
                if (reads === 7) {
                    lastEntered.resolve(); await lastRelease.promise;
                    return {ok:true,json:async()=>desktopAvatarConfig('A','live2d',acceptsA85?85:83,asset)};
                }
                if (reads > 7) {
                    if (scenario === 'authority remains unavailable') return {ok:false,status:503};
                    return {ok:true,json:async()=>desktopAvatarConfig('A','live2d',85,asset)};
                }
                return {ok:true,json:async()=>desktopAvatarConfig('A','live2d',83,'')};
            }
            if (uri.pathname === '/api/characters') {
                switchReads++;
                if (switchReads === 1) { bEntered.resolve(); await bRelease.promise; }
                if (acceptsA85 || (switchReads === 1 && scenario !== 'B commits')) return {ok:false,status:503};
                return {ok:true,json:async()=>({'猫娘':{
                    B:{model_type:'pngtuber',pngtuber:{idle_image:'/B.png'},_reserved:{character_uid:UID_B}},
                    C:{model_type:'pngtuber',pngtuber:{idle_image:'/C.png'},_reserved:{character_uid:'c'.repeat(32)}}
                }})};
            }
            return {ok:true,json:async()=>({})};
        };
        h.load('static/live2d/live2d-init.js'); h.load('static/js/index.js'); h.load('static/app/app-character.js');
        const ready = w.startPageConfigLoad();
        for (const fn of domReady) fn();
        assert.equal(await ready,true);
        await new Promise(setImmediate);
        for (const delay of [600,1200,1800,2400,3000,3600]) await advanceModelBootTimer(h,delay);
        await lastEntered.promise;
        assert.equal(reads,7,'consume the original last retry through the production timer');
        assert.deepEqual(loads,[]);
        const b = w.handleCatgirlSwitch('B','A',{switchRevision:84});
        try {
            await bEntered.promise;
            if (scenario === 'C commits') assert.equal(await w.handleCatgirlSwitch('C','A',{switchRevision:85}),false);
            lastRelease.resolve();
            await new Promise(setImmediate);
            assert.equal(w.appState.isSwitchingCatgirl,true);
            assert.equal(reads,7,'no supplementary read while any switch owns the renderer');
            assert.deepEqual(loads,[]);
            if (scenario === 'navigation leaves') {
                const hide = new c.Event('pagehide'); hide.persisted = false; w.dispatchEvent(hide);
            }
            bRelease.resolve();
            assert.equal(await b,scenario === 'B commits');
        } finally { lastRelease.resolve(); bRelease.resolve(); }
        for (let i=0;i<8;i++) await new Promise(setImmediate);
        assert.equal(w.appState.isSwitchingCatgirl,false);
        const shouldRead = ['rollback','stale refresh then fresh authority','authority remains unavailable'].includes(scenario);
        assert.equal(reads,shouldRead?8:7,'one bounded reread only while the original unmounted owner survives');
        if (scenario === 'authority remains unavailable') {
            // Drain any backoff/watchdog that could start a ninth read.
            const retryDelays = new Set([600, 1200, 1500, 1800, 2400, 3000, 3600, 4000, 8000]);
            for (let i = 0; i < 10; i++) {
                const timer = [...h.timers.values()].find(entry => retryDelays.has(entry.delay));
                if (!timer) break;
                await advanceModelBootTimer(h, timer.delay);
            }
            assert.ok(![...h.timers.values()].some(timer => retryDelays.has(timer.delay)));
            assert.equal(reads, 8, 'permanent failure does not schedule another config read');
        }
        const visible = ['rollback','stale refresh then fresh authority'].includes(scenario);
        assert.deepEqual(loads,visible?[asset]:[]);
        assert.equal(w.lanlan_config.lanlan_name,scenario.endsWith('commits')?scenario[0]:'A');
        if (scenario.endsWith('commits')) assert.deepEqual(png,['/'+scenario[0]+'.png']);
    });
}

for (const [kind, mountedRevision, named] of [['vrm', 83], ['mmd', 83], ['mmd', 82], ['mmd', 83, '/A'], ['mmd', 83, '/?lanlan_name=A']]) {
    const testName = named ? 'accepted pinned MMD revision-zero path refresh (' + named + ')'
        : mountedRevision === 83 ? 'accepted ' + kind + ' path refresh' : 'accepted older-revision ' + kind + ' refresh';
    for (const newerCommits of [false, true]) {
        test(testName + ' follows committed ownership after a late switch (newer=' + newerCommits + ')',
            {timeout: 7000}, async () => {
            const [pathname, query] = (named || '/').split('?');
            const h = setupReviewWindow(pathname, query ? '?' + query : ''), w = h.window;
            const pageEntered = deferred(), pageRelease = deferred(), initEntered = deferred(), initRelease = deferred();
            const ext = kind === 'vrm' ? '.vrm' : '.pmx';
            const old = '/static/' + kind + '/fixture-A-old' + ext;
            const desired = '/static/' + kind + '/fixture-A-accepted' + ext;
            const next = '/static/' + kind + '/fixture-B' + ext;
            const model = (name, path, rev) => ({
                ...desktopAvatarConfig(name, kind, rev, path), [kind]: path,
                _reserved: { character_uid: name === 'A' ? UID_A : UID_B }
            });
            let switchStarted = false, refreshSettingsHeld = false, roleFailureCount = 0;
            const files = startDesktopAvatarBootstrap(h, null, async url => {
                if (String(url).startsWith('/api/config/page_config')) {
                    pageEntered.resolve();
                    await pageRelease.promise;
                    assert.equal(new URL(String(url), w.location.href).searchParams.get('lanlan_name'), named ? 'A' : null);
                    return {ok: true, json: async () => model('A', desired, named ? 0 : 83)};
                }
                if (url === '/api/characters') {
                    if (switchStarted && !newerCommits) {
                        roleFailureCount++;
                        return {ok: false, status: 503};
                    }
                    return {ok: true, json: async () => ({'猫娘': { A: model('A', old, mountedRevision), B: model('B', next, 84) }})};
                }
                if (kind === 'mmd' && String(url).endsWith('/A/mmd_settings') && files.loads.length
                    && !refreshSettingsHeld) {
                    refreshSettingsHeld = true;
                    initEntered.resolve();
                    await initRelease.promise;
                }
                return {ok: true, json: async () => ({success: false})};
            });
            w.location = {pathname, search: query ? '?' + query : '', href: 'https://example.test' + (named || '/')};
            w.__NEKO_MULTI_WINDOW__ = false;
            Object.assign(w.lanlan_config, {lanlan_name: '', model_type: '', live3d_sub_type: ''});
            await pageEntered.promise;
            assert.equal(await w.handleCatgirlSwitch('A', '', {switchRevision: mountedRevision}), true);
            const owner = w[kind + 'Manager'];
            assert.equal(owner.currentModel.url, old);
            assert.equal(w.lanlan_config.switch_revision, mountedRevision);
            const originalModel = owner.currentModel;
            const originalAttempt = w.appCharacter.committedPageModelAttempt();
            const token = owner._activeLoadToken;
            if (kind === 'vrm') {
                let pending = true;
                owner.initThreeJS = async () => {
                    if (!pending) return;
                    pending = false;
                    initEntered.resolve();
                    await initRelease.promise;
                };
            }
            pageRelease.resolve();
            assert.equal(await files.ready, true);
            await initEntered.promise;
            assert.equal(w[kind + 'Model'], desired, 'the HTTP snapshot path was actually accepted');
            assert.equal(w.lanlan_config.switch_revision, named ? 0 : 83);
            assert.deepEqual(files.loads, [old], 'the new path is waiting before loading');
            switchStarted = true;
            const switchResult = await w.handleCatgirlSwitch('B', 'A', {switchRevision: 84});
            switchStarted = false;
            assert.equal(switchResult, newerCommits);
            assert.equal(w.lanlan_config.switch_revision, 84, 'receipt watermark advanced even when the new role rolled back');
            if (!newerCommits) {
                assert.equal(roleFailureCount, 1);
                assert.equal(w[kind + 'Manager'], owner, 'rollback did not replace the original manager');
                assert.equal(owner.currentModel, originalModel);
                assert.equal(owner._activeLoadToken, token);
            }
            initRelease.resolve();
            await files.vrmBoot;
            for (let turn = 0; turn < 12; turn++) {
                for (const [id, timer] of [...h.timers.entries()]) {
                    if (timer.delay !== 50) continue;
                    h.timers.delete(id);
                    timer.callback();
                }
                await new Promise(setImmediate);
            }
            assert.equal(w.lanlan_config.lanlan_name, newerCommits ? 'B' : 'A');
            assert.equal(w[kind + 'Manager'].currentModel.url, newerCommits ? next : desired,
                'the mounted asset must match the committed owner after settlement');
            assert.deepEqual(files.loads, [old, newerCommits ? next : desired]);
            if (!newerCommits) {
                assert.equal(w[kind + 'Manager'], owner, 'successful refresh reused original manager');
                assert.equal(w.appCharacter.committedPageModelAttempt(),originalAttempt);
                assert.equal(w.appCharacter.hasCommittedPageModel('A',84,{olderThan:true}),true,
                    'the displayed refresh is associated with the original positive owner');
            } else {
                assert.equal(w.appCharacter.hasCommittedPageModel('A',84,{olderThan:true}),false);
                assert.equal(w.appCharacter.hasCommittedPageModel('B',84),true);
            }
        });
    }
}

test('a PMX completed after watchdog must not enter the scene or publish loaded', {timeout:5000}, async () => {
    const h=setupReviewWindow('/A'),w=h.window;
    w.__NEKO_MULTI_WINDOW__=false;
    Object.assign(w.lanlan_config,{lanlan_name:'',model_type:'',live3d_sub_type:''});
    h.context.requestAnimationFrame=()=>0;h.context.document.querySelector=()=>null;h.context.console.debug=()=>{};
    h.context.fetch=async url=>url==='/api/characters'?{ok:true,json:async()=>({'猫娘':{B:{model_type:'mmd',mmd:'/static/mmd/B/B.pmx'}}})}:
        {ok:true,json:async()=>({success:true,settings:{physics:{enabled:false}}})};
    h.load('static/mmd/mmd-core.js');h.load('static/mmd/mmd-manager.js');
    h.load('static/mmd/mmd-init.js');h.load('static/app/app-character.js');
    const manager=new w.MMDManager(), request=deferred(), scene=[], sceneAdds=[], events=[], loads=[], data={mesh:{}};
    w.THREE={LoadingManager:class{}};
    manager.scene={add(mesh){sceneAdds.push(mesh);scene.push(mesh);},remove(mesh){const i=scene.indexOf(mesh);if(i>=0)scene.splice(i,1);}};
    manager.renderer={};manager._shouldRender=true;manager.enablePhysics=false;
    manager.core._getMMDModule=async()=>({MMDLoader:class{
        load(path,onLoad){loads.push(path);request.resolve(onLoad);}
    }});
    manager.core._postProcessMaterials=()=>{};
    manager.core._logMaterialDiagnostics=()=>{};
    manager.core._buildModelInfo=()=>({name:'fixture'});
    manager.core._restoreUserPreferences=async()=>{};
    w.mmdManager=null;
    w.mmdModuleLoaded=true;
    w._waitForMMDModules=async()=>{};
    w.initMMDModel=async()=>{w.mmdManager=manager;return manager;};
    w.addEventListener('mmd-model-loaded',e=>events.push(e.detail.modelPath));
    const switching=w.handleCatgirlSwitch('B','',{switchRevision:83});
    const complete=await Promise.race([request.promise,switching.then(v=>{throw Error('switch returned before PMX '+v);})]);
    assert.deepEqual(loads,['/static/mmd/B/B.pmx']);
    assert.equal(manager.currentModel,null);
    await advanceModelBootTimer(h,45000);
    assert.equal(w.appState.isSwitchingCatgirl,false);
    assert.equal(w.lanlan_config.lanlan_name,'');
    assert.equal(w.appState._currentSwitchAttemptId,null);
    complete(data);
    assert.equal(await switching,false);
    assert.equal(manager.currentModel,null,'late expired mesh must never become currentModel');
    assert.deepEqual(sceneAdds, [], 'the expired mesh must never be added, even transiently');
    assert.deepEqual(scene, [], 'no expired mesh may remain in the scene');
    assert.deepEqual(events,[],'expired load cannot publish success or request fallback');
});

for(const desired of ['https://cdn.example.test/null-island.vrm','https://cdn.example.test/a.vrm?tag=undefined'])test('valid HTTPS path is neither rejected nor replaced with sample: '+desired,{timeout:5000},async()=>{
    const h=setupReviewWindow('/'),w=h.window;
    w.__NEKO_MULTI_WINDOW__=false;
    const start=deferred(),page=deferred();
    const old='/static/vrm/A-old.vrm';
    h.context.fetch=async u=>{
        if(String(u).startsWith('/api/config/page_config')){start.resolve();await page.promise;return{ok:true,json:async()=>desktopAvatarConfig('A','vrm',83,desired)};}
        if(u==='/api/characters')return{ok:true,json:async()=>({'猫娘':{A:{model_type:'vrm',vrm:old}}})};
        return{ok:true,json:async()=>({})};
    };
    const loads=reviewFbAttachVrm(h);
    Object.assign(w.lanlan_config,{lanlan_name:'',model_type:'',live3d_sub_type:''});
    const ready=w.startPageConfigLoad(),boot=w.initVRMModel();
    await start.promise;
    assert.equal(await w.handleCatgirlSwitch('A','',{switchRevision:83}),true);
    page.resolve();assert.equal(await ready,true);await boot;
    assert.deepEqual(loads,[old,desired]);
    assert.equal(w.vrmManager.currentModel.url,desired);
});

for (const [label, configured, expected] of [
    ['raw workshop hash', '/workshop/A#1.vrm?variant=raw#preview', '/workshop/A%231.vrm?variant=raw#preview'],
    ['quoted space from page_config', '/workshop/123/A%20B.vrm', '/workshop/123/A%20B.vrm'],
    ['quoted hash, Unicode, and literal percent sequence from page_config',
        '/workshop/123/A%20%23%20%E8%83%8C%E6%99%AF%20100%2520%20%2B%26%20%5Bx%5D.vrm',
        '/workshop/123/A%20%23%20%E8%83%8C%E6%99%AF%20100%2520%20%2B%26%20%5Bx%5D.vrm'],
    ['quoted local query stays untouched', '/user_vrm/100%25%20done.vrm?variant=raw%20%23#preview',
        '/user_vrm/100%25%20done.vrm?variant=raw%20%23#preview'],
    ['raw literal percent with no escape', '/user_vrm/50%.vrm', '/user_vrm/50%25.vrm'],
    ['HTTPS leaves its pathname and query intact', 'https://cdn.example.test/A%2520%23.vrm?variant=raw%20%23#preview',
        'https://cdn.example.test/A%2520%23.vrm?variant=raw%20%23#preview']
]) test('VRM startup quotes an asset pathname exactly once: ' + label, {timeout:5000}, async () => {
    const h = harness(), w = h.window;
    const startup = startDesktopAvatarBootstrap(h, undefined, async url => {
        if (String(url).startsWith('/api/config/page_config')) {
            return {ok:true,json:async()=>desktopAvatarConfig('A','vrm',83,configured)};
        }
        return {ok:true,json:async()=>({})};
    });
    w.location = {pathname:'/',search:'',href:'https://example.test/'};
    w.__NEKO_MULTI_WINDOW__ = false;
    Object.assign(w.lanlan_config,{lanlan_name:'',model_type:'',live3d_sub_type:''});
    assert.equal(await startup.ready, true);
    await startup.vrmBoot;
    assert.deepEqual(startup.loads, [expected]);
    assert.equal(w.vrmManager.currentModel.url, expected);
});

for (const quality of ['medium', 'low']) test('unavailable A MMD preferences cannot inherit reused B physics at ' + quality, {timeout:5000}, async()=>{
    const h=harness(),w=h.window,started=deferred(),page=deferred(),idle=deferred(),resume=deferred(), observed=[];
    const a='/static/mmd/A/A.pmx',b='/static/mmd/B/B.pmx',cfgA=desktopAvatarConfig('A','mmd',0,a);
    let retained;
    w.renderQuality = quality;
    const startup=startDesktopAvatarBootstrap(h,undefined,async u=>{
        if(String(u).startsWith('/api/config/page_config')){started.resolve();await page.promise;return{ok:true,json:async()=>cfgA};}
        if(u==='/api/characters')return{ok:true,json:async()=>({'猫娘':{A:{...cfgA,mmd:a},B:{model_type:'mmd',mmd:b,mmd_idle_animation:'/B.vmd'}}})};
        if(u.endsWith('/A/mmd_settings'))return{ok:false,status:503};
        return{ok:true,json:async()=>({})};
    },false,{async mmdLoadModel({manager,loads}){
        if(loads.length===1){
            retained=manager;manager.enablePhysics = quality === 'low'; manager.physicsStrength = 0.4;
            manager.loadAnimation=async()=>{idle.resolve();await resume.promise;};
            manager.playAnimation=()=>{};
        } else observed.push([manager===retained,manager.enablePhysics,manager.physicsStrength]);
    }});
    w.location={pathname:'/A',search:'',href:'https://example.test/A'};
    w.__NEKO_MULTI_WINDOW__=false;
    Object.assign(w.lanlan_config,{lanlan_name:'',model_type:'',live3d_sub_type:''});
    await started.promise;
    const switching=w.handleCatgirlSwitch('B','',{switchRevision:83});
    await idle.promise;
    await advanceModelBootTimer(h,45000);
    page.resolve();
    try{assert.equal(await startup.ready,true);await startup.vrmBoot;await new Promise(setImmediate);}
    finally{resume.resolve();assert.equal(await switching,false);}
    assert.deepEqual(startup.loads,[b,a]);
    assert.deepEqual(observed,[[true, quality !== 'low', 1]], 'A should use quality defaults despite reusing B’s WebGL manager');
});

for (const [quality, saved, expected] of [
    ['low', null, [false, 1]],
    ['high', null, [true, 1]],
    ['low', { strength: 0.6 }, [false, 0.6]],
    ['low', { enabled: true }, [true, 1]],
    ['medium', { enabled: false }, [false, 1]],
]) {
    test(`cold MMD startup preserves quality defaults and saved physics: ${quality}/${JSON.stringify(saved)}`, {timeout:2000}, async () => {
        const h = harness(), w = h.window, observed = [], configReply = deferred();
        const path = '/static/mmd/A/A.pmx';
        w.renderQuality = quality;
        const startup = startDesktopAvatarBootstrap(h, undefined, async url => {
            if (String(url).startsWith('/api/config/page_config')) {
                await configReply.promise;
                return { ok: true, json: async () => desktopAvatarConfig('A', 'mmd', 83, path) };
            }
            if (String(url).endsWith('/A/mmd_settings')) {
                return saved ? { ok: true, json: async () => ({ success: true, settings: { physics: saved } }) }
                    : { ok: false, status: 503 };
            }
            return { ok: true, json: async () => ({}) };
        }, false, {
            mmdInit({ manager }) {
                manager.enablePhysics = quality !== 'low';
                manager.physicsStrength = 1;
                manager.applySettings = () => {};
            },
            async mmdLoadModel({ manager }) {
                observed.push([manager.enablePhysics, manager.physicsStrength]);
            },
        });
        w.location = { pathname: '/', search: '', href: 'https://example.test/' };
        w.__NEKO_MULTI_WINDOW__ = false;
        Object.assign(w.lanlan_config, {lanlan_name:'', model_type:'', live3d_sub_type:''});
        configReply.resolve();
        assert.equal(await startup.ready, true);
        await startup.vrmBoot;
        await new Promise(setImmediate);
        assert.deepEqual(startup.loads, [path]);
        assert.deepEqual(observed, [expected], 'physics settings must be correct before model load and warmup');
    });
}

test('successful MMD switch keeps ownership for late texture callbacks until replacement', async () => {
    const h = setupReviewWindow('/'), w = h.window, owners = [];
    h.context.requestAnimationFrame = () => 0;
    h.context.document.querySelector = () => null;
    w.__NEKO_MULTI_WINDOW__ = false;
    Object.assign(w.lanlan_config, { lanlan_name: '', model_type: '', live3d_sub_type: '' });
    h.context.fetch = async url => ({ ok: true, json: async () => url === '/api/characters'
        ? {'猫娘':{ A:{model_type:'mmd',mmd:'/static/mmd/A/A.pmx'}, B:{model_type:'mmd',mmd:'/static/mmd/B/B.pmx'} }}
        : { success: true, settings: {} } });
    const manager = {
        scene: {}, renderer: {}, applySettings() {}, async loadModel(url, options) {
            owners.push(options.ownsLoad);
            return this.currentModel = { url, mesh: {} };
        },
        dispose() { this.currentModel = null; }, async waitForRenderFrame() {}
    };
    w.mmdModuleLoaded = true;
    w._waitForMMDModules = async () => {};
    w.initMMDModel = async () => (w.mmdManager = manager);
    h.load('static/app/app-character.js');
    assert.equal(await w.handleCatgirlSwitch('A', '', {switchRevision:83}), true);
    assert.equal(w.appState._currentSwitchAttemptId, null);
    assert.equal(owners[0](), true, 'committed A still owns its late texture callbacks');
    assert.equal(await w.handleCatgirlSwitch('B', 'A', {switchRevision:84}), true);
    assert.equal(owners[0](), false, 'committed B replaced A');
    assert.equal(owners[1](), true);
});

for (const replaceBeforeAmmo of [false, true]) {
    test('retired MMD warmup cannot attach or touch a replacement: ' + replaceBeforeAmmo, { timeout: 2500 }, async () => {
        const h = setupReviewWindow('/'), w = h.window;
        h.context.console.debug = () => {};
        h.context.requestAnimationFrame = () => 0;
        h.context.document.querySelector = () => null;
        w.THREE = { LoadingManager: class {} };
        h.load('static/mmd/mmd-core.js');
        h.load('static/mmd/mmd-manager.js');
        const manager = new w.MMDManager(), pending = deferred(), resume = deferred();
        const attached = new Set(), added = [], released = [], binds = [], steps = [];
        const model = name => ({
            mesh: { name, updateMatrixWorld() {}, geometry: { dispose() { released.push(name); } } },
            setPhysics() { binds.push(name); this.physics = { dispose() {} }; },
            update() { steps.push(name); }
        });
        manager.renderer = {};
        manager._shouldRender = true;
        manager.scene = {
            add(mesh) { attached.add(mesh); added.push(mesh.name); },
            remove(mesh) { attached.delete(mesh); }
        };
        const old = model('old'), winner = model('winner');
        manager.core._getMMDModule = async () => ({
            MMDLoader: class { load(path, done) { queueMicrotask(() => done(path.endsWith('old.pmx') ? old : winner)); } }
        });
        manager.core._getPhysicsModule = async () => ({
            initAmmo: async () => { pending.resolve(); await resume.promise; },
            MMDAmmoPhysics: class {}
        });
        manager.core._postProcessMaterials = () => {};
        manager.core._logMaterialDiagnostics = () => {};
        manager.core._buildModelInfo = mmd => ({ name: mmd.mesh.name });
        manager.core._restoreUserPreferences = async () => {};
        let owner = true;
        const loading = manager.loadModel('/static/mmd/old.pmx', { ownsLoad: () => owner, embed: true });
        await pending.promise;
        owner = false;
        if (replaceBeforeAmmo) {
            manager.enablePhysics = false;
            await manager.loadModel('/static/mmd/winner.pmx', { embed: true });
        }
        resume.resolve();
        assert.equal(await loading, null);
        assert.deepEqual(added, replaceBeforeAmmo ? ['winner'] : [], 'never mount a PMX waiting to survive warmup');
        assert.deepEqual(binds, [], 'the retired model must not bind a physics world after Ammo returns');
        assert.deepEqual(steps, [], 'no warmup step may run for a retired load');
        assert.deepEqual(released, ['old'], 'dispose only the retired model exactly once');
        assert.equal(manager.currentModel, replaceBeforeAmmo ? winner : null);
        assert.deepEqual([...attached], replaceBeforeAmmo ? [winner.mesh] : []);
    });
}

for (const stage of ['accepted refresh', 'cold waiting for modules', 'cold before model load', 'cold after model load'])
for (const terminal of ['rollback', 'watchdog', 'commit', ...(stage === 'cold waiting for modules'
    ? ['pagehide', 'duplicate'] : stage === 'cold after model load' ? ['pagehide'] : [])]) test(
    'MMD ' + stage + ' across a 46-second queued wait: ' + terminal, { timeout: 5000 }, async () => {
    const h = setupReviewWindow('/'), w = h.window;
    const cold = stage !== 'accepted refresh', postLoad = stage === 'cold after model load';
    const preManager = stage === 'cold waiting for modules';
    const canvas = { dataset: {}, style: {}, classList: { add() {}, remove() {} } };
    const getElement = h.context.document.getElementById;
    if (postLoad) h.context.document.getElementById = id => id === 'mmd-canvas' ? canvas : getElement(id);
    const pageHeld = deferred(), bootPaused = deferred(), releaseBoot = deferred();
    const appearance = [], animations = [], confirmations = [];
    let originalManager, originalMesh, ownToken;
    const idle = '/static/mmd/A-idle.vmd';
    const bEnter = deferred(), bReply = deferred(), cEnter = deferred(), cReply = deferred();
    const old = '/static/mmd/A-old.pmx', accepted = '/static/mmd/A-accepted.pmx', newer = '/static/mmd/C.pmx';
    const role = (name, path, rev) => ({
        ...desktopAvatarConfig(name, 'mmd', rev, path), mmd: path,
        _reserved: { character_uid: { A: UID_A, B: UID_B, C: 'c'.repeat(32) }[name] }
    });
    let clock = 100000, roleFetches = 0, holdRefresh = false, heldRoles = false;
    h.context.Date = class extends Date { static now() { return clock; } };
    const started = startDesktopAvatarBootstrap(h, null, async url => {
        if (String(url).startsWith('/api/config/page_config')) {
            await pageHeld.promise;
            return { ok: true, json: async () => role('A', accepted, 83) };
        }
        if (url === '/api/characters') {
            if (heldRoles && ++roleFetches <= 2) {
                (roleFetches === 1 ? bEnter : cEnter).resolve();
                await (roleFetches === 1 ? bReply : cReply).promise;
                if (roleFetches === 1 || terminal !== 'commit') return { ok: false, status: 503 };
            }
            return { ok: true, json: async () => ({'猫娘': {
                A: { ...role('A', old, 83), mmd_idle_animations: postLoad ? [idle] : [] },
                B: role('B','/static/mmd/B.pmx',84), C: role('C',newer,85)
            }}) };
        }
        if (String(url).endsWith('/A/mmd_settings') && holdRefresh) {
            holdRefresh = false;
            bootPaused.resolve();
            await releaseBoot.promise;
        }
        if (postLoad && String(url).endsWith('/A/mmd_settings')) return {
            ok: true, json: async () => ({ success: true, settings: { lighting: { brightness: 0.8 } } })
        };
        return { ok: true, json: async () => ({success: false}) };
    }, false, {
        async mmdLoadModel({ url, manager }) {
            if (!postLoad || url !== accepted || originalManager) return;
            originalManager = manager;
            originalMesh = manager.currentModel = { url, mesh: {} };
            ownToken = manager._activeLoadToken;
            manager.applySettings = settings => appearance.push(settings.lighting?.brightness);
            manager.loadAnimation = async path => animations.push(path);
            manager.playAnimation = () => animations.push('play');
            bootPaused.resolve();
            await releaseBoot.promise;
            return originalMesh;
        }
    });
    let moduleWaits = 0;
    if (preManager) {
        const waitForModules = w._waitForMMDModules;
        w._waitForMMDModules = async (...args) => {
            const caller = String(new Error().stack).split('\n')[2];
            if (caller?.includes('autoInitMMDOnMainPage') && ++moduleWaits === 1) {
                bootPaused.resolve();
                await releaseBoot.promise;
            }
            return waitForModules(...args);
        };
    }
    if (postLoad) {
        const confirm = w.appCharacter.confirmRestoredRenderer;
        w.appCharacter.confirmRestoredRenderer = (name, type, mesh) => {
            confirmations.push([name, type, mesh]);
            return confirm(name, type, mesh);
        };
    }
    w.location = {pathname:'/',search:'',href:'https://example.test/'};
    w.__NEKO_MULTI_WINDOW__ = false;
    Object.assign(w.lanlan_config, {lanlan_name:'',model_type:'',live3d_sub_type:''});
    if (!cold) assert.equal(await w.handleCatgirlSwitch('A', '', {switchRevision:83}), true);
    holdRefresh = !postLoad && !preManager;
    pageHeld.resolve();
    assert.equal(await started.ready, true);
    await bootPaused.promise;
    if (preManager) assert.equal(w.mmdManager ?? null, null);
    if (postLoad) {
        assert.equal(w.mmdManager.currentModel, originalMesh);
        assert.equal(canvas.style.visibility, 'hidden');
    }
    heldRoles = true;
    const b = w.handleCatgirlSwitch('B','A',{switchRevision:84});
    await bEnter.promise;
    const c = w.handleCatgirlSwitch('C','B',{switchRevision:85});
    releaseBoot.resolve();
    const settlements = async () => {
        await new Promise(setImmediate);
        for (const [id, timer] of [...h.timers.entries()]) {
            if (timer.delay !== 50) continue;
            h.timers.delete(id);
            timer.callback();
        }
        await new Promise(setImmediate);
    };
    await settlements();
    assert.ok([...h.timers.values()].some(t => t.delay === 50), 'boot is waiting for a real in-flight switch');
    clock += 44000;
    bReply.resolve();
    assert.equal(await b,false);
    await cEnter.promise;
    assert.equal(await c,false, 'the third role queued during the second role is replayed separately');
    assert.equal(w.appState.isSwitchingCatgirl, true, 'the queued attempt is now active');
    assert.equal(w.appState._currentSwitchAttemptId, cold ? 2 : 3);
    clock += 3000;
    await settlements();
    const alreadyLoaded = postLoad ? [accepted] : cold ? [] : [old];
    assert.deepEqual(started.loads, alreadyLoaded, 'startup did not steal the provisional C renderer');
    const listening = type => (h.listeners.get(type) || []).length;
    const pendingListeners = listening('neko-character-switch-settled');
    if (preManager) {
        assert.equal(w.mmdManager ?? null, null, 'no manager before the queued switch settles');
        assert.equal(moduleWaits, 1, 'do not begin replacement startup during the active switch');
        assert.equal(pendingListeners, 1);
    }
    if (terminal === 'duplicate') {
        w.dispatchEvent(new h.context.Event('neko-character-switch-settled'));
        await settlements();
        assert.equal(listening('neko-character-switch-settled'), 1, 'premature event must not use the only wake');
        assert.deepEqual(started.loads, []);
    }
    if (terminal === 'pagehide') {
        const leave = (persisted) => w.dispatchEvent(Object.assign(new h.context.Event('pagehide'), { persisted }));
        leave(true);
        assert.equal(listening('neko-character-switch-settled'), 1, 'a bfcache freeze is not teardown');
        leave(false);
        assert.equal(listening('neko-character-switch-settled'), 0, 'teardown retires suspended work');
    }
    let watchdogModel;
    if (terminal === 'watchdog') {
        clock += 42000;
        await advanceModelBootTimer(h, 45000);
        for (let i = 0; i < 8; i++) await settlements();
        assert.equal(w.appState.isSwitchingCatgirl, false, 'the watchdog settles while C still has no response');
        assert.equal(w.lanlan_config.lanlan_name, 'A');
        watchdogModel = w.mmdManager?.currentModel;
        assert.equal(watchdogModel?.url, accepted, 'the watchdog alone restores the accepted A asset');
        assert.deepEqual(started.loads, postLoad ? alreadyLoaded : [...alreadyLoaded, accepted]);
        if (postLoad) {
            assert.equal(watchdogModel, originalMesh);
            assert.equal(canvas.style.visibility, 'visible');
            assert.deepEqual(appearance, [0.8]);
            assert.deepEqual(animations, [idle, 'play']);
        }
    }
    cReply.resolve();
    for (let i = 0; i < 8; i++) await settlements();
    const tookOver = terminal === 'commit';
    const retiredBeforeManager = preManager && terminal === 'pagehide';
    if (terminal === 'duplicate') {
        w.dispatchEvent(new h.context.Event('neko-character-switch-settled'));
        w.dispatchEvent(new h.context.Event('neko-character-switch-settled'));
        await settlements();
    }
    assert.equal(w.lanlan_config.lanlan_name, tookOver ? 'C' : 'A');
    const remainingLoads = tookOver ? [newer] : postLoad || retiredBeforeManager ? [] : [accepted];
    assert.deepEqual(started.loads, [...alreadyLoaded, ...remainingLoads],
        'resume accepted A after failed/expired C, but never reload an already mounted startup mesh');
    assert.equal(w.mmdManager?.currentModel?.url ?? null, tookOver ? newer : retiredBeforeManager ? null : accepted);
    if (watchdogModel) assert.equal(w.mmdManager.currentModel, watchdogModel, 'the late C reply cannot replace the restored mesh');
    if (preManager) {
        assert.equal(moduleWaits, retiredBeforeManager || tookOver ? 1 : 2,
            'only a roll back may start the original boot again');
        assert.equal(listening('neko-character-switch-settled'), 0);
        assert.equal(listening('pagehide'), 0);
    }
    if (postLoad) {
        const resumed = !tookOver && terminal !== 'pagehide';
        assert.deepEqual(appearance, resumed ? [0.8] : []);
        assert.deepEqual(animations, resumed ? [idle, 'play'] : []);
        assert.deepEqual(confirmations, resumed ? [['A', 'mmd', originalMesh.mesh]] : []);
        if (!tookOver) {
            assert.equal(w.mmdManager, originalManager);
            assert.equal(w.mmdManager.currentModel, originalMesh);
            assert.equal(w.mmdManager._activeLoadToken, ownToken);
            assert.equal(canvas.style.visibility, resumed ? 'visible' : 'hidden');
        }
        assert.equal(pendingListeners, 1, 'handoff must wait by event after the last timed poll');
        assert.equal(listening('neko-character-switch-settled'), 0);
        assert.equal(listening('pagehide'), 0);
    }
});

for (const [scenario, moduleEarly] of [['matched', true], ['matched', false], ['foreign', true], ['failed', true]]) {
    test('pinned standalone IPC portrait waits for A identity after real B commit: ' + scenario + '/' + moduleEarly, { timeout:5000 }, async () => {
        const h = setupReviewWindow('/chat','?lanlan_name=A'), w = h.window;
        const started = deferred(), release = deferred(), saved = [], posted = [];
        const pic = portraitInitNodes(h), avatar = 'data:image/png;base64,YQ==';
        const a = '/static/vrm/A.vrm', b = '/static/vrm/B.vrm';
        const role = (name, path, rev) => ({
            ...desktopAvatarConfig(name,'vrm',rev,path), vrm:path,
            _reserved: {character_uid: name === 'A' ? UID_A : UID_B}
        });
        Object.assign(w.lanlan_config,{lanlan_name:'',model_type:'',live3d_sub_type:''});
        h.context.localStorage = {getItem(){return null;},setItem(...args){saved.push(args);}};
        h.context.fetch = async (url, options) => {
            if(options?.method==='POST')posted.push(String(url));
            if(String(url).startsWith('/api/config/page_config')) {
                started.resolve();
                await release.promise;
                if(scenario==='failed')return {ok:false,status:404};
                return {ok:true,json:async()=>role('A',a,0)};
            }
            if(url==='/api/characters')return {ok:true,json:async()=>({'猫娘':{A:role('A',a,0),B:role('B',b,83)}})};
            return {ok:true,json:async()=>({})};
        };
        h.load('static/js/index.js');
        h.load('static/app/app-character.js');
        if(moduleEarly)h.load('static/app/app-chat-avatar.js');
        assert.equal(await w.handleCatgirlSwitch('B','',{switchRevision:83}),true);
        assert.equal(w.lanlan_config.lanlan_name,'B');
        w.__nekoInjectedConfig={lanlan_name:scenario==='foreign'?'C':'A',avatarDataUrl:avatar,avatarModelType:'vrm'};
        const ready=w.startPageConfigLoad();
        await started.promise;
        assert.equal(w.appChatAvatar?.getExternalAvatar()??null,null,'a named IPC avatar is not B');
        assert.notEqual(pic.src,avatar);
        release.resolve();
        assert.equal(await ready,scenario!=='failed');
        if(!moduleEarly)h.load('static/app/app-chat-avatar.js');
        assert.equal(w.getPageSwitchRevision(),83);
        assert.equal(w.lanlan_config.lanlan_name,scenario==='failed'?'B':'A');
        assert.equal(w.appChatAvatar.getExternalAvatar()?.dataUrl??null,scenario==='matched'?avatar:null);
        if(scenario==='matched')assert.equal(pic.src,avatar);
        assert.deepEqual({saved,posted},{saved:[],posted:[]},'pinned IPC stays display-only');
    });
}

for (const terminal of ['rollback', 'commit', 'watchdog', 'pagehide']) {
    test('VRM boot survives a switch after the 46-second deadline: ' + terminal, {timeout: 5000}, async () => {
        const h = setupReviewWindow('/'), w = h.window;
        const page = deferred(), engine = deferred(), releaseEngine = deferred();
        const bEntered = deferred(), bReply = deferred(), cEntered = deferred(), cReply = deferred();
        const alpha = '/static/vrm/A.vrm', successor = '/static/vrm/C.vrm';
        let clock = 100000, gate = true, holdSwitchReads = false, roleReads = 0;
        h.context.Date = class extends Date { static now() { return clock; } };
        const started = startDesktopAvatarBootstrap(h, null, async url => {
            if (String(url).startsWith('/api/config/page_config')) {
                await page.promise;
                return {ok: true, json: async () => desktopAvatarConfig('A', 'vrm', 83, alpha)};
            }
            if (String(url).startsWith('/api/model/vrm/config') && gate) {
                gate = false;
                engine.resolve();
                await releaseEngine.promise;
            }
            if (url === '/api/characters' && holdSwitchReads) {
                const turn = ++roleReads;
                if (turn < 3) {
                    (turn === 1 ? bEntered : cEntered).resolve();
                    await (turn === 1 ? bReply : cReply).promise;
                    if (turn === 1 || terminal !== 'commit') return {ok: false, status: 503};
                }
                return {ok: true, json: async () => ({'猫娘': {
                    A: {model_type:'vrm',vrm:alpha}, C:{model_type:'vrm',vrm:successor}
                }})};
            }
            return {ok:true,json:async()=>({})};
        });
        w.location = {pathname:'/',search:'',href:'https://example.test/'};
        w.__NEKO_MULTI_WINDOW__ = false;
        Object.assign(w.lanlan_config, {lanlan_name:'',model_type:'',live3d_sub_type:''});
        page.resolve();
        assert.equal(await started.ready, true);
        await engine.promise;
        assert.deepEqual(started.loads, [], 'cold startup not yet at model fetch');
        holdSwitchReads = true;
        const b = w.handleCatgirlSwitch('B','A',{switchRevision:84});
        await bEntered.promise;
        assert.equal(await w.handleCatgirlSwitch('C','B',{switchRevision:85}),false);
        releaseEngine.resolve();
        const drain = async () => {
            await new Promise(setImmediate);
            for (const [id, t] of [...h.timers.entries()]) {
                if (t.delay === 50) { h.timers.delete(id); t.callback(); }
            }
            await new Promise(setImmediate);
        };
        await drain();
        assert.ok([...h.timers.values()].some(t => t.delay === 50));
        clock += 44000;
        bReply.resolve();
        assert.equal(await b,false);
        await cEntered.promise;
        clock += 3000;
        await drain();
        assert.ok(w.appState.isSwitchingCatgirl);
        assert.deepEqual(started.loads, [], 'do not compete with C even past the deadline');
        if (terminal === 'pagehide') {
            const leave = persisted => w.dispatchEvent(Object.assign(new h.context.Event('pagehide'), {persisted}));
            const listening = () => h.listeners.get('neko-character-switch-settled') || [];
            const [resume] = listening();
            assert.equal(listening().length, 1, 'startup still owns a settlement wait while C is pending');
            leave(true);
            await drain();
            assert.deepEqual(listening(), [resume], 'entering BFCache retains the exact continuation');
            assert.deepEqual(started.loads, []);
            leave(false);
            await drain();
            assert.equal(listening().length, 0, 'actual teardown cancels the continuation before C settles');
            assert.deepEqual(started.loads, []);
        }
        let recoveredByWatchdog;
        if (terminal === 'watchdog') {
            clock += 45000;
            await advanceModelBootTimer(h, 45000);
            await drain();
            assert.equal(w.appState.isSwitchingCatgirl, false, 'watchdog must settle C while its request is still pending');
            assert.deepEqual(started.loads, [alpha], 'watchdog alone resumes the cold A model');
            recoveredByWatchdog = w.vrmManager.currentModel;
            assert.equal(recoveredByWatchdog.url, alpha);
        }
        cReply.resolve();
        for (let i=0;i<8;i++) await drain();
        await started.vrmBoot;
        const expected = terminal === 'commit' ? successor : terminal === 'pagehide' ? null : alpha;
        assert.equal(w.lanlan_config.lanlan_name, terminal==='commit'?'C':'A');
        assert.deepEqual(started.loads, expected ? [expected] : []);
        assert.equal(w.vrmManager?.currentModel?.url ?? null, expected);
        if (recoveredByWatchdog) assert.equal(w.vrmManager.currentModel, recoveredByWatchdog, 'a late 503 must not replace the recovered mesh');
        assert.equal((h.listeners.get('neko-character-switch-settled')||[]).length,0);
        assert.equal((h.listeners.get('pagehide')||[]).length,0);
        assert.equal(w._isVRMLoading,false);
    });
}

for (const commits of [false, true]) {
    test('VRM saved path retry survives the next switch handoff: ' + (commits ? 'commit' : 'rollback'), {timeout: 5000}, async () => {
        const h = setupReviewWindow('/'), w = h.window;
        const oldMounted = deferred(), releaseOld = deferred();
        const switchEntered = deferred(), releaseSwitch = deferred();
        const old = '/static/vrm/A-old.vrm', saved = '/static/vrm/A%20new.vrm';
        const next = '/static/vrm/B.vrm';
        let configured = old, armSwitch = false, switchStarted = false, switching;
        h.context.Date = class extends Date {
            static now() {
                // Deliver the next real switch in the microtask immediately
                // after the path retry starts checking for settlement.
                if (armSwitch && new Error().stack.includes('at retryStartup (')) {
                    armSwitch = false;
                    queueMicrotask(() => {
                        switchStarted = true;
                        switching = w.handleCatgirlSwitch('B', 'A', {switchRevision: 84});
                    });
                }
                return super.now();
            }
        };
        const startup = startDesktopAvatarBootstrap(h, null, async url => {
            if (String(url).startsWith('/api/config/page_config')) {
                return {ok: true, json: async () => desktopAvatarConfig('A', 'vrm', 83, configured)};
            }
            if (url === '/api/characters') {
                if (switchStarted) {
                    switchEntered.resolve();
                    await releaseSwitch.promise;
                    if (!commits) return {ok: false, status: 503};
                }
                return {ok: true, json: async () => ({'猫娘': {
                    A: {model_type: 'vrm', vrm: configured},
                    B: {model_type: 'vrm', vrm: next},
                }})};
            }
            return {ok: true, json: async () => ({})};
        });
        w.location = {pathname: '/', search: '', href: 'https://example.test/'};
        w.__NEKO_MULTI_WINDOW__ = false;
        Object.assign(w.lanlan_config, {lanlan_name: '', model_type: '', live3d_sub_type: ''});
        const manager = w.vrmManager, load = manager._loadModelInternal;
        manager._loadModelInternal = async function (url, ...args) {
            const model = await load.call(this, url, ...args);
            if (url === old) {
                oldMounted.resolve();
                await releaseOld.promise;
            }
            return model;
        };
        assert.equal(await startup.ready, true);
        await oldMounted.promise;
        configured = saved;
        assert.equal(await w.reloadPageConfig(), true);
        assert.equal(w.vrmModel, saved, 'the same-revision HTTP snapshot successfully saved the new path');
        armSwitch = true;
        releaseOld.resolve();
        await switchEntered.promise;
        assert.equal(w.appState.isSwitchingCatgirl, true);
        assert.equal(manager.currentModel.url, old);
        assert.deepEqual(startup.loads, [old], 'the retry must not fetch the saved model while B owns the latch');
        releaseSwitch.resolve();
        assert.equal(await switching, commits);
        for (let turn = 0; turn < 5; turn++) {
            await new Promise(setImmediate);
            if ([...h.timers.values()].some(timer => timer.delay === 50)) await advanceModelBootTimer(h, 50);
        }
        await startup.vrmBoot;
        assert.equal(w.lanlan_config.lanlan_name, commits ? 'B' : 'A');
        assert.deepEqual(startup.loads, [old, commits ? next : saved]);
        assert.equal(manager.currentModel.url, commits ? next : saved);
        assert.equal(w._isVRMLoading, false);
    });
}

for (const variant of ['fresh path','unchanged path','newer role','newer revision same name']) {
    test('VRM ordinary cold snapshot retains a same-revision queued asset: ' + variant,{timeout:5000},async()=>{
        const h=setupReviewWindow('/'),w=h.window;
        const page=deferred(),switchEntered=deferred(),releaseInit=deferred(),pageStarted=deferred();
        const old='/static/vrm/A-before.vrm', fresh='/static/vrm/A%20new.vrm', latest='/static/vrm/B-latest.vrm';
        const target=variant==='unchanged path'?old:fresh;
        let profile=old;
        const model=(name,path,rev)=>({...desktopAvatarConfig(name,'vrm',rev,path),vrm:path,
            _reserved:{character_uid:name==='A'?UID_A:UID_B}});
        const started=startDesktopAvatarBootstrap(h,null,async url=>{
            if(String(url).startsWith('/api/config/page_config')){
                pageStarted.resolve(); await page.promise;
                return {ok:true,json:async()=>model('A',target,83)};
            }
            if(url==='/api/characters'){
                return {ok:true,json:async()=>({'猫娘':{A:model('A',profile,83),B:model('B',latest,84)}})};
            }
            return {ok:true,json:async()=>({})};
        });
        w.location={pathname:'/',search:'',href:'https://example.test/'};
        w.__NEKO_MULTI_WINDOW__=false;
        Object.assign(w.lanlan_config,{lanlan_name:'',model_type:'',live3d_sub_type:''});
        const manager=w.vrmManager;
        let first=true;
        manager.initThreeJS=async()=>{
            if(first){ first=false; switchEntered.resolve(); await releaseInit.promise; }
        };
        await pageStarted.promise;
        const a=w.handleCatgirlSwitch('A','',{switchRevision:83});
        await switchEntered.promise;
        page.resolve();
        await new Promise(setImmediate);
        assert.equal(w.appState.isSwitchingCatgirl,true);
        assert.deepEqual(started.loads,[]);
        const superseded=variant==='newer role'||variant==='newer revision same name';
        if(superseded){
            const newName=variant==='newer role'?'B':'A';
            if(newName==='A')profile=latest;
            assert.equal(await w.handleCatgirlSwitch(newName,'A',{switchRevision:84}),false);
        }
        releaseInit.resolve();
        const applied = await a;
        assert.equal(applied,!superseded);
        const ready=await started.ready;
        for(let i=0;i<10;i++) {
            await new Promise(setImmediate);
            for (const [id,t] of [...h.timers.entries()]) {
                if(t.delay===50){ h.timers.delete(id); t.callback(); }
            }
        }
        await started.vrmBoot;
        for(let i=0;i<4;i++) await new Promise(setImmediate);
        const expected=superseded?latest:target;
        assert.equal(w.lanlan_config.lanlan_name,variant==='newer role'?'B':'A');
        assert.equal(w.vrmManager.currentModel.url,expected);
        assert.deepEqual(started.loads,superseded?[old,latest]:target===old?[old]:[old,expected]);
        if(!superseded) {
            assert.equal(ready,true);
            assert.equal(w.vrmModel,expected);
        }
    });
}
for (const renderer of ['live2d', 'mmd']) {
    for (const variant of ['fresh', 'unchanged', 'successor', 'unnamed fresh', 'unnamed successor']) {
        test('ordinary cold snapshot retains a queued ' + renderer + ' asset: ' + variant, { timeout: 5000 }, async () => {
            const h = setupReviewWindow('/'), w = h.window;
            const pageEntered = deferred(), pageReply = deferred(), switchEntered = deferred(), switchRelease = deferred();
            const extension = renderer === 'mmd' ? '.pmx' : '.model3.json';
            const root = renderer === 'mmd' ? '/static/mmd/' : '/static/';
            const old = root + 'A-old' + extension, saved = root + 'A-new' + extension, next = root + 'B' + extension;
            const desired = variant === 'unchanged' ? old : saved;
            const beforeRoleProfile = variant.startsWith('unnamed ');
            const superseded = variant.endsWith('successor');
            let heldMmd = false, heldRoles = false;
            const profile = (name, file, revision) => ({
                ...desktopAvatarConfig(name, renderer, revision, file),
                _reserved: { character_uid: name === 'A' ? UID_A : UID_B },
                ...(renderer === 'mmd' ? { mmd: file } : {}),
            });
            const startup = startDesktopAvatarBootstrap(h, null, async url => {
                if (String(url).startsWith('/api/config/page_config')) {
                    pageEntered.resolve();
                    await pageReply.promise;
                    return { ok: true, json: async () => profile('A', desired, 83) };
                }
                if (url === '/api/characters') {
                    if (beforeRoleProfile && !heldRoles) {
                        heldRoles = true;
                        switchEntered.resolve();
                        await switchRelease.promise;
                    }
                    return { ok: true, json: async () => ({ '猫娘': { A: profile('A', old, 83), B: profile('B', next, 84) } }) };
                }
                if (url.includes('/current_live2d_model')) {
                    const isA = url.endsWith('=A');
                    if (isA && !beforeRoleProfile) {
                        switchEntered.resolve();
                        await switchRelease.promise;
                    }
                    return { ok: true, json: async () => ({ success: true, model_info: { path: isA ? old : next } }) };
                }
                return { ok: true, json: async () => ({}) };
            }, renderer === 'live2d', {
                async mmdInit() {
                    if (renderer === 'mmd' && !beforeRoleProfile && !heldMmd) {
                        heldMmd = true;
                        switchEntered.resolve();
                        await switchRelease.promise;
                    }
                },
            });
            w.location = { pathname: '/', search: '', href: 'https://example.test/' };
            w.__NEKO_MULTI_WINDOW__ = false;
            Object.assign(w.lanlan_config, { lanlan_name: '', model_type: '', live3d_sub_type: '' });
            if (renderer === 'live2d') {
                const manager = w.live2dManager, native = manager.loadModel;
                manager.loadModel = async function (input, ...args) {
                    const model = await native.call(this, input, ...args);
                    this._lastLoadedModelPath = model.url;
                    return model;
                };
            }
            await pageEntered.promise;
            const first = w.handleCatgirlSwitch('A', '', { switchRevision: 83 });
            await switchEntered.promise;
            if (beforeRoleProfile) assert.equal(w.lanlan_config.lanlan_name, '', 'roles response is still pending');
            pageReply.resolve();
            await new Promise(setImmediate);
            assert.equal(w.appState._pendingCatgirlSwitch?.newCatgirl, 'A');
            assert.deepEqual(startup.loads, [], 'bootstrap must not compete with the older in-flight owner');
            if (superseded) {
                assert.equal(await w.handleCatgirlSwitch('B', 'A', { switchRevision: 84 }), false);
            }
            switchRelease.resolve();
            await first;
            const ready = await startup.ready;
            for (let i = 0; i < 12; i++) await new Promise(setImmediate);
            const mounted = renderer === 'mmd' ? w.mmdManager?.currentModel : w.live2dManager?.getCurrentModel();
            if (!superseded) assert.equal(ready, true);
            assert.equal(w.lanlan_config.lanlan_name, superseded ? 'B' : 'A');
            assert.equal(mounted?.url, superseded ? next : desired);
            if (superseded) {
                assert.ok(startup.loads.includes(next));
                assert.ok(!startup.loads.includes(saved));
            } else {
                assert.deepEqual(startup.loads, desired === old ? [old] : [old, desired]);
            }
        });
    }
}

for (const terminal of ['rollback', 'commit', 'pagehide']) {
    test('cold Live2D startup survives ownership after the 46-second deadline: ' + terminal, { timeout: 5000 }, async () => {
        const h = setupReviewWindow('/'), w = h.window;
        const firstPreferences = deferred(), releasePreferences = deferred();
        const bEntered = deferred(), bReply = deferred(), cEntered = deferred(), cReply = deferred();
        const alpha = '/A.model3.json', successor = '/C.model3.json';
        let clock = 100000, prefs = 0, switchReads = 0;
        h.context.Date = class extends Date { static now() { return clock; } };
        const startup = startDesktopAvatarBootstrap(h, null, async url => {
            if (String(url).startsWith('/api/config/page_config')) {
                return { ok: true, json: async () => desktopAvatarConfig('A', 'live2d', 83, alpha) };
            }
            if (url === '/api/characters') {
                const turn = ++switchReads;
                if (turn <= 2) {
                    (turn === 1 ? bEntered : cEntered).resolve();
                    await (turn === 1 ? bReply : cReply).promise;
                    if (turn === 1 || terminal !== 'commit') return { ok: false, status: 503 };
                }
                return { ok: true, json: async () => ({ '猫娘': { C: desktopAvatarConfig('C', 'live2d', 85, successor) } }) };
            }
            if (url.includes('/current_live2d_model')) {
                return { ok: true, json: async () => ({ success: true, model_info: { path: successor } }) };
            }
            return { ok: true, json: async () => ({}) };
        }, true, {
            async live2dPreferences() {
                if (++prefs === 1) {
                    firstPreferences.resolve();
                    await releasePreferences.promise;
                }
                return [];
            },
        });
        w.location = { pathname: '/', search: '', href: 'https://example.test/' };
        w.__NEKO_MULTI_WINDOW__ = false;
        Object.assign(w.lanlan_config, { lanlan_name: '', model_type: '', live3d_sub_type: '' });
        assert.equal(await startup.ready, true);
        await firstPreferences.promise;
        const b = w.handleCatgirlSwitch('B', 'A', { switchRevision: 84 });
        await bEntered.promise;
        assert.equal(await w.handleCatgirlSwitch('C', 'B', { switchRevision: 85 }), false);
        releasePreferences.resolve();
        await new Promise(setImmediate);
        assert.ok([...h.timers.values()].some(t => t.delay === 50));
        clock += 44000;
        bReply.resolve();
        assert.equal(await b, false);
        await cEntered.promise;
        clock += 3000;
        for (const [id, timer] of [...h.timers]) {
            if (timer.delay === 50) {
                h.timers.delete(id);
                timer.callback();
            }
        }
        await new Promise(setImmediate);
        assert.equal(w.appState.isSwitchingCatgirl, true);
        assert.deepEqual(startup.loads, [], 'no startup model before the queued C settles');
        if (terminal === 'pagehide') {
            const settlement = h.listeners.get('neko-character-switch-settled') || [];
            const [onSettled] = settlement;
            assert.equal(settlement.length, 1, 'cold startup still owns a single settlement wait');
            w.dispatchEvent(Object.assign(new h.context.Event('pagehide'), { persisted: true }));
            await new Promise(setImmediate);
            assert.deepEqual(h.listeners.get('neko-character-switch-settled'), [onSettled],
                'BFCache entry must keep the same startup continuation');
            assert.deepEqual(startup.loads, []);
            w.dispatchEvent(Object.assign(new h.context.Event('pagehide'), { persisted: false }));
            await new Promise(setImmediate);
            assert.equal((h.listeners.get('neko-character-switch-settled') || []).length, 0,
                'final pagehide must cancel the retained wait before the switch settles');
            assert.deepEqual(startup.loads, []);
        }
        cReply.resolve();
        for (let i = 0; i < 8; i++) await new Promise(setImmediate);
        const expected = terminal === 'commit' ? successor : terminal === 'rollback' ? alpha : null;
        assert.equal(w.lanlan_config.lanlan_name, terminal === 'commit' ? 'C' : 'A');
        assert.deepEqual(startup.loads, expected ? [expected] : []);
        assert.equal(w.live2dManager.getCurrentModel()?.url ?? null, expected);
        assert.equal((h.listeners.get('neko-character-switch-settled') || []).length, 0);
        assert.equal((h.listeners.get('pagehide') || []).length, 0);
    });
}

for (const takeoverSucceeds of [false, true]) {
    test('tutorial MMD boot settles an active switch before loading (success=' + takeoverSucceeds + ')',
        {timeout: 5000}, async () => {
            const h = setupReviewWindow('/'), w = h.window;
            const rolesRequested = deferred(), roles = deferred();
            const original = '/static/mmd/A/original.pmx';
            const next = '/static/mmd/B/next.pmx';
            const profile = (name, revision, url) => ({
                ...desktopAvatarConfig(name, 'mmd', revision, url), mmd: url,
                _reserved: {character_uid: name === 'A' ? UID_A : UID_B}
            });
            let gateRoles = false, userBootMarked = false;
            w.NekoSevenDayTutorialState = {
                isReady: () => true, normalizeRound: round => round, loadState: () => ({}),
                getTodayLocalDate: () => '', getNextAutoRound: () => null
            };
            h.load('static/tutorial/core/avatar-floating-boot-predictor.js');
            const predictor = w.NekoAvatarFloatingBoot;
            predictor.claimDirectTutorialBoot(1);
            const markSkipped = predictor.markUserModelBootSkipped;
            predictor.markUserModelBootSkipped = reason => {
                if (reason === 'mmd-init') userBootMarked = true;
                return markSkipped(reason);
            };
            const view = {style: {}, dataset: {}};
            h.context.document.getElementById = id => id === 'mmd-canvas' ? view : null;
            const startup = startDesktopAvatarBootstrap(h, null, async url => {
                if (String(url).startsWith('/api/config/page_config')) {
                    return {ok:true, json:async () => profile('A', 82, original)};
                }
                if (url === '/api/characters' && gateRoles) {
                    rolesRequested.resolve();
                    return roles.promise;
                }
                return {ok:true, json:async () => ({})};
            });
            w.location = {pathname:'/', search:'', href:'https://example.test/'};
            w.__NEKO_MULTI_WINDOW__ = false;
            assert.equal(await startup.ready, true);
            await new Promise(setImmediate);
            assert.ok(userBootMarked, 'the actual tutorial predictor withheld the normal model boot');
            assert.equal(w.lanlan_config.lanlan_name, 'A');
            assert.deepEqual(startup.loads, []);

            gateRoles = true;
            const switching = w.handleCatgirlSwitch('B', 'A', {switchRevision:83});
            await rolesRequested.promise;
            const recovered = predictor.recoverUserModelBoot('direct-tutorial-boot-failed');
            await new Promise(setImmediate);
            assert.deepEqual(startup.loads, [], 'startup must not touch a model while B owns the active switch');
            gateRoles = false;
            roles.resolve(takeoverSucceeds ? {ok:true, json:async () => ({'猫娘': { B: profile('B', 83, next) }})}
                : {ok:false, status:503});
            assert.equal(await switching, takeoverSucceeds);
            await recovered;
            assert.equal(w.lanlan_config.lanlan_name, takeoverSucceeds ? 'B' : 'A');
            assert.equal(w.mmdManager?.currentModel?.url, takeoverSucceeds ? next : original);
            assert.deepEqual(startup.loads, [takeoverSucceeds ? next : original], 'exactly one settled owner loads');
        });
}

for (const afterSnapshot of ['replace', 'same asset', 'newer owner']) {
    test('cold HTTP VRM snapshot reconciles a mounted older revision (' + afterSnapshot + ')',
        {timeout: 5000}, async () => {
            const h = setupReviewWindow('/'), w = h.window;
            const readStarted = deferred(), page = deferred();
            const engineStarted = deferred(), engine = deferred();
            const old = '/static/vrm/A-old.vrm', saved = '/static/vrm/A-saved.vrm', other = '/static/vrm/B.vrm';
            const desired = afterSnapshot === 'same asset' ? old : saved;
            w.__NEKO_MULTI_WINDOW__ = false;
            h.context.fetch = async url => {
                if (String(url).startsWith('/api/config/page_config')) {
                    readStarted.resolve();
                    await page.promise;
                    return {ok:true, json:async () => desktopAvatarConfig('A', 'vrm', 83, desired)};
                }
                if (url === '/api/characters') return {ok:true, json:async () => ({'猫娘':{
                    A:{model_type:'vrm',vrm:old,_reserved:{character_uid:UID_A}},
                    B:{model_type:'vrm',vrm:other,_reserved:{character_uid:UID_B}},
                }})};
                return {ok:true, json:async () => ({})};
            };
            const loads = reviewFbAttachVrm(h);
            Object.assign(w.lanlan_config, {lanlan_name:'', model_type:'', live3d_sub_type:''});
            const ready = w.startPageConfigLoad(), boot = w.initVRMModel();
            await readStarted.promise;
            assert.equal(await w.handleCatgirlSwitch('A', '', {switchRevision:82}), true);
            const manager = w.vrmManager, model = manager.currentModel;
            assert.equal(model.url, old, 'real switch completed before the HTTP response');
            assert.equal(w.lanlan_config.switch_revision, 82);
            const originalToken = manager._activeLoadToken;
            let refreshEntered = false;
            if (afterSnapshot === 'newer owner') {
                manager.initThreeJS = async () => {
                    if (refreshEntered) return;
                    refreshEntered = true;
                    engineStarted.resolve();
                    await engine.promise;
                };
            }
            page.resolve();
            assert.equal(await ready, true);
            assert.equal(w.lanlan_config.switch_revision, 83);
            assert.equal(w.vrmModel, desired, 'page config accepted the newer authoritative asset');
            if (afterSnapshot === 'newer owner') {
                assert.equal(await Promise.race([engineStarted.promise.then(() => true),boot.then(() => false)]),
                    true, 'the startup must reach the older-asset reconciliation point');
                assert.equal(await w.handleCatgirlSwitch('B', 'A', {switchRevision:84}), true);
                engine.resolve();
            }
            await boot;
            assert.equal(w.vrmManager.currentModel?.url, afterSnapshot === 'newer owner' ? other : desired);
            assert.deepEqual(loads, afterSnapshot === 'same asset' ? [old]
                : [old, afterSnapshot === 'newer owner' ? other : saved]);
            if (afterSnapshot === 'same asset') assert.equal(manager._activeLoadToken, originalToken);
            if (afterSnapshot === 'newer owner') assert.equal(w.lanlan_config.lanlan_name, 'B');
        });
}


for (const result of ['rollback', 'commit', 'pagehide']) {
    test('skipped tutorial Live2D startup waits without replacing the settled owner: ' + result,
        { timeout: 5000 }, async () => {
            const h = setupReviewWindow('/'), w = h.window;
            const rolesRequested = deferred(), roles = deferred();
            const pathA = '/static/fixtures/A.model3.json', pathB = '/static/fixtures/B.model3.json';
            const profile = (name, revision, url) => ({
                ...desktopAvatarConfig(name, 'live2d', revision, url),
                _reserved: { character_uid: name === 'A' ? UID_A : UID_B },
            });
            w.NekoSevenDayTutorialState = {
                isReady: () => true, normalizeRound: round => round, loadState: () => ({}),
                getTodayLocalDate: () => '', getNextAutoRound: () => null,
            };
            h.load('static/tutorial/core/avatar-floating-boot-predictor.js');
            const predictor = w.NekoAvatarFloatingBoot;
            predictor.claimDirectTutorialBoot(1);
            let holdRoles = false;
            const startup = startDesktopAvatarBootstrap(h, null, async url => {
                if (String(url).startsWith('/api/config/page_config')) {
                    return { ok: true, json: async () => profile('A', 82, pathA) };
                }
                if (url === '/api/characters' && holdRoles) {
                    rolesRequested.resolve();
                    return roles.promise;
                }
                if (String(url).startsWith('/api/characters/current_live2d_model')) {
                    return { ok: true, json: async () => ({ success: true, model_info: { path: pathB } }) };
                }
                return { ok: true, json: async () => ({}) };
            }, true);
            w.location = { pathname: '/', search: '', href: 'https://example.test/' };
            w.__NEKO_MULTI_WINDOW__ = false;
            assert.equal(await startup.ready, true);
            await new Promise(setImmediate);
            assert.equal(predictor.wasUserModelBootSkipped(), true);
            assert.equal(w.lanlan_config.lanlan_name, 'A');
            for (const delay of [1500, 4000, 8000]) {
                await advanceModelBootTimer(h, delay);
                assert.deepEqual(startup.loads, [], 'startup watchdogs cannot load a tutorial-owned model');
            }
            holdRoles = true;
            const switching = w.handleCatgirlSwitch('B', 'A', { switchRevision: 83 });
            await rolesRequested.promise;
            const recovering = predictor.recoverUserModelBoot('direct-tutorial-boot-failed');
            await new Promise(setImmediate);
            assert.deepEqual(startup.loads, [], 'no Live2D load may run while a switch owns the page');
            if (result === 'pagehide') {
                const pending = h.listeners.get('neko-character-switch-settled') || [];
                assert.equal(pending.length, 1);
                w.dispatchEvent(Object.assign(new h.context.Event('pagehide'), { persisted: true }));
                await new Promise(setImmediate);
                assert.deepEqual(h.listeners.get('neko-character-switch-settled'), pending);
                w.dispatchEvent(Object.assign(new h.context.Event('pagehide'), { persisted: false }));
                await new Promise(setImmediate);
                assert.deepEqual(h.listeners.get('neko-character-switch-settled'), []);
            }
            holdRoles = false;
            const takeover = result === 'commit';
            roles.resolve(takeover
                ? { ok: true, json: async () => ({ '猫娘': { B: profile('B', 83, pathB) } }) }
                : { ok: false, status: 503 });
            assert.equal(await switching, takeover);
            await recovering;
            assert.equal(w.lanlan_config.lanlan_name, takeover ? 'B' : 'A');
            const expected = result === 'pagehide' ? null : takeover ? pathB : pathA;
            assert.equal(w.live2dManager?.getCurrentModel()?.url || null, expected);
            assert.deepEqual(startup.loads, expected ? [expected] : [], 'only the surviving owner may load');
        });
}

for (const terminal of ['rollback', 'commit', 'ordinary failure', 'bfcache', 'page exit', 'new overlay', 'new asset']) {
    test('MMD rejected startup reports failure only for its settled owner: ' + terminal, { timeout: 5000 }, async () => {
        const h = setupReviewWindow('/'), w = h.window, c = h.context;
        const page = deferred(), aEntered = deferred(), aReply = deferred(), bEntered = deferred(), bReply = deferred();
        const original = '/static/mmd/Miku/Miku.pmx', next = '/static/mmd/B/B.pmx';
        const element = () => ({dataset:{}, classList:{add(){},remove(){}}, style:{removeProperty(key){ delete this[key]; }}});
        const ctn = element(), canvas = element();
        const get = c.document.getElementById;
        c.document.getElementById = id => id === 'mmd-container' ? ctn : id === 'mmd-canvas' ? canvas : get(id);
        const failures = [], rejected = 'A model request failed with 503';
        const errors = [];
        c.console.error = (...args) => errors.push(args.map(String).join(' '));
        let session = 0;
        w._createMMDLoadingSessionId = () => 'fixture-' + ++session;
        w._waitForMMDModules = async () => {};
        w._waitForMMDRenderFrame = async () => {};
        w.MMDLoadingOverlay = {
            begin(id) { ctn.dataset.mmdLoadingSessionId = id; return true; },
            update(id) { return id === ctn.dataset.mmdLoadingSessionId; },
            end(id) { if (this.update(id)) delete ctn.dataset.mmdLoadingSessionId; },
            fail(id, {detail}) {
                if (!this.update(id)) return false;
                failures.push({role:w.lanlan_config.lanlan_name, detail});
                return true;
            },
        };
        const profile = (name, revision, path) => ({
            ...desktopAvatarConfig(name, 'mmd', revision, path), mmd: path,
        });
        let gateB = true;
        const startup = startDesktopAvatarBootstrap(h, null, async url => {
            if (String(url).startsWith('/api/config/page_config')) {
                await page.promise;
                return {ok:true, json:async () => profile('A', 82, original)};
            }
            if (url === '/api/characters') {
                if (gateB && w.appState.isSwitchingCatgirl) {
                    gateB = false;
                    bEntered.resolve();
                    await bReply.promise;
                    if (terminal !== 'commit') return {ok:false, status:503};
                }
                return {ok:true, json:async () => ({'猫娘':{A:profile('A',82,original),B:profile('B',83,next)}})};
            }
            return {ok:true,json:async () => ({})};
        }, false, {
            async mmdLoadModel({url}) {
                if (url !== original) return;
                aEntered.resolve();
                await aReply.promise;
                throw new Error(rejected);
            }
        });
        w.location = {pathname:'/', search:'', href:'https://example.test/'};
        w.__NEKO_MULTI_WINDOW__ = false;
        Object.assign(w.lanlan_config,{lanlan_name:'',model_type:'',live3d_sub_type:''});
        page.resolve();
        assert.equal(await startup.ready,true);
        await aEntered.promise;
        const switching = terminal === 'ordinary failure' ? null : w.handleCatgirlSwitch('B','A',{switchRevision:83});
        if (switching) await bEntered.promise;
        aReply.resolve();
        await new Promise(setImmediate);
        if (switching) {
            assert.equal(w.appState.isSwitchingCatgirl,true);
            assert.deepEqual(failures,[],'no A error while B owns a pending switch');
            if (terminal === 'bfcache' || terminal === 'page exit') {
                w.dispatchEvent(Object.assign(new c.Event('pagehide'),{persisted:terminal === 'bfcache'}));
            }
            if (terminal === 'new overlay') w.MMDLoadingOverlay.begin('new-loading-session');
            if (terminal === 'new asset') w.mmdModel = '/static/mmd/replacement.pmx';
            bReply.resolve();
            assert.equal(await switching,terminal === 'commit',errors.join('\n'));
        }
        await new Promise(setImmediate);
        const shouldReport = ['rollback','bfcache','ordinary failure'].includes(terminal);
        assert.deepEqual(failures,shouldReport ? [{role:'A',detail:rejected}] : []);
        assert.deepEqual(startup.loads,terminal === 'commit' ? [original,next] : [original],
            'a terminal model error does not cause a retry loop or steal a newer model');
        if (terminal === 'commit') assert.equal(w.mmdManager.currentModel.url,next);
        if (terminal === 'new overlay') assert.equal(ctn.dataset.mmdLoadingSessionId,'new-loading-session');
        assert.equal((h.listeners.get('neko-character-switch-settled') || []).length,0);
        assert.equal((h.listeners.get('pagehide') || []).length,0);
    });
}

for (const outcome of ['success', 'load failure', 'timeout']) {
    test('the VRM lock resets only after a current switch loads: ' + outcome, {timeout: 5000}, async () => {
        const h = setupReviewWindow('/'), w = h.window;
        const entered = deferred(), received = deferred(), locks = [];
        const next = '/static/vrm/B.vrm';
        w.__NEKO_MULTI_WINDOW__ = false;
        h.context.fetch = async url => {
            if (url === '/api/characters') return {ok: true, json: async () => ({'猫娘': {
                B: {model_type:'vrm', vrm:next, _reserved:{character_uid:UID_B}},
            }})};
            return {ok: true, json: async () => ({})};
        };
        const loads = reviewFbAttachVrm(h);
        const manager = w.vrmManager;
        manager.core = {setLocked: locked => locks.push([locked, manager.currentModel?.url])};
        const load = manager._loadModelInternal.bind(manager);
        manager._loadModelInternal = async (...args) => {
            entered.resolve();
            await received.promise;
            if (outcome === 'load failure') throw new Error('fixture model read failed');
            return load(...args);
        };

        const switching = w.handleCatgirlSwitch('B', '', {switchRevision:83});
        try {
            await entered.promise;
            assert.equal(w.appState.isSwitchingCatgirl, true);
            assert.equal(manager.currentModel, null);
            assert.deepEqual(locks, [], 'a pending model must not reset the avatar lock');
            if (outcome === 'timeout') {
                await advanceModelBootTimer(h, 45000);
                assert.equal(w.appState.isSwitchingCatgirl, false);
                assert.deepEqual(locks, [], 'the timed-out switch has not reset the lock');
            }
        } finally {
            received.resolve();
        }

        assert.equal(await switching, outcome === 'success');
        assert.deepEqual(loads, outcome === 'load failure' ? [] : [next]);
        assert.deepEqual(locks, outcome === 'success' ? [[false, next]] : [],
            'only a successful, current switch may unlock the loaded model');
    });
}

for (const [beforeMount, sharedAsset] of [[false, false], [false, true], [true, false], [true, true]]) {
    test('pinned cold VRM recovers after watchdog (beforeMount=' + beforeMount + ', shared=' + sharedAsset + ')',
        {timeout: 5000}, async () => {
            const h = setupReviewWindow('/A'), w = h.window;
            const requested = deferred(), response = deferred(), blockedB = deferred(), holdB = deferred();
            const a = '/static/vrm/A.vrm', b = sharedAsset ? a : '/static/vrm/B.vrm';
            w.__NEKO_MULTI_WINDOW__ = false;
            h.context.fetch = async url => {
                if (String(url).startsWith('/api/config/page_config')) {
                    assert.equal(new URL(String(url), w.location.href).searchParams.get('lanlan_name'), 'A');
                    requested.resolve();
                    await response.promise;
                    return {ok:true, json:async () => desktopAvatarConfig('A', 'vrm', 0, a)};
                }
                if (url === '/api/characters') return {ok:true, json:async () => ({'猫娘':{
                    A:{model_type:'vrm',vrm:a,_reserved:{character_uid:UID_A}},
                    B:{model_type:'vrm',vrm:b,_reserved:{character_uid:UID_B}},
                }})};
                return {ok:true, json:async () => ({})};
            };
            const loads = reviewFbAttachVrm(h);
            const manager = w.vrmManager;
            const load = manager._loadModelInternal.bind(manager);
            let first = true;
            const requestedPaths = [];
            manager._loadModelInternal = async (...args) => {
                requestedPaths.push(args[0]);
                if (!first) return load(...args);
                first = false;
                if (beforeMount) {
                    blockedB.resolve(null);
                    await holdB.promise;
                    return load(...args);
                }
                const model = await load(...args);
                blockedB.resolve(model);
                await holdB.promise;
                return model;
            };
            const ready = w.startPageConfigLoad(), boot = w.initVRMModel();
            await requested.promise;
            const switching = w.handleCatgirlSwitch('B', '', {switchRevision:83});
            try {
                const discarded = await blockedB.promise;
                const retiredToken = manager._activeLoadToken;
                assert.equal(manager.currentModel, discarded, beforeMount ? 'B has not mounted anything yet' : 'B mounted before its manager promise finished');
                assert.equal(w.appState.isSwitchingCatgirl, true);
                await advanceModelBootTimer(h, 45000);
                assert.equal(w.appState.isSwitchingCatgirl, false);
                assert.equal(w.lanlan_config.lanlan_name, '');
                assert.equal(manager.currentModel, discarded, 'timeout must not suddenly complete the pending renderer');
                assert.equal(manager._isLoadingModel, true, 'the retired manager call is still pending when the page config arrives');
                response.resolve();
                assert.equal(await ready, true);
                assert.equal(w.lanlan_config.switch_revision, 0);
                assert.equal(w.vrmModel, a);
                await boot;
                assert.equal(manager.currentModel.url, a);
                assert.notEqual(manager.currentModel, discarded, 'same URL still needs the correct owner');
                assert.ok(manager._activeLoadToken > retiredToken, 'A fences the retired manager invocation');
                assert.equal(manager._isLoadingModel, true, 'A can render while B still has a pending promise');
                assert.deepEqual(requestedPaths, [b, a]);
                assert.deepEqual(loads, beforeMount ? [a] : [b, a]);
            } finally {
                response.resolve();
                holdB.resolve();
                assert.equal(await switching, false);
            }
            assert.equal(manager.currentModel?.url, a, 'a late retired B cannot retake the preview');
            assert.equal(manager._isLoadingModel, false, 'both manager calls drain after B returns');
            assert.deepEqual(loads, beforeMount ? [a] : [b, a], 'a retired pre-mount B may not enter the scene');
        });
}

for (const variant of ['changed asset', 'same asset', 'new owner', 'query preview', 'ordinary zero']) {
    test('cold zero-revision VRM snapshot retains only the right owner: ' + variant, {timeout: 5000}, async () => {
        const h = setupReviewWindow(variant === 'query preview' || variant === 'ordinary zero' ? '/' : '/A',
            variant === 'query preview' ? '?lanlan_name=A' : ''), w = h.window;
        const read = deferred(), response = deferred(), entered = deferred(), release = deferred();
        const original = '/static/vrm/old.vrm', saved = '/static/vrm/new.vrm', b = '/static/vrm/B.vrm';
        const desired = variant === 'same asset' ? original : saved;
        w.__NEKO_MULTI_WINDOW__ = false;
        h.context.fetch = async url => {
            if (String(url).startsWith('/api/config/page_config')) {
                read.resolve();
                await response.promise;
                return {ok:true, json:async () => desktopAvatarConfig('A', 'vrm', 0, desired)};
            }
            if (url === '/api/characters') return {ok:true, json:async () => ({'猫娘':{
                A:{model_type:'vrm',vrm:original,_reserved:{character_uid:UID_A}},
                B:{model_type:'vrm',vrm:b,_reserved:{character_uid:UID_B}},
            }})};
            if (url === '/api/model/vrm/config' && variant === 'new owner') {
                entered.resolve();
                await release.promise;
            }
            return {ok:true, json:async () => ({})};
        };
        const loads = reviewFbAttachVrm(h);
        const ready = w.startPageConfigLoad(), boot = w.initVRMModel();
        await read.promise;
        assert.equal(await w.handleCatgirlSwitch('A', '', {switchRevision:83}), true);
        const manager = w.vrmManager, before = manager.currentModel;
        assert.equal(before?.url, original);
        assert.equal(w.lanlan_config.switch_revision, 83);
        response.resolve();
        if (variant === 'ordinary zero') {
            assert.equal(await ready, false, 'revision zero on / must not displace a live revision');
            await boot;
            assert.equal(w.lanlan_config.switch_revision, 83);
            assert.equal(manager.currentModel, before);
            assert.deepEqual(loads,[original]);
            return;
        }
        assert.equal(await ready, true);
        assert.equal(w.lanlan_config.switch_revision, 0, 'named revision zero was accepted');
        assert.equal(w.vrmModel, desired);
        if (variant === 'new owner') {
            try {
                assert.equal(await Promise.race([entered.promise.then(() => true), boot.then(() => false)]), true);
                assert.equal(await w.handleCatgirlSwitch('B', 'A', {switchRevision:84}), true);
            } finally {
                release.resolve();
            }
        }
        await boot;
        const wanted = variant === 'new owner' ? b : desired;
        assert.equal(manager.currentModel?.url, wanted);
        assert.deepEqual(loads, wanted === original ? [original] : [original,wanted]);
        if (variant === 'same asset') assert.equal(manager.currentModel, before);
        if (variant === 'new owner') assert.equal(w.lanlan_config.lanlan_name, 'B');
    });
}

for (const variant of ['changed asset', 'same asset', 'newer owner']) {
    test('queued named VRM snapshot participates after the exact positive commit: ' + variant,
        {timeout:5000}, async () => {
        const h = setupReviewWindow('/A'), w = h.window;
        w.__NEKO_MULTI_WINDOW__ = false;
        const reading = deferred(), page = deferred(), mountEntered = deferred(), mount = deferred();
        const old = '/static/vrm/old.vrm';
        const saved = variant === 'same asset' ? old : '/static/vrm/saved.vrm';
        const b = '/static/vrm/B.vrm';
        h.context.fetch = async url => {
            if (String(url).startsWith('/api/config/page_config')) {
                reading.resolve(); await page.promise;
                return {ok:true, json:async () => desktopAvatarConfig('A','vrm',0,saved)};
            }
            if (url === '/api/characters') return {ok:true, json:async () => ({'猫娘':{
                A:{model_type:'vrm',vrm:old,_reserved:{character_uid:UID_A}},
                B:{model_type:'vrm',vrm:b,_reserved:{character_uid:UID_B}},
            }})};
            return {ok:true,json:async () => ({})};
        };
        const paths = reviewFbAttachVrm(h);
        const m = w.vrmManager;
        let waited = false;
        m.initThreeJS = async () => {
            if (w.appState.isSwitchingCatgirl && !waited) {
                waited = true; mountEntered.resolve(); await mount.promise;
            }
        };
        const ready = w.startPageConfigLoad(), boot = w.initVRMModel();
        await reading.promise;
        const positive = w.handleCatgirlSwitch('A','',{switchRevision:83});
        try {
            await mountEntered.promise;
            const originalAttempt = w.appState._currentSwitchAttemptId;
            page.resolve();
            for (let i = 0; i < 5 && !w.appState._pendingCatgirlSwitch; i++) await new Promise(setImmediate);
            assert.equal(w.appState._pendingCatgirlSwitch?.newCatgirl,'A');
            assert.equal(w.appState._pendingCatgirlSwitch?.switchRevision,0);
            assert.deepEqual(paths,[], 'the preview snapshot really arrived before A/83 mounted');
            if (variant === 'newer owner') assert.equal(await w.handleCatgirlSwitch('B','A',{switchRevision:84}),false);
            mount.resolve();
            await positive;
            for (let i = 0; i < 15; i++) {
                if ([...h.timers.values()].some(t => t.delay === 50)) await advanceModelBootTimer(h,50);
                else await new Promise(setImmediate);
            }
            assert.equal(await ready,variant!=='newer owner');
            await boot;
            if (variant === 'newer owner') {
                assert.deepEqual([w.lanlan_config.lanlan_name,w.lanlan_config.switch_revision],['B',84]);
                assert.deepEqual(paths,[old,b],'superseded preview may not load its saved path');
                assert.equal(m.currentModel.url,b);
            } else {
                assert.equal(w.appCharacter.committedPageModelAttempt(),originalAttempt);
                assert.equal(w.getPageSwitchRevision(),83,'local revision zero does not lower authority');
                assert.deepEqual([w.lanlan_config.lanlan_name,w.lanlan_config.switch_revision],['A',0]);
                assert.equal(w.vrmModel,saved);
                assert.equal(m.currentModel.url,saved);
                assert.deepEqual(paths, variant === 'same asset' ? [old] : [old,saved]);
            }
        } finally { page.resolve(); mount.resolve(); }
    });
}

for (const variant of ['changed asset', 'same asset', 'newer owner']) {
    test('queued named MMD snapshot participates after the exact positive commit: ' + variant,
        {timeout:5000}, async () => {
        const h = harness(), w = h.window;
        const read = deferred(), page = deferred(), downloading = deferred(), mount = deferred();
        const old = '/static/mmd/A/old.pmx';
        const saved = variant === 'same asset' ? old : '/static/mmd/A/saved.pmx';
        const b = '/static/mmd/B/model.pmx';
        function role(name, path) {
            return {model_type:'live3d', live3d_sub_type:'mmd', mmd:path,
                _reserved:{character_uid:name==='A' ? UID_A : UID_B}};
        }
        const boot = startDesktopAvatarBootstrap(h, undefined, async url => {
            if (String(url).startsWith('/api/config/page_config')) {
                assert.equal(new URL(String(url), w.location.href).searchParams.get('lanlan_name'),'A');
                read.resolve(); await page.promise;
                return {ok:true, json:async () => desktopAvatarConfig('A','mmd',0,saved)};
            }
            if (url === '/api/characters') return {ok:true,json:async () => ({'猫娘':{
                A:role('A',old), B:role('B',b),
            }})};
            return {ok:true,json:async () => ({})};
        }, false, {
            async mmdLoadModel({url, loads}) {
                if (url === old && loads.length === 1) {
                    downloading.resolve(); await mount.promise;
                }
            },
        });
        w.location = {pathname:'/A', search:'', href:'https://example.test/A'};
        w.__NEKO_MULTI_WINDOW__ = false;
        Object.assign(w.lanlan_config,{lanlan_name:'',model_type:'',live3d_sub_type:''});
        await read.promise;
        const positive = w.handleCatgirlSwitch('A','',{switchRevision:83});
        try {
            await downloading.promise;
            const attempt = w.appState._currentSwitchAttemptId;
            page.resolve();
            for (let i=0;i<5 && !w.appState._pendingCatgirlSwitch;i++) await new Promise(setImmediate);
            assert.equal(w.appState._pendingCatgirlSwitch?.newCatgirl,'A');
            assert.equal(w.appState._pendingCatgirlSwitch?.switchRevision,0);
            assert.ok(!w.mmdManager.currentModel,'named config arrives before A/83 finishes loading');
            if (variant==='newer owner') assert.equal(await w.handleCatgirlSwitch('B','A',{switchRevision:84}),false);
            mount.resolve();
            assert.equal(await positive,variant!=='newer owner');
            for (let i=0;i<15;i++) {
                if ([...h.timers.values()].some(t=>t.delay===50)) await advanceModelBootTimer(h,50);
                else await new Promise(setImmediate);
            }
            assert.equal(await boot.ready,variant!=='newer owner');
            await boot.vrmBoot;
            if (variant==='newer owner') {
                assert.deepEqual([w.lanlan_config.lanlan_name,w.lanlan_config.switch_revision],['B',84]);
                assert.deepEqual(boot.loads,[old,b]);
                assert.equal(w.mmdManager.currentModel.url,b);
            } else {
                assert.equal(w.appCharacter.committedPageModelAttempt(),attempt);
                assert.equal(w.getPageSwitchRevision(),83,'named revision zero does not lower global ordering');
                assert.deepEqual([w.lanlan_config.lanlan_name,w.lanlan_config.switch_revision],['A',0]);
                assert.equal(w.mmdManager.currentModel.url,saved);
                assert.deepEqual(boot.loads, saved===old ? [old] : [old,saved]);
            }
        } finally {page.resolve();mount.resolve();}
    });
}


for (const scenario of ['changed asset', 'same asset', 'newer queued owner']) {
    test('queued named Live2D snapshot survives its positive commit: ' + scenario, { timeout: 5000 }, async () => {
        const h = setupReviewWindow('/A'), w = h.window, c = h.context;
        const reading = deferred(), snapshot = deferred(), downloading = deferred(), mount = deferred();
        const old = '/static/mao_pro/old.model3.json';
        const saved = scenario === 'same asset' ? old : '/static/mao_pro/saved.model3.json';
        const other = '/static/mao_pro/B.model3.json';
        const loads = [], domReady = [];
        w.__NEKO_MULTI_WINDOW__ = false;
        w.requestAnimationFrame = () => 0;
        c.document.querySelector = () => null;
        c.document.getElementById = id => id === 'live2d-canvas' ? { style: {} } : null;
        c.document.addEventListener = (name, fn) => { if (name === 'DOMContentLoaded') domReady.push(fn); };
        c.Live2DManager = class {
            currentModel = null; pixi_app = { renderer: {} }; _activeLoadToken = 0;
            getCurrentModel() { return this.currentModel; }
            removeModel() { this.currentModel = null; this._lastLoadedModelPath = null; }
            async ensurePIXIReady() {}
            async loadUserPreferences() { return []; }
            getEmotionMapping() { return {}; }
            setupUnloadCleanup() {}
            async loadModel(input, options) {
                ++this._activeLoadToken;
                const path = typeof input === 'string' ? input : input.url;
                loads.push(path);
                if (loads.length === 1) {
                    downloading.resolve();
                    await mount.promise;
                } else if (path === saved && saved !== old) {
                    assert.ok(options.preservePreviousUntilLoaded, 'replacing a visible model keeps it until the saved asset is ready');
                }
                this._lastLoadedModelPath = path;
                return (this.currentModel = { url: path });
            }
        };
        c.fetch = async input => {
            const url = new URL(String(input), w.location.href);
            if (url.pathname === '/api/config/page_config') {
                assert.equal(url.searchParams.get('lanlan_name'), 'A');
                reading.resolve();
                await snapshot.promise;
                return { ok: true, json: async () => desktopAvatarConfig('A', 'live2d', 0, saved) };
            }
            if (url.pathname === '/api/characters') return { ok: true, json: async () => ({ '猫娘': {
                A: { model_type: 'live2d', _reserved: { character_uid: UID_A } },
                B: { model_type: 'live2d', _reserved: { character_uid: UID_B } },
            } }) };
            if (url.pathname === '/api/characters/current_live2d_model') return { ok: true, json: async () => ({
                success: true, model_info: { path: url.searchParams.get('catgirl_name') === 'B' ? other : old },
            }) };
            return { ok: true, json: async () => ({}) };
        };
        // Use index.html's order; the real initializer consumes pageConfigReady.
        h.load('static/live2d/live2d-init.js');
        h.load('static/js/index.js');
        h.load('static/app/app-character.js');
        const ready = w.startPageConfigLoad();
        for (const fn of domReady) fn();
        await reading.promise;
        const positive = w.handleCatgirlSwitch('A', '', { switchRevision: 83 });
        try {
            await downloading.promise;
            const attempt = w.appState._currentSwitchAttemptId;
            snapshot.resolve();
            for (let i = 0; i < 8 && !w.appState._pendingCatgirlSwitch; i++) await new Promise(setImmediate);
            assert.equal(w.appState._pendingCatgirlSwitch?.newCatgirl, 'A');
            assert.equal(w.appState._pendingCatgirlSwitch?.switchRevision, 0);
            assert.ok(!w.live2dManager.currentModel, 'page config arrives before the old model is mounted');
            const newer = scenario === 'newer queued owner';
            if (newer) assert.equal(await w.handleCatgirlSwitch('B', 'A', { switchRevision: 84 }), false);
            mount.resolve();
            await positive;
            for (let i = 0; i < 24; i++) {
                if ([...h.timers.values()].some(timer => timer.delay === 50)) await advanceModelBootTimer(h, 50);
                else await new Promise(setImmediate);
            }
            assert.equal(await ready, !newer);
            if (newer) {
                assert.equal(w.lanlan_config.lanlan_name, 'B');
                assert.equal(w.lanlan_config.switch_revision, 84);
                assert.equal(w.getPageSwitchRevision(), 84);
                assert.equal(w.live2dManager.currentModel?.url, other);
                assert.deepEqual(loads, [old, other]);
            } else {
                assert.equal(w.lanlan_config.lanlan_name, 'A');
                assert.equal(w.live2dManager.currentModel?.url, saved, 'the saved preview model is actually mounted');
                assert.equal(w.lanlan_config.switch_revision, 0);
                assert.equal(w.getPageSwitchRevision(), 83, 'the projected preview cannot lower global ordering');
                assert.equal(w.appCharacter.committedPageModelAttempt(), attempt);
                assert.equal(w.cubism4Model, saved);
                assert.ok(w.appCharacter.hasCommittedPageModel('A', 0, { pinnedPreview: true, allowPositivePreviewOwner: true }));
                assert.deepEqual(loads, saved === old ? [old] : [old, saved]);
            }
        } finally { snapshot.resolve(); mount.resolve(); }
    });
}

for (const variant of ['after pngtuber commit', 'before pngtuber commit', 'rollback', 'vrm successor']) {
    test('pinned VRM download observes the committed renderer boundary: ' + variant, {timeout: 5000}, async () => {
        const h = setupReviewWindow('/A'), w = h.window;
        w.__NEKO_MULTI_WINDOW__ = false;
        const reading = deferred(), page = deferred(), downloading = deferred(), releaseVrm = deferred();
        const bLoading = deferred(), releaseB = deferred(), attemptedMount = deferred();
        const old = '/static/vrm/old.vrm', saved = '/static/vrm/saved.vrm', b = '/static/vrm/B.vrm';
        const paths = [], removed = [], disposed = [];
        h.context.fetch = async url => {
            if (String(url).startsWith('/api/config/page_config')) {
                reading.resolve(); await page.promise;
                return {ok:true, json:async () => desktopAvatarConfig('A', 'vrm', 0, saved)};
            }
            if (url === '/api/characters') return {ok:true, json:async () => ({'猫娘':{
                A:{model_type:'vrm',vrm:old,_reserved:{character_uid:UID_A}},
                B:variant==='vrm successor' ? {model_type:'vrm',vrm:b,_reserved:{character_uid:UID_B}}
                    : {model_type:'pngtuber',pngtuber:{idle_image:'/B.png'},_reserved:{character_uid:UID_B}},
            }})};
            return {ok:true, json:async () => ({})};
        };
        w.PNGTuberManager = function PNGTuberManager() {};
        w.loadPNGTuberAvatar = async () => {
            bLoading.resolve(); await releaseB.promise;
            if (variant==='rollback') throw new Error('B asset failed after teardown');
        };
        reviewFbAttachVrm(h);
        const m = w.vrmManager;
        m._disposeShadowResources = () => {};
        m.core = {_disposeAbandonedVRM: async vrm => {disposed.push(vrm.path);}};
        m._loadModelInternal = async (url, opts, token) => {
            if (url === saved) {downloading.resolve(); await releaseVrm.promise;}
            if (!m._isLoadTokenActive(token)) return null;
            const scene={visible:true,removeFromParent(){removed.push(url);}};
            const model={url, vrm:{scene,path:url}};
            paths.push(url);
            m.currentModel=model;
            if (url === saved) attemptedMount.resolve();
            return model;
        };
        const ready = w.startPageConfigLoad(), boot = w.initVRMModel();
        await reading.promise;
        assert.equal(await w.handleCatgirlSwitch('A', '', {switchRevision:83}), true);
        assert.equal(m.currentModel.url,old);
        page.resolve();
        assert.equal(await ready,true);
        await downloading.promise;
        const token=m._activeLoadToken;
        const successor=w.handleCatgirlSwitch('B','A',{switchRevision:84});
        if (variant!=='vrm successor') {
            await bLoading.promise;
            assert.equal(m._activeLoadToken,token,'unsettled target must not retire the recoverable load');
            if (variant==='before pngtuber commit') {
                releaseVrm.resolve();
                await attemptedMount.promise;
                assert.equal(m.currentModel.url,saved,'exercise a load attaching before final commit');
            }
            releaseB.resolve();
        }
        assert.equal(await successor,variant!=='rollback');
        releaseVrm.resolve();
        if (variant==='before pngtuber commit') {
            await new Promise(setImmediate);
            if ([...h.timers.values()].some(t=>t.delay===50)) await advanceModelBootTimer(h,50);
        }
        await boot;
        const expected = variant==='rollback'?saved:variant==='vrm successor'?b:null;
        assert.equal(m.currentModel?.url??null,expected);
        assert.deepEqual(paths,variant==='before pngtuber commit'?[old,saved]:expected?[old,expected]:[old]);
        assert.deepEqual(removed,variant==='before pngtuber commit'?[saved]:[]);
        assert.deepEqual(disposed,variant==='before pngtuber commit'?[saved]:[]);
        if(variant==='rollback')assert.equal(m._activeLoadToken,token);
    });
}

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

test('a legacy local commit does not retire a pending stamped desktop snapshot for the same role', {timeout:5000}, async () => {
    const h = harness(), w = h.window;
    const hold = deferred(), entered = deferred(), desktopReady = deferred();
    w.__nekoStorageLocationStartupBarrier = desktopReady.promise;
    const old = '/static/vrm/A-old.vrm', fresh = '/static/vrm/A-fresh.vrm', b = '/static/vrm/B.vrm';
    const startup = startDesktopAvatarBootstrap(h, {lanlan_name:'A', switch_revision:83,model_type:'vrm'}, async url => {
        if (String(url).startsWith('/api/config/page_config')) {
            entered.resolve(); await hold.promise;
            return {ok:true,json:async()=>desktopAvatarConfig('A','vrm',83,fresh)};
        }
        if (url === '/api/characters') return {ok:true,json:async()=>({'猫娘':{
            A:{model_type:'vrm',vrm:old,_reserved:{character_uid:UID_A}},
            B:{model_type:'vrm',vrm:b,_reserved:{character_uid:UID_B}}
        }})};
        return {ok:true,json:async()=>({})};
    });
    assert.equal(await w.handleCatgirlSwitch('B','',{switchRevision:82}),true);
    desktopReady.resolve();
    await entered.promise;
    const gate = w.__nekoPageModelConfigPending;
    assert.equal(gate.revision,83); assert.equal(gate.pinned,false);
    assert.equal(w.lanlan_config.lanlan_name,'B');
    assert.equal(await w.handleCatgirlSwitch('A','B'), true);
    const survives = w.__nekoPageModelConfigPending===gate;
    assert.equal(w.vrmManager.currentModel.url,old,'the real legacy attempt mounted the older model');
    hold.resolve();
    assert.equal(await startup.ready,true);
    assert.equal(survives,true,'unstamped commit must not retire a fresher model snapshot');
    await startup.vrmBoot;
    assert.deepEqual([w.lanlan_config.lanlan_name,w.lanlan_config.switch_revision],['A',83]);
    assert.equal(w.vrmModel,fresh);
    assert.equal(w.vrmManager.currentModel.url,fresh);
});

for (const scenario of ['matching IPC portrait','stale identity','no replacement']) {
    test('Pet popup settles a failed local capture: '+scenario, {timeout:5000}, async () => {
        const h=popupHarness(), w=h.window, c=h.context;
        w.location.pathname='/';
        w.lanlan_config.switch_revision=83;
        w.cubism4Model='model-a';
        w.requestAnimationFrame=()=>0;
        h.dom.chatAvatarPreviewCard = {hidden:false,style:{},classList:{add(){},remove(){}}};
        const image='data:image/png;base64,cG9ydHJhaXQ=';
        const pending=deferred(), entered=deferred();
        w.avatarPortrait={capture:()=>{entered.resolve();return pending.promise;}};
        h.load('static/app/app-chat-avatar-editor.js');w.appChatAvatarEditor.initialize();
        const running=w.appChatAvatar.showPopup(null,{forceRefresh:true,showCard:true});
        await entered.promise;
        assert.equal(h.dom.chatAvatarPreviewStatus.textContent,'chat.avatarPreviewRefreshing');
        if (scenario!=='no replacement') w.appChatAvatar.setExternalAvatar(image,'live2d',{displayOnly:true});
        if (scenario==='matching IPC portrait') {
            assert.equal(h.dom.chatAvatarPreviewImage.src,image,'editor shows the arriving IPC portrait');
            assert.equal(h.dom.chatAvatarPreviewStatus.textContent,'chat.avatarPreviewRefreshing','capture has not yet failed');
        }
        if (scenario==='stale identity') w.lanlan_config.switch_revision=84;
        pending.reject(new Error('fixture local capture failed'));
        await running;
        const keep=scenario==='matching IPC portrait';
        assert.equal(h.dom.chatAvatarPreviewImage.src,keep?image:undefined);
        assert.equal(h.dom.chatAvatarPreviewStatus.textContent,keep?'chat.avatarPreviewReady · Live2D':'chat.avatarPreviewFailed');
    });
}

for (const result of ['rollback', 'rollback after name write', 'commit', 'pagehide']) {
    test('ordinary non-IPC Live2D cold boot waits for switch settlement: ' + result,
        { timeout: 5000 }, async () => {
            const h = setupReviewWindow('/'), w = h.window;
            const barrier = deferred(), switchHoldEntered = deferred(), switchHold = deferred();
            const pathA = '/static/fixtures/A-ordinary.model3.json';
            const pathB = '/static/fixtures/B-ordinary.model3.json';
            const profile = (name, revision, url) => ({
                ...desktopAvatarConfig(name, 'live2d', revision, url),
                _reserved: { character_uid: name === 'A' ? UID_A : UID_B },
            });
            const pauseAfterNameWrite = result === 'rollback after name write';
            let holdSwitch = false;
            const startup = startDesktopAvatarBootstrap(h, null, async url => {
                if (String(url).startsWith('/api/config/page_config')) {
                    // Pause the automatic pageConfigReady -> initLive2DModel boot
                    // right before the settlement guard, after startPageConfigLoad
                    // has already passed its own startup barriers.
                    w.__nekoSevenDayTutorialStateReady = barrier.promise;
                    return { ok: true, json: async () => profile('A', 82, pathA) };
                }
                if (url === '/api/characters' && holdSwitch) {
                    if (pauseAfterNameWrite) {
                        return { ok: true, json: async () => ({ '猫娘': { B: profile('B', 83, pathB) } }) };
                    }
                    switchHoldEntered.resolve();
                    return switchHold.promise;
                }
                if (String(url).startsWith('/api/characters/current_live2d_model')) {
                    if (pauseAfterNameWrite && holdSwitch) {
                        switchHoldEntered.resolve();
                        return switchHold.promise;
                    }
                    return { ok: true, json: async () => ({ success: true, model_info: { path: pathB } }) };
                }
                return { ok: true, json: async () => ({}) };
            }, true);
            w.location = { pathname: '/', search: '', href: 'https://example.test/' };
            w.__NEKO_MULTI_WINDOW__ = false;
            assert.equal(await startup.ready, true);
            assert.equal(w.lanlan_config.lanlan_name, 'A');
            assert.equal(w.cubism4Model, pathA);
            holdSwitch = true;
            const switching = w.handleCatgirlSwitch('B', 'A', { switchRevision: 83 });
            await switchHoldEntered.promise;
            if (pauseAfterNameWrite) {
                assert.equal(w.lanlan_config.lanlan_name, 'B', 'B has provisionally overwritten lanlan_name before model fetch');
            }
            barrier.resolve();
            for (let i = 0; i < 6; i++) await new Promise(setImmediate);
            for (const delay of [1500, 4000, 8000]) {
                await advanceModelBootTimer(h, delay);
            }
            assert.deepEqual(startup.loads, [], 'ordinary boot must not load while B/83 owns the active switch');
            if (result === 'pagehide') {
                const pending = h.listeners.get('neko-character-switch-settled') || [];
                assert.equal(pending.length, 1);
                w.dispatchEvent(Object.assign(new h.context.Event('pagehide'), { persisted: false }));
                await new Promise(setImmediate);
                assert.deepEqual(h.listeners.get('neko-character-switch-settled'), []);
            }
            holdSwitch = false;
            const takeover = result === 'commit';
            switchHold.resolve(takeover
                ? { ok: true, json: async () => ({ '猫娘': { B: profile('B', 83, pathB) } }) }
                : { ok: false, status: 503 });
            assert.equal(await switching, takeover);
            for (let i = 0; i < 8; i++) await new Promise(setImmediate);
            assert.equal(w.lanlan_config.lanlan_name, takeover ? 'B' : 'A');
            const expected = result === 'pagehide' ? null : takeover ? pathB : pathA;
            assert.equal(w.live2dManager?.getCurrentModel()?.url || null, expected);
            assert.deepEqual(startup.loads, expected ? [expected] : [], 'ordinary boot recovers on rollback and yields on takeover');
            assert.equal((h.listeners.get('neko-character-switch-settled') || []).length, 0);
            assert.equal((h.listeners.get('pagehide') || []).length, 0);
        });
}

for (const variant of ['changed asset', 'same asset', 'newer owner']) {
    test('desktop IPC named VRM preview retains queued saved asset across positive commit: ' + variant,
        { timeout: 5000 }, async () => {
            const h = setupReviewWindow('/A'), w = h.window;
            w.__NEKO_MULTI_WINDOW__ = true;
            w.__nekoRequestConfigInjection = () => {};
            const reading = deferred(), page = deferred(), mountEntered = deferred(), mount = deferred();
            const old = '/static/vrm/old.vrm';
            const saved = variant === 'same asset' ? old : '/static/vrm/saved.vrm';
            const b = '/static/vrm/B.vrm';
            h.context.fetch = async url => {
                if (String(url).startsWith('/api/config/page_config')) {
                    assert.equal(new URL(String(url), w.location.href).searchParams.get('lanlan_name'), 'A');
                    reading.resolve();
                    await page.promise;
                    return { ok: true, json: async () => desktopAvatarConfig('A', 'vrm', 0, saved) };
                }
                if (url === '/api/characters') return { ok: true, json: async () => ({ '猫娘': {
                    A: { model_type: 'vrm', vrm: old, _reserved: { character_uid: UID_A } },
                    B: { model_type: 'vrm', vrm: b, _reserved: { character_uid: UID_B } },
                } }) };
                return { ok: true, json: async () => ({}) };
            };
            const paths = reviewFbAttachVrm(h);
            const m = w.vrmManager;
            let waited = false;
            m.initThreeJS = async () => {
                if (w.appState.isSwitchingCatgirl && !waited) {
                    waited = true;
                    mountEntered.resolve();
                    await mount.promise;
                }
            };
            const ready = w.startPageConfigLoad(), boot = w.initVRMModel();
            const positive = w.handleCatgirlSwitch('A', '', { switchRevision: 83 });
            try {
                await mountEntered.promise;
                const originalAttempt = w.appState._currentSwitchAttemptId;
                // Deliver desktop IPC after A/83 starts loading old.vrm.
                w.dispatchEvent(new h.context.CustomEvent('neko:config-injected', {
                    detail: { lanlan_name: 'A', switch_revision: 0, model_type: 'vrm' },
                }));
                await reading.promise;
                assert.equal(w.__nekoPageModelConfigPending?.pinned, true);
                page.resolve();
                for (let i = 0; i < 8 && !w.appState._pendingCatgirlSwitch; i++) await new Promise(setImmediate);
                assert.equal(w.appState._pendingCatgirlSwitch?.newCatgirl, 'A');
                assert.equal(w.appState._pendingCatgirlSwitch?.switchRevision, 0);
                assert.deepEqual(paths, [], 'the A/0 snapshot arrived before A/83 finished mounting');
                if (variant === 'newer owner') {
                    assert.equal(await w.handleCatgirlSwitch('B', 'A', { switchRevision: 84 }), false);
                }
                mount.resolve();
                await positive;
                for (let i = 0; i < 20; i++) {
                    if ([...h.timers.values()].some(t => t.delay === 50)) await advanceModelBootTimer(h, 50);
                    else await new Promise(setImmediate);
                }
                assert.equal(await ready, variant !== 'newer owner');
                await boot;
                if (variant === 'newer owner') {
                    assert.deepEqual([w.lanlan_config.lanlan_name, w.lanlan_config.switch_revision], ['B', 84]);
                    assert.deepEqual(paths, [old, b], 'superseded desktop preview may not load its saved path');
                    assert.equal(m.currentModel.url, b);
                } else {
                    assert.equal(w.appCharacter.committedPageModelAttempt(), originalAttempt);
                    assert.equal(w.getPageSwitchRevision(), 83, 'local revision zero does not lower authority');
                    assert.deepEqual([w.lanlan_config.lanlan_name, w.lanlan_config.switch_revision], ['A', 0]);
                    assert.equal(w.vrmModel, saved);
                    assert.equal(m.currentModel.url, saved);
                    assert.deepEqual(paths, variant === 'same asset' ? [old] : [old, saved]);
                }
            } finally {
                page.resolve();
                mount.resolve();
            }
        });
}

test('desktop IPC named preview retries when rollback leaves a prior other owner mounted',
    { timeout: 5000 }, async () => {
        const h = harness(), w = h.window;
        const bootGate = deferred(), reading = deferred(), page = deferred(), pausedAtNameWrite = deferred(), resumeNameWrite = deferred();
        w.__nekoStorageLocationStartupBarrier = bootGate.promise;
        const saved = '/static/mao_pro/saved.model3.json', b = '/static/mmd/B/model.pmx';
        let pageReads = 0, failA = true, pausedOnce = false;
        const startup = startDesktopAvatarBootstrap(h, undefined, async url => {
            if (String(url).startsWith('/api/config/page_config')) {
                pageReads += 1;
                if (pageReads === 1) {
                    reading.resolve();
                    await page.promise;
                }
                return { ok: true, json: async () => desktopAvatarConfig('A', 'live2d', 0, saved) };
            }
            if (url === '/api/characters') {
                return { ok: true, json: async () => ({ '猫娘': {
                    A: { model_type: 'live2d', _reserved: { character_uid: UID_A } },
                    B: { model_type: 'live3d', live3d_sub_type: 'mmd', mmd: b, _reserved: { character_uid: UID_B } },
                } }) };
            }
            if (String(url).startsWith('/api/characters/current_live2d_model')) {
                return { ok: true, json: async () => ({ success: true, model_info: { path: saved } }) };
            }
            return { ok: true, json: async () => ({}) };
        }, true);
        const origLoadLive2D = w.live2dManager.loadModel.bind(w.live2dManager);
        w.live2dManager.loadModel = async (...args) => {
            if (failA) throw new Error('simulated A Live2D load failure');
            return origLoadLive2D(...args);
        };
        w.location = { pathname: '/A', search: '', href: 'https://example.test/A' };
        w.__NEKO_MULTI_WINDOW__ = true;
        w.__nekoRequestConfigInjection = () => {};
        Object.assign(w.lanlan_config, { lanlan_name: '', model_type: '', live3d_sub_type: '' });
        bootGate.resolve();
        const origSetTimeout = h.context.setTimeout;
        h.context.setTimeout = (fn, delay, ...args) => {
            if (delay === 100 && failA && !pausedOnce && w.lanlan_config?.lanlan_name === 'A') {
                pausedOnce = true;
                pausedAtNameWrite.resolve();
                resumeNameWrite.promise.then(() => fn(...args));
                return 0;
            }
            return origSetTimeout(fn, delay, ...args);
        };
        // First commit an earlier MMD owner (B/82); MMD->Live2D defers B's disposal until commit.
        assert.equal(await w.handleCatgirlSwitch('B', '', { switchRevision: 82 }), true);
        assert.equal(w.mmdManager.currentModel?.url, b);
        w.appState.socket = { readyState: 1, close() {} };
        const failingA = w.handleCatgirlSwitch('A', 'B', { switchRevision: 83 });
        try {
            // Pause right at handleCatgirlSwitch's 100ms delay: A/83 has already
            // provisionally written lanlan_name='A' while prior MMD owner B remains mounted.
            await pausedAtNameWrite.promise;
            assert.equal(w.lanlan_config.lanlan_name, 'A');
            assert.equal(w.mmdManager.currentModel?.url, b);
            // Deliver desktop IPC while A/83 is in-flight; A/0 queues behind A/83
            // and enters loadPageConfig's originalPinnedModelAttempt branch.
            w.dispatchEvent(new h.context.CustomEvent('neko:config-injected', {
                detail: { lanlan_name: 'A', switch_revision: 0, model_type: 'live2d' },
            }));
            await reading.promise;
            page.resolve();
            for (let i = 0; i < 8 && !w.appState._pendingCatgirlSwitch; i++) await new Promise(setImmediate);
            assert.equal(w.appState._pendingCatgirlSwitch?.newCatgirl, 'A');
            assert.equal(w.appState._pendingCatgirlSwitch?.switchRevision, 0);
            // Release the 100ms delay so both A/83 and the queued A/0 replay fail before commit.
            resumeNameWrite.resolve();
            assert.equal(await failingA, false);
            for (let i = 0; i < 15; i++) {
                if ([...h.timers.values()].some(t => t.delay === 50)) await advanceModelBootTimer(h, 50);
                else await new Promise(setImmediate);
            }
            assert.equal(w.mmdManager.currentModel?.url, b, 'rollback left prior owner B mounted');
            assert.ok(w.__nekoPageModelConfigPending, 'prior mounted owner B must not retire pinned retry');
            // Allow the backoff retry to succeed.
            failA = false;
            await advanceModelBootTimer(h, 600);
            for (let i = 0; i < 15; i++) {
                if ([...h.timers.values()].some(t => t.delay === 50)) await advanceModelBootTimer(h, 50);
                else await new Promise(setImmediate);
            }
            assert.equal(await startup.ready, true);
            assert.equal(w.lanlan_config.lanlan_name, 'A');
            assert.equal(w.live2dManager.currentModel?.url, saved);
            assert.deepEqual(startup.loads, [b, saved]);
        } finally {
            page.resolve();
            resumeNameWrite.resolve();
        }
    });
