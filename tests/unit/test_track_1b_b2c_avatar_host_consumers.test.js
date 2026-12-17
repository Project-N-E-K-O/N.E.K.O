'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const REPO_ROOT = path.resolve(__dirname, '../..');
const {
    runJsPartsInNewContext,
    runMigratedPartInContext,
} = require(path.join(REPO_ROOT, 'static/app-part-test-utils.cjs'));

function readRepoFile(relPath) {
    return fs.readFileSync(path.join(REPO_ROOT, relPath), 'utf8');
}

function makeFakeElement(id = '', initialDisplay = 'none') {
    const classes = new Set();
    const attrs = new Map();
    const styleProps = new Map();
    const style = new Proxy({
        display: initialDisplay,
        visibility: 'visible',
        opacity: '1',
        pointerEvents: '',
        left: '',
        top: '',
        width: '',
        height: '',
        cssText: '',
        setProperty(k, v) { styleProps.set(k, v); this[k] = v; },
        removeProperty(k) { styleProps.delete(k); delete this[k]; },
        getPropertyValue(k) { return styleProps.get(k) || ''; },
        getPropertyPriority() { return ''; },
    }, {
        set(target, prop, value) {
            target[prop] = value;
            return true;
        },
    });
    const el = {
        id,
        className: '',
        style,
        dataset: {},
        children: [],
        parentNode: null,
        hidden: false,
        classList: {
            add(...names) { names.forEach((n) => classes.add(n)); },
            remove(...names) { names.forEach((n) => classes.delete(n)); },
            contains(n) { return classes.has(n); },
            toggle(n, force) {
                if (force === true) { classes.add(n); return true; }
                if (force === false) { classes.delete(n); return false; }
                if (classes.has(n)) { classes.delete(n); return false; }
                classes.add(n);
                return true;
            },
        },
        setAttribute(k, v) { attrs.set(k, String(v)); },
        getAttribute(k) { return attrs.has(k) ? attrs.get(k) : null; },
        removeAttribute(k) { attrs.delete(k); },
        appendChild(child) {
            if (child && typeof child === 'object') {
                child.parentNode = el;
                el.children.push(child);
            }
            return child;
        },
        remove() {
            if (el.parentNode && Array.isArray(el.parentNode.children)) {
                const idx = el.parentNode.children.indexOf(el);
                if (idx >= 0) el.parentNode.children.splice(idx, 1);
            }
            el.parentNode = null;
        },
        querySelector() { return null; },
        querySelectorAll() { return []; },
        addEventListener() {},
        removeEventListener() {},
        getBoundingClientRect() {
            return { left: 100, top: 80, width: 320, height: 480, right: 420, bottom: 560 };
        },
    };
    return el;
}

function makeFakeDocument() {
    const elements = new Map();
    for (const id of [
        'live2d-container', 'live2d-canvas',
        'vrm-container', 'vrm-canvas',
        'mmd-container', 'mmd-canvas',
        'pngtuber-container',
    ]) {
        elements.set(id, makeFakeElement(id, 'none'));
    }
    const body = makeFakeElement('body', 'block');
    const origAppend = body.appendChild.bind(body);
    body.appendChild = (child) => {
        if (child && child.id) elements.set(child.id, child);
        return origAppend(child);
    };
    const doc = {
        body,
        title: '',
        hidden: false,
        visibilityState: 'visible',
        currentScript: null,
        documentElement: {
            style: {},
            classList: { add() {}, remove() {}, contains() { return false; } },
            getAttribute() { return 'light'; },
        },
        _elements: elements,
        getElementById(id) { return elements.get(id) || null; },
        createElement(tag) {
            const el = makeFakeElement('', 'block');
            el.tagName = String(tag || 'div').toUpperCase();
            return el;
        },
        querySelector(sel) {
            if (typeof sel === 'string' && sel.startsWith('#')) {
                return elements.get(sel.slice(1)) || null;
            }
            return null;
        },
        querySelectorAll(sel) {
            if (typeof sel !== 'string') return [];
            const out = [];
            for (const part of sel.split(',')) {
                const trimmed = part.trim();
                if (trimmed.startsWith('#')) {
                    const hit = elements.get(trimmed.slice(1));
                    if (hit) out.push(hit);
                }
            }
            return out;
        },
        addEventListener() {},
        removeEventListener() {},
    };
    return doc;
}

function createWindowEventBus() {
    const listeners = new Map();
    return {
        addEventListener(type, fn) {
            const list = listeners.get(type) || [];
            list.push(fn);
            listeners.set(type, list);
        },
        removeEventListener(type, fn) {
            const list = listeners.get(type);
            if (!list) return;
            const idx = list.indexOf(fn);
            if (idx >= 0) list.splice(idx, 1);
        },
        dispatchEvent(evt) {
            const list = listeners.get(evt?.type) || [];
            for (const fn of list.slice()) fn(evt);
            return true;
        },
    };
}

function makeSimpleHostAdapter(kind, managerRef, opts = {}) {
    const calls = {
        unmount: [],
        pause: 0,
        resume: 0,
        cleanupUI: 0,
        setLocked: [],
    };
    const adapter = {
        kind,
        containerId: `${kind}-container`,
        prefix: kind,
        isMounted: () => (typeof opts.isMounted === 'function' ? opts.isMounted() : Boolean(managerRef.current)),
        mount: (cfg, mountOpts) => (opts.mount ? opts.mount(cfg, mountOpts) : { mounted: true }),
        unmount: (reason) => {
            calls.unmount.push(reason);
            if (typeof opts.unmount === 'function') return opts.unmount(reason);
            if (managerRef.current && typeof managerRef.current.hide === 'function') {
                managerRef.current.hide();
            }
            if (managerRef.current && typeof managerRef.current.pauseRendering === 'function') {
                managerRef.current.pauseRendering();
            }
        },
        pauseRendering: () => {
            calls.pause += 1;
            if (typeof opts.pauseRendering === 'function') return opts.pauseRendering();
            managerRef.current?.pauseRendering?.();
        },
        resumeRendering: () => {
            calls.resume += 1;
            if (typeof opts.resumeRendering === 'function') return opts.resumeRendering();
            managerRef.current?.resumeRendering?.();
        },
        cleanupUI: () => {
            calls.cleanupUI += 1;
            if (typeof opts.cleanupUI === 'function') return opts.cleanupUI();
            managerRef.current?.cleanupUI?.();
        },
        setLocked: (locked) => {
            calls.setLocked.push(Boolean(locked));
            if (typeof opts.setLocked === 'function') return opts.setLocked(locked);
            if (managerRef.current) managerRef.current.isLocked = Boolean(locked);
        },
        isLocked: () => Boolean(managerRef.current?.isLocked),
        getCaptureDrawable: () => (opts.getCaptureDrawable ? opts.getCaptureDrawable() : null),
        getFloatingAnchor: () => (opts.getFloatingAnchor ? opts.getFloatingAnchor() : null),
        getManager: () => managerRef.current || null,
        _idleTickMode: false,
        _idleTickFps: null,
        _enterIdleTickMode: () => {},
        _exitIdleTickMode: () => {},
        _hasRenderActivity: () => false,
        boostInteractiveFPS: () => {},
    };
    return { adapter, calls };
}

