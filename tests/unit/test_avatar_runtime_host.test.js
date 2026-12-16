'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const REPO_ROOT = path.resolve(__dirname, '..', '..');

const {
    AVATAR_KINDS,
    REQUIRED_FRAME_PACING_METHODS,
    REQUIRED_ADAPTER_METHODS,
    normalizeAvatarKind,
    createAvatarRuntimeHost,
} = require(path.join(REPO_ROOT, 'static/avatar/avatar-runtime-host.js'));

function readRepoFile(relPath) {
    return fs.readFileSync(path.join(REPO_ROOT, relPath), 'utf8');
}

function makeClassList(initial = []) {
    const set = new Set(initial);
    return {
        add(...names) { names.forEach((n) => set.add(n)); },
        remove(...names) { names.forEach((n) => set.delete(n)); },
        contains(name) { return set.has(name); },
        toggle(name, force) {
            if (force === undefined) {
                if (set.has(name)) { set.delete(name); return false; }
                set.add(name); return true;
            }
            if (force) set.add(name);
            else set.delete(name);
            return Boolean(force);
        },
        toArray() { return Array.from(set); },
    };
}

function makeFakeElement(id = '', tagName = 'DIV') {
    const listeners = new Map();
    const attrs = new Map();
    return {
        id,
        tagName,
        style: {
            display: '',
            visibility: '',
            opacity: '',
            pointerEvents: '',
            setProperty(k, v) { this[k] = v; },
            removeProperty(k) { delete this[k]; },
        },
        dataset: {},
        classList: makeClassList(),
        children: [],
        removed: false,
        appendChild(child) { this.children.push(child); return child; },
        remove() { this.removed = true; },
        getAttribute(k) { return attrs.has(k) ? attrs.get(k) : null; },
        setAttribute(k, v) { attrs.set(k, String(v)); },
        removeAttribute(k) { attrs.delete(k); },
        hasAttribute(k) { return attrs.has(k); },
        querySelector() { return null; },
        querySelectorAll() { return []; },
        getBoundingClientRect() { return { left: 100, top: 80, right: 340, bottom: 480, width: 240, height: 400 }; },
        addEventListener(type, fn) {
            if (!listeners.has(type)) listeners.set(type, new Set());
            listeners.get(type).add(fn);
        },
        removeEventListener(type, fn) {
            listeners.get(type)?.delete(fn);
        },
    };
}

function makeEventBusWindow(extra = {}) {
    const listeners = new Map();
    const dispatched = [];
    const win = {
        innerWidth: 1280,
        innerHeight: 720,
        location: { pathname: '/', href: 'http://127.0.0.1:48911/' },
        CustomEvent: class CustomEvent {
            constructor(type, init = {}) {
                this.type = type;
                this.detail = init.detail;
            }
        },
        addEventListener(type, fn) {
            if (!listeners.has(type)) listeners.set(type, new Set());
            listeners.get(type).add(fn);
        },
        removeEventListener(type, fn) {
            listeners.get(type)?.delete(fn);
        },
        dispatchEvent(event) {
            dispatched.push(event);
            const set = listeners.get(event.type);
            if (set) {
                for (const fn of Array.from(set)) {
                    fn(event);
                }
            }
            return true;
        },
        getComputedStyle(el) {
            return (el && el.style) || {};
        },
        requestAnimationFrame(cb) {
            return setTimeout(() => cb(Date.now()), 0);
        },
        cancelAnimationFrame(id) {
            clearTimeout(id);
        },
        setTimeout,
        clearTimeout,
        setInterval,
        clearInterval,
        _dispatchedEvents: dispatched,
        _listeners: listeners,
        ...extra,
    };
    win.window = win;
    return win;
}

function makeFakeDocument() {
    const elements = new Map();
    for (const id of [
        'live2d-container', 'live2d-canvas',
        'vrm-container', 'vrm-canvas',
        'mmd-container', 'mmd-canvas',
        'pngtuber-container',
    ]) {
        elements.set(id, makeFakeElement(id));
    }
    const listeners = new Map();
    const body = makeFakeElement('body', 'BODY');
    const head = makeFakeElement('head', 'HEAD');
    const doc = {
        readyState: 'complete',
        visibilityState: 'visible',
        hidden: false,
        title: '',
        body,
        head,
        documentElement: makeFakeElement('html', 'HTML'),
        currentScript: null,
        getElementById(id) {
            return elements.get(id) || null;
        },
        querySelector(selector) {
            if (selector.startsWith('#')) return elements.get(selector.slice(1)) || null;
            return null;
        },
        querySelectorAll(selector) {
            return selector.split(',').map((s) => s.trim()).flatMap((s) => {
                if (s.startsWith('#')) {
                    const el = elements.get(s.slice(1));
                    return el ? [el] : [];
                }
                return [];
            });
        },
        createElement(tag) {
            return makeFakeElement('', String(tag).toUpperCase());
        },
        addEventListener(type, fn) {
            if (!listeners.has(type)) listeners.set(type, new Set());
            listeners.get(type).add(fn);
        },
        removeEventListener(type, fn) {
            listeners.get(type)?.delete(fn);
        },
        _elements: elements,
        _listeners: listeners,
    };
    return doc;
}

