'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { flatDomainScript } = require('../helpers/flat-domain-source.cjs');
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

function extractBraced(slice) {
    const firstBrace = slice.indexOf('{');
    assert.ok(firstBrace >= 0, 'extractBraced: opening brace not found');
    let depth = 0;
    let inSingle = false;
    let inDouble = false;
    let inTemplate = false;
    let inLineComment = false;
    let inBlockComment = false;
    for (let i = firstBrace; i < slice.length; i += 1) {
        const ch = slice[i];
        const next = slice[i + 1];
        if (inLineComment) {
            if (ch === '\n') inLineComment = false;
            continue;
        }
        if (inBlockComment) {
            if (ch === '*' && next === '/') {
                inBlockComment = false;
                i += 1;
            }
            continue;
        }
        if (inSingle) {
            if (ch === '\\') { i += 1; continue; }
            if (ch === '\'') inSingle = false;
            continue;
        }
        if (inDouble) {
            if (ch === '\\') { i += 1; continue; }
            if (ch === '"') inDouble = false;
            continue;
        }
        if (inTemplate) {
            if (ch === '\\') { i += 1; continue; }
            if (ch === '`') inTemplate = false;
            continue;
        }
        if (ch === '/' && next === '/') { inLineComment = true; i += 1; continue; }
        if (ch === '/' && next === '*') { inBlockComment = true; i += 1; continue; }
        if (ch === '\'') { inSingle = true; continue; }
        if (ch === '"') { inDouble = true; continue; }
        if (ch === '`') { inTemplate = true; continue; }
        if (ch === '{') depth += 1;
        else if (ch === '}') {
            depth -= 1;
            if (depth === 0) return slice.slice(0, i + 1);
        }
    }
    assert.fail('extractBraced: matching closing brace not found');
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
            if (spec && spec.prepareOnly === true) {
                return { prepared: true };
            }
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

    // Fake global PIXI tickers driven by real live2d-core.js _holdGlobalTickers / _releaseGlobalTickers.
    const sharedTicker = { started: true, maxFPS: 0, stop() { this.started = false; }, start() { this.started = true; } };
    const systemTicker = { started: true, maxFPS: 0, stop() { this.started = false; }, start() { this.started = true; } };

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

    // Wire Live2D ticker to production live2d-core.js _holdGlobalTickers / _releaseGlobalTickers
    // (mirroring live2d-core.js:440-453) without manually mutating sharedTicker/systemTicker in _stopIdleFpsGovernor.
    const appTicker = {
        started: true,
        stop() {
            l2d._exitIdleTickMode({ restartGlobals: false });
            l2d._holdGlobalTickers();
            this.started = false;
        },
        start() {
            l2d._exitIdleTickMode();
            l2d._releaseGlobalTickers();
            this.started = true;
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
    const origStopGovernor = l2d._stopIdleFpsGovernor.bind(l2d);
    l2d._stopIdleFpsGovernor = () => {
        stopGovernorCalls += 1;
        return origStopGovernor();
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

    try {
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

        // Step 4: Deactivating Live2D with 'dispose' must stop app ticker, call _stopIdleFpsGovernor(),
        // and release global PIXI tickers (never leave frozen), and remounting must restore governor.
        appTicker.stop(); // Simulate stopped ticker before dispose.
        assert.equal(sharedTicker.started, false);
        const stopCallsBeforeDispose = stopGovernorCalls;
        await host.deactivate('live2d', 'dispose');
        assert.equal(stopGovernorCalls, stopCallsBeforeDispose + 1, 'dispose unmount must call _stopIdleFpsGovernor()');
        assert.equal(appTicker.started, false, 'dispose unmount must stop pixi_app.ticker');
        assert.equal(sharedTicker.started, true, 'dispose must release PIXI.Ticker.shared');
        assert.equal(systemTicker.started, true, 'dispose must release PIXI.Ticker.system');
        assert.equal(win.live2dManager._idleFpsGovernorTimer, null, 'dispose must clear governor timer');
    } finally {
        host.destroy();
        for (const id of sandboxTimers) clearTimeout(id);
        for (const id of sandboxIntervals) clearInterval(id);
    }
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
        unmount(reason, ctx) {
            mmd.state.unmountReasons.push(reason);
            const currentDeferred = slowUnmountPending;
            if (!currentDeferred) {
                if (!ctx || typeof ctx.isStale !== 'function' || !ctx.isStale()) {
                    mmd.state.mounted = false;
                }
                return;
            }
            return currentDeferred.promise.then(() => {
                if (ctx && typeof ctx.isStale === 'function' && ctx.isStale()) {
                    return;
                }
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
    assert.equal(mmd.isMounted(), true, 'stale async unmountOthers must leave newer MMD mounted');
    assert.equal(host.getCaptureDrawable()?.kind, 'mmd', 'newer MMD must remain capturable after stale unmountOthers');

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
    assert.equal(mmd.isMounted(), true, 'stale async deactivate must leave newer MMD mounted');
    assert.equal(host.getCaptureDrawable()?.kind, 'mmd', 'newer MMD must remain capturable after stale deactivate');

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

function createProductionVmHarness({
    scripts,
    winExtra = {},
    sandboxExtra = {},
    clockRef = null,
} = {}) {
    const win = makeEventBusWindow({
        lanlan_config: { model_type: 'live2d', live3d_sub_type: '' },
        _cardExportPage: true,
        vrmModuleLoaded: true,
        mmdModuleLoaded: true,
        ...winExtra,
    });
    const doc = makeFakeDocument();
    const pendingTimeouts = new Map();
    const pendingIntervals = new Map();
    const clearedTimeouts = [];
    const clearedIntervals = [];
    let nextTimerId = 1000;
    const nowFn = () => (clockRef ? clockRef.now : 1000);

    const sandbox = {
        window: win,
        document: doc,
        console: { log() {}, warn() {}, error() {}, debug() {}, info() {} },
        performance: { now: nowFn },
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
        requestAnimationFrame: (cb) => {
            const id = ++nextTimerId;
            pendingTimeouts.set(id, { cb, ms: 16, raf: true });
            return id;
        },
        cancelAnimationFrame: (id) => {
            pendingTimeouts.delete(id);
            clearedTimeouts.push(id);
        },
        setTimeout: (fn, ms) => {
            const id = ++nextTimerId;
            pendingTimeouts.set(id, { fn, ms });
            return id;
        },
        clearTimeout: (id) => {
            pendingTimeouts.delete(id);
            clearedTimeouts.push(id);
        },
        setInterval: (fn, ms) => {
            const id = ++nextTimerId;
            pendingIntervals.set(id, { fn, ms });
            return id;
        },
        clearInterval: (id) => {
            pendingIntervals.delete(id);
            clearedIntervals.push(id);
        },
        navigator: { userAgent: 'node-test' },
        localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
        AvatarButtonMixin: { apply() {} },
        AvatarPopupMixin: { apply() {} },
        PIXI: {
            live2d: { Live2DModel: { registerTicker() {} } },
            Ticker: {
                shared: { started: true, stop() { this.started = false; }, start() { this.started = true; } },
                system: { started: true, stop() { this.started = false; }, start() { this.started = true; } },
            },
        },
        fetch: async () => ({ ok: false, status: 404, json: async () => ({}) }),
        ...sandboxExtra,
    };
    win.setTimeout = sandbox.setTimeout;
    win.clearTimeout = sandbox.clearTimeout;
    win.setInterval = sandbox.setInterval;
    win.clearInterval = sandbox.clearInterval;
    win.requestAnimationFrame = sandbox.requestAnimationFrame;
    win.cancelAnimationFrame = sandbox.cancelAnimationFrame;
    win.performance = sandbox.performance;
    sandbox.globalThis = sandbox;
    sandbox.self = win;
    vm.createContext(sandbox);

    for (const rel of scripts) {
        vm.runInContext(readRepoFile(rel), sandbox, { filename: rel });
    }

    return {
        win,
        doc,
        sandbox,
        pendingTimeouts,
        pendingIntervals,
        clearedTimeouts,
        clearedIntervals,
        cleanup() {
            win.AvatarRuntimeHost?.destroy?.();
            pendingTimeouts.clear();
            pendingIntervals.clear();
        },
    };
}

test('7. Same-tick Live2D->VRM->Live2D bounce-back guards async finalizeTicker AND VRM dispose cleans window.vrmManager & residual UI', async () => {
    const sharedTicker = { started: true, stop() { this.started = false; }, start() { this.started = true; } };
    const systemTicker = { started: true, stop() { this.started = false; }, start() { this.started = true; } };
    let globalsHeld = false;

    const harness = createProductionVmHarness({
        scripts: [
            'static/avatar/avatar-runtime-host.js',
            'static/live2d/live2d-core.js',
            'static/live2d/live2d-ui-buttons.js',
            'static/live2d/live2d-init.js',
            'static/vrm/vrm-init.js',
        ],
        winExtra: { __LANLAN_IS_ELECTRON_PET__: true },
        sandboxExtra: {
            PIXI: {
                live2d: { Live2DModel: { registerTicker() {} } },
                Ticker: { shared: sharedTicker, system: systemTicker },
            },
        },
    });
    const { win, doc } = harness;
    try {
        const host = win.AvatarRuntimeHost;
        const l2d = win.live2dManager;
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
        l2d.pixi_app = { ticker: appTicker, view: doc.getElementById('live2d-canvas') };
        l2d.currentModel = { name: 'mao-1', destroyed: false };
        l2d.getCurrentModel = () => l2d.currentModel;
        l2d.ensurePIXIReady = async () => {};
        const removeDeferred = createDeferred();
        l2d.removeModel = () => {
            const modelToRemove = l2d.currentModel;
            return removeDeferred.promise.then(() => {
                appTicker.start();
                if (l2d.currentModel === modelToRemove) {
                    l2d.currentModel = null;
                }
            });
        };
        l2d.loadModel = async (p) => {
            l2d.currentModel = { name: p, destroyed: false };
            appTicker.start();
            return l2d.currentModel;
        };

        host.markActive('live2d', { modelPath: 'mao-1' });

        // Kick off Live2D -> VRM (live2d.unmount enters pending removeModel Promise),
        // then bounce back to Live2D in the SAME tick and finish mounting BEFORE the stale removeModel settles.
        const vrmAttempt = host.activate({ kind: 'vrm', prepareOnly: true });
        const bounceBack = host.activate({ kind: 'live2d', modelPath: 'mao-2.model3.json' });
        const live2dRes = await bounceBack;
        assert.equal(live2dRes.ok, true);
        assert.equal(appTicker.started, true);

        // Now resolve the stale async removeModel from the superseded VRM switch AFTER bounce-back already mounted.
        removeDeferred.resolve();
        const vrmRes = await vrmAttempt;
        // Flush any chained .then(() => finalizeTicker(true)) microtasks.
        await new Promise((r) => setImmediate(r));

        assert.equal(vrmRes.stale, true);
        assert.equal(host.getActiveKind(), 'live2d');
        assert.equal(l2d.currentModel?.name, 'mao-2.model3.json', 'stale async removeModel must NOT null newer mounted model');
        assert.equal(host.getAdapter('live2d').isMounted(), true, 'live2d adapter must remain mounted after bounce-back');
        const live2dCapture = host.getCaptureDrawable();
        assert.equal(live2dCapture?.kind, 'live2d', 'newer Live2D must remain capturable after stale removeModel');
        assert.equal(live2dCapture?.element, doc.getElementById('live2d-canvas'));
        assert.equal(appTicker.started, true, 'stale async Live2D unmount must NOT pause newer Live2D ticker');
        assert.equal(sharedTicker.started, true, 'stale async Live2D unmount must NOT re-hold PIXI.Ticker.shared');
        assert.equal(systemTicker.started, true, 'stale async Live2D unmount must NOT re-hold PIXI.Ticker.system');

        // Verify VRM dispose (sync) clears window.vrmManager and removes residual #vrm-floating-buttons.
        const residualSyncBtn = makeFakeElement('vrm-floating-buttons');
        doc._elements.set('vrm-floating-buttons', residualSyncBtn);
        let syncDisposed = 0;
        win.vrmManager = {
            _isDisposed: false,
            currentModel: { vrm: { scene: {} } },
            dispose() { syncDisposed += 1; this._isDisposed = true; },
        };
        await host.deactivate('vrm', 'dispose');
        assert.equal(syncDisposed, 1);
        assert.equal(win.vrmManager, null, 'sync VRM dispose must clear window.vrmManager');
        assert.equal(residualSyncBtn.removed, true, 'sync VRM dispose must remove residual VRM UI');

        // Verify VRM dispose (async) superseded by a newer window.vrmManager does NOT clobber the newer manager or UI.
        const asyncDisposeDeferred = createDeferred();
        const oldVrmMgr = {
            _isDisposed: false,
            currentModel: { vrm: { scene: {} } },
            dispose() {
                this._isDisposed = true;
                return asyncDisposeDeferred.promise;
            },
        };
        const newVrmMgr = {
            _isDisposed: false,
            currentModel: { vrm: { scene: {} } },
            resumeRendering() {},
        };
        win.vrmManager = oldVrmMgr;
        const asyncDeactivate = host.deactivate('vrm', 'dispose');
        const newerBtn = makeFakeElement('vrm-floating-buttons');
        doc._elements.set('vrm-floating-buttons', newerBtn);
        win.vrmManager = newVrmMgr;
        host.markActive('vrm', { source: 'newer-vrm' });
        asyncDisposeDeferred.resolve();
        await asyncDeactivate;
        assert.equal(win.vrmManager, newVrmMgr, 'stale async VRM dispose must not null newer window.vrmManager');
        assert.equal(newerBtn.removed, false, 'stale async VRM dispose must not remove newer VRM UI');
    } finally {
        harness.cleanup();
    }
});

test('8. Host commitMountResult rejects stale/failed mounts, markActive bumps switchToken, and PNGTuber mount avoids double events', async () => {
    // Part A: Pure host contract tests
    const win = makeEventBusWindow();
    const doc = makeFakeDocument();
    const host = createAvatarRuntimeHost({ window: win, document: doc });
    const events = [];
    host.subscribe((e) => events.push(e));

    const vrmDeferred = createDeferred();
    const live2d = makeValidAdapter('live2d');
    const vrm = makeValidAdapter('vrm', {
        mount() {
            return vrmDeferred.promise;
        },
    });
    const mmd = makeValidAdapter('mmd', {
        mount() {
            return Promise.resolve({ mounted: false, reason: 'load-failed' });
        },
    });
    const png = makeValidAdapter('pngtuber', {
        mount() {
            return Promise.resolve({ stale: true });
        },
    });
    host.registerAdapter(live2d);
    host.registerAdapter(vrm);
    host.registerAdapter(mmd);
    host.registerAdapter(png);

    // 1) Adapter returning { stale: true } must NOT commit activeKind.
    const staleResult = await host.activate({ kind: 'pngtuber' });
    assert.equal(staleResult.ok, false);
    assert.equal(staleResult.stale, true);
    assert.equal(host.getActiveKind(), null);

    // 2) Non-prepareOnly real mount returning { mounted: false } must fail and emit switch-failed without committing activeKind.
    const failedResult = await host.activate({ kind: 'mmd', modelPath: '/user_mmd/bad.pmx' });
    assert.equal(failedResult.ok, false);
    assert.equal(failedResult.failed, true);
    assert.equal(host.getActiveKind(), null);
    assert.ok(events.some((e) => e.type === 'switch-failed' && e.kind === 'mmd'));

    // 3) markActive() during hung activate({ kind: 'vrm' }) must bump switchToken so late VRM resolve bails as stale.
    const hungVrm = host.activate({ kind: 'vrm', modelPath: '/user_vrm/slow.vrm' });
    const tokenBeforeMark = host.getSwitchToken();
    live2d.state.mounted = true;
    assert.equal(host.markActive('live2d', { source: 'legacy-takeover' }), true);
    assert.ok(host.getSwitchToken() > tokenBeforeMark, 'markActive must increment switchToken');
    vrmDeferred.resolve({ mounted: true });
    const lateVrm = await hungVrm;
    assert.equal(lateVrm.ok, false);
    assert.equal(lateVrm.stale, true);
    assert.equal(host.getActiveKind(), 'live2d');
    host.destroy();

    // Part B: Real pngtuber-core.js adapter mount failure vs success event hygiene.
    const harness = createProductionVmHarness({
        scripts: [
            'static/avatar/avatar-runtime-host.js',
            'static/pngtuber-core.js',
        ],
    });
    try {
        const pHost = harness.win.AvatarRuntimeHost;
        const pEvents = [];
        pHost.subscribe((e) => pEvents.push(e));

        const pngMgr = new harness.win.PNGTuberManager();
        harness.win.pngtuberManager = pngMgr;
        pngMgr.load = async () => false;

        const failRes = await pHost.activate({ kind: 'pngtuber', config: { idle_image: '/bad.png' } });
        assert.equal(failRes.ok, false);
        assert.equal(failRes.failed, true);
        assert.equal(pHost.getActiveKind(), null, 'failed PNGTuber load must NOT commit activeKind');
        assert.ok(pEvents.some((e) => e.type === 'switch-failed' && e.kind === 'pngtuber'));

        pEvents.length = 0;
        pngMgr.load = async (cfg) => {
            pngMgr.config = cfg;
            pngMgr._reviewedHidden = false;
            const img = makeFakeElement('pngtuber-image', 'IMG');
            img.setAttribute('src', cfg.idle_image || '/ok.png');
            img.src = cfg.idle_image || '/ok.png';
            pngMgr.image = img;
            pngMgr.imageElement = img;
            return true;
        };
        pngMgr.show = () => {
            const c = harness.doc.getElementById('pngtuber-container');
            c.style.display = 'block';
            c.classList.remove('hidden');
            pngMgr._reviewedHidden = false;
        };

        const okRes = await pHost.activate({ kind: 'pngtuber', config: { idle_image: '/ok.png' } });
        assert.equal(okRes.ok, true);
        assert.equal(pHost.getActiveKind(), 'pngtuber');
        assert.equal(
            pEvents.filter((e) => e.type === 'activated' && e.kind === 'pngtuber').length,
            1,
            'PNGTuber activate must emit activated exactly once'
        );
        assert.equal(
            pEvents.filter((e) => e.type === 'active-synced' && e.kind === 'pngtuber').length,
            0,
            'PNGTuber activate must NOT emit duplicate active-synced via markActive'
        );
    } finally {
        harness.cleanup();
    }
});

test('9. PNGTuber boostInteractiveFPS holds full-rate across frames (including reviewed-actions) and clears on hide/pauseRendering', () => {
    const clock = { now: 1000 };
    const harness = createProductionVmHarness({
        scripts: [
            'static/avatar/avatar-runtime-host.js',
            'static/pngtuber-core.js',
        ],
        clockRef: clock,
    });
    try {
        const mgr = new harness.win.PNGTuberManager();
        mgr._renderingPaused = false;
        mgr._reviewedHidden = false;
        mgr.state = 'idle';
        mgr.isLayeredActive = () => true;
        mgr.hasMotionLayersForCurrentState = () => true;
        mgr.hasReviewedActions = () => false;
        mgr.layeredPointerNeedsFrame = () => false;
        mgr.layeredPhysicsNeedsFrame = () => false;
        mgr._layeredStateHasFastSheetAnimation = () => false;
        mgr._layeredAnimationTick = () => {};
        mgr._layeredAnimationDriveMode = 'timer';
        mgr._layeredAnimationTickFps = 30;
        mgr.layeredAnimationFrame = 999;
        mgr._idleTickMode = true;
        mgr._idleTickFps = 30;

        assert.equal(mgr._layeredAnimationNeedsFullRate(clock.now), false);
        assert.equal(mgr._hasRenderActivity(), false);

        // Boost for 3000ms -> must hold full-rate beyond frame 1 (no 1-frame snapback).
        mgr.boostInteractiveFPS(3000);
        assert.equal(mgr._interactiveBoostUntil, 4000);
        assert.equal(mgr._idleTickMode, false, 'boost must exit idle timer mode');
        assert.ok(mgr._interactiveBoostRestoreTimer !== null);

        clock.now = 1016;
        assert.equal(mgr._layeredAnimationNeedsFullRate(clock.now), true, 'must stay full-rate on subsequent frames during boost');
        assert.equal(mgr._hasRenderActivity(), true);
        assert.equal(mgr._hasActiveInteractionForPacing(), true);

        // Also verify reviewed-actions branch respects _interactiveBoostUntil.
        mgr.hasReviewedActions = () => true;
        assert.equal(mgr._layeredAnimationNeedsFullRate(clock.now), true, 'reviewed-actions branch must honor interactive boost');
        mgr.hasReviewedActions = () => false;

        // After boost window expires, full-rate predicate drops back to false.
        clock.now = 4050;
        assert.equal(mgr._layeredAnimationNeedsFullRate(clock.now), false);

        // hide() must clear both _interactiveBoostUntil and _interactiveBoostRestoreTimer.
        clock.now = 5000;
        mgr.boostInteractiveFPS(3000);
        const timerBeforeHide = mgr._interactiveBoostRestoreTimer;
        assert.ok(timerBeforeHide !== null);
        mgr.hide();
        assert.equal(mgr._interactiveBoostUntil, 0, 'hide() must clear _interactiveBoostUntil');
        assert.equal(mgr._interactiveBoostRestoreTimer, null, 'hide() must clear _interactiveBoostRestoreTimer');
        assert.ok(harness.clearedTimeouts.includes(timerBeforeHide));

        // pauseRendering() must also clear both _interactiveBoostUntil and _interactiveBoostRestoreTimer.
        mgr._reviewedHidden = false;
        mgr._renderingPaused = false;
        clock.now = 6000;
        mgr.boostInteractiveFPS(3000);
        const timerBeforePause = mgr._interactiveBoostRestoreTimer;
        assert.ok(timerBeforePause !== null);
        mgr.pauseRendering();
        assert.equal(mgr._interactiveBoostUntil, 0, 'pauseRendering() must clear _interactiveBoostUntil');
        assert.equal(mgr._interactiveBoostRestoreTimer, null, 'pauseRendering() must clear _interactiveBoostRestoreTimer');
        assert.ok(harness.clearedTimeouts.includes(timerBeforePause));
    } finally {
        harness.cleanup();
    }
});

test('10. Real vrm-ui-buttons.js and mmd-ui-buttons.js attribute floating-buttons-ready to vrm/mmd even while activeKind is still live2d', () => {
    const harness = createProductionVmHarness({
        scripts: [
            'static/avatar/avatar-runtime-host.js',
            'static/vrm/vrm-manager.js',
            'static/vrm/vrm-ui-buttons.js',
            'static/mmd/mmd-manager.js',
            'static/mmd/mmd-ui-buttons.js',
        ],
        winExtra: {
            isMobileWidth: () => false,
        },
        sandboxExtra: {
            AvatarButtonMixin: {
                apply(proto, prefix, options) {
                    proto._avatarPrefix = prefix;
                    proto._avatarButtonOptions = options;
                    proto.setupFloatingButtonsBase = function () {
                        const el = makeFakeElement(options.containerElementId);
                        this._floatingButtonsContainer = el;
                        this._uiWindowHandlers = [];
                        return el;
                    };
                    proto.syncResponsiveButtonVisibility = function () {};
                    proto.getDefaultButtonConfigs = function () { return []; };
                    proto.createReturnButton = function () { return makeFakeElement(options.returnContainerId); };
                    proto._addReturnButtonBreathingAnimation = function () {};
                    proto._syncButtonStatesWithGlobalState = function () {};
                    proto.closeAllPopups = function () {};
                },
            },
        },
    });
    const { win, doc } = harness;
    try {
        const host = win.AvatarRuntimeHost;
        host.registerAdapter(makeValidAdapter('live2d'));
        host.registerAdapter(makeValidAdapter('vrm'));
        host.registerAdapter(makeValidAdapter('mmd'));

        const unified = [];
        const legacy = [];
        win.addEventListener('neko:avatar-floating-buttons-ready', (e) => unified.push(e.detail));
        win.addEventListener('live2d-floating-buttons-ready', (e) => legacy.push(e.detail));

        // Simulate real load sequence: activeKind is STILL 'live2d' when VRM/MMD setupFloatingButtons runs!
        host.markActive('live2d');

        win.lanlan_config = { model_type: 'live3d', live3d_sub_type: 'vrm' };
        const vrmMgr = new win.VRMManager();
        vrmMgr.container = doc.getElementById('vrm-container');
        vrmMgr.currentModel = { vrm: { scene: {} } };
        vrmMgr._startUIUpdateLoop = () => {};
        vrmMgr.setupFloatingButtons();

        assert.equal(unified.length, 1, 'VRM setupFloatingButtons must fire unified event exactly once');
        assert.equal(legacy.length, 1, 'VRM setupFloatingButtons must fire legacy alias exactly once');
        assert.equal(unified[0].kind, 'vrm', 'VRM floating buttons must NOT be misattributed to live2d');
        assert.equal(unified[0].manager, vrmMgr);

        win.lanlan_config = { model_type: 'live3d', live3d_sub_type: 'mmd' };
        const mmdMgr = new win.MMDManager();
        mmdMgr.container = doc.getElementById('mmd-container');
        mmdMgr.currentModel = { mesh: {} };
        mmdMgr._startUIUpdateLoop = () => {};
        mmdMgr.setupFloatingButtons();

        assert.equal(unified.length, 2, 'MMD setupFloatingButtons must fire unified event exactly once');
        assert.equal(legacy.length, 2, 'MMD setupFloatingButtons must fire legacy alias exactly once');
        assert.equal(unified[1].kind, 'mmd', 'MMD floating buttons must NOT be misattributed to live2d');
        assert.equal(unified[1].manager, mmdMgr);

        // Also check resolveFloatingButtonsDetail uses latestRequestedKind when activeKind is null.
        win.lanlan_config = { model_type: 'live2d', live3d_sub_type: '' };
        const slowVrm = makeValidAdapter('vrm', { mount: () => createDeferred().promise });
        host.registerAdapter(slowVrm);
        host.deactivate('live2d', 'switch');
        host.activate({ kind: 'vrm', modelPath: '/user_vrm/pending.vrm' }); // activeKind=null, latestRequestedKind='vrm'
        win.dispatchEvent(new win.CustomEvent('live2d-floating-buttons-ready'));
        assert.equal(unified.length, 3);
        assert.equal(unified[2].kind, 'vrm', 'legacy bridge must use latestRequestedKind before lanlan_config fallback');
    } finally {
        harness.cleanup();
    }
});

test('11. Tutorial skip avoids activating PNGTuber, Live2D showContainer restores pointerEvents with lock symmetry, and cleanupUI clears extra refs', async () => {
    // 1) index.js tutorial-skip contract: must NOT call avatarHost.activate({ kind: 'pngtuber' }) when shouldSkipPngtuberBoot is true.
    const indexJs = readRepoFile('static/js/index.js');
    const skipIdx = indexJs.indexOf('if (shouldSkipPngtuberBoot)');
    assert.ok(skipIdx > 0, 'index.js must branch explicitly on shouldSkipPngtuberBoot');
    const skipBranchSlice = indexJs.slice(skipIdx, indexJs.indexOf('} else {', skipIdx));
    assert.equal(skipBranchSlice.includes('avatarHost.activate('), false, 'tutorial skip branch must NOT activate pngtuber');
    assert.ok(skipBranchSlice.includes("avatarHost.unmountOthers('pngtuber', 'tutorial-skip')"));
    assert.ok(skipBranchSlice.includes("avatarHost.deactivate('pngtuber', 'tutorial-skip')"));

    // 2) Live2D showContainer pointerEvents restore (unlocked vs locked) + cleanupUI extra teardown.
    const harness = createProductionVmHarness({
        scripts: [
            'static/avatar/avatar-runtime-host.js',
            'static/live2d/live2d-core.js',
            'static/live2d/live2d-ui-buttons.js',
            'static/live2d/live2d-init.js',
        ],
    });
    const { win, doc } = harness;
    try {
        const host = win.AvatarRuntimeHost;
        const l2d = win.live2dManager;
        const canvas = doc.getElementById('live2d-canvas');

        // Unlocked case: stale inline pointerEvents='none' left by another flow must be restored to ''.
        let syncLockCalls = 0;
        l2d.isLocked = false;
        l2d.isLive2DEffectiveLocked = () => l2d.isLocked;
        l2d.syncLive2DEffectiveInputLock = () => {
            syncLockCalls += 1;
            if (l2d.isLocked) canvas.style.pointerEvents = 'none';
        };
        canvas.style.pointerEvents = 'none';
        await host.activate({ kind: 'live2d', prepareOnly: true });
        assert.equal(canvas.style.pointerEvents, '', 'unlocked Live2D showContainer must restore pointerEvents');
        assert.equal(syncLockCalls, 1);

        // Locked case: pointerEvents='none' must be preserved / re-applied via lock sync.
        l2d.isLocked = true;
        canvas.style.pointerEvents = '';
        await host.activate({ kind: 'live2d', prepareOnly: true });
        assert.equal(canvas.style.pointerEvents, 'none', 'locked Live2D showContainer must keep pointerEvents=none');

        // cleanupUI extra fields: _popupTimers cleared, _lockIconElement/_lockIconImages nulled, tickers nulled even when pixi_app is null.
        l2d.pixi_app = null;
        l2d._popupTimers = { mic: 701, screen: 702 };
        l2d._lockIconTicker = () => {};
        l2d._floatingButtonsTicker = () => {};
        l2d._lockIconElement = makeFakeElement('live2d-lock-icon');
        l2d._lockIconImages = { locked: 'a.png' };
        l2d.cleanupFloatingButtons = () => {};
        l2d.closeAllPopups = () => {};

        l2d.cleanupUI();
        assert.ok(harness.clearedTimeouts.includes(701), 'cleanupUI must clear all _popupTimers');
        assert.ok(harness.clearedTimeouts.includes(702), 'cleanupUI must clear all _popupTimers');
        assert.equal(Object.keys(l2d._popupTimers).length, 0);
        assert.equal(l2d._lockIconTicker, null, 'cleanupUI must null _lockIconTicker even when pixi_app is null');
        assert.equal(l2d._floatingButtonsTicker, null, 'cleanupUI must null _floatingButtonsTicker even when pixi_app is null');
        assert.equal(l2d._lockIconElement, null);
        assert.equal(l2d._lockIconImages, null);
    } finally {
        harness.cleanup();
    }
});

test('12. Hidden MMD/VRM report isMounted=false & getCaptureDrawable=null, prepareOnly calls resumeRendering, and stale legacy callbacks cannot hijack markActive', async () => {
    const fetchDeferred = createDeferred();
    const harness = createProductionVmHarness({
        scripts: [
            'static/avatar/avatar-runtime-host.js',
            'static/live2d/live2d-core.js',
            'static/live2d/live2d-ui-buttons.js',
            'static/live2d/live2d-init.js',
            'static/vrm/vrm-manager.js',
            'static/vrm/vrm-init.js',
            'static/mmd/mmd-manager.js',
            'static/mmd/mmd-init.js',
        ],
        winExtra: {
            lanlan_config: { lanlan_name: 'neko', model_type: 'live3d', live3d_sub_type: 'vrm', vrm_model: '/user_vrm/a.vrm' },
            convertVRMModelPath: (p) => p,
        },
        sandboxExtra: {
            fetch: () => fetchDeferred.promise,
        },
    });
    const { win, doc } = harness;
    try {
        const host = win.AvatarRuntimeHost;
        const mmdMgr = new win.MMDManager();
        mmdMgr.currentModel = { mesh: {} };
        mmdMgr._isDisposed = false;
        mmdMgr._shouldRender = true;
        mmdMgr.renderer = { domElement: doc.getElementById('mmd-canvas') };
        let mmdResumeCalls = 0;
        mmdMgr.pauseRendering = function () { this._shouldRender = false; };
        mmdMgr.resumeRendering = function () { mmdResumeCalls += 1; this._shouldRender = true; };
        win.mmdManager = mmdMgr;

        const vrmMgr = new win.VRMManager();
        vrmMgr.currentModel = { vrm: { scene: {} } };
        vrmMgr._isDisposed = false;
        vrmMgr.renderer = { domElement: doc.getElementById('vrm-canvas') };
        let vrmResumeCalls = 0;
        vrmMgr.pauseRendering = function () { this._renderingPaused = true; };
        vrmMgr.resumeRendering = function () { vrmResumeCalls += 1; this._renderingPaused = false; };
        vrmMgr.retireAfterNonVrmCommit = function () { this._activeLoadToken = (this._activeLoadToken || 0) + 1; };
        win.vrmManager = vrmMgr;

        // MMD active -> switch to Live2D -> MMD hidden/paused must NOT look mounted or resurrect on deactivate('live2d').
        host.markActive('mmd');
        assert.equal(host.getAdapter('mmd').isMounted(), true);
        assert.equal(mmdMgr.getCaptureDrawable(), doc.getElementById('mmd-canvas'));

        await host.activate({ kind: 'live2d', prepareOnly: true });
        assert.equal(host.getActiveKind(), 'live2d');
        assert.equal(host.getAdapter('mmd').isMounted(), false, 'hidden/paused MMD must report isMounted() === false');
        assert.equal(mmdMgr.getCaptureDrawable(), null, 'hidden/paused MMD must return null from getCaptureDrawable()');
        assert.equal(host.getAdapter('vrm').isMounted(), false, 'hidden VRM must report isMounted() === false');
        assert.equal(vrmMgr.getCaptureDrawable(), null, 'hidden VRM must return null from getCaptureDrawable()');

        await host.deactivate('live2d', 'switch');
        assert.equal(host.getActiveKind(), null, 'hidden MMD/VRM must NOT resurrect as activeKind after live2d deactivate');

        // prepareOnly must resume rendering for MMD and VRM when existing model is already loaded.
        doc.getElementById('mmd-canvas').style.visibility = 'hidden';
        await host.activate({ kind: 'mmd', prepareOnly: true });
        assert.equal(mmdResumeCalls, 1, 'MMD prepareOnly mount must call resumeRendering()');
        assert.equal(mmdMgr._shouldRender, true);
        assert.equal(doc.getElementById('mmd-canvas').style.visibility, 'visible');
        assert.equal(host.getAdapter('mmd').isMounted(), true);

        await host.activate({ kind: 'vrm', prepareOnly: true });
        assert.equal(vrmResumeCalls, 1, 'VRM prepareOnly mount must call resumeRendering()');
        assert.equal(host.getAdapter('vrm').isMounted(), true);

        // Stale checkAndLoadVRM awaiting fetch('/api/characters') while host switches to Live2D must NOT hide Live2D or hijack activeKind.
        win._cardExportPage = false;
        win.VRM_PATHS.isLoaded = true;
        let vrmLoadModelCalls = 0;
        let fetchCalledCount = 0;
        harness.sandbox.fetch = () => {
            fetchCalledCount += 1;
            return fetchDeferred.promise;
        };
        vrmMgr.loadModel = async () => { vrmLoadModelCalls += 1; };
        doc.getElementById('live2d-container').style.display = 'block';
        const staleVrmCheck = win.checkAndLoadVRM();
        assert.equal(fetchCalledCount, 1, 'checkAndLoadVRM must actually enter fetch(/api/characters)');

        // Host switches to Live2D while checkAndLoadVRM is awaiting fetch.
        await host.activate({ kind: 'live2d', prepareOnly: true });
        assert.equal(host.getActiveKind(), 'live2d');
        doc.getElementById('live2d-container').style.display = 'block';

        // Resolve fetch with VRM character config -> stale checkAndLoadVRM must bail cleanly.
        fetchDeferred.resolve({
            ok: true,
            json: async () => ({
                '猫娘': { neko: { model_type: 'vrm', vrm: '/user_vrm/a.vrm' } },
                '当前猫娘': 'neko',
            }),
        });
        await staleVrmCheck;

        assert.equal(vrmLoadModelCalls, 0, 'stale checkAndLoadVRM must not call loadModel after host switched away');
        assert.equal(doc.getElementById('live2d-container').style.display, 'block', 'stale checkAndLoadVRM must not hide #live2d-container');
        assert.equal(host.getActiveKind(), 'live2d', 'stale checkAndLoadVRM must not hijack activeKind via markActive');

        // Also test stale checkAndLoadVRM awaiting loadModel() while host switches away to Live2D.
        const loadDeferred = createDeferred();
        vrmMgr._isInitialized = true;
        vrmMgr.scene = {};
        vrmMgr.camera = {};
        vrmMgr.currentModel = null;
        vrmMgr.loadModel = async () => {
            vrmLoadModelCalls += 1;
            vrmMgr._activeLoadToken = (vrmMgr._activeLoadToken || 0) + 1;
            await loadDeferred.promise;
            vrmMgr.currentModel = { vrm: { scene: {} }, url: '/user_vrm/b.vrm' };
        };
        harness.sandbox.fetch = async () => ({
            ok: true,
            json: async () => ({
                '猫娘': { neko: { model_type: 'vrm', vrm: '/user_vrm/b.vrm' } },
                '当前猫娘': 'neko',
            }),
        });
        const staleVrmCheckDuringLoad = win.checkAndLoadVRM();
        await new Promise((r) => setImmediate(r));
        assert.equal(vrmLoadModelCalls, 1, 'checkAndLoadVRM must enter loadModel before host switches away');
        await host.activate({ kind: 'live2d', prepareOnly: true });
        loadDeferred.resolve();
        await staleVrmCheckDuringLoad;
        assert.equal(host.getActiveKind(), 'live2d', 'stale checkAndLoadVRM finishing loadModel must NOT hijack activeKind');

        // Verify live2d-init, vrm-init, and mmd-init all guard markActive against host switching away.
        assert.ok(readRepoFile('static/live2d/live2d-init.js').includes('hostSwitchedAwayFromLive2D'));
        assert.ok(readRepoFile('static/vrm/vrm-init.js').includes('hostSwitchedAwayFromVrm'));
        assert.ok(readRepoFile('static/mmd/mmd-init.js').includes('hostSwitchedAwayFromMmd'));
    } finally {
        harness.cleanup();
    }
});

test('13. Live2D prepareOnly mount preserves in-flight _activeLoadToken AND PNGTuber overlapping shorter boost does not truncate longer boost window', async () => {
    // Part A (#733/#734 #1): prepareOnly: true must NOT increment live2dManager._activeLoadToken and abort an in-flight loadModel().
    const l2dHarness = createProductionVmHarness({
        scripts: [
            'static/avatar/avatar-runtime-host.js',
            'static/live2d/live2d-core.js',
            'static/live2d/live2d-ui-buttons.js',
            'static/live2d/live2d-init.js',
        ],
    });
    try {
        const host = l2dHarness.win.AvatarRuntimeHost;
        const l2d = l2dHarness.win.live2dManager;
        const loadDeferred = createDeferred();
        let supersededThrown = false;

        l2d._activeLoadToken = 0;
        const startInFlightLoad = async (modelPath) => {
            const loadToken = ++l2d._activeLoadToken;
            await loadDeferred.promise;
            if (l2d._activeLoadToken !== loadToken) {
                supersededThrown = true;
                throw new Error('LoadSuperseded');
            }
            l2d.currentModel = { name: modelPath, destroyed: false };
            return l2d.currentModel;
        };

        const inFlight = startInFlightLoad('/static/mao_pro/mao_pro.model3.json');
        assert.equal(l2d._activeLoadToken, 1);

        const prepRes = await host.activate({ kind: 'live2d', prepareOnly: true, source: 'page-config' });
        assert.equal(prepRes.ok, true);
        assert.equal(l2d._activeLoadToken, 1, 'prepareOnly live2d mount must NOT mutate mgr._activeLoadToken');

        loadDeferred.resolve();
        const loaded = await inFlight;
        assert.equal(supersededThrown, false, 'in-flight Live2D loadModel must NOT be aborted by prepareOnly');
        assert.equal(loaded.name, '/static/mao_pro/mao_pro.model3.json');
        assert.equal(l2d.currentModel, loaded);
    } finally {
        l2dHarness.cleanup();
    }

    // Part B (#733/#734 #2): shorter boostInteractiveFPS(500) inside longer boostInteractiveFPS(5000) must preserve remaining 4900ms window.
    const clock = { now: 1000 };
    const pngHarness = createProductionVmHarness({
        scripts: [
            'static/avatar/avatar-runtime-host.js',
            'static/pngtuber-core.js',
        ],
        clockRef: clock,
    });
    try {
        const mgr = new pngHarness.win.PNGTuberManager();
        mgr._renderingPaused = false;
        mgr._reviewedHidden = false;
        mgr.state = 'idle';
        mgr.isLayeredActive = () => true;
        mgr.hasMotionLayersForCurrentState = () => true;
        mgr.hasReviewedActions = () => false;
        mgr.layeredPointerNeedsFrame = () => false;
        mgr.layeredPhysicsNeedsFrame = () => false;
        mgr._layeredStateHasFastSheetAnimation = () => false;
        mgr._layeredAnimationTick = () => {};
        mgr._layeredAnimationDriveMode = 'timer';
        mgr._layeredAnimationTickFps = 30;
        mgr.layeredAnimationFrame = 777;
        mgr._idleTickMode = true;
        mgr._idleTickFps = 30;

        // t=1000: boost for 5000ms -> until=6000
        mgr.boostInteractiveFPS(5000);
        assert.equal(mgr._interactiveBoostUntil, 6000);
        const firstTimerId = mgr._interactiveBoostRestoreTimer;
        assert.equal(pngHarness.pendingTimeouts.get(firstTimerId).ms, 5000);

        // t=1100: overlapping shorter boost(500) -> until must stay 6000 and restore timer delay must be 4900ms (NOT 500ms!)
        clock.now = 1100;
        mgr.boostInteractiveFPS(500);
        assert.equal(mgr._interactiveBoostUntil, 6000);
        const secondTimerId = mgr._interactiveBoostRestoreTimer;
        assert.ok(secondTimerId !== null);
        const secondEntry = pngHarness.pendingTimeouts.get(secondTimerId);
        assert.equal(secondEntry.ms, 4900, 'restore timer must schedule remaining targetUntil - now (4900ms), not holdMs (500ms)');

        // Even if the timer fires early at t=1600, callback must NOT clear _interactiveBoostUntil or drop to idle; it must reschedule for 4400ms.
        clock.now = 1600;
        pngHarness.pendingTimeouts.delete(secondTimerId);
        secondEntry.fn();
        assert.equal(mgr._interactiveBoostUntil, 6000, 'early timer fire must NOT clear _interactiveBoostUntil');
        assert.equal(mgr._layeredAnimationNeedsFullRate(clock.now), true);
        assert.equal(mgr._hasRenderActivity(), true);
        assert.equal(mgr._idleTickMode, false);
        const rescheduledId = mgr._interactiveBoostRestoreTimer;
        assert.ok(rescheduledId !== null);
        const rescheduledEntry = pngHarness.pendingTimeouts.get(rescheduledId);
        assert.equal(rescheduledEntry.ms, 4400, 'early timer fire must reschedule for remaining 4400ms');

        // At t=6000 when boost actually expires, timer clears _interactiveBoostUntil and restores 30fps idle mode.
        clock.now = 6000;
        pngHarness.pendingTimeouts.delete(rescheduledId);
        rescheduledEntry.fn();
        assert.equal(mgr._interactiveBoostUntil, 0);
        assert.equal(mgr._hasRenderActivity(), false);
        assert.equal(mgr._idleTickMode, true);
    } finally {
        pngHarness.cleanup();
    }
});

test('14. getActiveKind falls back to mounted adapter on direct legacy switch, returns null on blank stage, and hidden Live2D matches 4-way symmetry', async () => {
    const win = makeEventBusWindow();
    const doc = makeFakeDocument();
    const host = createAvatarRuntimeHost({ window: win, document: doc });

    const live2d = makeValidAdapter('live2d');
    const vrm = makeValidAdapter('vrm');
    const pngtuber = makeValidAdapter('pngtuber');
    host.registerAdapter(live2d);
    host.registerAdapter(vrm);
    host.registerAdapter(pngtuber);

    // Activate PNGTuber through host.
    await host.activate({ kind: 'pngtuber', modelPath: '/png/a.png' });
    assert.equal(host.getActiveKind(), 'pngtuber');

    // Direct legacy switch (app-character.js) unmounts PNGTuber and mounts Live2D without calling host.markActive().
    pngtuber.state.mounted = false;
    live2d.state.mounted = true;
    assert.equal(host.getActiveKind(), 'live2d', 'getActiveKind must resolve newly mounted Live2D instead of stale PNGTuber');
    assert.equal(host.getCaptureDrawable()?.kind, 'live2d');
    assert.equal(host.forActive((a) => a.kind), 'live2d');

    // Blank stage (neither recorded activeKind nor any other adapter is mounted, non-prepareOnly): must return null.
    live2d.state.mounted = false;
    assert.equal(host.getActiveKind(), null, 'getActiveKind must return null when no adapter is mounted');
    assert.equal(host.getCaptureDrawable(), null);

    // prepareOnly keeps prepared target until another adapter actually mounts.
    await host.activate({ kind: 'vrm', prepareOnly: true });
    assert.equal(host.getActiveKind(), 'vrm');
    live2d.state.mounted = true;
    assert.equal(host.getActiveKind(), 'live2d', 'mounted adapter takes precedence over prepareOnly activeKind');
    host.destroy();

    // Real Live2D adapter & Live2DManager hidden container symmetry.
    const l2dHarness = createProductionVmHarness({
        scripts: [
            'static/avatar/avatar-runtime-host.js',
            'static/live2d/live2d-core.js',
            'static/live2d/live2d-init.js',
        ],
    });
    try {
        const l2dHost = l2dHarness.win.AvatarRuntimeHost;
        const l2dMgr = l2dHarness.win.live2dManager;
        const container = l2dHarness.doc.getElementById('live2d-container');
        l2dMgr.pixi_app = { view: l2dHarness.doc.getElementById('live2d-canvas'), ticker: { started: true, stop() {}, start() {} } };
        l2dMgr.currentModel = { name: 'mao', destroyed: false };
        l2dMgr.getCurrentModel = () => l2dMgr.currentModel;

        container.style.display = 'block';
        container.classList.remove('hidden');
        assert.equal(l2dHost.getAdapter('live2d').isMounted(), true);
        assert.equal(l2dMgr.getCaptureDrawable(), l2dHarness.doc.getElementById('live2d-canvas'));

        container.style.display = 'none';
        assert.equal(l2dHost.getAdapter('live2d').isMounted(), false, 'hidden #live2d-container must report isMounted() === false');
        assert.equal(l2dMgr.getCaptureDrawable(), null, 'hidden #live2d-container must report getCaptureDrawable() === null');
    } finally {
        l2dHarness.cleanup();
    }
});

test('15. Host invalid-kind preserves switchToken, unmount errors propagate cleanly, destroy/replacement guard identity, and index.js branch is mutually exclusive', async () => {
    const win = makeEventBusWindow();
    const doc = makeFakeDocument();
    const host = createAvatarRuntimeHost({ window: win, document: doc });
    const events = [];
    host.subscribe((e) => events.push(e));

    const vrmDeferred = createDeferred();
    const vrm = makeValidAdapter('vrm', {
        mount() {
            return vrmDeferred.promise.then(() => {
                vrm.state.mounted = true;
                return { mounted: true };
            });
        },
    });
    const live2d = makeValidAdapter('live2d');
    host.registerAdapter(vrm);
    host.registerAdapter(live2d);

    // 1) Invalid kind must NOT bump switchToken or clobber latestRequestedKind / supersede in-flight VRM.
    const inFlightVrm = host.activate({ kind: 'vrm', modelPath: '/a.vrm', forceUnmountOthers: false });
    const tokenBeforeInvalid = host.getSwitchToken();
    const invalidRes = await host.activate({ kind: 'not-a-valid-avatar' });
    assert.equal(invalidRes.ok, false);
    assert.equal(invalidRes.reason, 'invalid-kind');
    assert.equal(invalidRes.token, tokenBeforeInvalid);
    assert.equal(host.getSwitchToken(), tokenBeforeInvalid, 'invalid kind must not increment switchToken');
    assert.equal(host.getLatestRequestedKind(), 'vrm', 'invalid kind must not overwrite latestRequestedKind');
    vrmDeferred.resolve();
    const vrmDone = await inFlightVrm;
    assert.equal(vrmDone.ok, true, 'in-flight valid switch must not be superseded by invalid-kind activate');
    assert.equal(host.getActiveKind(), 'vrm');

    // 2) Sync throw AND async rejection during unmountOthers / deactivate must propagate without clearing activeKind or emitting unmounted.
    let failMode = 'sync';
    const flakyVrm = makeValidAdapter('vrm', {
        unmount() {
            if (failMode === 'sync') throw new Error('vrm-unmount-sync-boom');
            if (failMode === 'async') return Promise.reject(new Error('vrm-unmount-async-boom'));
            flakyVrm.state.mounted = false;
        },
    });
    host.registerAdapter(flakyVrm);
    await host.activate({ kind: 'vrm', forceUnmountOthers: false });
    assert.equal(host.getActiveKind(), 'vrm');

    events.length = 0;
    await assert.rejects(() => host.activate({ kind: 'live2d' }), /vrm-unmount-sync-boom/);
    assert.equal(host.getActiveKind(), 'vrm', 'sync unmount failure must keep activeKind intact');
    assert.equal(live2d.state.mountCalls.length, 0, 'target mount must NOT run after sync unmount failure');
    assert.equal(events.some((e) => e.type === 'unmounted'), false, 'sync unmount failure must NOT emit unmounted');
    assert.equal(events.some((e) => e.type === 'switch-error' && e.phase === 'unmount'), true);

    failMode = 'async';
    events.length = 0;
    await assert.rejects(() => host.activate({ kind: 'live2d' }), /vrm-unmount-async-boom/);
    assert.equal(host.getActiveKind(), 'vrm', 'async unmount rejection must keep activeKind intact');
    assert.equal(live2d.state.mountCalls.length, 0, 'target mount must NOT run after async unmount rejection');
    assert.equal(events.some((e) => e.type === 'unmounted'), false, 'async unmount rejection must NOT emit unmounted');

    events.length = 0;
    await assert.rejects(() => host.deactivate('vrm', 'dispose'), /vrm-unmount-async-boom/);
    assert.equal(host.getActiveKind(), 'vrm', 'failed deactivate must keep activeKind intact');
    assert.equal(events.some((e) => e.type === 'unmounted'), false, 'failed deactivate must NOT emit unmounted');

    // 3) Adapter replacement & host.destroy() invalidate in-flight tokens and prevent stale commit.
    failMode = 'ok';
    const slowOldMmd = createDeferred();
    const oldMmd = makeValidAdapter('mmd', {
        mount() {
            return slowOldMmd.promise.then(() => {
                oldMmd.state.mounted = true;
                return { mounted: true };
            });
        },
    });
    const newMmd = makeValidAdapter('mmd');
    host.registerAdapter(oldMmd);
    const oldMmdPromise = host.activate({ kind: 'mmd', modelPath: '/old.pmx', forceUnmountOthers: false });
    host.registerAdapter(newMmd); // Replaces oldMmd while in flight.
    slowOldMmd.resolve();
    const oldMmdRes = await oldMmdPromise;
    assert.equal(oldMmdRes.ok, false);
    assert.equal(oldMmdRes.stale, true, 'replaced adapter must resolve stale and not commit activeKind');
    assert.equal(oldMmd.state.unmountReasons.length, 0, 'stale replaced adapter must NOT call unmount on shared DOM owned by replacement');

    const beforeDestroyDeferred = createDeferred();
    const destroyAdapter = makeValidAdapter('pngtuber', {
        mount() {
            return beforeDestroyDeferred.promise.then(() => ({ mounted: true }));
        },
    });
    host.registerAdapter(destroyAdapter);
    const destroyRace = host.activate({ kind: 'pngtuber', forceUnmountOthers: false });
    host.destroy();
    beforeDestroyDeferred.resolve();
    const afterDestroyRes = await destroyRace;
    assert.equal(afterDestroyRes.ok, false);
    assert.equal(afterDestroyRes.stale, true, 'host.destroy() must invalidate in-flight switch tokens');
    assert.equal(host.getActiveKind(), null);

    // 4) Executable VM test: real index.js VRM/MMD full outer `if (validPath)` pre-switch block executes
    // host.activate() ONLY when adapter is registered (0 display/visibility/hidden writes on ANY container,
    // even outside the inner if/else) and falls back to legacy container writes ONLY when unregistered.
    const indexJsSrc = readRepoFile('static/js/index.js');
    const branchAnchor = 'if (validPath) {';
    const branchStart = indexJsSrc.indexOf(branchAnchor);
    assert.notEqual(branchStart, -1, 'index.js VRM/MMD outer if (validPath) pre-switch block not found');
    const branchSlice = indexJsSrc.slice(branchStart);
    let depth = 0;
    let branchEnd = -1;
    for (let i = 0; i < branchSlice.length; i += 1) {
        const ch = branchSlice[i];
        if (ch === '{') depth += 1;
        else if (ch === '}') {
            depth -= 1;
            if (depth === 0) {
                branchEnd = i + 1;
                break;
            }
        }
    }
    assert.ok(branchEnd > 0, 'failed to extract full outer if (validPath) pre-switch block from static/js/index.js');
    const preSwitchCode = branchSlice.slice(0, branchEnd);
    assert.ok(
        preSwitchCode.includes('if (avatarHost && avatarHost.hasAdapter(renderer)) {'),
        'extracted outer if (validPath) block must contain the host-gated branch'
    );

    const makeTrackedDoc = () => {
        const doc = makeFakeDocument();
        const writes = [];
        const trackedIds = ['live2d-container', 'vrm-container', 'mmd-container'];
        for (const id of trackedIds) {
            const el = doc.getElementById(id);
            el.style.display = id === 'live2d-container' ? 'block' : 'none';
            el.style.visibility = id === 'live2d-container' ? 'visible' : 'hidden';
            const rawStyle = el.style;
            el.style = new Proxy(rawStyle, {
                set(target, prop, value) {
                    if (prop === 'display' || prop === 'visibility') {
                        writes.push({ id, prop, value });
                    }
                    target[prop] = value;
                    return true;
                },
            });
            const origAdd = el.classList.add.bind(el.classList);
            const origRemove = el.classList.remove.bind(el.classList);
            const origToggle = el.classList.toggle.bind(el.classList);
            el.classList.add = (...names) => {
                if (names.includes('hidden')) writes.push({ id, prop: 'classList.add', value: 'hidden' });
                return origAdd(...names);
            };
            el.classList.remove = (...names) => {
                if (names.includes('hidden')) writes.push({ id, prop: 'classList.remove', value: 'hidden' });
                return origRemove(...names);
            };
            el.classList.toggle = (name, force) => {
                if (name === 'hidden') writes.push({ id, prop: 'classList.toggle', value: force });
                return origToggle(name, force);
            };
        }
        return { doc, writes };
    };

    for (const renderer of ['vrm', 'mmd']) {
        // Case A: adapter registered -> activate() called once, 0 container display/visibility/hidden writes anywhere in block.
        const activateCalls = [];
        const { doc: docWith, writes: writesWith } = makeTrackedDoc();
        const winWith = {};
        const ctxWith = {
            window: winWith,
            validPath: true,
            live3dSubType: renderer,
            modelPath: `/user_${renderer}/sample`,
            vrmModel: '',
            cubism4Model: 'old',
            explicitPreview: false,
            data: { lanlan_name: 'neko' },
            name: 'neko',
            pinnedPageModelSnapshot: null,
            avatarHost: {
                hasAdapter: (kind) => kind === renderer,
                activate: (spec) => { activateCalls.push(spec); return Promise.resolve({ ok: true }); },
            },
            document: docWith,
            Promise,
            console: { warn() {} },
        };
        vm.createContext(ctxWith);
        vm.runInContext(preSwitchCode, ctxWith, { filename: 'static/js/index.js' });
        assert.equal(activateCalls.length, 1, `index.js ${renderer} branch with adapter must call activate() once`);
        assert.equal(activateCalls[0].kind, renderer);
        assert.equal(activateCalls[0].prepareOnly, true);
        assert.equal(activateCalls[0].modelPath, `/user_${renderer}/sample`);
        assert.deepEqual(
            writesWith,
            [],
            `adapter path for ${renderer} must perform 0 display/visibility/hidden writes across the entire outer pre-switch block`
        );

        // Case B: adapter NOT registered -> activate() NOT called, legacy container writes run.
        const activateCallsWithout = [];
        const { doc: docWithout, writes: writesWithout } = makeTrackedDoc();
        const winWithout = {};
        const ctxWithout = {
            window: winWithout,
            validPath: true,
            live3dSubType: renderer,
            modelPath: `/user_${renderer}/sample`,
            vrmModel: '',
            cubism4Model: 'old',
            explicitPreview: false,
            data: { lanlan_name: 'neko' },
            name: 'neko',
            pinnedPageModelSnapshot: null,
            avatarHost: {
                hasAdapter: () => false,
                activate: (spec) => { activateCallsWithout.push(spec); return Promise.resolve({ ok: true }); },
            },
            document: docWithout,
            Promise,
            console: { warn() {} },
        };
        vm.createContext(ctxWithout);
        vm.runInContext(preSwitchCode, ctxWithout, { filename: 'static/js/index.js' });
        assert.equal(activateCallsWithout.length, 0, `index.js ${renderer} branch without adapter must NOT call activate()`);
        assert.ok(
            writesWithout.some((w) => w.id === 'live2d-container' && w.prop === 'display' && w.value === 'none'),
            'legacy fallback must write live2d-container display=none'
        );
        assert.ok(
            writesWithout.some((w) => w.id === `${renderer}-container` && w.prop === 'display' && w.value === 'block'),
            `legacy fallback must write ${renderer}-container display=block`
        );
        if (renderer === 'mmd') {
            assert.ok(
                writesWithout.some((w) => w.id === 'mmd-container' && w.prop === 'visibility' && w.value === 'visible'),
                'legacy fallback for mmd must write mmd-container visibility=visible'
            );
        }
    }
});

test('16. Real live2d-model.js + live2d-init.js: full switch preempts in-flight load, stale fallback cannot overwrite newer model, and dispose stops ticker + remount restores governor', async () => {
    const sharedTicker = { started: true, stop() { this.started = false; }, start() { this.started = true; } };
    const systemTicker = { started: true, stop() { this.started = false; }, start() { this.started = true; } };

    const modelADeferred = createDeferred();
    const modelBDeferred = createDeferred();
    const fallbackDeferred = createDeferred();
    const destroyedModels = [];
    const fromCalls = [];

    const makeFakeLive2DModel = (name) => ({
        name,
        destroyed: false,
        alpha: 1,
        x: 0,
        y: 0,
        scale: { x: 1, y: 1, set(v) { this.x = v; this.y = v; } },
        removeAllListeners() {},
        destroy() {
            this.destroyed = true;
            destroyedModels.push(name);
        },
    });

    const live2dModelApi = {
        registerTicker() {},
        from(path) {
            fromCalls.push(path);
            if (path === '/model-A.model3.json') return modelADeferred.promise;
            if (path === '/model-B.model3.json') return modelBDeferred.promise;
            if (path === '/static/yui-lolita/yui-lolita.model3.json') return fallbackDeferred.promise;
            return Promise.resolve(makeFakeLive2DModel(path));
        },
    };
    const harness = createProductionVmHarness({
        scripts: [
            'static/avatar/avatar-runtime-host.js',
            'static/live2d/live2d-core.js',
            'static/live2d/live2d-model.js',
            'static/live2d/live2d-init.js',
        ],
        winExtra: {
            __LANLAN_IS_ELECTRON_PET__: true,
            lanlan_config: { model_type: 'live2d', live3d_sub_type: '', lanlan_name: 'lan' },
        },
        sandboxExtra: {
            PIXI: {
                live2d: { Live2DModel: live2dModelApi },
                Ticker: { shared: sharedTicker, system: systemTicker },
            },
        },
    });

    const { win, doc } = harness;
    try {
        const host = win.AvatarRuntimeHost;
        const l2d = win.live2dManager;
        const canvas = doc.getElementById('live2d-canvas');
        const origStop = () => { appTicker.started = false; };
        const origStart = () => { appTicker.started = true; };
        const appTicker = {
            started: true,
            maxFPS: 60,
            stop() {
                l2d._exitIdleTickMode({ restartGlobals: false });
                if (l2d._resolveGlobalTickers()) l2d._holdGlobalTickers();
                origStop();
            },
            start() {
                l2d._exitIdleTickMode();
                l2d._releaseGlobalTickers();
                origStart();
            },
            remove() {},
        };
        l2d._tickerOrigStop = origStop;
        l2d._tickerOrigStart = origStart;
        l2d.pixi_app = {
            ticker: appTicker,
            view: canvas,
            stage: { children: [], removeAllListeners() {}, removeChild() {}, removeChildren() {} },
        };
        l2d.isInitialized = true;
        l2d.ensurePIXIReady = async () => l2d.pixi_app;
        l2d._configureLoadedModel = async (model, _path, _opts, token) => {
            if (!l2d._isLoadTokenActive(token)) return;
            l2d._modelLoadState = 'ready';
            l2d._isModelReadyForInteraction = true;
        };

        // Part A: Start slow load A, then supersede with full switch B before A finishes.
        const switchA = host.activate({ kind: 'live2d', modelPath: '/model-A.model3.json', forceUnmountOthers: false });
        await new Promise((r) => setImmediate(r));
        assert.equal(l2d._isLoadingModel, true, 'load A should hold _isLoadingModel while awaiting Live2DModel.from');

        const switchB = host.activate({ kind: 'live2d', modelPath: '/model-B.model3.json', forceUnmountOthers: false });
        await new Promise((r) => setImmediate(r));
        assert.equal(fromCalls.includes('/model-B.model3.json'), true, 'full switch B must preempt in-flight load A instead of rejecting');

        // Reject superseded load A while B is still loading: A must NOT enter default fallback or clear B's _isLoadingModel!
        modelADeferred.reject(new Error('network-404-for-A'));
        const resA = await switchA;
        assert.equal(resA.ok, false);
        assert.equal(resA.stale, true);
        assert.equal(fromCalls.includes('/static/yui-lolita/yui-lolita.model3.json'), false, 'superseded load A must NOT trigger yui-lolita fallback');
        assert.equal(l2d._isLoadingModel, true, 'superseded load A finally must NOT clear newer load B lock');

        // Resolve load B -> B mounts cleanly.
        const modelB = makeFakeLive2DModel('model-B');
        modelBDeferred.resolve(modelB);
        const resB = await switchB;
        assert.equal(resB.ok, true);
        assert.equal(l2d.currentModel, modelB);
        assert.equal(l2d._isLoadingModel, false);

        // Part B: Load C fails and enters yui-lolita fallback, then switch D preempts during fallback await.
        const modelCDeferred = createDeferred();
        const modelDDeferred = createDeferred();
        live2dModelApi.from = (path) => {
            fromCalls.push(path);
            if (path === '/model-C.model3.json') return modelCDeferred.promise;
            if (path === '/model-D.model3.json') return modelDDeferred.promise;
            if (path === '/static/yui-lolita/yui-lolita.model3.json') return fallbackDeferred.promise;
            return Promise.resolve(makeFakeLive2DModel(path));
        };
        const switchC = host.activate({ kind: 'live2d', modelPath: '/model-C.model3.json', forceUnmountOthers: false });
        await new Promise((r) => setImmediate(r));
        modelCDeferred.reject(new Error('C-corrupt'));
        await new Promise((r) => setImmediate(r));
        assert.equal(fromCalls.includes('/static/yui-lolita/yui-lolita.model3.json'), true, 'active load C should enter fallback before D arrives');

        const switchD = host.activate({ kind: 'live2d', modelPath: '/model-D.model3.json', forceUnmountOthers: false });
        await new Promise((r) => setImmediate(r));
        const modelD = makeFakeLive2DModel('model-D');
        modelDDeferred.resolve(modelD);
        const resD = await switchD;
        assert.equal(resD.ok, true);
        assert.equal(l2d.currentModel, modelD);

        // Stale yui-lolita fallback resolves late -> must destroy fallback model and NOT clobber modelD!
        const staleFallbackModel = makeFakeLive2DModel('yui-fallback-stale');
        fallbackDeferred.resolve(staleFallbackModel);
        const resC = await switchC;
        assert.equal(resC.stale, true);
        assert.equal(staleFallbackModel.destroyed, true, 'stale fallback model must be destroyed');
        assert.equal(l2d.currentModel, modelD, 'stale fallback must NOT overwrite newer model D');

        // Part C: unmount('dispose') stops appTicker, clears governor, releases globals; remount restores both!
        l2d._startIdleFpsGovernor();
        assert.ok(l2d._idleFpsGovernorTimer !== null);
        await host.deactivate('live2d', 'dispose');
        assert.equal(appTicker.started, false, 'dispose must stop pixi_app.ticker');
        assert.equal(l2d._idleFpsGovernorTimer, null, 'dispose must stop idle FPS governor');
        assert.equal(sharedTicker.started, true, 'dispose must release PIXI.Ticker.shared');
        assert.equal(systemTicker.started, true, 'dispose must release PIXI.Ticker.system');

        const remountModel = makeFakeLive2DModel('model-E');
        live2dModelApi.from = async () => remountModel;
        const remountRes = await host.activate({ kind: 'live2d', modelPath: '/model-E.model3.json', forceUnmountOthers: false });
        assert.equal(remountRes.ok, true);
        assert.equal(appTicker.started, true, 'remounting Live2D must restart pixi_app.ticker');
        assert.ok(l2d._idleFpsGovernorTimer !== null, 'remounting Live2D on reused pixi_app must restore idle FPS governor');

        // Part D (cloud-pr-review optional #1): prepareOnly respects _goodbyeClicked without forcing container visible.
        l2d._goodbyeClicked = true;
        doc.getElementById('live2d-container').style.display = 'none';
        const goodbyePrep = await host.activate({ kind: 'live2d', prepareOnly: true, forceUnmountOthers: false });
        assert.equal(goodbyePrep.ok, true);
        assert.equal(goodbyePrep.result.skippedGoodbye, true);
        assert.equal(doc.getElementById('live2d-container').style.display, 'none', 'prepareOnly must not force showContainer when _goodbyeClicked is true');
    } finally {
        harness.cleanup();
    }
});

test('17. Real mmd-init.js + vrm-init.js: reuse restores floating buttons AND _stopIdleRotation cancels in-flight async switches', async () => {
    const harness = createProductionVmHarness({
        scripts: [
            'static/avatar/avatar-runtime-host.js',
            'static/mmd/mmd-init.js',
            'static/vrm/vrm-init.js',
        ],
    });
    const { win, doc, pendingTimeouts } = harness;
    try {
        const host = win.AvatarRuntimeHost;

        // Part A: MMD reuse restores floating buttons in both prepareOnly and no-rawPath mount.
        let mmdSetupCalls = 0;
        let mmdLoadAnimCalls = 0;
        let mmdPlayCalls = 0;
        const mmdLoadAnimDeferred = createDeferred();
        const mmdLoopListeners = [];
        win.mmdManager = {
            _isDisposed: false,
            _shouldRender: true,
            currentModel: { mesh: {} },
            animationModule: {
                mixer: {
                    addEventListener(type, fn) { if (type === 'loop') mmdLoopListeners.push(fn); },
                    removeEventListener(type, fn) {
                        const idx = mmdLoopListeners.indexOf(fn);
                        if (idx >= 0) mmdLoopListeners.splice(idx, 1);
                    },
                },
            },
            pauseRendering() { this._shouldRender = false; },
            resumeRendering() { this._shouldRender = true; },
            cleanupUI() { doc._elements.delete('mmd-floating-buttons'); },
            setupFloatingButtons() {
                mmdSetupCalls += 1;
                doc._elements.set('mmd-floating-buttons', makeFakeElement('mmd-floating-buttons'));
            },
            loadAnimation() {
                mmdLoadAnimCalls += 1;
                return mmdLoadAnimDeferred.promise;
            },
            playAnimation() { mmdPlayCalls += 1; },
        };

        // Trigger MMD unmount (cleans UI), then prepareOnly reuse -> must restore floating buttons.
        doc._elements.set('mmd-floating-buttons', makeFakeElement('mmd-floating-buttons'));
        await host.deactivate('mmd', 'switch');
        assert.equal(doc.getElementById('mmd-floating-buttons'), null);
        await host.activate({ kind: 'mmd', prepareOnly: true, forceUnmountOthers: false });
        assert.equal(mmdSetupCalls, 1, 'MMD prepareOnly reuse must recreate floating buttons');
        assert.ok(doc.getElementById('mmd-floating-buttons'));

        // Calling prepareOnly again while buttons already exist must NOT duplicate setupFloatingButtons.
        await host.activate({ kind: 'mmd', prepareOnly: true, forceUnmountOthers: false });
        assert.equal(mmdSetupCalls, 1);

        // Unmount again, then prepareOnly with a DIFFERENT modelPath must NOT resume stale model rendering.
        win.mmdManager.currentModel.url = '/user_mmd/old.pmx';
        let mmdResumeCallsMismatch = 0;
        win.mmdManager.resumeRendering = function () { mmdResumeCallsMismatch += 1; this._shouldRender = true; };
        await host.deactivate('mmd', 'switch');
        await host.activate({ kind: 'mmd', modelPath: '/user_mmd/new.pmx', prepareOnly: true, forceUnmountOthers: false });
        assert.equal(mmdResumeCallsMismatch, 0, 'MMD prepareOnly with mismatched modelPath must not flash-resume stale model');

        // Unmount again, then mount without rawPath -> must restore floating buttons.
        win.mmdModel = '';
        await host.deactivate('mmd', 'switch');
        const mmdReuseRes = await host.activate({ kind: 'mmd', forceUnmountOthers: false });
        assert.equal(mmdReuseRes.ok, true);
        assert.equal(mmdSetupCalls, 2, 'MMD no-rawPath mount reuse must recreate floating buttons');

        // Part B: MMD in-flight idle rotation loadAnimation cancelled by _stopMmdIdleRotation / unmount.
        pendingTimeouts.clear();
        win._startMmdIdleRotation(['/idle1.vmd', '/idle2.vmd']);
        assert.equal(mmdLoopListeners.length, 1);
        // Fire initial loop callback -> enters await mgr.loadAnimation(url).
        mmdLoopListeners[0]();
        assert.equal(mmdLoadAnimCalls, 1, 'MMD idle loop must actually enter mgr.loadAnimation() before unmount');
        assert.equal(mmdLoopListeners.length, 0);
        const timeoutsAfterStopBefore = pendingTimeouts.size;
        assert.equal(timeoutsAfterStopBefore, 0);
        // Stop rotation via unmount while loadAnimation is still in flight.
        await host.deactivate('mmd', 'switch');
        mmdLoadAnimDeferred.resolve();
        await new Promise((r) => setImmediate(r));
        assert.equal(mmdPlayCalls, 0, 'cancelled MMD idle rotation must NOT call playAnimation() after resolve');
        assert.equal(mmdLoopListeners.length, 0, 'cancelled MMD idle rotation must NOT attach new loop listener');
        assert.equal(pendingTimeouts.size, 0, 'cancelled MMD idle rotation must NOT schedule new fallback timeout');

        // Part C: Symmetric VRM reuse floating buttons + VRM in-flight idle rotation cancellation.
        let vrmSetupCalls = 0;
        let vrmPlayVrmaCalls = 0;
        const vrmPlayDeferred = createDeferred();
        const vrmLoopListeners = [];
        win.vrmManager = {
            _isDisposed: false,
            _isInitialized: true,
            scene: {},
            camera: {},
            renderer: {},
            currentModel: { vrm: { scene: {} } },
            animation: {
                vrmaMixer: {
                    addEventListener(type, fn) { if (type === 'loop') vrmLoopListeners.push(fn); },
                    removeEventListener(type, fn) {
                        const idx = vrmLoopListeners.indexOf(fn);
                        if (idx >= 0) vrmLoopListeners.splice(idx, 1);
                    },
                },
            },
            pauseRendering() {},
            resumeRendering() {},
            cleanupUI() { doc._elements.delete('vrm-floating-buttons'); },
            setupFloatingButtons() {
                vrmSetupCalls += 1;
                doc._elements.set('vrm-floating-buttons', makeFakeElement('vrm-floating-buttons'));
            },
            playVRMAAnimation() {
                vrmPlayVrmaCalls += 1;
                return vrmPlayDeferred.promise;
            },
        };
        await host.activate({ kind: 'vrm', prepareOnly: true, forceUnmountOthers: false });
        assert.equal(vrmSetupCalls, 1, 'VRM prepareOnly reuse must recreate floating buttons');

        pendingTimeouts.clear();
        win._startVrmIdleRotation(['/vrm1.vrma', '/vrm2.vrma']);
        assert.equal(vrmLoopListeners.length, 1);
        vrmLoopListeners[0]();
        assert.equal(vrmPlayVrmaCalls, 1, 'VRM idle loop must actually enter mgr.playVRMAAnimation() before stop');
        win._stopVrmIdleRotation();
        vrmPlayDeferred.resolve(true);
        await new Promise((r) => setImmediate(r));
        assert.equal(vrmLoopListeners.length, 0, 'cancelled VRM idle rotation must NOT attach loop listener');
        assert.equal(pendingTimeouts.size, 0, 'cancelled VRM idle rotation must NOT schedule fallback timeout');
    } finally {
        harness.cleanup();
    }
});

test('18. Real vrm-init.js + vrm-manager.js: same-kind checkAndLoadVRM abort, VRMCore readiness gating, and concurrent dispose canvas/UI isolation', async () => {
    // Part A: Same-kind host.activate('vrm', B) supersedes in-flight checkAndLoadVRM(A).
    const fetchDeferred = createDeferred();
    const checkLoads = [];
    const checkHarness = createProductionVmHarness({
        scripts: [
            'static/avatar/avatar-runtime-host.js',
            'static/vrm/vrm-init.js',
        ],
        winExtra: {
            _cardExportPage: false,
            __nekoPageModelConfigPending: false,
            lanlan_config: { lanlan_name: 'lan', model_type: 'vrm', vrm: '/user_vrm/A.vrm' },
            convertVRMModelPath: (p) => p,
        },
        sandboxExtra: {
            fetch: () => fetchDeferred.promise,
        },
    });
    try {
        const host = checkHarness.win.AvatarRuntimeHost;
        checkHarness.win.VRM_PATHS.isLoaded = true;
        checkHarness.win.vrmManager = {
            _isDisposed: false,
            _isInitialized: true,
            scene: {},
            camera: {},
            renderer: {},
            _activeLoadToken: 0,
            currentModel: { url: '/user_vrm/old.vrm', vrm: { scene: {} } },
            async loadModel(url) {
                this._activeLoadToken += 1;
                checkLoads.push(url);
                this.currentModel = { url, vrm: { scene: {} } };
            },
            resumeRendering() {},
        };
        const checkPromise = checkHarness.win.checkAndLoadVRM();
        // Same-kind newer VRM activation supersedes checkAndLoadVRM before fetch resolves.
        await host.activate({ kind: 'vrm', modelPath: '/user_vrm/B.vrm', forceUnmountOthers: false });
        assert.deepEqual(checkLoads, ['/user_vrm/B.vrm']);

        fetchDeferred.resolve({
            ok: true,
            json: async () => ({ 猫娘: { lan: { model_type: 'vrm', vrm: '/user_vrm/A.vrm', lighting: {} } } }),
        });
        await checkPromise;
        assert.deepEqual(checkLoads, ['/user_vrm/B.vrm'], 'superseded checkAndLoadVRM must NOT reload old VRM A after same-kind host switch');

        // Cross-type fallback (cloud-pr-review #5): local lanlan_config is still live2d, server switched same character to vrm,
        // and no switch occurred during flight -> checkAndLoadVRM MUST still load the VRM model!
        checkHarness.win.lanlan_config.model_type = 'live2d';
        checkHarness.sandbox.fetch = async () => ({
            ok: true,
            json: async () => ({ 猫娘: { lan: { model_type: 'vrm', vrm: '/user_vrm/C.vrm', lighting: {} } } }),
        });
        await checkHarness.win.checkAndLoadVRM();
        assert.deepEqual(checkLoads, ['/user_vrm/B.vrm', '/user_vrm/C.vrm'], 'checkAndLoadVRM must preserve cross-type fallback when local model_type was still live2d');
    } finally {
        checkHarness.cleanup();
    }

    // Part B: VRMManager defined WITHOUT VRMCore/vrmModuleLoaded must wait for vrm-modules-ready instead of throwing.
    const gateHarness = createProductionVmHarness({
        scripts: [
            'static/avatar/avatar-runtime-host.js',
            'static/vrm/vrm-init.js',
        ],
        winExtra: {
            vrmModuleLoaded: false,
            VRMManager: class StubVrmManager {
                constructor() {
                    if (typeof gateHarness.win.VRMCore !== 'function') {
                        throw new Error('VRMCore 尚未加载');
                    }
                    this._isInitialized = true;
                    this.scene = {};
                    this.camera = {};
                    this.renderer = {};
                    this.currentModel = { vrm: { scene: {} } };
                }
                async loadModel() { this.currentModel = { vrm: { scene: {} } }; }
                resumeRendering() {}
            },
        },
    });
    try {
        const host = gateHarness.win.AvatarRuntimeHost;
        // Timeout branch when VRMCore never arrives -> clean abort, no throw.
        const abortPromise = host.activate({ kind: 'vrm', modelPath: '/a.vrm', moduleTimeoutMs: 50, forceUnmountOthers: false });
        // Trigger the registered waitForVRMModules timeout deterministically.
        const timeoutEntries = Array.from(gateHarness.pendingTimeouts.entries());
        assert.equal(timeoutEntries.length, 1, 'waitForVRMModules must wait when VRMCore/vrmModuleLoaded are missing');
        const [tid, entry] = timeoutEntries[0];
        gateHarness.pendingTimeouts.delete(tid);
        entry.fn();
        const abortRes = await abortPromise;
        assert.equal(abortRes.ok, false);
        assert.equal(abortRes.aborted, true);
        assert.equal(abortRes.result.reason, 'vrm-modules-unavailable');

        // Ready event branch: fire vrm-modules-ready after VRMCore becomes available -> mounts cleanly!
        const waitPromise = host.activate({ kind: 'vrm', modelPath: '/b.vrm', moduleTimeoutMs: 500, forceUnmountOthers: false });
        gateHarness.win.VRMCore = function FakeVRMCore() {};
        gateHarness.win.vrmModuleLoaded = true;
        gateHarness.win.dispatchEvent(new gateHarness.win.CustomEvent('vrm-modules-ready'));
        const okRes = await waitPromise;
        assert.equal(okRes.ok, true);
        assert.equal(host.getActiveKind(), 'vrm');
    } finally {
        gateHarness.cleanup();
    }

    // Part C: Real VRMManager.prototype.dispose() isolates shared #vrm-canvas & UI when newer window.vrmManager took over.
    const disposeHarness = createProductionVmHarness({
        scripts: ['static/vrm/vrm-manager.js'],
        winExtra: {
            VRMCore: class FakeCore { constructor() {} },
            VRMAnimation: class FakeAnim { constructor() {} dispose() {} },
            VRMInteraction: class FakeInter { constructor() {} },
            VRMExpression: class FakeExpr { constructor() {} },
        },
    });
    try {
        const { win, doc } = disposeHarness;
        const canvas = doc.getElementById('vrm-canvas');
        canvas.style.display = 'block';
        canvas.style.opacity = '1';

        const disposeVrmDeferred = createDeferred();
        let rendererDisposed = 0;
        let cleanupUiCalls = 0;
        let closeSettingsCalls = 0;
        let cleanupVrmInitCalls = 0;
        let removedCoreListeners = 0;

        win.cleanupVRMInit = () => { cleanupVrmInitCalls += 1; };
        const origRemoveListener = win.removeEventListener.bind(win);
        win.removeEventListener = (type, fn) => {
            if (type === 'resize') removedCoreListeners += 1;
            return origRemoveListener(type, fn);
        };

        const oldMgr = new win.VRMManager();
        oldMgr.core = { disposeVRM: () => disposeVrmDeferred.promise };
        oldMgr.renderer = {
            domElement: canvas,
            dispose() { rendererDisposed += 1; },
        };
        oldMgr.cleanupUI = () => { cleanupUiCalls += 1; };
        oldMgr.closeAllSettingsWindows = () => { closeSettingsCalls += 1; };
        oldMgr._coreWindowHandlers = [{ event: 'resize', handler: () => {} }];
        win.vrmManager = oldMgr;

        const disposePromise = oldMgr.dispose();
        // While oldMgr awaits core.disposeVRM(), a newer manager takes over window.vrmManager & #vrm-canvas!
        const newMgr = { _isDisposed: false, currentModel: { vrm: { scene: {} } } };
        win.vrmManager = newMgr;

        disposeVrmDeferred.resolve();
        await disposePromise;

        assert.equal(rendererDisposed, 1, 'old renderer.dispose() must still free WebGL resources');
        assert.equal(removedCoreListeners, 1, 'old instance window handlers must still be detached');
        assert.equal(canvas.style.display, 'block', 'superseded VRMManager.dispose() must NOT hide shared #vrm-canvas');
        assert.equal(canvas.style.opacity, '1', 'superseded VRMManager.dispose() must NOT zero opacity on shared #vrm-canvas');
        assert.equal(cleanupUiCalls, 0, 'superseded VRMManager.dispose() must NOT run shared cleanupUI()');
        assert.equal(closeSettingsCalls, 0, 'superseded VRMManager.dispose() must NOT close newer settings windows');
        assert.equal(cleanupVrmInitCalls, 0, 'superseded VRMManager.dispose() must NOT remove global visibilitychange listener');

        // Part D (cloud-pr-review #4): VRMManager.setLocked prefers core.setLocked over interaction.setLocked (symmetric with MMDManager).
        const lockMgr = new win.VRMManager();
        const lockCallOrder = [];
        lockMgr.core = { setLocked(v) { lockCallOrder.push(['core', v]); } };
        lockMgr.interaction = { setLocked(v) { lockCallOrder.push(['interaction', v]); } };
        lockMgr.setLocked(true);
        assert.deepEqual(lockCallOrder, [['core', true]], 'VRMManager.setLocked must delegate to core.setLocked first to sync UI/controls');
    } finally {
        disposeHarness.cleanup();
    }
});

test('19. Real pngtuber-core.js + vrm-init.js: VRM->PNGTuber during isSwitchingCatgirl preserves VRM model for rollback until commit', async () => {
    const harness = createProductionVmHarness({
        scripts: [
            'static/avatar/avatar-runtime-host.js',
            'static/vrm/vrm-init.js',
            'static/pngtuber-core.js',
        ],
        winExtra: {
            appState: { isSwitchingCatgirl: true },
        },
    });
    const { win, doc } = harness;
    try {
        let retireCalls = 0;
        let pauseCalls = 0;
        let cleanupUiCalls = 0;
        const vrmModelRef = { url: '/user_vrm/keep-for-rollback.vrm', vrm: { scene: {} } };
        win.vrmManager = {
            _isDisposed: false,
            _activeLoadToken: 1,
            currentModel: vrmModelRef,
            retireAfterNonVrmCommit() {
                retireCalls += 1;
                this.currentModel = null;
            },
            pauseRendering() { pauseCalls += 1; },
            cleanupUI() { cleanupUiCalls += 1; },
        };
        const pngMgr = new win.PNGTuberManager();
        win.pngtuberManager = pngMgr;
        pngMgr.load = async () => false; // Simulate failed PNGTuber load during switch -> rollback needed!

        await win.loadPNGTuberAvatar({ idle_image: '/broken.png' });
        assert.equal(retireCalls, 0, 'VRM must NOT be retired before switch commits while isSwitchingCatgirl is true');
        assert.equal(win.vrmManager.currentModel, vrmModelRef, 'VRM currentModel must remain intact for rollback');
        assert.equal(pauseCalls, 1, 'VRM rendering should still pause while hidden');
        assert.equal(cleanupUiCalls, 1, 'VRM floating UI should still clean up while hidden');
        assert.equal(doc.getElementById('vrm-container').style.display, 'none');

        // Outside isSwitchingCatgirl (normal committed switch), PNGTuber actually mounts AND VRM IS retired.
        win.appState.isSwitchingCatgirl = false;
        pngMgr.load = async (cfg) => {
            pngMgr.image = { src: cfg.idle_image || '/ok.png', getAttribute: (k) => (k === 'src' ? (cfg.idle_image || '/ok.png') : null) };
            pngMgr._reviewedHidden = false;
            return true;
        };
        pngMgr.show = () => {
            const c = doc.getElementById('pngtuber-container');
            c.style.display = 'block';
            c.classList.remove('hidden');
            pngMgr._reviewedHidden = false;
        };
        await win.loadPNGTuberAvatar({ idle_image: '/ok.png' });
        assert.equal(retireCalls, 1, 'VRM must be retired when not in uncommitted isSwitchingCatgirl transition');
        assert.equal(win.vrmManager.currentModel, null);
        assert.equal(win.AvatarRuntimeHost.getActiveKind(), 'pngtuber', 'successful committed load must mount PNGTuber as active');
        assert.equal(doc.getElementById('pngtuber-container').style.display, 'block');
    } finally {
        harness.cleanup();
    }
});

test('20. Host activate failure/abort rolls back latestRequestedKind (no dual-avatar overlap) AND live2d _configureLoadedModel blocks stale preemption clobbering', async () => {
    // Part A (verifier P1 #1): Failed/aborted activate rolls back latestRequestedKind so late stale winner is unmounted.
    const winA = makeEventBusWindow();
    const docA = makeFakeDocument();
    const hostA = createAvatarRuntimeHost({ window: winA, document: docA });

    const slowL2dDeferred = createDeferred();
    let vrmFailUnmount = false;
    let l2dMountMode = 'slow';
    const live2dA = makeValidAdapter('live2d', {
        mount() {
            if (l2dMountMode === 'slow') {
                return slowL2dDeferred.promise.then(() => {
                    live2dA.state.mounted = true;
                    return { mounted: true };
                });
            }
            if (l2dMountMode === 'abort') return { aborted: true };
            if (l2dMountMode === 'false') return { mounted: false };
            if (l2dMountMode === 'throw') throw new Error('l2d-mount-boom');
            live2dA.state.mounted = true;
            return { mounted: true };
        },
    });
    const vrmA = makeValidAdapter('vrm', {
        unmount(reason) {
            if (vrmFailUnmount) {
                return Promise.reject(new Error('vrm-unmount-fail'));
            }
            vrmA.state.unmountReasons.push(reason);
            vrmA.state.mounted = false;
        },
    });
    hostA.registerAdapter(live2dA);
    hostA.registerAdapter(vrmA);

    // 1) Slow live2d #1 (token 1) in flight -> switch to vrm (token 2).
    const slowL2dPromise = hostA.activate({ kind: 'live2d', modelPath: '/slow.model3.json' });
    await hostA.activate({ kind: 'vrm', modelPath: '/vrm.vrm' });
    assert.equal(hostA.getActiveKind(), 'vrm');
    assert.equal(hostA.getLatestRequestedKind(), 'vrm');

    // 2) Switch back to live2d #2 (token 3), but vrm.unmount rejects -> latestRequestedKind MUST roll back to 'vrm'.
    vrmFailUnmount = true;
    await assert.rejects(() => hostA.activate({ kind: 'live2d', modelPath: '/l2d-2.model3.json' }), /vrm-unmount-fail/);
    assert.equal(hostA.getActiveKind(), 'vrm');
    assert.equal(hostA.getLatestRequestedKind(), 'vrm', 'failed activate unmount must roll back latestRequestedKind to active vrm');

    // 3) Slow live2d #1 resolves late -> cleanupStaleWinner must unmount it (no dual-avatar overlap!).
    slowL2dDeferred.resolve();
    const staleL2dRes = await slowL2dPromise;
    assert.equal(staleL2dRes.stale, true);
    assert.equal(vrmA.state.mounted, true, 'active VRM must stay mounted');
    assert.equal(live2dA.state.mounted, false, 'late stale Live2D must be unmounted rather than overlapping active VRM');
    assert.ok(live2dA.state.unmountReasons.includes('stale-switch'));

    // 4) Unregistered adapter, aborted, mounted:false, mount throw, and registerAdapter replacement all roll back latestRequestedKind.
    // Note: when vrm is unmounted during activate(), activeKind becomes null -> rollback must clear latestRequestedKind to null (not keep targetKind).
    vrmFailUnmount = false;
    const unregRes = await hostA.activate({ kind: 'mmd', forceUnmountOthers: false });
    assert.equal(unregRes.reason, 'unregistered-adapter');
    assert.equal(hostA.getActiveKind(), null);
    assert.equal(hostA.getLatestRequestedKind(), null, 'unregistered-adapter must clear latestRequestedKind rather than leaving mmd');

    await hostA.activate({ kind: 'vrm', modelPath: '/vrm.vrm' });
    l2dMountMode = 'abort';
    const abortRes = await hostA.activate({ kind: 'live2d', forceUnmountOthers: false });
    assert.equal(abortRes.aborted, true);
    assert.equal(hostA.getLatestRequestedKind(), null, 'aborted mount must roll back latestRequestedKind (not leave live2d)');

    await hostA.activate({ kind: 'vrm', modelPath: '/vrm.vrm' });
    l2dMountMode = 'false';
    const failRes = await hostA.activate({ kind: 'live2d', forceUnmountOthers: false });
    assert.equal(failRes.failed, true);
    assert.equal(hostA.getLatestRequestedKind(), null, 'mounted:false must roll back latestRequestedKind (not leave live2d)');

    await hostA.activate({ kind: 'vrm', modelPath: '/vrm.vrm' });
    l2dMountMode = 'throw';
    await assert.rejects(() => hostA.activate({ kind: 'live2d', forceUnmountOthers: false }), /l2d-mount-boom/);
    assert.equal(hostA.getLatestRequestedKind(), null, 'sync mount throw must roll back latestRequestedKind (not leave live2d)');

    await hostA.activate({ kind: 'vrm', modelPath: '/vrm.vrm' });
    assert.equal(hostA.getActiveKind(), 'vrm');
    assert.equal(hostA.getLatestRequestedKind(), 'vrm');
    const replacementVrm = makeValidAdapter('vrm');
    hostA.registerAdapter(replacementVrm);
    assert.equal(hostA.getActiveKind(), null);
    assert.equal(hostA.getLatestRequestedKind(), null, 'replacing active adapter must clear stale latestRequestedKind');
    hostA.destroy();

    // Part B (verifier P1 #2): Real live2d-model.js _configureLoadedModel blocks stale A from clobbering newer B across fetch/preTick awaits.
    const fetchAReached = createDeferred();
    const fetchADeferred = createDeferred();
    const preTickCReached = createDeferred();
    const preTickCDeferred = createDeferred();
    let fetchCalls = 0;
    const harness = createProductionVmHarness({
        scripts: [
            'static/avatar/avatar-runtime-host.js',
            'static/live2d/live2d-core.js',
            'static/live2d/live2d-model.js',
            'static/live2d/live2d-init.js',
        ],
        sandboxExtra: {
            requestAnimationFrame: (cb) => {
                queueMicrotask(() => cb(16));
                return 1;
            },
            fetch: (url) => {
                fetchCalls += 1;
                if (String(url).includes('modelA')) {
                    fetchAReached.resolve();
                    return fetchADeferred.promise;
                }
                return Promise.resolve({ ok: false, status: 404, json: async () => ({}) });
            },
        },
    });
    try {
        const { win, doc, sandbox } = harness;
        const host = win.AvatarRuntimeHost;
        const mgr = win.live2dManager;
        const canvas = doc.getElementById('live2d-canvas');
        mgr.pixi_app = {
            view: canvas,
            stage: { addChild() {}, removeChild() {} },
            ticker: { started: true, start() { this.started = true; }, stop() { this.started = false; }, remove() {} },
        };
        mgr.ensurePIXIReady = async () => {};
        mgr.applyModelSettings = () => {};
        mgr.setupDragAndDrop = () => {};
        mgr.setupWheelZoom = () => {};
        mgr.setupTouchZoom = () => {};
        mgr.enableMouseTracking = () => {};
        mgr.setupFloatingButtons = () => {};
        mgr.setFullscreenTrackingEnabled = () => {};
        mgr.setupHTMLLockIcon = () => {};
        mgr._validateEyeBlinkGroup = () => {};
        mgr._forceEyeBlinkOpen = () => {};
        mgr.installMouthOverride = () => {};
        mgr._loadDisplayInfo = async () => {};
        mgr._loadModelDirectoryParameters = async () => ({});
        mgr._applyEffectiveModelParameters = () => {};
        mgr.setupIdleMotionLoop = () => {};
        mgr.setEmotion = async () => {};
        mgr.removeModel = async () => { mgr.currentModel = null; };

        let recordInitialCalls = 0;
        let setupPersistentCalls = 0;
        mgr.recordInitialParameters = () => { recordInitialCalls += 1; };
        mgr.syncEmotionMappingWithServer = async () => {};
        mgr.setupPersistentExpressions = async () => { setupPersistentCalls += 1; };
        mgr._waitForModelVisualStability = async () => true;
        mgr._preTickPhysics = async (model) => {
            if (model.name === 'modelC') {
                preTickCReached.resolve();
                await preTickCDeferred.promise;
            }
        };
        mgr._checkSnapRequired = async (model) => ({ targetX: model.name === 'modelC' ? 999 : 10, targetY: 20 });

        const makeFakeLive2DModel = (name, happyFile) => ({
            name,
            destroyed: false,
            alpha: 1,
            x: 0,
            y: 0,
            parent: mgr.pixi_app.stage,
            destroy() { this.destroyed = true; },
            internalModel: {
                coreModel: {},
                settings: {
                    json: {
                        EmotionMapping: { expressions: { happy: [happyFile] }, motions: {} },
                        FileReferences: { Expressions: [{ Name: 'happy', File: happyFile }] },
                    },
                },
            },
        });
        sandbox.PIXI.live2d.Live2DModel.from = async (path) => {
            if (String(path).includes('modelA')) return makeFakeLive2DModel('modelA', 'a_happy.exp3.json');
            if (String(path).includes('modelB')) return makeFakeLive2DModel('modelB', 'b_happy.exp3.json');
            if (String(path).includes('modelC')) return makeFakeLive2DModel('modelC', 'c_happy.exp3.json');
            return makeFakeLive2DModel('modelD', 'd_happy.exp3.json');
        };

        // Probe 1: Model A suspends in fetch(filesApiUrl), Model B preempts & completes, then A's fetch rejects.
        const loadAPromise = host.activate({ kind: 'live2d', modelPath: '/static/live2d/modelA/modelA.model3.json', forceUnmountOthers: false });
        await fetchAReached.promise;
        assert.ok(fetchCalls >= 1, 'Model A should have reached fetch(filesApiUrl)');

        const loadBRes = await host.activate({ kind: 'live2d', modelPath: '/static/live2d/modelB/modelB.model3.json', forceUnmountOthers: false });
        assert.equal(loadBRes.ok, true);
        assert.equal(mgr.currentModel.name, 'modelB');
        assert.deepEqual(mgr.emotionMapping.expressions.happy, ['b_happy.exp3.json']);
        assert.equal(mgr._modelLoadState, 'ready');
        assert.equal(recordInitialCalls, 1);
        assert.equal(setupPersistentCalls, 1);

        fetchADeferred.reject(new Error('network-fail-for-stale-A'));
        const loadARes = await loadAPromise;
        assert.equal(loadARes.stale, true);
        assert.equal(mgr.currentModel.name, 'modelB', 'stale A must NOT replace currentModel B');
        assert.deepEqual(mgr.emotionMapping.expressions.happy, ['b_happy.exp3.json'], 'stale A fetch catch must NOT clobber Model B emotionMapping');
        assert.equal(recordInitialCalls, 1, 'stale A must NOT re-run recordInitialParameters on Model B');
        assert.equal(setupPersistentCalls, 1, 'stale A must NOT re-run setupPersistentExpressions on Model B');
        assert.equal(mgr._modelLoadState, 'ready');

        // Probe 2: Model C suspends in _preTickPhysics, Model D preempts & reaches 'ready', then C's _preTickPhysics resolves.
        const loadCPromise = host.activate({ kind: 'live2d', modelPath: '/static/live2d/modelC/modelC.model3.json', forceUnmountOthers: false });
        await preTickCReached.promise;
        const loadDRes = await host.activate({ kind: 'live2d', modelPath: '/static/live2d/modelD/modelD.model3.json', forceUnmountOthers: false });
        assert.equal(loadDRes.ok, true);
        assert.equal(mgr.currentModel.name, 'modelD');
        assert.equal(mgr._modelLoadState, 'ready');

        preTickCDeferred.resolve();
        const loadCRes = await loadCPromise;
        assert.equal(loadCRes.stale, true);
        assert.equal(mgr.currentModel.name, 'modelD');
        assert.equal(mgr._modelLoadState, 'ready', 'stale C returning from _preTickPhysics must NOT overwrite ready state with settling');
    } finally {
        harness.cleanup();
    }
});

test('21. Real VRM/MMD prepareOnly respects goodbye/return state, direct live2d.loadModel rejects LoadSuperseded after _configureLoadedModel preemption, host destroy guards all mutators, and rollback excludes failed targetKind', async () => {
    // Part A (adv-desktop P1 #1): Real VRM & MMD prepareOnly in goodbye/return state must NOT show container, resume rendering, or rebuild buttons.
    const goodbyeHarness = createProductionVmHarness({
        scripts: [
            'static/avatar/avatar-runtime-host.js',
            'static/vrm/vrm-init.js',
            'static/mmd/mmd-init.js',
        ],
    });
    try {
        const { win, doc } = goodbyeHarness;
        const host = win.AvatarRuntimeHost;
        let vrmResume = 0;
        let vrmButtons = 0;
        let mmdResume = 0;
        let mmdButtons = 0;

        // Verify _goodbyeClicked and _isInReturnState INDEPENDENTLY on BOTH VRM and MMD (4 separate cases).
        for (const [goodbyeFlag, returnFlag, label] of [
            [true, false, '_goodbyeClicked only'],
            [false, true, '_isInReturnState only'],
        ]) {
            vrmResume = 0;
            vrmButtons = 0;
            doc.getElementById('vrm-container').style.display = 'none';
            doc.getElementById('vrm-container').classList.add('hidden');
            win.vrmManager = {
                _isDisposed: false,
                _goodbyeClicked: goodbyeFlag,
                _isInReturnState: returnFlag,
                currentModel: { url: '/user_vrm/a.vrm', vrm: { scene: {} } },
                resumeRendering() { vrmResume += 1; },
                setupFloatingButtons() { vrmButtons += 1; },
            };
            const vrmPrep = await host.activate({ kind: 'vrm', modelPath: '/user_vrm/a.vrm', prepareOnly: true, forceUnmountOthers: false });
            assert.equal(vrmPrep.ok, true);
            assert.equal(vrmPrep.result.skippedGoodbye, true, `VRM prepareOnly (${label}) must report skippedGoodbye`);
            assert.equal(doc.getElementById('vrm-container').style.display, 'none', `VRM prepareOnly (${label}) must keep container hidden`);
            assert.equal(doc.getElementById('vrm-container').classList.contains('hidden'), true);
            assert.equal(vrmResume, 0, `VRM prepareOnly (${label}) must NOT wake rendering`);
            assert.equal(vrmButtons, 0, `VRM prepareOnly (${label}) must NOT recreate floating buttons`);

            mmdResume = 0;
            mmdButtons = 0;
            doc.getElementById('mmd-container').style.display = 'none';
            doc.getElementById('mmd-container').classList.add('hidden');
            win.mmdManager = {
                _isDisposed: false,
                _goodbyeClicked: goodbyeFlag,
                _isInReturnState: returnFlag,
                currentModel: { url: '/user_mmd/a.pmx', mesh: {} },
                resumeRendering() { mmdResume += 1; },
                setupFloatingButtons() { mmdButtons += 1; },
            };
            const mmdPrep = await host.activate({ kind: 'mmd', modelPath: '/user_mmd/a.pmx', prepareOnly: true, forceUnmountOthers: false });
            assert.equal(mmdPrep.ok, true);
            assert.equal(mmdPrep.result.skippedGoodbye, true, `MMD prepareOnly (${label}) must report skippedGoodbye`);
            assert.equal(doc.getElementById('mmd-container').style.display, 'none', `MMD prepareOnly (${label}) must keep container hidden`);
            assert.equal(doc.getElementById('mmd-container').classList.contains('hidden'), true);
            assert.equal(mmdResume, 0, `MMD prepareOnly (${label}) must NOT wake rendering`);
            assert.equal(mmdButtons, 0, `MMD prepareOnly (${label}) must NOT recreate floating buttons`);
        }
    } finally {
        goodbyeHarness.cleanup();
    }

    // Part B (adv-desktop P1 #2): Direct live2dManager.loadModel() rejects LoadSuperseded when superseded inside _configureLoadedModel (main & fallback paths).
    const directHarness = createProductionVmHarness({
        scripts: [
            'static/live2d/live2d-core.js',
            'static/live2d/live2d-model.js',
        ],
    });
    try {
        const { win, doc, sandbox } = directHarness;
        const mgr = new win.Live2DManager();
        mgr.pixi_app = {
            view: doc.getElementById('live2d-canvas'),
            stage: { addChild() {}, removeChild() {} },
            ticker: { started: true, start() {}, stop() {}, remove() {} },
        };
        mgr.removeModel = async () => { mgr.currentModel = null; };

        const makeModel = (name) => ({ name, destroyed: false, destroy() { this.destroyed = true; }, internalModel: { settings: { json: {} } } });

        // Main path: superseded during _configureLoadedModel -> must reject LoadSuperseded, not resolve with modelA.
        const mainCfgReached = createDeferred();
        const mainGate = createDeferred();
        mgr._configureLoadedModel = async () => {
            mainCfgReached.resolve();
            await mainGate.promise;
        };
        sandbox.PIXI.live2d.Live2DModel.from = async () => makeModel('A');
        const mainPromise = mgr.loadModel('/static/live2d/a/a.model3.json');
        await mainCfgReached.promise;
        mgr._activeLoadToken += 1;
        mgr._isLoadingModel = false;
        mainGate.resolve();
        await assert.rejects(() => mainPromise, (err) => err && err.name === 'LoadSuperseded', 'direct loadModel main path must reject LoadSuperseded after _configureLoadedModel preemption');

        // Fallback path: main fails, fallback enters _configureLoadedModel and is superseded -> must also reject LoadSuperseded.
        const fallbackCfgReached = createDeferred();
        const fallbackGate = createDeferred();
        let fromCalls = 0;
        sandbox.PIXI.live2d.Live2DModel.from = async (p) => {
            fromCalls += 1;
            if (fromCalls === 1) throw new Error('primary-broken');
            return makeModel('fallback-' + p);
        };
        mgr._configureLoadedModel = async () => {
            fallbackCfgReached.resolve();
            await fallbackGate.promise;
        };
        const fallbackPromise = mgr.loadModel('/static/live2d/broken/broken.model3.json');
        await fallbackCfgReached.promise;
        mgr._activeLoadToken += 1;
        mgr._isLoadingModel = false;
        fallbackGate.resolve();
        await assert.rejects(() => fallbackPromise, (err) => err && err.name === 'LoadSuperseded', 'direct loadModel fallback path must reject LoadSuperseded after _configureLoadedModel preemption');
    } finally {
        directHarness.cleanup();
    }

    // Part C (adv-desktop P2 #3) & Part D (#776 note #4): destroy() blocks all mutators AND rollback excludes failed targetKind when activeKind === null.
    const winC = makeEventBusWindow();
    const docC = makeFakeDocument();
    const hostC = createAvatarRuntimeHost({ window: winC, document: docC });
    const rogueL2d = makeValidAdapter('live2d', {
        mount() {
            rogueL2d.state.mounted = true; // simulates rogue mounted state even though mount reports aborted
            return { aborted: true };
        },
    });
    hostC.registerAdapter(rogueL2d);
    const abortedWithRogue = await hostC.activate({ kind: 'live2d' });
    assert.equal(abortedWithRogue.aborted, true);
    assert.equal(hostC.getActiveKind(), null);
    assert.equal(hostC.getLatestRequestedKind(), null, 'rollback must exclude failed targetKind when activeKind is null');
    assert.equal(rogueL2d.state.mounted, false, 'rogue mounted targetKind must be cleaned up on rollback');

    // Verify legacy floating-buttons event bridges BEFORE destroy(), and stops bridging AFTER destroy().
    let canonicalReadyCount = 0;
    winC.addEventListener('neko:avatar-floating-buttons-ready', () => { canonicalReadyCount += 1; });
    winC.dispatchEvent(new winC.CustomEvent('live2d-floating-buttons-ready', { detail: { kind: 'live2d' } }));
    assert.equal(canonicalReadyCount, 1, 'legacy floating-buttons-ready must bridge before destroy()');

    const tokenBeforeDestroy = hostC.getSwitchToken();
    hostC.destroy();
    const tokenAfterDestroy = hostC.getSwitchToken();
    assert.ok(tokenAfterDestroy > tokenBeforeDestroy);

    winC.dispatchEvent(new winC.CustomEvent('live2d-floating-buttons-ready', { detail: { kind: 'live2d' } }));
    assert.equal(canonicalReadyCount, 1, 'legacy floating-buttons-ready must NOT bridge after destroy()');

    const vrmAfter = makeValidAdapter('vrm');
    let subCalled = false;
    const unsubNoop = hostC.subscribe(() => { subCalled = true; });
    assert.equal(typeof unsubNoop, 'function');
    const unregNoop = hostC.registerAdapter(vrmAfter);
    assert.equal(typeof unregNoop, 'function');
    assert.equal(hostC.hasAdapter('vrm'), false, 'registerAdapter after destroy must be a no-op');

    const actAfter = await hostC.activate({ kind: 'vrm' });
    assert.equal(actAfter.ok, false);
    assert.equal(actAfter.stale, true);
    assert.equal(actAfter.reason, 'destroyed');
    assert.equal(hostC.getSwitchToken(), tokenAfterDestroy, 'activate after destroy must NOT bump switchToken');
    assert.equal(hostC.getLatestRequestedKind(), null, 'activate after destroy must NOT mutate latestRequestedKind');
    assert.equal(await hostC.deactivate('vrm'), false, 'deactivate after destroy must return false');
    assert.deepEqual(hostC.unmountOthers('vrm'), { stale: true }, 'unmountOthers after destroy must return { stale: true }');
    assert.equal(subCalled, false, 'subscribe after destroy must not receive events across any post-destroy operations');
});

test('22. Round 3 regressions: host destroy/stale/deactivate guards, live2d prepareOnly dispose & async metadata tokens, VRM/MMD superseded direct load & dispose document listeners, PNGTuber watchdog & VRM rollback restore', async () => {
    // 22A-1: unmountOthers() without guard stops immediately if host.destroy() runs mid-await,
    // starting from an active/mounted live2d state that WOULD otherwise emit 'unmounted'.
    const winA1 = makeEventBusWindow();
    const docA1 = makeFakeDocument();
    const hostA1 = createAvatarRuntimeHost({ window: winA1, document: docA1 });
    const firstUnmountDeferred = createDeferred();
    let secondUnmountCalled = false;
    const eventsA1 = [];
    const l2dAdapterA1 = makeValidAdapter('live2d', {
        mount() { l2dAdapterA1.state.mounted = true; return { mounted: true }; },
        unmount() { return firstUnmountDeferred.promise; },
    });
    hostA1.registerAdapter(l2dAdapterA1);
    hostA1.registerAdapter(makeValidAdapter('vrm', {
        unmount() { secondUnmountCalled = true; },
    }));
    await hostA1.activate({ kind: 'live2d', forceUnmountOthers: false });
    assert.equal(hostA1.getActiveKind(), 'live2d', 'precondition: live2d must be active before deferred unmount');
    hostA1.subscribe((evt) => eventsA1.push(evt));
    const unmountPromise = hostA1.unmountOthers('pngtuber', 'switch');
    hostA1.destroy();
    firstUnmountDeferred.resolve();
    const unmountRes = await unmountPromise;
    assert.deepEqual(unmountRes, { stale: true }, 'unmountOthers must return { stale: true } when destroyed mid-await');
    assert.equal(secondUnmountCalled, false, 'unmountOthers must NOT invoke next adapter after destroy()');
    assert.equal(eventsA1.filter((e) => e.type === 'unmounted').length, 0, 'destroyed host must NOT emit unmounted even when unmounted adapter was active');

    // 22A-2: Adapter self-reporting { stale: true } while host guard is still valid rolls back latestRequestedKind WITHOUT unmounting direct winner.
    const winA2 = makeEventBusWindow();
    const docA2 = makeFakeDocument();
    const hostA2 = createAvatarRuntimeHost({ window: winA2, document: docA2 });
    let pngStaleCleanupCalls = 0;
    const pngSelfStaleDeferred = createDeferred();
    const l2dAdapter2 = makeValidAdapter('live2d', {
        mount() { l2dAdapter2.state.mounted = true; return { mounted: true }; },
    });
    const pngAdapter2 = makeValidAdapter('pngtuber', {
        mount() { return pngSelfStaleDeferred.promise.then(() => ({ stale: true })); },
        unmount(reason) {
            if (reason === 'stale-switch') pngStaleCleanupCalls += 1;
            pngAdapter2.state.unmountReasons.push(reason);
        },
    });
    hostA2.registerAdapter(l2dAdapter2);
    hostA2.registerAdapter(pngAdapter2);
    await hostA2.activate({ kind: 'live2d' });
    assert.equal(hostA2.getActiveKind(), 'live2d');
    const selfStalePromise = hostA2.activate({ kind: 'pngtuber', forceUnmountOthers: false });
    assert.equal(hostA2.getLatestRequestedKind(), 'pngtuber');
    pngSelfStaleDeferred.resolve();
    const selfStaleRes = await selfStalePromise;
    assert.equal(selfStaleRes.ok, false);
    assert.equal(selfStaleRes.stale, true);
    assert.equal(hostA2.getLatestRequestedKind(), null, 'adapter-reported stale after live2d unmounted must roll back latestRequestedKind to null (not stuck on pngtuber)');
    assert.equal(pngStaleCleanupCalls, 0, 'adapter-reported stale must NOT unmount concurrent direct winner via stale-switch');

    // Also verify rollback restores an already-mounted fallback kind (e.g. live2d remained mounted when pngtuber self-reported stale).
    const pngSelfStaleDeferred2 = createDeferred();
    pngAdapter2.mount = () => pngSelfStaleDeferred2.promise.then(() => ({ stale: true }));
    l2dAdapter2.state.mounted = true;
    const selfStalePromise2 = hostA2.activate({ kind: 'pngtuber', forceUnmountOthers: false });
    // Simulate concurrent live2d remount while pngtuber mount was in flight (without touching host switchToken).
    l2dAdapter2.state.mounted = true;
    pngSelfStaleDeferred2.resolve();
    const selfStaleRes2 = await selfStalePromise2;
    assert.equal(selfStaleRes2.stale, true);
    assert.equal(hostA2.getLatestRequestedKind(), 'live2d', 'adapter-reported stale must restore mounted non-target kind when present');
    assert.equal(pngStaleCleanupCalls, 0);

    // 22A-3: deactivate() detects adapter replacement during async unmount.
    const winA3 = makeEventBusWindow();
    const docA3 = makeFakeDocument();
    const hostA3 = createAvatarRuntimeHost({ window: winA3, document: docA3 });
    const vrmUnmountDeferred = createDeferred();
    let capturedIsStale = null;
    const oldVrmAdapter = makeValidAdapter('vrm', {
        mount() { oldVrmAdapter.state.mounted = true; return { mounted: true }; },
        unmount(_reason, ctx) {
            capturedIsStale = ctx.isStale;
            return vrmUnmountDeferred.promise;
        },
    });
    const newVrmAdapter = makeValidAdapter('vrm', {
        mount() { newVrmAdapter.state.mounted = true; return { mounted: true }; },
    });
    const eventsA3 = [];
    hostA3.subscribe((evt) => eventsA3.push(evt));
    hostA3.registerAdapter(oldVrmAdapter);
    await hostA3.activate({ kind: 'vrm', forceUnmountOthers: false });
    const deactPromise = hostA3.deactivate('vrm', 'dispose');
    assert.equal(capturedIsStale(), false);
    hostA3.registerAdapter(newVrmAdapter);
    assert.equal(capturedIsStale(), true, 'deactivate ctx.isStale() must turn true when adapter is replaced');
    vrmUnmountDeferred.resolve();
    const deactOk = await deactPromise;
    assert.equal(deactOk, false, 'deactivate must return false after adapter replacement');
    assert.equal(eventsA3.filter((e) => e.type === 'unmounted').length, 0, 'replaced adapter must NOT emit unmounted');

    // 22B: Real live2d-init.js unmount('dispose') still calls pauseRendering + _stopIdleFpsGovernor even when activeMeta.prepareOnly === true.
    const l2dDisposeHarness = createProductionVmHarness({
        scripts: [
            'static/avatar/avatar-runtime-host.js',
            'static/live2d/live2d-core.js',
            'static/live2d/live2d-init.js',
        ],
    });
    try {
        const { win, doc } = l2dDisposeHarness;
        const host = win.AvatarRuntimeHost;
        let pauseCalls = 0;
        let stopGovCalls = 0;
        const removeDeferred = createDeferred();
        win.live2dManager = {
            _activeLoadToken: 1,
            _isLoadingModel: false,
            pixi_app: { ticker: { started: true, stop() { this.started = false; }, start() { this.started = true; } } },
            currentModel: { name: 'prep-model', destroyed: false },
            getCurrentModel() { return this.currentModel; },
            cleanupUI() {},
            pauseRendering() { pauseCalls += 1; this.pixi_app.ticker.stop(); },
            _stopIdleFpsGovernor() { stopGovCalls += 1; },
            removeModel() {
                return removeDeferred.promise.then(() => {
                    this.currentModel = null;
                });
            },
        };
        doc.getElementById('live2d-container').style.display = 'block';
        await host.activate({ kind: 'live2d', prepareOnly: true, forceUnmountOthers: false });
        assert.equal(host.getActiveKind(), 'live2d');
        const disposePromise = host.deactivate('live2d', 'dispose');
        removeDeferred.resolve();
        await disposePromise;
        assert.equal(pauseCalls, 1, 'prepareOnly Live2D dispose must still call pauseRendering() after async removeModel');
        assert.equal(stopGovCalls, 1, 'prepareOnly Live2D dispose must still call _stopIdleFpsGovernor() after async removeModel');

        // Contrast: if a newer host.markActive('live2d') arrives during removeModel, finalizeTicker must skip pausing!
        const removeDeferred2 = createDeferred();
        win.live2dManager.currentModel = { name: 'prep-model-2', destroyed: false };
        win.live2dManager.removeModel = () => removeDeferred2.promise.then(() => {
            win.live2dManager.currentModel = null;
        });
        const l2dAdapter = host.getAdapter('live2d');
        const directUnmount = l2dAdapter.unmount('dispose');
        host.markActive('live2d', { prepareOnly: true });
        removeDeferred2.resolve();
        await directUnmount;
        assert.equal(pauseCalls, 1, 'superseded Live2D dispose must NOT pause newly re-activated Live2D');
        assert.equal(stopGovCalls, 1, 'superseded Live2D dispose must NOT stop newly re-activated Live2D governor');
    } finally {
        l2dDisposeHarness.cleanup();
    }

    // 22C: Real live2d-model.js _loadDisplayInfo + live2d-emotion.js syncEmotionMappingWithServer ignore stale responses/errors.
    const dispADeferred = createDeferred();
    const dispFailDeferred = createDeferred();
    const emoADeferred = createDeferred();
    const metaHarness = createProductionVmHarness({
        scripts: [
            'static/live2d/live2d-core.js',
            'static/live2d/live2d-model.js',
            'static/live2d/live2d-emotion.js',
        ],
        sandboxExtra: {
            fetch: (url) => {
                if (String(url).includes('a.cdi3.json')) return dispADeferred.promise;
                if (String(url).includes('fail.cdi3.json')) return dispFailDeferred.promise;
                if (String(url).includes('modelA')) return emoADeferred.promise;
                return Promise.resolve({ ok: false, status: 404, json: async () => ({}) });
            },
        },
    });
    try {
        const mgr = new metaHarness.win.Live2DManager();
        mgr.modelRootPath = '/static/live2d';
        mgr._activeLoadToken = 1;
        const pDispA = mgr._loadDisplayInfo({ FileReferences: { DisplayInfo: 'a.cdi3.json' } }, 1);
        const pDispFail = mgr._loadDisplayInfo({ FileReferences: { DisplayInfo: 'fail.cdi3.json' } }, 1);
        mgr._activeLoadToken = 2;
        const infoB = { Version: 3, Parameters: [{ Id: 'ModelB' }] };
        mgr._displayInfo = infoB;
        dispADeferred.resolve({ ok: true, json: async () => ({ Version: 3, Parameters: [{ Id: 'ModelA' }] }) });
        dispFailDeferred.reject(new Error('network-fail-A'));
        await pDispA;
        await pDispFail;
        assert.deepEqual(mgr._displayInfo, infoB, 'stale _loadDisplayInfo resolve/reject must NOT overwrite or clear newer _displayInfo');

        const modelA = { id: 'A' };
        const modelB = { id: 'B' };
        mgr._activeLoadToken = 10;
        mgr.currentModel = modelA;
        mgr.modelName = 'modelA';
        mgr._lastLoadedModelPath = '/static/live2d/modelA/modelA.model3.json';
        mgr.emotionMapping = { motions: {}, expressions: { '常驻': ['initA.exp3.json'] } };
        const pEmoA = mgr.syncEmotionMappingWithServer({ replacePersistentOnly: true, loadToken: 10, targetModel: modelA });
        mgr._activeLoadToken = 11;
        mgr.currentModel = modelB;
        mgr.modelName = 'modelB';
        mgr._lastLoadedModelPath = '/static/live2d/modelB/modelB.model3.json';
        mgr.emotionMapping = { motions: {}, expressions: { '常驻': ['keepB.exp3.json'] } };
        emoADeferred.resolve({
            ok: true,
            json: async () => ({ success: true, config: { motions: {}, expressions: { '常驻': ['staleA.exp3.json'] } } }),
        });
        await pEmoA;
        assert.deepEqual(
            mgr.emotionMapping.expressions['常驻'],
            ['keepB.exp3.json'],
            'stale syncEmotionMappingWithServer (during fetch) must NOT overwrite newer model persistent expressions'
        );

        // Also test superseding between await fetch() and await resp.json().
        const emoJsonDeferred = createDeferred();
        mgr._activeLoadToken = 20;
        mgr.currentModel = modelA;
        mgr.modelName = 'modelA';
        mgr.emotionMapping = { motions: {}, expressions: { '常驻': ['initA2.exp3.json'] } };
        metaHarness.sandbox.fetch = async () => ({ ok: true, json: () => emoJsonDeferred.promise });
        const pEmoJson = mgr.syncEmotionMappingWithServer({ replacePersistentOnly: true, loadToken: 20, targetModel: modelA });
        await new Promise((r) => setImmediate(r));
        mgr._activeLoadToken = 21;
        mgr.currentModel = modelB;
        mgr.modelName = 'modelB';
        mgr.emotionMapping = { motions: {}, expressions: { '常驻': ['keepB2.exp3.json'] } };
        emoJsonDeferred.resolve({ success: true, config: { motions: {}, expressions: { '常驻': ['staleA2.exp3.json'] } } });
        await pEmoJson;
        assert.deepEqual(
            mgr.emotionMapping.expressions['常驻'],
            ['keepB2.exp3.json'],
            'stale syncEmotionMappingWithServer (during resp.json) must NOT overwrite newer model persistent expressions'
        );
    } finally {
        metaHarness.cleanup();
    }

    // 22D-1: VRM and MMD adapters return { stale: true } (not mounted: true) when direct loadModel(C) supersedes host activate(B).
    const directRaceHarness = createProductionVmHarness({
        scripts: [
            'static/avatar/avatar-runtime-host.js',
            'static/vrm/vrm-init.js',
            'static/mmd/mmd-init.js',
        ],
        winExtra: {
            vrmModuleLoaded: true,
            VRMCore: function FakeVRMCore() {},
        },
    });
    try {
        const { win } = directRaceHarness;
        const host = win.AvatarRuntimeHost;
        const vrmBDeferred = createDeferred();
        const vrmModelA = { url: '/user_vrm/A.vrm', vrm: { scene: {} } };
        let vrmRetireCalls = 0;
        win.vrmManager = {
            _isDisposed: false,
            _isInitialized: true,
            _activeLoadToken: 1,
            scene: {},
            camera: {},
            renderer: {},
            currentModel: vrmModelA,
            loadModel() {
                const tok = ++this._activeLoadToken;
                return vrmBDeferred.promise.then(() => (this._activeLoadToken === tok ? { vrm: {} } : null));
            },
            retireAfterNonVrmCommit() { vrmRetireCalls += 1; },
            pauseRendering() {},
            resumeRendering() {},
            cleanupUI() {},
        };
        const vrmActB = host.activate({ kind: 'vrm', modelPath: '/user_vrm/B.vrm', forceUnmountOthers: false });
        await new Promise((r) => setImmediate(r));
        // Direct loadModel(C) bumps _activeLoadToken while host guard stays valid.
        win.vrmManager._activeLoadToken += 1;
        vrmBDeferred.resolve();
        const vrmResB = await vrmActB;
        assert.equal(vrmResB.ok, false, 'superseded VRM loadModel(B) must NOT report ok: true');
        assert.equal(vrmResB.stale, true, 'superseded VRM loadModel(B) must report stale: true');
        assert.equal(vrmRetireCalls, 0, 'superseded VRM loadModel(B) must NOT unmount direct load C');

        const mmdBDeferred = createDeferred();
        const mmdModelA = { url: '/user_mmd/A.pmx', mesh: {} };
        win.mmdManager = {
            _isDisposed: false,
            _shouldRender: true,
            _activeLoadToken: 1,
            currentModel: mmdModelA,
            loadModel() {
                const tok = ++this._activeLoadToken;
                return mmdBDeferred.promise.then(() => (this._activeLoadToken === tok ? { mesh: {} } : null));
            },
            pauseRendering() {},
            resumeRendering() {},
            cleanupUI() {},
        };
        const mmdActB = host.activate({ kind: 'mmd', modelPath: '/user_mmd/B.pmx', forceUnmountOthers: false });
        await new Promise((r) => setImmediate(r));
        win.mmdManager._activeLoadToken += 1;
        mmdBDeferred.resolve();
        const mmdResB = await mmdActB;
        assert.equal(mmdResB.ok, false, 'superseded MMD loadModel(B) must NOT report ok: true');
        assert.equal(mmdResB.stale, true, 'superseded MMD loadModel(B) must report stale: true');
    } finally {
        directRaceHarness.cleanup();
    }

    // 22D-2: Real VRMManager.dispose() detaches document listeners, drag handlers, button cleanups & RAF/timers even when stillOwnsSharedSurface === false.
    const vrmDisposeHarness = createProductionVmHarness({
        scripts: ['static/vrm/vrm-manager.js'],
    });
    try {
        const { win, doc } = vrmDisposeHarness;
        const removedDocEvents = [];
        const removedWinEvents = [];
        const origDocRemove = doc.removeEventListener.bind(doc);
        doc.removeEventListener = (type, fn, opts) => {
            removedDocEvents.push({ type, fn, opts });
            return origDocRemove(type, fn, opts);
        };
        const origWinRemove = win.removeEventListener.bind(win);
        win.removeEventListener = (type, fn, opts) => {
            removedWinEvents.push({ type, fn, opts });
            return origWinRemove(type, fn, opts);
        };
        const cancelledRafs = [];
        const clearedTimeouts = [];
        vrmDisposeHarness.sandbox.cancelAnimationFrame = (id) => cancelledRafs.push(id);
        vrmDisposeHarness.sandbox.clearTimeout = (id) => clearedTimeouts.push(id);

        const mgr1 = new win.VRMManager();
        const mgr2 = new win.VRMManager();
        win.vrmManager = mgr2; // mgr2 now owns shared surface!
        const newButtonsEl = makeFakeElement('vrm-floating-buttons');
        doc._elements.set('vrm-floating-buttons', newButtonsEl);

        const outsideClickFn = () => {};
        const resizeFn = () => {};
        const dragMoveFn = () => {};
        const dragUpFn = () => {};
        const dragTouchMoveFn = () => {};
        const dragTouchEndFn = () => {};
        const dragTouchCancelFn = () => {};
        const dragVisFn = () => {};
        const dragBlurFn = () => {};
        const dragCropFn = () => {};
        let dragCleanupCalled = 0;
        let btnCleanupCalled = 0;
        let cleanupUiCalled = 0;

        mgr1.cleanupUI = () => { cleanupUiCalled += 1; };
        mgr1._uiWindowHandlers = [
            { event: 'click', handler: outsideClickFn, target: doc },
            { event: 'resize', handler: resizeFn, target: win },
        ];
        mgr1._returnButtonDragHandlers = {
            mouseMove: dragMoveFn,
            mouseUp: dragUpFn,
            touchMove: dragTouchMoveFn,
            touchEnd: dragTouchEndFn,
            touchCancel: dragTouchCancelFn,
            visibilityChange: dragVisFn,
            windowBlur: dragBlurFn,
            cropStateApplied: dragCropFn,
            cleanup() { dragCleanupCalled += 1; },
        };
        mgr1._floatingButtons = {
            'screen-share-quick': { cleanup() { btnCleanupCalled += 1; } },
        };
        mgr1._uiUpdateLoopId = 4242;
        mgr1._uiLoopIdleTimeout = 5151;
        mgr1._physicsRestoreTimer = 6161;

        await mgr1.dispose();
        assert.equal(cleanupUiCalled, 0, 'superseded dispose must NOT invoke shared-DOM cleanupUI()');
        assert.equal(doc.getElementById('vrm-floating-buttons'), newButtonsEl, 'superseded dispose must preserve mgr2 shared floating buttons');
        assert.equal(newButtonsEl.removed, false, 'superseded dispose must NOT call remove() on mgr2 shared floating buttons');
        assert.ok(removedDocEvents.some((e) => e.type === 'click' && e.fn === outsideClickFn), 'superseded dispose must detach document click listener');
        assert.ok(removedWinEvents.some((e) => e.type === 'resize' && e.fn === resizeFn), 'superseded dispose must detach window resize listener');
        assert.equal(dragCleanupCalled, 1, 'superseded dispose must run _returnButtonDragHandlers.cleanup()');
        for (const [ev, fn] of [
            ['mousemove', dragMoveFn],
            ['mouseup', dragUpFn],
            ['touchmove', dragTouchMoveFn],
            ['touchend', dragTouchEndFn],
            ['touchcancel', dragTouchCancelFn],
            ['visibilitychange', dragVisFn],
        ]) {
            assert.ok(removedDocEvents.some((e) => e.type === ev && e.fn === fn), `superseded dispose must remove document ${ev} drag listener`);
        }
        assert.ok(removedWinEvents.some((e) => e.type === 'blur' && e.fn === dragBlurFn));
        assert.ok(removedWinEvents.some((e) => e.type === 'neko:niri-pet-physical-crop-state-applied' && e.fn === dragCropFn));
        assert.equal(btnCleanupCalled, 1, 'superseded dispose must call instance buttonData.cleanup()');
        assert.ok(cancelledRafs.includes(4242), 'superseded dispose must cancel _uiUpdateLoopId');
        assert.ok(clearedTimeouts.includes(5151), 'superseded dispose must clear _uiLoopIdleTimeout');
        assert.ok(clearedTimeouts.includes(6161), 'superseded dispose must clear _physicsRestoreTimer');
        assert.equal(mgr1._returnButtonDragHandlers, null);
        assert.equal(mgr1._uiWindowHandlers.length, 0);
    } finally {
        vrmDisposeHarness.cleanup();
    }

    // 22E-1: Watchdog-timed-out PNGTuber load cannot retire or hide successor VRM.
    const wdHarness = createProductionVmHarness({
        scripts: [
            'static/avatar/avatar-runtime-host.js',
            'static/vrm/vrm-init.js',
            'static/pngtuber-core.js',
        ],
        winExtra: {
            appState: { isSwitchingCatgirl: true, _currentSwitchAttemptId: 7 },
        },
    });
    try {
        const { win, doc } = wdHarness;
        const pngLoadDeferred = createDeferred();
        const pngMgr = new win.PNGTuberManager();
        win.pngtuberManager = pngMgr;
        let pngShowCalls = 0;
        pngMgr.load = async () => pngLoadDeferred.promise;
        pngMgr.show = () => { pngShowCalls += 1; };

        let successorRetireCalls = 0;
        const successorVrmModel = { url: '/user_vrm/successor.vrm', vrm: { scene: {} } };
        const hungPngPromise = win.loadPNGTuberAvatar({ idle_image: '/hung.png' });
        await new Promise((r) => setImmediate(r));

        // Watchdog expires -> clears switch flags -> user switches to successor VRM!
        win.appState.isSwitchingCatgirl = false;
        win.appState._currentSwitchAttemptId = null;
        doc.getElementById('vrm-container').style.display = 'block';
        doc.getElementById('vrm-container').classList.remove('hidden');
        win.vrmManager = {
            _isDisposed: false,
            _activeLoadToken: 2,
            currentModel: successorVrmModel,
            retireAfterNonVrmCommit() {
                successorRetireCalls += 1;
                this.currentModel = null;
            },
            pauseRendering() {},
            cleanupUI() {},
        };

        // Hung PNGTuber image finally resolves -> must abort silently without touching successor VRM!
        pngLoadDeferred.resolve(true);
        await hungPngPromise;
        assert.equal(successorRetireCalls, 0, 'watchdog-timed-out PNGTuber load must NEVER retire successor VRM');
        assert.equal(win.vrmManager.currentModel, successorVrmModel, 'successor VRM model must stay intact');
        assert.equal(doc.getElementById('vrm-container').style.display, 'block', 'successor VRM container must stay visible');
        assert.equal(pngShowCalls, 0, 'watchdog-timed-out PNGTuber load must NOT call show()');
    } finally {
        wdHarness.cleanup();
    }

    // 22E-2: Real app-character.js _restoreDeferredVrmUi restores #vrm-container, rendering & floating buttons on rollback while respecting goodbye/return state.
    const appCharSrc = flatDomainScript('static/app/app-character.js', { preserveSource: true });
    const helperAnchor = 'const _restoreDeferredVrmUi = (options';
    const helperStart = appCharSrc.indexOf(helperAnchor);
    assert.notEqual(helperStart, -1, 'app-character.js must define _restoreDeferredVrmUi');
    const helperSlice = appCharSrc.slice(helperStart);
    const bodyStart = helperSlice.indexOf('=> {') + 3;
    let hDepth = 0;
    let helperEnd = -1;
    for (let i = bodyStart; i < helperSlice.length; i += 1) {
        if (helperSlice[i] === '{') hDepth += 1;
        else if (helperSlice[i] === '}') {
            hDepth -= 1;
            if (hDepth === 0) {
                helperEnd = i + 1;
                break;
            }
        }
    }
    assert.ok(helperEnd > 0, 'failed to extract _restoreDeferredVrmUi from static/app/app-character.js');
    const helperFnSrc = `(${helperSlice.slice('const _restoreDeferredVrmUi = '.length, helperEnd)})`;

    const cfgRendererIdx = appCharSrc.indexOf('function configuredRenderer(');
    assert.ok(cfgRendererIdx >= 0, 'failed to find configuredRenderer in static/app/app-character.js');
    const cfgRendererSlice = appCharSrc.slice(cfgRendererIdx);
    let cDepth = 0;
    let cEnd = -1;
    for (let i = cfgRendererSlice.indexOf('{'); i < cfgRendererSlice.length; i += 1) {
        if (cfgRendererSlice[i] === '{') cDepth += 1;
        else if (cfgRendererSlice[i] === '}') {
            cDepth -= 1;
            if (cDepth === 0) {
                cEnd = i + 1;
                break;
            }
        }
    }
    assert.ok(cEnd > 0, 'failed to extract configuredRenderer from static/app/app-character.js');
    const cfgRendererSrc = cfgRendererSlice.slice(0, cEnd);

    const docRb = makeFakeDocument();
    const vrmContainer = docRb.getElementById('vrm-container');
    vrmContainer.style.display = 'none';
    vrmContainer.classList.add('hidden');
    let rbResumeCalls = 0;
    let rbSetupButtonsCalls = 0;
    const domEl = { style: { display: 'none' } };
    const winRb = {
        lanlan_config: { model_type: 'vrm', live3d_sub_type: '' },
        vrmManager: {
            _isDisposed: false,
            _goodbyeClicked: false,
            _isInReturnState: false,
            _animationFrameId: null,
            renderer: { domElement: domEl },
            currentModel: { vrm: { scene: {} } },
            resumeRendering() { rbResumeCalls += 1; },
            setupFloatingButtons() {
                rbSetupButtonsCalls += 1;
                docRb._elements.set('vrm-floating-buttons', makeFakeElement('vrm-floating-buttons'));
            },
        },
        nekoYuiGuideSuppressFloatingToolbar: false,
    };
    const ctxRb = { window: winRb, document: docRb, console: { warn() {} } };
    vm.createContext(ctxRb);
    vm.runInContext(cfgRendererSrc, ctxRb, { filename: 'static/app/app-character.js' });
    const restoreVrmUi = vm.runInContext(helperFnSrc, ctxRb, { filename: 'static/app/app-character.js' });

    // Catch rollback path (skipResume: true -> container + canvas + buttons restored without duplicate resume).
    restoreVrmUi({ skipResume: true });
    assert.equal(vrmContainer.style.display, 'block', 'VRM rollback must restore #vrm-container display');
    assert.equal(vrmContainer.classList.contains('hidden'), false, 'VRM rollback must clear hidden class');
    assert.equal(domEl.style.display, 'block', 'VRM rollback must restore hidden renderer domElement');
    assert.equal(rbSetupButtonsCalls, 1, 'VRM rollback must rebuild floating buttons when missing');
    assert.equal(rbResumeCalls, 0, 'skipResume: true must not duplicate resumeRendering()');

    // Watchdog rollback path (default -> also calls resumeRendering(), does NOT duplicate floating buttons if present).
    restoreVrmUi();
    assert.equal(rbResumeCalls, 1, 'watchdog VRM rollback must call resumeRendering()');
    assert.equal(rbSetupButtonsCalls, 1, 'must NOT duplicate floating buttons when already present');

    // Goodbye / return state respected: hidden container & buttons NOT forced back.
    vrmContainer.style.display = 'none';
    vrmContainer.classList.add('hidden');
    docRb._elements.delete('vrm-floating-buttons');
    winRb.vrmManager._goodbyeClicked = true;
    restoreVrmUi();
    assert.equal(vrmContainer.style.display, 'none', 'VRM rollback must respect _goodbyeClicked');
    assert.equal(rbSetupButtonsCalls, 1, 'VRM rollback must NOT rebuild buttons while _goodbyeClicked');
    assert.equal(rbResumeCalls, 1);

    winRb.vrmManager._goodbyeClicked = false;
    winRb.vrmManager._isInReturnState = true;
    restoreVrmUi();
    assert.equal(vrmContainer.style.display, 'none', 'VRM rollback must respect _isInReturnState');
    assert.equal(rbSetupButtonsCalls, 1, 'VRM rollback must NOT rebuild buttons while _isInReturnState');
    assert.equal(rbResumeCalls, 1);

    // 22F-1 (adv-desktop P1-1): Adapter-reported stale preserves direct load (both in-flight and mounted) across overlapping T1->T2->direct C and cold-start T1->direct C, while later cross-kind switch T3 still cleans up stale T1.
    const r4VrmHarness = createProductionVmHarness({
        scripts: [
            'static/avatar/avatar-runtime-host.js',
            'static/vrm/vrm-init.js',
        ],
        winExtra: {
            vrmModuleLoaded: true,
            VRMCore: function FakeVRMCore() {},
        },
    });
    try {
        const { win, doc } = r4VrmHarness;
        const host = win.AvatarRuntimeHost;
        const vrmEl = doc.getElementById('vrm-container');
        vrmEl.style.display = 'block';
        let retireCalls = 0;
        const pendingByUrl = new Map();
        win.vrmManager = {
            _isDisposed: false,
            _isInitialized: true,
            _activeLoadToken: 0,
            scene: {},
            camera: {},
            renderer: {},
            currentModel: null,
            loadModel(url) {
                const tok = ++this._activeLoadToken;
                const d = createDeferred();
                pendingByUrl.set(url, { deferred: d, tok });
                return d.promise.then(() => {
                    if (this._activeLoadToken !== tok) return null;
                    this.currentModel = { url, vrm: { scene: {} } };
                    return this.currentModel;
                });
            },
            retireAfterNonVrmCommit() {
                retireCalls += 1;
                this._activeLoadToken += 1;
                this.currentModel = null;
            },
            pauseRendering() {},
            resumeRendering() {},
            cleanupUI() {},
        };

        // Case 1A (direct C in-flight): T1 -> T2 -> direct C (pending) -> T2 settles first -> T1 settles second -> C must survive and mount!
        const p1 = host.activate({ kind: 'vrm', modelPath: '/user_vrm/A.vrm', forceUnmountOthers: false });
        await new Promise((r) => setImmediate(r));
        const p2 = host.activate({ kind: 'vrm', modelPath: '/user_vrm/B.vrm', forceUnmountOthers: false });
        await new Promise((r) => setImmediate(r));
        const pDirectC = win.vrmManager.loadModel('/user_vrm/C.vrm');
        const directCTok = pendingByUrl.get('/user_vrm/C.vrm').tok;

        pendingByUrl.get('/user_vrm/B.vrm').deferred.resolve();
        const r2 = await p2;
        assert.equal(r2.stale, true);
        assert.equal(retireCalls, 0);

        pendingByUrl.get('/user_vrm/A.vrm').deferred.resolve();
        const r1 = await p1;
        assert.equal(r1.stale, true);
        assert.equal(retireCalls, 0, 'earlier stale T1 must NOT retire in-flight direct load C after T2 reported adapter stale');
        assert.equal(win.vrmManager._activeLoadToken, directCTok, 'direct load C token must remain current');
        assert.notEqual(vrmEl.style.display, 'none', 'vrm container must remain visible for in-flight direct load C');

        pendingByUrl.get('/user_vrm/C.vrm').deferred.resolve();
        const cModel = await pDirectC;
        assert.ok(cModel && cModel.url === '/user_vrm/C.vrm', 'in-flight direct load C must resolve and mount cleanly');
        assert.equal(win.vrmManager.currentModel.url, '/user_vrm/C.vrm');

        // Case 1A (direct C already mounted): T1 -> T2 -> direct C completes -> T2 settles first -> T1 settles second -> latestRequestedKind stays 'vrm' & C survives!
        const p1m = host.activate({ kind: 'vrm', modelPath: '/user_vrm/A2.vrm', forceUnmountOthers: false });
        await new Promise((r) => setImmediate(r));
        const p2m = host.activate({ kind: 'vrm', modelPath: '/user_vrm/B2.vrm', forceUnmountOthers: false });
        await new Promise((r) => setImmediate(r));
        const pDirectC2 = win.vrmManager.loadModel('/user_vrm/C2.vrm');
        pendingByUrl.get('/user_vrm/C2.vrm').deferred.resolve();
        await pDirectC2;
        assert.equal(win.vrmManager.currentModel.url, '/user_vrm/C2.vrm');

        pendingByUrl.get('/user_vrm/B2.vrm').deferred.resolve();
        const r2m = await p2m;
        assert.equal(r2m.stale, true);
        assert.equal(host.getLatestRequestedKind(), 'vrm', 'T2 adapter-reported stale must preserve latestRequestedKind when direct load C2 is already mounted');

        pendingByUrl.get('/user_vrm/A2.vrm').deferred.resolve();
        const r1m = await p1m;
        assert.equal(r1m.stale, true);
        assert.equal(retireCalls, 0, 'earlier stale T1 must NOT retire already-mounted direct load C2');
        assert.equal(win.vrmManager.currentModel.url, '/user_vrm/C2.vrm');
        assert.notEqual(vrmEl.style.display, 'none');

        // Case 1B (cold-start single activate + direct C already mounted without host.markActive): latestRequestedKind stays 'vrm'.
        win.vrmManager.currentModel = null;
        const coldHost = createAvatarRuntimeHost({ window: makeEventBusWindow(), document: doc });
        const vrmAdapterRef = host.getAdapter('vrm');
        coldHost.registerAdapter(vrmAdapterRef);
        assert.equal(coldHost.getActiveKind(), null);
        const pCold = coldHost.activate({ kind: 'vrm', modelPath: '/user_vrm/A3.vrm', forceUnmountOthers: false });
        await new Promise((r) => setImmediate(r));
        const pDirectC3 = win.vrmManager.loadModel('/user_vrm/C3.vrm');
        pendingByUrl.get('/user_vrm/C3.vrm').deferred.resolve();
        await pDirectC3;
        pendingByUrl.get('/user_vrm/A3.vrm').deferred.resolve();
        const rCold = await pCold;
        assert.equal(rCold.stale, true);
        assert.equal(coldHost.getActiveKind(), 'vrm');
        assert.equal(coldHost.getLatestRequestedKind(), 'vrm', 'cold-start adapter-reported stale must keep latestRequestedKind="vrm" when direct load is mounted');
        assert.equal(retireCalls, 0);

        // Case 1C (subsequent cross-kind switch T3 advances switchToken and invalidates adapterSupersededTokenByKind):
        // earlier stale T1 settling after T3 MUST still trigger stale cleanup.
        const win1C = makeEventBusWindow();
        const doc1C = makeFakeDocument();
        const host1C = createAvatarRuntimeHost({ window: win1C, document: doc1C });
        const t1Def = createDeferred();
        const t2Def = createDeferred();
        let vrmStaleCleanups = 0;
        let mountCount1C = 0;
        const vrmAd1C = makeValidAdapter('vrm', {
            mount() {
                mountCount1C += 1;
                if (mountCount1C === 1) return t1Def.promise.then(() => ({ mounted: true }));
                return t2Def.promise.then(() => ({ stale: true }));
            },
            unmount(reason) {
                if (reason === 'stale-switch') vrmStaleCleanups += 1;
            },
        });
        const l2dAd1C = makeValidAdapter('live2d', {
            mount() { l2dAd1C.state.mounted = true; return { mounted: true }; },
        });
        host1C.registerAdapter(vrmAd1C);
        host1C.registerAdapter(l2dAd1C);
        const p1C = host1C.activate({ kind: 'vrm', forceUnmountOthers: false });
        const p2C = host1C.activate({ kind: 'vrm', forceUnmountOthers: false });
        t2Def.resolve();
        await p2C;
        await host1C.activate({ kind: 'live2d', forceUnmountOthers: false });
        t1Def.resolve();
        await p1C;
        assert.equal(vrmStaleCleanups, 1, 'cross-kind switch T3 must invalidate adapterSupersededTokenByKind so stale T1 still cleans up');
    } finally {
        r4VrmHarness.cleanup();
    }

    // 22F-2 (verifier #810 & adv-desktop P1-2): unmountOthers() must NOT emit 'unmounted' if adapter was replaced mid-await (both activate and direct unmountOthers paths).
    {
        const winU1 = makeEventBusWindow();
        const docU1 = makeFakeDocument();
        const hostU1 = createAvatarRuntimeHost({ window: winU1, document: docU1 });
        const eventsU1 = [];
        hostU1.subscribe((evt) => eventsU1.push(evt));
        const unmountDef1 = createDeferred();
        const oldL2d1 = makeValidAdapter('live2d', {
            mount() { oldL2d1.state.mounted = true; return { mounted: true }; },
            unmount() { return unmountDef1.promise; },
        });
        const newL2d1 = makeValidAdapter('live2d', {
            mount() { newL2d1.state.mounted = true; return { mounted: true }; },
        });
        const vrm1 = makeValidAdapter('vrm', {
            mount() { vrm1.state.mounted = true; return { mounted: true }; },
        });
        hostU1.registerAdapter(oldL2d1);
        hostU1.registerAdapter(vrm1);
        await hostU1.activate({ kind: 'live2d', forceUnmountOthers: false });
        const actVrmPromise = hostU1.activate({ kind: 'vrm', modelPath: 'a.vrm' });
        hostU1.registerAdapter(newL2d1);
        unmountDef1.resolve();
        const actVrmRes = await actVrmPromise;
        assert.equal(actVrmRes.ok, true);
        assert.equal(
            eventsU1.filter((e) => e.type === 'unmounted' && e.kind === 'live2d').length,
            0,
            'activate path: replaced live2d adapter finishing async unmount must NOT emit bogus unmounted event'
        );

        // Path 2: direct unmountOthers('pngtuber', 'switch') + registerAdapter(newL2d2) + markActive('live2d').
        const winU2 = makeEventBusWindow();
        const docU2 = makeFakeDocument();
        const hostU2 = createAvatarRuntimeHost({ window: winU2, document: docU2 });
        const eventsU2 = [];
        hostU2.subscribe((evt) => eventsU2.push(evt));
        const unmountDef2 = createDeferred();
        const oldL2d2 = makeValidAdapter('live2d', {
            mount() { oldL2d2.state.mounted = true; return { mounted: true }; },
            unmount() { return unmountDef2.promise; },
        });
        const newL2d2 = makeValidAdapter('live2d', {
            mount() { newL2d2.state.mounted = true; return { mounted: true }; },
        });
        oldL2d2.state.mounted = true;
        newL2d2.state.mounted = true;
        hostU2.registerAdapter(oldL2d2);
        const directUmPromise = hostU2.unmountOthers('pngtuber', 'switch');
        hostU2.registerAdapter(newL2d2);
        hostU2.markActive('live2d');
        unmountDef2.resolve();
        await directUmPromise;
        assert.equal(hostU2.getActiveKind(), 'live2d', 'direct unmountOthers path: replaced & re-activated live2d must remain active');
        assert.equal(
            eventsU2.filter((e) => e.type === 'unmounted' && e.kind === 'live2d').length,
            0,
            'direct unmountOthers path: replaced live2d adapter finishing async unmount must NOT emit bogus unmounted event'
        );
    }

    // 22G-1 (CodeRabbit R3 Architecture Finding): prepareOnly pre-switch defaults unmountReason to
    // 'switch-pending-commit' (preserving existing VRM currentModel without retiring), whereas full
    // non-prepareOnly activate() still defaults to 'switch' and retires VRM.
    const prepPreserveHarness = createProductionVmHarness({
        scripts: [
            'static/avatar/avatar-runtime-host.js',
            'static/vrm/vrm-init.js',
            'static/mmd/mmd-init.js',
        ],
    });
    try {
        const { win, doc } = prepPreserveHarness;
        const host = win.AvatarRuntimeHost;
        const existingVrmModel = { url: '/user_vrm/live.vrm', vrm: { scene: {} } };
        let vrmRetireCalls = 0;
        let vrmPauseCalls = 0;
        doc.getElementById('vrm-container').style.display = 'block';
        doc.getElementById('vrm-container').classList.remove('hidden');
        win.vrmManager = {
            _isDisposed: false,
            _activeLoadToken: 1,
            currentModel: existingVrmModel,
            pauseRendering() { vrmPauseCalls += 1; },
            cleanupUI() {},
            retireAfterNonVrmCommit() {
                vrmRetireCalls += 1;
                this.currentModel = null;
            },
        };
        const l2dStub = makeValidAdapter('live2d', {
            mount(spec) {
                if (spec && spec.prepareOnly) return { prepared: true };
                l2dStub.state.mounted = true;
                return { mounted: true };
            },
        });
        host.registerAdapter(l2dStub);
        host.markActive('vrm');

        const prepMmd = await host.activate({
            kind: 'mmd',
            modelPath: '/user_mmd/a.pmx',
            prepareOnly: true,
            source: 'page-config',
        });
        assert.equal(prepMmd.ok, true);
        assert.equal(vrmRetireCalls, 0, 'prepareOnly pre-switch to MMD must NOT retire existing VRM model');
        assert.equal(win.vrmManager.currentModel, existingVrmModel, 'VRM currentModel must stay preserved after prepareOnly pre-switch');
        assert.ok(vrmPauseCalls >= 1, 'prepareOnly pre-switch must still pause VRM rendering');
        assert.equal(doc.getElementById('vrm-container').style.display, 'none', 'prepareOnly pre-switch must hide #vrm-container');

        const prepL2d = await host.activate({
            kind: 'live2d',
            modelPath: '/live2d/a.model3.json',
            prepareOnly: true,
            source: 'page-config',
        });
        assert.equal(prepL2d.ok, true);
        assert.equal(vrmRetireCalls, 0, 'prepareOnly pre-switch to Live2D must NOT retire existing VRM model');
        assert.equal(win.vrmManager.currentModel, existingVrmModel);

        // Control: non-prepareOnly full switch still defaults to 'switch' and retires VRM.
        const fullL2d = await host.activate({
            kind: 'live2d',
            modelPath: '/live2d/a.model3.json',
            source: 'full-switch',
        });
        assert.equal(fullL2d.ok, true);
        assert.equal(vrmRetireCalls, 1, 'non-prepareOnly full switch must still retire VRM via default unmountReason="switch"');
        assert.equal(win.vrmManager.currentModel, null);
    } finally {
        prepPreserveHarness.cleanup();
    }

    // 22G-2 (CodeRabbit R3 pc=4953236716): Normal VRM->PNGTuber hot-switch (isSwitchingCatgirl=false)
    // preserves VRM while pngtuberManager.load() is in flight, restores VRM UI/rendering/activeKind on
    // throw or load()===false, does NOT clobber concurrent direct VRM load token changes, and retires
    // VRM once upon PNGTuber commit.
    const pngHotHarness = createProductionVmHarness({
        scripts: [
            'static/avatar/avatar-runtime-host.js',
            'static/vrm/vrm-init.js',
            'static/pngtuber-core.js',
        ],
        winExtra: {
            appState: { isSwitchingCatgirl: false },
            nekoYuiGuideSuppressFloatingToolbar: false,
        },
    });
    try {
        const { win, doc } = pngHotHarness;
        const host = win.AvatarRuntimeHost;
        const origVrmModel = { url: '/user_vrm/hot.vrm', vrm: { scene: {} } };
        let retireCalls = 0;
        let pauseCalls = 0;
        let resumeCalls = 0;
        let setupButtonsCalls = 0;
        let pngShowCalls = 0;
        let pngHideCalls = 0;
        const domEl = { style: { display: 'none' } };
        const vrmContainer = doc.getElementById('vrm-container');
        const setVrmVisible = () => {
            vrmContainer.style.display = 'block';
            vrmContainer.classList.remove('hidden');
            domEl.style.display = 'none';
            doc._elements.delete('vrm-floating-buttons');
        };
        setVrmVisible();
        win.vrmManager = {
            _isDisposed: false,
            _activeLoadToken: 1,
            _goodbyeClicked: false,
            _isInReturnState: false,
            currentModel: origVrmModel,
            renderer: { domElement: domEl },
            pauseRendering() { pauseCalls += 1; },
            resumeRendering() { resumeCalls += 1; },
            cleanupUI() { doc._elements.delete('vrm-floating-buttons'); },
            setupFloatingButtons() {
                setupButtonsCalls += 1;
                doc._elements.set('vrm-floating-buttons', makeFakeElement('vrm-floating-buttons'));
            },
            retireAfterNonVrmCommit() {
                retireCalls += 1;
                this.currentModel = null;
            },
        };
        host.markActive('vrm');

        const pngMgr = new win.PNGTuberManager();
        win.pngtuberManager = pngMgr;
        const pngContainer = doc.getElementById('pngtuber-container');
        pngMgr.show = () => {
            pngShowCalls += 1;
            pngMgr._reviewedHidden = false;
            pngMgr.image = { src: '/ok.png' };
            pngContainer.style.display = 'block';
            pngContainer.classList.remove('hidden');
        };
        pngMgr.hide = () => {
            pngHideCalls += 1;
            pngContainer.style.display = 'none';
            pngContainer.classList.add('hidden');
        };

        // Case A: pngtuberManager.load() rejects -> VRM stays unretired during load AND is restored on catch.
        const failThrowDef = createDeferred();
        pngMgr.load = () => failThrowDef.promise;
        const pThrow = win.loadPNGTuberAvatar({ idle_image: '/broken.png' });
        await new Promise((r) => setImmediate(r));
        assert.equal(retireCalls, 0, 'VRM must NOT be retired while PNGTuber load is in flight');
        assert.equal(win.vrmManager.currentModel, origVrmModel);
        assert.equal(vrmContainer.style.display, 'none', 'VRM container should be hidden during in-flight PNGTuber load');
        failThrowDef.reject(new Error('png load boom'));
        await assert.rejects(pThrow, /png load boom/);
        assert.equal(retireCalls, 0, 'failed PNGTuber throw must NOT retire preserved VRM');
        assert.equal(win.vrmManager.currentModel, origVrmModel);
        assert.equal(vrmContainer.style.display, 'block', 'failed PNGTuber throw must restore #vrm-container display');
        assert.equal(vrmContainer.classList.contains('hidden'), false, 'failed PNGTuber throw must remove hidden class');
        assert.equal(domEl.style.display, 'block', 'failed PNGTuber throw must restore hidden VRM renderer domElement');
        assert.equal(resumeCalls, 1, 'failed PNGTuber throw must call vrmManager.resumeRendering()');
        assert.equal(setupButtonsCalls, 1, 'failed PNGTuber throw must restore VRM floating buttons');
        assert.equal(host.getActiveKind(), 'vrm', 'failed PNGTuber throw must restore host activeKind to vrm');

        // Case B: pngtuberManager.load() returns false -> VRM stays unretired and is restored cleanly.
        doc._elements.delete('vrm-floating-buttons');
        domEl.style.display = 'none';
        pngMgr.load = async () => false;
        await win.loadPNGTuberAvatar({ idle_image: '/empty.png' });
        assert.equal(retireCalls, 0, 'PNGTuber load()===false must NOT retire preserved VRM');
        assert.equal(win.vrmManager.currentModel, origVrmModel);
        assert.equal(vrmContainer.style.display, 'block');
        assert.equal(resumeCalls, 2);
        assert.equal(setupButtonsCalls, 2);
        assert.equal(host.getActiveKind(), 'vrm');

        // Case C: concurrent direct VRM load bumps _activeLoadToken while PNGTuber load is in flight ->
        // PNGTuber failure must NOT restore/clobber concurrent VRM state.
        const concurrentFailDef = createDeferred();
        pngMgr.load = () => concurrentFailDef.promise;
        const pConcurrentFail = win.loadPNGTuberAvatar({ idle_image: '/fail2.png' });
        await new Promise((r) => setImmediate(r));
        win.vrmManager._activeLoadToken += 1;
        concurrentFailDef.resolve(false);
        await pConcurrentFail;
        assert.equal(resumeCalls, 2, 'concurrent direct VRM token change must suppress stale PNGTuber rollback restore');
        assert.equal(vrmContainer.style.display, 'none', 'stale rollback must NOT overwrite container when direct VRM token changed');
        assert.equal(retireCalls, 0);

        // Case D: pngtuberManager.load() succeeds -> VRM stays preserved while pending, then retires ONCE on commit.
        setVrmVisible();
        host.markActive('vrm');
        const okDef = createDeferred();
        pngMgr.load = () => okDef.promise;
        const pOk = win.loadPNGTuberAvatar({ idle_image: '/ok.png' });
        await new Promise((r) => setImmediate(r));
        assert.equal(retireCalls, 0, 'VRM must remain unretired until PNGTuber load resolves');
        assert.equal(win.vrmManager.currentModel, origVrmModel);
        okDef.resolve(true);
        await pOk;
        assert.equal(retireCalls, 1, 'successful PNGTuber commit must retire preserved VRM exactly once');
        assert.equal(win.vrmManager.currentModel, null, 'preserved VRM currentModel must be cleared after commit');
        assert.equal(pngShowCalls, 1);
        assert.equal(pngHideCalls, 0);
        assert.equal(host.getActiveKind(), 'pngtuber');
    } finally {
        pngHotHarness.cleanup();
    }

    // 22H-1 (adv-desktop #843 P1-1 & verifier #847 P1-1): Dormant VRM after Live2D prepareOnly or
    // reloadModel VRM->Live2D must NOT be resurrected when PNGTuber load fails, whereas real
    // reloadModel VRM->PNGTuber (_modelReloadInFlight=true) AND consecutive L1->L2 PNGTuber hot-switches
    // still preserve and restore the originally active VRM (and cancelPNGTuberAvatarLoads clears relay).
    const p11Harness = createProductionVmHarness({
        scripts: [
            'static/avatar/avatar-runtime-host.js',
            'static/vrm/vrm-init.js',
            'static/pngtuber-core.js',
        ],
        winExtra: {
            appState: { isSwitchingCatgirl: false },
            nekoYuiGuideSuppressFloatingToolbar: false,
            _modelReloadInFlight: false,
            lanlan_config: { model_type: 'vrm', live3d_sub_type: '' },
        },
    });
    try {
        const { win, doc } = p11Harness;
        const host = win.AvatarRuntimeHost;
        const origVrmModel = { url: '/user_vrm/p11.vrm', vrm: { scene: {} } };
        let retireCalls = 0;
        let resumeCalls = 0;
        let setupButtonsCalls = 0;
        const vrmContainer = doc.getElementById('vrm-container');
        const vrmCanvas = doc.getElementById('vrm-canvas');
        const pngContainer = doc.getElementById('pngtuber-container');
        const l2dStub = makeValidAdapter('live2d', {
            mount(spec) {
                if (spec && spec.prepareOnly) return { prepared: true };
                l2dStub.state.mounted = true;
                return { mounted: true };
            },
            unmount() {
                l2dStub.state.mounted = false;
            },
        });
        host.registerAdapter(l2dStub);
        win.vrmManager = {
            _isDisposed: false,
            _activeLoadToken: 1,
            _goodbyeClicked: false,
            _isInReturnState: false,
            currentModel: origVrmModel,
            renderer: { domElement: { style: { display: 'block' } } },
            pauseRendering() {},
            resumeRendering() { resumeCalls += 1; },
            cleanupUI() { doc._elements.delete('vrm-floating-buttons'); },
            setupFloatingButtons() {
                setupButtonsCalls += 1;
                doc._elements.set('vrm-floating-buttons', makeFakeElement('vrm-floating-buttons'));
            },
            retireAfterNonVrmCommit() {
                retireCalls += 1;
                this.currentModel = null;
            },
        };
        const pngMgr = new win.PNGTuberManager();
        win.pngtuberManager = pngMgr;
        pngMgr.show = () => {
            pngMgr._reviewedHidden = false;
            pngMgr.image = { src: '/ok.png' };
            pngContainer.style.display = 'block';
            pngContainer.classList.remove('hidden');
        };
        pngMgr.hide = () => {
            pngContainer.style.display = 'none';
            pngContainer.classList.add('hidden');
        };

        // 1A: VRM -> prepareOnly Live2D -> loadPNGTuberAvatar fails (both idle AND during _modelReloadInFlight=true) -> dormant VRM must NOT resurrect.
        vrmContainer.style.display = 'block';
        vrmContainer.classList.remove('hidden');
        vrmCanvas.style.visibility = 'visible';
        host.markActive('vrm');
        await host.activate({ kind: 'live2d', modelPath: '/live2d/a.model3.json', prepareOnly: true, source: 'page-config' });
        assert.equal(host.getActiveKind(), 'live2d');
        assert.equal(vrmContainer.style.display, 'none');
        assert.equal(win.vrmManager.currentModel, origVrmModel);
        pngMgr.load = async () => false;
        await win.loadPNGTuberAvatar({ idle_image: '/broken.png' });
        assert.equal(vrmContainer.style.display, 'none', '1A: dormant VRM after Live2D prepareOnly must NOT be resurrected');
        assert.equal(vrmContainer.classList.contains('hidden'), true);
        assert.equal(resumeCalls, 0, '1A: dormant VRM must NOT call resumeRendering');
        assert.equal(setupButtonsCalls, 0, '1A: dormant VRM must NOT rebuild floating buttons');
        assert.notEqual(host.getActiveKind(), 'vrm', '1A: activeKind must NOT be hijacked back to vrm');
        // 1A-reload: fresh VRM -> prepareOnly Live2D -> _modelReloadInFlight=true (with #vrm-canvas still visible) -> isOtherKindOnHost blocks resurrection.
        win.vrmManager.currentModel = origVrmModel;
        vrmContainer.style.display = 'block';
        vrmContainer.classList.remove('hidden');
        vrmCanvas.style.visibility = 'visible';
        host.markActive('vrm');
        await host.activate({ kind: 'live2d', modelPath: '/live2d/a.model3.json', prepareOnly: true, source: 'page-config' });
        assert.equal(win.vrmManager.currentModel, origVrmModel);
        win._modelReloadInFlight = true;
        win.lanlan_config.model_type = 'pngtuber';
        await win.loadPNGTuberAvatar({ idle_image: '/broken-reload.png' });
        win._modelReloadInFlight = false;
        assert.equal(vrmContainer.style.display, 'none', '1A-reload: host active/latest=live2d must block _modelReloadInFlight from resurrecting dormant VRM');
        assert.equal(resumeCalls, 0);
        assert.notEqual(host.getActiveKind(), 'vrm');

        // 1B: Legacy reloadModel VRM->Live2D hid #vrm-canvas (visibility:hidden) without updating host off vrm -> reloadModel Live2D->PNGTuber throws -> isVrmCanvasHidden blocks resurrection.
        win.vrmManager.currentModel = origVrmModel;
        vrmContainer.style.display = 'block';
        vrmContainer.classList.remove('hidden');
        host.markActive('vrm');
        vrmContainer.style.display = 'none';
        vrmContainer.classList.add('hidden');
        vrmCanvas.style.visibility = 'hidden';
        win._modelReloadInFlight = true;
        win.lanlan_config.model_type = 'pngtuber';
        pngMgr.load = async () => { throw new Error('1B boom'); };
        await assert.rejects(win.loadPNGTuberAvatar({ idle_image: '/broken.png' }), /1B boom/);
        assert.equal(vrmContainer.style.display, 'none', '1B: #vrm-canvas visibility:hidden must prevent resurrecting dormant VRM during _modelReloadInFlight throw');
        assert.equal(resumeCalls, 0);
        assert.equal(setupButtonsCalls, 0);
        assert.notEqual(host.getActiveKind(), 'vrm');

        // 1C: Real reloadModel VRM->PNGTuber (_modelReloadInFlight=true, #vrm-container pre-hidden, #vrm-canvas NOT hidden):
        // throw preserves & restores VRM; subsequent success retires VRM once on commit.
        win.vrmManager.currentModel = origVrmModel;
        retireCalls = 0;
        vrmContainer.style.display = 'block';
        vrmContainer.classList.remove('hidden');
        vrmCanvas.style.visibility = 'visible';
        host.markActive('vrm');
        // Simulate bootstrap-resources-and-model-reload.js:1035,1372 pre-hiding #vrm-container before L1406.
        win._modelReloadInFlight = true;
        win.lanlan_config.model_type = 'pngtuber';
        vrmContainer.style.display = 'none';
        vrmContainer.classList.add('hidden');
        pngMgr.load = async () => { throw new Error('1C boom'); };
        await assert.rejects(win.loadPNGTuberAvatar({ idle_image: '/broken.png' }), /1C boom/);
        assert.equal(retireCalls, 0, '1C: reloadModel VRM->PNGTuber throw must NOT retire VRM');
        assert.equal(win.vrmManager.currentModel, origVrmModel);
        assert.equal(vrmContainer.style.display, 'block', '1C: reloadModel VRM->PNGTuber throw must restore #vrm-container');
        assert.equal(resumeCalls, 1);
        assert.equal(setupButtonsCalls, 1);
        assert.equal(host.getActiveKind(), 'vrm');

        // 1C commit: pre-hidden reloadModel VRM->PNGTuber success retires VRM once at commit.
        vrmContainer.style.display = 'none';
        vrmContainer.classList.add('hidden');
        const ok1CDef = createDeferred();
        pngMgr.load = () => ok1CDef.promise;
        const p1COk = win.loadPNGTuberAvatar({ idle_image: '/ok1c.png' });
        await new Promise((r) => setImmediate(r));
        assert.equal(retireCalls, 0, '1C: VRM stays unretired during reloadModel PNGTuber load');
        ok1CDef.resolve(true);
        await p1COk;
        assert.equal(retireCalls, 1, '1C: reloadModel PNGTuber commit must retire VRM once');
        assert.equal(win.vrmManager.currentModel, null);
        win._modelReloadInFlight = false;

        // 1D: Consecutive L1->L2 VRM->PNGTuber hot-switch relay: L1 hides VRM, L2 preempts L1 and fails -> restores original VRM;
        // then cancelPNGTuberAvatarLoads() clears relay so hidden VRM is NOT resurrected.
        pngMgr.hide();
        win.vrmManager.currentModel = origVrmModel;
        retireCalls = 0;
        vrmContainer.style.display = 'block';
        vrmContainer.classList.remove('hidden');
        vrmCanvas.style.visibility = 'visible';
        win.lanlan_config.model_type = 'vrm';
        host.markActive('vrm');
        const l1Def = createDeferred();
        const l2Def = createDeferred();
        let loadCallIdx = 0;
        pngMgr.load = () => {
            loadCallIdx += 1;
            return loadCallIdx === 1 ? l1Def.promise : l2Def.promise;
        };
        const pL1 = win.loadPNGTuberAvatar({ idle_image: '/l1.png' });
        await new Promise((r) => setImmediate(r));
        assert.equal(vrmContainer.style.display, 'none', '1D: L1 hid #vrm-container via switch-pending-commit');
        assert.equal(retireCalls, 0);
        const pL2 = win.loadPNGTuberAvatar({ idle_image: '/l2.png' });
        await new Promise((r) => setImmediate(r));
        assert.equal(retireCalls, 0, '1D: L2 inheriting relay must NOT retire VRM while loading');
        l1Def.resolve(true);
        await pL1;
        l2Def.resolve(false);
        await pL2;
        assert.equal(retireCalls, 0, '1D: L2 failure must NOT retire original VRM');
        assert.equal(win.vrmManager.currentModel, origVrmModel);
        assert.equal(vrmContainer.style.display, 'block', '1D: L2 failure must restore original VRM via relay');
        assert.equal(resumeCalls, 2);
        assert.equal(host.getActiveKind(), 'vrm');

        // 1D cancel clears relay: start L3 (hides VRM and stays in-flight), cancelPNGTuberAvatarLoads(), then L4 fails BEFORE L3 settles -> VRM stays hidden.
        const l3Def = createDeferred();
        pngMgr.load = () => l3Def.promise;
        const pL3 = win.loadPNGTuberAvatar({ idle_image: '/l3.png' });
        await new Promise((r) => setImmediate(r));
        win.cancelPNGTuberAvatarLoads();
        pngMgr.load = async () => false;
        await win.loadPNGTuberAvatar({ idle_image: '/l4.png' });
        assert.equal(resumeCalls, 2, '1D: cancelPNGTuberAvatarLoads must clear hot-switch relay even while L3 is still in flight');
        assert.equal(vrmContainer.style.display, 'none');
        l3Def.resolve(false);
        await pL3;
    } finally {
        p11Harness.cleanup();
    }

    // 22H-2 (adv-desktop #843 P1-2 & verifier #847 P1-2 + #3): Concurrent direct VRM _activeLoadToken
    // advances during async unmountOthers (both before and after vrm.unmount, and in no-Host fallback)
    // must NOT be swallowed by expectedVrmToken (neither killing concurrent VRM on commit nor clobbering
    // on failure); and missing #vrm-container + show() throw still preserves & restores VRM.
    {
        // 2A: Async adapter AFTER vrm.unmount -> concurrent direct VRM bumps token 2->3 -> neither commit retires nor failure restores.
        const h2a = createProductionVmHarness({
            scripts: [
                'static/avatar/avatar-runtime-host.js',
                'static/vrm/vrm-init.js',
                'static/pngtuber-core.js',
            ],
            winExtra: {
                appState: { isSwitchingCatgirl: false },
                nekoYuiGuideSuppressFloatingToolbar: false,
            },
        });
        try {
            const { win, doc } = h2a;
            const host = win.AvatarRuntimeHost;
            const origModel = { url: '/user_vrm/2a.vrm', vrm: { scene: {} } };
            let retireCalls = 0;
            let resumeCalls = 0;
            let mmdUnmountDef = createDeferred();
            const mmdAsyncStub = makeValidAdapter('mmd', {
                unmount() { return mmdUnmountDef.promise; },
            });
            host.registerAdapter(mmdAsyncStub);
            const vrmContainer = doc.getElementById('vrm-container');
            const pngContainer = doc.getElementById('pngtuber-container');
            win.vrmManager = {
                _isDisposed: false,
                _activeLoadToken: 1,
                _goodbyeClicked: false,
                _isInReturnState: false,
                currentModel: origModel,
                renderer: { domElement: { style: { display: 'block' } } },
                pauseRendering() {},
                resumeRendering() { resumeCalls += 1; },
                cleanupUI() {},
                setupFloatingButtons() {},
                retireAfterNonVrmCommit() {
                    retireCalls += 1;
                    this.currentModel = null;
                },
            };
            const pngMgr = new win.PNGTuberManager();
            win.pngtuberManager = pngMgr;
            pngMgr.show = () => {
                pngMgr._reviewedHidden = false;
                pngMgr.image = { src: '/ok.png' };
                pngContainer.style.display = 'block';
                pngContainer.classList.remove('hidden');
            };
            pngMgr.hide = () => {
                pngContainer.style.display = 'none';
                pngContainer.classList.add('hidden');
            };

            // 2A-commit: concurrent direct VRM load bumps token 2->3 while mmd async unmount is pending; PNGTuber succeeds -> MUST NOT retire!
            vrmContainer.style.display = 'block';
            vrmContainer.classList.remove('hidden');
            host.markActive('vrm');
            pngMgr.load = async () => true;
            const pCommit = win.loadPNGTuberAvatar({ idle_image: '/ok.png' });
            await new Promise((r) => setImmediate(r));
            assert.equal(win.vrmManager._activeLoadToken, 2, '2A: vrm.unmount advanced token 1->2');
            win.vrmManager._activeLoadToken = 3; // Concurrent direct vrmManager.loadModel()
            mmdUnmountDef.resolve();
            await pCommit;
            assert.equal(retireCalls, 0, '2A-commit: concurrent direct VRM token 2->3 during async unmountOthers must NOT be retired on commit');
            assert.equal(win.vrmManager.currentModel, origModel);
            assert.equal(win.vrmManager._activeLoadToken, 3);

            // 2A-fail: same window, PNGTuber fails -> MUST NOT restore over concurrent direct VRM load!
            mmdUnmountDef = createDeferred();
            vrmContainer.style.display = 'block';
            vrmContainer.classList.remove('hidden');
            win.vrmManager._activeLoadToken = 10;
            host.markActive('vrm');
            pngMgr.load = async () => false;
            const pFail = win.loadPNGTuberAvatar({ idle_image: '/fail.png' });
            await new Promise((r) => setImmediate(r));
            assert.equal(win.vrmManager._activeLoadToken, 11);
            win.vrmManager._activeLoadToken = 12;
            mmdUnmountDef.resolve();
            await pFail;
            assert.equal(resumeCalls, 0, '2A-fail: concurrent direct VRM token 11->12 during async unmountOthers must NOT trigger rollback restore');
            assert.equal(vrmContainer.style.display, 'none');
        } finally {
            h2a.cleanup();
        }

        // 2B (verifier PROBE_1A): Async live2d.unmount BEFORE vrm.unmount -> concurrent direct VRM bumps 1->2 -> vrm.unmount bumps 2->3 -> failure MUST NOT restore.
        const h2b = createProductionVmHarness({
            scripts: [
                'static/avatar/avatar-runtime-host.js',
                'static/vrm/vrm-init.js',
                'static/pngtuber-core.js',
            ],
            winExtra: {
                appState: { isSwitchingCatgirl: false },
                nekoYuiGuideSuppressFloatingToolbar: false,
            },
        });
        try {
            const { win, doc } = h2b;
            const host = win.AvatarRuntimeHost;
            const origModel = { url: '/user_vrm/2b.vrm', vrm: { scene: {} } };
            let resumeCalls = 0;
            const l2dUnmountDef = createDeferred();
            host.registerAdapter(makeValidAdapter('live2d', {
                unmount() { return l2dUnmountDef.promise; },
            }));
            const vrmContainer = doc.getElementById('vrm-container');
            vrmContainer.style.display = 'block';
            vrmContainer.classList.remove('hidden');
            win.vrmManager = {
                _isDisposed: false,
                _activeLoadToken: 1,
                _goodbyeClicked: false,
                _isInReturnState: false,
                currentModel: origModel,
                renderer: { domElement: { style: { display: 'block' } } },
                pauseRendering() {},
                resumeRendering() { resumeCalls += 1; },
                cleanupUI() {},
                setupFloatingButtons() {},
                retireAfterNonVrmCommit() { this.currentModel = null; },
            };
            host.markActive('vrm');
            const pngMgr = new win.PNGTuberManager();
            win.pngtuberManager = pngMgr;
            pngMgr.load = async () => false;

            const p2b = win.loadPNGTuberAvatar({ idle_image: '/fail.png' });
            await new Promise((r) => setImmediate(r));
            assert.equal(win.vrmManager._activeLoadToken, 1, '2B: live2d async unmount paused before vrm.unmount');
            win.vrmManager._activeLoadToken = 2; // Concurrent direct VRM load before vrm.unmount
            l2dUnmountDef.resolve();
            await p2b;
            assert.equal(win.vrmManager._activeLoadToken, 3, '2B: vrm.unmount ran after concurrent direct VRM bump');
            assert.equal(resumeCalls, 0, '2B (PROBE_1A): pre-vrm concurrent direct VRM bump must NOT be swallowed by expectedVrmToken');
            assert.equal(vrmContainer.style.display, 'none');
        } finally {
            h2b.cleanup();
        }

        // 2C (verifier PROBE_1C_FALLBACK): No AvatarRuntimeHost fallback path -> async live2dManager.removeModel() -> concurrent VRM bump 1->2 -> failure MUST NOT restore.
        const h2c = createProductionVmHarness({
            scripts: ['static/pngtuber-core.js'],
            winExtra: {
                appState: { isSwitchingCatgirl: false },
                nekoYuiGuideSuppressFloatingToolbar: false,
            },
        });
        try {
            const { win, doc } = h2c;
            win.AvatarRuntimeHost = null;
            const origModel = { url: '/user_vrm/2c.vrm', vrm: { scene: {} } };
            let resumeCalls = 0;
            const l2dRemoveDef = createDeferred();
            win.live2dManager = {
                _activeLoadToken: 1,
                removeModel() { return l2dRemoveDef.promise; },
            };
            const vrmContainer = doc.getElementById('vrm-container');
            vrmContainer.style.display = 'block';
            vrmContainer.classList.remove('hidden');
            win.vrmManager = {
                _isDisposed: false,
                _activeLoadToken: 1,
                _goodbyeClicked: false,
                _isInReturnState: false,
                currentModel: origModel,
                renderer: { domElement: { style: { display: 'block' } } },
                pauseRendering() {},
                resumeRendering() { resumeCalls += 1; },
                cleanupUI() {},
                setupFloatingButtons() {},
                retireAfterNonVrmCommit() { this.currentModel = null; },
            };
            const pngMgr = new win.PNGTuberManager();
            win.pngtuberManager = pngMgr;
            pngMgr.load = async () => false;

            const p2c = win.loadPNGTuberAvatar({ idle_image: '/fail.png' });
            await new Promise((r) => setImmediate(r));
            win.vrmManager._activeLoadToken = 2; // Concurrent direct VRM load during fallback live2d removeModel
            l2dRemoveDef.resolve();
            await p2c;
            assert.equal(resumeCalls, 0, '2C (PROBE_1C_FALLBACK): fallback path must NOT swallow concurrent VRM token bump');
            assert.equal(vrmContainer.style.display, 'none');
        } finally {
            h2c.cleanup();
        }

        // 2D (verifier #3 PROBE_3_SHOW_THROW): DOM missing #vrm-container + _modelReloadInFlight=false + show() throws -> VRM preserved & restored (0 retire, 1 resume);
        // then subsequent show() success still retires VRM once on commit.
        const h2d = createProductionVmHarness({
            scripts: [
                'static/avatar/avatar-runtime-host.js',
                'static/vrm/vrm-init.js',
                'static/pngtuber-core.js',
            ],
            winExtra: {
                appState: { isSwitchingCatgirl: false },
                nekoYuiGuideSuppressFloatingToolbar: false,
                _modelReloadInFlight: false,
            },
        });
        try {
            const { win, doc } = h2d;
            const host = win.AvatarRuntimeHost;
            doc._elements.delete('vrm-container');
            const origModel = { url: '/user_vrm/2d.vrm', vrm: { scene: {} } };
            let retireCalls = 0;
            let resumeCalls = 0;
            win.vrmManager = {
                _isDisposed: false,
                _activeLoadToken: 1,
                _goodbyeClicked: false,
                _isInReturnState: false,
                currentModel: origModel,
                renderer: { domElement: { style: { display: 'none' } } },
                pauseRendering() {},
                resumeRendering() { resumeCalls += 1; },
                cleanupUI() {},
                setupFloatingButtons() {},
                retireAfterNonVrmCommit() {
                    retireCalls += 1;
                    this.currentModel = null;
                },
            };
            host.markActive('vrm');
            const pngMgr = new win.PNGTuberManager();
            win.pngtuberManager = pngMgr;
            pngMgr.load = async () => true;
            pngMgr.show = () => { throw new Error('2D show boom'); };

            await assert.rejects(win.loadPNGTuberAvatar({ idle_image: '/ok.png' }), /2D show boom/);
            assert.equal(retireCalls, 0, '2D: missing #vrm-container + show() throw must NOT prematurely retire VRM');
            assert.equal(win.vrmManager.currentModel, origModel);
            assert.equal(resumeCalls, 1, '2D: missing #vrm-container + show() throw must restore VRM rendering');
            assert.equal(host.getActiveKind(), 'vrm');

            // Follow-up success commits and retires VRM exactly once despite repeated unmountConcurrentOthers passes.
            pngMgr.show = () => { pngMgr.image = { src: '/ok.png' }; };
            await win.loadPNGTuberAvatar({ idle_image: '/ok2.png' });
            assert.equal(retireCalls, 1, '2D-commit: missing #vrm-container success must still retire VRM once on commit');
            assert.equal(win.vrmManager.currentModel, null);
        } finally {
            h2d.cleanup();
        }
    }

    // 22I (adv-desktop #863 P1-1 / P1-2 / P1-3): Real registration order (avatar-runtime-host ->
    // pngtuber-core -> live2d-init -> vrm-init -> mmd-init) using exact AvatarRuntimeHost.unmountOthers
    // onBeforeAdapterUnmount / onAfterAdapterUnmount lifecycle hooks without external token guesswork.
    {
        // 22I-1 (PROBE_1A & PROBE_1B + hook error isolation):
        // mmd.unmount throwing AFTER vrm.unmount during preHide (1A) or unmountConcurrentOthers without
        // #vrm-container (1B) must STILL restore VRM (expectedVrmToken already updated in finally).
        const h1 = createProductionVmHarness({
            scripts: [
                'static/avatar/avatar-runtime-host.js',
                'static/pngtuber-core.js',
                'static/live2d/live2d-core.js',
                'static/live2d/live2d-init.js',
                'static/vrm/vrm-init.js',
                'static/mmd/mmd-init.js',
            ],
            winExtra: {
                appState: { isSwitchingCatgirl: false },
                nekoYuiGuideSuppressFloatingToolbar: false,
                _modelReloadInFlight: false,
            },
        });
        try {
            const { win, doc } = h1;
            const host = win.AvatarRuntimeHost;
            const origModel = { url: '/user_vrm/i1.vrm', vrm: { scene: {} } };
            const vrmContainer = doc.getElementById('vrm-container');
            let retireCalls = 0;
            let resumeCalls = 0;
            let setupButtonsCalls = 0;
            let pauseCalls = 0;
            win.vrmManager = {
                _isDisposed: false,
                _activeLoadToken: 1,
                _goodbyeClicked: false,
                _isInReturnState: false,
                currentModel: origModel,
                renderer: { domElement: { style: { display: 'block' } } },
                pauseRendering() { pauseCalls += 1; },
                resumeRendering() { resumeCalls += 1; },
                cleanupUI() { doc._elements.delete('vrm-floating-buttons'); },
                setupFloatingButtons() {
                    setupButtonsCalls += 1;
                    doc._elements.set('vrm-floating-buttons', makeFakeElement('vrm-floating-buttons'));
                },
                retireAfterNonVrmCommit() {
                    retireCalls += 1;
                    this.currentModel = null;
                },
            };
            win.live2dManager = { currentModel: null, removeModel: async () => {} };
            let mmdThrowMessage = '1A mmd unmount boom';
            win.mmdManager = {
                currentModel: { mesh: {} },
                pauseRendering() {
                    if (mmdThrowMessage) throw new Error(mmdThrowMessage);
                },
                cleanupUI() {},
                removeModel() {},
            };
            const pngMgr = new win.PNGTuberManager();
            win.pngtuberManager = pngMgr;
            pngMgr.load = async () => true;
            pngMgr.show = () => { pngMgr.image = { src: '/ok.png' }; };

            // PROBE_1A: preHide runs vrm.unmount (1->2) then mmd.unmount throws -> VRM restored cleanly.
            vrmContainer.style.display = 'block';
            vrmContainer.classList.remove('hidden');
            host.markActive('vrm');
            await assert.rejects(win.loadPNGTuberAvatar({ idle_image: '/1a.png' }), /1A mmd unmount boom/);
            assert.equal(win.vrmManager._activeLoadToken, 2);
            assert.equal(retireCalls, 0, '22I-1A: preHide mmd throw must NOT retire VRM');
            assert.equal(vrmContainer.style.display, 'block', '22I-1A: preHide mmd throw must restore #vrm-container');
            assert.equal(resumeCalls, 1, '22I-1A: preHide mmd throw must restore VRM rendering');
            assert.equal(setupButtonsCalls, 1, '22I-1A: preHide mmd throw must rebuild VRM floating buttons');
            assert.equal(host.getActiveKind(), 'vrm');

            // Hook error isolation & exact ordering:
            // (a) a throwing hook must never mask a real adapter.unmount throw;
            // (b) onAfterAdapterUnmount runs synchronously BEFORE finalizeItem() emits 'unmounted' and even if vrm.unmount itself throws.
            const hookOrder = [];
            const unsubOrder = host.subscribe((ev) => {
                if (ev.type === 'unmounted' && ev.kind === 'vrm') hookOrder.push('event:unmounted:vrm');
            });
            mmdThrowMessage = null;
            vrmContainer.style.display = 'block';
            vrmContainer.classList.remove('hidden');
            host.markActive('vrm');
            await host.unmountOthers('pngtuber', 'switch-pending-commit', {
                onBeforeAdapterUnmount(kind) { if (kind === 'vrm') hookOrder.push('before:vrm'); },
                onAfterAdapterUnmount(kind) { if (kind === 'vrm') hookOrder.push('after:vrm'); },
            });
            unsubOrder();
            assert.deepEqual(hookOrder, ['before:vrm', 'after:vrm', 'event:unmounted:vrm'], '22I-1: onAfterAdapterUnmount must run synchronously before unmounted event');

            // Even when vrm.unmount itself throws, finally still invokes onAfterAdapterUnmount without masking the error.
            let afterRanOnVrmThrow = false;
            const origVrmPause = win.vrmManager.pauseRendering;
            win.vrmManager.pauseRendering = () => { throw new Error('vrm-pause-boom'); };
            await assert.rejects(
                async () => host.unmountOthers('pngtuber', 'switch-pending-commit', {
                    onBeforeAdapterUnmount() { throw new Error('hook-before-noise'); },
                    onAfterAdapterUnmount(kind) {
                        if (kind === 'vrm') afterRanOnVrmThrow = true;
                        throw new Error('hook-after-noise');
                    },
                }),
                /vrm-pause-boom/
            );
            win.vrmManager.pauseRendering = origVrmPause;
            assert.equal(afterRanOnVrmThrow, true, '22I-1: finally must invoke onAfterAdapterUnmount even when adapter.unmount throws');
            mmdThrowMessage = '1A mmd unmount boom';

            // PROBE_1B: DOM missing #vrm-container, preHide succeeds (mmd silent), then during
            // unmountConcurrentOthers mmd throws AFTER vrm.unmount advances token -> VRM restored cleanly.
            doc._elements.delete('vrm-container');
            win.vrmManager._activeLoadToken = 1;
            pauseCalls = 0;
            resumeCalls = 0;
            setupButtonsCalls = 0;
            host.markActive('vrm');
            let mmdPauseCount = 0;
            win.mmdManager.pauseRendering = () => {
                mmdPauseCount += 1;
                if (mmdPauseCount === 2) throw new Error('1B concurrent mmd boom');
            };
            // Ensure mmd adapter reports mounted during unmountConcurrentOthers (forceAllOthers:false).
            const mmdContainer = doc.getElementById('mmd-container');
            pngMgr.load = async () => {
                mmdContainer.style.display = 'block';
                mmdContainer.classList.remove('hidden');
                return true;
            };
            await assert.rejects(win.loadPNGTuberAvatar({ idle_image: '/1b.png' }), /1B concurrent mmd boom/);
            assert.equal(pauseCalls, 2, '22I-1B: vrm.unmount ran in both preHide and unmountConcurrentOthers');
            assert.equal(win.vrmManager._activeLoadToken, 3);
            assert.equal(retireCalls, 0, '22I-1B: concurrent mmd throw must NOT retire VRM');
            assert.equal(resumeCalls, 1, '22I-1B: concurrent mmd throw after vrm.unmount must restore VRM rendering');
            assert.equal(setupButtonsCalls, 1, '22I-1B: concurrent mmd throw after vrm.unmount must rebuild floating buttons');
            assert.equal(host.getActiveKind(), 'vrm');
        } finally {
            h1.cleanup();
        }

        // 22I-2 (PROBE_2A): L1 -> L2 -> L3 across async live2d.unmount (live2d registered BEFORE vrm):
        // L2 must NOT pre-bump pendingHotSwitchVrm.expectedVrmToken before vrm.unmount runs, so L3 inherits
        // the relay without retiring VRM and restores VRM on failure.
        const h2 = createProductionVmHarness({
            scripts: [
                'static/avatar/avatar-runtime-host.js',
                'static/pngtuber-core.js',
                'static/live2d/live2d-core.js',
                'static/live2d/live2d-init.js',
                'static/vrm/vrm-init.js',
                'static/mmd/mmd-init.js',
            ],
            winExtra: {
                appState: { isSwitchingCatgirl: false },
                nekoYuiGuideSuppressFloatingToolbar: false,
                _modelReloadInFlight: false,
            },
        });
        try {
            const { win, doc } = h2;
            const host = win.AvatarRuntimeHost;
            const origModel = { url: '/user_vrm/i2.vrm', vrm: { scene: {} } };
            const vrmContainer = doc.getElementById('vrm-container');
            let retireCalls = 0;
            let resumeCalls = 0;
            win.vrmManager = {
                _isDisposed: false,
                _activeLoadToken: 1,
                _goodbyeClicked: false,
                _isInReturnState: false,
                currentModel: origModel,
                renderer: { domElement: { style: { display: 'block' } } },
                pauseRendering() {},
                resumeRendering() { resumeCalls += 1; },
                cleanupUI() { doc._elements.delete('vrm-floating-buttons'); },
                setupFloatingButtons() {},
                retireAfterNonVrmCommit() {
                    retireCalls += 1;
                    this.currentModel = null;
                },
            };
            const l2RemoveDef = createDeferred();
            let removeModelCalls = 0;
            win.live2dManager = {
                currentModel: { destroyed: false },
                removeModel() {
                    removeModelCalls += 1;
                    if (removeModelCalls === 2) {
                        return l2RemoveDef.promise;
                    }
                    return Promise.resolve();
                },
            };
            const pngMgr = new win.PNGTuberManager();
            win.pngtuberManager = pngMgr;
            const l1LoadDef = createDeferred();
            let loadCalls = 0;
            pngMgr.load = () => {
                loadCalls += 1;
                if (loadCalls === 1) return l1LoadDef.promise;
                return Promise.resolve(false);
            };

            vrmContainer.style.display = 'block';
            vrmContainer.classList.remove('hidden');
            host.markActive('vrm');

            // L1 completes preHide (vrm token 1->2) and awaits pngMgr.load().
            const pL1 = win.loadPNGTuberAvatar({ idle_image: '/l1.png' });
            await new Promise((r) => setImmediate(r));
            assert.equal(win.vrmManager._activeLoadToken, 2, '22I-2A: L1 preHide bumped vrm token 1->2');
            assert.equal(vrmContainer.style.display, 'none');

            // L2 starts and pauses inside async live2d.unmount BEFORE vrm.unmount runs (token still 2).
            win.live2dManager.currentModel = { destroyed: false };
            const pL2 = win.loadPNGTuberAvatar({ idle_image: '/l2.png' });
            await new Promise((r) => setImmediate(r));
            assert.equal(win.vrmManager._activeLoadToken, 2, '22I-2A: L2 paused at live2d.unmount before vrm.unmount');

            // L3 arrives while L2 awaits live2d.unmount -> MUST inherit relay (2 === 2), NOT retire VRM, and restore on fail.
            win.live2dManager.currentModel = null;
            const pL3 = win.loadPNGTuberAvatar({ idle_image: '/l3.png' });
            await pL3;
            l2RemoveDef.resolve();
            l1LoadDef.resolve(true);
            await Promise.all([pL1, pL2]);

            assert.equal(retireCalls, 0, '22I-2A: L1->L2->L3 across async live2d.unmount must NOT retire VRM');
            assert.equal(win.vrmManager.currentModel, origModel, '22I-2A: original VRM model must remain alive');
            assert.equal(vrmContainer.style.display, 'block', '22I-2A: L3 failure must restore #vrm-container');
            assert.equal(resumeCalls, 1, '22I-2A: L3 failure must restore VRM rendering');
            assert.equal(host.getActiveKind(), 'vrm');
        } finally {
            h2.cleanup();
        }

        // 22I-3 (PROBE_3B / PROBE_3C / PROBE_3D): Hung host.activate({ kind: 'vrm' }) keeps
        // AvatarRuntimeHost private wasInFlight('vrm')=true while old VRM is visible:
        //   3B: pngMgr.show() throws after unmountConcurrentOthers #1 -> restores VRM;
        //   3C: L2 preempts after unmountConcurrentOthers #1 and fails -> inherits relay & restores VRM (0 retire);
        //   3D: L1 commits normally -> zero 'switch' unmount events before commit gate, single retire on commit.
        for (const subcase of ['3B', '3C', '3D']) {
            const h3 = createProductionVmHarness({
                scripts: [
                    'static/avatar/avatar-runtime-host.js',
                    'static/pngtuber-core.js',
                    'static/live2d/live2d-core.js',
                    'static/live2d/live2d-init.js',
                    'static/vrm/vrm-init.js',
                    'static/mmd/mmd-init.js',
                ],
                winExtra: {
                    appState: { isSwitchingCatgirl: false },
                    nekoYuiGuideSuppressFloatingToolbar: false,
                    _modelReloadInFlight: false,
                },
            });
            try {
                const { win, doc } = h3;
                const host = win.AvatarRuntimeHost;
                const origModel = { url: `/user_vrm/${subcase}.vrm`, vrm: { scene: {} } };
                const vrmContainer = doc.getElementById('vrm-container');
                const pngContainer = doc.getElementById('pngtuber-container');
                let retireCalls = 0;
                let resumeCalls = 0;
                const hungVrmLoadDef = createDeferred();
                win.vrmManager = {
                    _isDisposed: false,
                    _activeLoadToken: 1,
                    _goodbyeClicked: false,
                    _isInReturnState: false,
                    currentModel: origModel,
                    renderer: { domElement: { style: { display: 'block' } } },
                    loadModel() { return hungVrmLoadDef.promise; },
                    pauseRendering() {},
                    resumeRendering() { resumeCalls += 1; },
                    cleanupUI() { doc._elements.delete('vrm-floating-buttons'); },
                    setupFloatingButtons() {},
                    retireAfterNonVrmCommit() {
                        retireCalls += 1;
                        this.currentModel = null;
                    },
                };
                win.live2dManager = { currentModel: null, removeModel: async () => {} };
                win.VRMManager = function MockVRMManager() { return win.vrmManager; };
                win.VRMCore = function MockVRMCore() {};
                win.THREE = {};

                vrmContainer.style.display = 'block';
                vrmContainer.classList.remove('hidden');
                host.markActive('vrm');

                // Start a hung host.activate({ kind: 'vrm' }) so host internal isInFlight('vrm') === true.
                const hungActivate = host.activate({ kind: 'vrm', modelPath: '/user_vrm/next.vrm', source: 'hung-vrm' });
                await new Promise((r) => setImmediate(r));
                assert.equal(vrmContainer.style.display, 'block');

                const vrmUnmountReasons = [];
                host.subscribe((ev) => {
                    if (ev.type === 'unmounted' && ev.kind === 'vrm') {
                        vrmUnmountReasons.push(ev.reason);
                    }
                });

                const pngMgr = new win.PNGTuberManager();
                win.pngtuberManager = pngMgr;
                pngMgr.load = async () => true;
                pngMgr.hide = () => {
                    pngContainer.style.display = 'none';
                    pngContainer.classList.add('hidden');
                };

                if (subcase === '3B') {
                    pngMgr.show = () => { throw new Error('3B show boom'); };
                    await assert.rejects(win.loadPNGTuberAvatar({ idle_image: '/3b.png' }), /3B show boom/);
                    assert.equal(retireCalls, 0, '22I-3B: hung VRM inFlight + show() throw must NOT retire VRM');
                    assert.equal(vrmContainer.style.display, 'block', '22I-3B: show() throw must restore #vrm-container');
                    assert.equal(resumeCalls, 1, '22I-3B: show() throw must restore VRM rendering');
                    assert.equal(host.getActiveKind(), 'vrm');
                } else if (subcase === '3C') {
                    let pL2 = null;
                    let loadIdx = 0;
                    pngMgr.load = async () => {
                        loadIdx += 1;
                        return loadIdx === 1;
                    };
                    // Pause inside unmountConcurrentOthers #1 AFTER vrm.unmount ran by deferring mmd.unmount.
                    const mmdHoldDef = createDeferred();
                    let mmdUnmountCalls = 0;
                    const origMmd = host.getAdapter('mmd');
                    host.registerAdapter(Object.assign({}, origMmd, {
                        isMounted() { return mmdUnmountCalls === 1; },
                        unmount(reason, ctx) {
                            mmdUnmountCalls += 1;
                            if (mmdUnmountCalls === 2) return mmdHoldDef.promise;
                            return origMmd.unmount(reason, ctx);
                        },
                    }));
                    pngMgr.show = () => { pngMgr.image = { src: '/3c.png' }; };
                    const pL1 = win.loadPNGTuberAvatar({ idle_image: '/3c-1.png' });
                    await new Promise((r) => setImmediate(r));
                    // L1 already ran vrm.unmount in preHide AND in unmountConcurrentOthers #1 (due to wasInFlight).
                    pL2 = win.loadPNGTuberAvatar({ idle_image: '/3c-2.png' });
                    await pL2;
                    mmdHoldDef.resolve();
                    await pL1;
                    assert.equal(retireCalls, 0, '22I-3C: L2 preempting after inFlight unmountConcurrentOthers #1 must NOT retire VRM');
                    assert.equal(win.vrmManager.currentModel, origModel);
                    assert.equal(vrmContainer.style.display, 'block', '22I-3C: L2 failure must restore #vrm-container via updated relay');
                    assert.equal(resumeCalls, 1);
                    assert.equal(host.getActiveKind(), 'vrm');
                } else {
                    pngMgr.show = () => {
                        pngMgr.image = { src: '/3d.png' };
                        pngContainer.style.display = 'block';
                        pngContainer.classList.remove('hidden');
                    };
                    await win.loadPNGTuberAvatar({ idle_image: '/3d.png' });
                    assert.equal(vrmUnmountReasons.includes('switch'), false, '22I-3D: hung VRM inFlight commit must emit zero premature switch unmounts before commit gate');
                    assert.ok(vrmUnmountReasons.length >= 2 && vrmUnmountReasons.every((r) => r === 'switch-pending-commit'));
                    assert.equal(retireCalls, 1, '22I-3D: commit gate must retire VRM exactly once');
                    assert.equal(win.vrmManager.currentModel, null);
                    assert.equal(host.getActiveKind(), 'pngtuber');
                }

                hungVrmLoadDef.resolve({ url: '/user_vrm/next.vrm', vrm: { scene: {} } });
                await hungActivate.catch(() => {});
            } finally {
                h3.cleanup();
            }
        }

        // 22I-4 (verifier #877 P1-1): Async adapter.unmount() must fire onAfterAdapterUnmount
        // ONLY after async settlement (after removeModel/dispose completion and BEFORE 'unmounted' event),
        // and on async rejection after rejection without masking the real rejection when hook throws.
        const h4 = createProductionVmHarness({
            scripts: [
                'static/avatar/avatar-runtime-host.js',
                'static/pngtuber-core.js',
                'static/live2d/live2d-core.js',
                'static/live2d/live2d-init.js',
                'static/vrm/vrm-init.js',
                'static/mmd/mmd-init.js',
            ],
            winExtra: {
                appState: { isSwitchingCatgirl: false },
                nekoYuiGuideSuppressFloatingToolbar: false,
            },
        });
        try {
            const { win, doc } = h4;
            const host = win.AvatarRuntimeHost;

            // (a) Real async live2d-init.js unmount(switch): after fires AFTER removeModel + pauseRendering and BEFORE unmounted event.
            const l2dEvents = [];
            const removeDef = createDeferred();
            let removeResolved = false;
            let tickerPaused = false;
            win.live2dManager.currentModel = { name: 'async-l2d', destroyed: false };
            win.live2dManager.removeModel = () => {
                l2dEvents.push('live2d:removeModel:start');
                return removeDef.promise.then(() => {
                    removeResolved = true;
                    win.live2dManager.currentModel = null;
                    l2dEvents.push('live2d:removeModel:resolved');
                });
            };
            win.live2dManager.pauseRendering = () => {
                tickerPaused = true;
                l2dEvents.push('live2d:pauseRendering');
            };
            const l2dContainer = doc.getElementById('live2d-container');
            l2dContainer.style.display = 'block';
            l2dContainer.classList.remove('hidden');
            host.markActive('live2d');
            const unsubL2d = host.subscribe((ev) => {
                if (ev.type === 'unmounted' && ev.kind === 'live2d') l2dEvents.push('event:unmounted:live2d');
            });
            let afterSeenResolved = null;
            let afterSeenPaused = null;
            let afterSeenModel = 'unset';
            const pL2dUnmount = host.unmountOthers('pngtuber', 'switch', {
                onBeforeAdapterUnmount(kind, reason) {
                    if (kind === 'live2d') l2dEvents.push(`before:${kind}:${reason}`);
                },
                onAfterAdapterUnmount(kind, reason) {
                    if (kind === 'live2d') {
                        afterSeenResolved = removeResolved;
                        afterSeenPaused = tickerPaused;
                        afterSeenModel = win.live2dManager.currentModel;
                        l2dEvents.push(`after:${kind}:${reason}`);
                    }
                },
            });
            assert.equal(l2dEvents.includes('after:live2d:switch'), false, '22I-4a: onAfterAdapterUnmount must NOT fire before async live2d.unmount settles');
            removeDef.resolve();
            await pL2dUnmount;
            unsubL2d();
            assert.equal(afterSeenResolved, true, '22I-4a: removeModel must be resolved when onAfterAdapterUnmount fires');
            assert.equal(afterSeenPaused, true, '22I-4a: pauseRendering must have run when onAfterAdapterUnmount fires');
            assert.equal(afterSeenModel, null, '22I-4a: live2d currentModel must be cleared when onAfterAdapterUnmount fires');
            assert.deepEqual(l2dEvents, [
                'before:live2d:switch',
                'live2d:removeModel:start',
                'live2d:removeModel:resolved',
                'live2d:pauseRendering',
                'after:live2d:switch',
                'event:unmounted:live2d',
            ]);

            // (b) Real async vrm-init.js unmount('dispose'): after fires AFTER dispose + finalizeDispose clears window.vrmManager, BEFORE unmounted event.
            const vrmEvents = [];
            const disposeDef = createDeferred();
            let disposeResolved = false;
            const vrmMgr = {
                _isDisposed: false,
                currentModel: { url: '/user_vrm/async.vrm', vrm: { scene: {} } },
                dispose() {
                    vrmEvents.push('vrm:dispose:start');
                    return disposeDef.promise.then(() => {
                        disposeResolved = true;
                        this._isDisposed = true;
                        this.currentModel = null;
                        vrmEvents.push('vrm:dispose:resolved');
                    });
                },
            };
            win.vrmManager = vrmMgr;
            const vrmContainer = doc.getElementById('vrm-container');
            vrmContainer.style.display = 'block';
            vrmContainer.classList.remove('hidden');
            host.markActive('vrm');
            const unsubVrm = host.subscribe((ev) => {
                if (ev.type === 'unmounted' && ev.kind === 'vrm') vrmEvents.push('event:unmounted:vrm');
            });
            let afterSeenDisposeResolved = null;
            let afterSeenVrmCleared = null;
            const pVrmDispose = host.unmountOthers('pngtuber', 'dispose', {
                onBeforeAdapterUnmount(kind, reason) {
                    if (kind === 'vrm') vrmEvents.push(`before:${kind}:${reason}`);
                },
                onAfterAdapterUnmount(kind, reason) {
                    if (kind === 'vrm') {
                        afterSeenDisposeResolved = disposeResolved;
                        afterSeenVrmCleared = win.vrmManager === null;
                        vrmEvents.push(`after:${kind}:${reason}`);
                    }
                },
            });
            assert.equal(vrmEvents.includes('after:vrm:dispose'), false, '22I-4b: onAfterAdapterUnmount must NOT fire before async vrm.unmount(dispose) settles');
            disposeDef.resolve();
            await pVrmDispose;
            unsubVrm();
            assert.equal(afterSeenDisposeResolved, true);
            assert.equal(afterSeenVrmCleared, true, '22I-4b: finalizeDispose must have cleared window.vrmManager before onAfterAdapterUnmount');
            assert.deepEqual(vrmEvents, [
                'before:vrm:dispose',
                'vrm:dispose:start',
                'vrm:dispose:resolved',
                'after:vrm:dispose',
                'event:unmounted:vrm',
            ]);

            // (c) Async rejection: onAfterAdapterUnmount fires ONLY AFTER rejection, and a throwing hook must never mask the real rejection.
            const rejEvents = [];
            const rejDef = createDeferred();
            const origMmd = host.getAdapter('mmd');
            host.registerAdapter(Object.assign({}, origMmd, {
                unmount() {
                    rejEvents.push('mmd:async:start');
                    return rejDef.promise;
                },
            }));
            const pRej = host.unmountOthers('pngtuber', 'switch', {
                onBeforeAdapterUnmount(kind) {
                    if (kind === 'mmd') rejEvents.push('before:mmd');
                },
                onAfterAdapterUnmount(kind) {
                    if (kind === 'mmd') {
                        rejEvents.push('after:mmd');
                        throw new Error('async-after-hook-noise');
                    }
                },
            });
            assert.deepEqual(rejEvents, ['before:mmd', 'mmd:async:start'], '22I-4c: onAfterAdapterUnmount must NOT fire before async unmount rejects');
            rejDef.reject(new Error('mmd-async-reject-boom'));
            await assert.rejects(pRej, /mmd-async-reject-boom/);
            assert.deepEqual(rejEvents, ['before:mmd', 'mmd:async:start', 'after:mmd'], '22I-4c: onAfterAdapterUnmount must fire after rejection without masking error');
        } finally {
            h4.cleanup();
        }
    }
});

// 22J: Independent named regression suites for unmount error propagation, supersession, hot-switch rollback, and prepareOnly retirement.
test('22J-1: unmountOthers continues across sync/async errors, preserves activeKind/activeMeta on failure, and recovers VRM', async () => {
    // 22J-1: unmountOthers must finish unmounting ALL remaining adapters when an earlier adapter
    // throws synchronously or rejects asynchronously, skipping finalizeItem only for failed adapters
    // while throwing/rejecting with the first error at the end (and honoring stale preemption).
    const win = makeEventBusWindow();
    const doc = makeFakeDocument();
    const host = createAvatarRuntimeHost({ window: win, document: doc });
    const log = [];
    const unmountedEvents = [];
    const switchErrors = [];
    host.subscribe((ev) => {
        if (ev.type === 'unmounted') unmountedEvents.push(ev.kind);
        if (ev.type === 'switch-error') switchErrors.push({ phase: ev.phase, msg: ev.error?.message });
    });

    let live2dMounted = true;
    let vrmMounted = true;
    let mmdMounted = true;
    const live2dErr = new Error('live2d-sync-unmount-boom');
    const vrmErr = new Error('vrm-async-unmount-boom');

    host.registerAdapter(makeValidAdapter('live2d', {
        isMounted: () => live2dMounted,
        unmount() {
            log.push('unmount:live2d');
            throw live2dErr;
        },
    }));
    host.registerAdapter(makeValidAdapter('vrm', {
        isMounted: () => vrmMounted,
        unmount() {
            log.push('unmount:vrm');
            return Promise.reject(vrmErr);
        },
    }));
    host.registerAdapter(makeValidAdapter('mmd', {
        isMounted: () => mmdMounted,
        unmount() {
            log.push('unmount:mmd');
            mmdMounted = false;
        },
    }));
    let pngMounted = false;
    host.registerAdapter(makeValidAdapter('pngtuber', {
        isMounted: () => pngMounted,
        mount() {
            log.push('mount:pngtuber');
            pngMounted = true;
            return { mounted: true };
        },
    }));

    host.markActive('live2d', { source: '22j-1-initial-live2d' });
    const metaBefore = host.getActiveMeta();
    assert.ok(metaBefore && metaBefore.source === '22j-1-initial-live2d', '22J-1: initial activeMeta must be populated');
    await assert.rejects(
        host.activate({ kind: 'pngtuber', source: '22j-1-sync-then-async-error' }),
        (err) => err === live2dErr
    );
    assert.deepEqual(log, ['unmount:live2d', 'unmount:vrm', 'unmount:mmd'], '22J-1: all remaining adapters must be visited in canonical order even after sync & async unmount errors, and target must not mount');
    assert.equal(mmdMounted, false, '22J-1: trailing adapter after failing adapters must still be unmounted');
    assert.deepEqual(unmountedEvents, ['mmd'], '22J-1: only succeeded adapter emits unmounted; failed adapters skip finalizeItem');
    assert.equal(host.getActiveKind(), 'live2d', '22J-1: failed active adapter must not falsely clear activeKind');
    assert.deepEqual(host.getActiveMeta(), metaBefore, '22J-1: failed active adapter must preserve activeMeta as well as activeKind');
    assert.deepEqual(switchErrors, [{ phase: 'unmount', msg: 'live2d-sync-unmount-boom' }]);

    // Also verify async rejection in the middle continues to trailing sync adapter AND preserves hook pairing.
    log.length = 0;
    unmountedEvents.length = 0;
    const hookLog = [];
    mmdMounted = true;
    host.registerAdapter(makeValidAdapter('live2d', {
        isMounted: () => false,
        unmount() { log.push('unmount:live2d-ok'); },
    }));
    const midDef = createDeferred();
    host.registerAdapter(makeValidAdapter('vrm', {
        isMounted: () => true,
        unmount() {
            log.push('unmount:vrm-async');
            return midDef.promise;
        },
    }));
    host.registerAdapter(makeValidAdapter('mmd', {
        isMounted: () => mmdMounted,
        unmount() {
            log.push('unmount:mmd-after-async-reject');
            mmdMounted = false;
        },
    }));
    const pMid = host.unmountOthers('pngtuber', 'switch', {
        onBeforeAdapterUnmount(k) { hookLog.push(`before:${k}`); },
        onAfterAdapterUnmount(k) { hookLog.push(`after:${k}`); },
    });
    midDef.reject(new Error('mid-async-boom'));
    await assert.rejects(pMid, /mid-async-boom/);
    assert.deepEqual(log, ['unmount:live2d-ok', 'unmount:vrm-async', 'unmount:mmd-after-async-reject']);
    assert.deepEqual(hookLog, ['before:live2d', 'after:live2d', 'before:vrm', 'after:vrm', 'before:mmd', 'after:mmd']);
    assert.equal(mmdMounted, false);
    assert.deepEqual(unmountedEvents, ['mmd']);

    // Verify falsy thrown error (e.g. '') still rejects at end of unmountOthers after unmounting trailing adapter.
    mmdMounted = true;
    host.registerAdapter(makeValidAdapter('vrm', {
        isMounted: () => true,
        unmount() { throw ''; },
    }));
    await assert.rejects(
        Promise.resolve().then(() => host.unmountOthers('pngtuber', 'switch')),
        (err) => err === ''
    );
    assert.equal(mmdMounted, false, '22J-1: falsy throw must still unmount trailing adapters and rethrow');

    // Verify real pngtuber-core.js preHide recovers VRM even when an earlier canonical adapter (live2d) throws BEFORE vrm runs!
    const hOrder = createProductionVmHarness({
        scripts: [
            'static/avatar/avatar-runtime-host.js',
            'static/pngtuber-core.js',
            'static/live2d/live2d-core.js',
            'static/live2d/live2d-init.js',
            'static/vrm/vrm-init.js',
        ],
        winExtra: {
            appState: { isSwitchingCatgirl: false },
            nekoYuiGuideSuppressFloatingToolbar: false,
        },
    });
    try {
        const { win: wO, doc: dO } = hOrder;
        const hostO = wO.AvatarRuntimeHost;
        const origVrmModel = { url: '/user_vrm/order.vrm', vrm: { scene: {} } };
        let vrmPause = 0;
        let vrmResume = 0;
        let vrmRetire = 0;
        wO.live2dManager.currentModel = { name: 'err-l2d' };
        wO.live2dManager.removeModel = () => { throw new Error('live2d-before-vrm-boom'); };
        wO.vrmManager = {
            _isDisposed: false,
            _activeLoadToken: 1,
            _goodbyeClicked: false,
            _isInReturnState: false,
            currentModel: origVrmModel,
            renderer: { domElement: { style: { display: 'block' } } },
            pauseRendering() { vrmPause += 1; },
            resumeRendering() { vrmResume += 1; },
            cleanupUI() { dO._elements.delete('vrm-floating-buttons'); },
            setupFloatingButtons() {},
            retireAfterNonVrmCommit() { vrmRetire += 1; this.currentModel = null; },
        };
        const vrmC = dO.getElementById('vrm-container');
        vrmC.style.display = 'block';
        vrmC.classList.remove('hidden');
        hostO.markActive('vrm');
        const pngMgrO = new wO.PNGTuberManager();
        wO.pngtuberManager = pngMgrO;
        await assert.rejects(wO.loadPNGTuberAvatar({ idle_image: '/o.png' }), /live2d-before-vrm-boom/);
        assert.equal(vrmPause, 1, '22J-1 order: vrm after failing live2d still ran switch-pending-commit unmount');
        assert.equal(vrmRetire, 0, '22J-1 order: VRM must NOT be retired when preHide fails');
        assert.equal(vrmResume, 1, '22J-1 order: VRM must be cleanly restored via synced token hook');
        assert.equal(vrmC.style.display, 'block');
        assert.equal(hostO.getActiveKind(), 'vrm');
    } finally {
        hOrder.cleanup();
    }
});

test('22J-2: static/js/index.js tutorial-skip branch catches sync unmountOthers throws and calls deactivate(pngtuber, tutorial-skip)', async () => {
    const indexJsSrc = fs.readFileSync(path.join(REPO_ROOT, 'static', 'js', 'index.js'), 'utf8');
    const skipStart = indexJsSrc.indexOf('if (shouldSkipPngtuberBoot) {');
    assert.notEqual(skipStart, -1, '22J-2: shouldSkipPngtuberBoot branch must exist in static/js/index.js');
    let depth = 0;
    let skipEnd = -1;
    for (let i = indexJsSrc.indexOf('{', skipStart); i < indexJsSrc.length; i += 1) {
        if (indexJsSrc[i] === '{') depth += 1;
        else if (indexJsSrc[i] === '}') {
            depth -= 1;
            if (depth === 0) { skipEnd = i + 1; break; }
        }
    }
    assert.ok(skipEnd > skipStart, '22J-2: must slice full shouldSkipPngtuberBoot block');
    const skipBlock = indexJsSrc.slice(skipStart, skipEnd);
    const pngC = makeFakeElement('pngtuber-container');
    pngC.style.display = 'block';
    const warns = [];
    const deactivateCalls = [];
    const ctx = {
        shouldSkipPngtuberBoot: true,
        avatarHost: {
            unmountOthers() { throw new Error('sync-tutorial-skip-boom'); },
            getActiveKind() { return 'pngtuber'; },
            deactivate(kind, reason) {
                deactivateCalls.push([kind, reason]);
                return Promise.resolve(true);
            },
        },
        document: { getElementById: (id) => (id === 'pngtuber-container' ? pngC : null) },
        console: { log() {}, warn: (...args) => warns.push(args.join(' ')) },
        Promise,
    };
    assert.doesNotThrow(() => {
        vm.runInNewContext(skipBlock, ctx);
    }, '22J-2: synchronous unmountOthers() throw must not escape tutorial-skip branch');
    assert.deepEqual(
        deactivateCalls,
        [['pngtuber', 'tutorial-skip']],
        '22J-2: deactivate must be called with (pngtuber, tutorial-skip) after sync unmountOthers throw'
    );
    assert.equal(pngC.style.display, 'none', '22J-2: #pngtuber-container must still hide after sync unmountOthers throw');
    assert.equal(pngC.classList.contains('hidden'), true);
    assert.ok(warns.some((w) => w.includes('教程跳过清理失败')), '22J-2: sync throw must be warned');
});

test('22J-3: four-way adapter mount supersession by direct manager load resolves stale without tearing down winner', async () => {
            // (a) VRM: host.activate(A) superseded by direct vrmManager.loadModel(C), then A rejects.
            const hVrm = createProductionVmHarness({
                scripts: ['static/avatar/avatar-runtime-host.js', 'static/vrm/vrm-init.js'],
                winExtra: {
                    VRMCore: function MockVRMCore() {},
                    vrmModuleLoaded: true,
                    THREE: {},
                },
            });
            try {
                const { win, doc } = hVrm;
                const host = win.AvatarRuntimeHost;
                const loadADef = createDeferred();
                const modelC = { url: '/user_vrm/C.vrm', vrm: { scene: {} } };
                let retireCalls = 0;
                const mgr = {
                    _isDisposed: false,
                    _isInitialized: true,
                    _activeLoadToken: 0,
                    scene: {},
                    camera: {},
                    renderer: {},
                    currentModel: null,
                    loadModel(url) {
                        this._activeLoadToken += 1;
                        if (url.includes('A.vrm')) return loadADef.promise;
                        this.currentModel = modelC;
                        return Promise.resolve(modelC);
                    },
                    resumeRendering() {},
                    pauseRendering() {},
                    cleanupUI() {},
                    retireAfterNonVrmCommit() {
                        retireCalls += 1;
                        this.currentModel = null;
                    },
                };
                win.vrmManager = mgr;
                win.VRMManager = function MockVRMManager() { return mgr; };
                const switchErrors = [];
                host.subscribe((ev) => {
                    if (ev.type === 'switch-error') switchErrors.push(ev);
                });

                const pA = host.activate({ kind: 'vrm', modelPath: '/user_vrm/A.vrm', forceUnmountOthers: false });
                await new Promise((r) => setImmediate(r));
                assert.equal(mgr._activeLoadToken, 1);

                // Direct loadModel(C) supersedes A and mounts C.
                await mgr.loadModel('/user_vrm/C.vrm');
                assert.equal(mgr._activeLoadToken, 2);
                assert.equal(mgr.currentModel, modelC);

                // Superseded load A now rejects with a network error -> MUST return stale and NOT retire C!
                loadADef.reject(new Error('VRM A network error'));
                const resA = await pA;
                assert.equal(resA.ok, false);
                assert.equal(resA.stale, true, '22J-3a: superseded VRM rejection must resolve as stale');
                assert.equal(retireCalls, 0, '22J-3a: superseded VRM rejection must NOT retire mounted C');
                assert.equal(mgr.currentModel, modelC, '22J-3a: mounted C currentModel must remain intact');
                assert.equal(doc.getElementById('vrm-container').style.display, 'block');
                assert.equal(switchErrors.length, 0);

                // Non-superseded VRM rejection MUST still reject and emit switch-error.
                const loadErrDef = createDeferred();
                mgr.loadModel = function loadFail() {
                    this._activeLoadToken += 1;
                    return loadErrDef.promise;
                };
                const pFail = host.activate({ kind: 'vrm', modelPath: '/user_vrm/fail.vrm', forceUnmountOthers: false });
                await new Promise((r) => setImmediate(r));
                loadErrDef.reject(new Error('VRM real failure'));
                await assert.rejects(pFail, /VRM real failure/);
                assert.equal(switchErrors.length, 1);
            } finally {
                hVrm.cleanup();
            }

            // (b) MMD: host.activate(A) superseded by direct mmdManager.loadModel(C), then A rejects.
            const hMmd = createProductionVmHarness({
                scripts: ['static/avatar/avatar-runtime-host.js', 'static/mmd/mmd-init.js'],
                winExtra: {
                    mmdModuleLoaded: true,
                },
            });
            try {
                const { win, doc, sandbox } = hMmd;
                const host = win.AvatarRuntimeHost;
                const loadADef = createDeferred();
                const modelC = { url: '/user_mmd/C.pmx', mesh: {} };
                let pauseCalls = 0;
                const mgr = {
                    _isDisposed: false,
                    _shouldRender: true,
                    _activeLoadToken: 0,
                    currentModel: null,
                    loadModel(url) {
                        this._activeLoadToken += 1;
                        if (url.includes('A.pmx')) return loadADef.promise;
                        this.currentModel = modelC;
                        return Promise.resolve(modelC);
                    },
                    resumeRendering() {},
                    pauseRendering() { pauseCalls += 1; this._shouldRender = false; },
                    cleanupUI() {},
                };
                win.mmdManager = mgr;
                const switchErrors = [];
                host.subscribe((ev) => {
                    if (ev.type === 'switch-error') switchErrors.push(ev);
                });

                const pA = host.activate({ kind: 'mmd', modelPath: '/user_mmd/A.pmx', forceUnmountOthers: false });
                await new Promise((r) => setImmediate(r));
                assert.equal(mgr._activeLoadToken, 1);

                await mgr.loadModel('/user_mmd/C.pmx');
                assert.equal(mgr._activeLoadToken, 2);

                loadADef.reject(new Error('MMD A network error'));
                const resA = await pA;
                assert.equal(resA.ok, false);
                assert.equal(resA.stale, true, '22J-3b: superseded MMD rejection must resolve as stale');
                assert.equal(pauseCalls, 0, '22J-3b: superseded MMD rejection must NOT unmount mounted C');
                assert.equal(mgr.currentModel, modelC);
                assert.equal(doc.getElementById('mmd-container').style.display, 'block');
                assert.equal(switchErrors.length, 0);

                // Non-superseded MMD rejection must still propagate.
                const loadErrDef = createDeferred();
                mgr.loadModel = function loadFail() {
                    this._activeLoadToken += 1;
                    return loadErrDef.promise;
                };
                const pFail = host.activate({ kind: 'mmd', modelPath: '/user_mmd/fail.pmx', forceUnmountOthers: false });
                await new Promise((r) => setImmediate(r));
                loadErrDef.reject(new Error('MMD real failure'));
                await assert.rejects(pFail, /MMD real failure/);
                assert.equal(switchErrors.length, 1);

                // (b-init) P1-2: REAL initMMDModel() path (window.mmdManager === null):
                // 1) manager.init() failure MUST dispose/clear window.mmdManager, reject, and emit switch-error (NOT resolve stale).
                // 2) Concurrent external replacement of window.mmdManager before init() rejects MUST resolve stale, emit 0 switch-error, and leave new manager intact.
                let initBehavior = 'throw';
                let createdManagers = [];
                win.fetchMMDConfig = async () => true;
                sandbox.MMDManager = win.MMDManager = function MockMMDManager() {
                    this._isDisposed = false;
                    this.disposeCalls = 0;
                    this.dispose = () => {
                        this.disposeCalls += 1;
                        this._isDisposed = true;
                    };
                    this.init = () => {
                        if (initBehavior === 'throw') {
                            return Promise.reject(new Error('WebGL context creation failed'));
                        }
                        return initBehavior;
                    };
                    createdManagers.push(this);
                };
                win.mmdManager = null;
                switchErrors.length = 0;
                await assert.rejects(
                    host.activate({ kind: 'mmd', modelPath: '/user_mmd/webgl-fail.pmx', forceUnmountOthers: false }),
                    /WebGL context creation failed/,
                    '22J-3b (P1-2): real initMMDModel() failure must reject instead of returning stale'
                );
                assert.equal(switchErrors.length, 1, '22J-3b (P1-2): real initMMDModel() failure must emit switch-error');
                assert.equal(win.mmdManager, null, '22J-3b (P1-2): failed initMMDModel() must clear broken window.mmdManager');
                assert.equal(createdManagers[0]._isDisposed, true, '22J-3b (P1-2): failed manager must be marked disposed');
                assert.equal(createdManagers[0].disposeCalls, 1, '22J-3b (P1-2): failed manager must be disposed');

                // External concurrent replacement during initMMDModel() -> must resolve stale without touching mgr2.
                const initDef = createDeferred();
                initBehavior = initDef.promise;
                createdManagers = [];
                switchErrors.length = 0;
                const pInitReplaced = host.activate({ kind: 'mmd', modelPath: '/user_mmd/raced.pmx', forceUnmountOthers: false });
                await new Promise((r) => setImmediate(r));
                assert.equal(createdManagers.length, 1);
                const externalMgr2 = {
                    _isDisposed: false,
                    _shouldRender: true,
                    currentModel: modelC,
                    disposeCalls: 0,
                    dispose() { this.disposeCalls += 1; this._isDisposed = true; },
                };
                win.mmdManager = externalMgr2;
                initDef.reject(new Error('old init failed after external replacement'));
                const resReplaced = await pInitReplaced;
                assert.equal(resReplaced.ok, false);
                assert.equal(resReplaced.stale, true, '22J-3b (P1-2): externally replaced initMMDModel() rejection must resolve stale');
                assert.equal(switchErrors.length, 0, '22J-3b (P1-2): externally replaced initMMDModel() must emit 0 switch-error');
                assert.equal(win.mmdManager, externalMgr2, '22J-3b (P1-2): external replacement manager must stay intact');
                assert.equal(externalMgr2.disposeCalls, 0);
                assert.equal(createdManagers[0]._isDisposed, true);
            } finally {
                hMmd.cleanup();
            }

            // (c) Live2D: host.activate(A) superseded by direct live2dManager.loadModel(C), then A rejects.
            const hL2d = createProductionVmHarness({
                scripts: [
                    'static/avatar/avatar-runtime-host.js',
                    'static/live2d/live2d-core.js',
                    'static/live2d/live2d-init.js',
                ],
            });
            try {
                const { win, doc } = hL2d;
                const host = win.AvatarRuntimeHost;
                const loadADef = createDeferred();
                const modelC = { name: 'C', destroyed: false };
                let removeCalls = 0;
                const mgr = win.live2dManager;
                mgr._activeLoadToken = 0;
                mgr._isLoadingModel = false;
                mgr.ensurePIXIReady = async () => {};
                mgr.loadModel = function mockLoad(pathArg) {
                    this._activeLoadToken += 1;
                    if (String(pathArg).includes('A.model3.json')) return loadADef.promise;
                    this.currentModel = modelC;
                    return Promise.resolve(modelC);
                };
                mgr.removeModel = async () => { removeCalls += 1; mgr.currentModel = null; };
                mgr.pauseRendering = () => {};
                mgr.resumeRendering = () => {};
                mgr.cleanupUI = () => {};
                const switchErrors = [];
                host.subscribe((ev) => {
                    if (ev.type === 'switch-error') switchErrors.push(ev);
                });

                const pA = host.activate({ kind: 'live2d', modelPath: '/A.model3.json', forceUnmountOthers: false });
                await new Promise((r) => setImmediate(r));
                assert.equal(mgr._activeLoadToken, 1);

                await mgr.loadModel('/C.model3.json');
                assert.equal(mgr._activeLoadToken, 2);

                loadADef.reject(new Error('Live2D A network error'));
                const resA = await pA;
                assert.equal(resA.ok, false);
                assert.equal(resA.stale, true, '22J-3c: superseded Live2D rejection must resolve as stale');
                assert.equal(removeCalls, 0, '22J-3c: superseded Live2D rejection must NOT remove mounted C');
                assert.equal(mgr.currentModel, modelC);
                assert.equal(doc.getElementById('live2d-container').style.display, 'block');
                assert.equal(switchErrors.length, 0);

                // Non-superseded Live2D rejection must still propagate.
                const loadErrDef = createDeferred();
                mgr.loadModel = function loadFail() {
                    this._activeLoadToken += 1;
                    return loadErrDef.promise;
                };
                const pFail = host.activate({ kind: 'live2d', modelPath: '/fail.model3.json', forceUnmountOthers: false });
                await new Promise((r) => setImmediate(r));
                loadErrDef.reject(new Error('Live2D real failure'));
                await assert.rejects(pFail, /Live2D real failure/);
                assert.equal(switchErrors.length, 1);
            } finally {
                hL2d.cleanup();
            }

            // (d) PNGTuber: host.activate(A) superseded by direct loadPNGTuberAvatar(C), then A rejects.
            const hPng = createProductionVmHarness({
                scripts: ['static/avatar/avatar-runtime-host.js', 'static/pngtuber-core.js'],
                winExtra: {
                    appState: { isSwitchingCatgirl: false },
                },
            });
            try {
                const { win, doc } = hPng;
                const host = win.AvatarRuntimeHost;
                const loadADef = createDeferred();
                const pngC = doc.getElementById('pngtuber-container');
                let hideCalls = 0;
                const pngMgr = new win.PNGTuberManager();
                win.pngtuberManager = pngMgr;
                pngMgr.load = (cfg) => {
                    if (cfg && cfg.idle_image === '/A.png') return loadADef.promise;
                    pngMgr.image = { src: cfg.idle_image, getAttribute: (k) => (k === 'src' ? cfg.idle_image : null) };
                    return Promise.resolve(true);
                };
                pngMgr.show = () => {
                    pngC.style.display = 'block';
                    pngC.classList.remove('hidden');
                    pngMgr._reviewedHidden = false;
                };
                pngMgr.hide = () => {
                    hideCalls += 1;
                    pngC.style.display = 'none';
                    pngC.classList.add('hidden');
                    pngMgr._reviewedHidden = true;
                };
                const switchErrors = [];
                host.subscribe((ev) => {
                    if (ev.type === 'switch-error') switchErrors.push(ev);
                });

                const pA = host.activate({ kind: 'pngtuber', config: { idle_image: '/A.png' }, forceUnmountOthers: false });
                await new Promise((r) => setImmediate(r));

                await win.loadPNGTuberAvatar({ idle_image: '/C.png' });
                assert.equal(pngC.style.display, 'block');
                assert.equal(hideCalls, 0);

                loadADef.reject(new Error('PNGTuber A network error'));
                const resA = await pA;
                assert.equal(resA.ok, false);
                assert.equal(resA.stale, true, '22J-3d: superseded PNGTuber rejection must resolve as stale');
                assert.equal(hideCalls, 0, '22J-3d: superseded PNGTuber rejection must NOT hide mounted C');
                assert.equal(pngC.style.display, 'block');
                assert.equal(switchErrors.length, 0);

                // Non-superseded PNGTuber rejection must still propagate.
                const loadErrDef = createDeferred();
                pngMgr.load = () => loadErrDef.promise;
                const pFail = host.activate({ kind: 'pngtuber', config: { idle_image: '/fail.png' }, forceUnmountOthers: false });
                await new Promise((r) => setImmediate(r));
                loadErrDef.reject(new Error('PNGTuber real failure'));
                await assert.rejects(pFail, /PNGTuber real failure/);
                assert.equal(switchErrors.length, 1);
            } finally {
                hPng.cleanup();
            }
});

test('22J-4: VRM->PNGTuber hot-reload rollback restores config before real vrm-ui-buttons guard and hides leaked provisional PNGTuber', async () => {
            function MockVRMManagerForButtons() {
                this._uiWindowHandlers = [];
                this._floatingButtons = {};
            }
            const hBtn = createProductionVmHarness({
                scripts: [
                    'static/avatar/avatar-runtime-host.js',
                    'static/pngtuber-core.js',
                    'static/vrm/vrm-init.js',
                    'static/vrm/vrm-ui-buttons.js',
                ],
                winExtra: {
                    appState: { isSwitchingCatgirl: false, _switchAttemptCounter: 1 },
                    lanlan_config: { lanlan_name: 'Alice', model_type: 'pngtuber', live3d_sub_type: '' },
                    vrmModel: '',
                    _modelReloadInFlight: true,
                    nekoYuiGuideSuppressFloatingToolbar: false,
                    isMobileWidth: () => false,
                },
                sandboxExtra: {
                    VRMManager: MockVRMManagerForButtons,
                    AvatarButtonMixin: {
                        apply(proto, prefix, opts) {
                            proto._avatarPrefix = prefix;
                            proto._avatarButtonOptions = opts;
                        },
                    },
                },
            });
            try {
                const { win, doc } = hBtn;
                const host = win.AvatarRuntimeHost;
                const origBodyAppend = doc.body.appendChild.bind(doc.body);
                doc.body.appendChild = (el) => {
                    if (el && el.id) doc._elements.set(el.id, el);
                    return origBodyAppend(el);
                };

                const origVrmModel = { url: '/user_vrm/hot_reload.vrm', vrm: { scene: {} } };
                let vrmResume = 0;
                let vrmRetire = 0;
                const vrmMgr = new MockVRMManagerForButtons();
                Object.assign(vrmMgr, {
                    _isDisposed: false,
                    _activeLoadToken: 1,
                    _goodbyeClicked: false,
                    _isInReturnState: false,
                    currentModel: origVrmModel,
                    renderer: { domElement: { style: { display: 'block' } } },
                    pauseRendering() {},
                    resumeRendering() { vrmResume += 1; },
                    cleanupUI() {
                        doc._elements.delete('vrm-floating-buttons');
                        doc._elements.delete('vrm-lock-icon');
                    },
                    setupFloatingButtonsBase() {
                        const bc = makeFakeElement('vrm-floating-buttons');
                        doc.body.appendChild(bc);
                        return bc;
                    },
                    syncResponsiveButtonVisibility() {},
                    getDefaultButtonConfigs() { return []; },
                    createReturnButton() { return makeFakeElement('vrm-return-button-container'); },
                    _addReturnButtonBreathingAnimation() {},
                    _startUIUpdateLoop() {},
                    _syncButtonStatesWithGlobalState() {},
                    retireAfterNonVrmCommit() { vrmRetire += 1; this.currentModel = null; },
                });
                win.vrmManager = vrmMgr;
                const vrmC = doc.getElementById('vrm-container');
                vrmC.style.display = 'block';
                vrmC.classList.remove('hidden');
                host.markActive('vrm');

                // (a) Hot reload where pngtuberManager.load() returns false:
                const pngMgr = new win.PNGTuberManager();
                win.pngtuberManager = pngMgr;
                pngMgr.load = async () => false;
                await assert.rejects(
                    win.loadPNGTuberAvatar({ idle_image: '/broken.png' }),
                    /PNGTuber model load failed/,
                    '22J-4a: hot reload load()===false after VRM rollback must throw so outer reload catches & rolls back'
                );
                assert.equal(vrmRetire, 0, '22J-4a: VRM must not be retired');
                assert.equal(vrmResume, 1, '22J-4a: VRM rendering must resume');
                assert.equal(vrmC.style.display, 'block', '22J-4a: #vrm-container must be restored visible');
                assert.equal(win.lanlan_config.model_type, 'vrm', '22J-4a: lanlan_config.model_type must be restored before setupFloatingButtons');
                assert.equal(win.vrmModel, '/user_vrm/hot_reload.vrm', '22J-4a: window.vrmModel must be restored');
                assert.ok(doc.getElementById('vrm-floating-buttons'), '22J-4a: REAL vrm-ui-buttons.js guard must allow #vrm-floating-buttons creation');
                assert.ok(doc.getElementById('vrm-lock-icon'), '22J-4a: REAL vrm-ui-buttons.js must create #vrm-lock-icon');
                assert.equal(host.getActiveKind(), 'vrm');

                // (b) Hot reload where pngtuberManager.load() throws (again with pre-written model_type='pngtuber'):
                win.lanlan_config.model_type = 'pngtuber';
                win.vrmModel = '';
                pngMgr.load = async () => { throw new Error('pngtuber-network-boom'); };
                await assert.rejects(
                    win.loadPNGTuberAvatar({ idle_image: '/throw.png' }),
                    /pngtuber-network-boom/
                );
                assert.equal(vrmRetire, 0);
                assert.equal(vrmResume, 2);
                assert.equal(win.lanlan_config.model_type, 'vrm');
                assert.ok(doc.getElementById('vrm-floating-buttons'), '22J-4b: REAL vrm-ui-buttons.js must rebuild buttons on throw rollback');
                assert.ok(doc.getElementById('vrm-lock-icon'));
                assert.equal(host.getActiveKind(), 'vrm');

                // (c) P1-4: Post-show unmountConcurrentOthers() failure:
                //     (c1) VRM->PNGTuber restores VRM and hides provisional PNGTuber;
                //     (c2) Non-VRM (Live2D->PNGTuber) direct loadPNGTuberAvatar MUST reject AND hide leaked provisional PNGTuber;
                //     (c3) VRM in _goodbyeClicked state (restorePreservedVrmOnFailure returns false) MUST reject AND hide leaked PNGTuber;
                //     (c4) Negative control: pre-show load() failure with no VRM must NOT hide an already-committed PNGTuber;
                //     (c5) Negative control: superseded post-show throw (loadToken !== pngtuberLoadSequence) must NOT hide newer PNGTuber.
                let pngHideCalls = 0;
                const pngC = doc.getElementById('pngtuber-container');
                pngMgr.load = async () => {
                    pngMgr.image = { src: '/ok.png', getAttribute: (k) => (k === 'src' ? '/ok.png' : null) };
                    return true;
                };
                pngMgr.show = () => {
                    pngC.style.display = 'block';
                    pngC.classList.remove('hidden');
                    pngMgr._reviewedHidden = false;
                };
                pngMgr.hide = () => {
                    pngHideCalls += 1;
                    pngC.style.display = 'none';
                    pngC.classList.add('hidden');
                    pngMgr._reviewedHidden = true;
                };
                let postShowBoomCount = 0;
                let postShowMode = 'reject';
                let postShowDeferred = null;
                const origUnmountOthers = host.unmountOthers.bind(host);
                host.unmountOthers = (exceptKind, reason, opts) => {
                    if (exceptKind === 'pngtuber' && opts && opts.forceAllOthers === false && pngC.style.display === 'block') {
                        if (postShowMode === 'reject') {
                            postShowBoomCount += 1;
                            return Promise.reject(new Error('post-show-unmount-boom'));
                        }
                        if (postShowMode === 'defer-once') {
                            postShowMode = 'pass';
                            postShowDeferred = createDeferred();
                            return postShowDeferred.promise;
                        }
                    }
                    return origUnmountOthers(exceptKind, reason, opts);
                };
                win.lanlan_config.model_type = 'pngtuber';
                await assert.rejects(win.loadPNGTuberAvatar({ idle_image: '/ok.png' }), /post-show-unmount-boom/);
                assert.equal(postShowBoomCount, 1);
                assert.equal(pngHideCalls, 1, '22J-4c1: VRM restored on post-show failure must hide provisional PNGTuber');
                assert.equal(pngC.style.display, 'none');
                assert.equal(vrmC.style.display, 'block');

                // (c2) Live2D->PNGTuber (no VRM): post-show throw rejects to direct caller -> must hide uncommitted provisional PNGTuber!
                const savedVrmMgr = win.vrmManager;
                win.vrmManager = null;
                vrmC.style.display = 'none';
                host.markActive('live2d');
                pngHideCalls = 0;
                await assert.rejects(win.loadPNGTuberAvatar({ idle_image: '/ok.png' }), /post-show-unmount-boom/);
                assert.equal(postShowBoomCount, 2);
                assert.equal(pngHideCalls, 1, '22J-4c2 (P1-4): post-show throw with no VRM must hide leaked provisional PNGTuber');
                assert.equal(pngC.style.display, 'none');

                // (c3) VRM in _goodbyeClicked state (restorePreservedVrmOnFailure returns false): must hide leaked provisional PNGTuber!
                win.vrmManager = savedVrmMgr;
                savedVrmMgr._goodbyeClicked = true;
                vrmC.style.display = 'block';
                vrmC.classList.remove('hidden');
                host.markActive('vrm');
                pngHideCalls = 0;
                await assert.rejects(win.loadPNGTuberAvatar({ idle_image: '/ok.png' }), /post-show-unmount-boom/);
                assert.equal(postShowBoomCount, 3);
                assert.equal(pngHideCalls, 1, '22J-4c3 (P1-4): post-show throw when VRM is in goodbye state must hide leaked PNGTuber');
                assert.equal(pngC.style.display, 'none');
                assert.equal(vrmC.style.display, 'none');
                savedVrmMgr._goodbyeClicked = false;

                // (c4) Negative control: pre-show throw (already-committed PNGTuber on screen, didShowPngtuber===false) must NOT hide committed PNGTuber!
                win.vrmManager = null;
                pngMgr.show();
                host.markActive('pngtuber');
                pngHideCalls = 0;
                pngMgr.load = async () => { throw new Error('pre-show-load-boom'); };
                await assert.rejects(win.loadPNGTuberAvatar({ idle_image: '/broken.png' }), /pre-show-load-boom/);
                assert.equal(pngHideCalls, 0, '22J-4c4: pre-show throw must NOT hide already-committed PNGTuber');
                assert.equal(pngC.style.display, 'block');

                // (c5) Negative control: superseded post-show throw must NOT hide a newer committed PNGTuber!
                pngMgr.load = async (cfg) => {
                    pngMgr.image = { src: cfg.idle_image, getAttribute: (k) => (k === 'src' ? cfg.idle_image : null) };
                    return true;
                };
                pngHideCalls = 0;
                postShowMode = 'defer-once';
                const pOldPostShow = win.loadPNGTuberAvatar({ idle_image: '/old-post-show.png' });
                await new Promise((r) => setImmediate(r));
                await new Promise((r) => setImmediate(r));
                assert.ok(postShowDeferred, '22J-4c5: old load reached post-show unmount');
                const newerResult = {};
                await win.loadPNGTuberAvatar({ idle_image: '/newer-ok.png' }, { resultTarget: newerResult });
                assert.equal(newerResult.mounted, true, '22J-4c5: newer PNGTuber load must commit mounted:true');
                assert.equal(newerResult.stale, false, '22J-4c5: newer PNGTuber load must commit stale:false');
                assert.equal(pngMgr.image?.src, '/newer-ok.png', '22J-4c5: newer PNGTuber image must be active before superseded rejection');
                assert.equal(pngC.style.display, 'block');
                postShowDeferred.reject(new Error('superseded-post-show-boom'));
                await assert.rejects(pOldPostShow, /superseded-post-show-boom/);
                assert.equal(pngHideCalls, 0, '22J-4c5: superseded post-show throw must NOT hide newer committed PNGTuber');
                assert.equal(pngMgr.image?.src, '/newer-ok.png', '22J-4c5: newer PNGTuber image must remain intact');
                assert.equal(pngC.style.display, 'block');
            } finally {
                hBtn.cleanup();
            }
});

test('22J-5: non-switch loadPNGTuberAvatar yields stale on active switch, completed counter-only switch, and concurrent VRM markActive', async () => {
            const hRace = createProductionVmHarness({
                scripts: [
                    'static/avatar/avatar-runtime-host.js',
                    'static/pngtuber-core.js',
                    'static/vrm/vrm-init.js',
                ],
                winExtra: {
                    appState: { isSwitchingCatgirl: false, _switchAttemptCounter: 1 },
                    lanlan_config: { lanlan_name: 'Alice', model_type: 'vrm', live3d_sub_type: '' },
                },
            });
            try {
                const { win, doc } = hRace;
                const host = win.AvatarRuntimeHost;
                const vrmC = doc.getElementById('vrm-container');
                const pngC = doc.getElementById('pngtuber-container');
                vrmC.style.display = 'block';
                vrmC.classList.remove('hidden');

                const origVrm = { url: '/vrm/a.vrm', vrm: { scene: {} } };
                let vrmRetire = 0;
                win.vrmManager = {
                    _isDisposed: false,
                    _activeLoadToken: 1,
                    _goodbyeClicked: false,
                    _isInReturnState: false,
                    currentModel: origVrm,
                    renderer: { domElement: { style: { display: 'block' } } },
                    pauseRendering() {},
                    resumeRendering() {},
                    cleanupUI() {},
                    setupFloatingButtons() {},
                    retireAfterNonVrmCommit() { vrmRetire += 1; this.currentModel = null; },
                };
                host.markActive('vrm');

                // (a1) isSwitchingCatgirl flips true AFTER show() while paused in post-show unmountConcurrentOthers:
                const postShowDef = createDeferred();
                const origUnmount = host.unmountOthers.bind(host);
                let interceptNextPostShow = true;
                host.unmountOthers = (exceptKind, reason, opts) => {
                    if (interceptNextPostShow && exceptKind === 'pngtuber' && pngC.style.display === 'block') {
                        interceptNextPostShow = false;
                        return postShowDef.promise;
                    }
                    return origUnmount(exceptKind, reason, opts);
                };
                const pngMgr = new win.PNGTuberManager();
                win.pngtuberManager = pngMgr;
                let pngHide = 0;
                let pngShow = 0;
                pngMgr.load = async () => {
                    pngMgr.image = { src: '/a.png', getAttribute: (k) => (k === 'src' ? '/a.png' : null) };
                    return true;
                };
                pngMgr.show = () => {
                    pngShow += 1;
                    pngC.style.display = 'block';
                    pngC.classList.remove('hidden');
                    pngMgr._reviewedHidden = false;
                };
                pngMgr.hide = () => {
                    pngHide += 1;
                    pngC.style.display = 'none';
                    pngC.classList.add('hidden');
                    pngMgr._reviewedHidden = true;
                };

                let loadedEventCount = 0;
                win.addEventListener('pngtuber-model-loaded', () => { loadedEventCount += 1; });

                const resA1 = {};
                const pStalePostShow = win.loadPNGTuberAvatar({ idle_image: '/a.png' }, { resultTarget: resA1 });
                await new Promise((r) => setImmediate(r));
                await new Promise((r) => setImmediate(r));
                assert.equal(pngShow, 1, '22J-5a1: PNGTuber reached post-show pause');
                // Catgirl switch starts before PNGTuber commits!
                win.appState.isSwitchingCatgirl = true;
                win.appState._switchAttemptCounter += 1;
                postShowDef.resolve();
                await pStalePostShow;
                assert.equal(resA1.stale, true, '22J-5a1: active catgirl switch must mark stale:true');
                assert.equal(resA1.mounted, false, '22J-5a1: active catgirl switch must mark mounted:false');
                assert.equal(loadedEventCount, 0, '22J-5a1: stale exit must NOT dispatch pngtuber-model-loaded');
                assert.equal(pngHide, 1, '22J-5a1: stale exit after show() must hide uncommitted provisional PNGTuber so it never overlaps _restoreDeferredVrmUi');
                assert.equal(pngC.style.display, 'none');
                assert.equal(vrmRetire, 0, '22J-5a1: stale PNGTuber must NOT retire VRM owned by catgirl switch');

                // (a2) Completed catgirl switch counter-only regression (CodeRabbit pc=4954952720):
                //      isSwitchingCatgirl flips true -> false, lanlan_name & host switchToken stay unchanged,
                //      ONLY _switchAttemptCounter advances -> non-switch load MUST still exit stale!
                win.appState.isSwitchingCatgirl = false;
                vrmC.style.display = 'block';
                vrmC.classList.remove('hidden');
                host.markActive('vrm');
                pngShow = 0;
                pngHide = 0;
                loadedEventCount = 0;
                const postShowDefA2 = createDeferred();
                let interceptA2 = true;
                host.unmountOthers = (exceptKind, reason, opts) => {
                    if (interceptA2 && exceptKind === 'pngtuber' && pngC.style.display === 'block') {
                        interceptA2 = false;
                        return postShowDefA2.promise;
                    }
                    return origUnmount(exceptKind, reason, opts);
                };
                const resA2 = {};
                const pCompletedSwitch = win.loadPNGTuberAvatar({ idle_image: '/a2.png' }, { resultTarget: resA2 });
                await new Promise((r) => setImmediate(r));
                await new Promise((r) => setImmediate(r));
                assert.equal(pngShow, 1, '22J-5a2: reached post-show pause');
                // Simulate a completed round-trip catgirl switch back to the same character without host token change.
                win.appState.isSwitchingCatgirl = true;
                win.appState._switchAttemptCounter += 1;
                win.appState.isSwitchingCatgirl = false;
                postShowDefA2.resolve();
                await pCompletedSwitch;
                assert.equal(resA2.stale, true, '22J-5a2: completed-switch counter bump alone must mark stale:true');
                assert.equal(resA2.mounted, false, '22J-5a2: completed-switch counter bump alone must mark mounted:false');
                assert.equal(loadedEventCount, 0, '22J-5a2: stale completed-switch exit must emit 0 pngtuber-model-loaded events');
                assert.equal(pngHide, 1, '22J-5a2: stale completed-switch exit must hide provisional PNGTuber');
                assert.equal(pngC.style.display, 'none');
                assert.equal(vrmRetire, 0, '22J-5a2: stale completed-switch exit must NOT retire VRM');

                // (b) CodeRabbit R4 Arch #2: direct loadPNGTuberAvatar in flight while concurrent checkAndLoadVRM
                //     mounts a new VRM and calls host.markActive('vrm') -> isHostTokenStillCurrent() invalidates PNGTuber!
                win.appState.isSwitchingCatgirl = false;
                host.unmountOthers = origUnmount;
                const loadDef = createDeferred();
                pngShow = 0;
                pngHide = 0;
                pngMgr.load = () => loadDef.promise;
                const newVrm = { url: '/vrm/new.vrm', vrm: { scene: {} } };
                let newVrmRetire = 0;
                let newVrmPause = 0;

                const pDirectPng = win.loadPNGTuberAvatar({ idle_image: '/slow.png' });
                await new Promise((r) => setImmediate(r));
                // Concurrent checkAndLoadVRM mounts new VRM and advances host switchToken via markActive('vrm').
                win.vrmManager = {
                    _isDisposed: false,
                    _activeLoadToken: 10,
                    currentModel: newVrm,
                    pauseRendering() { newVrmPause += 1; },
                    resumeRendering() {},
                    cleanupUI() {},
                    retireAfterNonVrmCommit() { newVrmRetire += 1; this.currentModel = null; },
                };
                vrmC.style.display = 'block';
                vrmC.classList.remove('hidden');
                host.markActive('vrm', { source: 'vrm-init-concurrent' });

                loadDef.resolve(true);
                await pDirectPng;
                assert.equal(pngShow, 0, '22J-5b: stale direct PNGTuber must NOT show() after host switchToken advanced');
                assert.equal(newVrmRetire, 0, '22J-5b: stale direct PNGTuber must NOT downgrade unmount to switch and retire new VRM');
                assert.equal(newVrmPause, 0, '22J-5b: stale direct PNGTuber must NOT pause concurrent new VRM');
                assert.equal(win.vrmManager.currentModel, newVrm);
                assert.equal(host.getActiveKind(), 'vrm');
            } finally {
                hRace.cleanup();
            }
});

test('22J-6: consecutive hot PNGTuber load after provisional show inherits pending VRM relay and rejects stale relay after host commit', async () => {
            const hRelay = createProductionVmHarness({
                scripts: [
                    'static/avatar/avatar-runtime-host.js',
                    'static/pngtuber-core.js',
                    'static/vrm/vrm-init.js',
                ],
                winExtra: {
                    appState: { isSwitchingCatgirl: false, _switchAttemptCounter: 1 },
                    lanlan_config: { lanlan_name: 'Alice', model_type: 'vrm', live3d_sub_type: '' },
                },
            });
            try {
                const { win, doc } = hRelay;
                const host = win.AvatarRuntimeHost;
                const vrmC = doc.getElementById('vrm-container');
                const pngC = doc.getElementById('pngtuber-container');
                vrmC.style.display = 'block';
                vrmC.classList.remove('hidden');
                const origVrm = { url: '/vrm/relay.vrm', vrm: { scene: {} } };
                let vrmRetire = 0;
                let vrmResume = 0;
                win.vrmManager = {
                    _isDisposed: false,
                    _activeLoadToken: 1,
                    _goodbyeClicked: false,
                    _isInReturnState: false,
                    currentModel: origVrm,
                    renderer: { domElement: { style: { display: 'block' } } },
                    pauseRendering() {},
                    resumeRendering() { vrmResume += 1; },
                    cleanupUI() { doc._elements.delete('vrm-floating-buttons'); },
                    setupFloatingButtons() { doc._elements.set('vrm-floating-buttons', makeFakeElement('vrm-floating-buttons')); },
                    retireAfterNonVrmCommit() { vrmRetire += 1; this.currentModel = null; },
                };
                host.markActive('vrm');

                const l1PostShowDef = createDeferred();
                const origUnmount = host.unmountOthers.bind(host);
                let pauseL1PostShow = true;
                host.unmountOthers = (exceptKind, reason, opts) => {
                    if (pauseL1PostShow && exceptKind === 'pngtuber' && pngC.style.display === 'block') {
                        pauseL1PostShow = false;
                        return l1PostShowDef.promise;
                    }
                    return origUnmount(exceptKind, reason, opts);
                };

                const pngMgr = new win.PNGTuberManager();
                win.pngtuberManager = pngMgr;
                let pngHideCalls = 0;
                pngMgr.load = async (cfg) => {
                    if (cfg && cfg.idle_image === '/l2-fail.png') return false;
                    pngMgr.image = { src: cfg.idle_image, getAttribute: (k) => (k === 'src' ? cfg.idle_image : null) };
                    return true;
                };
                pngMgr.show = () => {
                    pngC.style.display = 'block';
                    pngC.classList.remove('hidden');
                    pngMgr._reviewedHidden = false;
                };
                pngMgr.hide = () => {
                    pngHideCalls += 1;
                    pngC.style.display = 'none';
                    pngC.classList.add('hidden');
                    pngMgr._reviewedHidden = true;
                };

                const pL1 = win.loadPNGTuberAvatar({ idle_image: '/l1-ok.png' });
                await new Promise((r) => setImmediate(r));
                await new Promise((r) => setImmediate(r));
                // Confirm host.getActiveKind() provisionally infers 'pngtuber' because L1 called show() before commit!
                assert.equal(pngC.style.display, 'block');
                assert.equal(host.getActiveKind(), 'pngtuber', '22J-6: provisional DOM makes getActiveKind() infer pngtuber before L1 commits');

                // L2 enters before L1 commits and fails -> MUST inherit relay, NEVER retire VRM, hide L1's provisional PNGTuber, and restore VRM!
                await win.loadPNGTuberAvatar({ idle_image: '/l2-fail.png' });
                l1PostShowDef.resolve();
                await pL1;

                assert.equal(vrmRetire, 0, '22J-6: L2 after L1 provisional show() must inherit relay and NOT retire VRM');
                assert.equal(vrmResume, 1, '22J-6: L2 failure must restore original VRM');
                assert.equal(pngHideCalls, 1, '22J-6: L2 failure must hide L1 provisional PNGTuber');
                assert.equal(pngC.style.display, 'none');
                assert.equal(vrmC.style.display, 'block');
                assert.equal(host.getActiveKind(), 'vrm');

                // Negative control: if host.markActive('pngtuber') actually committed (advancing switchToken),
                // a stale relay record MUST be invalidated and NOT preserve VRM.
                win._nekoPendingHotSwitchVrm = {
                    manager: win.vrmManager,
                    model: origVrm,
                    expectedVrmToken: win.vrmManager._activeLoadToken,
                    expectedHostToken: host.getSwitchToken(),
                    provisionalShown: true,
                    prevVrmConfig: { modelType: 'vrm', live3dSubType: '', vrmModel: '/vrm/relay.vrm' },
                };
                host.markActive('pngtuber', { source: 'real-commit' });
                vrmC.style.display = 'none';
                vrmC.classList.add('hidden');
                vrmResume = 0;
                await win.loadPNGTuberAvatar({ idle_image: '/l2-fail.png' });
                assert.equal(vrmResume, 0, '22J-6 neg: relay must be invalidated after real host switchToken change');
                assert.equal(win._nekoPendingHotSwitchVrm, null);
            } finally {
                hRelay.cleanup();
            }
});

test('22J-7: prepareOnly VRM pending-commit integrates with real initLive2DModel/MMD markActive and rejects spoofed or token-bumped states', async () => {
            const hPending = createProductionVmHarness({
                scripts: [
                    'static/avatar/avatar-runtime-host.js',
                    'static/vrm/vrm-init.js',
                    'static/live2d/live2d-core.js',
                    'static/live2d/live2d-init.js',
                    'static/mmd/mmd-init.js',
                ],
                winExtra: {
                    appState: { isSwitchingCatgirl: false },
                    lanlan_config: { lanlan_name: 'Alice', model_type: 'live2d', live3d_sub_type: '' },
                    LanLan1: {},
                },
            });
            try {
                const { win, doc } = hPending;
                const host = win.AvatarRuntimeHost;
                const vrmAdapter = host.getAdapter('vrm');
                const vrmC = doc.getElementById('vrm-container');
                const live2dC = doc.getElementById('live2d-container');
                vrmC.style.display = 'block';
                vrmC.classList.remove('hidden');

                let ensurePixiCalls = 0;
                let live2dLoadCalls = 0;
                const loadedLive2dModel = { name: 'L2D', destroyed: false };
                const l2dMgr = win.live2dManager;
                l2dMgr._activeLoadToken = 0;
                l2dMgr.ensurePIXIReady = async () => { ensurePixiCalls += 1; };
                l2dMgr.loadUserPreferences = async () => [];
                l2dMgr.loadModel = async () => {
                    live2dLoadCalls += 1;
                    l2dMgr._activeLoadToken += 1;
                    l2dMgr.currentModel = loadedLive2dModel;
                    return loadedLive2dModel;
                };
                l2dMgr.getCurrentModel = () => l2dMgr.currentModel;
                l2dMgr.getEmotionMapping = () => ({});

                const model1 = { url: '/vrm/m1.vrm', vrm: { scene: {} } };
                let retireCount = 0;
                let vrmDisposeCount = 0;
                win.vrmManager = {
                    _isDisposed: false,
                    _activeLoadToken: 1,
                    currentModel: model1,
                    renderer: { dispose() {} },
                    scene: { clear() {} },
                    pauseRendering() {},
                    resumeRendering() {},
                    cleanupUI() {},
                    dispose() {
                        vrmDisposeCount += 1;
                        this._isDisposed = true;
                        this.currentModel = null;
                        this.renderer = null;
                        this.scene = null;
                    },
                    retireAfterNonVrmCommit() { retireCount += 1; this.currentModel = null; },
                };
                host.markActive('vrm');
                assert.equal(vrmAdapter.hasPendingCommit(), false);

                // Step 1: index.js reloadPageConfig prepareOnly:true for live2d preserves VRM pending commit.
                win.cubism4Model = '/live2d/a.model3.json';
                const prepRes = await host.activate({ kind: 'live2d', modelPath: '/live2d/a.model3.json', prepareOnly: true, source: 'page-config' });
                assert.equal(prepRes.ok, true);
                assert.equal(vrmAdapter.hasPendingCommit(), true, '22J-7a: prepareOnly:true must arm vrmAdapter.hasPendingCommit()');
                assert.equal(retireCount, 0, '22J-7a: prepareOnly:true must preserve VRM until Live2D actually commits');
                assert.equal(vrmC.style.display, 'none');
                assert.equal(win.vrmManager.currentModel, model1);

                // Step 2: Run REAL win.initLive2DModel() end-to-end!
                await win.initLive2DModel();
                assert.equal(ensurePixiCalls, 1, '22J-7a (P1-1): REAL initLive2DModel() must pass L591/L762 and call ensurePIXIReady');
                assert.equal(live2dLoadCalls, 1, '22J-7a (P1-1): REAL initLive2DModel() must load Live2D model (no permanent black screen)');
                assert.equal(vrmDisposeCount, 0, '22J-7a (P1-1): pending-commit VRM must skip premature cleanupVRMResources()');
                assert.equal(retireCount, 1, '22J-7a (P1-1): REAL initLive2DModel() markActive(live2d) must retire pending VRM ONCE');
                assert.equal(win.vrmManager.currentModel, null);
                assert.equal(vrmAdapter.hasPendingCommit(), false);
                assert.equal(l2dMgr.currentModel, loadedLive2dModel);
                assert.equal(live2dC.style.display, 'block');
                assert.equal(host.getActiveKind(), 'live2d');

                // Re-calling markActive must NOT double-retire.
                host.markActive('live2d', { source: 'live2d-init-repeat' });
                assert.equal(retireCount, 1);

                // (b1) P1-1 L708->L725 regression: non-pending-commit VRM with visible #vrm-container, currentModel=null,
                //      but alive renderer -> L708 hides #vrm-container before L725; L725 MUST still run cleanupVRMResources()!
                l2dMgr.currentModel = null;
                ensurePixiCalls = 0;
                live2dLoadCalls = 0;
                vrmDisposeCount = 0;
                vrmC.style.display = 'block';
                vrmC.classList.remove('hidden');
                win.vrmManager = {
                    _isDisposed: false,
                    _activeLoadToken: 2,
                    currentModel: null,
                    renderer: { dispose() {} },
                    scene: { clear() {} },
                    dispose() {
                        vrmDisposeCount += 1;
                        this._isDisposed = true;
                        this.renderer = null;
                        this.scene = null;
                    },
                    retireAfterNonVrmCommit() { retireCount += 1; },
                };
                assert.equal(vrmAdapter.hasPendingCommit(), false);
                await win.initLive2DModel();
                assert.equal(vrmDisposeCount, 1, '22J-7b1 (P1-1): non-pending VRM must NOT skip cleanupVRMResources() after L708 hides #vrm-container');
                assert.equal(ensurePixiCalls, 1);
                assert.equal(live2dLoadCalls, 1);

                // (b2) Model-manager style: #vrm-container pre-hidden directly (NO switch-pending-commit), renderer alive ->
                //      hasPendingCommit() === false -> MUST still call cleanupVRMResources()!
                l2dMgr.currentModel = null;
                ensurePixiCalls = 0;
                live2dLoadCalls = 0;
                vrmDisposeCount = 0;
                vrmC.style.display = 'none';
                vrmC.classList.add('hidden');
                win.vrmManager = {
                    _isDisposed: false,
                    _activeLoadToken: 3,
                    currentModel: null,
                    renderer: { dispose() {} },
                    scene: { clear() {} },
                    dispose() {
                        vrmDisposeCount += 1;
                        this._isDisposed = true;
                        this.renderer = null;
                        this.scene = null;
                    },
                    retireAfterNonVrmCommit() { retireCount += 1; },
                };
                assert.equal(vrmAdapter.hasPendingCommit(), false);
                await win.initLive2DModel();
                assert.equal(vrmDisposeCount, 1, '22J-7b2 (P1-1): pre-hidden non-pending VRM must still run cleanupVRMResources()');
                assert.equal(live2dLoadCalls, 1);

                // (b3) Negative control: pre-hidden #vrm-container with live currentModel but NO switch-pending-commit
                //      must NOT spoof isDeferredHiddenVrmForLive2D() (hasPendingCommit() === false).
                l2dMgr.currentModel = null;
                ensurePixiCalls = 0;
                live2dLoadCalls = 0;
                vrmC.style.display = 'none';
                vrmC.classList.add('hidden');
                win.vrmManager = {
                    _isDisposed: false,
                    _activeLoadToken: 4,
                    currentModel: { url: '/vrm/untracked.vrm', vrm: { scene: {} } },
                    pauseRendering() {},
                    resumeRendering() {},
                    cleanupUI() {},
                    retireAfterNonVrmCommit() { retireCount += 1; this.currentModel = null; },
                };
                assert.equal(vrmAdapter.hasPendingCommit(), false);
                await win.initLive2DModel();
                assert.equal(ensurePixiCalls, 0, '22J-7b3: non-pending live VRM must NOT be spoofed as deferred hidden VRM by DOM style');
                assert.equal(live2dLoadCalls, 0);

                // Step 3: Symmetric for MMD prepareOnly -> markActive('mmd'):
                const model2 = { url: '/vrm/m2.vrm', vrm: { scene: {} } };
                win.vrmManager.currentModel = model2;
                vrmC.style.display = 'block';
                vrmC.classList.remove('hidden');
                host.markActive('vrm');
                await host.activate({ kind: 'mmd', prepareOnly: true, source: 'page-config' });
                assert.equal(vrmAdapter.hasPendingCommit(), true);
                assert.equal(retireCount, 1, '22J-7a: mmd prepareOnly must not retire VRM immediately');
                host.markActive('mmd', { source: 'mmd-init' });
                assert.equal(retireCount, 2, '22J-7a: markActive(mmd) must retire pending VRM once');
                assert.equal(vrmAdapter.hasPendingCommit(), false);

                // (c1) Negative control: during isSwitchingCatgirl=true, hasPendingCommit() & retirePendingCommit() MUST skip.
                const model3 = { url: '/vrm/m3.vrm', vrm: { scene: {} } };
                win.vrmManager.currentModel = model3;
                vrmC.style.display = 'block';
                vrmC.classList.remove('hidden');
                host.markActive('vrm');
                await host.activate({ kind: 'live2d', prepareOnly: true, source: 'switch-prepare' });
                win.appState.isSwitchingCatgirl = true;
                assert.equal(vrmAdapter.hasPendingCommit(), false, '22J-7c1: hasPendingCommit must be false during isSwitchingCatgirl');
                host.markActive('live2d', { source: 'during-catgirl-switch' });
                assert.equal(retireCount, 2, '22J-7c1: retirePendingCommit must skip while isSwitchingCatgirl is true');
                assert.equal(win.vrmManager.currentModel, model3);
                win.appState.isSwitchingCatgirl = false;
                assert.equal(vrmAdapter.hasPendingCommit(), true, '22J-7c2: clearing isSwitchingCatgirl must restore hasPendingCommit() to true before token bump');

                // (c2) Negative control: if a direct VRM load bumped _activeLoadToken after switch-pending-commit,
                //      hasPendingCommit() & retirePendingCommit() MUST skip!
                win.vrmManager._activeLoadToken += 1;
                assert.equal(vrmAdapter.hasPendingCommit(), false, '22J-7c2: hasPendingCommit must be false when VRM _activeLoadToken changed');
                host.markActive('live2d', { source: 'after-vrm-token-bump' });
                assert.equal(retireCount, 2, '22J-7c2: retirePendingCommit must skip when VRM _activeLoadToken changed');
                assert.equal(win.vrmManager.currentModel, model3);
            } finally {
                hPending.cleanup();
            }
});

test('22J-8: VRM idle rotation snapshot pauses on switch-pending-commit and restores on rollback unless motion owns playback or model changed', async () => {
            const hIdle = createProductionVmHarness({
                scripts: [
                    'static/avatar/avatar-runtime-host.js',
                    'static/pngtuber-core.js',
                    'static/vrm/vrm-init.js',
                ],
                winExtra: {
                    appState: { isSwitchingCatgirl: false, _switchAttemptCounter: 1 },
                    lanlan_config: { lanlan_name: 'Alice', model_type: 'vrm', live3d_sub_type: '' },
                },
            });
            try {
                const { win, doc, pendingTimeouts } = hIdle;
                const host = win.AvatarRuntimeHost;
                const vrmC = doc.getElementById('vrm-container');
                vrmC.style.display = 'block';
                vrmC.classList.remove('hidden');

                const loopListeners = new Set();
                const origVrm = { url: '/vrm/idle.vrm', vrm: { scene: {} } };
                win.vrmManager = {
                    _isDisposed: false,
                    _activeLoadToken: 1,
                    _goodbyeClicked: false,
                    _isInReturnState: false,
                    currentModel: origVrm,
                    renderer: { domElement: { style: { display: 'block' } } },
                    animation: {
                        vrmaMixer: {
                            addEventListener(ev, fn) { if (ev === 'loop') loopListeners.add(fn); },
                            removeEventListener(ev, fn) { if (ev === 'loop') loopListeners.delete(fn); },
                        },
                    },
                    pauseRendering() {},
                    resumeRendering() {},
                    cleanupUI() {},
                    setupFloatingButtons() {},
                    retireAfterNonVrmCommit() { this.currentModel = null; },
                };
                host.markActive('vrm');

                // Start real idle rotation with 2 URLs -> creates 20000ms timer + mixer loop listener.
                win._startVrmIdleRotation(['/idle/a.vrma', '/idle/b.vrma']);
                const has20sTimer = () => Array.from(pendingTimeouts.values()).some((t) => t.ms === 20000);
                assert.equal(has20sTimer(), true, '22J-8: initial idle rotation must arm 20s timer');
                assert.equal(loopListeners.size, 1, '22J-8: initial idle rotation must attach mixer loop listener');

                // PNGTuber load fails -> unmount('switch-pending-commit') stops timer/listener, then rollback restores them!
                const pngMgr = new win.PNGTuberManager();
                win.pngtuberManager = pngMgr;
                const loadDef = createDeferred();
                pngMgr.load = () => loadDef.promise;

                const pFail = win.loadPNGTuberAvatar({ idle_image: '/fail.png' });
                await new Promise((r) => setImmediate(r));
                // While PNGTuber is loading (VRM paused in switch-pending-commit), rotation must be stopped!
                assert.equal(has20sTimer(), false, '22J-8: timer must be cleared while VRM is paused');
                assert.equal(loopListeners.size, 0, '22J-8: loop listener must be removed while VRM is paused');

                // PNGTuber fails -> rollback restores VRM AND restarts idle rotation!
                loadDef.resolve(false);
                await pFail;
                assert.equal(has20sTimer(), true, '22J-8: rollback must re-arm idle rotation 20s timer');
                assert.equal(loopListeners.size, 1, '22J-8: rollback must re-attach mixer loop listener');

                // Negative control (a): when semantic motion owns playback (__nekoMotionOwnsVrmPlayback === true),
                // _restorePausedVrmIdleRotation must NOT restart rotation!
                const loadDef2 = createDeferred();
                pngMgr.load = () => loadDef2.promise;
                const pFail2 = win.loadPNGTuberAvatar({ idle_image: '/fail2.png' });
                await new Promise((r) => setImmediate(r));
                assert.equal(has20sTimer(), false);
                win.__nekoMotionOwnsVrmPlayback = true;
                loadDef2.resolve(false);
                await pFail2;
                assert.equal(has20sTimer(), false, '22J-8 neg-a: must NOT restart idle rotation when __nekoMotionOwnsVrmPlayback is true');
                assert.equal(loopListeners.size, 0);
                win.__nekoMotionOwnsVrmPlayback = false;

                // Negative control (b): if VRM currentModel changed before restore, old snapshot must NOT restart rotation.
                win._startVrmIdleRotation(['/idle/a.vrma', '/idle/b.vrma']);
                assert.equal(has20sTimer(), true);
                host.getAdapter('vrm').unmount('switch-pending-commit');
                assert.equal(has20sTimer(), false);
                win.vrmManager.currentModel = { url: '/vrm/different.vrm', vrm: { scene: {} } };
                assert.equal(win._restorePausedVrmIdleRotation(win.vrmManager), false, '22J-8 neg-b: model identity mismatch must refuse restore');
                assert.equal(has20sTimer(), false);
            } finally {
                hIdle.cleanup();
            }
});

test('22J-9: real sliced static/js/index.js PNGTuber branch handles stale lexical vrmModel, full config forwarding, consecutive relay, and Pitfalls 1 & 2', async () => {
    const indexJsSrc = readRepoFile('static/js/index.js');
    const sliceStart = indexJsSrc.indexOf('const prevModelType = lanlan_config.model_type;');
    const sliceEnd = indexJsSrc.indexOf('} else {\n                    const live2dC = document.getElementById(\'live2d-container\');', sliceStart);
    assert.ok(sliceStart > 0 && sliceEnd > sliceStart, '22J-9: must locate real static/js/index.js PNGTuber host branch');
    const realIndexPngtuberSnippet = indexJsSrc.slice(sliceStart, sliceEnd) + '\n                }\n            }\n';

    const hIdx = createProductionVmHarness({
        scripts: [
            'static/avatar/avatar-runtime-host.js',
            'static/pngtuber-core.js',
            'static/vrm/vrm-init.js',
            'static/live2d/live2d-core.js',
            'static/live2d/live2d-init.js',
        ],
        winExtra: {
            appState: { isSwitchingCatgirl: false, _switchAttemptCounter: 1 },
            lanlan_config: { lanlan_name: 'Alice', model_type: 'live3d', live3d_sub_type: 'vrm' },
            vrmModel: '/vrm/from-index.vrm',
            cubism4Model: '',
        },
    });
    try {
        const { win, doc, sandbox, pendingTimeouts } = hIdx;
        const host = win.AvatarRuntimeHost;
        const vrmC = doc.getElementById('vrm-container');
        const pngC = doc.getElementById('pngtuber-container');
        const runRealIndexPngtuber = (data, runOpts = {}) => {
            const capturedPromises = [];
            const origActivate = host.activate;
            host.activate = function spyActivate(spec) {
                const p = origActivate.call(this, spec);
                capturedPromises.push(p);
                return p;
            };
            try {
                const fn = vm.runInContext(
                    `(function runIndexPngtuber(data, initialLexicalVrmModel) {\n`
                    + `  const lanlan_config = window.lanlan_config;\n`
                    + `  let cubism4Model = window.cubism4Model || '';\n`
                    + `  let vrmModel = initialLexicalVrmModel !== undefined ? initialLexicalVrmModel : (window.vrmModel || '');\n`
                    + `  const expected = null;\n`
                    + `  const modelPath = data.model_path || '';\n`
                    + realIndexPngtuberSnippet
                    + `})`,
                    sandbox
                );
                fn(data, runOpts.initialLexicalVrmModel);
            } finally {
                host.activate = origActivate;
            }
            assert.equal(capturedPromises.length, 1, '22J-9: real index.js PNGTuber branch must invoke host.activate once');
            return capturedPromises[0];
        };

        let origVrm = { url: '/vrm/from-index.vrm', vrm: { scene: {} } };
        let vrmRetire = 0;
        let vrmResume = 0;
        let vrmButtons = 0;
        const resetVrmMounted = (vrmUrl = '/vrm/from-index.vrm') => {
            vrmRetire = 0;
            vrmResume = 0;
            vrmButtons = 0;
            origVrm = { url: vrmUrl, vrm: { scene: {} } };
            win.lanlan_config.model_type = 'live3d';
            win.lanlan_config.live3d_sub_type = 'vrm';
            win.vrmModel = vrmUrl;
            vrmC.style.display = 'block';
            vrmC.classList.remove('hidden');
            pngC.style.display = 'none';
            pngC.classList.add('hidden');
            win._nekoPendingHotSwitchVrm = null;
            win.vrmManager = {
                _isDisposed: false,
                _activeLoadToken: 1,
                _goodbyeClicked: false,
                _isInReturnState: false,
                currentModel: origVrm,
                renderer: { domElement: { style: { display: 'block' } } },
                pauseRendering() {},
                resumeRendering() { vrmResume += 1; },
                cleanupUI() { doc._elements.delete('vrm-floating-buttons'); },
                setupFloatingButtons() {
                    vrmButtons += 1;
                    doc._elements.set('vrm-floating-buttons', makeFakeElement('vrm-floating-buttons'));
                },
                retireAfterNonVrmCommit() { vrmRetire += 1; this.currentModel = null; },
            };
            host.markActive('vrm');
            win._startVrmIdleRotation(['/idle/1.vrma', '/idle/2.vrma']);
        };
        const has20sTimer = () => Array.from(pendingTimeouts.values()).some((t) => t.ms === 20000);

        const pngMgr = new win.PNGTuberManager();
        win.pngtuberManager = pngMgr;
        let pngHideCalls = 0;
        pngMgr.show = () => {
            pngC.style.display = 'block';
            pngC.classList.remove('hidden');
            pngMgr._reviewedHidden = false;
        };
        pngMgr.hide = () => {
            pngHideCalls += 1;
            pngC.style.display = 'none';
            pngC.classList.add('hidden');
            pngMgr._reviewedHidden = true;
        };

        // (a1) Single VRM -> REAL index.js PNGTuber fails -> forwards full pngtuber config (incl. talking_image)
        //      and restores original VRM & live3d/vrm config.
        resetVrmMounted('/vrm/from-index.vrm');
        assert.equal(has20sTimer(), true);
        const receivedLoadCfgs = [];
        pngMgr.load = async (cfg) => {
            receivedLoadCfgs.push(cfg);
            return false;
        };
        const failResA = await runRealIndexPngtuber({
            model_type: 'pngtuber',
            model_path: '/bad.png',
            pngtuber: { idle_image: '/bad.png', talking_image: '/bad-talk.png' },
        });
        assert.equal(failResA.ok, false);
        assert.equal(failResA.failed, true);
        assert.equal(receivedLoadCfgs.length, 1);
        assert.equal(receivedLoadCfgs[0]?.talking_image, '/bad-talk.png', '22J-9a1: full pngtuber config fields (talking_image) must be forwarded to pngMgr.load');
        assert.equal(vrmRetire, 0, '22J-9a1: failed index.js PNGTuber must NOT retire preserved VRM');
        assert.equal(vrmResume, 1);
        assert.equal(vrmButtons, 1);
        assert.equal(win.lanlan_config.model_type, 'live3d');
        assert.equal(win.lanlan_config.live3d_sub_type, 'vrm');
        assert.equal(win.vrmModel, '/vrm/from-index.vrm');
        assert.equal(vrmC.style.display, 'block');
        assert.equal(has20sTimer(), true);
        assert.equal(host.getActiveKind(), 'vrm');
        assert.equal(host.getLatestRequestedKind(), 'vrm');

        // (a2) Stale lexical vrmModel regression (CodeRabbit pc=4954952665):
        //      After app-character.js switched VRM A -> VRM B, index.js lexical `vrmModel` still holds stale A while
        //      window.vrmManager.currentModel.url & window.vrmModel hold B -> rollback MUST restore B, NOT stale A!
        resetVrmMounted('/vrm/current-b.vrm');
        pngMgr.load = async () => false;
        const failResStaleLex = await runRealIndexPngtuber(
            {
                model_type: 'pngtuber',
                model_path: '/bad-stale-lex.png',
                pngtuber: { idle_image: '/bad-stale-lex.png', talking_image: '/bad-stale-lex-talk.png' },
            },
            { initialLexicalVrmModel: '/vrm/stale-lexical-a.vrm' }
        );
        assert.equal(failResStaleLex.ok, false);
        assert.equal(win.vrmModel, '/vrm/current-b.vrm', '22J-9a2: rollback must prefer live currentModel.url/window.vrmModel over stale lexical vrmModel');

        // (b) P1-3 + CodeRabbit pc=4954952743: Consecutive VRM -> loadPageConfig PNGTuber #1 (in flight) -> #2 (fails):
        //     Verify #2 inherits #1's relay prevVrmConfig (distinct from runtime-mutated currentModel.url) and forwards talking_image!
        resetVrmMounted('/vrm/relay-origin.vrm');
        const load1Def = createDeferred();
        const relayLoadCfgs = [];
        pngMgr.load = (cfg) => {
            relayLoadCfgs.push(cfg);
            if (cfg && cfg.idle_image === '/p1-slow.png') return load1Def.promise;
            return Promise.resolve(false);
        };
        const p1 = runRealIndexPngtuber({
            model_type: 'pngtuber',
            model_path: '/p1-slow.png',
            pngtuber: { idle_image: '/p1-slow.png', talking_image: '/p1-talk.png' },
        });
        await new Promise((r) => setImmediate(r));
        assert.equal(host.getActiveKind(), null, '22J-9b: during #1 in-flight, activeKind is null');
        assert.equal(vrmRetire, 0, '22J-9b: #1 must preserve VRM');
        assert.ok(win._nekoPendingHotSwitchVrm, '22J-9b: #1 must register pending VRM relay');
        // Mutate runtime currentModel.url to prove #2 restores from #1's inherited relay prevVrmConfig, NOT currentModel.url fallback.
        origVrm.url = '/vrm/runtime-resolved-distinct.vrm';

        const p2 = runRealIndexPngtuber({
            model_type: 'pngtuber',
            model_path: '/p2-fail.png',
            pngtuber: { idle_image: '/p2-fail.png', talking_image: '/p2-talk.png' },
        });
        const res2 = await p2;
        load1Def.resolve(true);
        const res1 = await p1;
        assert.equal(res1.stale, true);
        assert.equal(res2.ok, false);
        assert.equal(res2.failed, true);
        assert.equal(relayLoadCfgs[0]?.talking_image, '/p1-talk.png');
        assert.equal(relayLoadCfgs[1]?.talking_image, '/p2-talk.png');
        assert.equal(vrmRetire, 0, '22J-9b (P1-3): consecutive #2 must NOT downgrade to destructive switch and retire VRM');
        assert.equal(vrmResume, 1, '22J-9b (P1-3): consecutive #2 failure must restore VRM');
        assert.equal(vrmButtons, 1, '22J-9b (P1-3): consecutive #2 failure must rebuild VRM buttons');
        assert.equal(win.lanlan_config.model_type, 'live3d', '22J-9b (P1-3): must restore original live3d model_type from #1 relay');
        assert.equal(win.lanlan_config.live3d_sub_type, 'vrm', '22J-9b (P1-3): must restore original vrm live3d_sub_type from #1 relay');
        assert.equal(win.vrmModel, '/vrm/relay-origin.vrm', '22J-9b (P1-3): must restore distinct relay prevVrmConfig.vrmModel (not runtime currentModel.url)');
        assert.equal(vrmC.style.display, 'block');
        assert.equal(has20sTimer(), true, '22J-9b (P1-3): must restore VRM idle rotation');
        assert.equal(host.getActiveKind(), 'vrm');

        // (c) P1-3 Pitfall 2: Consecutive #1 ALREADY called show() (provisionalShown=true, paused in post-show unmount) ->
        //     #2 arrives via REAL index.js (advancing host.switchToken + vrmManager._activeLoadToken) and fails ->
        //     MUST preserve provisionalShown=true on #2's relay AND hide #1's provisional PNGTuber BEFORE restoring VRM (zero overlap, 0 retire)!
        resetVrmMounted('/vrm/from-index.vrm');
        pngHideCalls = 0;
        let pngDisplayWhenVrmResumed = null;
        let pngHideCallsWhenVrmResumed = null;
        const origResumeForC = win.vrmManager.resumeRendering;
        win.vrmManager.resumeRendering = function spyResume() {
            pngDisplayWhenVrmResumed = pngC.style.display;
            pngHideCallsWhenVrmResumed = pngHideCalls;
            return origResumeForC.call(this);
        };
        const postShow1Def = createDeferred();
        const origUnmount = host.unmountOthers.bind(host);
        let pauseFirstPostShow = true;
        host.unmountOthers = (exceptKind, reason, opts) => {
            if (pauseFirstPostShow && exceptKind === 'pngtuber' && opts && opts.forceAllOthers === false && pngC.style.display === 'block') {
                pauseFirstPostShow = false;
                return postShow1Def.promise;
            }
            return origUnmount(exceptKind, reason, opts);
        };
        const p2LoadDef = createDeferred();
        pngMgr.load = async (cfg) => {
            if (cfg && cfg.idle_image === '/p2-pitfall-fail.png') return p2LoadDef.promise;
            pngMgr.image = { src: cfg.idle_image, getAttribute: (k) => (k === 'src' ? cfg.idle_image : null) };
            return true;
        };
        const p1Shown = runRealIndexPngtuber({
            model_type: 'pngtuber',
            model_path: '/p1-shown.png',
            pngtuber: { idle_image: '/p1-shown.png', talking_image: '/p1-shown-talk.png' },
        });
        await new Promise((r) => setImmediate(r));
        await new Promise((r) => setImmediate(r));
        assert.equal(pngC.style.display, 'block', '22J-9c: #1 provisionally showed PNGTuber');
        assert.equal(win._nekoPendingHotSwitchVrm?.provisionalShown, true, '22J-9c: relay records provisionalShown=true');

        const p2AfterShown = runRealIndexPngtuber({
            model_type: 'pngtuber',
            model_path: '/p2-pitfall-fail.png',
            pngtuber: { idle_image: '/p2-pitfall-fail.png', talking_image: '/p2-pitfall-talk.png' },
        });
        await new Promise((r) => setImmediate(r));
        assert.equal(win._nekoPendingHotSwitchVrm?.provisionalShown, true,
            '22J-9c (Pitfall 2): #2 relay must preserve provisionalShown=true across host.activate token bump');
        p2LoadDef.resolve(false);
        const res2Shown = await p2AfterShown;
        assert.equal(pngHideCalls, 1, '22J-9c (Pitfall 2): #2 rollback hides provisional PNGTuber once before #1 even settles');
        postShow1Def.resolve();
        await p1Shown;
        host.unmountOthers = origUnmount;

        assert.equal(res2Shown.ok, false);
        assert.equal(vrmRetire, 0, '22J-9c (Pitfall 2): must NOT retire VRM');
        assert.equal(pngDisplayWhenVrmResumed, 'none',
            '22J-9c (Pitfall 2): #1 provisional PNGTuber must be hidden BEFORE VRM resumes rendering (zero overlap)');
        assert.equal(pngHideCallsWhenVrmResumed, 1,
            '22J-9c (Pitfall 2): restorePreservedVrmOnFailure must hide provisional PNGTuber before resuming VRM');
        assert.equal(pngC.style.display, 'none', '22J-9c (Pitfall 2): provisional PNGTuber must NOT overlap restored VRM');
        assert.equal(vrmC.style.display, 'block', '22J-9c (Pitfall 2): original VRM must be restored');
        assert.equal(win.lanlan_config.model_type, 'live3d');
        assert.equal(win.lanlan_config.live3d_sub_type, 'vrm');
        assert.equal(win.vrmModel, '/vrm/from-index.vrm');
        assert.equal(vrmResume, 1);
        assert.equal(vrmButtons, 1);
        assert.equal(has20sTimer(), true);
        assert.equal(host.getActiveKind(), 'vrm');

        // (d) Consecutive #1 (in flight) -> #2 (succeeds): retires VRM ONCE on commit!
        resetVrmMounted('/vrm/from-index.vrm');
        const load1OkDef = createDeferred();
        pngMgr.load = (cfg) => {
            if (cfg && cfg.idle_image === '/p1-slow2.png') return load1OkDef.promise;
            pngMgr.image = { src: '/p2-good.png', getAttribute: (k) => (k === 'src' ? '/p2-good.png' : null) };
            return Promise.resolve(true);
        };
        const p1Slow = runRealIndexPngtuber({
            model_type: 'pngtuber',
            model_path: '/p1-slow2.png',
            pngtuber: { idle_image: '/p1-slow2.png', talking_image: '/p1-slow2-talk.png' },
        });
        await new Promise((r) => setImmediate(r));
        assert.equal(vrmRetire, 0);
        const p2Good = runRealIndexPngtuber({
            model_type: 'pngtuber',
            model_path: '/p2-good.png',
            pngtuber: { idle_image: '/p2-good.png', talking_image: '/p2-good-talk.png' },
        });
        const res2Good = await p2Good;
        load1OkDef.resolve(true);
        await p1Slow;
        assert.equal(res2Good.ok, true);
        assert.equal(vrmRetire, 1, '22J-9d: consecutive #2 success must retire preserved VRM ONCE on commit');
        assert.equal(win.vrmManager.currentModel, null);
        assert.equal(pngC.style.display, 'block');
        assert.equal(host.getActiveKind(), 'pngtuber');

        // (e) P1-3 Pitfall 1 negative control: VRM -> prepareOnly Live2D -> REAL sliced index.js PNGTuber (fails)
        //     MUST NOT resurrect dormant VRM from prepareOnly Live2D!
        resetVrmMounted('/vrm/from-index.vrm');
        await host.activate({ kind: 'live2d', modelPath: '/live2d/a.model3.json', prepareOnly: true, source: 'page-config' });
        assert.equal(host.getActiveKind(), 'live2d');
        assert.equal(host.getAdapter('vrm').hasPendingCommit(), true);
        assert.equal(vrmRetire, 0);
        pngMgr.load = async () => false;
        const pitfall1Res = await runRealIndexPngtuber({
            model_type: 'pngtuber',
            model_path: '/bad-after-live2d.png',
            pngtuber: { idle_image: '/bad-after-live2d.png', talking_image: '/bad-after-live2d-talk.png' },
        });
        assert.equal(pitfall1Res.ok, false);
        assert.equal(vrmC.style.display, 'none', '22J-9e (Pitfall 1): dormant VRM from prepareOnly Live2D must NOT resurrect');
        assert.equal(vrmResume, 0, '22J-9e (Pitfall 1): must NOT call resumeRendering on dormant VRM');
        assert.equal(vrmButtons, 0, '22J-9e (Pitfall 1): must NOT rebuild VRM buttons');
        assert.notEqual(host.getActiveKind(), 'vrm', '22J-9e (Pitfall 1): host activeKind must NOT revert to vrm');
        assert.equal(vrmRetire, 1, '22J-9e (Pitfall 1): normal switch must retire dormant VRM cleanly');
    } finally {
        hIdx.cleanup();
    }
});

test('22J-10: real static/js/index.js activate() .catch rolls back preserved VRM on pre-mount unmountOthers error without resurrecting superseded switches', async () => {
    const indexJsSrc = readRepoFile('static/js/index.js');
    const sliceStart = indexJsSrc.indexOf('const prevModelType = lanlan_config.model_type;');
    const sliceEnd = indexJsSrc.indexOf('} else {\n                    const live2dC = document.getElementById(\'live2d-container\');', sliceStart);
    assert.ok(sliceStart > 0 && sliceEnd > sliceStart, '22J-10: must locate real static/js/index.js PNGTuber host branch');
    const realIndexPngtuberSnippet = indexJsSrc.slice(sliceStart, sliceEnd) + '\n                }\n            }\n';

    const hCatch = createProductionVmHarness({
        scripts: [
            'static/avatar/avatar-runtime-host.js',
            'static/pngtuber-core.js',
            'static/vrm/vrm-init.js',
            'static/live2d/live2d-core.js',
            'static/live2d/live2d-init.js',
        ],
        winExtra: {
            appState: { isSwitchingCatgirl: false, _switchAttemptCounter: 1 },
            lanlan_config: { lanlan_name: 'Alice', model_type: 'live3d', live3d_sub_type: 'vrm' },
            vrmModel: '/vrm/arch1.vrm',
            cubism4Model: '',
        },
    });
    try {
        const { win, doc, sandbox, pendingTimeouts } = hCatch;
        const host = win.AvatarRuntimeHost;
        const vrmC = doc.getElementById('vrm-container');
        const pngC = doc.getElementById('pngtuber-container');
        const has20sTimer = () => Array.from(pendingTimeouts.values()).some((t) => t.ms === 20000);

        const runRealIndexPngtuber = (data) => {
            const fn = vm.runInContext(
                `(function runIndexPngtuber(data) {\n`
                + `  const lanlan_config = window.lanlan_config;\n`
                + `  let cubism4Model = window.cubism4Model || '';\n`
                + `  let vrmModel = window.vrmModel || '';\n`
                + `  const expected = null;\n`
                + `  const modelPath = data.model_path || '';\n`
                + realIndexPngtuberSnippet
                + `})`,
                sandbox
            );
            fn(data);
        };

        let origVrm = { url: '/vrm/arch1.vrm', vrm: { scene: {} } };
        let vrmRetire = 0;
        let vrmResume = 0;
        let vrmButtons = 0;
        const resetVrm = () => {
            vrmRetire = 0;
            vrmResume = 0;
            vrmButtons = 0;
            origVrm = { url: '/vrm/arch1.vrm', vrm: { scene: {} } };
            win.lanlan_config.model_type = 'live3d';
            win.lanlan_config.live3d_sub_type = 'vrm';
            win.vrmModel = '/vrm/arch1.vrm';
            vrmC.style.display = 'block';
            vrmC.classList.remove('hidden');
            pngC.style.display = 'none';
            pngC.classList.add('hidden');
            win._nekoPendingHotSwitchVrm = null;
            win.vrmManager = {
                _isDisposed: false,
                _activeLoadToken: 1,
                _goodbyeClicked: false,
                _isInReturnState: false,
                currentModel: origVrm,
                renderer: { domElement: { style: { display: 'block' } } },
                pauseRendering() {},
                resumeRendering() { vrmResume += 1; },
                cleanupUI() { doc._elements.delete('vrm-floating-buttons'); },
                setupFloatingButtons() {
                    vrmButtons += 1;
                    doc._elements.set('vrm-floating-buttons', makeFakeElement('vrm-floating-buttons'));
                },
                retireAfterNonVrmCommit() { vrmRetire += 1; this.currentModel = null; },
            };
            host.markActive('vrm');
            win._startVrmIdleRotation(['/idle/1.vrma', '/idle/2.vrma']);
        };

        const pngMgr = new win.PNGTuberManager();
        win.pngtuberManager = pngMgr;
        let pngHideCalls = 0;
        pngMgr.show = () => { pngC.style.display = 'block'; pngC.classList.remove('hidden'); };
        pngMgr.hide = () => { pngHideCalls += 1; pngC.style.display = 'none'; pngC.classList.add('hidden'); };

        // (a) Sync throw in live2d.unmount during host.activate() pre-mount unmountOthers (after VRM ran switch-pending-commit):
        //     index.js .catch(err) MUST restore VRM, config, buttons, idle rotation, and host.markActive('vrm')!
        resetVrm();
        win.live2dManager.currentModel = { name: 'broken-l2d' };
        win.live2dManager.removeModel = () => { throw new Error('pre-mount-live2d-boom'); };
        runRealIndexPngtuber({
            model_type: 'pngtuber',
            model_path: '/p.png',
            pngtuber: { idle_image: '/p.png', talking_image: '/p-talk.png' },
        });
        await new Promise((r) => setImmediate(r));
        await new Promise((r) => setImmediate(r));
        assert.equal(vrmRetire, 0, '22J-10a: pre-mount unmount error must NOT retire VRM');
        assert.equal(vrmResume, 1, '22J-10a: index.js .catch must resume preserved VRM rendering');
        assert.equal(vrmButtons, 1, '22J-10a: index.js .catch must rebuild VRM floating buttons');
        assert.equal(vrmC.style.display, 'block', '22J-10a: #vrm-container must be restored visible');
        assert.equal(win.lanlan_config.model_type, 'live3d', '22J-10a: lanlan_config.model_type must be restored');
        assert.equal(win.lanlan_config.live3d_sub_type, 'vrm', '22J-10a: lanlan_config.live3d_sub_type must be restored');
        assert.equal(win.vrmModel, '/vrm/arch1.vrm', '22J-10a: window.vrmModel must be restored');
        assert.equal(has20sTimer(), true, '22J-10a: VRM idle rotation must be restored');
        assert.equal(host.getActiveKind(), 'vrm', '22J-10a: host activeKind must be restored to vrm');

        // (b) Negative control: if a newer switch advances host.switchToken before index.js .catch runs
        //     (both async unmount preemption AND synchronous switch-error subscriber takeover keeping VRM pending),
        //     index.js .catch must NOT resurrect stale VRM!
        resetVrm();
        const l2dDef = createDeferred();
        win.live2dManager.currentModel = { name: 'async-l2d' };
        win.live2dManager.removeModel = () => l2dDef.promise;
        runRealIndexPngtuber({
            model_type: 'pngtuber',
            model_path: '/p-async.png',
            pngtuber: { idle_image: '/p-async.png' },
        });
        await new Promise((r) => setImmediate(r));
        // Newer switch advances host switchToken before old unmount rejects.
        win.live2dManager.removeModel = () => {};
        await host.activate({ kind: 'live2d', modelPath: '/ok.model3.json', prepareOnly: true, source: 'newer-switch' });
        l2dDef.reject(new Error('stale-async-unmount-boom'));
        await new Promise((r) => setImmediate(r));
        await new Promise((r) => setImmediate(r));
        assert.equal(vrmResume, 0, '22J-10b1: superseded async unmount must NOT resurrect VRM');
        assert.equal(vrmC.style.display, 'none', '22J-10b1: #vrm-container must stay hidden after superseded failure');
        assert.equal(host.getActiveKind(), 'live2d', '22J-10b1: newer live2d switch must remain active');

        // (b2) Synchronous switch-error listener advances host.switchToken (e.g. prepareOnly fallback to live2d)
        //      while activatePromise still rejects with VRM hasPendingCommit()===true -> activateToken guard stops rollback!
        resetVrm();
        win.live2dManager.currentModel = { name: 'sync-boom-l2d' };
        win.live2dManager.removeModel = () => { throw new Error('sync-boom-with-subscriber-takeover'); };
        const unsubTakeover = host.subscribe((ev) => {
            if (ev.type === 'switch-error') {
                host.markActive('live2d', { prepareOnly: true, source: 'switch-error-fallback' });
            }
        });
        try {
            runRealIndexPngtuber({
                model_type: 'pngtuber',
                model_path: '/p-sync-takeover.png',
                pngtuber: { idle_image: '/p-sync-takeover.png' },
            });
            await new Promise((r) => setImmediate(r));
            await new Promise((r) => setImmediate(r));
        } finally {
            unsubTakeover();
        }
        assert.equal(vrmResume, 0, '22J-10b2: activateToken mismatch during rejection microtask must NOT resurrect stale VRM');
        assert.equal(vrmC.style.display, 'none', '22J-10b2: #vrm-container must remain hidden when switch-error handler took over');
        assert.equal(host.getActiveKind(), 'live2d', '22J-10b2: fallback live2d must remain active');

        // (c) Negative control: when pngtuber.mount() throws AFTER loadPNGTuberAvatar already restored VRM,
        //     index.js .catch must NOT double-run resumeRendering()!
        resetVrm();
        pngHideCalls = 0;
        win.live2dManager.currentModel = null;
        pngMgr.load = async () => { throw new Error('png-mount-boom'); };
        runRealIndexPngtuber({
            model_type: 'pngtuber',
            model_path: '/p-throw.png',
            pngtuber: { idle_image: '/p-throw.png' },
        });
        await new Promise((r) => setImmediate(r));
        await new Promise((r) => setImmediate(r));
        assert.equal(vrmResume, 1, '22J-10c: VRM restored inside loadPNGTuberAvatar must NOT be double-resumed by index.js .catch');
        assert.equal(vrmC.style.display, 'block');
        assert.equal(pngHideCalls, 0);

        // (d) Consecutive relay where #1 already showed provisional PNGTuber (provisionalShown=true), and #2 fails
        //     in pre-mount unmountOthers -> index.js .catch MUST hide #1's provisional PNGTuber AND restore VRM cleanly!
        resetVrm();
        pngHideCalls = 0;
        win.live2dManager.currentModel = { name: 'broken-l2d-relay' };
        win.live2dManager.removeModel = () => { throw new Error('pre-mount-relay-boom'); };
        host.getAdapter('vrm').unmount('switch-pending-commit');
        pngC.style.display = 'block';
        pngC.classList.remove('hidden');
        win.lanlan_config.model_type = 'pngtuber';
        win.lanlan_config.live3d_sub_type = '';
        win.vrmModel = '';
        win._nekoPendingHotSwitchVrm = {
            manager: win.vrmManager,
            model: origVrm,
            expectedVrmToken: win.vrmManager._activeLoadToken,
            expectedHostToken: host.getSwitchToken(),
            provisionalShown: true,
            prevVrmConfig: { modelType: 'live3d', live3dSubType: 'vrm', vrmModel: '/vrm/arch1.vrm' },
        };
        runRealIndexPngtuber({
            model_type: 'pngtuber',
            model_path: '/p-relay-fail.png',
            pngtuber: { idle_image: '/p-relay-fail.png' },
        });
        await new Promise((r) => setImmediate(r));
        await new Promise((r) => setImmediate(r));
        assert.equal(pngHideCalls, 1, '22J-10d: index.js .catch must hide inherited provisional PNGTuber');
        assert.equal(pngC.style.display, 'none');
        assert.equal(vrmRetire, 0);
        assert.equal(vrmResume, 1);
        assert.equal(vrmButtons, 1);
        assert.equal(vrmC.style.display, 'block');
        assert.equal(win.lanlan_config.model_type, 'live3d');
        assert.equal(win.lanlan_config.live3d_sub_type, 'vrm');
        assert.equal(win.vrmModel, '/vrm/arch1.vrm');
        assert.equal(win._nekoPendingHotSwitchVrm, null);
        assert.equal(host.getActiveKind(), 'vrm');
    } finally {
        hCatch.cleanup();
    }
});

test('22J-11: real static/app/app-character.js pendingHotVrmRelay snapshots VRM config and rebuilds real vrm-ui-buttons on rollback', async () => {
    const appCharSrc = flatDomainScript('static/app/app-character.js', { preserveSource: true });
    const restoreFnStart = appCharSrc.indexOf('const _restoreDeferredVrmUi = (options');
    const restoreFnEnd = appCharSrc.indexOf('// dispose 延后保留的旧 MMD 实例', restoreFnStart);
    assert.ok(restoreFnStart > 0 && restoreFnEnd > restoreFnStart, '22J-11: must locate _restoreDeferredVrmUi in app-character.js');
    const restoreDeferredVrmUiSrc = appCharSrc.slice(restoreFnStart, restoreFnEnd);

    const relayStart = appCharSrc.indexOf('const pendingHotVrmRelay = (() => {');
    const relayEnd = appCharSrc.indexOf('const localModelPage = ownsLocalRenderer();', relayStart);
    assert.ok(relayStart > 0 && relayEnd > relayStart, '22J-11: must locate pendingHotVrmRelay + previousLanlanConfig in app-character.js');
    const relayAndPrevCfgSrc = appCharSrc.slice(relayStart, relayEnd);

    const restoreCfgStart = appCharSrc.indexOf('const restorePreviousLanlanConfig = () => {');
    const restoreCfgEnd = appCharSrc.indexOf('// 给延迟 UI 回调用的角色归属守护', restoreCfgStart);
    assert.ok(restoreCfgStart > 0 && restoreCfgEnd > restoreCfgStart, '22J-11: must locate restorePreviousLanlanConfig in app-character.js');
    const restorePrevCfgSrc = appCharSrc.slice(restoreCfgStart, restoreCfgEnd);

    function MockVRMManagerForButtons() {
        this._uiWindowHandlers = [];
        this._floatingButtons = {};
    }
    const hChar = createProductionVmHarness({
        scripts: [
            'static/avatar/avatar-runtime-host.js',
            'static/vrm/vrm-init.js',
            'static/vrm/vrm-ui-buttons.js',
        ],
        winExtra: {
            appState: { isSwitchingCatgirl: false },
            lanlan_config: { lanlan_name: 'Alice', model_type: 'pngtuber', live3d_sub_type: '' },
            vrmModel: '',
            nekoYuiGuideSuppressFloatingToolbar: false,
            isMobileWidth: () => false,
        },
        sandboxExtra: {
            VRMManager: MockVRMManagerForButtons,
            AvatarButtonMixin: {
                apply(proto, prefix, opts) {
                    proto._avatarPrefix = prefix;
                    proto._avatarButtonOptions = opts;
                },
            },
        },
    });
    try {
        const { win, doc, sandbox, pendingTimeouts } = hChar;
        const host = win.AvatarRuntimeHost;
        const origBodyAppend = doc.body.appendChild.bind(doc.body);
        doc.body.appendChild = (el) => {
            if (el && el.id) doc._elements.set(el.id, el);
            return origBodyAppend(el);
        };
        const has20sTimer = () => Array.from(pendingTimeouts.values()).some((t) => t.ms === 20000);

        const vrmC = doc.getElementById('vrm-container');
        const pngC = doc.getElementById('pngtuber-container');
        const loopListeners = new Set();
        const origVrmModel = { url: '/user_vrm/hot-char.vrm', vrm: { scene: {} } };
        let vrmResume = 0;
        const vrmMgr = new MockVRMManagerForButtons();
        Object.assign(vrmMgr, {
            _isDisposed: false,
            _activeLoadToken: 2,
            _goodbyeClicked: false,
            _isInReturnState: false,
            _animationFrameId: null,
            currentModel: origVrmModel,
            renderer: { domElement: { style: { display: 'none' } } },
            animation: {
                vrmaMixer: {
                    addEventListener(ev, fn) { if (ev === 'loop') loopListeners.add(fn); },
                    removeEventListener(ev, fn) { if (ev === 'loop') loopListeners.delete(fn); },
                },
            },
            pauseRendering() {},
            resumeRendering() { vrmResume += 1; },
            cleanupUI() {
                doc._elements.delete('vrm-floating-buttons');
                doc._elements.delete('vrm-lock-icon');
            },
            setupFloatingButtonsBase() {
                const bc = makeFakeElement('vrm-floating-buttons');
                doc.body.appendChild(bc);
                return bc;
            },
            syncResponsiveButtonVisibility() {},
            getDefaultButtonConfigs() { return []; },
            createReturnButton() { return makeFakeElement('vrm-return-button-container'); },
            _addReturnButtonBreathingAnimation() {},
            _startUIUpdateLoop() {},
            _syncButtonStatesWithGlobalState() {},
        });
        win.vrmManager = vrmMgr;
        // Start idle rotation and pause via real switch-pending-commit unmount (simulating in-flight VRM->PNGTuber hot switch).
        vrmC.style.display = 'block';
        vrmC.classList.remove('hidden');
        host.markActive('vrm');
        win._startVrmIdleRotation(['/idle/a.vrma', '/idle/b.vrma']);
        host.getAdapter('vrm').unmount('switch-pending-commit');
        assert.equal(vrmC.style.display, 'none');
        assert.equal(has20sTimer(), false);

        let pngHideCalls = 0;
        pngC.style.display = 'block';
        pngC.classList.remove('hidden');
        win.pngtuberManager = {
            hide() {
                pngHideCalls += 1;
                pngC.style.display = 'none';
                pngC.classList.add('hidden');
            },
        };

        const runAppCharSnapshotAndRollback = () => vm.runInContext(
            `(function () {\n`
            + `  const S = window.appState;\n`
            + `  const currentConfig = window.lanlan_config;\n`
            + `  const configuredRenderer = (cfg) => {\n`
            + `    const mt = String(cfg?.model_type || '').trim().toLowerCase();\n`
            + `    const sub = String(cfg?.live3d_sub_type || '').trim().toLowerCase();\n`
            + `    return mt === 'live3d' ? (sub || 'vrm') : (mt || 'live2d');\n`
            + `  };\n`
            + `  let rolledBackRenderer = null;\n`
            + `  let previousRenderer = null;\n`
            + `  let failedModelRecovery = null;\n`
            + `  let localModelPage = true;\n`
            + `  let retryId = '';\n`
            + `  let recoveryRetry = false;\n`
            + `  let newCatgirl = 'Bob';\n`
            + `  let switchRevision = 1;\n`
            + `  let coldVrmLoad = null;\n`
            + `  let coldTarget = null;\n`
            + `  let isChatFollower = false;\n`
            + `  let pngtuberHiddenByAttempt = false;\n`
            + `  let rolledBackPngtuberName = '';\n`
            + `  let myAttemptId = 1;\n`
            + restoreDeferredVrmUiSrc + '\n'
            + relayAndPrevCfgSrc + '\n'
            + restorePrevCfgSrc + '\n'
            + `  return {\n`
            + `    hasRelay: Boolean(pendingHotVrmRelay),\n`
            + `    renderer,\n`
            + `    previousLanlanConfig,\n`
            + `    runRollback() { restorePreviousLanlanConfig(); _restoreDeferredVrmUi(); }\n`
            + `  };\n`
            + `})()`,
            sandbox
        );

        // (a) Valid _nekoPendingHotSwitchVrm relay during in-flight VRM->PNGTuber hot switch (even with provisionalShown=true):
        win._nekoPendingHotSwitchVrm = {
            manager: vrmMgr,
            model: origVrmModel,
            expectedVrmToken: vrmMgr._activeLoadToken,
            expectedHostToken: host.getSwitchToken(),
            provisionalShown: true,
            prevVrmConfig: { modelType: 'live3d', live3dSubType: 'vrm', vrmModel: '/user_vrm/hot-char.vrm' },
        };
        const outValid = runAppCharSnapshotAndRollback();
        assert.equal(outValid.hasRelay, true, '22J-11a: valid pendingHotVrmRelay must be accepted');
        assert.equal(outValid.renderer, 'vrm', '22J-11a: renderer must be vrm instead of provisional pngtuber');
        assert.equal(outValid.previousLanlanConfig.model_type, 'live3d');
        assert.equal(outValid.previousLanlanConfig.live3d_sub_type, 'vrm');
        assert.equal(outValid.previousLanlanConfig.vrm_model, '/user_vrm/hot-char.vrm');

        // Simulate pre-socket catgirl switch failure rollback -> config restored BEFORE REAL vrm-ui-buttons.js guard runs!
        win.lanlan_config.lanlan_name = 'Bob';
        win.lanlan_config.model_type = 'live2d';
        outValid.runRollback();
        assert.equal(win.lanlan_config.lanlan_name, 'Alice');
        assert.equal(win.lanlan_config.model_type, 'live3d', '22J-11a: model_type must be restored to live3d');
        assert.equal(win.lanlan_config.live3d_sub_type, 'vrm', '22J-11a: live3d_sub_type must be restored to vrm');
        assert.equal(win.vrmModel, '/user_vrm/hot-char.vrm', '22J-11a: window.vrmModel must be restored');
        assert.equal(win._nekoPendingHotSwitchVrm, null, '22J-11a: stale relay must be cleared on rollback');
        assert.equal(pngHideCalls, 1, '22J-11a: provisional PNGTuber must be hidden on early catgirl-switch rollback');
        assert.equal(pngC.style.display, 'none');
        assert.equal(vrmC.style.display, 'block', '22J-11a: #vrm-container must be restored visible');
        assert.equal(vrmResume, 1, '22J-11a: VRM rendering must resume');
        assert.equal(has20sTimer(), true, '22J-11a: paused VRM idle rotation must restart');
        assert.ok(doc.getElementById('vrm-floating-buttons'), '22J-11a: REAL vrm-ui-buttons.js guard must allow #vrm-floating-buttons rebuild');
        assert.ok(doc.getElementById('vrm-lock-icon'), '22J-11a: REAL vrm-ui-buttons.js must rebuild #vrm-lock-icon');
        assert.equal(host.getActiveKind(), 'vrm', '22J-11a: host activeKind must be synced back to vrm');

        // (b) Negative control: mismatched expectedHostToken -> relay MUST be rejected (no spoofing).
        win.lanlan_config.model_type = 'pngtuber';
        win.lanlan_config.live3d_sub_type = '';
        win._nekoPendingHotSwitchVrm = {
            manager: vrmMgr,
            model: origVrmModel,
            expectedVrmToken: vrmMgr._activeLoadToken,
            expectedHostToken: host.getSwitchToken() + 99,
            provisionalShown: false,
            prevVrmConfig: { modelType: 'live3d', live3dSubType: 'vrm', vrmModel: '/user_vrm/hot-char.vrm' },
        };
        const outInvalid = runAppCharSnapshotAndRollback();
        assert.equal(outInvalid.hasRelay, false, '22J-11b: mismatched hostToken relay must be rejected');
        assert.equal(outInvalid.renderer, 'pngtuber', '22J-11b: rejected relay must keep actual pngtuber renderer');
        assert.equal(outInvalid.previousLanlanConfig.model_type, 'pngtuber');

        // (c) Probe 4 regression: Live2D/MMD rollback with pending-commit VRM MUST NOT resurrect ghost VRM
        //     or clear _pendingCommitVrmSnapshot via _restoreDeferredVrmUi() / catch-block L2753!
        const catchRollbackStart = appCharSrc.indexOf('if (!isStaleAttempt && !switchHasCommitted && (!S.socket || S.socket === _switchOldSocket)) {');
        assert.ok(catchRollbackStart > 0, 'failed to locate catch rollback block in app-character.js');
        const catchRollbackSrc = extractBraced(appCharSrc.slice(catchRollbackStart));
        const resumeHelperStart = appCharSrc.indexOf('function resumePausedAvatarRuntimeOnRollback(');
        assert.ok(resumeHelperStart > 0, 'failed to locate resumePausedAvatarRuntimeOnRollback in app-character.js');
        const resumeHelperSrc = extractBraced(appCharSrc.slice(resumeHelperStart));
        const realConfiguredRendererStart = appCharSrc.indexOf('function configuredRenderer(');
        const realConfiguredRendererSrc = extractBraced(appCharSrc.slice(realConfiguredRendererStart));
        for (const nonVrmTarget of [
            { kind: 'live2d', model_type: 'live2d', live3d_sub_type: '' },
            { kind: 'mmd', model_type: 'live3d', live3d_sub_type: 'mmd' },
        ]) {
            const freshModel = { url: `/user_vrm/pending-for-${nonVrmTarget.kind}.vrm`, vrm: { scene: {} } };
            let pendingRetireCalls = 0;
            vrmMgr.currentModel = freshModel;
            vrmMgr._isDisposed = false;
            vrmMgr._activeLoadToken = 5;
            vrmMgr._animationFrameId = null;
            vrmMgr.retireAfterNonVrmCommit = function () {
                pendingRetireCalls += 1;
                this._activeLoadToken += 1;
                this.currentModel = null;
            };
            vrmC.style.display = 'block';
            vrmC.classList.remove('hidden');
            doc._elements.delete('vrm-floating-buttons');
            win.lanlan_config.model_type = 'vrm';
            win.lanlan_config.live3d_sub_type = '';
            host.markActive('vrm');
            if (!host.hasAdapter(nonVrmTarget.kind)) {
                host.registerAdapter({
                    kind: nonVrmTarget.kind,
                    containerId: `${nonVrmTarget.kind}-container`,
                    prefix: nonVrmTarget.kind,
                    isMounted: () => false,
                    mount: () => ({ prepared: true }),
                    unmount: () => {},
                    pauseRendering: () => {},
                    resumeRendering: () => {},
                    cleanupUI: () => {},
                    setLocked: () => {},
                    isLocked: () => false,
                    getCaptureDrawable: () => null,
                    getFloatingAnchor: () => null,
                    getManager: () => null,
                    _idleTickMode: false,
                    _idleTickFps: null,
                    _enterIdleTickMode: () => {},
                    _exitIdleTickMode: () => {},
                    _hasRenderActivity: () => false,
                    boostInteractiveFPS: () => {},
                });
            }
            // Simulate page-config VRM -> live2d/mmd (prepareOnly: true): VRM hidden & pending-commit snapshot armed.
            win.lanlan_config.model_type = nonVrmTarget.model_type;
            win.lanlan_config.live3d_sub_type = nonVrmTarget.live3d_sub_type;
            await host.activate({ kind: nonVrmTarget.kind, prepareOnly: true, source: 'page-config' });
            const vrmAdapter = host.getAdapter('vrm');
            assert.equal(vrmAdapter.hasPendingCommit(), true, `22J-11c (${nonVrmTarget.kind}): VRM pending-commit must be armed`);
            assert.equal(vrmC.style.display, 'none', `22J-11c (${nonVrmTarget.kind}): #vrm-container must be hidden`);
            const resumeBefore = vrmResume;

            // Early catgirl switch failure rolls back lanlan_config to nonVrmTarget and runs BOTH catch-block + watchdog restore.
            vm.runInContext(
                `(function () {\n`
                + `  const S = { socket: { id: 'old' } };\n`
                + `  const _switchOldSocket = S.socket;\n`
                + `  const isStaleAttempt = false;\n`
                + `  const switchHasCommitted = false;\n`
                + `  const _restoreDeferredMmdUi = () => {};\n`
                + realConfiguredRendererSrc + '\n'
                + resumeHelperSrc + '\n'
                + restoreDeferredVrmUiSrc + '\n'
                + catchRollbackSrc + '\n'
                + `  _restoreDeferredVrmUi();\n`
                + `})()`,
                sandbox
            );
            assert.equal(vrmC.style.display, 'none', `22J-11c (${nonVrmTarget.kind}): rollback must NOT resurrect hidden #vrm-container`);
            assert.equal(vrmResume, resumeBefore, `22J-11c (${nonVrmTarget.kind}): L2753 + _restoreDeferredVrmUi must NOT call VRM resumeRendering`);
            assert.equal(doc.getElementById('vrm-floating-buttons'), null, `22J-11c (${nonVrmTarget.kind}): must NOT rebuild VRM buttons`);
            assert.equal(vrmAdapter.hasPendingCommit(), true, `22J-11c (${nonVrmTarget.kind}): must NOT clear _pendingCommitVrmSnapshot`);
            assert.equal(pendingRetireCalls, 0);

            // When Live2D/MMD finally commits, retirePendingOthers MUST still find the snapshot and retire the pending VRM!
            host.markActive(nonVrmTarget.kind, { source: `${nonVrmTarget.kind}-commit-after-rollback` });
            assert.equal(pendingRetireCalls, 1, `22J-11c (${nonVrmTarget.kind}): pending VRM must still retire on ${nonVrmTarget.kind} commit`);
            assert.equal(vrmMgr.currentModel, null, `22J-11c (${nonVrmTarget.kind}): no ghost VRM left alive after commit`);
        }
    } finally {
        hChar.cleanup();
    }
});

test('22J-12: direct loadPNGTuberAvatar yields stale immediately when competing VRM load starts before markActive(vrm)', async () => {
    const hComp = createProductionVmHarness({
        scripts: [
            'static/avatar/avatar-runtime-host.js',
            'static/pngtuber-core.js',
            'static/vrm/vrm-init.js',
        ],
        winExtra: {
            appState: { isSwitchingCatgirl: false, _switchAttemptCounter: 1 },
            lanlan_config: { lanlan_name: 'Alice', model_type: 'vrm', live3d_sub_type: '' },
        },
    });
    try {
        const { win, doc } = hComp;
        const host = win.AvatarRuntimeHost;
        const vrmC = doc.getElementById('vrm-container');
        const pngC = doc.getElementById('pngtuber-container');

        const pngMgr = new win.PNGTuberManager();
        win.pngtuberManager = pngMgr;
        let pngShow = 0;
        let pngHide = 0;
        pngMgr.show = () => { pngShow += 1; pngC.style.display = 'block'; pngC.classList.remove('hidden'); };
        pngMgr.hide = () => { pngHide += 1; pngC.style.display = 'none'; pngC.classList.add('hidden'); };

        // (a) Reused vrmManager: VRM A preserved while PNGTuber loads -> concurrent checkAndLoadVRM starts
        //     loading VRM B (_activeLoadToken bumped + _isLoadingModel=true, BEFORE markActive('vrm')) ->
        //     PNGTuber MUST yield stale immediately with 0 show/retire/pause/restore!
        const vrmA = { url: '/vrm/A.vrm', vrm: { scene: {} } };
        let vrmRetire = 0;
        let vrmPause = 0;
        let vrmResume = 0;
        win.vrmManager = {
            _isDisposed: false,
            _isLoadingModel: false,
            _activeLoadToken: 1,
            _goodbyeClicked: false,
            _isInReturnState: false,
            currentModel: vrmA,
            renderer: { domElement: { style: { display: 'block' } } },
            pauseRendering() { vrmPause += 1; },
            resumeRendering() { vrmResume += 1; },
            cleanupUI() {},
            setupFloatingButtons() {},
            retireAfterNonVrmCommit() { vrmRetire += 1; this.currentModel = null; },
        };
        vrmC.style.display = 'block';
        vrmC.classList.remove('hidden');
        host.markActive('vrm');

        const loadDefA = createDeferred();
        pngMgr.load = () => loadDefA.promise;
        const resA = {};
        const pPngA = win.loadPNGTuberAvatar({ idle_image: '/a.png' }, { resultTarget: resA });
        await new Promise((r) => setImmediate(r));
        assert.equal(vrmPause, 1, '22J-12a: pre-hide paused VRM A once');

        // Competing VRM load B starts on SAME vrmManager WITHOUT calling host.markActive('vrm') yet!
        win.vrmManager._activeLoadToken += 1;
        win.vrmManager._isLoadingModel = true;

        loadDefA.resolve(true);
        await pPngA;
        assert.equal(resA.stale, true, '22J-12a: competing VRM load on reused manager must invalidate PNGTuber as stale');
        assert.equal(resA.mounted, false);
        assert.equal(pngShow, 0, '22J-12a: stale PNGTuber must NOT show()');
        assert.equal(vrmRetire, 0, '22J-12a: stale PNGTuber must NOT retire VRM');
        assert.equal(vrmPause, 1, '22J-12a: stale PNGTuber must NOT pause competing VRM load');
        assert.equal(vrmResume, 0, '22J-12a: stale PNGTuber must NOT call failure rollback on competing VRM');

        // (b) Brand-new VRMManager created while PNGTuber loads from non-VRM state (Live2D) BEFORE markActive('vrm'):
        win.vrmManager = null;
        vrmC.style.display = 'none';
        host.markActive('live2d');
        pngShow = 0;
        const loadDefB = createDeferred();
        pngMgr.load = () => loadDefB.promise;
        const resB = {};
        const pPngB = win.loadPNGTuberAvatar({ idle_image: '/b.png' }, { resultTarget: resB });
        await new Promise((r) => setImmediate(r));

        let newVrmRetire = 0;
        let newVrmPause = 0;
        win.vrmManager = {
            _isDisposed: false,
            _isLoadingModel: true,
            _activeLoadToken: 1,
            currentModel: null,
            pauseRendering() { newVrmPause += 1; },
            cleanupUI() {},
            retireAfterNonVrmCommit() { newVrmRetire += 1; },
        };
        loadDefB.resolve(true);
        await pPngB;
        assert.equal(resB.stale, true, '22J-12b: competing new VRMManager load before markActive must invalidate PNGTuber');
        assert.equal(resB.mounted, false);
        assert.equal(pngShow, 0);
        assert.equal(newVrmRetire, 0);
        assert.equal(newVrmPause, 0);

        // (c) Negative control: starting from Live2D with a dormant/non-preserved vrmManager that our OWN
        //     pre-hide unmounts via 'switch' (clearing currentModel=null, _isLoadingModel=false, bumping token)
        //     must NOT false-fire hasCompetingVrmLoadStarted()!
        let dormantRetired = 0;
        win.vrmManager = {
            _isDisposed: false,
            _isLoadingModel: false,
            _activeLoadToken: 3,
            currentModel: { url: '/vrm/dormant.vrm', vrm: { scene: {} } },
            pauseRendering() {},
            cleanupUI() {},
            retireAfterNonVrmCommit() {
                dormantRetired += 1;
                this._activeLoadToken += 1;
                this.currentModel = null;
            },
        };
        vrmC.style.display = 'none';
        vrmC.classList.add('hidden');
        win.lanlan_config.model_type = 'live2d';
        host.markActive('live2d');
        pngShow = 0;
        pngMgr.load = async (cfg) => {
            pngMgr.image = { src: cfg.idle_image, getAttribute: (k) => (k === 'src' ? cfg.idle_image : null) };
            return true;
        };
        const resC = {};
        await win.loadPNGTuberAvatar({ idle_image: '/c-ok.png' }, { resultTarget: resC });
        assert.equal(dormantRetired, 1, '22J-12c: normal switch unmount retires dormant VRM');
        assert.equal(resC.stale, false, '22J-12c: own switch unmount must NOT false-trigger competing VRM guard');
        assert.equal(resC.mounted, true, '22J-12c: PNGTuber must commit normally');
        assert.equal(pngShow, 1);

        // Extract REAL VRMManager.prototype.retireAfterNonVrmCommit() from static/vrm/vrm-manager.js
        // (crucially: when _isLoadingModel===true && !vrm, it bumps _activeLoadToken, sets _loadState='idle',
        //  and leaves _isLoadingModel===true until loadModel's finally runs!).
        const vrmMgrSrc = fs.readFileSync(path.join(REPO_ROOT, 'static/vrm/vrm-manager.js'), 'utf8');
        const retireIdx = vrmMgrSrc.indexOf('retireAfterNonVrmCommit() {');
        assert.ok(retireIdx > 0, 'failed to locate retireAfterNonVrmCommit in static/vrm/vrm-manager.js');
        const retireBody = extractBraced(vrmMgrSrc.slice(retireIdx));
        const realRetireAfterNonVrmCommit = vm.runInContext(
            `(function ${retireBody})`,
            hComp.sandbox,
            { filename: 'static/vrm/vrm-manager.js' }
        );

        // (d) Probe 2 (Path A — host.activate('pngtuber') preempting in-flight host.activate('vrm') with REAL _isLoadingModel=true):
        //     Pre-unmount bumps VRM token 1->2, unmountConcurrentOthers before & after show() bump 2->3->4 while
        //     _isLoadingModel remains true. PNGTuber MUST NOT self-invalidate into a blank screen!
        win.vrmModuleLoaded = true;
        win.VRMCore = function MockVRMCore() {};
        win.THREE = {};
        const slowVrmDef = createDeferred();
        const slowVrmMgr = {
            _isDisposed: false,
            _isInitialized: true,
            _isLoadingModel: false,
            _loadState: 'idle',
            _activeLoadToken: 0,
            _isModelReadyForInteraction: false,
            scene: {},
            camera: {},
            renderer: { domElement: { style: { display: 'block' } } },
            currentModel: null,
            pauseRendering() {},
            resumeRendering() {},
            cleanupUI() {},
            _disposeShadowResources() {},
            core: { _disposeAbandonedVRM() {} },
            retireAfterNonVrmCommit: realRetireAfterNonVrmCommit,
            loadModel(url) {
                this._isLoadingModel = true;
                this._loadState = 'preparing';
                const myTok = ++this._activeLoadToken;
                return slowVrmDef.promise.then((res) => {
                    this._isLoadingModel = false;
                    if (this._activeLoadToken !== myTok) return null;
                    this.currentModel = res;
                    return res;
                });
            },
        };
        win.vrmManager = slowVrmMgr;
        win.lanlan_config.model_type = 'vrm';
        const pSlowVrm = host.activate({ kind: 'vrm', modelPath: '/vrm/slow.vrm', forceUnmountOthers: false });
        await new Promise((r) => setImmediate(r));
        assert.equal(host.getLatestRequestedKind(), 'vrm', '22J-12d: VRM activate must be in-flight as latestRequestedKind');
        assert.equal(slowVrmMgr._isLoadingModel, true, '22J-12d: VRM _isLoadingModel must be true');
        assert.equal(slowVrmMgr._activeLoadToken, 1);

        pngShow = 0;
        let pngLoadCountD = 0;
        pngMgr.load = async (cfg) => {
            pngLoadCountD += 1;
            pngMgr.image = { src: cfg.idle_image, getAttribute: (k) => (k === 'src' ? cfg.idle_image : null) };
            return true;
        };
        win.lanlan_config.model_type = 'pngtuber';
        const pngActResD = await host.activate({
            kind: 'pngtuber',
            config: { idle_image: '/d-preempt-ok.png' },
        });
        assert.equal(pngActResD.ok, true, '22J-12d: PNGTuber preempting in-flight VRM must succeed (no blank screen)');
        assert.equal(pngActResD.stale, false);
        assert.equal(pngLoadCountD, 1);
        assert.equal(pngShow, 1);
        assert.equal(host.getActiveKind(), 'pngtuber');
        assert.equal(host.getLatestRequestedKind(), 'pngtuber');
        assert.ok(slowVrmMgr._activeLoadToken >= 3, '22J-12d: repeated retireAfterNonVrmCommit bumped VRM token across unmountConcurrentOthers');

        slowVrmDef.resolve({ url: '/vrm/slow.vrm', vrm: { scene: {} } });
        const vrmActResD = await pSlowVrm;
        assert.equal(vrmActResD.ok, false);
        assert.equal(vrmActResD.stale, true, '22J-12d: slow VRM must settle stale after PNGTuber won');
        assert.equal(slowVrmMgr.currentModel, null);
        assert.equal(host.getActiveKind(), 'pngtuber');

        // (e) Probe 1 (Path B — direct loadPNGTuberAvatar() while VRM is loading with _isLoadingModel=true):
        //     Pre-hide hideOtherAvatarRuntimesForPNGTuber() calls retireAfterNonVrmCommit() (token 1->2,
        //     _isLoadingModel stays true). PNGTuber MUST NOT self-abort at L8187!
        const directVrmMgr = {
            _isDisposed: false,
            _isLoadingModel: true,
            _loadState: 'loading',
            _activeLoadToken: 1,
            _isModelReadyForInteraction: false,
            currentModel: null,
            pauseRendering() {},
            cleanupUI() {},
            _disposeShadowResources() {},
            core: { _disposeAbandonedVRM() {} },
            retireAfterNonVrmCommit: realRetireAfterNonVrmCommit,
        };
        win.vrmManager = directVrmMgr;
        host.markActive('live2d');
        pngShow = 0;
        let pngLoadCountE = 0;
        pngMgr.load = async (cfg) => {
            pngLoadCountE += 1;
            pngMgr.image = { src: cfg.idle_image, getAttribute: (k) => (k === 'src' ? cfg.idle_image : null) };
            return true;
        };
        const resE = {};
        await win.loadPNGTuberAvatar({ idle_image: '/e-direct-ok.png' }, { resultTarget: resE });
        assert.equal(directVrmMgr._activeLoadToken, 2, '22J-12e: own pre-hide retire bumped VRM token 1->2');
        assert.equal(directVrmMgr._isLoadingModel, true, '22J-12e: _isLoadingModel still true while old load settles');
        assert.equal(resE.stale, false, '22J-12e: direct loadPNGTuberAvatar must NOT self-abort on own pre-hide retire');
        assert.equal(resE.mounted, true);
        assert.equal(pngLoadCountE, 1);
        assert.equal(pngShow, 1);
        assert.equal(host.getActiveKind(), 'pngtuber');

        // (f) Negative controls for 22J-12d/e:
        //   (f1) While VRM was loading (_isLoadingModel=true, token=1), own pre-hide retires it (token->2, _loadState='idle'),
        //        then DURING pngtuberManager.load() an EXTERNAL competing VRM loadModel starts (token->3, _loadState='preparing')
        //        BEFORE markActive('vrm') -> MUST still be detected as competing and yield stale!
        const raceVrmMgr = {
            _isDisposed: false,
            _isLoadingModel: true,
            _loadState: 'loading',
            _activeLoadToken: 1,
            _isModelReadyForInteraction: false,
            currentModel: null,
            pauseRendering() {},
            cleanupUI() {},
            _disposeShadowResources() {},
            core: { _disposeAbandonedVRM() {} },
            retireAfterNonVrmCommit: realRetireAfterNonVrmCommit,
        };
        win.vrmManager = raceVrmMgr;
        host.markActive('live2d');
        pngShow = 0;
        const loadDefF1 = createDeferred();
        pngMgr.load = () => loadDefF1.promise;
        const resF1 = {};
        const pF1 = win.loadPNGTuberAvatar({ idle_image: '/f1-stale.png' }, { resultTarget: resF1 });
        await new Promise((r) => setImmediate(r));
        assert.equal(raceVrmMgr._activeLoadToken, 2, '22J-12f1: own pre-hide bumped token 1->2');
        assert.equal(raceVrmMgr._loadState, 'idle');
        // Now external competing loadModel starts!
        raceVrmMgr._activeLoadToken += 1;
        raceVrmMgr._loadState = 'preparing';
        raceVrmMgr._isLoadingModel = true;
        loadDefF1.resolve(true);
        await pF1;
        assert.equal(resF1.stale, true, '22J-12f1: external competing VRM load during pngMgr.load must still invalidate PNGTuber');
        assert.equal(resF1.mounted, false);
        assert.equal(pngShow, 0);

        //   (f2) Idle VRM (_isLoadingModel=false, currentModel=null, token=1) with async unmount('switch'):
        //        real retireAfterNonVrmCommit is a no-op on idle VRM, so a competing loadModel starting DURING
        //        the async unmount (token 1->2, _isLoadingModel=true, _loadState='preparing') MUST NOT be swallowed!
        const idleVrmMgr = {
            _isDisposed: false,
            _isLoadingModel: false,
            _loadState: 'idle',
            _activeLoadToken: 1,
            currentModel: null,
            pauseRendering() {},
            cleanupUI() {},
            retireAfterNonVrmCommit: realRetireAfterNonVrmCommit,
        };
        win.vrmManager = idleVrmMgr;
        const origVrmAdapter = host.getAdapter('vrm');
        const origVrmUnmount = origVrmAdapter.unmount;
        const unmountDefF2 = createDeferred();
        origVrmAdapter.unmount = function asyncStubUnmount(reason, ctx) {
            origVrmUnmount.call(this, reason, ctx);
            return unmountDefF2.promise;
        };
        try {
            host.markActive('live2d');
            pngShow = 0;
            let pngLoadCountF2 = 0;
            pngMgr.load = async () => { pngLoadCountF2 += 1; return true; };
            const resF2 = {};
            const pF2 = win.loadPNGTuberAvatar({ idle_image: '/f2-stale.png' }, { resultTarget: resF2 });
            await new Promise((r) => setImmediate(r));
            // Competing VRM loadModel starts while async unmount awaits!
            idleVrmMgr._activeLoadToken += 1;
            idleVrmMgr._isLoadingModel = true;
            idleVrmMgr._loadState = 'preparing';
            unmountDefF2.resolve();
            await pF2;
            assert.equal(resF2.stale, true, '22J-12f2: competing VRM load during async unmount of idle VRM must NOT be swallowed');
            assert.equal(resF2.mounted, false);
            assert.equal(pngLoadCountF2, 0);
            assert.equal(pngShow, 0);
        } finally {
            origVrmAdapter.unmount = origVrmUnmount;
        }
    } finally {
        hComp.cleanup();
    }
});

test('22J-13: prepareOnly Live2D/MMD initialization failures retire pending VRM once while guarded against stale switches', async () => {
    const hFailRetire = createProductionVmHarness({
        scripts: [
            'static/avatar/avatar-runtime-host.js',
            'static/vrm/vrm-init.js',
            'static/live2d/live2d-core.js',
            'static/live2d/live2d-init.js',
            'static/mmd/mmd-init.js',
        ],
        winExtra: {
            appState: { isSwitchingCatgirl: false, _switchAttemptCounter: 1 },
            lanlan_config: { lanlan_name: 'Alice', model_type: 'live2d', live3d_sub_type: '' },
            LanLan1: {},
            mmdModuleLoaded: true,
            fetch: async () => ({ ok: false }),
        },
    });
    try {
        const { win, doc, sandbox } = hFailRetire;
        doc.querySelector = () => null;
        win.MMDLoadingOverlay = { begin() {}, update() {}, fail() {}, end() {} };
        const host = win.AvatarRuntimeHost;
        const vrmAdapter = host.getAdapter('vrm');
        const vrmC = doc.getElementById('vrm-container');

        let retireCount = 0;
        const armPendingVrmForTarget = async (targetKind) => {
            const m = { url: `/vrm/pending-${targetKind}.vrm`, vrm: { scene: {} } };
            win.vrmManager = {
                _isDisposed: false,
                _activeLoadToken: 1,
                currentModel: m,
                pauseRendering() {},
                resumeRendering() {},
                cleanupUI() {},
                retireAfterNonVrmCommit() { retireCount += 1; this.currentModel = null; },
            };
            vrmC.style.display = 'block';
            vrmC.classList.remove('hidden');
            host.markActive('vrm');
            await host.activate({ kind: targetKind, prepareOnly: true, source: 'page-config' });
            assert.equal(vrmAdapter.hasPendingCommit(), true);
        };

        // (a) Live2D initLive2DModel() failure after prepareOnly retires pending VRM ONCE!
        win.lanlan_config.model_type = 'live2d';
        win.lanlan_config.live3d_sub_type = '';
        win.cubism4Model = '/live2d/broken.model3.json';
        const l2dMgr = win.live2dManager;
        l2dMgr.ensurePIXIReady = async () => {};
        l2dMgr.loadUserPreferences = async () => [];
        l2dMgr.loadModel = async () => { throw new Error('live2d-corrupt-asset'); };
        await armPendingVrmForTarget('live2d');
        await win.initLive2DModel();
        assert.equal(retireCount, 1, '22J-13a: confirmed initLive2DModel() failure must retire pending VRM once');
        assert.equal(vrmAdapter.hasPendingCommit(), false);
        assert.equal(win.vrmManager.currentModel, null);

        // (b) Live2D negative controls: LoadSuperseded OR host switched away must NOT retire pending VRM!
        await armPendingVrmForTarget('live2d');
        l2dMgr.loadModel = async () => {
            const err = new Error('superseded');
            err.name = 'LoadSuperseded';
            throw err;
        };
        await win.initLive2DModel();
        assert.equal(retireCount, 1, '22J-13b1: LoadSuperseded must NOT retire pending VRM');
        assert.equal(vrmAdapter.hasPendingCommit(), true);

        const l2dDef = createDeferred();
        l2dMgr.loadModel = () => l2dDef.promise;
        const pL2dAway = win.initLive2DModel();
        await new Promise((r) => setImmediate(r));
        assert.equal(host.markActive('mmd', { prepareOnly: true, source: 'switched-away' }), true);
        l2dDef.reject(new Error('live2d-fail-after-switch-away'));
        await pL2dAway;
        assert.equal(retireCount, 1, '22J-13b2: initLive2DModel() failure after host moved away must NOT retire pending VRM');

        // (b3) Probe 3 regression (Live2D): stale initLive2DModel() #1 rejects with plain Error('404') AFTER
        //      page switched Live2D -> VRM -> Live2D(prepareOnly) (both cross-char CharA->CharB AND same-char CharA->CharA).
        //      Must NOT retire the newer round's pending VRM!
        for (const sameCharLoop of [false, true]) {
            win.lanlan_config.lanlan_name = 'CharA';
            win.lanlan_config.model_type = 'live2d';
            win.lanlan_config.live3d_sub_type = '';
            win.cubism4Model = '/live2d/A.model3.json';
            win.vrmManager = null;
            host.markActive('live2d');
            const staleL2dDef = createDeferred();
            l2dMgr.loadModel = () => {
                l2dMgr._activeLoadToken = (l2dMgr._activeLoadToken || 0) + 1;
                return staleL2dDef.promise;
            };
            const pStaleL2d1 = win.initLive2DModel();
            await new Promise((r) => setImmediate(r));
            await new Promise((r) => setImmediate(r));
            // Meanwhile page switches to VRM and then page-config initiates VRM -> Live2D (prepareOnly)!
            if (!sameCharLoop) {
                win.lanlan_config.lanlan_name = 'CharB';
                win.cubism4Model = '/live2d/B.model3.json';
            }
            await armPendingVrmForTarget('live2d');
            staleL2dDef.reject(new Error('404-stale-round-1'));
            await pStaleL2d1;
            assert.equal(retireCount, 1, `22J-13b3 (sameChar=${sameCharLoop}): stale initLive2DModel #1 error must NOT retire newer pending VRM`);
            assert.equal(vrmAdapter.hasPendingCommit(), true, `22J-13b3 (sameChar=${sameCharLoop}): newer pending VRM must remain intact`);
            assert.ok(win.vrmManager.currentModel, `22J-13b3 (sameChar=${sameCharLoop}): newer VRM currentModel must stay alive`);
        }
        win.lanlan_config.lanlan_name = 'Alice';

        // (c) MMD autoInitMMDOnMainPage() !manager failure (initMMDModel returns null because MMDManager is undefined)
        //     hits L683 and retires pending VRM ONCE!
        win._cardExportPage = false;
        win.lanlan_config.model_type = 'live3d';
        win.lanlan_config.live3d_sub_type = 'mmd';
        win.mmdModel = '/user_mmd/init-fail.pmx';
        win.mmdManager = null;
        win.fetchMMDConfig = async () => true;
        sandbox.MMDManager = undefined;
        win.MMDManager = undefined;
        await armPendingVrmForTarget('mmd');
        await win.autoInitMMDOnMainPage();
        assert.equal(retireCount, 2, '22J-13c: MMD !manager init failure (L683) must retire pending VRM once');
        assert.equal(vrmAdapter.hasPendingCommit(), false);

        // (d) MMD autoInitMMDOnMainPage() manager.loadModel() failure (catch path) retires pending VRM ONCE!
        win.mmdModel = '/user_mmd/load-fail.pmx';
        win.mmdManager = null;
        sandbox.MMDManager = win.MMDManager = function MockFailLoadMMD() {
            this._isDisposed = false;
            this._activeLoadToken = 0;
            this.init = () => Promise.resolve();
            this.dispose = () => { this._isDisposed = true; };
            this.loadModel = () => {
                this._activeLoadToken += 1;
                return Promise.reject(new Error('mmd-pmx-404'));
            };
        };
        await armPendingVrmForTarget('mmd');
        await win.autoInitMMDOnMainPage();
        assert.equal(retireCount, 3, '22J-13d: MMD loadModel() failure must retire pending VRM once');
        assert.equal(vrmAdapter.hasPendingCommit(), false);

        // (e) MMD negative control: host moved away to 'live2d' before MMD loadModel() rejects -> must NOT retire!
        win.mmdModel = '/user_mmd/load-fail-away.pmx';
        win.mmdManager = null;
        const mmdLoadDef = createDeferred();
        sandbox.MMDManager = win.MMDManager = function MockFailAwayMMD() {
            this._isDisposed = false;
            this._activeLoadToken = 0;
            this.init = () => Promise.resolve();
            this.dispose = () => { this._isDisposed = true; };
            this.loadModel = () => {
                this._activeLoadToken += 1;
                return mmdLoadDef.promise;
            };
        };
        await armPendingVrmForTarget('mmd');
        const pMmdAway = win.autoInitMMDOnMainPage();
        await new Promise((r) => setImmediate(r));
        await new Promise((r) => setImmediate(r));
        host.markActive('live2d', { prepareOnly: true, source: 'moved-away-from-mmd' });
        mmdLoadDef.reject(new Error('mmd-late-error'));
        await pMmdAway;
        assert.equal(retireCount, 3, '22J-13e: MMD failure after host moved away must NOT retire pending VRM');

        // (f) Probe 3 symmetry (MMD): stale autoInitMMDOnMainPage() #1 rejects (or returns !manager) after
        //     same-char loop MMD -> VRM -> MMD(prepareOnly) bumped host switchToken -> must NOT retire newer pending VRM!
        win.lanlan_config.lanlan_name = 'Alice';
        win.lanlan_config.model_type = 'live3d';
        win.lanlan_config.live3d_sub_type = 'mmd';
        win.mmdModel = '/user_mmd/loop-same-char.pmx';
        win.mmdManager = null;
        win.vrmManager = null;
        host.markActive('mmd');
        const staleMmdInitDef = createDeferred();
        sandbox.MMDManager = win.MMDManager = function MockSlowInitMMD() {
            this._isDisposed = false;
            this._activeLoadToken = 0;
            this.init = () => staleMmdInitDef.promise;
            this.dispose = () => { this._isDisposed = true; };
        };
        const pStaleMmd1 = win.autoInitMMDOnMainPage();
        await new Promise((r) => setImmediate(r));
        await new Promise((r) => setImmediate(r));
        // Same-char loop: VRM mounts, then page-config initiates VRM -> MMD (prepareOnly) bumping host switchToken!
        await armPendingVrmForTarget('mmd');
        // Stale #1's init() fails -> initMMDModel catches & returns null -> hits !manager L683 path while stillOwnsStartup() is true!
        staleMmdInitDef.reject(new Error('stale-mmd-init-failed'));
        await pStaleMmd1;
        assert.equal(retireCount, 3, '22J-13f: stale MMD #1 !manager failure after MMD->VRM->MMD(prepareOnly) loop must NOT retire newer pending VRM');
        assert.equal(vrmAdapter.hasPendingCommit(), true, '22J-13f: newer MMD pending VRM must remain intact');
    } finally {
        hFailRetire.cleanup();
    }
});

test('22J-14: VRM initThreeJS and Live2D ensurePIXIReady detect direct loadModel supersession via initialLoadToken', async () => {
    // (a) VRM adapter mount() paused in initThreeJS() superseded by direct loadModel(C):
    //     both reject AND resolve settle as { ok: false, stale: true } with 0 switch-error and 0 extra loadModel calls!
    const hVrmInit = createProductionVmHarness({
        scripts: ['static/avatar/avatar-runtime-host.js', 'static/vrm/vrm-init.js'],
        winExtra: {
            VRMCore: function MockVRMCore() {},
            vrmModuleLoaded: true,
            THREE: {},
        },
    });
    try {
        const { win } = hVrmInit;
        const host = win.AvatarRuntimeHost;
        const switchErrors = [];
        host.subscribe((ev) => { if (ev.type === 'switch-error') switchErrors.push(ev); });

        let initDef = createDeferred();
        let mountLoadCalls = 0;
        const modelC = { url: '/vrm/C.vrm', vrm: { scene: {} } };
        const mgr = {
            _isDisposed: false,
            _isInitialized: false,
            _activeLoadToken: 0,
            scene: null,
            camera: null,
            renderer: null,
            currentModel: null,
            initThreeJS() { return initDef.promise; },
            loadModel(url) {
                this._activeLoadToken += 1;
                if (url === '/vrm/C.vrm') {
                    this.currentModel = modelC;
                    return Promise.resolve(modelC);
                }
                mountLoadCalls += 1;
                return Promise.resolve({ url, vrm: { scene: {} } });
            },
            resumeRendering() {},
            pauseRendering() {},
            cleanupUI() {},
        };
        win.vrmManager = mgr;

        // (a1) initThreeJS rejects after direct loadModel(C) bumped _activeLoadToken:
        const pRej = host.activate({ kind: 'vrm', modelPath: '/vrm/A.vrm', forceUnmountOthers: false });
        await new Promise((r) => setImmediate(r));
        await mgr.loadModel('/vrm/C.vrm');
        initDef.reject(new Error('initThreeJS-superseded-boom'));
        const resRej = await pRej;
        assert.equal(resRej.ok, false);
        assert.equal(resRej.stale, true, '22J-14a1: superseded initThreeJS rejection must resolve stale');
        assert.equal(switchErrors.length, 0);
        assert.equal(mountLoadCalls, 0);
        assert.equal(mgr.currentModel, modelC);

        // (a2) initThreeJS resolves after direct loadModel(C) bumped _activeLoadToken:
        initDef = createDeferred();
        const pRes = host.activate({ kind: 'vrm', modelPath: '/vrm/B.vrm', forceUnmountOthers: false });
        await new Promise((r) => setImmediate(r));
        await mgr.loadModel('/vrm/C.vrm');
        initDef.resolve();
        const resRes = await pRes;
        assert.equal(resRes.ok, false);
        assert.equal(resRes.stale, true, '22J-14a2: superseded initThreeJS resolution must return stale before loadModel');
        assert.equal(mountLoadCalls, 0, '22J-14a2: must NOT call loadModel(B) after direct loadModel(C) superseded initThreeJS');
        assert.equal(switchErrors.length, 0);

        // (a3) Negative control: non-superseded initThreeJS rejection MUST still reject and emit switch-error!
        initDef = createDeferred();
        const pRealFail = host.activate({ kind: 'vrm', modelPath: '/vrm/fail.vrm', forceUnmountOthers: false });
        await new Promise((r) => setImmediate(r));
        initDef.reject(new Error('initThreeJS-real-fail'));
        await assert.rejects(pRealFail, /initThreeJS-real-fail/);
        assert.equal(switchErrors.length, 1);
    } finally {
        hVrmInit.cleanup();
    }

    // (b) Live2D adapter mount() paused in ensurePIXIReady() superseded by direct loadModel(C):
    const hL2dInit = createProductionVmHarness({
        scripts: [
            'static/avatar/avatar-runtime-host.js',
            'static/live2d/live2d-core.js',
            'static/live2d/live2d-init.js',
        ],
    });
    try {
        const { win } = hL2dInit;
        const host = win.AvatarRuntimeHost;
        const switchErrors = [];
        host.subscribe((ev) => { if (ev.type === 'switch-error') switchErrors.push(ev); });

        let pixiDef = createDeferred();
        let mountLoadCalls = 0;
        const modelC = { name: 'C', destroyed: false };
        const mgr = win.live2dManager;
        mgr._activeLoadToken = 0;
        mgr.ensurePIXIReady = () => pixiDef.promise;
        mgr.loadModel = function mockLoad(p) {
            this._activeLoadToken += 1;
            if (p === '/C.model3.json') {
                this.currentModel = modelC;
                return Promise.resolve(modelC);
            }
            mountLoadCalls += 1;
            return Promise.resolve({ name: 'other', destroyed: false });
        };
        mgr.pauseRendering = () => {};
        mgr.resumeRendering = () => {};
        mgr.cleanupUI = () => {};

        // (b1) ensurePIXIReady rejects after direct loadModel(C) bumped _activeLoadToken:
        const pRej = host.activate({ kind: 'live2d', modelPath: '/A.model3.json', forceUnmountOthers: false });
        await new Promise((r) => setImmediate(r));
        await mgr.loadModel('/C.model3.json');
        pixiDef.reject(new Error('pixi-superseded-boom'));
        const resRej = await pRej;
        assert.equal(resRej.ok, false);
        assert.equal(resRej.stale, true, '22J-14b1: superseded ensurePIXIReady rejection must resolve stale');
        assert.equal(switchErrors.length, 0);
        assert.equal(mountLoadCalls, 0);
        assert.equal(mgr.currentModel, modelC);

        // (b2) ensurePIXIReady resolves after direct loadModel(C) bumped _activeLoadToken:
        pixiDef = createDeferred();
        const pRes = host.activate({ kind: 'live2d', modelPath: '/B.model3.json', forceUnmountOthers: false });
        await new Promise((r) => setImmediate(r));
        await mgr.loadModel('/C.model3.json');
        pixiDef.resolve();
        const resRes = await pRes;
        assert.equal(resRes.ok, false);
        assert.equal(resRes.stale, true, '22J-14b2: superseded ensurePIXIReady resolution must return stale before loadModel');
        assert.equal(mountLoadCalls, 0, '22J-14b2: must NOT call loadModel(B) after direct loadModel(C) superseded ensurePIXIReady');
        assert.equal(switchErrors.length, 0);

        // (b3) Negative control: non-superseded ensurePIXIReady rejection MUST still reject and emit switch-error!
        pixiDef = createDeferred();
        const pRealFail = host.activate({ kind: 'live2d', modelPath: '/fail.model3.json', forceUnmountOthers: false });
        await new Promise((r) => setImmediate(r));
        pixiDef.reject(new Error('pixi-real-fail'));
        await assert.rejects(pRealFail, /pixi-real-fail/);
        assert.equal(switchErrors.length, 1);
    } finally {
        hL2dInit.cleanup();
    }
});
