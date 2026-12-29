const { flatDomainScript } = require('../helpers/flat-domain-source.cjs');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');
const root = path.resolve(__dirname, '../..');
const { runMigratedPartInContext } = require(path.join(root, 'static/app-part-test-utils.cjs'));
const portraitA = 'data:image/png;base64,b3duZXI=';
const injectedA = 'data:image/png;base64,cHJpb3I=';
const wrong = 'data:image/png;base64,d3Jvbmc=';
const queue = [];
const windows = [];
let relayTimestamp = Date.now();
function fixture(route, type, options = {}) {
    const defaultModelPath = type === 'vrm' ? '/Shared.vrm' : '/Shared.model3.json';
    const modelKey = type + ':' + defaultModelPath;
    const cards = options.cards || Object.fromEntries(['A', 'B', 'C'].map(name => [name,
        type === 'vrm' ? {model_type: type, vrm: defaultModelPath} : {model_type: type, live2d: defaultModelPath}
    ]));
    const pageConfigReads = [];
    const listeners = new Map();
    const store = new Map();
    const writes = [];
    const requests = [];
    const commits = [];
    const received = [];
    const timers = new Map();
    let characterReads = 0;
    let connectionWaits = 0;
    const effects = { clears: 0, reconnects: 0 };
    const window = {
        location: { pathname: route },
        lanlan_config: { lanlan_name: 'A', switch_revision: 10, model_type: type },
        vrmModel: '/Shared.vrm',
        vrmManager: route === '/' && type === 'vrm' ? { currentModel: { vrm: {} } } : undefined,
        cubism4Model: '/Shared.model3.json',
        live2dManager: route === '/' && type === 'live2d' ? {_lastLoadedModelPath: '/Shared.model3.json'} : undefined,
        appState: { incomingAudioEpoch: 0, dom: {} },
        document: {},
        invalidatePendingMusicSearch() {},
        connectWebSocket() { effects.reconnects++; },
        reactChatWindowHost: { clearMessages() { effects.clears++; } },
        unlockAchievement: options.unlockAchievement,
        requestAnimationFrame(fn) { fn(); },
        addEventListener(type, fn) {
            if (!listeners.has(type)) listeners.set(type, []);
            listeners.get(type).push(fn);
        },
        removeEventListener(type, fn) {
            listeners.set(type, (listeners.get(type) || []).filter(item => item !== fn));
        },
        dispatchEvent(event) {
            received.push(event);
            for (const fn of listeners.get(event.type) || []) fn(event);
        },
        appChatAvatarState: {
            beginCharacterSwitch() {},
            commitCharacterSwitch(_id, info) { commits.push(info.name); },
            rollbackCharacterSwitch() {},
            initialize() {},
            getDataUrl() { return ''; },
            async refresh() {}
        }
    };
    if (options.pageConfigReady) {
        window.pageConfigReady = options.pageConfigReady;
        window.lanlan_config = { lanlan_name: '' };
        window.cubism4Model = '';
    }
    const firstCharacterRead = options.beforeFirstCharacterRead;
    const ctx = vm.createContext({
        window,
        Image: options.Image,
        document: { readyState: 'loading', body: { classList: { add() {} } }, getElementById: id => options.dom?.[id] || null, querySelectorAll: () => [], addEventListener() {} },
        console: { log() {}, info() {}, warn() {}, error() {} },
        Event: class { constructor(type) { this.type = type; } },
        CustomEvent: class { constructor(type, {detail} = {}) { Object.assign(this, {type, detail}); } },
        WebSocket: { OPEN: 1, CLOSED: 3, CLOSING: 2 },
        setTimeout(fn, delay) {
            if (delay === 100) {
                const gate = options.beforeConnection?.(++connectionWaits);
                if (gate) gate.then(fn);
                else queueMicrotask(fn);
            }
            timers.set(fn, delay);
            return fn;
        },
        clearTimeout(fn) { timers.delete(fn); },
        clearInterval() {},
        cancelAnimationFrame() {},
        Date: options.realAvatarRelay ? class extends Date { static now() { return ++relayTimestamp; } } : Date,
        BroadcastChannel: class {
            postMessage(detail) { queue.push({from: route, ...detail}); }
            close() {}
        },
        localStorage: {
            getItem: key => store.get(key) ?? null,
            removeItem: key => store.delete(key),
            setItem(key, value) { writes.push(key); store.set(key, value); }
        },
        fetch: async (url, init) => {
            if (init?.method === 'POST') requests.push(url);
            if (url === '/api/characters' && window.appState.isSwitchingCatgirl) {
                if (++characterReads === 1) await firstCharacterRead?.();
                await options.onCharacterRead?.(characterReads);
            }
            const match = url.match(/^\/api\/config\/page_config\?lanlan_name=(.+)$/);
            if (match) {
                const name = decodeURIComponent(match[1]);
                pageConfigReads.push(name);
                if (options.readPageConfig) await options.readPageConfig(name, init?.signal);
                const card = cards[name];
                const data = options.pageConfigs?.[name] || {
                    success: true, lanlan_name: name, model_type: card.model_type,
                    live3d_sub_type: card.live3d_sub_type,
                    model_path: card.vrm || card.mmd || card.live2d || '',
                    pngtuber: card.pngtuber,
                };
                return {ok: true, json: async () => data};
            }
            return {ok: true, json: async () => ({'猫娘': cards})};
        },
    });
    const load = name => vm.runInContext(readFileSync(path.join(root, name), 'utf8'), ctx, {filename: name});
    const bootstrapMod = runMigratedPartInContext(
        'static/app/app-interpage/bootstrap-resources-and-model-reload.js',
        ctx,
        { repoRoot: root }
    );
    const i = bootstrapMod.createInterpageRuntime();
    bootstrapMod.initBootstrapResourcesAndModelReload(i);
    Object.assign(i, {
        isIcebreakerBridgeAction: () => false,
        isYuiGuideLifecycleStartAction: () => false,
        isYuiGuideLifecycleScopedAction: () => false,
        isYuiGuideMessageForCurrentLifecycle: () => true,
        drainPendingYuiGuideChatBridgeQueue() {},
        postYuiGuideMessageToPet(action, detail) { queue.push({from: route, to: '/', action, ...detail}); },
        postYuiGuideMessageToChat(action, detail) { queue.push({from: route, to: '/chat', action, ...detail}); },
    });
    if (route === '/' || options.fromStorage) store.set('neko_avatar:A', JSON.stringify({dataUrl: portraitA, modelType: type, cacheKey: modelKey}));
    vm.runInContext(flatDomainScript('static/app/app-chat-avatar.js'), ctx);
    if (options.realAvatarRelay) {
        const broadcastMod = runMigratedPartInContext(
            'static/app/app-interpage/cross-window-broadcast-and-bridge.js',
            ctx,
            { repoRoot: root }
        );
        broadcastMod.initCrossWindowBroadcastAndBridge(i);
        const composerMod = runMigratedPartInContext(
            'static/app/app-interpage/composer-voice-sync.js',
            ctx,
            { repoRoot: root }
        );
        composerMod.initComposerVoiceSync(i);
    }
    const relayMod = runMigratedPartInContext(
        'static/app/app-interpage/guide-message-relay.js',
        ctx,
        { repoRoot: root }
    );
    relayMod.initGuideMessageRelay(i);
    vm.runInContext(flatDomainScript('static/app/app-character.js'), ctx, { filename: 'app-character.js' });
    if (options.realAvatarRelay) {
        const listenersMod = runMigratedPartInContext(
            'static/app/app-interpage/listeners-and-api.js',
            ctx,
            { repoRoot: root }
        );
        listenersMod.initListenersAndApi(i);
    }
    window.appChatAvatar.init();
    const dataUrl = () => window.appChatAvatar.getModelAvatarDataUrl();
    const event = (data) => i.handleNekoBroadcastMessage({data});
    const runWatchdog = () => {
        const callbacks = [...timers].filter(([, delay]) => delay === 45000);
        assert.equal(callbacks.length, 1);
        callbacks[0][0]();
    };
    const result = {window, ctx, dataUrl, event, store, writes, commits, modelKey, requests, received, runWatchdog, pageConfigReads, effects};
    windows.push(result);
    return result;
}
async function flush() {
    for (let counter = 0; counter < 15; counter++) {
        const m = queue.shift();
        if (!m) return;
        for (const w of windows.filter(w => w.window.location.pathname !== m.from &&
                (!m.to || (m.to === '/' ? w.window.location.pathname === '/' : w.window.location.pathname !== '/')))) {
            await w.event(m);
        }
    }
    assert.fail('preview handshake must not loop');
}
async function switchFollower(follower, next, previous, revision) {
    await follower.event({action: 'catgirl_switched', new_catgirl: next, old_catgirl: previous, switch_revision: revision});
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(follower.window.lanlan_config.lanlan_name, next);
    assert.equal(follower.commits.at(-1), next);
}
for (const route of ['/chat', '/chat_full']) {
    for (const outcome of ['failure', 'watchdog']) {
        test(route + ' retains an IPC-only avatar for the restored committed role (' + outcome + ')', async () => {
            windows.length = 0; queue.length = 0;
            const held = hold();
            const follower = fixture(route, 'live2d', {
                beforeFirstCharacterRead: async () => {
                    await held.promise;
                    throw new Error('controlled characters fetch failed');
                },
            });
            const incoming = { action: 'avatar_updated', lanlan_name: 'A', dataUrl: injectedA, modelType: 'live2d' };
            await follower.event(incoming);
            assert.equal(follower.dataUrl(), injectedA);
            assert.equal(follower.store.has('neko_avatar:A'), false);

            await queueSwitch(follower, 'B', 'A', 11);
            await settleSwitch();
            assert.equal(follower.window.appState.isSwitchingCatgirl, true);
            if (outcome === 'watchdog') follower.runWatchdog();
            held.release();
            await settleSwitch();
            assert.equal(follower.window.lanlan_config.lanlan_name, 'A');
            assert.deepEqual(follower.commits, []);
            assert.equal(follower.window.appState._latestCatgirlSwitchRevision, 11, 'late committed controls must not roll back ordering');
            assert.equal(follower.dataUrl(), injectedA, 'old IPC-only portrait survives the failed attempt');
            assert.deepEqual(follower.writes, []);
            assert.deepEqual(follower.effects, {clears: 0, reconnects: 0});

            await queueSwitch(follower, 'C', 'A', 10);
            await settleSwitch();
            assert.equal(follower.window.lanlan_config.lanlan_name, 'A', 'older backend receipt remains stale');
            await queueSwitch(follower, 'B', 'A', 11);
            await settleSwitch();
            assert.deepEqual(follower.commits, ['B'], 'the same current receipt can retry after a rollback');
            assert.equal(follower.window.lanlan_config.switch_revision, 11);
            assert.equal(follower.dataUrl(), '', 'a genuine commit must not inherit A portrait');
        });
    }

    test(route + ' revalidates a newer idle same-name receipt without clearing chat', async () => {
        windows.length = 0; queue.length = 0;
        const named = hold();
        const cards = { A: {model_type: 'live2d', live2d: '/Shared.model3.json'} };
        const follower = fixture(route, 'live2d', {cards, readPageConfig: () => named.promise});
        const fromPet = dataUrl => follower.event({ action: 'avatar_updated', lanlan_name: 'A', dataUrl, modelType: 'live2d' });
        await fromPet(injectedA);
        assert.equal(follower.dataUrl(), injectedA);
        cards.A = {model_type: 'live2d', live2d: '/new-owner.model3.json'};
        await follower.event({ action: 'reload_model', lanlan_name: 'A' });
        // Pet's genuine same-name update is already visible, but its incoming packet has no key.
        await fromPet(portraitA);
        assert.equal(follower.dataUrl(), portraitA);
        follower.store.set('neko_avatar:A', JSON.stringify({
            dataUrl: portraitA, modelType: 'live2d', cacheKey: 'live2d:/new-owner.model3.json',
        }));
        await queueSwitch(follower, 'A', 'A', 11);
        await settleSwitch();
        await queueSwitch(follower, 'A', 'A', 11); // duplicate delivery over the other channel
        named.release();
        await settleSwitch();
        assert.equal(follower.dataUrl(), portraitA, 'portrait for the actual model is restored for the new receipt');
        assert.deepEqual(follower.effects, {clears: 0, reconnects: 0});
        assert.deepEqual(follower.commits, []);
        assert.deepEqual(follower.writes, []);
        assert.deepEqual(follower.pageConfigReads, ['A'], 'new receipt refreshes the key exactly once');
        assert.deepEqual(follower.received.filter(e => e.type === 'neko:avatar-scope-committed')
            .map(e => [e.detail.revision, e.detail.modelKey]), [[11, 'live2d:/new-owner.model3.json']]);
    });
}