function makeValidAdapter(kind, overrides = {}) {
    const state = {
        mounted: false,
        locked: false,
        paused: false,
        _idleTickMode: false,
        _idleTickFps: null,
        unmountReasons: [],
        mountCalls: [],
        cleanupCalls: 0,
        boostCalls: [],
    };
    const drawable = { tagName: kind === 'pngtuber' ? 'IMG' : 'CANVAS', kind };
    const anchor = { left: 10, right: 210, top: 20, bottom: 320, width: 200, height: 300, centerX: 110, centerY: 170 };
    const manager = { kind, state };
    return {
        kind,
        containerId: `${kind}-container`,
        prefix: kind,
        state,
        getManager: () => manager,
        get _idleTickMode() { return state._idleTickMode; },
        get _idleTickFps() { return state._idleTickFps; },
        _enterIdleTickMode(fps = 30) { state._idleTickMode = true; state._idleTickFps = fps; },
        _exitIdleTickMode() { state._idleTickMode = false; state._idleTickFps = null; },
        _hasRenderActivity() { return false; },
        boostInteractiveFPS(ms) { state.boostCalls.push(ms); },
        isMounted() { return state.mounted; },
        mount(spec, guard) {
            state.mountCalls.push({ spec, token: guard?.token });
            state.mounted = true;
            state.paused = false;
            return { mounted: true };
        },
        unmount(reason) {
            state.unmountReasons.push(reason);
            state.mounted = false;
            state.paused = true;
        },
        pauseRendering() { state.paused = true; },
        resumeRendering() { state.paused = false; },
        cleanupUI() { state.cleanupCalls += 1; },
        setLocked(locked) { state.locked = Boolean(locked); },
        isLocked() { return state.locked; },
        getCaptureDrawable() { return state.mounted ? drawable : null; },
        getFloatingAnchor() { return state.mounted ? anchor : null; },
        ...overrides,
    };
}

function createDeferred() {
    let resolve;
    let reject;
    const promise = new Promise((res, rej) => {
        resolve = res;
        reject = rej;
    });
    return { promise, resolve, reject };
}

test('1. AvatarRuntimeHost validates symmetric adapter contract and exposes unified query/dispatch APIs', async () => {
    const win = makeEventBusWindow();
    const doc = makeFakeDocument();
    const host = createAvatarRuntimeHost({ window: win, document: doc });

    assert.deepEqual(AVATAR_KINDS, ['live2d', 'vrm', 'mmd', 'pngtuber']);
    assert.equal(normalizeAvatarKind('live3d', 'mmd'), 'mmd');
    assert.equal(normalizeAvatarKind('live3d', 'vrm'), 'vrm');
    assert.equal(normalizeAvatarKind('LIVE3D', ''), 'vrm');
    assert.equal(normalizeAvatarKind('pngtuber'), 'pngtuber');
    assert.equal(normalizeAvatarKind('unknown'), null);

    // Invalid adapter missing required methods or frame-pacing fields throws loudly.
    assert.throws(() => host.registerAdapter(null), TypeError);
    assert.throws(() => host.registerAdapter({ kind: 'bogus' }), TypeError);
    for (const method of [...REQUIRED_FRAME_PACING_METHODS, ...REQUIRED_ADAPTER_METHODS]) {
        const broken = makeValidAdapter('live2d');
        delete broken[method];
        assert.throws(() => host.registerAdapter(broken), TypeError, `missing ${method} must throw`);
    }
    const missingIdleProp = makeValidAdapter('live2d');
    delete missingIdleProp._idleTickMode;
    assert.throws(() => host.registerAdapter(missingIdleProp), TypeError);

    // Register all four symmetric adapters.
    const adapters = Object.fromEntries(AVATAR_KINDS.map((k) => [k, makeValidAdapter(k)]));
    const unregisters = AVATAR_KINDS.map((k) => host.registerAdapter(adapters[k]));
    assert.deepEqual(host.listRegisteredKinds(), ['live2d', 'vrm', 'mmd', 'pngtuber']);

    const events = [];
    const unsubscribe = host.subscribe((e) => events.push(e));

    const res = await host.activate({ kind: 'vrm', modelPath: '/user_vrm/demo.vrm' });
    assert.equal(res.ok, true);
    assert.equal(res.stale, false);
    assert.equal(res.kind, 'vrm');
    assert.equal(host.getActiveKind(), 'vrm');
    assert.equal(host.getActiveManager().kind, 'vrm');
    assert.equal(host.forActive((adapter) => adapter.kind), 'vrm');
    assert.deepEqual(host.forEachAdapter((adapter) => adapter.kind), ['live2d', 'vrm', 'mmd', 'pngtuber']);

    const drawable = host.getCaptureDrawable();
    assert.equal(drawable.kind, 'vrm');
    assert.equal(drawable.element.tagName, 'CANVAS');
    assert.equal(drawable.bounds.width, 200);

    const anchor = host.getFloatingAnchor();
    assert.equal(anchor.kind, 'vrm');
    assert.equal(anchor.bounds.centerX, 110);

    assert.ok(events.some((e) => e.type === 'switch-start' && e.kind === 'vrm'));
    assert.ok(events.some((e) => e.type === 'activated' && e.kind === 'vrm'));

    unsubscribe();
    unregisters.forEach((fn) => fn());
    assert.deepEqual(host.listRegisteredKinds(), []);
    host.destroy();
});