function createHostVm(scripts, winExtra = {}, sandboxExtra = {}) {
    const doc = makeFakeDocument();
    const bus = createWindowEventBus();
    const activeTimeouts = new Set();
    const activeIntervals = new Set();
    class FakeEvent {
        constructor(type) {
            this.type = type;
        }
    }
    class FakeCustomEvent extends FakeEvent {
        constructor(type, init = {}) {
            super(type);
            this.detail = init.detail;
        }
    }
    const trackedSetTimeout = (fn, ms, ...args) => {
        const id = global.setTimeout(() => {
            activeTimeouts.delete(id);
            fn(...args);
        }, ms);
        activeTimeouts.add(id);
        return id;
    };
    const trackedClearTimeout = (id) => {
        activeTimeouts.delete(id);
        global.clearTimeout(id);
    };
    const trackedSetInterval = (fn, ms, ...args) => {
        const id = global.setInterval(fn, ms, ...args);
        activeIntervals.add(id);
        return id;
    };
    const trackedClearInterval = (id) => {
        activeIntervals.delete(id);
        global.clearInterval(id);
    };
    const cleanup = () => {
        for (const id of activeTimeouts) global.clearTimeout(id);
        activeTimeouts.clear();
        for (const id of activeIntervals) global.clearInterval(id);
        activeIntervals.clear();
    };
    const win = Object.assign({
        document: doc,
        location: { pathname: '/', origin: 'http://localhost:48911', search: '', href: 'http://localhost:48911/' },
        innerWidth: 1280,
        innerHeight: 720,
        performance: { now: () => Date.now() },
        Event: FakeEvent,
        CustomEvent: FakeCustomEvent,
        console: { log() {}, info() {}, warn() {}, error() {}, debug() {} },
        setTimeout: trackedSetTimeout,
        clearTimeout: trackedClearTimeout,
        setInterval: trackedSetInterval,
        clearInterval: trackedClearInterval,
        requestAnimationFrame: (cb) => trackedSetTimeout(() => cb(Date.now()), 0),
        cancelAnimationFrame: (id) => trackedClearTimeout(id),
        getComputedStyle: (el) => ({
            display: el?.style?.display || 'block',
            visibility: el?.style?.visibility || 'visible',
            opacity: el?.style?.opacity || '1',
            transform: el?.style?.transform || 'none',
        }),
        addEventListener: bus.addEventListener,
        removeEventListener: bus.removeEventListener,
        dispatchEvent: bus.dispatchEvent,
    }, winExtra);
    win.window = win;
    win.self = win;

    const sandbox = Object.assign({
        window: win,
        self: win,
        globalThis: win,
        document: doc,
        console: win.console,
        Event: FakeEvent,
        CustomEvent: FakeCustomEvent,
        URL,
        URLSearchParams,
        setTimeout: win.setTimeout,
        clearTimeout: win.clearTimeout,
        setInterval: win.setInterval,
        clearInterval: win.clearInterval,
        requestAnimationFrame: win.requestAnimationFrame,
        cancelAnimationFrame: win.cancelAnimationFrame,
        getComputedStyle: win.getComputedStyle,
        performance: win.performance,
        WebSocket: { CONNECTING: 0, OPEN: 1, CLOSING: 2, CLOSED: 3 },
        fetch: win.fetch,
    }, sandboxExtra);

    const ctx = vm.createContext(sandbox);
    for (const relPath of scripts) {
        vm.runInContext(readRepoFile(relPath), ctx, { filename: path.join(REPO_ROOT, relPath) });
    }
    return { win, doc, ctx, sandbox, cleanup };
}