for (const route of ['/chat', '/chat_full']) {
    for (const type of ['legacy', 'native']) {
        test(route + ' idle type-only change keeps the same chat session (' + type + ')', async () => {
            windows.length = 0; queue.length = 0;
            const named = hold();
            const cards = { A: {model_type: 'live2d', live2d: '/Shared.model3.json'} };
            const follower = fixture(route, 'live2d', {cards, readPageConfig: () => named.promise});
            await follower.event({ action: 'avatar_updated', lanlan_name: 'A', dataUrl: injectedA, modelType: 'live2d' });
            assert.equal(follower.dataUrl(), injectedA);
            cards.A = { model_type: type === 'legacy' ? 'vrm' : 'live3d', live3d_sub_type: 'vrm', vrm: '/idle-new.vrm' };
            await follower.event({ action: 'reload_model', lanlan_name: 'A' });
            follower.store.set('neko_avatar:A', JSON.stringify({
                dataUrl: portraitA, modelType: 'vrm', cacheKey: 'vrm:/idle-new.vrm',
            }));

            await queueSwitch(follower, 'A', 'A', 11);
            await settleSwitch();
            await queueSwitch(follower, 'A', 'A', 11);
            named.release();
            await settleSwitch();

            assert.deepEqual(follower.effects, {clears: 0, reconnects: 0});
            assert.deepEqual(follower.commits, []);
            assert.deepEqual(follower.writes, []);
            assert.equal(follower.window.appChatAvatar.getCurrentAvatarModelType(), 'vrm');
            assert.equal(follower.dataUrl(), portraitA);
            assert.deepEqual(follower.pageConfigReads, ['A']);
            assert.deepEqual(follower.received.filter(e => e.type === 'neko:avatar-scope-committed')
                .map(e => [e.detail.revision, e.detail.modelKey]), [[11, 'vrm:/idle-new.vrm']]);
        });
    }
}

test('delayed idle type reconciliation cannot update the role during a newer unstamped switch', async () => {
    windows.length = 0; queue.length = 0;
    const aConfig = hold(), cSwitch = hold();
    const cards = {
        A: {model_type: 'vrm', vrm: '/late.vrm'},
        C: {model_type: 'live2d', live2d: '/C.model3.json'},
    };
    const follower = fixture('/chat_full', 'live2d', {
        cards,
        readPageConfig: name => name === 'A' ? aConfig.promise : undefined,
        beforeFirstCharacterRead: () => cSwitch.promise,
    });
    await queueSwitch(follower, 'A', 'A', 11);
    await settleSwitch();
    assert.deepEqual(follower.pageConfigReads, ['A']);
    await queueSwitch(follower, 'C', 'A', 0);
    await settleSwitch();
    assert.equal(follower.window.lanlan_config.lanlan_name, 'A', 'C is waiting on its configuration');
    aConfig.release();
    await settleSwitch();
    assert.equal(follower.window.lanlan_config.model_type, 'live2d');
    assert.deepEqual(committedRevisions(follower), []);
    assert.equal(follower.window.appState._pendingCatgirlSwitch, undefined);

    cSwitch.release();
    await settleSwitch();
    assert.equal(follower.window.lanlan_config.lanlan_name, 'C');
    assert.deepEqual(follower.commits, ['C']);
    assert.deepEqual(follower.effects, {clears: 1, reconnects: 1});
});

test('rollback restores the most recent committed follower portrait, not the startup identity', async () => {
    windows.length = 0; queue.length = 0;
    const tail = hold();
    let achievements = 0;
    const follower = fixture('/chat_full', 'live2d', {
        unlockAchievement: () => ++achievements === 1 ? tail.promise : undefined,
        onCharacterRead: read => {
            if (read === 2) throw new Error('controlled failure in queued C');
        },
    });
    await queueSwitch(follower, 'B', 'A', 11);
    await settleSwitch();
    assert.deepEqual(follower.commits, ['B']);
    assert.equal(follower.window.appState.isSwitchingCatgirl, true);
    await follower.event({ action: 'avatar_updated', lanlan_name: 'B', dataUrl: injectedA, modelType: 'live2d' });
    assert.equal(follower.dataUrl(), injectedA);

    await queueSwitch(follower, 'C', 'B', 12);
    tail.release();
    await settleSwitch();
    assert.equal(follower.window.lanlan_config.lanlan_name, 'B');
    assert.equal(follower.window.lanlan_config.switch_revision, 11);
    assert.equal(follower.window.appState._latestCatgirlSwitchRevision, 12);
    assert.equal(follower.dataUrl(), injectedA);
    assert.deepEqual(follower.commits, ['B']);
    assert.deepEqual(follower.writes, []);
});

function ownerCompletes(owner, name, revision, type) {
    Object.assign(owner.window.lanlan_config, {lanlan_name: name, switch_revision: revision});
    // Call production same-key loaded handler. Fixture is deliberately not
    // capable of producing any new portrait after this old-model reuse.
    if (type === 'vrm') owner.window.dispatchEvent({type: 'vrm-model-loaded'});
    else owner.window.live2dManager.onModelLoaded();
    // The real app-character final commit hook is exercised on the chat side;
    // here the focused owner fixture models its actual successful commit point.
    owner.window.appChatAvatar.onCharacterScopeCommitted?.(name, revision);
    assert.equal(owner.dataUrl(), portraitA);
}
for (const route of ['/chat', '/chat_full']) for (const type of ['vrm', 'live2d']) {
    for (const early of ['owner-first', 'follower-first']) {
        test(route+' '+type+' '+early+' gets a current owner portrait for uncached B after actual BC role switch', async () => {
            windows.length = 0; queue.length = 0;
            const owner = fixture('/', type), follower = fixture(route, type);
            await follower.event({action:'avatar_updated',lanlan_name:'A',dataUrl:injectedA,modelType:type});
            assert.equal(follower.dataUrl(), injectedA);
            assert.equal(owner.store.has('neko_avatar:B'), false);
            if (early === 'owner-first') { ownerCompletes(owner, 'B', 11, type); await flush(); }
            await switchFollower(follower, 'B', 'A', 11);
            await flush();
            if (early === 'follower-first') {
                assert.equal(follower.dataUrl(), '', 'B must not retain A while owner still A');
                ownerCompletes(owner, 'B', 11, type); await flush();
            }
            assert.equal(follower.dataUrl(), portraitA, 'uncached B must use actual shared-model portrait from Pet');
            assert.equal(owner.store.has('neko_avatar:B'), false);
            assert.deepEqual(follower.writes, []);
            assert.deepEqual(follower.requests, []);
        });
    }
}

test('recovery refuses wrong source / name / revision / full key / model type / sender window and is idempotent', async () => {
    windows.length = 0; queue.length = 0;
    const owner = fixture('/', 'vrm'), follower = fixture('/chat', 'vrm');
    await follower.event({action:'avatar_updated',lanlan_name:'A',dataUrl:injectedA,modelType:'vrm'});
    await switchFollower(follower, 'B', 'A', 11);
    // The Pet config can show B during async rendering, but must not yet
    // answer current scope B with old caches.
    Object.assign(owner.window.lanlan_config, {lanlan_name:'B',switch_revision:11});
    assert.equal(owner.dataUrl(), portraitA);
    await flush();
    assert.equal(follower.dataUrl(), '');
    const scope = {name:'B', revision:11, modelKey:follower.modelKey};
    const scopedPacket = {action:'avatar_updated', lanlan_name:'B',dataUrl:wrong,modelType:'vrm',avatar_source:'pet',avatar_scope:scope};
    for (const patch of [
        {avatar_source:'chat'},
        {lanlan_name:'A'},
        {avatar_scope:{...scope,revision:10}},
        {avatar_scope:{...scope,revision:12}},
        {avatar_scope:{...scope,name:'A'}},
        {avatar_scope:{...scope,modelKey:'vrm:/Different.vrm'}},
        {avatar_scope:{}},
        {modelType:'live2d'},
        {dataUrl:'not-a-raster'}
    ]) await follower.event({...scopedPacket,...patch});
    assert.equal(follower.dataUrl(), '');
    await owner.event({...scopedPacket});
    assert.equal(owner.dataUrl(), portraitA, 'Pet cannot consume a scoped follower response');
    ownerCompletes(owner,'B',11,'vrm');
    assert.equal(queue.length, 1);
    const packet = {...queue[0]};
    await flush();
    assert.equal(follower.dataUrl(), portraitA);
    const updates = follower.received.filter(event => event.type === 'chat-avatar-preview-updated').length;
    await follower.event(packet);
    assert.equal(follower.received.filter(event => event.type === 'chat-avatar-preview-updated').length, updates);
    await switchFollower(follower,'C','B',12);
    await follower.event(packet);
    assert.equal(follower.dataUrl(),'','late B must not restore its image after committed C');
    assert.deepEqual(follower.writes, []);
});

test('a different owner model key cannot satisfy same-model recovery using the follower’s previous key', async () => {
    windows.length = 0; queue.length = 0;
    const owner=fixture('/','vrm'), follower=fixture('/chat_full','vrm');
    await follower.event({action:'avatar_updated',lanlan_name:'A',dataUrl:injectedA,modelType:'vrm'});
    await switchFollower(follower,'B','A',11);
    Object.assign(owner.window.lanlan_config,{lanlan_name:'B',switch_revision:11});
    owner.window.vrmModel='/Different.vrm';
    owner.window.appChatAvatar.onCharacterScopeCommitted('B',11);
    await flush();
    assert.equal(follower.dataUrl(),'');
    // Existing capture publication, not the new same-key recovery, still
    // displays a fresh different-model portrait received from the owner.
    await follower.event({action:'avatar_updated',lanlan_name:'B',dataUrl:portraitA,modelType:'vrm'});
    assert.equal(follower.dataUrl(),portraitA);
});

function hold() {
    let release;
    const promise = new Promise(resolve => { release = resolve; });
    return {promise, release};
}
const settleSwitch = () => new Promise(resolve => setImmediate(resolve));
const queueSwitch = (w, name, prior, revision) => w.event({
    action: 'catgirl_switched', new_catgirl: name, old_catgirl: prior, switch_revision: revision,
});
const committedRevisions = w => w.received.filter(e => e.type === 'neko:avatar-scope-committed')
    .map(e => e.detail.revision);

