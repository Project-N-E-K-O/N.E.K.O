const { flatDomainScript } = require('../helpers/flat-domain-source.cjs');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');

const modulePath = 'static/app/app-chat-avatar.js';
const source = flatDomainScript(modulePath);
const pngtuberSource = readFileSync(path.resolve(__dirname, '../../static/pngtuber-core.js'), 'utf8');
const owner = 'data:image/png;base64,b3duZXI=';
const mirrored = 'data:image/png;base64,Zm9sbG93ZXI=';
const captured = 'data:image/png;base64,Y2FwdHVyZWQ=';
const cacheKey = 'neko_avatar:A';
const pngtuberCacheKey = 'pngtuber:' + JSON.stringify({
    layeredMetadata: '', idleImage: '/idle.png', talkingImage: '/idle.png',
});

function run(pathname, order, {
    cold = false, pngtuber = false, autoload = true, transport = null, modelPathB = '/A.vrm',
    ipcBootstrap = false, namedPageConfig = null,
} = {}) {
    const writes = [];
    const network = [];
    const seen = [];
    const scopes = [];
    const namedReads = [];
    const listeners = new Map();
    const timers = new Map();
    let nextTimer = 0;
    let requests = 0;
    let releaseCapture;
    const stored = new Map();
    const modelType = pngtuber ? 'pngtuber' : 'vrm';
    function putOwner(name = 'A', dataUrl = owner, key = pngtuber ? pngtuberCacheKey : 'vrm:/A.vrm') {
        stored.set('neko_avatar:' + name, JSON.stringify({
            dataUrl, modelType, capturedAt: 1, cacheKey: key,
        }));
    }
    if (!cold) putOwner();
    const stub = () => ({
        hidden: false, style: {}, classList: {add() {}, remove() {}},
        removeAttribute(name) { delete this[name]; },
    });
    const image = stub();
    const status = {textContent: ''};
    const note = {textContent: ''};
    const refresh = new EventTarget();
    const nodes = {
        'chat-avatar-preview-note': note,
        chatAvatarPreviewRefreshButton: refresh,
        chatAvatarPreviewCloseButton: new EventTarget(),
        'chat-avatar-preview-popup': Object.assign(new EventTarget(), stub()),
        'chat-avatar-preview-image': image,
        'chat-avatar-preview-image-shell': stub(),
        'chat-avatar-preview-placeholder': stub(),
        'chat-avatar-preview-status': status,
    };
    const window = {
        innerWidth: 960, innerHeight: 640,
        location: {pathname},
        appState: {dom: {}},
        lanlan_config: ipcBootstrap ? {lanlan_name: 'A', model_type: modelType}
            : {lanlan_name: 'A', model_type: modelType, switch_revision: 83},
        vrmModel: ipcBootstrap ? undefined : '/A.vrm',
        pngtuberManager: pngtuber && !ipcBootstrap ? {config: {idle_image: '/idle.png', talking_image: '/idle.png'}} : null,
        requestAnimationFrame(handler) { handler(); },
        setTimeout(fn, delay) { timers.set(++nextTimer, {fn, delay}); return nextTimer; },
        addEventListener(type, handler) {
            if (!listeners.has(type)) listeners.set(type, []);
            listeners.get(type).push(handler);
        },
        removeEventListener(type, handler) {
            listeners.set(type, (listeners.get(type) ?? []).filter(fn => fn !== handler));
        },
        dispatchEvent(event) {
            if (event.type === 'chat-avatar-preview-updated') seen.push(event.detail);
            if (event.type === 'neko:avatar-scope-committed') scopes.push(event.detail);
            for (const handler of listeners.get(event.type) ?? []) handler(event);
        },
    };
    if (transport === 'ipc') {
        window.__NEKO_MULTI_WINDOW__ = true;
        window.__nekoRequestAvatarPreview = () => { requests++; };
        releaseCapture = (dataUrl, resultType = modelType) => window.dispatchEvent({
            type: 'neko:avatar-preview-ipc-result', detail: {dataUrl, modelType: resultType},
        });
    } else if (transport === 'local') {
        window.avatarPortrait = {capture() {
            requests++;
            return new Promise(resolve => { releaseCapture = dataUrl => resolve({dataUrl, modelType}); });
        }};
    }
    vm.runInNewContext(source, {
        window,
        document: {getElementById: id => nodes[id] ?? null, addEventListener() {}},
        CustomEvent: class { constructor(type, {detail} = {}) { Object.assign(this, {type, detail}); } },
        setTimeout(fn, delay) { timers.set(++nextTimer, {fn, delay}); return nextTimer; },
        clearTimeout(id) { timers.delete(id); },
        localStorage: {
            getItem: key => stored.get(key) ?? null,
            removeItem: key => stored.delete(key),
            setItem(key, value) { writes.push(key); stored.set(key, value); },
        },
        fetch: async (url, options) => {
            const namedPagePrefix = '/api/config/page_config?lanlan_name=';
            if (url.startsWith(namedPagePrefix)) {
                const name = decodeURIComponent(url.slice(namedPagePrefix.length));
                namedReads.push({name, cache: options?.cache});
                if (namedPageConfig) return {ok: true, json: async () => namedPageConfig(name)};
            }
            if (url === '/api/config/page_config?lanlan_name=B') {
                return {ok: true, json: async () => ({
                    success: true, lanlan_name: 'B', model_type: 'vrm', model_path: modelPathB,
                })};
            }
            if (options?.method === 'POST') network.push({url, body: JSON.parse(options.body)});
            return {ok: true, json: async () => ({'猫娘': {A: {}, B: {}}})};
        },
    }, {filename: modulePath});
    // Both old and staged ingress call this same preview consumer. Ordering
    // and the old private pending slot are tested separately by the loader.
    if (order === 'during bootstrap') window.appChatAvatar.setExternalAvatar(mirrored, modelType);
    window.appChatAvatar.init();
    if (order === 'after init') window.appChatAvatar.setExternalAvatar(mirrored, modelType);
    if (autoload) window.dispatchEvent({type: 'vrm-model-loaded'});
    return {
        image, status, note, refresh, writes, stored, network, seen, scopes, window, putOwner, timers, namedReads,
        requestCount: () => requests,
        complete: (...args) => { assert.ok(releaseCapture); releaseCapture(...args); },
        fireCapture() {
            const entry = [...timers].find(([, timer]) => timer.delay === 180);
            assert.ok(entry, 'cold init must queue the real automatic preview timer');
            const [id, timer] = entry;
            timers.delete(id);
            timer.fn();
            assert.equal(requests, 1, 'the real capture receiver must run exactly once');
        },
    };
}

for (const pathname of ['/chat', '/chat_full']) {
    for (const order of ['during bootstrap', 'after init']) {
        test(pathname + ': show the mirrored portrait without replacing the durable owner cache (' + order + ')', () => {
            const {image, writes, stored, network, seen, window} = run(pathname, order);
            assert.equal(image.src, mirrored);
            assert.equal(image.hidden, false);
            assert.equal(window.appChatAvatar.getExternalAvatar()?.dataUrl, mirrored);
            assert.equal(seen.filter(x => x.source === 'ipc').length, 1);
            assert.deepEqual(writes, []);
            assert.equal(JSON.parse(stored.get(cacheKey)).dataUrl, owner);
            assert.deepEqual(network, []);
        });
    }
    for (const entry of ['cold init', 'model loaded', 'manual refresh']) {
        test(pathname + ': ' + entry + ' cannot persist a capture even without a pushed IPC portrait', async () => {
            const h = run(pathname, 'no IPC', {cold: true, autoload: false, transport: 'local'});
            assert.equal(h.image.hidden, true);
            assert.equal(h.window.appChatAvatar.getExternalAvatar(), null);
            let manual;
            if (entry === 'manual refresh') {
                manual = h.window.appChatAvatar.showPopup(null, {forceRefresh: true, showCard: false});
                assert.equal(h.requestCount(), 1);
            } else {
                if (entry === 'model loaded') h.window.dispatchEvent({type: 'vrm-model-loaded'});
                h.fireCapture();
            }
            h.complete(captured);
            await manual;
            await tick();
            assert.equal(h.image.src, captured);
            assert.deepEqual(h.writes, []);
            assert.equal(h.stored.get(cacheKey), undefined);
            assert.deepEqual(h.network, []);
        });
    }
}