test('1. Issue #4960 Item 1: app-character.js routes 4-runtime switch commits via AvatarRuntimeHost and preserves LoadSuperseded rollback + #4975 snapshot', async () => {
    const toasts = [];
    const oldSocket = { readyState: 1, url: 'ws://localhost:48911/ws/Alice', close() { this.closed = true; } };
    const newSocket = { readyState: 1, url: 'ws://localhost:48911/ws/Bob', close() { this.closed = true; } };
    const restoredSnapshots = [];
    const restoredTurns = [];
    let connectCalls = 0;

    const live2dRef = {
        current: {
            isLocked: true,
            _goodbyeClicked: false,
            currentModel: { destroyed: false, internalModel: { settings: { url: '/static/a.model3.json' } } },
            pixi_app: {
                ticker: { started: true, stop() { this.started = false; }, start() { this.started = true; } },
                stage: { removeChildren() {} },
            },
            getCurrentModel() { return this.currentModel; },
            async removeModel() { this.currentModel = null; },
            async initPIXI() {},
            async loadUserPreferences() { return []; },
            async loadModel(p) {
                this.currentModel = { destroyed: false, internalModel: { settings: { url: p } } };
                return this.currentModel;
            },
            setupFloatingButtons() {},
            pauseRendering() { this.pixi_app.ticker.stop(); },
            resumeRendering() { this.pixi_app.ticker.start(); },
            setLocked(v) { this.isLocked = Boolean(v); },
        },
    };
    const vrmRef = {
        current: {
            _isDisposed: false,
            _isInitialized: true,
            _activeLoadToken: 1,
            _animationFrameId: null,
            scene: {},
            camera: {},
            renderer: { domElement: { style: { display: 'block' } } },
            currentModel: null,
            async initThreeJS() {},
            async loadModel(url) {
                this._activeLoadToken += 1;
                if (this._failWithLoadSuperseded) {
                    this._loadSupersededThrown = true;
                    const err = new Error('load superseded');
                    err.name = 'LoadSuperseded';
                    throw err;
                }
                this.currentModel = { url, vrm: { scene: {} } };
                return this.currentModel;
            },
            pauseRendering() { this._paused = true; },
            resumeRendering() { this._resumed = (this._resumed || 0) + 1; },
            setupFloatingButtons() {},
        },
    };
    const mmdRef = { current: null };
    const pngRef = {
        current: {
            hiddenCount: 0,
            hide() { this.hiddenCount += 1; },
            show() {},
        },
    };

    const charactersMap = {
        Alice: { model_type: 'live2d', live2d: '/static/a.model3.json' },
        BobVrm: { model_type: 'vrm', vrm: '/user_vrm/bob.vrm' },
        CarolPng: { model_type: 'pngtuber', pngtuber: { idle_image: '/carol.png' } },
    };

    const { win, doc, cleanup } = createHostVm(
        [
            'static/avatar/avatar-runtime-host.js',
            'static/app/app-character.js',
        ],
        {
            appState: {
                isSwitchingCatgirl: false,
                socket: oldSocket,
                heartbeatInterval: null,
                incomingAudioEpoch: 0,
                incomingAudioBlobQueue: [],
                pendingAudioChunkMetaQueue: [],
            },
            appConst: {},
            appUtils: { isMobile: () => false },
            lanlan_config: { lanlan_name: 'Alice', model_type: 'live2d', live3d_sub_type: '' },
            invalidatePendingMusicSearch() {},
            clearAudioQueue: async () => {},
            connectWebSocket() {
                connectCalls += 1;
                if (win._simulateNewSocketOnConnect) {
                    win.appState.socket = newSocket;
                }
            },
            showStatusToast(msg) { toasts.push(String(msg)); },
            isMainUIHiddenByModelManager: () => false,
            syncVoiceChatComposerHidden() {},
            convertVRMModelPath: (p) => p,
            VRMManager: function VRMManager() { return vrmRef.current; },
            VRMCore: function VRMCore() {},
            PNGTuberManager: function PNGTuberManager() { return pngRef.current; },
            loadPNGTuberAvatar: async (_cfg, opts) => {
                if (opts?.resultTarget) {
                    opts.resultTarget.mounted = true;
                    opts.resultTarget.stale = false;
                }
                win.AvatarRuntimeHost.markActive('pngtuber', { source: 'pngtuber-load' });
                return pngRef.current;
            },
            reactChatWindowHost: {
                captureSwitchSnapshot: () => ({ messages: [{ id: 'm1', text: 'keep-me' }] }),
                getState: () => ({ messages: [{ id: 'm1', text: 'keep-me' }] }),
                clearMessages() {},
                restoreSwitchSnapshot(snap) { restoredSnapshots.push(snap); },
            },
            AssistantTurnPipeline: {
                captureSwitchSnapshot: () => ({ turnId: 'turn-4975', endSealed: false }),
                reset() {},
                restoreSwitchSnapshot(snap) { restoredTurns.push(snap); },
            },
            fetch: async (url) => {
                if (String(url).includes('/api/characters')) {
                    return { ok: true, json: async () => ({ '猫娘': charactersMap }) };
                }
                return { ok: true, json: async () => ({ success: true }) };
            },
        },
        {
            showStatusToast(msg) { toasts.push(String(msg)); },
            clearAudioQueue: async () => {},
            connectWebSocket() { win.connectWebSocket(); },
            isMainUIHiddenByModelManager: () => false,
            stopRecording() {},
            syncFloatingMicButtonState() {},
            syncFloatingScreenButtonState() {},
        }
    );

    try {
        const host = win.AvatarRuntimeHost;
        const l2dReg = makeSimpleHostAdapter('live2d', live2dRef);
        const vrmReg = makeSimpleHostAdapter('vrm', vrmRef);
        const mmdReg = makeSimpleHostAdapter('mmd', mmdRef);
        const pngReg = makeSimpleHostAdapter('pngtuber', pngRef);
        host.registerAdapter(l2dReg.adapter);
        host.registerAdapter(vrmReg.adapter);
        host.registerAdapter(mmdReg.adapter);
        host.registerAdapter(pngReg.adapter);
        host.markActive('live2d', { source: 'initial' });

        // (A) LoadSuperseded MUST NOT be misclassified as isStaleSwitchAttempt!
        // Pre-socket rollback path (connectWebSocket leaves S.socket === null so catch rolls back config, socket & #4975 snapshots).
        vrmRef.current._failWithLoadSuperseded = true;
        vrmRef.current._loadSupersededThrown = false;
        win._simulateNewSocketOnConnect = false;
        await win.handleCatgirlSwitch('BobVrm', 'Alice');

        assert.equal(vrmRef.current._loadSupersededThrown, true, 'VRM loadModel must actually throw LoadSuperseded in this test');
        assert.equal(win.lanlan_config.lanlan_name, 'Alice', 'LoadSuperseded must roll back lanlan_name instead of treating as stale');
        assert.equal(win.lanlan_config.model_type, 'live2d', 'LoadSuperseded must roll back model_type');
        assert.equal(win.appState.socket, oldSocket, 'LoadSuperseded must restore _switchOldSocket when new socket never took over');
        assert.equal(restoredSnapshots.length, 1, 'LoadSuperseded must restore #4975 reactChatWindowHost switch snapshot');
        assert.equal(restoredTurns.length, 1, 'LoadSuperseded must restore #4975 AssistantTurnPipeline switch snapshot');
        assert.equal(live2dRef.current.pixi_app.ticker.started, true, 'LoadSuperseded rollback must resume previous Live2D ticker');
        assert.ok(toasts.some((m) => m.includes('切换失败') || m.includes('load superseded')), 'LoadSuperseded must report switch failure toast');

        // (B) Healthy Live2D -> VRM switch commits via AvatarRuntimeHost.markActive('vrm') and unmounts others.
        vrmRef.current._failWithLoadSuperseded = false;
        win._simulateNewSocketOnConnect = true;
        const beforeVrmCalls = pngReg.calls.unmount.length;
        await win.handleCatgirlSwitch('BobVrm', 'Alice');
        assert.equal(win.lanlan_config.lanlan_name, 'BobVrm');
        assert.equal(host.getActiveKind(), 'vrm', 'VRM switch commit must mark vrm active on AvatarRuntimeHost');
        assert.ok(l2dReg.calls.unmount.length >= 1 || pngReg.calls.unmount.length > beforeVrmCalls, 'VRM commit must coordinate unmountOthers through AvatarRuntimeHost');
        assert.equal(doc.getElementById('vrm-container').style.display, 'block');

        // (C) Healthy VRM -> PNGTuber switch commits pngtuber on AvatarRuntimeHost and unmounts VRM.
        const vrmUnmountsBeforePng = vrmReg.calls.unmount.length;
        await win.handleCatgirlSwitch('CarolPng', 'BobVrm');
        assert.equal(win.lanlan_config.lanlan_name, 'CarolPng');
        assert.equal(host.getActiveKind(), 'pngtuber', 'PNGTuber switch commit must mark pngtuber active on AvatarRuntimeHost');
        assert.ok(vrmReg.calls.unmount.length > vrmUnmountsBeforePng, 'PNGTuber switch must unmount VRM through AvatarRuntimeHost');
        assert.ok(connectCalls >= 3);
    } finally {
        cleanup();
    }
});