for (const [route, type] of [['/chat', 'vrm'], ['/chat_full', 'live2d']]) {
    for (const watchdog of [false, true]) {
        for (const withSupersededRole of [false, true]) {
            test(route+' advances only the same-name pending scope on '+(watchdog ? 'watchdog' : 'finally')
                +(withSupersededRole ? ' after a superseded role' : ' for direct duplicate'), async () => {
                windows.length = 0; queue.length = 0;
                const firstConfig = hold(), firstAchievement = hold();
                let achievements = 0;
                const owner = fixture('/', type);
                const follower = fixture(route, type, {
                    beforeFirstCharacterRead: () => firstConfig.promise,
                    unlockAchievement: watchdog ? () => ++achievements === 1 ? firstAchievement.promise : undefined : undefined,
                });
                await follower.event({action:'avatar_updated',lanlan_name:'A',dataUrl:injectedA,modelType:type});
                assert.equal(follower.dataUrl(), injectedA);
                await queueSwitch(follower, 'B', 'A', 11);
                assert.equal(follower.window.appState.isSwitchingCatgirl, true);
                if (withSupersededRole) await queueSwitch(follower, 'C', 'B', 12);
                const revision = withSupersededRole ? 13 : 12;
                await queueSwitch(follower, 'B', withSupersededRole ? 'C' : 'A', revision);
                assert.equal(follower.window.appState._pendingCatgirlSwitch.switchRevision, revision);
                assert.equal(follower.window.lanlan_config.switch_revision, revision);
                firstConfig.release();
                await settleSwitch();
                if (watchdog) {
                    assert.deepEqual(follower.commits, ['B'], 'B/11 started, reached its commit, and is still in the tail');
                    assert.deepEqual(committedRevisions(follower), [], 'the first commit cannot authorize the later scope');
                    follower.runWatchdog();
                    await settleSwitch();
                    firstAchievement.release();
                    await settleSwitch();
                }
                ownerCompletes(owner, 'B', revision, type);
                await flush();
                assert.equal(follower.dataUrl(), portraitA, 'the first usable portrait belongs to the latest B scope');
                assert.deepEqual(committedRevisions(follower), [revision]);
                assert.deepEqual(follower.commits, ['B'], 'the newer same-name receipt does not commit a second switch');
                assert.equal(follower.effects.reconnects, 1);
                assert.equal(follower.effects.clears, 1);
                assert.deepEqual(follower.writes, []);
                assert.equal(owner.store.has('neko_avatar:B'), false);
            });
        }
    }
}

for (const watchdog of [false, true]) {
    test('same-name receipt revalidates the named model after the first key settled (' + (watchdog ? 'watchdog' : 'finally') + ')', async () => {
        windows.length = 0; queue.length = 0;
        const commitTail = hold();
        const cards = {
            A: { model_type: 'live2d', live2d: '/A.model3.json' },
            B: { model_type: 'live2d', live2d: '/original.model3.json' },
        };
        const follower = fixture('/chat_full', 'live2d', { cards, unlockAchievement: () => commitTail.promise });
        await queueSwitch(follower, 'B', 'A', 11);
        await settleSwitch();
        assert.deepEqual(follower.commits, ['B']);
        assert.deepEqual(committedRevisions(follower), [11]);
        assert.deepEqual(follower.pageConfigReads, ['B']);
        assert.equal(follower.window.appState.isSwitchingCatgirl, true);

        // The first model key was already valid before the next receipt arrived.
        // A newer named config must not inherit that old portrait identity.
        cards.B.live2d = '/updated.model3.json';
        await queueSwitch(follower, 'B', 'B', 12);
        if (watchdog) {
            follower.runWatchdog();
            await settleSwitch();
        }
        commitTail.release();
        await settleSwitch();
        const scopes = follower.received.filter(event => event.type === 'neko:avatar-scope-committed');
        assert.deepEqual(scopes.map(event => [event.detail.revision, event.detail.modelKey]), [
            [11, 'live2d:/original.model3.json'], [12, 'live2d:/updated.model3.json'],
        ]);
        assert.deepEqual(follower.pageConfigReads, ['B', 'B']);
        assert.deepEqual(follower.commits, ['B']);
        assert.deepEqual(follower.effects, { clears: 1, reconnects: 1 });
    });
}

test('confirmed same-role model type change still completes a full recovery', async () => {
    windows.length = 0; queue.length = 0;
    const tail = hold();
    let achievements = 0;
    const cards = {
        A: { model_type: 'live2d', live2d: '/A.model3.json' },
        B: { model_type: 'live2d', live2d: '/original.model3.json' },
    };
    const follower = fixture('/chat_full', 'live2d', {
        cards, unlockAchievement: () => ++achievements === 1 ? tail.promise : undefined,
    });
    await queueSwitch(follower, 'B', 'A', 11);
    await settleSwitch();
    assert.deepEqual(committedRevisions(follower), [11]);
    cards.B = { model_type: 'vrm', vrm: '/updated.vrm' };
    await queueSwitch(follower, 'B', 'B', 12);
    tail.release();
    await settleSwitch();

    assert.deepEqual(follower.commits, ['B', 'B']);
    assert.deepEqual(follower.effects, { clears: 2, reconnects: 2 });
    const scopes = follower.received.filter(event => event.type === 'neko:avatar-scope-committed');
    assert.deepEqual(scopes.map(event => [event.detail.revision, event.detail.modelKey]), [
        [11, 'live2d:/original.model3.json'], [12, 'vrm:/updated.vrm'],
    ]);
});

for (const [route, newestFirst] of [['/chat', false], ['/chat_full', true]]) {
    for (const kind of ['changed type', 'unchanged type', 'different role']) {
        test(route + ': pending type recovery follows only the current role and revision (' + kind + ')', async () => {
            windows.length = 0; queue.length = 0;
            const firstConfig = hold(), named = [hold(), hold(), hold()];
            let namedB = 0;
            const cards = {
                A: { model_type: 'live2d', live2d: '/A.model3.json' },
                B: { model_type: 'live2d', live2d: '/B.model3.json' },
                C: { model_type: 'live2d', live2d: '/C.model3.json' },
            };
            const follower = fixture(route, 'live2d', {
                cards, beforeFirstCharacterRead: () => firstConfig.promise,
                readPageConfig: name => name === 'B' ? named[namedB++]?.promise : undefined,
            });
            await queueSwitch(follower, 'B', 'A', 11);
            await queueSwitch(follower, 'B', 'A', 12);
            firstConfig.release();
            await settleSwitch();
            assert.deepEqual(follower.commits, ['B']);
            assert.equal(follower.window.appState.isSwitchingCatgirl, false);
            assert.deepEqual(follower.pageConfigReads, ['B']);

            if (kind !== 'unchanged type') cards.B = { model_type: 'vrm', vrm: '/B-new.vrm' };
            await queueSwitch(follower, 'B', 'B', 13);
            await queueSwitch(follower, 'B', 'B', 14);
            await settleSwitch();
            assert.deepEqual(follower.pageConfigReads, ['B', 'B', 'B']);
            if (kind === 'different role') {
                await queueSwitch(follower, 'C', 'B', 15);
                await settleSwitch();
            }
            const order = newestFirst ? [2, 0, 1] : [0, 1, 2];
            for (const n of order) {
                named[n].release();
                await settleSwitch();
                if (n !== 2 && order[0] === 0 && kind !== 'different role') {
                    assert.deepEqual(follower.commits, ['B'], 'a stale response cannot recover the old revision');
                }
            }

            const expectedCommits = { 'changed type': ['B', 'B'], 'unchanged type': ['B'], 'different role': ['B', 'C'] };
            assert.deepEqual(follower.commits, expectedCommits[kind]);
            const count = expectedCommits[kind].length;
            assert.deepEqual(follower.effects, { clears: count, reconnects: count });
            const scope = { 'changed type': [14, 'vrm:/B-new.vrm'], 'unchanged type': [14, 'live2d:/B.model3.json'],
                'different role': [15, 'live2d:/C.model3.json'] };
            assert.deepEqual(follower.received.filter(event => event.type === 'neko:avatar-scope-committed')
                .map(event => [event.detail.revision, event.detail.modelKey]), [scope[kind]]);
        });
    }
}

for (const manualFirst of [false, true]) {
    for (const changed of [false, true]) {
        test('manual refresh shares committed lookup before or after recovery attaches (' + manualFirst + ', ' + changed + ')', async () => {
            windows.length = 0; queue.length = 0;
            const firstConfig = hold(), firstAchievement = hold(), named = hold();
            let attempts = 0, captures = 0;
            const cards = {
                A: { model_type: 'live2d', live2d: '/A.model3.json' },
                B: { model_type: 'live2d', live2d: '/B.model3.json' },
            };
            const follower = fixture('/chat_full', 'live2d', {
                cards, beforeFirstCharacterRead: () => firstConfig.promise,
                unlockAchievement: () => ++attempts === 1 ? firstAchievement.promise : undefined,
                readPageConfig: name => name === 'B' ? named.promise : undefined,
            });
            follower.window.__NEKO_MULTI_WINDOW__ = true;
            follower.window.cubism4Model = undefined;
            follower.window.avatarPortrait = { capture: async () => {
                captures++;
                return { dataUrl: injectedA, modelType: 'live2d' };
            } };
            await queueSwitch(follower, 'B', 'A', 11);
            await queueSwitch(follower, 'B', 'A', 12);
            firstConfig.release();
            await settleSwitch();
            assert.deepEqual(follower.commits, ['B']);

            if (!manualFirst) {
                firstAchievement.release();
                await settleSwitch();
            }
            const popup = follower.window.appChatAvatar.showPopup(null, { forceRefresh: true, showCard: false });
            await settleSwitch();
            if (manualFirst) {
                assert.deepEqual(follower.pageConfigReads, [], 'only the queued committed receipt can start the named read');
                firstAchievement.release();
                await settleSwitch();
            }
            assert.deepEqual(follower.pageConfigReads, ['B'], 'one in-flight read is shared by both callers');
            if (changed) cards.B = { model_type: 'vrm', vrm: '/manual.vrm' };
            named.release();
            await popup;
            await settleSwitch();
            assert.deepEqual(follower.commits, changed ? ['B', 'B'] : ['B']);
            assert.equal(captures, changed ? 0 : 1);
            assert.deepEqual(committedRevisions(follower), [12]);
            assert.deepEqual(follower.writes, []);
        });
    }
}

test('a stale refresh cannot change the next popup after a different role commits', async () => {
    windows.length = 0; queue.length = 0;
    const bRead = hold(), cRead = hold();
    const status = {textContent:''}, refresh = {disabled:false,addEventListener(){}};
    let captures = 0;
    const follower = fixture('/chat_full', 'live2d', {
        dom: {'chat-avatar-preview-status':status,chatAvatarPreviewRefreshButton:refresh},
        readPageConfig: name => (name === 'B' ? bRead : cRead).promise,
    });
    Object.assign(follower.window, {
        __NEKO_MULTI_WINDOW__:true,
        avatarPortrait: {capture: async () => { captures++; return {dataUrl:portraitA,modelType:'live2d'}; }},
    });
    await switchFollower(follower, 'B', 'A', 11);
    const retired = follower.window.appChatAvatar.showPopup(null, {forceRefresh:true});
    await settleSwitch();
    await switchFollower(follower, 'C', 'B', 12);
    follower.window.appChatAvatar.cancelModelPreviewCapture();
    const current = follower.window.appChatAvatar.showPopup(null, {forceRefresh:true});
    await settleSwitch();
    bRead.release();
    await retired;
    assert.equal(refresh.disabled, true);
    assert.match(status.textContent, /正在刷新/);
    assert.equal(captures, 0);
    cRead.release();
    await current;
    await settleSwitch();
    assert.equal(captures, 1);
    assert.equal(refresh.disabled, false);
    assert.match(status.textContent, /头像已更新/);
    assert.deepEqual(committedRevisions(follower), [12]);
});