test('canonical Pet window still publishes, and follower can still display the persisted fallback', () => {
    const pet = run('/', 'after init');
    assert.ok(pet.writes.includes(cacheKey));
    assert.equal(JSON.parse(pet.stored.get(cacheKey)).dataUrl, mirrored);
    assert.ok(pet.network.some(x => x.url === '/api/card-drop/active-character' && x.body.dataUrl === mirrored));
    const fallback = run('/chat', 'no IPC');
    assert.equal(fallback.image.src, owner);
    assert.deepEqual(fallback.writes, []);
    assert.deepEqual(fallback.network, []);
});

const tick = () => new Promise(setImmediate);

// Use the actual refresh button and the channel's requestId contract. A normal
// capture and the manual source request are different operations on desktop.
for (const pathname of ['/chat', '/chat_full']) {
    for (const [scenario, reply, expected] of [
        ['oversized source', {error: true, reason: 'source-payload-too-large'}, 'chat.avatarPreviewCropSourceTooLarge'],
        ['missing source', {dataUrl: captured}, 'chat.avatarPreviewCropSourceUnavailable'],
        ['other capture error', {error: true, reason: 'capture-failed'}, 'chat.avatarPreviewCropSourceUnavailable'],
    ]) {
        test(pathname + ': manual crop preserves the current preview on ' + scenario, async () => {
            const h = run(pathname, 'after init', {autoload: false, transport: 'ipc'});
            const w = h.window, avatar = w.appChatAvatar;
            const notices = [];
            w.showStatusToast = message => notices.push(message);
            w.safeT = key => key;

            // Seed a window-local preview newer than the mirrored portrait.
            const ordinary = avatar.showPopup(null, {forceRefresh: true});
            assert.equal(h.requestCount(), 1);
            const localPreview = 'data:image/png;base64,bG9jYWw=';
            h.complete(localPreview);
            await ordinary;
            const previous = avatar.getCachedPreview();
            const seen = h.seen.length;
            assert.equal(previous.dataUrl, localPreview);

            const channel = new EventTarget();
            const requests = [];
            channel.postMessage = message => requests.push(message);
            w.appInterpage = {nekoBroadcastChannel: channel};
            const deliver = requestId => channel.dispatchEvent(new MessageEvent('message', {
                data: {action: 'avatar_capture_result', requestId, ...reply},
            }));
            h.refresh.dispatchEvent(new Event('click'));
            assert.equal(requests.length, 1);
            assert.equal(requests[0].action, 'request_avatar_capture');
            assert.equal(requests[0].includeSourceDataUrl, true);
            // Preload first pushes the uncorrelated startup portrait, then
            // announces the same IPC reply to any waiting thumbnail request.
            avatar.setExternalAvatar(captured, 'vrm');
            h.complete(captured);
            assert.equal(avatar.getCurrentAvatarDataUrl(), localPreview);
            assert.equal(h.refresh.disabled, true);
            deliver('unrelated');
            await tick();
            assert.equal(h.refresh.disabled, true);
            assert.deepEqual(notices, []);
            deliver(requests[0].requestId);
            await tick();
            assert.equal(h.requestCount(), 1, 'failed source request must not issue a thumbnail IPC');
            assert.equal(h.refresh.disabled, false);
            const rejectedStatus = h.status.textContent;
            for (const thumbnail of [captured, mirrored]) {
                avatar.setExternalAvatar(thumbnail, 'vrm');
                h.complete(thumbnail);
                await tick();
                assert.equal(h.status.textContent, rejectedStatus);
                assert.equal(h.note.textContent, expected);
            }
            assert.ok(notices.some(message => message.includes(expected)));
            assert.equal(h.image.src, localPreview);
            assert.equal(avatar.getCurrentAvatarDataUrl(), localPreview);
            assert.deepEqual(avatar.getCachedPreview(), previous);
            assert.equal(h.seen.length, seen);
            assert.deepEqual(h.writes, []);
            assert.deepEqual(h.network, []);
        });
    }

    test(pathname + ': manual feedback belongs only to this popup, character and request', async () => {
        const h = run(pathname, 'after init', {autoload: false, transport: 'ipc'});
        const peer = run(pathname === '/chat' ? '/chat_full' : '/chat', 'no IPC', {autoload: false, transport: 'ipc'});
        const avatar = h.window.appChatAvatar;
        h.window.safeT = key => key;
        const channel = new EventTarget();
        const requests = [];
        channel.postMessage = message => requests.push(message);
        h.window.appInterpage = {nekoBroadcastChannel: channel};
        const reject = (requestId, reason) => channel.dispatchEvent(new MessageEvent('message', {
            data: {action: 'avatar_capture_result', requestId, error: true, reason},
        }));

        for (const reason of ['source-payload-too-large', 'capture-failed']) {
            h.refresh.dispatchEvent(new Event('click'));
            const current = requests.at(-1);
            assert.equal(current.includeSourceDataUrl, true);
            if (requests.length > 1) {
                assert.notEqual(current.requestId, requests[0].requestId);
                reject(requests[0].requestId, 'source-payload-too-large');
                await tick();
                assert.equal(h.refresh.disabled, true);
            }
            reject(current.requestId, reason);
            await tick();
            avatar.setExternalAvatar(captured, 'vrm');
            h.complete(captured);
            assert.equal(h.note.textContent, reason === 'source-payload-too-large'
                ? 'chat.avatarPreviewCropSourceTooLarge' : 'chat.avatarPreviewCropSourceUnavailable');
            assert.equal(avatar.getCachedPreview().dataUrl, mirrored);
            assert.equal(avatar.getExternalAvatar().dataUrl, mirrored);
        }
        assert.equal(requests.length, 2);
        assert.equal(h.requestCount(), 0);
        peer.window.appChatAvatar.setExternalAvatar(captured, 'vrm');
        assert.equal(peer.window.appChatAvatar.getCurrentAvatarDataUrl(), captured);

        await avatar.onCharacterScopeCommitted('A', 83);
        const scope = h.scopes.at(-1);
        avatar.setScopedExternalAvatar(owner, 'vrm', {...scope, revision: 82});
        assert.equal(avatar.getCurrentAvatarDataUrl(), mirrored);
        avatar.setScopedExternalAvatar(owner, 'vrm', scope);
        assert.equal(avatar.getCurrentAvatarDataUrl(), owner);
        assert.equal(h.note.textContent, 'chat.avatarPreviewCropSourceUnavailable');

        avatar.hidePopup();
        avatar.setExternalAvatar(captured, 'vrm');
        assert.equal(avatar.getCurrentAvatarDataUrl(), captured);
        await avatar.showPopup();
        assert.equal(h.image.src, captured);
        assert.equal(h.note.textContent, 'chat.avatarPreviewCachedHint');

        h.refresh.dispatchEvent(new Event('click'));
        reject(requests.at(-1).requestId, 'source-payload-too-large');
        await tick();
        h.window.lanlan_config = {lanlan_name: 'B', model_type: 'vrm', switch_revision: 84};
        avatar.setExternalAvatar(owner, 'vrm');
        assert.equal(h.image.src, owner);
        assert.equal(avatar.getCachedPreview().dataUrl, owner);
        assert.equal(h.note.textContent, 'chat.avatarPreviewReadyHint');
        assert.deepEqual(h.writes, []);
    });

    for (const hasStartupReply of [true, false]) {
        test(pathname + ': cold startup ' + (hasStartupReply ? 'fills a missing preview without erasing the crop error'
            : 'resumes after the manual popup closes'), async () => {
            const h = run(pathname, 'no IPC', {autoload: false, transport: 'ipc', cold: true});
            h.window.safeT = key => key;
            const channel = new EventTarget();
            channel.postMessage = ({requestId}) => channel.dispatchEvent(new MessageEvent('message', {
                data: {action: 'avatar_capture_result', requestId, error: true, reason: 'source-payload-too-large'},
            }));
            h.window.appInterpage = {nekoBroadcastChannel: channel};
            h.refresh.dispatchEvent(new Event('click'));
            await tick();
            const rejectedStatus = h.status.textContent;
            const entry = [...h.timers].find(([, timer]) => timer.delay === 180);
            assert.ok(entry);
            h.timers.delete(entry[0]);
            entry[1].fn();
            assert.equal(h.requestCount(), 0);
            const avatar = h.window.appChatAvatar;
            let retry;
            if (hasStartupReply) {
                avatar.setExternalAvatar(captured, 'vrm');
                h.complete(captured);
                await tick();
                assert.equal(avatar.getCachedPreview().dataUrl, captured);
                assert.equal(h.image.src, captured);
                assert.equal(h.note.textContent, 'chat.avatarPreviewCropSourceTooLarge');
                assert.equal(h.status.textContent, rejectedStatus);
                assert.equal(h.refresh.disabled, false);
                retry = avatar.showPopup(null, {forceRefresh: true});
            } else {
                avatar.hidePopup();
                h.fireCapture();
            }
            assert.equal(h.requestCount(), 1);
            avatar.setExternalAvatar(owner, 'vrm');
            h.complete(owner);
            await retry;
            await tick();
            assert.equal(avatar.getCachedPreview().dataUrl, owner);
            assert.equal(h.note.textContent, 'chat.avatarPreviewReadyHint');
            assert.equal(h.refresh.disabled, false);
            assert.deepEqual(h.writes, []);
        });
    }

    test(pathname + ': a failed manual crop send immediately frees the listener and refresh button', async () => {
        for (const failure of ['refused', 'thrown']) {
            const h = run(pathname, 'after init', {autoload: false, transport: 'ipc'});
            const channel = new EventTarget();
            let requestId;
            channel.postMessage = message => {
                requestId = message.requestId;
                if (failure === 'thrown') throw Error('closed');
                return {ok: false, reason: 'bus-destroyed'};
            };
            h.window.appInterpage = {nekoBroadcastChannel: channel};
            h.refresh.dispatchEvent(new Event('click'));
            await tick();
            assert.ok(requestId);
            assert.equal(h.refresh.disabled, false);
            assert.equal(h.requestCount(), 0);
            assert.equal(require('node:events').getEventListeners(channel, 'message').length, 0);
            assert.equal([...h.timers.values()].some(timer => timer.delay === 15000), false);
            channel.dispatchEvent(new MessageEvent('message', {
                data: {action: 'avatar_capture_result', requestId, dataUrl: captured},
            }));
            await tick();
            assert.equal(h.image.src, mirrored);
        }
    });

    test(pathname + ': oversized crop never replaces a saved custom avatar or its underlying model preview', async () => {
        const h = run(pathname, 'after init', {autoload: false, transport: 'ipc'});
        const w = h.window, avatar = w.appChatAvatar;
        const custom = 'data:image/png;base64,Y3VzdG9t';
        w.appChatAvatarState = {getDataUrl: () => custom, refresh: async () => {}};
        const notices = [];
        w.showStatusToast = message => notices.push(message);
        const channel = new EventTarget();
        channel.postMessage = ({requestId}) => channel.dispatchEvent(new MessageEvent('message', {
            data: {action: 'avatar_capture_result', requestId, error: true, reason: 'source-payload-too-large'},
        }));
        w.appInterpage = {nekoBroadcastChannel: channel};
        avatar.refreshDisplayedAvatar();
        const previous = avatar.getCachedPreview();
        h.refresh.dispatchEvent(new Event('click'));
        await tick();
        assert.equal(h.requestCount(), 0);
        assert.equal(avatar.getCurrentAvatarDataUrl(), custom);
        assert.equal(h.image.src, custom);
        assert.deepEqual(avatar.getCachedPreview(), previous);
        assert.equal(h.note.hidden, true);
        assert.match(notices[0], /原图过大/);
        assert.deepEqual(h.writes, []);
        assert.deepEqual(h.network, []);
    });

    test(pathname + ': old IPC-only shell labels a thumbnail when manual cropping is unavailable', async () => {
        const h = run(pathname, 'after init', {autoload: false, transport: 'ipc'});
        h.window.safeT = key => key;
        h.refresh.dispatchEvent(new Event('click'));
        await tick();
        assert.equal(h.requestCount(), 1);
        h.complete(captured);
        await tick();
        assert.equal(h.image.src, captured);
        assert.equal(h.note.textContent, 'chat.avatarPreviewCropSourceUnavailable');
        assert.equal(h.refresh.disabled, false);

        // With no source channel, both in-flight replies are plain thumbnails.
        // Keep displaying them, without claiming a crop was possible.
        h.window.appChatAvatar.setExternalAvatar(owner, 'vrm');
        h.complete(owner);
        await tick();
        assert.equal(h.image.src, owner);
        assert.equal(h.note.textContent, 'chat.avatarPreviewCropSourceUnavailable');
        h.window.appChatAvatar.hidePopup();
        h.window.appChatAvatar.setExternalAvatar(mirrored, 'vrm');
        assert.equal(h.image.src, mirrored);
        assert.equal(h.note.textContent, 'chat.avatarPreviewReadyHint');
        assert.deepEqual(h.writes, []);
    });
}
for (const pathname of ['/chat', '/chat_full']) {
    for (const phase of ['queued', 'in-flight']) {
        test(pathname + ': ' + phase + ' cold capture may display but must not store its result', async () => {
            const h = run(pathname, 'no IPC', {cold: true, autoload: false, transport: 'ipc'});
            assert.equal(h.image.hidden, true, 'start with the default empty preview');
            assert.equal(h.stored.get(cacheKey), undefined);
            assert.equal(h.requestCount(), 0);
            if (phase === 'in-flight') h.fireCapture();
            h.window.appChatAvatar.setExternalAvatar(mirrored, 'vrm');
            assert.equal(h.image.src, mirrored);
            h.putOwner(); // The independent Pet owner populates the shared storage.
            if (phase === 'queued') h.fireCapture();
            h.complete(captured);
            await tick();
            assert.equal(h.image.src, captured, 'receive and display the ordinary capture result');
            assert.equal(h.window.appChatAvatar.getCurrentAvatarDataUrl(), captured);
            assert.deepEqual(h.writes, []);
            assert.equal(JSON.parse(h.stored.get(cacheKey)).dataUrl, owner);
            assert.deepEqual(h.network, []);
        });
    }
}