test('2. Real production scripts auto-register all 4 symmetric adapters and Live2D cleanupUI tears down timers/tickers/DOM', () => {
    const win = makeEventBusWindow({
        lanlan_config: { model_type: 'live2d', live3d_sub_type: '' },
        _cardExportPage: true, // Prevent automatic boot side-effects in VM harness.
        vrmModuleLoaded: true,
        mmdModuleLoaded: true,
    });
    const doc = makeFakeDocument();
    const timers = [];
    const clearedTimeouts = [];
    const clearedIntervals = [];
    let nextTimerId = 100;

    const sandbox = {
        window: win,
        document: doc,
        console: { log() {}, warn() {}, error() {}, debug() {}, info() {} },
        performance: { now: () => 1000 },
        CustomEvent: win.CustomEvent,
        Event: class Event { constructor(t) { this.type = t; } },
        AbortController,
        URL,
        Map,
        Set,
        Promise,
        Math,
        Number,
        Boolean,
        String,
        Object,
        Array,
        Date,
        RegExp,
        Error,
        TypeError,
        JSON,
        encodeURIComponent,
        decodeURIComponent,
        getComputedStyle: win.getComputedStyle,
        requestAnimationFrame: () => 1,
        cancelAnimationFrame: () => {},
        setTimeout: (fn, ms) => {
            const id = ++nextTimerId;
            timers.push({ id, type: 'timeout', fn, ms });
            return id;
        },
        clearTimeout: (id) => { clearedTimeouts.push(id); },
        setInterval: (fn, ms) => {
            const id = ++nextTimerId;
            timers.push({ id, type: 'interval', fn, ms });
            return id;
        },
        clearInterval: (id) => { clearedIntervals.push(id); },
        navigator: { userAgent: 'node-test' },
        localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
        AvatarButtonMixin: { apply() {} },
        AvatarPopupMixin: { apply() {} },
        PIXI: {
            live2d: { Live2DModel: { registerTicker() {} } },
            Ticker: { shared: { started: true, stop() {}, start() {} }, system: { started: true, stop() {}, start() {} } },
        },
        fetch: async () => ({ ok: false, status: 404, json: async () => ({}) }),
    };
    win.setTimeout = sandbox.setTimeout;
    win.clearTimeout = sandbox.clearTimeout;
    win.setInterval = sandbox.setInterval;
    win.clearInterval = sandbox.clearInterval;
    sandbox.globalThis = sandbox;
    sandbox.self = win;
    vm.createContext(sandbox);

    const scripts = [
        'static/avatar/avatar-runtime-host.js',
        'static/live2d/live2d-core.js',
        'static/live2d/live2d-ui-buttons.js',
        'static/live2d/live2d-init.js',
        'static/vrm/vrm-manager.js',
        'static/vrm/vrm-init.js',
        'static/mmd/mmd-manager.js',
        'static/mmd/mmd-init.js',
        'static/pngtuber-core.js',
    ];
    for (const rel of scripts) {
        vm.runInContext(readRepoFile(rel), sandbox, { filename: rel });
    }

    const host = win.AvatarRuntimeHost;
    assert.ok(host, 'window.AvatarRuntimeHost must be installed');
    assert.deepEqual(
        Array.from(host.listRegisteredKinds()),
        ['live2d', 'vrm', 'mmd', 'pngtuber'],
        'all four avatar adapters must auto-register'
    );

    // Verify every registered adapter satisfies the full symmetric contract.
    for (const kind of AVATAR_KINDS) {
        const adapter = host.getAdapter(kind);
        assert.ok(adapter, `adapter missing for ${kind}`);
        assert.equal(adapter.kind, kind);
        assert.equal(adapter.prefix, kind);
        assert.equal(adapter.containerId, `${kind}-container`);
        assert.ok('_idleTickMode' in adapter, `${kind} missing _idleTickMode`);
        assert.ok('_idleTickFps' in adapter, `${kind} missing _idleTickFps`);
        for (const fnName of [...REQUIRED_FRAME_PACING_METHODS, ...REQUIRED_ADAPTER_METHODS]) {
            assert.equal(typeof adapter[fnName], 'function', `${kind}.${fnName} must be a function`);
        }
    }

    // Verify four manager classes expose symmetric methods AND keep `isLocked` as a boolean field (no method collision).
    const managers = {
        live2d: win.live2dManager,
        vrm: new win.VRMManager(),
        mmd: new win.MMDManager(),
        pngtuber: new win.PNGTuberManager(),
    };
    for (const [kind, mgr] of Object.entries(managers)) {
        assert.equal(typeof mgr.cleanupUI, 'function', `${kind} manager missing cleanupUI()`);
        assert.equal(typeof mgr.pauseRendering, 'function', `${kind} manager missing pauseRendering()`);
        assert.equal(typeof mgr.resumeRendering, 'function', `${kind} manager missing resumeRendering()`);
        assert.equal(typeof mgr._enterIdleTickMode, 'function', `${kind} manager missing _enterIdleTickMode()`);
        assert.equal(typeof mgr._exitIdleTickMode, 'function', `${kind} manager missing _exitIdleTickMode()`);
        assert.equal(typeof mgr._hasRenderActivity, 'function', `${kind} manager missing _hasRenderActivity()`);
        assert.equal(typeof mgr.boostInteractiveFPS, 'function', `${kind} manager missing boostInteractiveFPS()`);
        assert.equal(typeof mgr.setLocked, 'function', `${kind} manager missing setLocked()`);
        assert.equal(typeof mgr.getCaptureDrawable, 'function', `${kind} manager missing getCaptureDrawable()`);
        assert.equal(typeof mgr.getFloatingAnchor, 'function', `${kind} manager missing getFloatingAnchor()`);
        assert.notEqual(typeof mgr.isLocked, 'function', `${kind} manager must NOT shadow boolean isLocked with a method`);
    }

    // Exercise Live2DManager.prototype.cleanupUI() directly to verify full teardown parity.
    const l2d = win.live2dManager;
    const removedTickers = [];
    let cleanupFloatingCalled = 0;
    let closeAllPopupsCalled = 0;
    const lockTicker = () => {};
    const btnTicker = () => {};
    const resizeHandler = () => {};
    const outsideHandler = () => {};
    win.addEventListener('resize', resizeHandler);
    doc.addEventListener('click', outsideHandler);

    l2d.pixi_app = { ticker: { remove(fn) { removedTickers.push(fn); } } };
    l2d._floatingButtonsShowTimer = 501;
    l2d._floatingButtonsAutoHideTimer = 502;
    l2d.tutorialProtectionTimer = 503;
    l2d._floatingButtonsResizeHandler = resizeHandler;
    l2d._outsideClickHandler = outsideHandler;
    l2d._lockIconTicker = lockTicker;
    l2d._floatingButtonsTicker = btnTicker;
    l2d._floatingButtonsLastLeft = 42;
    l2d._lockIconLastOpacity = '0.3';
    l2d.closeAllPopups = () => { closeAllPopupsCalled += 1; };
    l2d.cleanupFloatingButtons = () => { cleanupFloatingCalled += 1; };

    l2d.cleanupUI();

    assert.ok(clearedTimeouts.includes(501), 'must clear _floatingButtonsShowTimer');
    assert.ok(clearedTimeouts.includes(502), 'must clear _floatingButtonsAutoHideTimer');
    assert.ok(clearedIntervals.includes(503), 'must clear tutorialProtectionTimer');
    assert.equal(l2d._floatingButtonsShowTimer, null);
    assert.equal(l2d._floatingButtonsAutoHideTimer, null);
    assert.equal(l2d.tutorialProtectionTimer, null);
    assert.equal(l2d._floatingButtonsResizeHandler, null);
    assert.equal(l2d._outsideClickHandler, null);
    assert.equal(win._listeners.get('resize')?.has(resizeHandler), false);
    assert.equal(doc._listeners.get('click')?.has(outsideHandler), false);
    assert.deepEqual(removedTickers, [lockTicker, btnTicker]);
    assert.equal(l2d._floatingButtonsLastLeft, undefined);
    assert.equal(l2d._lockIconLastOpacity, undefined);
    assert.equal(closeAllPopupsCalled, 1);
    assert.equal(cleanupFloatingCalled, 1);

    host.destroy();
});