test('2. Issue #4960 Item 2: checkAndLoadVRM calls AvatarRuntimeHost.unmountOthers("vrm") for local PNGTuber/MMD, syncs lanlan_config, and isolates async races', async () => {
    const pngRef = { current: { hideCalls: 0, hide() { this.hideCalls += 1; } } };
    const mmdRef = { current: { pauseCalls: 0, pauseRendering() { this.pauseCalls += 1; } } };
    const l2dRef = { current: { pauseCalls: 0, pauseRendering() { this.pauseCalls += 1; } } };
    const vrmRef = {
        current: {
            _isInitialized: true,
            _isDisposed: false,
            _activeLoadToken: 1,
            _goodbyeClicked: false,
            _isInReturnState: false,
            _animationFrameId: null,
            scene: {},
            camera: {},
            renderer: { domElement: { style: { display: 'none' } } },
            currentModel: null,
            resumeCalls: 0,
            resumeRendering() { this.resumeCalls += 1; },
            async loadModel(url) {
                this._activeLoadToken += 1;
                if (typeof this._onLoadHook === 'function') {
                    await this._onLoadHook(url);
                }
                this.currentModel = { url, vrm: { scene: {} } };
                return this.currentModel;
            },
        },
    };

    let fetchResolver = null;
    let charPayload = {
        '猫娘': {
            Alice: {
                model_type: 'live3d',
                live3d_sub_type: 'vrm',
                vrm: '/user_vrm/server.vrm',
            },
        },
    };

    const { win, doc, cleanup } = createHostVm(
        [
            'static/avatar/avatar-runtime-host.js',
            'static/vrm/vrm-init.js',
        ],
        {
            vrmModuleLoaded: true,
            appState: { isSwitchingCatgirl: false },
            lanlan_config: { lanlan_name: 'Alice', model_type: 'pngtuber', live3d_sub_type: '' },
            vrmManager: vrmRef.current,
            fetch: async (url) => {
                if (String(url).includes('/api/config/vrm')) {
                    return { ok: true, json: async () => ({ user_vrm: '/user_vrm', static_vrm: '/static/vrm' }) };
                }
                if (fetchResolver) {
                    await fetchResolver();
                }
                return { ok: true, json: async () => charPayload };
            },
        }
    );
    win.VRM_PATHS.isLoaded = true;
    win.vrmManager = vrmRef.current;

    const host = win.AvatarRuntimeHost;
    const l2dReg = makeSimpleHostAdapter('live2d', l2dRef);
    const mmdReg = makeSimpleHostAdapter('mmd', mmdRef);
    const pngReg = makeSimpleHostAdapter('pngtuber', pngRef);
    host.registerAdapter(l2dReg.adapter);
    host.registerAdapter(mmdReg.adapter);
    host.registerAdapter(pngReg.adapter);

    // (A) Local PNGTuber -> Server VRM fallback calls unmountOthers('vrm'), hides PNGTuber, syncs lanlan_config, marks vrm active.
    host.markActive('pngtuber', { source: 'local-pngtuber' });
    doc.getElementById('pngtuber-container').style.display = 'block';
    await win.checkAndLoadVRM();
    assert.equal(pngReg.calls.unmount.length, 1, 'checkAndLoadVRM must unmount PNGTuber via AvatarRuntimeHost.unmountOthers');
    assert.equal(pngRef.current.hideCalls, 1, 'PNGTuber adapter unmount must hide PNGTuber');
    assert.equal(win.lanlan_config.model_type, 'live3d', 'checkAndLoadVRM must sync lanlan_config.model_type');
    assert.equal(win.lanlan_config.live3d_sub_type, 'vrm', 'checkAndLoadVRM must sync lanlan_config.live3d_sub_type');
    assert.equal(host.getActiveKind(), 'vrm', 'checkAndLoadVRM must mark vrm active on host');
    assert.equal(vrmRef.current.renderer.domElement.style.display, 'block');
    assert.equal(vrmRef.current.resumeCalls, 1);

    // (B) Local MMD -> Server VRM fallback calls unmountOthers('vrm'), unmounts MMD, syncs lanlan_config.
    vrmRef.current.currentModel = null;
    win.lanlan_config.model_type = 'live3d';
    win.lanlan_config.live3d_sub_type = 'mmd';
    host.markActive('mmd', { source: 'local-mmd' });
    const mmdUnmountsBefore = mmdReg.calls.unmount.length;
    await win.checkAndLoadVRM();
    assert.equal(mmdReg.calls.unmount.length, mmdUnmountsBefore + 1, 'checkAndLoadVRM must unmount MMD via AvatarRuntimeHost.unmountOthers');
    assert.equal(win.lanlan_config.live3d_sub_type, 'vrm');
    assert.equal(host.getActiveKind(), 'vrm');

    // (C) Race isolation during fetch: competing host switch aborts checkAndLoadVRM before touching winner.
    vrmRef.current.currentModel = null;
    win.lanlan_config.model_type = 'pngtuber';
    win.lanlan_config.live3d_sub_type = '';
    host.markActive('pngtuber', { source: 'before-fetch-race' });
    const pngUnmountsBeforeRace = pngReg.calls.unmount.length;
    fetchResolver = async () => {
        host.markActive('live2d', { source: 'competing-switch-during-fetch' });
        win.lanlan_config.model_type = 'live2d';
    };
    await win.checkAndLoadVRM();
    fetchResolver = null;
    assert.equal(pngReg.calls.unmount.length, pngUnmountsBeforeRace, 'stale checkAndLoadVRM must NOT call unmountOthers after competing switch during fetch');
    assert.equal(host.getActiveKind(), 'live2d', 'competing live2d winner must remain active');
    assert.equal(win.lanlan_config.model_type, 'live2d', 'competing live2d config must not be overwritten');

    // (D) Race isolation during loadModel: competing switch during VRM load prevents markActive('vrm') and config overwrite.
    vrmRef.current.currentModel = null;
    win.lanlan_config.model_type = 'pngtuber';
    win.lanlan_config.live3d_sub_type = '';
    host.markActive('pngtuber', { source: 'before-load-race' });
    vrmRef.current._onLoadHook = async () => {
        host.markActive('mmd', { source: 'competing-mmd-during-vrm-load' });
        win.lanlan_config.model_type = 'live3d';
        win.lanlan_config.live3d_sub_type = 'mmd';
    };
    await win.checkAndLoadVRM();
    vrmRef.current._onLoadHook = null;
    assert.equal(host.getActiveKind(), 'mmd', 'stale checkAndLoadVRM must NOT clobber activeKind after competing switch during loadModel');
    assert.equal(win.lanlan_config.live3d_sub_type, 'mmd', 'stale checkAndLoadVRM must NOT overwrite winning mmd config');
    cleanup();
});