test('a canonical cold local capture still displays and owns durable storage', async () => {
    const h = run('/', 'no IPC', {cold: true, transport: 'local', autoload: false});
    h.fireCapture();
    h.complete(captured);
    await tick();
    assert.equal(h.image.src, captured);
    assert.deepEqual(h.writes, [cacheKey]);
    assert.equal(JSON.parse(h.stored.get(cacheKey)).dataUrl, captured);
    assert.ok(h.network.some(x => x.url === '/api/card-drop/active-character' && x.body.dataUrl === captured));
});

for (const pathname of ['/chat', '/chat_full']) {
    test(pathname + ': the current IPC portrait wins over an older stored portrait after same-model reload', () => {
        const h = run(pathname, 'after init', {pngtuber: true, autoload: false});
        const old = JSON.parse(h.stored.get(cacheKey));
        h.stored.set(cacheKey, JSON.stringify({...old, modelType: 'vrm'}));
        h.window.dispatchEvent({type: 'pngtuber-model-loading', detail: {loadToken: 1}});
        assert.equal(h.window.appChatAvatar.getCachedPreview(), null);
        h.window.appChatAvatar.refreshDisplayedAvatar();
        assert.deepEqual([h.image.src, h.window.appChatAvatar.getCurrentAvatarModelType()], [mirrored, 'pngtuber']);
        assert.equal(JSON.parse(h.stored.get(cacheKey)).dataUrl, owner);
    });
}