test('3. Counterexample #8: hung VRM GLTFLoader superseded by switch back to Live2D without blocking or freezing PIXI global tickers', async () => {
    const win = makeEventBusWindow({
        __LANLAN_IS_ELECTRON_PET__: true,
        lanlan_config: { model_type: 'live2d', live3d_sub_type: '' },
        _cardExportPage: true,
        vrmModuleLoaded: true,
    });
    const doc = makeFakeDocument();

    // Fake global PIXI tickers simulating Pet window hold/release invariant (live2d-core.js:440-453).
    const sharedTicker = { started: true, stop() { this.started = false; }, start() { this.started = true; } };
    const systemTicker = { started: true, stop() { this.started = false; }, start() { this.started = true; } };
    let globalsHeld = false;

    const sandboxTimers = new Set();
    const sandboxIntervals = new Set();
    const trackedSetTimeout = (fn, ms) => {
        const id = setTimeout(() => {
            sandboxTimers.delete(id);
            fn();
        }, ms);
        sandboxTimers.add(id);
        return id;
    };
    const trackedClearTimeout = (id) => {
        sandboxTimers.delete(id);
        clearTimeout(id);
    };
    const trackedSetInterval = (fn, ms) => {
        const id = setInterval(fn, ms);
        sandboxIntervals.add(id);
        return id;
    };
    const trackedClearInterval = (id) => {
        sandboxIntervals.delete(id);
        clearInterval(id);
    };

    const sandbox = {
        window: win,
        document: doc,
        console: { log() {}, warn() {}, error() {}, debug() {}, info() {} },
        performance: { now: () => 1000 },
        CustomEvent: win.CustomEvent,
        AbortController,
        URL,
        Map,
        Set,
        Promise,
        Math,
        Number,
        Boolean,
        String,
        Object,
        Array,
        Date,
        RegExp,
        Error,
        TypeError,
        JSON,
        encodeURIComponent,
        decodeURIComponent,
        getComputedStyle: win.getComputedStyle,
        requestAnimationFrame: () => 1,
        cancelAnimationFrame: () => {},
        setTimeout: trackedSetTimeout,
        clearTimeout: trackedClearTimeout,
        setInterval: trackedSetInterval,
        clearInterval: trackedClearInterval,
        navigator: { userAgent: 'node-test' },
        localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
        AvatarButtonMixin: { apply() {} },
        AvatarPopupMixin: { apply() {} },
        PIXI: {
            live2d: { Live2DModel: { registerTicker() {} } },
            Ticker: { shared: sharedTicker, system: systemTicker },
        },
        fetch: async () => ({ ok: false, status: 404, json: async () => ({}) }),
    };
    sandbox.globalThis = sandbox;
    sandbox.self = win;
    vm.createContext(sandbox);

    vm.runInContext(readRepoFile('static/avatar/avatar-runtime-host.js'), sandbox, { filename: 'static/avatar/avatar-runtime-host.js' });
    vm.runInContext(readRepoFile('static/live2d/live2d-core.js'), sandbox, { filename: 'static/live2d/live2d-core.js' });
    vm.runInContext(readRepoFile('static/live2d/live2d-ui-buttons.js'), sandbox, { filename: 'static/live2d/live2d-ui-buttons.js' });
    vm.runInContext(readRepoFile('static/live2d/live2d-init.js'), sandbox, { filename: 'static/live2d/live2d-init.js' });
    vm.runInContext(readRepoFile('static/vrm/vrm-init.js'), sandbox, { filename: 'static/vrm/vrm-init.js' });

    const host = win.AvatarRuntimeHost;
    const l2d = win.live2dManager;

    // Wire Live2D ticker with the exact Pet-window stop/start hold/release invariant.
    const appTicker = {
        started: true,
        stop() {
            this.started = false;
            globalsHeld = true;
            sharedTicker.stop();
            systemTicker.stop();
        },
        start() {
            this.started = true;
            if (globalsHeld) {
                globalsHeld = false;
                sharedTicker.start();
                systemTicker.start();
            }
        },
        remove() {},
    };
    const l2dCanvas = doc.getElementById('live2d-canvas');
    l2d.pixi_app = { ticker: appTicker, view: l2dCanvas };
    l2d.currentModel = { name: 'mao-initial', destroyed: false };
    l2d.getCurrentModel = () => l2d.currentModel;
    l2d.getEmotionMapping = () => ({});
    l2d.getModelScreenBounds = () => ({ left: 20, right: 220, top: 40, bottom: 440, width: 200, height: 400, centerX: 120, centerY: 240 });
    l2d.ensurePIXIReady = async () => {};
    l2d.removeModel = async () => {
        // Real removeModel internally calls start() before unmount's final pauseRendering() re-holds globals.
        appTicker.start();
        l2d.currentModel = null;
    };
    l2d.loadModel = async (modelPath) => {
        l2d.currentModel = { name: modelPath, destroyed: false };
        return l2d.currentModel;
    };
    let stopGovernorCalls = 0;
    l2d._stopIdleFpsGovernor = () => {
        stopGovernorCalls += 1;
        l2d._idleTickMode = false;
        l2d._idleTickFps = null;
        if (globalsHeld) {
            globalsHeld = false;
            sharedTicker.start();
            systemTicker.start();
        }
    };

    // Stub VRMManager whose loadModel hangs on a slow GLTFLoader.
    const hungVrmDeferred = createDeferred();
    let vrmRetireCount = 0;
    let vrmCleanupUiCount = 0;
    win.VRMManager = class StubVRMManager {
        constructor() {
            this._isInitialized = false;
            this._isDisposed = false;
            this._isLoadingModel = false;
            this._activeLoadToken = 0;
            this._idleTickMode = false;
            this._idleTickFps = null;
            this.currentModel = null;
            this.scene = {};
            this.camera = {};
            this.renderer = { domElement: doc.getElementById('vrm-canvas') };
        }
        async initThreeJS() { this._isInitialized = true; }
        async loadModel(url) {
            const myToken = ++this._activeLoadToken;
            this._isLoadingModel = true;
            await hungVrmDeferred.promise;
            this._isLoadingModel = false;
            if (myToken !== this._activeLoadToken) {
                return null;
            }
            this.currentModel = { url, vrm: { scene: {} } };
            return this.currentModel;
        }
        retireAfterNonVrmCommit() {
            vrmRetireCount += 1;
            ++this._activeLoadToken;
            this._isLoadingModel = false;
            this.currentModel = null;
        }
        pauseRendering() { this._idleTickMode = false; }
        cleanupUI() { vrmCleanupUiCount += 1; }
    };

    host.markActive('live2d', { modelPath: 'mao-initial' });
    assert.equal(host.getActiveKind(), 'live2d');

    // Step 1: Switch to slow/hung VRM (do NOT await it; it hangs in GLTFLoader).
    const vrmSwitchPromise = host.activate({ kind: 'vrm', modelPath: '/user_vrm/hung.vrm' });
    // Flush microtasks so Live2D unmounts and VRM enters hung loadModel.
    await new Promise((r) => setImmediate(r));

    assert.equal(sharedTicker.started, false, 'switching out of Live2D must hold PIXI.Ticker.shared');
    assert.equal(systemTicker.started, false, 'switching out of Live2D must hold PIXI.Ticker.system');
    assert.equal(doc.getElementById('live2d-container').style.display, 'none');

    // Step 2: While VRM is STILL hung, switch back to Live2D immediately (zero serial queue!).
    const live2dSwitchResult = await host.activate({ kind: 'live2d', modelPath: '/static/live2d/mao/mao.model3.json' });
    assert.equal(live2dSwitchResult.ok, true);
    assert.equal(live2dSwitchResult.stale, false);
    assert.equal(host.getActiveKind(), 'live2d');
    assert.ok(host.getSwitchToken() >= 2);
    assert.ok(vrmRetireCount >= 1, 'VRM must be retired synchronously when Live2D supersedes it');
    assert.ok(vrmCleanupUiCount >= 1, 'VRM UI must be cleaned up');
    assert.equal(sharedTicker.started, true, 'switching back to Live2D must release PIXI.Ticker.shared');
    assert.equal(systemTicker.started, true, 'switching back to Live2D must release PIXI.Ticker.system');
    assert.equal(doc.getElementById('live2d-container').style.display, 'block');
    assert.equal(doc.getElementById('vrm-container').style.display, 'none');
    assert.equal(host.getCaptureDrawable().kind, 'live2d');

    // Step 3: Now the hung VRM GLTFLoader finally resolves late — must bail as stale without clobbering Live2D.
    hungVrmDeferred.resolve();
    const staleVrmResult = await vrmSwitchPromise;
    assert.equal(staleVrmResult.ok, false);
    assert.equal(staleVrmResult.stale, true);
    assert.equal(staleVrmResult.kind, 'vrm');
    assert.equal(host.getActiveKind(), 'live2d');
    assert.equal(doc.getElementById('live2d-container').style.display, 'block');
    assert.equal(doc.getElementById('vrm-container').style.display, 'none');

    // Step 4: Deactivating Live2D with 'dispose' must release global PIXI tickers (never leave frozen).
    appTicker.stop(); // Simulate stopped ticker before dispose.
    assert.equal(sharedTicker.started, false);
    await host.deactivate('live2d', 'dispose');
    assert.equal(stopGovernorCalls, 1, 'dispose unmount must call _stopIdleFpsGovernor()');
    assert.equal(sharedTicker.started, true, 'dispose must release PIXI.Ticker.shared');
    assert.equal(systemTicker.started, true, 'dispose must release PIXI.Ticker.system');

    host.destroy();
    for (const id of sandboxTimers) clearTimeout(id);
    for (const id of sandboxIntervals) clearInterval(id);
});