test('3. Issue #4960 Item 3 (app-part-test-utils VM): bootstrap-resources-and-model-reload PNGTuber stale early-return and non-stale load-failed rollback', async () => {
    const doc = makeFakeDocument();
    const bus = createWindowEventBus();
    const t3Timeouts = new Set();
    const t3Intervals = new Set();
    const trackedSetTimeout = (fn, ms, ...args) => {
        const id = global.setTimeout(() => { t3Timeouts.delete(id); fn(...args); }, ms);
        t3Timeouts.add(id);
        return id;
    };
    const trackedClearTimeout = (id) => { t3Timeouts.delete(id); global.clearTimeout(id); };
    const trackedSetInterval = (fn, ms, ...args) => {
        const id = global.setInterval(fn, ms, ...args);
        t3Intervals.add(id);
        return id;
    };
    const trackedClearInterval = (id) => { t3Intervals.delete(id); global.clearInterval(id); };
    const toasts = [];
    const unmountCalls = [];
    let hostToken = 1;
    const win = {
        document: doc,
        location: { pathname: '/', origin: 'http://localhost:48911', search: '', href: 'http://localhost:48911/' },
        appState: { isSwitchingCatgirl: false, _switchAttemptCounter: 1 },
        appConst: {},
        appUtils: { isMobile: () => false },
        lanlan_config: {
            lanlan_name: 'Neko',
            model_type: 'vrm',
            live3d_sub_type: '',
            pngtuber: { idle_image: '/keep.png' },
        },
        vrmModel: '/user_vrm/active.vrm',
        AvatarRuntimeHost: {
            getSwitchToken: () => hostToken,
            unmountOthers(kind, reason) {
                unmountCalls.push({ kind, reason });
                return { stale: false };
            },
        },
        showStatusToast(msg) { toasts.push(String(msg)); },
        console: { log() {}, info() {}, warn() {}, error() {}, debug() {} },
        setTimeout: trackedSetTimeout,
        clearTimeout: trackedClearTimeout,
        setInterval: trackedSetInterval,
        clearInterval: trackedClearInterval,
        addEventListener: bus.addEventListener,
        removeEventListener: bus.removeEventListener,
        dispatchEvent: bus.dispatchEvent,
    };
    win.window = win;
    const ctx = vm.createContext({
        window: win,
        self: win,
        document: doc,
        console: win.console,
        setTimeout: win.setTimeout,
        clearTimeout: win.clearTimeout,
        setInterval: win.setInterval,
        clearInterval: win.clearInterval,
        URL,
        URLSearchParams,
        fetch: async () => ({
            ok: true,
            json: async () => ({
                success: true,
                model_type: 'pngtuber',
                model_path: '/new.png',
                pngtuber: { idle_image: '/new.png' },
            }),
        }),
    });

    const rt = {
        mod: {},
        S: win.appState,
        ICEBREAKER_BRIDGE_STORAGE_KEY: 'neko_icebreaker',
        INTERPAGE_BUS_TOPIC: 'interpage',
        CROSS_WINDOW_IDLE_ACTIVITY_MIN_INTERVAL_MS: 500,
        _lastCrossWindowIdleActivityAt: 0,
        yuiGuideTargetGeometryRegistry: null,
        yuiGuideBridgeCommandBus: null,
        nekoBroadcastChannel: null,
        _isRelayingYuiGuideHandoffSent: false,
        handleNekoBroadcastMessage: null,
    };
    try {
        const modExports = runMigratedPartInContext(
            'static/app/app-interpage/bootstrap-resources-and-model-reload.js',
            ctx,
            { repoRoot: REPO_ROOT }
        );
        modExports.initBootstrapResourcesAndModelReload(rt);

        // (A) resultTarget.stale === true -> early return, no overwrite, no unmountOthers, no toast, no catch rollback.
        win.loadPNGTuberAvatar = async (_cfg, opts) => {
            assert.ok(opts && typeof opts.resultTarget === 'object', 'must forward resultTarget to loadPNGTuberAvatar');
            hostToken += 1;
            win.lanlan_config.model_type = 'live3d';
            win.lanlan_config.live3d_sub_type = 'mmd';
            opts.resultTarget.stale = true;
            opts.resultTarget.mounted = false;
            return null;
        };
        await rt.handleModelReload('Neko');
        assert.equal(win._lastModelReloadResult, false);
        assert.equal(win.lanlan_config.model_type, 'live3d');
        assert.equal(win.lanlan_config.live3d_sub_type, 'mmd');
        assert.equal(win.lanlan_config.pngtuber.idle_image, '/keep.png');
        assert.deepEqual(unmountCalls, []);
        assert.deepEqual(toasts, []);

        // (B) Non-stale load-failed -> throws into catch rollback and shows failure toast.
        win.lanlan_config.model_type = 'live2d';
        win.lanlan_config.live3d_sub_type = '';
        win.loadPNGTuberAvatar = async (_cfg, opts) => {
            opts.resultTarget.stale = false;
            opts.resultTarget.mounted = false;
            opts.resultTarget.reason = 'load-failed';
            return null;
        };
        await rt.handleModelReload('Neko');
        assert.equal(win._lastModelReloadResult, false);
        assert.equal(win.lanlan_config.model_type, 'live2d');
        assert.equal(toasts.length, 1);
    } finally {
        for (const id of t3Timeouts) global.clearTimeout(id);
        for (const id of t3Intervals) global.clearInterval(id);
    }
});