for (const change of ['different role', 'new revision', 'different model path']) {
    test('a prior IPC portrait does not override a current stored fallback after a ' + change, () => {
        const h = run('/chat', 'after init', {pngtuber: true, autoload: false});
        const w = h.window;
        if (change === 'different role') {
            w.lanlan_config.lanlan_name = 'B';
            h.putOwner('B');
        } else if (change === 'new revision') {
            w.lanlan_config.switch_revision++;
        } else {
            w.pngtuberManager.config.idle_image = '/new-idle.png';
            w.pngtuberManager.config.talking_image = '/new-idle.png';
            h.putOwner('A', owner, pngtuberCacheKey.replaceAll('/idle.png','/new-idle.png'));
        }
        assert.equal(w.appChatAvatar.getCurrentAvatarDataUrl(), owner, 'stale memory is already ineligible');
        w.dispatchEvent({type: 'pngtuber-model-loading', detail: {loadToken: 1}});
        const activeKey = 'neko_avatar:' + w.lanlan_config.lanlan_name;
        const old = JSON.parse(h.stored.get(activeKey));
        h.stored.set(activeKey, JSON.stringify({...old, modelType: 'live2d'}));
        assert.deepEqual([w.appChatAvatar.getCurrentAvatarDataUrl(), w.appChatAvatar.getCurrentAvatarModelType()],
            [owner, 'live2d']);
        h.stored.clear();
        assert.equal(w.appChatAvatar.getCurrentAvatarDataUrl(), '', 'do not display a known foreign IPC portrait');
        w.appChatAvatar.setExternalAvatar(captured, 'pngtuber');
        assert.equal(w.appChatAvatar.getCurrentAvatarDataUrl(), captured, 'a new matching IPC receipt works normally');
    });
}

test('an unbound early IPC portrait does not outrank a valid current stored fallback', () => {
    const h = run('/chat', 'no IPC', {pngtuber: true, autoload: false});
    const w = h.window;
    w.lanlan_config.lanlan_name = '';
    w.appChatAvatar.setExternalAvatar(mirrored, 'pngtuber');
    w.lanlan_config.lanlan_name = 'A';
    w.dispatchEvent({type: 'pngtuber-model-loading', detail: {loadToken: 1}});
    assert.equal(w.appChatAvatar.getModelAvatarDataUrl(), owner);
    h.stored.clear();
    assert.equal(w.appChatAvatar.getModelAvatarDataUrl(), mirrored, 'preserve legacy last-resort fallback');
});

for (const pathname of ['/chat', '/chat_full']) {
    for (const outcome of ['failed', 'success', 'different role', 'new revision', 'different model path', 'unverified', 'new IPC receipt']) {
        test(pathname + ': popup capture after same-model restart: ' + outcome, async () => {
            const h = run(pathname, 'after init', {pngtuber: true, autoload: false, transport: 'ipc'});
            const w = h.window;
            if (outcome === 'unverified') {
                w.lanlan_config.lanlan_name = '';
                w.appChatAvatar.setExternalAvatar(mirrored, 'pngtuber');
                w.lanlan_config.lanlan_name = 'A';
            }
            w.dispatchEvent({type: 'pngtuber-model-loading', detail: {loadToken: 1}});
            w.dispatchEvent({type: 'pngtuber-model-loaded', detail: {loadToken: 1}});
            assert.equal(w.appChatAvatar.getCachedPreview(), null);
            if (outcome !== 'unverified') assert.equal(w.appChatAvatar.getModelAvatarDataUrl(), mirrored);
            const pending = w.appChatAvatar.showPopup();
            assert.equal(h.requestCount(), 1);
            if (outcome === 'different role' || outcome === 'new IPC receipt') w.lanlan_config.lanlan_name = 'B';
            if (outcome === 'new revision' || outcome === 'new IPC receipt') w.lanlan_config.switch_revision++;
            if (outcome === 'different model path') w.pngtuberManager.config.idle_image = '/new-idle.png';
            if (outcome === 'new IPC receipt') w.appChatAvatar.setExternalAvatar(captured, 'live2d');
            h.complete(outcome === 'success' ? captured : '', 'mmd');
            await pending;
            const [result, type, status] = ({
                failed: [mirrored, 'pngtuber', '生成头像失败 · PNGTuber'],
                success: [captured, 'mmd', '头像已更新 · MMD'],
                'new IPC receipt': [captured, 'live2d', '生成头像失败 · Live2D'],
            })[outcome] || [undefined, undefined, '生成头像失败'];
            assert.equal(h.image.src, result);
            assert.equal(h.image.hidden, !result);
            assert.equal(h.status.textContent, status);
            if (type) assert.equal(w.appChatAvatar.getCurrentAvatarModelType(), type);
            assert.deepEqual(h.writes, []);
            assert.equal(JSON.parse(h.stored.get(cacheKey)).dataUrl, owner);
            assert.deepEqual(h.network, []);
        });
    }
}

for (const pathname of ['/chat', '/chat_full']) {
    for (const outcome of ['same scope', 'different role', 'new revision', 'new model path', 'unverified', 'new receipt', 'success again']) {
        test(pathname + ': an earlier successful capture does not shadow a verified retry fallback: ' + outcome, async () => {
            const h = run(pathname, 'after init', {pngtuber: true, autoload: false, transport: 'ipc'});
            const w = h.window, avatar = w.appChatAvatar;
            if (outcome === 'unverified') {
                w.lanlan_config.lanlan_name = '';
                avatar.setExternalAvatar(mirrored, 'pngtuber');
                w.lanlan_config.lanlan_name = 'A';
            }
            const refresh = async () => {
                const result = avatar.showPopup(null, {forceRefresh: true, manualCrop: true});
                await tick(); // Crop-source broadcast falls back to the IPC thumbnail.
                return {result};
            };
            assert.equal(h.image.src, mirrored);
            const first = await refresh();
            assert.equal(h.requestCount(), 1);
            h.complete(captured, 'mmd');
            await first.result;
            assert.deepEqual([h.image.src, avatar.getCurrentAvatarModelType()], [captured, 'mmd']);
            const retry = await refresh();
            assert.equal(h.requestCount(), 2);
            if (outcome === 'different role' || outcome === 'new receipt') w.lanlan_config.lanlan_name = 'B';
            if (outcome === 'new revision' || outcome === 'new receipt') w.lanlan_config.switch_revision++;
            if (outcome === 'new model path') w.pngtuberManager.config.idle_image = '/replaced.png';
            if (outcome === 'new receipt') avatar.setExternalAvatar(owner, 'live2d');
            h.complete('');
            await retry.result;
            const receipt = outcome === 'new receipt' ? [owner, 'Live2D']
                : (outcome === 'same scope' || outcome === 'success again' ? [mirrored, 'PNGTuber'] : null);
            assert.equal(h.image.src, receipt?.[0]);
            assert.equal(h.image.hidden, !receipt);
            assert.equal(h.status.textContent, receipt ? '生成头像失败 · ' + receipt[1] : '生成头像失败');
            if (outcome === 'same scope') {
                assert.deepEqual([avatar.getModelAvatarDataUrl(), avatar.getCurrentAvatarModelType()], [captured, 'mmd']);
            }
            if (outcome === 'success again') {
                const later = await refresh();
                assert.equal(h.requestCount(), 3);
                h.complete(owner, 'vrm');
                await later.result;
                assert.deepEqual([h.image.src, avatar.getCurrentAvatarModelType(), h.status.textContent],
                    [owner, 'vrm', '头像已更新 · VRM']);
            }
            assert.deepEqual(h.writes, []);
            assert.equal(JSON.parse(h.stored.get(cacheKey)).dataUrl, owner);
            assert.deepEqual(h.network, []);
        });
    }
}