test('4. Monotonic switchToken isolates concurrent same-kind and async-unmount races without clobbering newer winners', async () => {
    const win = makeEventBusWindow();
    const doc = makeFakeDocument();
    const host = createAvatarRuntimeHost({ window: win, document: doc });

    const firstMount = createDeferred();
    const secondMount = createDeferred();
    let mountCount = 0;

    const live2d = makeValidAdapter('live2d', {
        mount(spec) {
            mountCount += 1;
            const d = mountCount === 1 ? firstMount : secondMount;
            return d.promise.then(() => {
                live2d.state.mounted = true;
                return { modelPath: spec.modelPath };
            });
        },
    });
    const slowUnmount = createDeferred();
    let slowUnmountPending = slowUnmount;
    const mmd = makeValidAdapter('mmd', {
        unmount(reason) {
            mmd.state.unmountReasons.push(reason);
            const currentDeferred = slowUnmountPending;
            if (!currentDeferred) {
                mmd.state.mounted = false;
                return;
            }
            return currentDeferred.promise.then(() => {
                mmd.state.mounted = false;
            });
        },
    });
    const pngtuber = makeValidAdapter('pngtuber');

    host.registerAdapter(live2d);
    host.registerAdapter(mmd);
    host.registerAdapter(pngtuber);

    // Same-kind concurrent reload: B finishes first, A resolves late -> A MUST NOT unmount B!
    const pA = host.activate({ kind: 'live2d', modelPath: 'A.model3.json', forceUnmountOthers: false });
    const pB = host.activate({ kind: 'live2d', modelPath: 'B.model3.json', forceUnmountOthers: false });

    secondMount.resolve();
    const resB = await pB;
    assert.equal(resB.ok, true);
    assert.equal(resB.stale, false);
    assert.equal(host.getActiveMeta().modelPath, 'B.model3.json');

    firstMount.resolve();
    const resA = await pA;
    assert.equal(resA.ok, false);
    assert.equal(resA.stale, true);
    assert.equal(live2d.state.unmountReasons.length, 0, 'stale same-kind activation must NOT unmount newer same-kind winner');
    assert.equal(host.getActiveKind(), 'live2d');
    assert.equal(host.getActiveMeta().modelPath, 'B.model3.json');

    // Race during async unmountOthers: switch to pngtuber awaits mmd slow unmount; superseded by live2d mid-unmount.
    mmd.state.mounted = true;
    const stalePngSwitch = host.activate({ kind: 'pngtuber' });
    await new Promise((r) => setImmediate(r));
    const finalSwitch = host.activate({ kind: 'live2d', modelPath: 'C.model3.json', forceUnmountOthers: false });

    slowUnmount.resolve();
    const [stalePngResult, finalRes] = await Promise.all([stalePngSwitch, finalSwitch]);
    assert.equal(finalRes.ok, true);
    assert.equal(stalePngResult.ok, false);
    assert.equal(stalePngResult.stale, true);
    assert.equal(pngtuber.state.mountCalls.length, 0, 'superseded switch during unmountOthers must never invoke target mount()');
    assert.equal(host.getActiveKind(), 'live2d');

    // Race during async unmountOthers returning to same kind: mmd -> pngtuber (slow unmount) -> mmd wins -> slow unmount resolves late.
    slowUnmountPending = null;
    await host.activate({ kind: 'mmd', modelPath: 'mmd-1.pmx', forceUnmountOthers: false });
    assert.equal(host.getActiveKind(), 'mmd');
    const slowUnmount2 = createDeferred();
    slowUnmountPending = slowUnmount2;
    const staleSwitchOut = host.activate({ kind: 'pngtuber' });
    await new Promise((r) => setImmediate(r));
    const bounceBackMmd = await host.activate({ kind: 'mmd', modelPath: 'mmd-2.pmx', forceUnmountOthers: false });
    assert.equal(bounceBackMmd.ok, true);
    assert.equal(host.getActiveKind(), 'mmd');
    slowUnmount2.resolve();
    const staleOutRes = await staleSwitchOut;
    assert.equal(staleOutRes.stale, true);
    assert.equal(host.getActiveKind(), 'mmd', 'stale async unmountOthers must not clear newer same-kind activeKind');

    // Race during async deactivate: deactivate('mmd') awaits while newer activate('mmd') wins -> must not clear activeKind.
    const slowDeactivate = createDeferred();
    slowUnmountPending = slowDeactivate;
    const staleDeactivatePromise = host.deactivate('mmd', 'dispose');
    await new Promise((r) => setImmediate(r));
    const reactivatedMmd = await host.activate({ kind: 'mmd', modelPath: 'mmd-3.pmx', forceUnmountOthers: false });
    assert.equal(reactivatedMmd.ok, true);
    assert.equal(host.getActiveKind(), 'mmd');
    slowDeactivate.resolve();
    const deactivateResult = await staleDeactivatePromise;
    assert.equal(deactivateResult, false);
    assert.equal(host.getActiveKind(), 'mmd', 'stale async deactivate must not clear newer activeKind');

    host.destroy();
});