test('a timed-out manual waiter does not cancel the shared recovery lookup', async () => {
    windows.length = 0; queue.length = 0;
    const firstConfig = hold(), named = hold();
    const transport = new AbortController(), popupWait = new AbortController();
    const deadlines = [transport.signal, popupWait.signal];
    let firstNamedSignal;
    const cards = {
        A: { model_type: 'live2d', live2d: '/A.model3.json' },
        B: { model_type: 'live2d', live2d: '/B.model3.json' },
    };
    const follower = fixture('/chat_full', 'live2d', {
        cards, beforeFirstCharacterRead: () => firstConfig.promise,
        readPageConfig(name, signal) {
            if (name !== 'B') return;
            // Model browser fetch: cancellation of the actual transport rejects its pending read.
            firstNamedSignal ??= signal;
            if (!signal) return named.promise;
            if (signal.aborted) return Promise.reject(signal.reason);
            return new Promise((resolve, reject) => {
                const abort = () => reject(signal.reason);
                signal.addEventListener('abort', abort, { once: true });
                named.promise.then(() => {
                    signal.removeEventListener('abort', abort);
                    resolve();
                });
            });
        },
    });
    Object.assign(follower.window, {
        __NEKO_MULTI_WINDOW__: true,
        cubism4Model: undefined,
        AbortSignal: { timeout() { return deadlines.shift() ?? new AbortController().signal; } },
    });
    await queueSwitch(follower, 'B', 'A', 11);
    await queueSwitch(follower, 'B', 'A', 12);
    firstConfig.release();
    await settleSwitch();
    const popup = follower.window.appChatAvatar.showPopup(null, { forceRefresh: true, showCard: false });
    await settleSwitch();
    popupWait.abort();
    await popup;
    assert.equal(firstNamedSignal, transport.signal);
    assert.equal(firstNamedSignal.aborted, false);
    assert.deepEqual(follower.pageConfigReads, ['B']);

    cards.B = { model_type: 'vrm', vrm: '/manual-timeout.vrm' };
    named.release();
    await settleSwitch();
    assert.deepEqual(follower.commits, ['B', 'B']);
    assert.deepEqual(committedRevisions(follower), [12]);
});

for (const replaceReceipt of [false, true]) {
    test('an active unstamped different-role switch fences older model recovery (' + replaceReceipt + ')', async () => {
        windows.length = 0; queue.length = 0;
        const firstConfig = hold(), differentConfig = hold(), named = hold();
        const cards = {
            A: { model_type: 'live2d', live2d: '/A.model3.json' },
            B: { model_type: 'live2d', live2d: '/B.model3.json' },
            C: { model_type: 'live2d', live2d: '/C.model3.json' },
        };
        const follower = fixture('/chat_full', 'live2d', {
            cards, beforeFirstCharacterRead: () => firstConfig.promise,
            onCharacterRead: n => n === 2 ? differentConfig.promise : undefined,
            readPageConfig: name => name === 'B' ? named.promise : undefined,
        });
        await queueSwitch(follower, 'B', 'A', 11);
        await queueSwitch(follower, 'B', 'A', 12);
        firstConfig.release();
        await settleSwitch();
        assert.deepEqual(follower.pageConfigReads, ['B']);

        cards.B = { model_type: 'vrm', vrm: '/must-not-replay.vrm' };
        if (replaceReceipt) {
            await queueSwitch(follower, 'B', 'B', 13);
            await settleSwitch();
        }
        // Unstamped C advances the switch attempt without yet touching the active name or revision.
        await queueSwitch(follower, 'C', 'B', 0);
        await settleSwitch();
        assert.equal(follower.window.appState.isSwitchingCatgirl, true);
        assert.equal(follower.window.lanlan_config.lanlan_name, 'B');
        assert.equal(follower.window.lanlan_config.switch_revision, replaceReceipt ? 13 : 12);
        named.release();
        await settleSwitch();
        assert.equal(follower.window.appState._pendingCatgirlSwitch, null, 'the delayed check cannot enqueue B');
        differentConfig.release();
        await settleSwitch();
        assert.deepEqual(follower.commits, ['B', 'C']);
        assert.deepEqual(follower.effects, { clears: 2, reconnects: 2 });
        assert.equal(follower.window.lanlan_config.lanlan_name, 'C');
    });
}

test('a late model type mismatch cannot reload a superseded pending role', async () => {
    windows.length = 0; queue.length = 0;
    const tail = hold(), lateConfig = hold();
    let achievements = 0, namedB = 0;
    const cards = {
        A: { model_type: 'live2d', live2d: '/A.model3.json' },
        B: { model_type: 'live2d', live2d: '/B.model3.json' },
        C: { model_type: 'live2d', live2d: '/C.model3.json' },
    };
    const follower = fixture('/chat_full', 'live2d', {
        cards, unlockAchievement: () => ++achievements === 1 ? tail.promise : undefined,
        readPageConfig: name => name === 'B' && ++namedB === 2 ? lateConfig.promise : undefined,
    });
    await queueSwitch(follower, 'B', 'A', 11);
    await settleSwitch();
    assert.deepEqual(committedRevisions(follower), [11]);

    cards.B = { model_type: 'vrm', vrm: '/changed.vrm' };
    await queueSwitch(follower, 'B', 'B', 12);
    tail.release();
    await settleSwitch();
    assert.deepEqual(follower.pageConfigReads, ['B', 'B']);
    await queueSwitch(follower, 'C', 'B', 13);
    await settleSwitch();
    lateConfig.release();
    await settleSwitch();

    assert.deepEqual(follower.commits, ['B', 'C']);
    assert.deepEqual(committedRevisions(follower), [11, 13]);
    assert.equal(follower.window.lanlan_config.lanlan_name, 'C');
});

// Unchanged control paths: do not apply same-target dedupe to a failed or forced
// attempt, or to a later receipt for another role.
for (const watchdog of [false, true]) {
    test('pending drain preserves required switch work (' + (watchdog ? 'watchdog' : 'finally') + ')', async () => {
        for (const next of ['force same target', 'retry failed target', 'different target']) {
            windows.length = 0; queue.length = 0;
            const firstConfig = hold(), commitTail = hold();
            const failed = next === 'retry failed target';
            let achievements = 0;
            const follower = fixture('/chat_full', 'live2d', {
                beforeFirstCharacterRead: async () => {
                    await firstConfig.promise;
                    if (failed) throw new Error('first character read failed');
                },
                unlockAchievement: watchdog && !failed
                    ? () => ++achievements === 1 ? commitTail.promise : undefined : undefined,
            });
            await queueSwitch(follower, 'B', 'A', 11);
            const target = next === 'different target' ? 'C' : 'B';
            if (next === 'force same target') {
                await follower.window.handleCatgirlSwitch(target, 'A', { forceReload: true, switchRevision: 12 });
                await queueSwitch(follower, 'B', 'A', 13); // A duplicate must not cancel an explicit same-target reload.
            } else {
                await queueSwitch(follower, target, 'A', 12);
            }
            if (watchdog && failed) {
                follower.runWatchdog();
            } else {
                firstConfig.release();
                await settleSwitch();
                if (watchdog) follower.runWatchdog();
            }
            firstConfig.release();
            commitTail.release();
            await settleSwitch();
            assert.deepEqual(follower.commits, failed ? ['B'] : ['B', target], next);
            assert.equal(follower.effects.reconnects, failed ? 1 : 2, next);
            assert.equal(follower.window.lanlan_config.lanlan_name, target, next);
            assert.deepEqual(committedRevisions(follower), [next === 'force same target' ? 13 : 12], next);
        }
    });
}

for (const repeat of [0, 11]) {
    test('an in-flight same-name duplicate with revision '+repeat+' does not replay', async () => {
        windows.length = 0; queue.length = 0;
        const firstConfig = hold(), type = 'vrm';
        const owner = fixture('/', type);
        const follower = fixture('/chat', type, {beforeFirstCharacterRead: () => firstConfig.promise});
        await follower.event({action:'avatar_updated',lanlan_name:'A',dataUrl:injectedA,modelType:type});
        await queueSwitch(follower, 'B', 'A', 11);
        await queueSwitch(follower, 'B', 'A', repeat);
        firstConfig.release();
        await settleSwitch();
        ownerCompletes(owner, 'B', 11, type);
        await flush();
        assert.equal(follower.dataUrl(), portraitA);
        assert.deepEqual(committedRevisions(follower), [11]);
        assert.deepEqual(follower.commits, ['B']);
    });
}

for (const [route, type] of [['/chat', 'vrm'], ['/chat_full', 'live2d']]) {
    for (const ownerFirst of [false, true]) {
        test(route+' preserves an uncached current portrait on a newer same-name receipt ('+(ownerFirst ? 'owner first' : 'follower first')+')', async () => {
            windows.length = 0; queue.length = 0;
            const owner = fixture('/', type);
            const follower = fixture(route, type);
            await follower.event({action:'avatar_updated',lanlan_name:'A',dataUrl:injectedA,modelType:type});
            await switchFollower(follower, 'B', 'A', 11);
            ownerCompletes(owner, 'B', 11, type);
            await flush();
            assert.equal(follower.dataUrl(), portraitA);
            assert.equal(owner.store.has('neko_avatar:B'), false);
            const late = {action:'avatar_updated',lanlan_name:'B',dataUrl:wrong,modelType:type,
                avatar_source:'pet',avatar_scope:{name:'B',revision:11,modelKey:follower.modelKey}};
            if (ownerFirst) {
                await queueSwitch(owner, 'B', 'B', 12);
                await flush(); // early owner publication must wait for follower acceptance
            }
            await queueSwitch(follower, 'B', 'B', 12);
            await follower.event(late);
            await flush();
            if (!ownerFirst) {
                assert.equal(follower.dataUrl(), '', 'do not relabel the rev11 image while owner still rev11');
                await queueSwitch(owner, 'B', 'B', 12);
                await flush();
            }
            assert.equal(follower.dataUrl(), portraitA, 'first usable model portrait after the same-name receipt');
            assert.deepEqual(committedRevisions(follower), [11, 12]);
            assert.deepEqual(follower.commits, ['B'], 'the same-name receipt must not reload the model');
            assert.deepEqual(owner.commits, [], 'the healthy Pet must not reload');
            await queueSwitch(follower, 'B', 'B', 12);
            await queueSwitch(follower, 'B', 'B', 0);
            await queueSwitch(follower, 'B', 'B', 11);
            await follower.event(late);
            await flush();
            assert.deepEqual(committedRevisions(follower), [11, 12], 'duplicates/stale/unstamped receipts publish nothing');
            assert.equal(follower.dataUrl(), portraitA);
            assert.deepEqual(follower.writes, []);
            assert.equal(owner.store.has('neko_avatar:B'), false);
        });
    }
}

function scopedRequests(route, name) {
    return queue.filter(item => item.from === route && item.action === 'request_avatar' && item.avatar_scope?.name === name);
}

for (const route of ['/chat', '/chat_full']) {
    test(route + ' retires a cold-start portrait from A storage and requests the exact uncached B scope', async () => {
        windows.length = 0; queue.length = 0;
        const owner = fixture('/', 'vrm');
        const follower = fixture(route, 'vrm', {fromStorage: true});
        // A starts with durable owner-written bytes. No avatar_updated or local capture after startup.
        assert.equal(follower.dataUrl(), portraitA);
        assert.equal(follower.store.has('neko_avatar:B'), false);
        await switchFollower(follower, 'B', 'A', 11);
        assert.equal(follower.dataUrl(), '', 'uncached B must never display the A storage portrait');
        assert.deepEqual(scopedRequests(route, 'B').map(packet => packet.avatar_scope.modelKey), ['vrm:/Shared.vrm']);
        await flush(); // Owner intentionally still A when the first B request is processed.
        ownerCompletes(owner, 'B', 11, 'vrm');
        await flush();
        assert.equal(follower.dataUrl(), portraitA, 'B can display the same model only after exact fresh owner proof');
        assert.equal(follower.store.has('neko_avatar:B'), false, 'followers must not persist owner replies');
        assert.deepEqual(follower.writes, []);
    });

    for (const [modelType, modelPath, card, pageConfig] of [
        ['vrm', '/user_vrm/N%20Alt.vrm', {model_type: 'vrm', vrm: 'N Alt.vrm'},
            {model_type: 'live3d', live3d_sub_type: 'vrm', model_path: '/user_vrm/N%20Alt.vrm'}],
        ['mmd', '/user_mmd/N.pmx', {model_type: 'live3d', live3d_sub_type: 'mmd', mmd: 'N.pmx'},
            {model_type: 'live3d', live3d_sub_type: 'mmd', model_path: '/user_mmd/N.pmx'}],
        ['live2d', '/workshop/42/N.model3.json', {model_type: 'live2d', live2d: 'N.model3.json'},
            {model_type: 'live2d', model_path: '/workshop/42/N.model3.json'}],
        ['pngtuber', '{"layeredMetadata":"","idleImage":"/static/N.png","talkingImage":"/static/N-talk.png"}',
            {model_type: 'pngtuber', pngtuber: {idle_image: 'N.png', talking_image: 'N-talk.png'}},
            {model_type: 'pngtuber', model_path: '/static/N.png', pngtuber: {idle_image: '/static/N.png', talking_image: '/static/N-talk.png'}}]
    ]) {
        test(route + ' uses the committed ' + modelType + ' identity across A/M → C/N → uncached D/N', async () => {
            windows.length = 0; queue.length = 0;
            const cards = {A: {model_type: 'vrm', vrm: '/Shared.vrm'}, C: card, D: card};
            const pageConfigs = Object.fromEntries(['C', 'D'].map(name => [name,
                {...pageConfig, success: true, lanlan_name: name}]));
            const follower = fixture(route, 'vrm', {cards, pageConfigs});
            await switchFollower(follower, 'C', 'A', 11);
            queue.length = 0;
            await switchFollower(follower, 'D', 'C', 12);
            const modelKey = modelType + ':' + modelPath;
            assert.deepEqual(scopedRequests(route, 'D').map(p => p.avatar_scope.modelKey), [modelKey]);
            const packet = {action:'avatar_updated', lanlan_name:'D', dataUrl:wrong, modelType, avatar_source:'pet',
                avatar_scope:{name:'D',revision:12,modelKey}};
            await follower.event({...packet, avatar_scope:{...packet.avatar_scope, modelKey:'vrm:/Shared.vrm'}});
            assert.equal(follower.dataUrl(), '', 'previous boot key must not accept a reply');
            await follower.event({...packet, avatar_scope:{...packet.avatar_scope, revision:11}});
            assert.equal(follower.dataUrl(), '', 'previous revision must not accept a reply');
            await follower.event({...packet, dataUrl:portraitA});
            assert.equal(follower.dataUrl(), portraitA);
            assert.deepEqual(follower.writes, []);
        });
    }
}