for (const pathname of ['/chat', '/chat_full']) {
    for (const phase of ['completed', 'late']) {
        test(pathname + ': a ' + phase + ' IPC capture for A cannot be reused after B commits the same model', async () => {
            const h = run(pathname, 'no IPC', {cold: true, autoload: false, transport: 'ipc'});
            const w = h.window, avatar = w.appChatAvatar;
            h.fireCapture();
            if (phase === 'completed') {
                h.complete(captured);
                await tick();
                assert.equal(avatar.getModelAvatarDataUrl(), captured, 'current capture remains supported');
            }

            Object.assign(w.lanlan_config, {lanlan_name: 'B', switch_revision: 84});
            avatar.onCharacterScopeCommitted('B', 84, true);
            await tick();
            if (phase === 'late') {
                h.complete(captured);
                await tick();
            }

            assert.equal(avatar.getModelAvatarDataUrl(), '', 'an A capture is not a B portrait even when the model key is unchanged');
            assert.equal(avatar.hasCurrentModelAvatar(), false);
            const pending = avatar.showPopup(null, {forceRefresh: true, showCard: false});
            h.complete(mirrored);
            await pending;
            assert.equal(avatar.getModelAvatarDataUrl(), mirrored, 'a capture started within B still works');
            assert.equal(avatar.hasCurrentModelAvatar(), true);
            assert.deepEqual(h.writes, []);
            assert.deepEqual(h.network, []);
        });
    }
}

test('follower captures verify name and receipt independently of the rendered model key', async () => {
    for (const target of [
        {name: 'B', receipt: 0, pageRevision: 83},
        {name: 'A', receipt: 84, pageRevision: 84},
    ]) {
        const h = run('/chat', 'no IPC', {cold: true, autoload: false, transport: 'ipc'});
        const avatar = h.window.appChatAvatar;
        h.fireCapture();
        h.complete(captured);
        await tick();
        assert.equal(avatar.getModelAvatarDataUrl(), captured);
        Object.assign(h.window.lanlan_config, {lanlan_name: target.name, switch_revision: target.pageRevision});
        avatar.onCharacterScopeCommitted(target.name, target.receipt, target.name !== 'A');
        await tick();
        assert.equal(avatar.getModelAvatarDataUrl(), '');
        assert.equal(avatar.hasCurrentModelAvatar(), false);
    }
});