test('4. visit/parent-bridge.js prioritizes AvatarRuntimeHost.getCaptureDrawable & getFloatingAnchor with zero hardcoded PNGTuber DOM selectors', () => {
    const hostCanvas = {
        tagName: 'CANVAS',
        width: 400,
        height: 600,
        getBoundingClientRect: () => ({ left: 50, top: 40, width: 200, height: 300, right: 250, bottom: 340 }),
    };
    const legacyDecoyCanvas = {
        tagName: 'CANVAS',
        width: 100,
        height: 100,
        getBoundingClientRect: () => ({ left: 0, top: 0, width: 100, height: 100, right: 100, bottom: 100 }),
    };
    const capturedFrames = [];
    const postedMessages = [];
    let pacedCallback = null;
    let fakeNow = 100;

    const { win, doc, cleanup } = createHostVm(
        [
            'static/avatar/avatar-runtime-host.js',
            'static/visit/crop-geometry.js',
            'static/visit/parent-bridge.js',
        ],
        {
            nekoFramePacing: {
                getDisplayRefreshHz: () => 60,
                requestPacedFrame(cb) {
                    pacedCallback = cb;
                    return () => { pacedCallback = null; };
                },
            },
            pngtuberManager: {
                image: legacyDecoyCanvas,
                canvasElement: legacyDecoyCanvas,
            },
        }
    );

    const pngRef = { current: { image: legacyDecoyCanvas, canvasElement: legacyDecoyCanvas, handleReviewedVisit() {} } };
    let captureDrawableCalls = 0;
    const pngReg = makeSimpleHostAdapter('pngtuber', pngRef, {
        getCaptureDrawable: () => {
            captureDrawableCalls += 1;
            return hostCanvas;
        },
    });
    win.AvatarRuntimeHost.registerAdapter(pngReg.adapter);
    win.AvatarRuntimeHost.markActive('pngtuber', { source: 'visit-test' });
    doc.getElementById('pngtuber-container').style.display = 'block';
    let hostGetCaptureDrawableCalls = 0;
    const origHostGetCaptureDrawable = win.AvatarRuntimeHost.getCaptureDrawable;
    win.AvatarRuntimeHost.getCaptureDrawable = function wrappedGetCaptureDrawable(opts) {
        hostGetCaptureDrawableCalls += 1;
        return origHostGetCaptureDrawable.call(this, opts);
    };

    const bridge = win.NekoVisitParentBridge.createParentBridge({
        window: win,
        document: doc,
        now: () => fakeNow,
        setInterval: () => 1,
        clearInterval() {},
        setTimeout: () => 1,
        clearTimeout() {},
    });

    const visitId = 'abcdefghijklmnopqrstuv';
    bridge.onStateChange({ type: 'visit_state_change', action: 'pending', side: 'guest', visit_id: visitId });
    const frame = bridge._state.frame;
    assert.ok(frame, 'guest pending must create transport iframe');
    frame.contentWindow = {
        postMessage(msg) { postedMessages.push(msg); },
        __nekoVisitFrameSink: {
            setAuthToken() {},
            onFrame(source, rectPx) {
                capturedFrames.push({ source, rectPx });
                return true;
            },
        },
    };
    bridge._state.ready = true;
    bridge._state.sink = frame.contentWindow.__nekoVisitFrameSink;
    bridge._state.phase = 'active';
    bridge._state.publishing = true;
    bridge._state.rect = null;
    bridge._state.lastCropAt = -Infinity;
    bridge._tick(true);
    assert.ok(hostGetCaptureDrawableCalls >= 1, 'parent-bridge must call AvatarRuntimeHost.getCaptureDrawable directly');
    assert.ok(captureDrawableCalls >= 1, 'parent-bridge must query adapter.getCaptureDrawable via AvatarRuntimeHost');
    assert.equal(typeof pacedCallback, 'function', 'pngtuber capture must schedule via requestPacedFrame');

    fakeNow += 50;
    pacedCallback();
    fakeNow += 50;
    if (pacedCallback) pacedCallback();
    assert.ok(capturedFrames.length >= 1, 'parent-bridge must deliver captured frame');
    assert.equal(capturedFrames[0].source, hostCanvas, 'AvatarRuntimeHost.getCaptureDrawable must take precedence over legacy pngtuberManager');
    assert.ok(postedMessages.some((m) => m && m.t === 'crop'));

    // Also verify VRM host getFloatingAnchor precedence on host side placement.
    const vrmRef = {
        current: {
            getModelScreenBounds: () => ({ x: 999, y: 999, width: 50, height: 50 }),
        },
    };
    let anchorCalls = 0;
    const vrmReg = makeSimpleHostAdapter('vrm', vrmRef, {
        getFloatingAnchor: () => {
            anchorCalls += 1;
            return { x: 100, y: 120, width: 260, height: 420 };
        },
    });
    win.AvatarRuntimeHost.registerAdapter(vrmReg.adapter);
    win.AvatarRuntimeHost.markActive('vrm', { source: 'visit-host-test' });
    const hostBridge = win.NekoVisitParentBridge.createParentBridge({
        window: win,
        document: doc,
        now: () => fakeNow,
        setInterval: () => 1,
        clearInterval() {},
        setTimeout: () => 1,
        clearTimeout() {},
    });
    hostBridge.onStateChange({ type: 'visit_state_change', action: 'pending', side: 'host', visit_id: visitId });
    hostBridge._tick(true);
    assert.ok(anchorCalls >= 1, 'host placement must query AvatarRuntimeHost.getFloatingAnchor');
    assert.ok(hostBridge._state.place && hostBridge._state.place.width > 0);
    cleanup();
});