test('a delayed named model read cannot publish a superseded follower scope or delay chat commit', async () => {
    windows.length = 0; queue.length = 0;
    const slow = hold();
    const follower = fixture('/chat', 'vrm', {fromStorage:true, readPageConfig: name => name === 'B' ? slow.promise : null});
    await switchFollower(follower, 'B', 'A', 11);
    assert.equal(follower.dataUrl(), '');
    assert.equal(scopedRequests('/chat','B').length, 0, 'do not send the bootstrap key while B identity is pending');
    await switchFollower(follower, 'C', 'B', 12);
    assert.deepEqual(committedRevisions(follower), [12]);
    slow.release();
    await settleSwitch();
    assert.deepEqual(committedRevisions(follower), [12], 'late B must not supersede C');
    assert.equal(scopedRequests('/chat','B').length, 0);
    assert.deepEqual(follower.pageConfigReads, ['B', 'C']);
});

test('a latest same-name receipt starts a fresh lookup while the previous one is pending', async () => {
    windows.length = 0; queue.length = 0;
    const slow = hold();
    let reads = 0;
    const follower = fixture('/chat', 'vrm', {readPageConfig: () => ++reads === 1 ? slow.promise : null});
    await switchFollower(follower, 'B', 'A', 11);
    await queueSwitch(follower, 'B', 'B', 12);
    await settleSwitch();
    assert.deepEqual(committedRevisions(follower), [12]);
    assert.deepEqual(follower.commits, ['B'], 'a newer same-name receipt is not a chat reload');
    slow.release();
    await settleSwitch();
    assert.deepEqual(committedRevisions(follower), [12]);
    assert.deepEqual(follower.pageConfigReads, ['B', 'B']);
});

test('unverified named model never falls back to the prior boot path; a verified target cache avoids a request', async () => {
    windows.length = 0; queue.length = 0;
    const follower = fixture('/chat_full', 'vrm', {fromStorage:true, pageConfigs: {
        B: {success:true, lanlan_name:'A', model_type:'vrm', model_path:'/Shared.vrm'}
    }});
    follower.store.set('neko_avatar:C',JSON.stringify({
        dataUrl:wrong, modelType:'vrm', cacheKey:'vrm:/Shared.vrm',
    }));
    await switchFollower(follower,'B','A',11);
    assert.equal(follower.dataUrl(), '');
    assert.equal(scopedRequests('/chat_full','B').length, 0);
    await switchFollower(follower,'C','B',12);
    assert.equal(follower.dataUrl(),wrong);
    assert.equal(scopedRequests('/chat_full','C').length, 0);
    assert.deepEqual(follower.writes, []);
});

test('legacy unstamped follower switches still discard the old role and accept the named legacy portrait', async () => {
    windows.length = 0; queue.length = 0;
    const follower = fixture('/chat', 'vrm', {fromStorage:true});
    await switchFollower(follower,'B','A',0);
    assert.equal(follower.dataUrl(),'');
    assert.equal(scopedRequests('/chat','B').length,0);
    await follower.event({action:'avatar_updated', lanlan_name:'B', dataUrl:wrong, modelType:'vrm'});
    assert.equal(follower.dataUrl(),wrong);
    assert.deepEqual(follower.writes,[]);
});


for (const route of ['/chat', '/chat_full']) {
    test(route + ': tray reload recovers the cached Pet portrait after chat identity is ready', async () => {
        windows.length = 0; queue.length = 0;
        const pet = fixture('/', 'live2d', { realAvatarRelay: true });
        const config = hold();
        const follower = fixture(route, 'live2d', { realAvatarRelay: true, pageConfigReady: config.promise });
        const chat = follower.window;
        const messages = [];
        chat.reactChatWindowHost = {
            getState: () => ({ messages }),
            appendMessage: message => messages.push(message),
            updateMessage: (id, patch) => Object.assign(messages.find(m => m.id === id), patch),
        };
        vm.runInContext(flatDomainScript('static/app/app-chat-adapter.js'), follower.ctx);

        // The config event precedes the asynchronous current-character check. Pet has
        // a valid cached image, so loading the same model won't publish another one.
        chat.dispatchEvent({ type: 'neko:config-injected', detail: { lanlan_name: 'A' } });
        await flush();
        assert.equal(follower.dataUrl(), '');
        Object.assign(chat.lanlan_config, pet.window.lanlan_config);
        config.release(true);
        await config.promise;
        assert.deepEqual(queue.filter(m => m.action === 'request_avatar').map(m => m.lanlan_name), ['A']);
        chat.createAssistantBubble('first', { turnId: 'first', status: 'sent' });
        await flush();
        chat.createAssistantBubble('second', { turnId: 'second', status: 'sent' });
        assert.deepEqual(messages.map(m => m.avatarUrl), [portraitA, portraitA]);
        assert.deepEqual(follower.writes, []);
    });

    for (const scenario of ['portrait already received', 'newer character switch']) {
        test(route + ': skip the delayed startup avatar request after ' + scenario, async () => {
            windows.length = 0; queue.length = 0;
            const config = hold();
            const follower = fixture(route, 'live2d', { realAvatarRelay: true, pageConfigReady: config.promise });
            const chat = follower.window;
            chat.lanlan_config.lanlan_name = 'A';
            if (scenario === 'portrait already received') {
                chat.appChatAvatar.setExternalAvatar(injectedA, 'live2d');
            } else {
                chat.appState._switchAttemptCounter = 1;
            }
            config.release(true);
            await config.promise;
            assert.equal(queue.some(m => m.action === 'request_avatar'), false);
        });
    }

    test(route + ': follower refresh shows its result locally without relaying it back to Pet', async () => {
        windows.length = 0; queue.length = 0;
        const pet = fixture('/', 'live2d', {realAvatarRelay: true});
        const follower = fixture(route, 'live2d', {realAvatarRelay: true});
        await flush();
        const petBefore = pet.store.get('neko_avatar:A');
        assert.equal(pet.dataUrl(), portraitA);
        follower.window.avatarPortrait = {capture: async () => ({dataUrl: wrong, modelType: 'live2d'})};
        const writeCount = pet.writes.length;
        const postCount = pet.requests.length;
        await follower.window.appChatAvatar.showPopup(null, {forceRefresh: true, showCard: false});
        assert.equal(follower.dataUrl(), wrong, 'display still consumes the follower capture');
        assert.deepEqual(follower.writes, []);
        await flush();
        assert.equal(pet.store.get('neko_avatar:A'), petBefore);
        assert.equal(pet.dataUrl(), portraitA);
        assert.equal(pet.writes.length, writeCount);
        assert.equal(pet.requests.length, postCount);

        // Pet-owned captures must still be forwarded through the same bridge.
        pet.window.avatarPortrait = {capture: async () => ({dataUrl: injectedA, modelType: 'live2d'})};
        await pet.window.appChatAvatar.showPopup(null, {forceRefresh: true, showCard: false});
        await flush();
        assert.equal(JSON.parse(pet.store.get('neko_avatar:A')).dataUrl, injectedA);
        assert.equal(follower.dataUrl(), injectedA);
    });
}

for (const route of ['/chat', '/chat_full']) {
    for (const responseTiming of ['during failed C', 'after failed C']) {
        test(route + ' restores the pending B portrait after rollback (' + responseTiming + ')', async () => {
            windows.length = 0; queue.length = 0;
            const pendingB = hold(), pendingC = hold();
            let bReads = 0;
            const follower = fixture(route, 'live2d', {
                onCharacterRead: async index => {
                    if (index === 2) {
                        await pendingC.promise;
                        throw Error('controlled /api/characters failure for C');
                    }
                },
                readPageConfig: name => name === 'B' && ++bReads === 1 ? pendingB.promise : undefined,
            });
            follower.store.set('neko_avatar:B', JSON.stringify({
                dataUrl: portraitA, modelType: 'live2d', cacheKey: 'live2d:/Shared.model3.json',
            }));
            await queueSwitch(follower, 'B', 'A', 11);
            await settleSwitch();
            assert.equal(follower.window.lanlan_config.lanlan_name, 'B');
            assert.deepEqual(follower.commits, ['B']);
            await queueSwitch(follower, 'C', 'B', 12);
            await settleSwitch();
            assert.equal(follower.window.appState.isSwitchingCatgirl, true);
            assert.equal(follower.window.lanlan_config.switch_revision, 12);
            if (responseTiming === 'during failed C') {
                pendingB.release();
                await settleSwitch();
                assert.equal(follower.window.appState.isSwitchingCatgirl, true);
            }
            pendingC.release();
            await settleSwitch();
            if (responseTiming === 'after failed C') {
                pendingB.release();
                await settleSwitch();
            }
            assert.equal(follower.window.lanlan_config.lanlan_name, 'B');
            assert.equal(follower.window.lanlan_config.switch_revision, 11);
            assert.equal(follower.window.appState._latestCatgirlSwitchRevision, 12);
            assert.equal(follower.dataUrl(), portraitA, 'B portrait must be restored');
            assert.deepEqual(follower.commits, ['B']);
            assert.deepEqual(follower.effects, {clears:1,reconnects:1});
            assert.equal(bReads, responseTiming === 'during failed C' ? 2 : 1);
            assert.deepEqual(committedRevisions(follower), [11]);
            assert.deepEqual(follower.writes, []);
        });
    }
}