for (const pathname of ['/chat', '/chat_full']) {
    for (const manualCrop of [false, true]) {
        test(pathname + ': IPC bootstrap verifies the current model before ' + (manualCrop ? 'manual refresh' : 'preview capture'), async () => {
            const h = run(pathname, 'no IPC', {ipcBootstrap: true, cold: true, autoload: false, transport: 'ipc',
                namedPageConfig: name => ({success: true, lanlan_name: name, model_type: 'vrm', model_path: '/current.vrm'}),
            });
            const avatar = h.window.appChatAvatar;
            const pending = avatar.showPopup(null, {forceRefresh: true, showCard: false, manualCrop});
            await tick();
            assert.equal(h.requestCount(), 1);
            h.complete(captured); // Manual capture can fall back to the IPC thumbnail if no source is supplied.
            await pending;
            assert.equal(avatar.getModelAvatarDataUrl(), captured);
            assert.equal(avatar.getCachedPreview()?.cacheKey, 'vrm:/current.vrm');
            assert.deepEqual(h.namedReads, [{name: 'A', cache: 'no-store'}]);
            assert.deepEqual(h.scopes, [], 'bootstrap rev 0 is not a committed broadcast scope');
            assert.deepEqual(h.writes, []);
            assert.deepEqual(h.network, []);
        });
    }

    test(pathname + ': cold IPC refresh uses a verified new renderer for the same role', async () => {
        const h = run(pathname, 'during bootstrap', {ipcBootstrap: true, cold: true, autoload: false, transport: 'ipc',
            namedPageConfig: name => ({success: true, lanlan_name: name, model_type: 'live3d',
                live3d_sub_type: 'mmd', model_path: '/current.pmx'}),
        });
        const avatar = h.window.appChatAvatar;
        const pending = avatar.showPopup(null, {forceRefresh: true, manualCrop: true});
        await tick();
        assert.equal(h.requestCount(), 1);
        h.complete(captured, 'mmd'); // IPC returns a thumbnail when a source is unavailable.
        await pending;
        assert.equal(h.window.lanlan_config.model_type, 'live3d');
        assert.equal(h.window.lanlan_config.live3d_sub_type, 'mmd');
        assert.equal(avatar.getModelAvatarDataUrl(), captured);
        assert.equal(avatar.getCachedPreview()?.cacheKey, 'mmd:/current.pmx');
        assert.deepEqual(h.namedReads, [{name: 'A', cache: 'no-store'}]);
        assert.deepEqual(h.scopes, [], 'no stamped character receipt was committed');
        assert.deepEqual(h.writes, []);
        assert.deepEqual(h.network, []);
    });

    test(pathname + ': cold configuration cannot mutate the type after an unstamped switch starts', async () => {
        let resolveConfig;
        const h = run(pathname, 'during bootstrap', {ipcBootstrap: true, cold: true, autoload: false, transport: 'ipc',
            namedPageConfig: () => new Promise(resolve => { resolveConfig = resolve; }),
        });
        const avatar = h.window.appChatAvatar;
        const pending = avatar.showPopup(null, {forceRefresh: true});
        await tick();
        assert.equal(h.namedReads.length, 1);
        h.window.appState._switchAttemptCounter = 1;
        h.window.appState.isSwitchingCatgirl = true;
        resolveConfig({success: true, lanlan_name: 'A', model_type: 'mmd', model_path: '/too-late.pmx'});
        await pending;
        assert.equal(h.window.lanlan_config.model_type, 'vrm');
        assert.equal(h.requestCount(), 0);
        assert.deepEqual(h.scopes, []);
        assert.deepEqual(h.writes, []);
        assert.deepEqual(h.network, []);
    });

    test(pathname + ': cold IPC refresh reconciles a verified renderer change when startup carries switch_revision', async () => {
        const h = run(pathname, 'during bootstrap', {ipcBootstrap: true, cold: true, autoload: false, transport: 'ipc',
            namedPageConfig: name => ({success: true, lanlan_name: name, model_type: 'live3d',
                live3d_sub_type: 'mmd', model_path: '/current.pmx'}),
        });
        const avatar = h.window.appChatAvatar;
        h.window.lanlan_config.switch_revision = 90;
        const pending = avatar.showPopup(null, {forceRefresh: true, manualCrop: true});
        await tick();
        assert.equal(h.requestCount(), 1);
        h.complete(captured, 'mmd');
        await pending;
        assert.equal(h.window.lanlan_config.model_type, 'live3d');
        assert.equal(h.window.lanlan_config.live3d_sub_type, 'mmd');
        assert.equal(avatar.getModelAvatarDataUrl(), captured);
        assert.equal(avatar.getCachedPreview()?.cacheKey, 'mmd:/current.pmx');
        assert.deepEqual(h.namedReads, [{name: 'A', cache: 'no-store'}]);
        assert.deepEqual(h.scopes.map(s => ({...s})), [{name: 'A', revision: 90, modelKey: 'mmd:/current.pmx'}]);
        assert.deepEqual(h.writes, []);
        assert.deepEqual(h.network, []);
    });

    test(pathname + ': stamped cold lookup cannot mutate the type after a switch starts or revision advances', async () => {
        for (const interruption of ['unstamped switch', 'newer revision']) {
            let resolveConfig;
            const h = run(pathname, 'during bootstrap', {ipcBootstrap: true, cold: true, autoload: false, transport: 'ipc',
                namedPageConfig: () => new Promise(resolve => { resolveConfig = resolve; }),
            });
            const avatar = h.window.appChatAvatar;
            h.window.lanlan_config.switch_revision = 90;
            const pending = avatar.showPopup(null, {forceRefresh: true});
            await tick();
            assert.equal(h.namedReads.length, 1);
            if (interruption === 'unstamped switch') {
                h.window.appState._switchAttemptCounter = 1;
                h.window.appState.isSwitchingCatgirl = true;
            } else {
                h.window.lanlan_config.switch_revision = 91;
            }
            resolveConfig({success: true, lanlan_name: 'A', model_type: 'mmd', model_path: '/too-late.pmx'});
            await pending;
            assert.equal(h.window.lanlan_config.model_type, 'vrm', interruption);
            assert.equal(h.requestCount(), 0, interruption);
            assert.deepEqual(h.scopes, [], interruption);
            assert.deepEqual(h.writes, [], interruption);
            assert.deepEqual(h.network, [], interruption);
        }
    });

    test(pathname + ': cold IPC refresh resolves the model after a same-name reselect', async () => {
        const h = run(pathname, 'no IPC', {ipcBootstrap: true, cold: true, autoload: false, transport: 'ipc',
            namedPageConfig: name => ({success: true, lanlan_name: name, model_type: 'vrm', model_path: '/current.vrm'}),
        });
        const avatar = h.window.appChatAvatar;
        h.window.lanlan_config.switch_revision = 90;
        await avatar.onCharacterScopeCommitted('A', 90);
        const pending = avatar.showPopup(null, {forceRefresh: true});
        await tick();
        assert.equal(h.requestCount(), 1);
        h.complete(captured);
        await pending;
        assert.equal(avatar.getModelAvatarDataUrl(), captured);
        assert.equal(avatar.getCachedPreview()?.cacheKey, 'vrm:/current.vrm');
        assert.deepEqual(h.namedReads, [{name: 'A', cache: 'no-store'}]);
        assert.deepEqual(h.writes, []);
        assert.deepEqual(h.network, []);
    });

    test(pathname + ': a late cold lookup cannot start capture after a newer same-name revision', async () => {
        let finishOldRead;
        const h = run(pathname, 'no IPC', {ipcBootstrap: true, cold: true, autoload: false, transport: 'ipc',
            namedPageConfig: name => finishOldRead
                ? {success: true, lanlan_name: name, model_type: 'vrm', model_path: '/new.vrm'}
                : new Promise(resolve => { finishOldRead = resolve; }),
        });
        const avatar = h.window.appChatAvatar;
        h.window.lanlan_config.switch_revision = 90;
        await avatar.onCharacterScopeCommitted('A', 90);
        const pending = avatar.showPopup(null, {forceRefresh: true});
        await tick();
        h.window.lanlan_config.switch_revision = 91;
        await avatar.onCharacterScopeCommitted('A', 91);
        finishOldRead({success: true, lanlan_name: 'A', model_type: 'vrm', model_path: '/old.vrm'});
        await pending;
        assert.equal(h.requestCount(), 0);
        assert.equal(avatar.getModelAvatarDataUrl(), '');
        assert.deepEqual(h.writes, []);
        assert.deepEqual(h.network, []);
    });

    test(pathname + ': a stale named bootstrap response never starts a capture for the wrong role', async () => {
        let resolveBoot;
        const h = run(pathname, 'no IPC', {ipcBootstrap: true, cold: true, autoload: false, transport: 'ipc',
            namedPageConfig: name => name === 'A' ? new Promise(resolve => { resolveBoot = resolve; })
                : {success: true, lanlan_name: name, model_type: 'vrm', model_path: '/current.vrm'},
        });
        const avatar = h.window.appChatAvatar;
        const pending = avatar.showPopup(null, {forceRefresh: true, showCard: false});
        await tick();
        Object.assign(h.window.lanlan_config, {lanlan_name: 'B', switch_revision: 84});
        await avatar.onCharacterScopeCommitted('B', 84, true);
        resolveBoot?.({success: true, lanlan_name: 'A', model_type: 'vrm', model_path: '/current.vrm'});
        await tick();
        if (h.requestCount()) h.complete(captured);
        await pending;
        assert.equal(h.requestCount(), 0, 'an old A model read cannot cause an IPC capture in B');
        assert.equal(avatar.getModelAvatarDataUrl(), '');
        assert.deepEqual(h.writes, []);
        assert.deepEqual(h.network, []);
    });

    test(pathname + ': a mismatched named bootstrap response is a capture failure, not a preview', async () => {
        const h = run(pathname, 'no IPC', {ipcBootstrap: true, cold: true, autoload: false, transport: 'ipc',
            namedPageConfig: () => ({success: true, lanlan_name: 'B', model_type: 'vrm', model_path: '/current.vrm'}),
        });
        const pending = h.window.appChatAvatar.showPopup(null, {forceRefresh: true});
        await tick();
        if (h.requestCount()) h.complete(captured);
        await pending;
        assert.equal(h.status.textContent, '生成头像失败');
        assert.equal(h.requestCount(), 0);
        assert.equal(h.window.appChatAvatar.getModelAvatarDataUrl(), '');
        assert.deepEqual(h.writes, []);
        assert.deepEqual(h.network, []);
    });

    for (const talking of ['', undefined]) {
        test(pathname + ': Pet PNGTuber and follower agree on normalized talking image ' + String(talking), async () => {
            const idle = '/B/idle.png';
            const pet = run('/', 'no IPC', {cold: true, pngtuber: true, autoload: false});
            const follower = run(pathname, 'no IPC', {cold: true, pngtuber: true, autoload: false,
                namedPageConfig: name => ({success: true, lanlan_name: name, model_type: 'pngtuber',
                    pngtuber: {idle_image: idle, talking_image: talking}}),
            });
            const switchIdentity = {lanlan_name: 'B', switch_revision: 84};
            Object.assign(pet.window.lanlan_config, switchIdentity);
            Object.assign(follower.window.lanlan_config, switchIdentity);
            // Pet has already loaded B and resolved talking_image to the idle image.
            pet.window.pngtuberManager.config = {idle_image: idle, talking_image: idle};
            const petAvatar = pet.window.appChatAvatar;
            const followerAvatar = follower.window.appChatAvatar;
            petAvatar.onCharacterScopeCommitted('B', 84);
            petAvatar.setExternalAvatar(owner, 'pngtuber');
            assert.equal(followerAvatar.getModelAvatarDataUrl(), '');
            await followerAvatar.onCharacterScopeCommitted('B', 84, true);
            await tick();
            assert.equal(follower.scopes.length, 1);
            const [request] = follower.scopes;
            const differentTalkImage = JSON.parse(request.modelKey.slice('pngtuber:'.length));
            differentTalkImage.talkingImage = '/other.png';
            for (const stale of [{...request, name: 'A'}, {...request, revision: 83},
                {...request, modelKey: 'pngtuber:' + JSON.stringify(differentTalkImage)}]) {
                assert.equal(petAvatar.getScopedOwnerPreview(stale), null);
                followerAvatar.setScopedExternalAvatar(mirrored, 'pngtuber', stale);
            }
            assert.equal(followerAvatar.getModelAvatarDataUrl(), '');
            const recovery = petAvatar.getScopedOwnerPreview(request);
            assert.equal(recovery?.dataUrl, owner, 'the already-loaded Pet can recover the portrait');
            const ownerCache = pet.stored.get('neko_avatar:B');
            follower.stored.set('neko_avatar:B', ownerCache);
            assert.equal(followerAvatar.getModelAvatarDataUrl(), owner, 'the real owner cache also matches the normalized key');
            follower.stored.delete('neko_avatar:B');
            followerAvatar.setScopedExternalAvatar(recovery.dataUrl, recovery.modelType, request);
            assert.equal(followerAvatar.getModelAvatarDataUrl(), owner);
            assert.equal(followerAvatar.hasCurrentModelAvatar(), true);
            assert.deepEqual(follower.writes, []);
            assert.deepEqual(follower.network, []);
        });
    }
}