test('5. Peripheral consumers route lip-sync, emotion, tutorial lock, UI return-transitions, and soccer managers through AvatarRuntimeHost', async () => {
    // (5A) app-buttons.js applyEmotion uses AvatarRuntimeHost pngtuber manager over legacy decoy.
    const hostEmotions = [];
    const decoyEmotions = [];
    const pngHostMgr = { setEmotion(e) { hostEmotions.push(e); return true; } };
    const { win: btnWin, cleanup: cleanupBtn } = createHostVm(
        [
            'static/avatar/avatar-runtime-host.js',
            'static/app/app-buttons.js',
        ],
        {
            appState: {},
            appConst: {},
            appUtils: {},
            lanlan_config: { model_type: 'pngtuber' },
            pngtuberManager: { setEmotion(e) { decoyEmotions.push(e); return true; } },
        }
    );
    btnWin.AvatarRuntimeHost.registerAdapter(makeSimpleHostAdapter('pngtuber', { current: pngHostMgr }).adapter);
    btnWin.AvatarRuntimeHost.markActive('pngtuber', { source: 'buttons-test' });
    btnWin.applyEmotion('happy');
    assert.deepEqual(hostEmotions, ['happy'], 'applyEmotion must dispatch to AvatarRuntimeHost pngtuber manager');
    assert.deepEqual(decoyEmotions, [], 'applyEmotion must not fall back to decoy window.pngtuberManager when host provides adapter');
    cleanupBtn();

    // (5B) app-audio-playback.js resolves active runtime & stopActiveLipSync via AvatarRuntimeHost.
    const hostPngLipStops = [];
    const hostVrmLipStops = [];
    const hostMmdLipStops = [];
    const { win: audWin, doc: audDoc, cleanup: cleanupAud } = createHostVm(
        [
            'static/avatar/avatar-runtime-host.js',
            'static/app/app-audio-playback.js',
        ],
        {
            appState: {
                lipSyncActive: true,
                incomingAudioEpoch: 0,
                audioQueue: [],
                audioBufferQueue: [],
                incomingAudioBlobQueue: [],
                scheduledSources: [],
                pendingAudioChunkMetaQueue: [],
            },
            appConst: {},
            appUtils: {},
            lanlan_config: { model_type: 'pngtuber' },
            pngtuberManager: { stopLipSync() { throw new Error('legacy decoy should not be called'); } },
        }
    );
    const audHost = audWin.AvatarRuntimeHost;
    audHost.registerAdapter(makeSimpleHostAdapter('pngtuber', {
        current: { stopLipSync() { hostPngLipStops.push('pngtuber'); } },
    }).adapter);
    audHost.registerAdapter(makeSimpleHostAdapter('vrm', {
        current: { currentModel: { vrm: {} }, animation: { stopLipSync() { hostVrmLipStops.push('vrm'); } } },
    }).adapter);
    audHost.registerAdapter(makeSimpleHostAdapter('mmd', {
        current: { currentModel: { mesh: {} }, animationModule: { stopLipSync() { hostMmdLipStops.push('mmd'); } } },
    }).adapter);

    audDoc.getElementById('pngtuber-container').style.display = 'block';
    audHost.markActive('pngtuber', { source: 'audio-test' });
    audWin.appAudioPlayback.clearAudioQueueWithoutDecoderReset();
    assert.deepEqual(hostPngLipStops, ['pngtuber']);

    audDoc.getElementById('pngtuber-container').style.display = 'none';
    audDoc.getElementById('vrm-container').style.display = 'block';
    audWin.lanlan_config.model_type = 'vrm';
    audHost.markActive('vrm', { source: 'audio-test' });
    audWin.appAudioPlayback.clearAudioQueueWithoutDecoderReset();
    assert.deepEqual(hostVrmLipStops, ['vrm']);

    audDoc.getElementById('vrm-container').style.display = 'none';
    audDoc.getElementById('mmd-container').style.display = 'block';
    audWin.lanlan_config.model_type = 'live3d';
    audWin.lanlan_config.live3d_sub_type = 'mmd';
    audHost.markActive('mmd', { source: 'audio-test' });
    audWin.appAudioPlayback.clearAudioQueueWithoutDecoderReset();
    assert.deepEqual(hostMmdLipStops, ['mmd']);
    cleanupAud();

    // (5C) tutorial/core/interaction-takeover.js face-forward lock routes through AvatarRuntimeHost.
    const mouseTrackingEvents = [];
    const { win: tutWin, doc: tutDoc, cleanup: cleanupTut } = createHostVm(
        [
            'static/avatar/avatar-runtime-host.js',
            'static/tutorial/core/interaction-takeover.js',
        ],
        {
            lanlan_config: { model_type: 'vrm' },
            vrmManager: {
                isMouseTrackingEnabled: () => true,
                setMouseTrackingEnabled() { throw new Error('legacy decoy vrmManager should not be used'); },
            },
        }
    );
    try {
        const vrmTutRef = {
            current: {
                _tracking: true,
                isMouseTrackingEnabled() { return this._tracking; },
                setMouseTrackingEnabled(v) {
                    this._tracking = Boolean(v);
                    mouseTrackingEvents.push(Boolean(v));
                },
            },
        };
        tutWin.AvatarRuntimeHost.registerAdapter(makeSimpleHostAdapter('vrm', vrmTutRef).adapter);
        tutWin.AvatarRuntimeHost.markActive('vrm', { source: 'tutorial-test' });
        assert.ok(tutWin.TutorialInteractionTakeover, 'TutorialInteractionTakeover must initialize');
        const takeover = tutWin.TutorialInteractionTakeover.createController({ window: tutWin, document: tutDoc });
        takeover.enableFaceForwardLock();
        assert.deepEqual(mouseTrackingEvents, [false], 'interaction-takeover enableFaceForwardLock must call AvatarRuntimeHost vrm manager.setMouseTrackingEnabled(false)');
        takeover.releaseFaceForwardLock();
        assert.deepEqual(mouseTrackingEvents, [false, true], 'interaction-takeover releaseFaceForwardLock must restore AvatarRuntimeHost vrm manager.setMouseTrackingEnabled(true)');
    } finally {
        cleanupTut();
    }

    // (5D) model-display.ts + return-transitions.ts (loaded via app-part-test-utils for dual-mode ESBUILD + TIER4 verification).
    const uiDoc = makeFakeDocument();
    uiDoc.getElementById('vrm-container').style.display = 'block';
    const vrmReturnSnaps = [];
    const uiWin = {
        document: uiDoc,
        innerWidth: 1280,
        innerHeight: 720,
        lanlan_config: { lanlan_name: 'Neko', model_type: 'vrm', live3d_sub_type: '' },
        vrmManager: {
            currentModel: { vrm: {} },
            interaction: { async _snapModelIntoScreen() { throw new Error('legacy decoy vrmManager should not be used'); } },
        },
        console: { log() {}, info() {}, warn() {}, error() {}, debug() {} },
        setTimeout: global.setTimeout.bind(global),
        clearTimeout: global.clearTimeout.bind(global),
        requestAnimationFrame: (cb) => global.setTimeout(() => cb(Date.now()), 0),
        cancelAnimationFrame: (id) => global.clearTimeout(id),
        getComputedStyle: (el) => ({ display: el?.style?.display || 'block', visibility: 'visible', opacity: '1' }),
        addEventListener() {},
        removeEventListener() {},
        dispatchEvent() { return true; },
    };
    uiWin.window = uiWin;
    const uiCtx = vm.createContext({
        window: uiWin,
        self: uiWin,
        document: uiDoc,
        console: uiWin.console,
        setTimeout: uiWin.setTimeout,
        clearTimeout: uiWin.clearTimeout,
        requestAnimationFrame: uiWin.requestAnimationFrame,
        cancelAnimationFrame: uiWin.cancelAnimationFrame,
        getComputedStyle: uiWin.getComputedStyle,
        fetch: async () => ({ ok: true, json: async () => ({ success: true }) }),
    });
    vm.runInContext(readRepoFile('static/avatar/avatar-runtime-host.js'), uiCtx, {
        filename: path.join(REPO_ROOT, 'static/avatar/avatar-runtime-host.js'),
    });
    const hostVrmReturnMgr = {
        currentModel: { vrm: {} },
        interaction: {
            async _snapModelIntoScreen() {
                vrmReturnSnaps.push('host-vrm');
                return false;
            },
        },
    };
    uiWin.AvatarRuntimeHost.registerAdapter(makeSimpleHostAdapter('vrm', { current: hostVrmReturnMgr }).adapter);
    uiWin.AvatarRuntimeHost.markActive('vrm', { source: 'ui-return-test' });
    const uiRt = {
        mod: {},
        S: {},
        waitForAnimationFrames: async () => {},
        isNativeReturnBallViewportSize: () => false,
        getPendingModelViewportRestoreBounds: () => null,
        isModelViewportRestored: () => true,
        isModelContainerVisible: (id) => uiDoc.getElementById(id)?.style?.display !== 'none',
    };
    runMigratedPartInContext('static/app/app-ui/return-transitions.js', uiCtx, { repoRoot: REPO_ROOT })
        .initReturnTransitions(uiRt);
    await uiRt.settleReturnedModelBounds(false);
    assert.deepEqual(vrmReturnSnaps, ['host-vrm'], 'return-transitions settleReturnedModelBounds must prefer AvatarRuntimeHost manager');

    // (5E) soccer-avatar-host.js prefers AvatarRuntimeHost for live2d & player vrm while keeping aiVrmManager isolated.
    let hostL2dPauseCalls = 0;
    let hostL2dResumeCalls = 0;
    const aiVrmMoods = [];
    const { win: socWin, doc: socDoc, cleanup: cleanupSoc } = createHostVm(
        [
            'static/avatar/avatar-runtime-host.js',
            'static/game/sdk/neko-minigame-avatar-host.js',
            'static/game/games/soccer/soccer-avatar-host.js',
        ],
        {
            AbortController,
            aiVrmManager: {
                expression: { setMood(m) { aiVrmMoods.push(m); } },
                pauseRendering() {},
                resumeRendering() {},
            },
        }
    );
    const socHostContainer = Object.assign(makeFakeElement('ai-l2d-container', 'block'), { clientWidth: 200, clientHeight: 300 });
    socDoc._elements.set('ai-l2d-container', socHostContainer);
    try {
        const socL2dMgr = {
            currentModel: { width: 200, height: 300, internalModel: { settings: { url: '/m.model3.json' } }, scale: { x: 1, y: 1, set() {} } },
            pixi_app: { renderer: { screen: { width: 200, height: 300 }, resize() {} } },
            async initPIXI() {},
            async loadModel() { return this.currentModel; },
            destroy() {},
        };
        socWin.AvatarRuntimeHost.registerAdapter(makeSimpleHostAdapter('live2d', { current: socL2dMgr }, {
            pauseRendering: () => { hostL2dPauseCalls += 1; },
            resumeRendering: () => { hostL2dResumeCalls += 1; },
        }).adapter);
        const soccerHost = socWin.createSoccerAvatarHost();
        const ctrl = await soccerHost.mount({
            slot: 'ai',
            model: { type: 'live2d', path: '/m.model3.json' },
            viewport: { mode: 'fixed', width: 200, height: 300 },
            fit: { mode: 'contain' },
            resize: { mode: 'fixed' },
        });
        await ctrl.pause();
        await ctrl.resume();
        assert.ok(hostL2dPauseCalls >= 1, 'soccer-avatar-host pause must invoke AvatarRuntimeHost live2d adapter');
        assert.ok(hostL2dResumeCalls >= 1, 'soccer-avatar-host resume must invoke AvatarRuntimeHost live2d adapter');
        soccerHost.dispose();
    } finally {
        cleanupSoc();
    }
});