test('5. Unified neko:avatar-floating-buttons-ready and legacy live2d-floating-buttons-ready fire exactly once per avatar kind', () => {
    const win = makeEventBusWindow({ lanlan_config: { model_type: 'live2d', live3d_sub_type: '' } });
    const doc = makeFakeDocument();
    const host = createAvatarRuntimeHost({ window: win, document: doc });

    for (const kind of AVATAR_KINDS) {
        host.registerAdapter(makeValidAdapter(kind));
    }

    const unifiedEvents = [];
    const legacyEvents = [];
    win.addEventListener('neko:avatar-floating-buttons-ready', (e) => unifiedEvents.push(e.detail));
    win.addEventListener('live2d-floating-buttons-ready', (e) => legacyEvents.push(e.detail));

    // 1) Live2D path via emitFloatingButtonsReady
    host.markActive('live2d');
    host.emitFloatingButtonsReady('live2d', host.getAdapter('live2d').getManager());
    assert.equal(unifiedEvents.length, 1);
    assert.equal(legacyEvents.length, 1);
    assert.equal(unifiedEvents[0].kind, 'live2d');

    // 2) PNGTuber path via notifyFloatingButtonsReady({ expectLegacyEvent: true }) + direct legacy dispatch
    host.markActive('pngtuber');
    host.notifyFloatingButtonsReady('pngtuber', host.getAdapter('pngtuber').getManager(), { expectLegacyEvent: true });
    win.dispatchEvent(new win.CustomEvent('live2d-floating-buttons-ready'));
    assert.equal(unifiedEvents.length, 2, 'PNGTuber must not double-fire unified event');
    assert.equal(legacyEvents.length, 2);
    assert.equal(unifiedEvents[1].kind, 'pngtuber');

    // 3) VRM path via legacy dispatch (vrm-ui-buttons.js) bridged automatically to unified event
    host.markActive('vrm');
    win.dispatchEvent(new win.CustomEvent('live2d-floating-buttons-ready'));
    assert.equal(unifiedEvents.length, 3);
    assert.equal(legacyEvents.length, 3);
    assert.equal(unifiedEvents[2].kind, 'vrm');
    assert.equal(unifiedEvents[2].bridgedFromLegacy, true);

    // 4) MMD path via legacy dispatch (mmd-ui-buttons.js) bridged automatically to unified event
    host.markActive('mmd');
    win.dispatchEvent(new win.CustomEvent('live2d-floating-buttons-ready'));
    assert.equal(unifiedEvents.length, 4);
    assert.equal(legacyEvents.length, 4);
    assert.equal(unifiedEvents[3].kind, 'mmd');
    assert.equal(unifiedEvents[3].bridgedFromLegacy, true);

    host.destroy();
});