async function normalizedPngtuber(input) {
    // Use Pet's actual load/normalize path. Stop at the adapter/asset I/O boundary.
    const window = {dispatchEvent() {}};
    vm.runInNewContext(pngtuberSource, {window, CustomEvent: class {}}, {filename: 'static/pngtuber-core.js'});
    const renderer = new window.PNGTuberManager();
    const normalized = new Error('fixture captures normalized renderer config before asset I/O');
    renderer.detachDragListeners = renderer.clearEmotion = () => {};
    renderer.setupLayeredAdapter = () => { throw normalized; };
    await assert.rejects(renderer.load(input), err => err === normalized);
    return renderer.config;
}

async function committedPngtuberPair(pathname, petInput, namedInput = petInput) {
    const pet = run('/', 'no IPC', {cold: true, pngtuber: true, autoload: false});
    const follower = run(pathname, 'no IPC', {cold: true, pngtuber: true, autoload: false,
        namedPageConfig: name => ({success: true, lanlan_name: name, model_type: 'pngtuber', pngtuber: namedInput}),
    });
    const active = {lanlan_name: 'B', switch_revision: 84};
    Object.assign(pet.window.lanlan_config, active);
    Object.assign(follower.window.lanlan_config, active);
    pet.window.pngtuberManager.config = await normalizedPngtuber(petInput);
    const ownerAvatar = pet.window.appChatAvatar;
    const chatAvatar = follower.window.appChatAvatar;
    ownerAvatar.onCharacterScopeCommitted('B', 84);
    ownerAvatar.setExternalAvatar(owner, 'pngtuber');
    await chatAvatar.onCharacterScopeCommitted('B', 84, true);
    await tick();
    assert.equal(follower.scopes.length, 1);
    return {pet, follower, ownerAvatar, chatAvatar, request: follower.scopes[0], ownerScope: pet.scopes[0]};
}

for (const pathname of ['/chat', '/chat_full']) {
    for (const [scenario, metadata, expectedMetadata] of [
        ['metadata alias', {metadata: 'layers/pose.json'}, '/user_pngtuber/B/layers/pose.json'],
        ['backslash-relative metadata', {layered_metadata: 'layers\\pose.json'}, '/user_pngtuber/B/layers/pose.json'],
        ['canonical metadata URL', {layered_metadata: 'https://assets.example/B/pose%20one.json?v=2#pose',
            metadata: 'not-selected.json'}, 'https://assets.example/B/pose%20one.json?v=2#pose'],
    ]) {
        test(pathname + ': PNGTuber renderer and named snapshot share ' + scenario, async () => {
            const idle = '/user_pngtuber/B/idle.png';
            const raw = {idle_image: idle, talking_image: idle, adapter: 'layered_canvas_v1', ...metadata};
            const {pet, follower, ownerAvatar, chatAvatar, request, ownerScope} = await committedPngtuberPair(pathname, raw);
            assert.equal(pet.window.pngtuberManager.config.layered_metadata, expectedMetadata);
            assert.equal(JSON.parse(ownerScope.modelKey.slice('pngtuber:'.length)).layeredMetadata, expectedMetadata);
            assert.equal(request.modelKey, ownerScope.modelKey);
            const initial = pet.stored.get('neko_avatar:B');
            follower.stored.set('neko_avatar:B', initial);
            assert.equal(chatAvatar.getModelAvatarDataUrl(), owner, 'existing owner storage uses the canonical key');
            follower.stored.delete('neko_avatar:B');
            const reply = ownerAvatar.getScopedOwnerPreview(request);
            assert.equal(reply?.dataUrl, owner, 'fresh scoped recovery also uses the canonical key');
            chatAvatar.setScopedExternalAvatar(reply.dataUrl, reply.modelType, request);
            assert.equal(chatAvatar.getModelAvatarDataUrl(), owner);
            assert.deepEqual(follower.writes, []);
            assert.deepEqual(follower.network, []);
        });
    }
}

test('PNGTuber stays exact for distinct metadata despite equal idle and talking images', async () => {
    const raw = {idle_image: '/user_pngtuber/B/idle.png', metadata: 'layers/one.json', adapter: 'layered_canvas_v1'};
    const {pet, follower, ownerAvatar, chatAvatar, request, ownerScope} = await committedPngtuberPair(
        '/chat', raw, {...raw, metadata: 'layers/two.json'},
    );
    assert.notEqual(request.modelKey, ownerScope.modelKey);
    assert.equal(ownerAvatar.getScopedOwnerPreview(request), null);
    follower.stored.set('neko_avatar:B', pet.stored.get('neko_avatar:B'));
    chatAvatar.setScopedExternalAvatar(owner, 'pngtuber', ownerScope);
    assert.equal(chatAvatar.getModelAvatarDataUrl(), '');
    assert.deepEqual(follower.writes, []);
    assert.deepEqual(follower.network, []);
});

test('the already-normalized Pet metadata is not resolved a second time', async () => {
    const raw = {idle_image: 'relative/B/idle.png', metadata: 'layers/pose.json', adapter: 'layered_canvas_v1'};
    const pet = run('/', 'no IPC', {cold: true, pngtuber: true, autoload: false});
    pet.window.pngtuberManager.config = await normalizedPngtuber(raw);
    pet.window.appChatAvatar.setExternalAvatar(owner, 'pngtuber');
    const metadata = JSON.parse(pet.window.appChatAvatar.getCachedPreview().cacheKey.slice('pngtuber:'.length)).layeredMetadata;
    assert.equal(metadata, 'relative/B/layers/pose.json');
});

test('a PNGTuber metadata alias alone does not verify a missing model image', async () => {
    const follower = run('/chat_full', 'no IPC', {cold: true, pngtuber: true, autoload: false,
        namedPageConfig: name => ({success: true, lanlan_name: name, model_type: 'pngtuber',
            pngtuber: {idle_image: '', talking_image: '', metadata: 'layers/pose.json'}}),
    });
    Object.assign(follower.window.lanlan_config, {lanlan_name: 'B', switch_revision: 84});
    const avatar = follower.window.appChatAvatar;
    await avatar.onCharacterScopeCommitted('B', 84, true);
    assert.deepEqual(follower.scopes, []);
    assert.equal(avatar.getModelAvatarDataUrl(), '');
    assert.deepEqual(follower.writes, []);
    assert.deepEqual(follower.network, []);
});