for (const route of ['/chat', '/chat_full']) {
    for (const firstReadBeforeRollback of [false, true]) {
        for (const typeChanged of [false, true]) {
            test(route + ' cold refresh can retry after rollback (' + firstReadBeforeRollback + ', ' + typeChanged + ')', async () => {
                windows.length = 0; queue.length = 0;
                const named = hold(), roster = hold();
                let aReads = 0, captures = 0;
                const cards = {
                    A: {model_type: 'live2d', live2d: '/A.model3.json'},
                    B: {model_type: 'live2d', live2d: '/B.model3.json'},
                };
                const follower = fixture(route, 'live2d', {
                    cards,
                    beforeFirstCharacterRead: async () => {
                        await roster.promise;
                        throw Error('controlled B roster failure');
                    },
                    readPageConfig: name => name === 'A' && ++aReads === 1 ? named.promise : undefined,
                });
                const {window} = follower;
                delete window.lanlan_config.switch_revision;
                delete window.cubism4Model;
                window.__NEKO_MULTI_WINDOW__ = true;
                window.avatarPortrait = {capture: async () => {
                    captures++;
                    return {dataUrl: portraitA, modelType: typeChanged ? 'vrm' : 'live2d'};
                }};
                const refresh = () => window.appChatAvatar.showPopup(null, {forceRefresh: true, showCard: false});
                const interrupted = refresh();
                await settleSwitch();
                assert.deepEqual(follower.pageConfigReads, ['A']);

                await queueSwitch(follower, 'B', 'A', 11);
                await settleSwitch();
                assert.equal(window.appState.isSwitchingCatgirl, true);
                assert.equal(window.lanlan_config.switch_revision, 11);
                if (typeChanged) cards.A = {model_type: 'vrm', vrm: '/A-updated.vrm'};
                if (firstReadBeforeRollback) {
                    named.release();
                    await settleSwitch();
                    assert.equal(window.lanlan_config.model_type, 'live2d');
                    assert.equal(captures, 0);
                }
                roster.release();
                await settleSwitch();
                assert.equal(window.lanlan_config.lanlan_name, 'A');
                assert.equal(window.lanlan_config.switch_revision, 0);
                if (!firstReadBeforeRollback) named.release();
                await interrupted;
                await settleSwitch();
                assert.equal(captures, 0, 'a capture started under the interrupted attempt must not revive');
                await refresh();
                assert.equal(captures, 1, 'manual retry should request a capture of the restored role');
                assert.equal(follower.dataUrl(), portraitA);
                assert.equal(window.appChatAvatar.getCachedPreview()?.cacheKey,
                    typeChanged ? 'vrm:/A-updated.vrm' : 'live2d:/A.model3.json');
                assert.equal(window.appState._latestCatgirlSwitchRevision, 11);
                assert.deepEqual(committedRevisions(follower), []);
                assert.deepEqual(follower.commits, []);
                assert.deepEqual(follower.effects, {clears: 0, reconnects: 0});
                assert.deepEqual(follower.writes, []);
                assert.equal(aReads, firstReadBeforeRollback ? 2 : 1);
            });
        }
    }
}

for (const route of ['/chat', '/chat_full']) {
    for (const outcome of ['failure', 'watchdog', 'new attempt']) {
        test(route + ' cold first refresh after rollback (' + outcome + ')', async () => {
            windows.length = 0; queue.length = 0;
            const failedRoster = hold(), nextRoster = hold(), named = hold();
            let captures = 0;
            const cards = {
                A: {model_type: 'live2d', live2d: '/A.model3.json'},
                B: {model_type: 'live2d', live2d: '/B.model3.json'},
                C: {model_type: 'live2d', live2d: '/C.model3.json'},
            };
            const follower = fixture(route, 'live2d', {
                cards,
                beforeFirstCharacterRead: async () => {
                    await failedRoster.promise;
                    throw Error('controlled B roster failure');
                },
                onCharacterRead: index => index === 2 ? nextRoster.promise : undefined,
                readPageConfig: name => name === 'A' ? named.promise : undefined,
            });
            const {window} = follower;
            delete window.lanlan_config.switch_revision;
            delete window.cubism4Model;
            window.__NEKO_MULTI_WINDOW__ = true;
            window.avatarPortrait = {capture: async () => {
                captures++;
                return {dataUrl: portraitA, modelType: 'vrm'};
            }};
            await queueSwitch(follower, 'B', 'A', 11);
            await settleSwitch();
            assert.equal(window.appState.isSwitchingCatgirl, true);
            if (outcome === 'watchdog') follower.runWatchdog();
            failedRoster.release();
            await settleSwitch();
            assert.equal(window.appState.isSwitchingCatgirl, false);
            assert.equal(window.lanlan_config.lanlan_name, 'A');
            assert.equal(window.lanlan_config.switch_revision, 0);
            assert.deepEqual(follower.pageConfigReads, [], 'no refresh or lookup ran before rollback');

            cards.A = {model_type: 'live3d', live3d_sub_type: 'vrm', vrm: '/A-restored.vrm'};
            const popup = window.appChatAvatar.showPopup(null, {forceRefresh: true, showCard: false});
            await settleSwitch();
            assert.deepEqual(follower.pageConfigReads, ['A']);
            if (outcome === 'new attempt') {
                await queueSwitch(follower, 'C', 'A', 0);
                await settleSwitch();
                assert.equal(window.appState.isSwitchingCatgirl, true);
                assert.equal(window.lanlan_config.switch_revision, 0, 'an unstamped takeover does not advance the page revision');
                assert.equal(window.lanlan_config.lanlan_name, 'A', 'the old lookup resolves before the target changes');
            }
            named.release();
            await popup;
            await settleSwitch();

            if (outcome === 'new attempt') {
                assert.equal(captures, 0);
                assert.equal(window.lanlan_config.model_type, 'live2d', 'the old lookup cannot change the newer attempt');
                assert.equal(follower.dataUrl(), '');
                nextRoster.release();
                await settleSwitch();
                assert.equal(window.lanlan_config.lanlan_name, 'C');
                assert.deepEqual(follower.commits, ['C']);
                assert.deepEqual(follower.effects, {clears: 1, reconnects: 1});
            } else {
                assert.equal(captures, 1, 'the first refresh of the restored role should capture once');
                assert.equal(follower.dataUrl(), portraitA);
                assert.equal(window.appChatAvatar.getCachedPreview()?.cacheKey, 'vrm:/A-restored.vrm');
                assert.deepEqual(follower.commits, []);
                assert.deepEqual(follower.effects, {clears: 0, reconnects: 0});
            }
            assert.equal(window.appState._latestCatgirlSwitchRevision, 11);
            assert.deepEqual(committedRevisions(follower), []);
            assert.deepEqual(follower.writes, []);
        });
    }
}

for (const route of ['/chat', '/chat_full']) {
    test(route + ' can refresh after the first committed lookup learns a different model type', async () => {
        windows.length = 0; queue.length = 0;
        const named = hold();
        let captures = 0;
        const cards = {
            A: {model_type:'live2d',live2d:'/Shared.model3.json'},
            B: {model_type:'live2d',live2d:'/Shared.model3.json'},
        };
        const follower = fixture(route, 'live2d', {
            cards, readPageConfig: name => name === 'B' ? named.promise : undefined,
        });
        follower.window.__NEKO_MULTI_WINDOW__ = true;
        follower.window.avatarPortrait = {capture: async () => {
            captures++;
            return {dataUrl:portraitA, modelType:'vrm'};
        }};
        await queueSwitch(follower, 'B', 'A', 11);
        await settleSwitch();
        assert.deepEqual(follower.commits, ['B']);
        assert.equal(follower.window.lanlan_config.model_type, 'live2d');
        cards.B = {model_type:'live3d',live3d_sub_type:'vrm',vrm:'/B-verified.vrm'};
        await queueSwitch(follower, 'B', 'B', 11);
        const popup = follower.window.appChatAvatar.showPopup(null, {forceRefresh:true,showCard:false});
        await settleSwitch();
        named.release();
        await popup;
        await settleSwitch();
        assert.equal(captures, 1, 'the real popup refresh must start the matching capture');
        assert.deepEqual(follower.commits, ['B']);
        assert.deepEqual(follower.effects, {clears:1,reconnects:1});
        assert.deepEqual(follower.pageConfigReads, ['B']);
        assert.equal(follower.window.appChatAvatar.getCurrentAvatarModelType(), 'vrm');
        assert.equal(follower.dataUrl(), portraitA);
        assert.deepEqual(follower.received.filter(e => e.type === 'neko:avatar-scope-committed')
            .map(e => [e.detail.revision, e.detail.modelKey]), [[11,'vrm:/B-verified.vrm']]);
        assert.deepEqual(follower.writes, []);
    });
}

test('restoring a committed B only adopts its new avatar type after a newer switch fails', async () => {
    windows.length = 0; queue.length = 0;
    const bCommitTail = hold(), bLookup = hold(), cRead = hold();
    let achievements = 0, bReads = 0;
    const cards = {
        A: {model_type:'live2d',live2d:'/Shared.model3.json'},
        B: {model_type:'live2d',live2d:'/Shared.model3.json'},
        C: {model_type:'live2d',live2d:'/C.model3.json'},
    };
    const follower = fixture('/chat_full', 'live2d', {
        cards,
        unlockAchievement: () => ++achievements === 1 ? bCommitTail.promise : undefined,
        readPageConfig: name => name === 'B' && ++bReads === 2 ? bLookup.promise : undefined,
        onCharacterRead: async i => {
            if (i === 2) {
                await cRead.promise;
                throw Error('controlled failure in C');
            }
        },
    });
    await queueSwitch(follower, 'B', 'A', 11);
    await settleSwitch();
    assert.deepEqual(committedRevisions(follower), [11]);
    await queueSwitch(follower, 'B', 'B', 12);
    bCommitTail.release();
    await settleSwitch();
    assert.equal(bReads, 2);
    await queueSwitch(follower, 'C', 'B', 13);
    await settleSwitch();
    cards.B = {model_type:'vrm',vrm:'/B-new-type.vrm'};
    bLookup.release();
    await settleSwitch();
    assert.equal(follower.window.lanlan_config.model_type, 'live2d', 'B cannot take over while C is pending');
    cRead.release();
    await settleSwitch();

    assert.deepEqual(follower.commits, ['B']);
    assert.deepEqual(follower.effects, {clears:1,reconnects:1});
    assert.equal(follower.window.lanlan_config.switch_revision, 12);
    assert.equal(follower.window.appState._latestCatgirlSwitchRevision, 13);
    assert.equal(follower.window.appChatAvatar.getCurrentAvatarModelType(), 'vrm');
    assert.equal(bReads, 3);
    assert.deepEqual(follower.received.filter(e => e.type === 'neko:avatar-scope-committed')
        .map(e => [e.detail.revision, e.detail.modelKey]), [[11,'live2d:/Shared.model3.json'], [12,'vrm:/B-new-type.vrm']]);
});