test('6. Boundary hygiene: C5 cleanup, zero PNGTuber #live2d-canvas mutation, zero host rAF/interval/pointerEvents, and template/router wiring', () => {
    const hostSrc = readRepoFile('static/avatar/avatar-runtime-host.js');
    assert.equal(/\brequestAnimationFrame\s*\(/.test(hostSrc), false, 'AvatarRuntimeHost must not own any rAF loop');
    assert.equal(/\bsetInterval\s*\(/.test(hostSrc), false, 'AvatarRuntimeHost must not own any setInterval loop');
    assert.equal(/\.style\.pointerEvents\s*=/.test(hostSrc), false, 'AvatarRuntimeHost must not write inline style.pointerEvents');

    const live2dCoreSrc = readRepoFile('static/live2d/live2d-core.js');
    const syncStart = live2dCoreSrc.indexOf('_syncButtonStatesWithGlobalState()');
    const syncEnd = live2dCoreSrc.indexOf('setMouseTrackingEnabled(', syncStart);
    assert.ok(syncStart > 0 && syncEnd > syncStart);
    const syncSlice = live2dCoreSrc.slice(syncStart, syncEnd);
    assert.ok(syncSlice.includes('sessionControl.isScreenSharing()'), 'C5 must read canonical isScreenSharing()');
    assert.equal(syncSlice.includes('isStopDisabled'), false, 'C5 must remove !isStopDisabled() heuristic');
    assert.equal(syncSlice.includes('getState'), false, 'C5 must remove redundant getState() fallback boilerplate');

    const pngtuberSrc = readRepoFile('static/pngtuber-core.js');
    assert.equal(pngtuberSrc.includes('live2d-canvas'), false, 'pngtuber-core.js must not directly touch #live2d-canvas');

    const indexHtml = readRepoFile('templates/index.html');
    const hostScriptIdx = indexHtml.indexOf('/static/avatar/avatar-runtime-host.js?v={{ static_asset_version }}');
    const live2dCoreIdx = indexHtml.indexOf('/static/live2d/live2d-core.js?v={{ static_asset_version }}');
    const pngtuberIdx = indexHtml.indexOf('/static/pngtuber-core.js?v={{ static_asset_version }}');
    const live2dInitIdx = indexHtml.indexOf('/static/live2d/live2d-init.js?v={{ static_asset_version }}');
    const indexJsIdx = indexHtml.indexOf('/static/js/index.js?v={{ static_asset_version }}');
    const vrmInitIdx = indexHtml.indexOf('/static/vrm/vrm-init.js?v={{ static_asset_version }}');
    const mmdInitIdx = indexHtml.indexOf('/static/mmd/mmd-init.js?v={{ static_asset_version }}');
    assert.ok(hostScriptIdx > 0, 'templates/index.html must load avatar-runtime-host.js');
    assert.ok(hostScriptIdx < live2dCoreIdx, 'avatar-runtime-host.js must load before live2d-core.js');
    assert.ok(hostScriptIdx < pngtuberIdx && hostScriptIdx < live2dInitIdx, 'avatar-runtime-host.js must load before avatar adapters');
    assert.ok(hostScriptIdx < indexJsIdx && hostScriptIdx < vrmInitIdx && hostScriptIdx < mmdInitIdx);

    const pagesRouter = readRepoFile('main_routers/pages_router.py');
    assert.ok(
        pagesRouter.includes('"static/avatar/avatar-runtime-host.js"'),
        'pages_router.py must include static/avatar/avatar-runtime-host.js in asset version paths'
    );

    const indexJs = readRepoFile('static/js/index.js');
    assert.ok(indexJs.includes('window.AvatarRuntimeHost'), 'static/js/index.js must integrate AvatarRuntimeHost');
    assert.ok(indexJs.includes('avatarHost.activate('), 'static/js/index.js must route switching through AvatarRuntimeHost.activate()');
});