test('Pet publishes the canonical PNGTuber fields as the Card Drop model identity', () => {
    const h = run('/', 'no IPC', {cold: true, pngtuber: true, autoload: false});
    const w = h.window;
    const sample = {
        layered_metadata: {z: 1, a: {y: 2, b: 3}},
        idle_image: '/idle.png',
        talking_image: '/talk.png',
    };
    function publish(config) {
        w.pngtuberManager.config = config;
        h.network.length = 0;
        w.appChatAvatar.setExternalAvatar(owner, 'pngtuber');
        const posts = h.network.filter(x => x.url === '/api/card-drop/active-character');
        assert.equal(posts.length, 1);
        assert.equal(posts[0].body.modelType, 'pngtuber');
        assert.equal(typeof posts[0].body.modelRevision, 'number');
        return posts[0].body.modelKey;
    }
    const key = publish(sample);
    assert.equal(key, 'pngtuber:' + JSON.stringify({
        layeredMetadata: '{"a":{"b":3,"y":2},"z":1}',
        idleImage: '/idle.png',
        talkingImage: '/talk.png',
    }));
    assert.equal(JSON.parse(publish({...sample, talking_image: ''}).slice('pngtuber:'.length)).talkingImage,
        sample.idle_image, 'Card Drop falls back to the idle image when there is no talking image');
    assert.equal(publish({...sample, layered_metadata: {a: {b: 3, y: 2}, z: 1}}), key);
    for (const change of [
        {layered_metadata: {a: {b: 4, y: 2}, z: 1}},
        {idle_image: '/other-idle.png'},
        {talking_image: '/other-talk.png'},
    ]) {
        assert.notEqual(publish({...sample, ...change}), key);
    }
    assert.equal(publish(undefined), '', 'missing configuration must not publish a placeholder model key');
});

async function committedVrmPair(pathname, petPath, pagePath, legacyCache = false) {
    const pet = run('/', 'no IPC', {cold: true, autoload: false});
    const follower = run(pathname, 'no IPC', {cold: true, autoload: false, modelPathB: pagePath});
    const switches = {lanlan_name: 'B', switch_revision: 84};
    Object.assign(pet.window.lanlan_config, switches);
    Object.assign(follower.window.lanlan_config, switches);
    const petAvatar = pet.window.appChatAvatar;
    const followerAvatar = follower.window.appChatAvatar;
    if (legacyCache) follower.putOwner('B', owner, 'vrm:' + petPath);
    pet.window.vrmManager = {currentModel: {url: petPath}};
    petAvatar.onCharacterScopeCommitted('B', 84);
    petAvatar.setExternalAvatar(owner, 'vrm');
    followerAvatar.onCharacterScopeCommitted('B', 84, true);
    await tick();
    const [request] = follower.scopes;
    assert.equal(follower.scopes.length, 1);
    return {petAvatar, followerAvatar, request, follower, ownerScope: pet.scopes[0]};
}

for (const [route, prefix] of [
    ['/chat', '/user_vrm/'], ['/chat_full', '/static/vrm/'], ['/chat_full', '/workshop/'],
]) {
    test(route + ': scoped VRM portrait works for both encodings of local ' + prefix, async () => {
        const petPath = prefix + "N%20(1)!'*.vrm";
        // Exact difference produced by Python quote(safe='/') vs. encodeURIComponent.
        const pagePath = prefix + 'N%20%281%29%21%27%2A.vrm';
        const {petAvatar, followerAvatar, request, follower} = await committedVrmPair(route, petPath, pagePath);
        for (const stale of [{...request, name: 'A'}, {...request, revision: 83}]) {
            assert.equal(petAvatar.getScopedOwnerPreview(stale), null);
            followerAvatar.setScopedExternalAvatar(mirrored, 'vrm', stale);
        }
        assert.equal(followerAvatar.getModelAvatarDataUrl(), '');
        const response = petAvatar.getScopedOwnerPreview(request);
        assert.equal(response?.dataUrl, owner, 'Pet must answer the follower’s committed request');
        followerAvatar.setScopedExternalAvatar(response.dataUrl, response.modelType, request);
        assert.equal(followerAvatar.getModelAvatarDataUrl(), owner);
        assert.deepEqual(follower.writes, []);
        assert.equal(follower.stored.get('neko_avatar:B'), undefined);
    });
}

test('local VRM legacy cache remains readable without rewriting it', async () => {
    const petPath = '/user_vrm/N%20(1).vrm';
    const {followerAvatar, follower} = await committedVrmPair(
        '/chat', petPath, '/user_vrm/N%20%281%29.vrm', true,
    );
    assert.equal(followerAvatar.getModelAvatarDataUrl(), owner);
    assert.deepEqual(follower.writes, []);
    assert.equal(JSON.parse(follower.stored.get('neko_avatar:B')).cacheKey, 'vrm:' + petPath);
});

test('VRM scope keeps distinct paths, opaque URL syntax and other origins distinct', async () => {
    for (const [petPath, pagePath] of [
        ['/user_vrm/one/(N).vrm', '/user_vrm/one%2F%28N%29.vrm'],
        ['/user_vrm/N%25281%2529.vrm', '/user_vrm/N%281%29.vrm'],
        ['/user_vrm/N%2b(1).vrm', '/user_vrm/N+%281%29.vrm'],
        ['/user_vrm/N(1).vrm', '/static/vrm/N%281%29.vrm'],
        ['/user_vrm/N(1).vrm?rev=1', '/user_vrm/N%281%29.vrm?rev=1'],
        ['/user_vrm/N(1).vrm?rev=1', '/user_vrm/N%281%29.vrm%3Frev%3D1'],
        ['/user_vrm/N(1).vrm#x', '/user_vrm/N%281%29.vrm%23x'],
        ['/user_vrm/N%(1).vrm', '/user_vrm/N%%281%29.vrm'],
        ['/user_vrm/../other/N(1).vrm', '/user_vrm/../other/N%281%29.vrm'],
        ['/user_vrm/%2e./other/N(1).vrm', '/user_vrm/%2e./other/N%281%29.vrm'],
        ['/custom/N(1).vrm', '/custom/N%281%29.vrm'],
        ['//example.test/user_vrm/N(1).vrm', '//example.test/user_vrm/N%281%29.vrm'],
        ['https://example.test/user_vrm/N(1).vrm', 'https://example.test/user_vrm/N%281%29.vrm'],
    ]) {
        const {petAvatar, followerAvatar, request, ownerScope, follower} = await committedVrmPair(
            '/chat', petPath, pagePath,
        );
        assert.equal(petAvatar.getScopedOwnerPreview(request), null, [petPath, pagePath].join(' vs '));
        followerAvatar.setScopedExternalAvatar(owner, 'vrm', ownerScope);
        assert.equal(followerAvatar.getModelAvatarDataUrl(), '');
        assert.deepEqual(follower.writes, []);
    }
    const exact = 'https://example.test/user_vrm/N(1).vrm?variant=portrait#current';
    const {petAvatar, followerAvatar, request} = await committedVrmPair('/chat', exact, exact);
    const response = petAvatar.getScopedOwnerPreview(request);
    assert.equal(response?.dataUrl, owner, 'opaque URLs still work when exactly equal');
    followerAvatar.setScopedExternalAvatar(response.dataUrl, response.modelType, request);
    assert.equal(followerAvatar.getModelAvatarDataUrl(), owner);
});