for (const route of ['/chat', '/chat_full']) {
    test(route + ' does not let a manual preview claim an optimistic role', async () => {
        windows.length = 0; queue.length = 0;
        const firstB = hold(), pendingC = hold();
        let bReads = 0, captures = 0;
        const follower = fixture(route, 'live2d', {
            beforeConnection: n => n === 2 ? pendingC.promise : undefined,
            readPageConfig: name => name === 'B' && ++bReads === 1 ? firstB.promise : undefined,
        });
        follower.store.set('neko_avatar:B', JSON.stringify({
            dataUrl: portraitA, modelType: 'live2d', cacheKey: 'live2d:/Shared.model3.json',
        }));
        const connect = follower.window.connectWebSocket;
        follower.window.connectWebSocket = () => {
            if (follower.window.lanlan_config.lanlan_name === 'C') throw Error('controlled connection failure');
            connect();
        };
        Object.assign(follower.window, {
            __NEKO_MULTI_WINDOW__: true,
            avatarPortrait: {capture: async () => { captures++; return {dataUrl: wrong, modelType: 'live2d'}; }},
        });
        await queueSwitch(follower, 'B', 'A', 11);
        await settleSwitch();
        await queueSwitch(follower, 'C', 'B', 12);
        await settleSwitch();
        assert.equal(follower.window.lanlan_config.lanlan_name, 'C');
        assert.equal(follower.window.appState.isSwitchingCatgirl, true);
        const popup = follower.window.appChatAvatar.showPopup(null, {forceRefresh: true});
        await settleSwitch();
        const during = {reads: [...follower.pageConfigReads], scopes: committedRevisions(follower), captures};
        firstB.release();
        await settleSwitch();
        pendingC.release();
        await popup;
        await settleSwitch();
        assert.equal(follower.window.lanlan_config.lanlan_name, 'B');
        assert.deepEqual(follower.commits, ['B']);
        assert.deepEqual(during, {reads: ['B'], scopes: [], captures: 0});
        assert.equal(follower.dataUrl(), portraitA);
        assert.deepEqual(committedRevisions(follower), [11]);
    });

    test(route + ' restores a legacy role lookup without promoting the inherited page revision', async () => {
        windows.length = 0; queue.length = 0;
        const firstC = hold(), pendingD = hold();
        let cReads = 0;
        const cards = Object.fromEntries(['A','B','C','D'].map(n => [n, {model_type:'live2d',live2d:'/' + n + '.model3.json'}]));
        const follower = fixture(route, 'live2d', {
            cards,
            onCharacterRead: async n => {
                if (n === 3) { await pendingD.promise; throw Error('controlled D roster failure'); }
            },
            readPageConfig: name => name === 'C' && ++cReads === 1 ? firstC.promise : undefined,
        });
        follower.store.set('neko_avatar:C', JSON.stringify({
            dataUrl: portraitA, modelType: 'live2d', cacheKey: 'live2d:/C.model3.json',
        }));
        await switchFollower(follower, 'B', 'A', 11);
        await switchFollower(follower, 'C', 'B', 0);
        await queueSwitch(follower, 'D', 'C', 12);
        await settleSwitch();
        firstC.release();
        await settleSwitch();
        pendingD.release();
        await settleSwitch();
        assert.equal(follower.window.lanlan_config.lanlan_name, 'C');
        assert.equal(follower.window.lanlan_config.switch_revision, 11);
        assert.equal(follower.window.appState._latestCatgirlSwitchRevision, 12);
        assert.deepEqual(follower.commits, ['B','C']);
        assert.equal(follower.dataUrl(), portraitA);
        assert.equal(cReads, 2);
        assert.deepEqual(committedRevisions(follower), [11], 'only B has a genuinely stamped receipt');
    });

    test(route + ' shares a legacy named lookup with the popup without publishing a stamped scope', async () => {
        windows.length = 0; queue.length = 0;
        const named = hold();
        let captures = 0;
        const cards = {
            A: {model_type:'live2d',live2d:'/A.model3.json'},
            B: {model_type:'live2d',live2d:'/B.model3.json'},
        };
        const follower = fixture(route, 'live2d', {cards, readPageConfig: () => named.promise});
        Object.assign(follower.window, {
            __NEKO_MULTI_WINDOW__: true,
            avatarPortrait: {capture: async () => { captures++; return {dataUrl: portraitA, modelType:'live2d'}; }},
        });
        await switchFollower(follower, 'B', 'A', 0);
        assert.equal(follower.window.lanlan_config.switch_revision, 10);
        const popup = follower.window.appChatAvatar.showPopup(null, {forceRefresh:true});
        await settleSwitch();
        named.release();
        await popup;
        await settleSwitch();
        assert.equal(captures, 1);
        assert.equal(follower.dataUrl(), portraitA);
        assert.equal(follower.window.appChatAvatar.getCurrentAvatarModelType(), 'live2d');
        assert.deepEqual(follower.pageConfigReads, ['B']);
        assert.deepEqual(follower.effects, {clears:1,reconnects:1});
        assert.deepEqual(committedRevisions(follower), []);
    });

    test(route + ' leaves a stable popup state when a failed role switch invalidates manual refresh', async () => {
        windows.length = 0; queue.length = 0;
        const firstB = hold(), pendingC = hold();
        const status = {textContent:''}, refresh = {disabled:false,addEventListener(){}};
        let captures = 0;
        const follower = fixture(route, 'live2d', {
            dom: {'chat-avatar-preview-status':status,chatAvatarPreviewRefreshButton:refresh},
            readPageConfig: name => name === 'B' ? firstB.promise : undefined,
            onCharacterRead: async n => {
                if (n === 2) { await pendingC.promise; throw Error('controlled C roster failure'); }
            },
        });
        Object.assign(follower.window, {
            __NEKO_MULTI_WINDOW__:true,
            avatarPortrait: {capture: async () => { captures++; return {dataUrl:wrong,modelType:'live2d'}; }},
        });
        await switchFollower(follower, 'B', 'A', 11);
        const popup = follower.window.appChatAvatar.showPopup(null, {forceRefresh:true});
        await settleSwitch();
        assert.match(status.textContent, /正在刷新/);
        assert.equal(refresh.disabled, true);
        await queueSwitch(follower, 'C', 'B', 0);
        await settleSwitch();
        pendingC.release();
        await settleSwitch();
        firstB.release();
        await popup;
        await settleSwitch();
        assert.equal(follower.window.lanlan_config.lanlan_name, 'B');
        assert.equal(captures, 0);
        assert.equal(refresh.disabled, false);
        assert.doesNotMatch(status.textContent, /正在刷新/);
        assert.ok(status.textContent, 'end with actionable popup feedback');
    });
}

for (const route of ['/chat', '/chat_full']) {
    test(route + ' releases stale popup feedback when a newer same-role receipt wins during capture', async () => {
        windows.length = 0; queue.length = 0;
        const oldFrame = hold();
        const status = {textContent:''}, refresh = {disabled:false,addEventListener(){}};
        let captures = 0;
        const follower = fixture(route,'live2d',{
            dom: {'chat-avatar-preview-status':status,chatAvatarPreviewRefreshButton:refresh},
        });
        Object.assign(follower.window,{
            __NEKO_MULTI_WINDOW__:true,
            avatarPortrait:{capture:async () => {
                captures++;
                await oldFrame.promise;
                return {dataUrl:wrong,modelType:'live2d'};
            }},
        });
        await switchFollower(follower,'B','A',11);
        const popup = follower.window.appChatAvatar.showPopup(null,{forceRefresh:true});
        await settleSwitch();
        assert.equal(captures,1,'capture is already running, not waiting for a named read');
        assert.equal(refresh.disabled,true);
        assert.match(status.textContent,/正在刷新/);
        await queueSwitch(follower,'B','B',12);
        await settleSwitch();
        oldFrame.release();
        await popup;
        await settleSwitch();
        assert.equal(follower.window.lanlan_config.switch_revision,12);
        assert.deepEqual(follower.commits,['B']);
        assert.deepEqual(follower.effects,{clears:1,reconnects:1});
        assert.equal(follower.dataUrl(),'','never show the stale image');
        assert.equal(refresh.disabled,false);
        assert.match(status.textContent,/生成当前模型头像/);
    });

    for (const [label, bRevision, inheritedRevision] of [
        ['stamped B', 11, 10], ['legacy B', 0, 10], ['legacy B from cold start', 0, undefined],
    ]) {
        for (const outcome of ['failure', 'success']) {
            test(route + ' retains the committed B lookup while a prequeued C wins or rolls back (' + label + ', ' + outcome + ')', async () => {
                windows.length = 0; queue.length = 0;
                const bRoster = hold(), cRoster = hold();
                const follower = fixture(route,'live2d',{
                    beforeFirstCharacterRead:() => bRoster.promise,
                    onCharacterRead:async n => {
                        if (n === 2) {
                            await cRoster.promise;
                            if (outcome === 'failure') throw Error('controlled C failure');
                        }
                    },
                });
                follower.window.cubism4Model = undefined;
                if (inheritedRevision === undefined) delete follower.window.lanlan_config.switch_revision;
                follower.store.set('neko_avatar:B',JSON.stringify({
                    dataUrl:portraitA,modelType:'live2d',cacheKey:'live2d:/Shared.model3.json',
                }));
                follower.store.set('neko_avatar:C',JSON.stringify({
                    dataUrl:wrong,modelType:'live2d',cacheKey:'live2d:/Shared.model3.json',
                }));
                await queueSwitch(follower,'B','A',bRevision);
                await settleSwitch();
                await queueSwitch(follower,'C','B',12);
                await settleSwitch();
                assert.equal(follower.window.lanlan_config.switch_revision,12);
                bRoster.release();
                await settleSwitch();
                assert.deepEqual(follower.commits,['B']);
                assert.equal(follower.window.appState.isSwitchingCatgirl,true);
                assert.deepEqual(follower.pageConfigReads,[],'do not look up B under a newer optimistic stamp');
                assert.deepEqual(committedRevisions(follower),[],'do not publish B using the newer page stamp');
                cRoster.release();
                await settleSwitch();
                assert.equal(follower.window.appState._latestCatgirlSwitchRevision,12);
                const failed = outcome === 'failure';
                const name = failed ? 'B' : 'C';
                assert.equal(follower.window.lanlan_config.lanlan_name,name);
                const committedB = bRevision || (inheritedRevision ?? 0);
                assert.equal(follower.window.lanlan_config.switch_revision, failed ? committedB : 12);
                assert.deepEqual(follower.commits,failed ? ['B'] : ['B','C']);
                assert.equal(follower.dataUrl(),failed ? portraitA : wrong);
                assert.deepEqual(follower.pageConfigReads,[name]);
                const scopes = failed ? (bRevision ? [bRevision] : []) : [12];
                assert.deepEqual(committedRevisions(follower), scopes);
                let captures = 0;
                Object.assign(follower.window, {
                    __NEKO_MULTI_WINDOW__: true,
                    avatarPortrait: { capture: async () => {
                        captures++;
                        return {dataUrl: injectedA, modelType: 'live2d'};
                    }},
                });
                await follower.window.appChatAvatar.showPopup(null, {forceRefresh: true, showCard: false});
                assert.equal(captures, 1, 'refresh must be available for the role that actually committed');
                assert.equal(follower.dataUrl(), injectedA);
                assert.deepEqual(committedRevisions(follower), scopes, 'manual refresh cannot invent a stamped scope');
                assert.deepEqual(follower.writes,[]);
            });
        }
    }
}

for (const route of ['/chat', '/chat_full']) {
    test(route + ' settles the owned manual crop feedback if the role advances during image measurement', async () => {
        windows.length = 0; queue.length = 0;
        const measurement = hold();
        const status = {textContent:''}, refresh = {disabled:false,addEventListener(){}};
        let measuring = false;
        const follower = fixture(route,'live2d',{
            dom: {'chat-avatar-preview-status':status,chatAvatarPreviewRefreshButton:refresh},
            Image: class {
                constructor() { this.naturalWidth = 1200; this.naturalHeight = 1200; }
                set src(_url) { measuring = true; measurement.promise.then(() => this.onload()); }
            },
        });
        follower.window.avatarPortrait = {capture:async () => ({
            dataUrl:wrong,sourceDataUrl:wrong,modelType:'live2d'
        })};
        await switchFollower(follower,'B','A',11);
        const popup = follower.window.appChatAvatar.showPopup(null,{forceRefresh:true,manualCrop:true});
        await settleSwitch();
        assert.equal(measuring,true);
        assert.equal(refresh.disabled,true,'do not advertise a cropper while the image is still being measured');
        assert.match(status.textContent,/正在刷新/);
        await queueSwitch(follower,'B','B',12);
        await settleSwitch();
        measurement.release();
        await popup;
        assert.equal(follower.window.lanlan_config.switch_revision,12);
        assert.equal(follower.dataUrl(),'');
        assert.equal(refresh.disabled,false);
        assert.match(status.textContent,/生成当前模型头像/);
        assert.deepEqual(follower.effects,{clears:1,reconnects:1});
    });
}

test('an old crop measurement cannot settle a newer popup capture', async () => {
    windows.length = 0; queue.length = 0;
    const measurement = hold(), currentFrame = hold();
    const status = {textContent:''}, refresh = {disabled:false,addEventListener(){}};
    let measuring = false, count = 0;
    const follower = fixture('/chat_full','live2d',{
        dom: {'chat-avatar-preview-status':status,chatAvatarPreviewRefreshButton:refresh},
        Image: class {
            constructor() { this.naturalWidth = 1200; this.naturalHeight = 1200; }
            set src(_url) { measuring = true; measurement.promise.then(() => this.onload()); }
        },
    });
    follower.window.avatarPortrait = {capture:async () => {
        if (++count === 1) return {dataUrl:wrong,sourceDataUrl:wrong,modelType:'live2d'};
        await currentFrame.promise;
        return {dataUrl:portraitA,modelType:'live2d'};
    }};
    await switchFollower(follower,'B','A',11);
    const old = follower.window.appChatAvatar.showPopup(null,{forceRefresh:true,manualCrop:true});
    await settleSwitch();
    assert.equal(measuring,true);
    await queueSwitch(follower,'B','B',12);
    await settleSwitch();
    follower.window.appChatAvatar.cancelModelPreviewCapture();
    const now = follower.window.appChatAvatar.showPopup(null,{forceRefresh:true});
    await settleSwitch();
    measurement.release();
    await old;
    assert.equal(refresh.disabled,true);
    assert.match(status.textContent,/正在刷新/);
    currentFrame.release();
    await now;
    assert.equal(refresh.disabled,false);
    assert.match(status.textContent,/头像已更新/);
    assert.equal(follower.dataUrl(),portraitA);
    assert.deepEqual(follower.writes,[]);
});

for (const route of ['/chat', '/chat_full']) {
    for (const outcome of ['missing after rollback', 'retained after rollback', 'C commits', 'Pet moved']) {
        test(route + ' requests only a missing exact portrait after rollback: ' + outcome, async () => {
            windows.length = 0; queue.length = 0;
            const rosterC = hold();
            const owner = fixture('/', 'live2d');
            const follower = fixture(route, 'live2d', {
                onCharacterRead: async read => {
                    if (read !== 2) return;
                    await rosterC.promise;
                    if (outcome !== 'C commits') throw new Error('C roster failed');
                },
            });
            await switchFollower(follower, 'B', 'A', 11);
            const scope = {name: 'B', revision: 11, modelKey: follower.modelKey};
            assert.deepEqual(committedRevisions(follower), [11]);
            assert.deepEqual(follower.pageConfigReads, ['B']);
            assert.deepEqual(scopedRequests(route, 'B').map(item => ({...item.avatar_scope})), [scope]);
            await flush(); // Pet hasn't committed B yet.
            assert.equal(follower.dataUrl(), '');

            ownerCompletes(owner, 'B', 11, 'live2d');
            const delayed = queue.find(item => item.action === 'avatar_updated');
            assert.ok(delayed, 'real owner relay generated a valid B response');
            if (outcome === 'retained after rollback') await flush();
            await queueSwitch(follower, 'C', 'B', 12);
            await settleSwitch();
            assert.equal(follower.window.lanlan_config.switch_revision, 12);
            await flush(); // The exact B response now arrives with C/12 under way.
            assert.equal(follower.dataUrl(), '', 'never show or retag B during the newer attempt');
            if (outcome === 'Pet moved') {
                ownerCompletes(owner, 'C', 12, 'live2d');
                await flush();
            }
            rosterC.release();
            await settleSwitch();

            const reRequests = scopedRequests(route, 'B').map(item => ({...item.avatar_scope}));
            assert.deepEqual(reRequests, ['missing after rollback', 'Pet moved'].includes(outcome) ? [scope] : []);
            await flush();
            assert.deepEqual(follower.pageConfigReads, outcome === 'C commits' ? ['B', 'C'] : ['B'],
                'an already-resolved identity never needs another named lookup');
            assert.equal(follower.window.lanlan_config.lanlan_name, outcome === 'C commits' ? 'C' : 'B');
            assert.equal(follower.window.lanlan_config.switch_revision, outcome === 'C commits' ? 12 : 11);
            assert.equal(follower.window.appState._latestCatgirlSwitchRevision, 12);
            assert.deepEqual(follower.commits, outcome === 'C commits' ? ['B', 'C'] : ['B']);
            assert.equal(follower.effects.reconnects, outcome === 'C commits' ? 2 : 1);
            assert.equal(follower.dataUrl(), ['missing after rollback', 'retained after rollback'].includes(outcome) ? portraitA : '');
            assert.deepEqual(committedRevisions(follower), outcome === 'C commits' ? [11, 12] : [11]);
            assert.deepEqual(follower.writes, []);
            assert.deepEqual(follower.requests, []);
            assert.equal(owner.store.has('neko_avatar:B'), false);
        });
    }
}

for (const route of ['/chat', '/chat_full']) {
    for (const order of ['Pet first', 'chat first', 'Pet watchdog']) {
        test(route + ' gets a late Pet portrait after both windows roll back: ' + order, async () => {
            windows.length = 0; queue.length = 0;
            const ownerRoster = hold(), followerRoster = hold();
            const rejected = async gate => { await gate.promise; throw new Error('C roster failed'); };
            const owner = fixture('/', 'live2d', {beforeFirstCharacterRead: () => rejected(ownerRoster)});
            const follower = fixture(route, 'live2d', {
                onCharacterRead: read => read === 2 && rejected(followerRoster),
            });

            await switchFollower(follower, 'B', 'A', 11);
            const scope = {name: 'B', revision: 11, modelKey: follower.modelKey};
            await flush(); // The first request reached Pet before it committed B.
            ownerCompletes(owner, 'B', 11, 'live2d');
            assert.deepEqual({...queue.find(m => m.action === 'avatar_updated').avatar_scope}, scope);
            assert.equal(follower.dataUrl(), '');

            await queueSwitch(owner, 'C', 'B', 12);
            await queueSwitch(follower, 'C', 'B', 12);
            await settleSwitch();
            await flush(); // Deliver the real Pet packet after C has advanced both page revisions.
            assert.equal(follower.dataUrl(), '');
            assert.equal(owner.window.appChatAvatar.getScopedOwnerPreview(scope), null,
                'Pet must not answer B while still attempting C');

            if (order === 'chat first') {
                followerRoster.release();
                await settleSwitch();
                assert.deepEqual(scopedRequests(route, 'B').map(m => ({...m.avatar_scope})), [scope]);
                await flush();
                assert.equal(follower.dataUrl(), '', 'the first retry may arrive while Pet is still attempting C');
            }
            if (order === 'Pet watchdog') owner.runWatchdog();
            else ownerRoster.release();
            await settleSwitch();
            await flush();
            if (order !== 'chat first') {
                assert.equal(follower.dataUrl(), '', 'chat cannot show B until its own rollback');
                followerRoster.release();
                await settleSwitch();
                await flush();
            }
            ownerRoster.release(); // old completion after the watchdog may not publish again
            await settleSwitch();
            await flush();

            assert.equal(owner.window.lanlan_config.lanlan_name, 'B');
            assert.equal(owner.window.lanlan_config.switch_revision, 12, 'do not alter the Pet page revision');
            assert.equal(follower.window.lanlan_config.switch_revision, 11);
            assert.equal(owner.window.appState._latestCatgirlSwitchRevision, 12);
            assert.equal(follower.window.appState._latestCatgirlSwitchRevision, 12);
            assert.equal(owner.window.appChatAvatar.getScopedOwnerPreview(scope)?.dataUrl, portraitA);
            assert.equal(follower.dataUrl(), portraitA, 'a matching Pet portrait recovers in either rollback order');
            assert.equal(owner.window.appChatAvatar.getScopedOwnerPreview({...scope, revision: 12}), null);
            assert.equal(owner.window.appChatAvatar.getScopedOwnerPreview({...scope, modelKey: 'live2d:/other'}), null);
            assert.deepEqual(owner.commits, [], 'failed C never committed');
            assert.deepEqual(follower.commits, ['B']);
            assert.deepEqual(follower.pageConfigReads, ['B']);
            assert.deepEqual(follower.writes, []);
            assert.equal(owner.store.has('neko_avatar:B'), false);
        });
    }
}

test('restored Pet scope expires at the start of a retry even if the page stamp stays the same', async () => {
    windows.length = 0; queue.length = 0;
    const retryRoster = hold();
    const owner = fixture('/', 'live2d', {
        onCharacterRead: async read => {
            if (read === 2) await retryRoster.promise;
            throw new Error('C roster failed');
        },
    });
    ownerCompletes(owner, 'B', 11, 'live2d');
    const scope = {name: 'B', revision: 11, modelKey: owner.modelKey};
    await queueSwitch(owner, 'C', 'B', 12);
    await settleSwitch();
    assert.equal(owner.window.appChatAvatar.getScopedOwnerPreview(scope)?.dataUrl, portraitA);
    const originalAttempt = owner.window.appState._switchAttemptCounter;

    await queueSwitch(owner, 'C', 'B', 12);
    await settleSwitch();
    assert.equal(owner.window.appState._switchAttemptCounter, originalAttempt + 1);
    assert.equal(owner.window.lanlan_config.lanlan_name, 'B');
    assert.equal(owner.window.lanlan_config.switch_revision, 12);
    assert.equal(owner.window.appChatAvatar.getScopedOwnerPreview(scope), null,
        'the restored B scope must not remain permitted in the next attempt');
    retryRoster.release();
    await settleSwitch();
    assert.equal(owner.window.appChatAvatar.getScopedOwnerPreview(scope)?.dataUrl, portraitA);

    await queueSwitch(owner, 'B', 'B', 13);
    await settleSwitch();
    assert.equal(owner.window.appChatAvatar.getScopedOwnerPreview(scope), null);
    assert.equal(owner.window.appChatAvatar.getScopedOwnerPreview({...scope, revision: 13})?.dataUrl, portraitA);
});

for (const route of ['/chat', '/chat_full']) {
    test(route + ' stamped cold first refresh reconciles a renderer type change after initial rollback', async () => {
        windows.length = 0; queue.length = 0;
        const failedRoster = hold();
        let captures = 0;
        const cards = {
            A: {model_type: 'live2d', live2d: '/A.model3.json'},
            B: {model_type: 'live2d', live2d: '/B.model3.json'},
        };
        const follower = fixture(route, 'live2d', {
            cards,
            beforeFirstCharacterRead: async () => {
                await failedRoster.promise;
                throw Error('controlled B roster failure');
            },
        });
        const {window} = follower;
        delete window.cubism4Model;
        window.__NEKO_MULTI_WINDOW__ = true;
        window.avatarPortrait = {capture: async () => {
            captures++;
            return {dataUrl: portraitA, modelType: 'vrm'};
        }};
        assert.equal(window.lanlan_config.switch_revision, 10);

        await queueSwitch(follower, 'B', 'A', 11);
        await settleSwitch();
        failedRoster.release();
        await settleSwitch();
        assert.equal(window.lanlan_config.lanlan_name, 'A');
        assert.equal(window.lanlan_config.switch_revision, 10);

        cards.A = {model_type: 'live3d', live3d_sub_type: 'vrm', vrm: '/A-restored.vrm'};
        await window.appChatAvatar.showPopup(null, {forceRefresh: true, showCard: false});
        await settleSwitch();
        assert.equal(captures, 1);
        assert.equal(window.lanlan_config.model_type, 'live3d');
        assert.equal(window.lanlan_config.live3d_sub_type, 'vrm');
        assert.equal(follower.dataUrl(), portraitA);
        assert.equal(window.appChatAvatar.getCachedPreview()?.cacheKey, 'vrm:/A-restored.vrm');
        assert.deepEqual(committedRevisions(follower), [10]);
        assert.deepEqual(follower.writes, []);
    });
}

test('resumeRestoredFollowerAvatar skips empty scope-restored dispatch when no scope is committed', async () => {
    windows.length = 0; queue.length = 0;
    const follower = fixture('/chat_full', 'live2d', {
        cards: {A: {model_type: 'live2d', live2d: '/A.model3.json'}},
    });
    const restoredEvents = [];
    follower.window.addEventListener('neko:avatar-scope-restored', e => restoredEvents.push(e.detail));
    delete follower.window.lanlan_config.switch_revision;
    delete follower.window.cubism4Model;

    await follower.window.appChatAvatar.onCharacterScopeCommitted('A', undefined, true);
    assert.equal(follower.window.appChatAvatar.getCurrentAvatarModelType(), 'live2d');
    follower.window.appChatAvatar.resumeRestoredFollowerAvatar();
    assert.deepEqual(restoredEvents, []);
});
