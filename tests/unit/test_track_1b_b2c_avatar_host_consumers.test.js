'use strict';
const { flatDomainScript } = require('../helpers/flat-domain-source.cjs');

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const REPO_ROOT = path.resolve(__dirname, '../..');
const {
    readMigratedPartSource,
    runMigratedPartInContext,
} = require(path.join(REPO_ROOT, 'static/app-part-test-utils.cjs'));

function readRepoFile(relPath) {
    if (relPath === 'static/app/app-buttons.js' || relPath === 'static/app/app-audio-playback.js') {
        return flatDomainScript(relPath);
    }
    if (relPath === 'static/app/app-character.js') return flatDomainScript(relPath);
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
        removeProperty(k) {
            styleProps.delete(k);
            if (k === 'pointer-events') this.pointerEvents = '';
            else delete this[k];
        },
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
    const docListeners = new Map();
    const doc = {
        body,
        head: makeFakeElement('head'),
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
        addEventListener(type, fn) {
            const list = docListeners.get(type) || [];
            list.push(fn);
            docListeners.set(type, list);
        },
        removeEventListener(type, fn) {
            const list = docListeners.get(type);
            if (!list) return;
            const idx = list.indexOf(fn);
            if (idx >= 0) list.splice(idx, 1);
        },
        dispatchEvent(evt) {
            const list = docListeners.get(evt?.type) || [];
            for (const fn of list.slice()) fn(evt);
            return true;
        },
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
        const script = relPath === 'static/app/app-chat-sync.js' ? flatDomainScript(relPath) : readRepoFile(relPath);
        vm.runInContext(script, ctx, { filename: path.join(REPO_ROOT, relPath) });
    }
    return { win, doc, ctx, sandbox, cleanup };
}

function createReloadHarness(t, kind) {
    const oldKind = kind === 'live2d' ? 'vrm' : 'live2d';
    const next = {
        success: true, model_type: kind === 'mmd' ? 'live3d' : kind,
        live3d_sub_type: kind === 'mmd' ? 'mmd' : '', model_path: '/next-' + kind,
        lighting: { outlineWidthScale: 1 },
    };
    const { win, doc, ctx, cleanup } = createHostVm(['static/avatar/avatar-runtime-host.js'], {
        lanlan_config: { lanlan_name: 'Neko', model_type: oldKind, lighting: { original: true } },
        appState: { isSwitchingCatgirl: false, _switchAttemptCounter: 1 },
        cubism4Model: '/old-live2d', vrmModel: '/old-vrm',
        fetch: async (url) => ({
            ok: true,
            json: async () => url.includes('page_config') ? next
                : url.endsWith('mmd_settings') ? { success: true, settings: { physics: { enabled: false } } } : {},
        }),
    });
    t.after(cleanup);
    const host = win.AvatarRuntimeHost;
    const refs = {}, calls = {}, loads = [], toasts = [], globalReads = [];
    for (const type of host.AVATAR_KINDS) {
        const ref = refs[type] = { current: {
            _activeLoadToken: 0,
            currentModel: { url: '/old-' + type },
            pixi_app: {}, getCurrentModel() { return this.currentModel; },
            async initThreeJS() {}, async loadUserPreferences() { return []; },
            async loadModel(url, options) {
                this._activeLoadToken++;
                loads.push({ type, url, options });
                this.currentModel = { url };
                return this.currentModel;
            },
            applySettings(settings) { this.settings = settings; },
        } };
        const entry = makeSimpleHostAdapter(type, ref);
        calls[type] = entry.calls;
        host.registerAdapter(entry.adapter);
        Object.defineProperty(win, type + 'Manager', {
            get() { globalReads.push(type); return null; }, configurable: true,
        });
    }
    host.markActive(oldKind);
    win.showStatusToast = message => toasts.push(message);
    win.loadPNGTuberAvatar = async (config, { resultTarget }) => {
        loads.push({ type: 'pngtuber', url: config.idle_image });
        host.markActive('pngtuber');
        Object.assign(resultTarget, { mounted: true, hostToken: host.getSwitchToken() });
    };
    const rt = {};
    runMigratedPartInContext('static/app/app-interpage/bootstrap-resources-and-model-reload.js', ctx, {
        repoRoot: REPO_ROOT,
    }).initBootstrapResourcesAndModelReload(rt);
    return { win, doc, ctx, rt, host, oldKind, next, refs, calls, loads, toasts, globalReads };
}

for (const kind of ['live2d', 'vrm', 'mmd', 'pngtuber']) {
    test('interpage reload, hide and resume use registered ' + kind + ' without reading detached globals', async t => {
        const { win, rt, host, refs, calls, oldKind, loads, toasts, globalReads } = createReloadHarness(t, kind);
        assert.equal(await rt.handleModelReload('Neko', { skipIdleRestore: true, throwOnError: true }), true);
        assert.equal(host.getActiveKind(), kind);
        assert.equal(host.getLatestRequestedKind(), kind);
        assert.deepEqual(loads.map(entry => [entry.type, entry.url]), [[kind, '/next-' + kind]]);
        assert.deepEqual(calls[oldKind].unmount, ['switch']);
        assert.deepEqual(calls[kind].unmount, []);
        assert.equal(calls[kind].resume, 1);
        if (kind === 'mmd') {
            assert.equal(refs.mmd.current.enablePhysics, false);
            assert.equal(refs.mmd.current.settings.physics.enabled, false);
            assert.equal(loads[0].options.ownsLoad(), true);
        }
        rt.handleHideMainUI();
        assert.equal(calls[kind].pause, 1);
        rt.handleShowMainUI();
        assert.equal(calls[kind].resume, 2);
        assert.equal(toasts.length, 1);
        assert.equal(win._modelReloadInFlight, false);
        assert.deepEqual(globalReads, []);
    });
}

test('VRM reload and repeated show release stale inline input suppression without clearing independent blocks', async t => {
    const { doc, rt } = createReloadHarness(t, 'vrm');
    const canvas = doc.getElementById('vrm-canvas');
    const container = doc.getElementById('vrm-container');
    container.style.pointerEvents = 'auto';
    canvas.style.pointerEvents = 'none';
    canvas.setAttribute('data-neko-pe-blocked', 'true');
    await rt.handleModelReload('Neko', { skipIdleRestore: true, throwOnError: true });
    assert.equal(container.style.pointerEvents, '');
    assert.equal(canvas.style.pointerEvents, '');
    assert.equal(canvas.getAttribute('data-neko-pe-blocked'), 'true');
    rt.handleHideMainUI();
    canvas.style.pointerEvents = 'none';
    rt.handleShowMainUI();
    assert.equal(container.style.pointerEvents, '');
    assert.equal(canvas.style.pointerEvents, '');
    assert.equal(canvas.getAttribute('data-neko-pe-blocked'), 'true');
});

for (const kind of ['live2d', 'vrm', 'mmd']) {
    test('interpage drops a retired ' + kind + ' manager before committing or touching its replacement', async t => {
        const { win, rt, refs, calls, host, toasts } = createReloadHarness(t, kind);
        let release;
        refs[kind].current.loadModel = () => new Promise(resolve => { release = resolve; });
        const op = rt.handleModelReload('Neko', { skipIdleRestore: true, throwOnError: true });
        await new Promise(resolve => setImmediate(resolve));
        const replacement = { currentModel: { url: '/winner' } };
        refs[kind].current = replacement;
        win.lanlan_config.model_type = 'pngtuber';
        release({ url: '/stale' });
        assert.equal(await op, false);
        assert.equal(win.lanlan_config.model_type, 'pngtuber');
        assert.equal(refs[kind].current, replacement);
        assert.equal(host.getSwitchToken(), 1);
        assert.deepEqual(toasts, []);
        assert.equal(calls[kind].resume, 0);
        assert.ok(Object.values(calls).every(record => record.unmount.length === 0));
    });

    test('interpage restores the previous runtime if ' + kind + ' fails before commit', async t => {
        const { win, rt, refs, calls, host, oldKind, toasts } = createReloadHarness(t, kind);
        refs[kind].current.loadModel = async () => { throw new Error('fixture failure'); };
        await assert.rejects(rt.handleModelReload('Neko', { throwOnError: true }), /fixture failure/);
        assert.equal(host.getActiveKind(), oldKind);
        assert.equal(win.lanlan_config.model_type, oldKind);
        assert.equal(win.lanlan_config.lighting.original, true);
        assert.equal(win.cubism4Model, '/old-live2d');
        assert.equal(win.vrmModel, '/old-vrm');
        assert.equal(win._modelReloadInFlight, false);
        assert.deepEqual(calls[oldKind].unmount, []);
        assert.equal(calls[oldKind].resume, 1);
        assert.equal(toasts.length, 1);
    });
}

test('a new host activation while unloading cannot be overwritten by an older reload', async t => {
    const { win, rt, host, toasts, calls } = createReloadHarness(t, 'vrm');
    host.getAdapter('live2d').unmount = async () => {
        await Promise.resolve();
        win.lanlan_config.model_type = 'pngtuber';
        host.markActive('pngtuber');
    };
    assert.equal(await rt.handleModelReload('Neko', { throwOnError: true }), false);
    assert.equal(host.getActiveKind(), 'pngtuber');
    assert.equal(win.lanlan_config.model_type, 'pngtuber');
    assert.deepEqual(calls.pngtuber.unmount, []);
    assert.deepEqual(toasts, []);
});

test('interpage manager globals are limited to bootstrapping and legacy adapter lookup', () => {
    const source = readMigratedPartSource('static/app/app-interpage/bootstrap-resources-and-model-reload.js', {
        repoRoot: REPO_ROOT, transpile: false,
    });
    const start = source.indexOf('function getAvatarRuntime(');
    const end = source.indexOf('function setAvatarRendering(', start);
    assert.ok(start >= 0 && end > start);
    const consumers = source.slice(0, start) + source.slice(end);
    const bootstrap = 'window.live2dManager = new window.Live2DManager();';
    assert.doesNotMatch(consumers.replace(bootstrap, ''), /window\.(?:live2d|vrm|mmd|pngtuber)Manager\b/);
});

test('interpage MMD owns its new token inside the real synchronous manager dispatch', async t => {
    const { rt, win, ctx, refs, host } = createReloadHarness(t, 'mmd');
    vm.runInContext(readRepoFile('static/mmd/mmd-manager.js'), ctx);
    const manager = refs.mmd.current = new win.MMDManager();
    manager._activeLoadToken = 8;
    manager.applySettings = () => {};
    const checks = [];
    let ownsLoad;
    let renderStarted = false;
    manager.core = {
        _startRenderLoop() { renderStarted = true; },
        async loadModel(url, options, token) {
            // Like MMDCore, check before the first await, then again after module import.
            ownsLoad = options.ownsLoad;
            checks.push(manager.isLoadCurrent(token, options));
            if (!checks[0]) return null;
            await Promise.resolve();
            checks.push(manager.isLoadCurrent(token, options));
            manager.currentModel = { url };
            return manager.currentModel;
        },
    };
    const loaded = await rt.handleModelReload('Neko', { skipIdleRestore: true, throwOnError: true });
    assert.deepEqual(checks, [true, true]);
    assert.equal(loaded, true);
    assert.equal(host.getActiveKind(), 'mmd');
    assert.equal(manager._activeLoadToken, 9);
    assert.equal(renderStarted, true);
    assert.equal(ownsLoad(), true);
    manager._activeLoadToken++;
    assert.equal(ownsLoad(), false, 'the next load retires this request');
});

for (const kind of ['mmd', 'vrm', 'live2d']) {
    test('interpage does not adopt a reentrant ' + kind + ' load on the same manager', async t => {
        const { rt, refs, calls, oldKind, toasts } = createReloadHarness(t, kind);
        const manager = refs[kind].current;
        const load = manager.loadModel;
        manager.loadModel = function (url, options) {
            const first = load.call(this, url, options);
            // A synchronous listener starts another load before the first call returns.
            load.call(this, '/newer');
            return first;
        };
        assert.equal(await rt.handleModelReload('Neko', { skipIdleRestore: true }), false);
        assert.equal(manager.currentModel.url, '/newer');
        assert.deepEqual(calls[oldKind].unmount, []);
        assert.equal(calls[kind].resume, 0);
        assert.deepEqual(toasts, []);
    });
}

test('interpage MMD rechecks its original token after the last synchronous setup callback', async t => {
    const { rt, win, refs, loads, calls, toasts } = createReloadHarness(t, 'mmd');
    const manager = refs.mmd.current;
    win.MMDLoadingOverlay = {
        update(_id, { stage }) {
            if (stage !== 'model') return;
            manager._activeLoadToken++;
            manager.currentModel = { url: '/newer' };
        },
    };
    assert.equal(await rt.handleModelReload('Neko', { skipIdleRestore: true }), false);
    assert.deepEqual(loads, []);
    assert.equal(manager.currentModel.url, '/newer');
    assert.deepEqual(calls.live2d.unmount, []);
    assert.deepEqual(toasts, []);
});

test('a later load on the same manager wins even if the old promise resolves successfully', async t => {
    const { rt, refs, calls, toasts } = createReloadHarness(t, 'vrm');
    const manager = refs.vrm.current;
    let finish;
    manager.loadModel = () => {
        manager._activeLoadToken++;
        return new Promise(resolve => { finish = resolve; });
    };
    const reload = rt.handleModelReload('Neko');
    await new Promise(resolve => setImmediate(resolve));
    manager._activeLoadToken++;
    manager.currentModel = { url: '/newer' };
    finish({ url: '/superseded' });
    assert.equal(await reload, false);
    assert.deepEqual(calls.live2d.unmount, []);
    assert.equal(manager.currentModel.url, '/newer');
    assert.equal(calls.vrm.resume, 0);
    assert.deepEqual(toasts, []);
});

test('an adapter cleanup failure cannot roll back a successfully loaded model to a retired one', async t => {
    const { host, rt, win } = createReloadHarness(t, 'mmd');
    host.getAdapter('live2d').unmount = () => { throw new Error('retired renderer'); };
    assert.equal(await rt.handleModelReload('Neko', { throwOnError: true }), true);
    assert.equal(host.getActiveKind(), 'mmd');
    assert.equal(win.lanlan_config.live3d_sub_type, 'mmd');
});

test('temporary reloads keep the previous renderer mounted for a later restore', async t => {
    const { rt, host, calls, next, win } = createReloadHarness(t, 'live2d');
    assert.equal(await rt.handleModelReload('Neko', { temporaryConfig: next, skipIdleRestore: true }), true);
    assert.equal(host.getActiveKind(), 'live2d');
    assert.equal(win.__nekoTemporaryAvatarOverrideActive, true);
    assert.deepEqual(calls.vrm.unmount, []);
    assert.equal(calls.vrm.pause, 1);
});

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
                if (opts?.skipMarkActive !== true) {
                    win.AvatarRuntimeHost.markActive('pngtuber', { source: 'pngtuber-load' });
                }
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
        doc.getElementById('vrm-container').style.pointerEvents = 'auto';
        await win.handleCatgirlSwitch('BobVrm', 'Alice');
        assert.equal(win.lanlan_config.lanlan_name, 'BobVrm');
        assert.equal(host.getActiveKind(), 'vrm', 'VRM switch commit must mark vrm active on AvatarRuntimeHost');
        assert.ok(l2dReg.calls.unmount.length >= 1 || pngReg.calls.unmount.length > beforeVrmCalls, 'VRM commit must coordinate unmountOthers through AvatarRuntimeHost');
        assert.equal(doc.getElementById('vrm-container').style.display, 'block');
        assert.equal(doc.getElementById('vrm-container').style.pointerEvents, '', 'direct switches must restore the CSS click-through default');

        // (C) Healthy VRM -> PNGTuber switch commits pngtuber on AvatarRuntimeHost and unmounts VRM.
        const markActiveCalls = [];
        const origMarkActive = host.markActive;
        host.markActive = function wrappedMarkActive(kind, meta) {
            markActiveCalls.push({ kind, source: meta?.source || '' });
            return origMarkActive.call(this, kind, meta);
        };
        const vrmUnmountsBeforePng = vrmReg.calls.unmount.length;
        await win.handleCatgirlSwitch('CarolPng', 'BobVrm');
        assert.equal(win.lanlan_config.lanlan_name, 'CarolPng');
        assert.equal(host.getActiveKind(), 'pngtuber', 'PNGTuber switch commit must mark pngtuber active on AvatarRuntimeHost');
        assert.ok(
            markActiveCalls.some((c) => c.kind === 'pngtuber' && c.source === 'character-switch'),
            'PNGTuber commit must come from character-switch when loadPNGTuberAvatar honors skipMarkActive: true',
        );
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
    let hostActiveKind = '';
    let hostLatestKind = '';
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
            getActiveKind: () => hostActiveKind,
            getLatestRequestedKind: () => hostLatestKind,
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

        // (A) resultTarget.stale === true -> early return false (so terminal-control keeps modelUnverified=true),
        //     no overwrite, no unmountOthers, no toast, no catch rollback.
        win.loadPNGTuberAvatar = async (_cfg, opts) => {
            assert.ok(opts && typeof opts.resultTarget === 'object', 'must forward resultTarget to loadPNGTuberAvatar');
            hostToken += 1;
            win.lanlan_config.model_type = 'live3d';
            win.lanlan_config.live3d_sub_type = 'mmd';
            opts.resultTarget.stale = true;
            opts.resultTarget.mounted = false;
            return null;
        };
        const staleReturn = await rt.handleModelReload('Neko', { throwOnError: true });
        assert.equal(staleReturn, false, 'stale PNGTuber reload must return false to direct caller (not undefined)');
        assert.equal(win._lastModelReloadResult, false);
        assert.equal(win.lanlan_config.model_type, 'live3d');
        assert.equal(win.lanlan_config.live3d_sub_type, 'mmd');
        assert.equal(win.lanlan_config.pngtuber.idle_image, '/keep.png');
        assert.deepEqual(unmountCalls, []);
        assert.deepEqual(toasts, []);

        // (A2) resultTarget.aborted === true -> early return false without throwing or failure toast.
        win._lastModelReloadKey = '';
        win._lastModelReloadAt = 0;
        win.lanlan_config.model_type = 'live2d';
        win.lanlan_config.live3d_sub_type = '';
        win.loadPNGTuberAvatar = async (_cfg, opts) => {
            opts.resultTarget.stale = false;
            opts.resultTarget.aborted = true;
            opts.resultTarget.reason = 'aborted-by-user';
            return null;
        };
        const abortedReturn = await rt.handleModelReload('Neko', { throwOnError: true });
        assert.equal(abortedReturn, false, 'aborted PNGTuber reload must return false to direct caller');
        assert.equal(win._lastModelReloadResult, false);
        assert.deepEqual(toasts, []);

        // (A3-1) Unrelated startup markActive of the *previous* kind during page_config fetch must NOT abort PNGTuber reload.
        win._lastModelReloadKey = '';
        win._lastModelReloadAt = 0;
        win.lanlan_config.model_type = 'live2d';
        win.lanlan_config.live3d_sub_type = '';
        hostActiveKind = '';
        hostLatestKind = '';
        const origFetch = ctx.fetch;
        ctx.fetch = async (...args) => {
            hostToken += 1;
            hostActiveKind = 'live2d';
            hostLatestKind = 'live2d';
            return origFetch(...args);
        };
        let loadCalledOnStartupMarkActive = false;
        win.loadPNGTuberAvatar = async (_cfg, opts) => {
            loadCalledOnStartupMarkActive = true;
            hostToken += 1;
            hostActiveKind = 'pngtuber';
            hostLatestKind = 'pngtuber';
            opts.resultTarget.mounted = true;
            opts.resultTarget.hostToken = hostToken;
            return {};
        };
        await rt.handleModelReload('Neko', { throwOnError: true, suppressToast: true });
        ctx.fetch = origFetch;
        assert.equal(loadCalledOnStartupMarkActive, true, 'startup markActive(oldKind) must not drop user PNGTuber reload');
        assert.equal(win._lastModelReloadResult, true);
        assert.equal(win.lanlan_config.model_type, 'pngtuber');

        // (A3-2) True ownership transfer during page_config fetch (host switches to third kind) -> return false.
        win._lastModelReloadKey = '';
        win._lastModelReloadAt = 0;
        win.lanlan_config.model_type = 'live2d';
        win.lanlan_config.live3d_sub_type = '';
        hostActiveKind = 'live2d';
        hostLatestKind = 'live2d';
        ctx.fetch = async (...args) => {
            hostToken += 1;
            hostActiveKind = 'vrm';
            hostLatestKind = 'vrm';
            return origFetch(...args);
        };
        let loadCalledOnFetchStale = false;
        win.loadPNGTuberAvatar = async () => {
            loadCalledOnFetchStale = true;
            return null;
        };
        const fetchStaleReturn = await rt.handleModelReload('Neko', { throwOnError: true });
        ctx.fetch = origFetch;
        assert.equal(fetchStaleReturn, false, 'fetch-time stale PNGTuber reload must return false');
        assert.equal(loadCalledOnFetchStale, false);
        assert.deepEqual(toasts, []);

        // (A4) Stale result without ownership transfer must restore model_type symmetrically with aborted.
        win._lastModelReloadKey = '';
        win._lastModelReloadAt = 0;
        win.lanlan_config.model_type = 'live2d';
        win.lanlan_config.live3d_sub_type = '';
        hostActiveKind = 'live2d';
        hostLatestKind = 'live2d';
        win.loadPNGTuberAvatar = async (_cfg, opts) => {
            opts.resultTarget.stale = true;
            return null;
        };
        const unownedStaleReturn = await rt.handleModelReload('Neko', { throwOnError: true });
        assert.equal(unownedStaleReturn, false);
        assert.equal(win.lanlan_config.model_type, 'live2d', 'untransferred stale PNGTuber reload must restore old model_type');
        assert.deepEqual(toasts, []);
        hostActiveKind = '';
        hostLatestKind = '';

        // (B) Non-stale load-failed -> throws into catch rollback and shows failure toast.
        win._lastModelReloadKey = '';
        win._lastModelReloadAt = 0;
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

    // Verify hidden real PNGTuberManager.getCaptureDrawable() === null does NOT leak m.image fallback.
    const hiddenPngMgr = {
        _reviewedHidden: true,
        image: legacyDecoyCanvas,
        getCaptureDrawable: () => null,
    };
    const { win: hidWin, doc: hidDoc, cleanup: cleanupHid } = createHostVm(
        [
            'static/visit/crop-geometry.js',
            'static/visit/parent-bridge.js',
        ],
        {
            innerWidth: 1280,
            innerHeight: 720,
            lanlan_config: { model_type: 'pngtuber' },
            pngtuberManager: hiddenPngMgr,
        }
    );
    try {
        const hidFrames = [];
        const hidBridge = hidWin.NekoVisitParentBridge.createParentBridge({
            window: hidWin,
            document: hidDoc,
            now: () => 5000,
            setInterval: () => 1,
            clearInterval() {},
            setTimeout: () => 1,
            clearTimeout() {},
        });
        hidBridge.onStateChange({ type: 'visit_state_change', action: 'pending', side: 'guest', visit_id: 'bcdefghijklmnopqrstuvw' });
        const hidFrame = hidBridge._state.frame;
        assert.ok(hidFrame, 'hidden png guest pending must create transport iframe');
        hidFrame.contentWindow = {
            postMessage() {},
            __nekoVisitFrameSink: {
                setAuthToken() {},
                onFrame(src) { hidFrames.push(src); return true; },
            },
        };
        hidBridge._state.ready = true;
        hidBridge._state.sink = hidFrame.contentWindow.__nekoVisitFrameSink;
        hidBridge._state.phase = 'active';
        hidBridge._state.publishing = true;
        hidBridge._state.rect = null;
        hidBridge._state.lastCropAt = -Infinity;
        hidBridge._tick(true);
        assert.equal(hidFrames.length, 0, 'hidden PNGTuberManager.getCaptureDrawable()===null must not fall back to raw m.image');
    } finally {
        cleanupHid();
    }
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

    // Visible Live2D (e.g. after VRM->Live2D hot reload or tutorial temporary Live2D) must win
    // over a stale AvatarRuntimeHost activeKind='vrm' so lip-sync does not target hidden VRM.
    audDoc.getElementById('mmd-container').style.display = 'none';
    audDoc.getElementById('vrm-container').style.display = 'none';
    audDoc.getElementById('live2d-container').style.display = 'block';
    audWin.lanlan_config.model_type = 'live2d';
    audWin.lanlan_config.live3d_sub_type = '';
    audHost.markActive('vrm', { source: 'stale-vrm-before-live2d-hot-reload' });
    const vrmStopsBeforeLive2d = hostVrmLipStops.length;
    audWin.appAudioPlayback.clearAudioQueueWithoutDecoderReset();
    assert.equal(hostVrmLipStops.length, vrmStopsBeforeLive2d, 'visible Live2D must prevent stale host kind from targeting hidden VRM');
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

test('6. Review regression (#1283 #1 + #1285 #3): app-character PNGTuber->PNGTuber success, early failure rollback, and aborted guard', async () => {
    const oldSocket = { readyState: 1, close() { this.readyState = 3; } };
    const pngState = {
        _renderingPaused: false,
        _goodbyeClicked: false,
        _isDisposed: false,
        _isInReturnState: false,
        pauseCalls: 0,
        resumeCalls: 0,
        hideCalls: 0,
        showCalls: 0,
        pauseRendering() {
            this.pauseCalls += 1;
            this._renderingPaused = true;
        },
        resumeRendering() {
            this.resumeCalls += 1;
            this._renderingPaused = false;
        },
        hide() { this.hideCalls += 1; },
        show() { this.showCalls += 1; },
        setLocked() {},
    };
    let fetchShouldFail = false;
    let pngLoadMode = 'ok';
    let simulateNewSocket = true;
    const toasts = [];
    const { win, cleanup } = createHostVm(
        [
            'static/avatar/avatar-runtime-host.js',
            'static/app/app-character.js',
        ],
        {
            WebSocket: { OPEN: 1, CLOSING: 2, CLOSED: 3 },
            appState: {
                socket: oldSocket,
                isSwitchingCatgirl: false,
                _switchAttemptCounter: 0,
                _currentSwitchAttemptId: null,
                _pendingCatgirlSwitch: null,
                isRecording: false,
                incomingAudioEpoch: 0,
                incomingAudioBlobQueue: [],
                pendingAudioChunkMetaQueue: [],
            },
            appConst: {},
            appUtils: { isMobile: () => false },
            lanlan_config: { lanlan_name: 'PngA', model_type: 'pngtuber', live3d_sub_type: '', pngtuber: { idle_image: '/a.png' } },
            PNGTuberManager: function StubPNGTuberManager() {},
            pngtuberManager: pngState,
            showStatusToast(msg) { toasts.push(String(msg)); },
            invalidatePendingMusicSearch() {},
            clearAudioQueue: async () => {},
            connectWebSocket() {
                if (simulateNewSocket) {
                    win.appState.socket = { readyState: 1, close() { this.readyState = 3; } };
                }
            },
            loadPNGTuberAvatar: async (cfg, opts) => {
                if (pngLoadMode === 'aborted') {
                    opts.resultTarget.aborted = true;
                    opts.resultTarget.mounted = false;
                    opts.resultTarget.reason = 'model-manager-type-mismatch';
                    return pngState;
                }
                // Real PNGTuberManager.load/show does NOT clear _renderingPaused
                pngState.show();
                opts.resultTarget.mounted = true;
                opts.resultTarget.stale = false;
                return pngState;
            },
            fetch: async (url) => {
                if (String(url).includes('/api/characters')) {
                    if (fetchShouldFail) return { ok: false, status: 500, json: async () => ({}) };
                    return {
                        ok: true,
                        json: async () => ({
                            '猫娘': {
                                PngA: { model_type: 'pngtuber', pngtuber: { idle_image: '/a.png' }, _reserved: { character_uid: 'uid-pa' } },
                                PngB: { model_type: 'pngtuber', pngtuber: { idle_image: '/b.png' }, _reserved: { character_uid: 'uid-pb' } },
                                PngC: { model_type: 'pngtuber', pngtuber: { idle_image: '/c.png' }, _reserved: { character_uid: 'uid-pc' } },
                            },
                        }),
                    };
                }
                return { ok: true, json: async () => ({ success: true }) };
            },
        }
    );
    try {
        const host = win.AvatarRuntimeHost;
        host.registerAdapter(makeSimpleHostAdapter('pngtuber', { current: pngState }).adapter);
        host.markActive('pngtuber', { source: 'init' });

        // (A) Normal PNGTuber A -> PNGTuber B switch must resume singleton pngtuberManager!
        const okSwitch = await win.handleCatgirlSwitch('PngB', 'PngA');
        assert.equal(okSwitch, true, 'PNGTuber A -> B switch must succeed');
        assert.equal(pngState._renderingPaused, false, 'PNGTuber singleton must NOT stay paused after successful switch');
        assert.ok(pngState.resumeCalls >= 1, 'PNGTuber success path must invoke resumeRendering()');

        // (B) Early failure rollback on PNGTuber must restore _renderingPaused = false and preserve socket.
        const sockBeforeFail = win.appState.socket;
        fetchShouldFail = true;
        const failSwitch = await win.handleCatgirlSwitch('PngC', 'PngB');
        fetchShouldFail = false;
        assert.equal(failSwitch, false, 'early fetch failure must return false');
        assert.equal(win.appState.socket, sockBeforeFail, 'early failure must keep old socket');
        assert.equal(pngState._renderingPaused, false, 'PNGTuber early-failure rollback must resume rendering');

        // (C) loadPNGTuberAvatar returning aborted:true must throw and fail instead of falsely committing.
        pngLoadMode = 'aborted';
        simulateNewSocket = false;
        const abortedSwitch = await win.handleCatgirlSwitch('PngC', 'PngB');
        pngLoadMode = 'ok';
        assert.equal(abortedSwitch, false, 'aborted PNGTuber switch load must NOT commit');
        assert.equal(win.lanlan_config.lanlan_name, 'PngB', 'aborted PNGTuber switch must roll back lanlan_name');
        assert.equal(pngState._renderingPaused, false, 'aborted rollback must leave PNGTuber unpaused');
    } finally {
        cleanup();
    }
});

test('7. Review regression (#1283 #2): app-character MMD early failure, _mmdDeferredDispose rollback, and watchdog rollback all resume MMD rendering', async () => {
    const oldSocket = { readyState: 1, close() { this.readyState = 3; } };
    const mmdState = {
        _isDisposed: false,
        _goodbyeClicked: false,
        _isInReturnState: false,
        _shouldRender: true,
        _animationFrameId: 101,
        currentModel: { mesh: { id: 'mmd-mesh' }, url: '/mmd/a.pmx' },
        pauseCalls: 0,
        resumeCalls: 0,
        setupBtnCalls: 0,
        disposeCalls: 0,
        pauseRendering() {
            this.pauseCalls += 1;
            this._shouldRender = false;
            this._animationFrameId = null;
        },
        resumeRendering() {
            this.resumeCalls += 1;
            this._shouldRender = true;
            this._animationFrameId = 200 + this.resumeCalls;
        },
        setupFloatingButtons() { this.setupBtnCalls += 1; },
        dispose() { this.disposeCalls += 1; this._isDisposed = true; },
    };
    let fetchMode = 'fail';
    let clearAudioMode = 'ok';
    let clearAudioResolver = null;
    let capturedWatchdog = null;
    const { win, doc, cleanup } = createHostVm(
        [
            'static/avatar/avatar-runtime-host.js',
            'static/app/app-character.js',
        ],
        {
            WebSocket: { OPEN: 1, CLOSING: 2, CLOSED: 3 },
            appState: {
                socket: oldSocket,
                isSwitchingCatgirl: false,
                _switchAttemptCounter: 0,
                _currentSwitchAttemptId: null,
                _pendingCatgirlSwitch: null,
                isRecording: false,
                incomingAudioEpoch: 0,
                incomingAudioBlobQueue: [],
                pendingAudioChunkMetaQueue: [],
            },
            appConst: {},
            appUtils: { isMobile: () => false },
            lanlan_config: { lanlan_name: 'MmdA', model_type: 'live3d', live3d_sub_type: 'mmd' },
            mmdManager: mmdState,
            showStatusToast() {},
            invalidatePendingMusicSearch() {},
            clearAudioQueue: async () => {
                if (clearAudioMode === 'throw') throw new Error('audio_clear_failed');
                if (clearAudioMode === 'hang') {
                    await new Promise((r) => { clearAudioResolver = r; });
                }
            },
            connectWebSocket() {},
            fetch: async (url) => {
                if (String(url).includes('/api/characters')) {
                    if (fetchMode === 'fail') return { ok: false, status: 500, json: async () => ({}) };
                    return {
                        ok: true,
                        json: async () => ({
                            '猫娘': {
                                MmdA: { model_type: 'live3d', live3d_sub_type: 'mmd', mmd: '/mmd/a.pmx', _reserved: { character_uid: 'uid-ma' } },
                                LiveB: { model_type: 'live2d', live2d: '/l2d/b.model3.json', _reserved: { character_uid: 'uid-lb' } },
                            },
                        }),
                    };
                }
                return { ok: true, json: async () => ({ success: true }) };
            },
        },
        {
            setTimeout: (fn, ms, ...args) => {
                if (ms === 45000) {
                    capturedWatchdog = fn;
                    return 999999;
                }
                return global.setTimeout(fn, ms, ...args);
            },
            clearTimeout: (id) => {
                if (id !== 999999) global.clearTimeout(id);
            },
        }
    );
    try {
        doc.getElementById('mmd-container').style.display = 'block';
        const host = win.AvatarRuntimeHost;
        const mmdReg = makeSimpleHostAdapter('mmd', { current: mmdState }, {
            isMounted: () => Boolean(
                !mmdState._isDisposed
                && mmdState.currentModel?.mesh
                && mmdState._shouldRender !== false
                && doc.getElementById('mmd-container').style.display !== 'none'
                && !doc.getElementById('mmd-container').classList.contains('hidden')
            ),
        });
        host.registerAdapter(mmdReg.adapter);
        host.markActive('mmd', { source: 'init' });

        // (A) Early failure before MMD cleanup
        assert.equal(mmdReg.adapter.isMounted(), true);
        const r1 = await win.handleCatgirlSwitch('LiveB', 'MmdA');
        assert.equal(r1, false);
        assert.equal(mmdState._shouldRender, true, 'MMD early failure rollback must restore _shouldRender=true');
        assert.ok(mmdState._animationFrameId != null, 'MMD early failure rollback must restart animation frame');
        assert.equal(mmdReg.adapter.isMounted(), true, 'mmdAdapter.isMounted() must stay true after early failure rollback');

        // (B) Failure after _mmdDeferredDispose is armed (before connectWebSocket)
        fetchMode = 'ok';
        clearAudioMode = 'throw';
        const r2 = await win.handleCatgirlSwitch('LiveB', 'MmdA');
        assert.equal(r2, false);
        assert.equal(mmdState.disposeCalls, 0, '_mmdDeferredDispose must NOT be disposed on rollback');
        assert.equal(doc.getElementById('mmd-container').classList.contains('hidden'), false);
        assert.equal(mmdState._shouldRender, true, '_restoreDeferredMmdUi must restore _shouldRender=true');
        assert.ok(mmdState._animationFrameId != null, '_restoreDeferredMmdUi must restart animation frame');
        assert.equal(mmdReg.adapter.isMounted(), true, 'mmdAdapter.isMounted() must be true after deferred MMD rollback');

        // (C) Watchdog early rollback (before connectWebSocket) must also resume MMD rendering
        capturedWatchdog = null;
        clearAudioMode = 'hang';
        const hangPromise = win.handleCatgirlSwitch('LiveB', 'MmdA');
        await new Promise((r) => global.setTimeout(r, 20));
        assert.equal(typeof capturedWatchdog, 'function', 'watchdog timer must be armed');
        assert.equal(mmdState._shouldRender, false, 'MMD should be paused while switch is in flight');
        capturedWatchdog();
        assert.equal(mmdState._shouldRender, true, 'watchdog early rollback must resume MMD _shouldRender=true');
        assert.ok(mmdState._animationFrameId != null, 'watchdog early rollback must restart MMD render loop');
        assert.equal(mmdReg.adapter.isMounted(), true, 'mmdAdapter.isMounted() must be true after watchdog rollback');
        if (clearAudioResolver) clearAudioResolver();
        await hangPromise;
    } finally {
        cleanup();
    }
});

test('8. Review regression (#1283 #3): app-character async unmountOthers hang superseded by watchdog + RoleB cannot overwrite RoleB commit', async () => {
    const oldSocket = { readyState: 1, close() { this.readyState = 3; } };
    const commits = [];
    const scopes = [];
    const agentResets = [];
    const toasts = [];
    let releaseRoleAUnmount = null;
    let roleAUnmountStarted = null;
    const roleAUnmountReady = new Promise((r) => { roleAUnmountStarted = r; });

    const pngMgr = {
        _renderingPaused: false,
        _goodbyeClicked: false,
        pauseRendering() { this._renderingPaused = true; },
        resumeRendering() { this._renderingPaused = false; },
        hide() {},
        show() {},
        setLocked() {},
    };
    let capturedWatchdog = null;

    const { win, cleanup } = createHostVm(
        [
            'static/avatar/avatar-runtime-host.js',
            'static/app/app-character.js',
        ],
        {
            WebSocket: { OPEN: 1, CLOSING: 2, CLOSED: 3 },
            appState: {
                socket: oldSocket,
                isSwitchingCatgirl: false,
                _switchAttemptCounter: 0,
                _currentSwitchAttemptId: null,
                _pendingCatgirlSwitch: null,
                isRecording: false,
                incomingAudioEpoch: 0,
                incomingAudioBlobQueue: [],
                pendingAudioChunkMetaQueue: [],
            },
            appConst: {},
            appUtils: { isMobile: () => false },
            lanlan_config: { lanlan_name: 'InitRole', model_type: 'live2d', live3d_sub_type: '' },
            PNGTuberManager: function StubPNGTuberManager() {},
            pngtuberManager: pngMgr,
            showStatusToast(msg) { toasts.push(String(msg)); },
            invalidatePendingMusicSearch() {},
            clearAudioQueue: async () => {},
            connectWebSocket() {
                win.appState.socket = { readyState: 1, close() { this.readyState = 3; } };
            },
            appChatAvatarState: {
                beginCharacterSwitch() {},
                rollbackCharacterSwitch() {},
                commitCharacterSwitch(attemptId, info) { commits.push({ attemptId, name: info.name }); },
            },
            appChatAvatar: {
                onCharacterScopeCommitted(name, rev) { scopes.push({ name, rev }); },
            },
            resetAgentUiForCharacterSwitch(name) { agentResets.push(name); },
            loadPNGTuberAvatar: async (_cfg, opts) => {
                opts.resultTarget.mounted = true;
                opts.resultTarget.stale = false;
                return pngMgr;
            },
            fetch: async (url) => {
                if (String(url).includes('/api/characters')) {
                    return {
                        ok: true,
                        json: async () => ({
                            '猫娘': {
                                InitRole: { model_type: 'live2d', live2d: '/init.model3.json', _reserved: { character_uid: 'uid-init' } },
                                RoleA: { model_type: 'pngtuber', pngtuber: { idle_image: '/a.png' }, _reserved: { character_uid: 'uid-a' } },
                                RoleB: { model_type: 'pngtuber', pngtuber: { idle_image: '/b.png' }, _reserved: { character_uid: 'uid-b' } },
                            },
                        }),
                    };
                }
                return { ok: true, json: async () => ({ success: true }) };
            },
        },
        {
            setTimeout: (fn, ms, ...args) => {
                if (ms === 45000) {
                    capturedWatchdog = fn;
                    return 888888;
                }
                return global.setTimeout(fn, ms, ...args);
            },
            clearTimeout: (id) => {
                if (id !== 888888) global.clearTimeout(id);
            },
        }
    );
    try {
        const host = win.AvatarRuntimeHost;
        let hangFirstUnmount = true;
        host.registerAdapter(makeSimpleHostAdapter('live2d', { current: { removeModel: async () => {} } }, {
            isMounted: () => true,
            unmount: () => {
                if (hangFirstUnmount) {
                    hangFirstUnmount = false;
                    roleAUnmountStarted();
                    return new Promise((r) => { releaseRoleAUnmount = r; });
                }
            },
        }).adapter);
        host.registerAdapter(makeSimpleHostAdapter('pngtuber', { current: pngMgr }).adapter);
        host.markActive('live2d', { source: 'init' });

        // Start RoleA switch; it will hang on commitHost.unmountOthers BEFORE switchHasCommitted = true
        const roleAPromise = win.handleCatgirlSwitch('RoleA', 'InitRole');
        await roleAUnmountReady;
        assert.equal(commits.length, 0, 'RoleA must NOT commit before async unmountOthers settles');

        // Watchdog fires, releases lock, and RoleB switches and commits cleanly
        capturedWatchdog();
        const roleBResult = await win.handleCatgirlSwitch('RoleB', 'RoleA');
        assert.equal(roleBResult, true, 'RoleB switch must succeed');
        const commitsAfterB = commits.map((c) => c.name);
        const scopesAfterB = scopes.map((s) => s.name);
        const agentResetsAfterB = agentResets.slice();
        assert.equal(commitsAfterB[commitsAfterB.length - 1], 'RoleB', 'RoleB must be the latest committed character');
        assert.equal(scopesAfterB[scopesAfterB.length - 1], 'RoleB', 'RoleB must be the latest committed scope');
        assert.equal(agentResetsAfterB[agentResetsAfterB.length - 1], 'RoleB', 'RoleB must be the latest agent reset');

        // Now RoleA's hung unmountOthers resolves — RoleA MUST detect stale via throwIfStale() and NOT overwrite RoleB!
        releaseRoleAUnmount();
        await roleAPromise;
        assert.deepEqual(commits.map((c) => c.name), commitsAfterB, 'stale RoleA must NOT overwrite RoleB commitCharacterSwitch');
        assert.deepEqual(scopes.map((s) => s.name), scopesAfterB, 'stale RoleA must NOT overwrite RoleB onCharacterScopeCommitted');
        assert.deepEqual(agentResets, agentResetsAfterB, 'stale RoleA must NOT overwrite RoleB resetAgentUiForCharacterSwitch');
        assert.equal(toasts.some((m) => m.includes('已切换到 RoleA')), false, 'stale RoleA must NOT emit stale switched toast');
    } finally {
        cleanup();
    }
});

test('9. Review regression (#1283 #4 + #1285 #2A/#2B): interpage PNGTuber hot reload prevents unmountOthers pollution, settle-microtask TOCTOU unmount, and aborted model_type corruption', async () => {
    function createInterpageHarness() {
        const doc = makeFakeDocument();
        const bus = createWindowEventBus();
        const tTimeouts = new Set();
        const tIntervals = new Set();
        const toasts = [];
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
                pngtuber: { idle_image: '/existing.png' },
            },
            vrmModel: '/user_vrm/winner.vrm',
            cubism4Model: '/l2d/old.model3.json',
            mmdModel: '',
            showStatusToast(msg) { toasts.push(String(msg)); },
            console: { log() {}, info() {}, warn() {}, error() {}, debug() {} },
            setTimeout: (fn, ms, ...args) => {
                const id = global.setTimeout(() => { tTimeouts.delete(id); fn(...args); }, ms);
                tTimeouts.add(id);
                return id;
            },
            clearTimeout: (id) => { tTimeouts.delete(id); global.clearTimeout(id); },
            setInterval: (fn, ms, ...args) => {
                const id = global.setInterval(fn, ms, ...args);
                tIntervals.add(id);
                return id;
            },
            clearInterval: (id) => { tIntervals.delete(id); global.clearInterval(id); },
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
                    model_path: '/stale_png.png',
                    pngtuber: { idle_image: '/stale_png.png' },
                }),
            }),
        });
        vm.runInContext(readRepoFile('static/avatar/avatar-runtime-host.js'), ctx, {
            filename: path.join(REPO_ROOT, 'static/avatar/avatar-runtime-host.js'),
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
        const modExports = runMigratedPartInContext(
            'static/app/app-interpage/bootstrap-resources-and-model-reload.js',
            ctx,
            { repoRoot: REPO_ROOT }
        );
        modExports.initBootstrapResourcesAndModelReload(rt);
        return {
            win,
            doc,
            rt,
            host: win.AvatarRuntimeHost,
            toasts,
            cleanup() {
                for (const id of tTimeouts) global.clearTimeout(id);
                for (const id of tIntervals) global.clearInterval(id);
            },
        };
    }

    // (A) #1283 #4: Competing switch advances host switchToken during async unmountOthers -> must NOT pollute lanlan_config.pngtuber or vrmModel!
    {
        const h = createInterpageHarness();
        try {
            let releaseUnmount = null;
            const unmountStarted = new Promise((r) => {
                h.host.registerAdapter(makeSimpleHostAdapter('vrm', { current: {} }, {
                    isMounted: () => true,
                    unmount: () => new Promise((resolve) => {
                        releaseUnmount = resolve;
                        r();
                    }),
                }).adapter);
            });
            h.host.registerAdapter(makeSimpleHostAdapter('pngtuber', { current: {} }).adapter);
            h.host.markActive('vrm', { source: 'init' });
            h.win.loadPNGTuberAvatar = async (_cfg, opts) => {
                h.host.markActive('pngtuber', { source: 'pngtuber-load' });
                opts.resultTarget.mounted = true;
                opts.resultTarget.stale = false;
                return {};
            };
            const reloadPromise = h.rt.handleModelReload('Neko');
            await unmountStarted;
            // Competing winner switches to VRM while unmountOthers is pending
            h.host.markActive('vrm', { source: 'winner-during-unmount' });
            h.win.lanlan_config.model_type = 'vrm';
            releaseUnmount();
            await reloadPromise;
            assert.equal(h.win._lastModelReloadResult, false, 'stale unmountOthers must return false');
            assert.equal(h.win.lanlan_config.pngtuber.idle_image, '/existing.png', 'lanlan_config.pngtuber must NOT be polluted before unmountOthers settles');
            assert.equal(h.win.vrmModel, '/user_vrm/winner.vrm', 'vrmModel must NOT be cleared when unmountOthers becomes stale');
            assert.equal(h.toasts.length, 0, 'stale unmountOthers must emit 0 toasts');
        } finally {
            h.cleanup();
        }
    }

    // (B) #1285 #2A: Competing winner calls markActive('vrm') right at loadPNGTuberAvatar settle (TOCTOU) -> must NOT unmount VRM or overwrite vrmModel/model_type!
    {
        const h = createInterpageHarness();
        try {
            let vrmUnmountCalls = 0;
            h.host.registerAdapter(makeSimpleHostAdapter('vrm', { current: {} }, {
                isMounted: () => true,
                unmount: () => { vrmUnmountCalls += 1; },
            }).adapter);
            h.host.registerAdapter(makeSimpleHostAdapter('pngtuber', { current: {} }).adapter);
            h.host.markActive('vrm', { source: 'init' });
            h.win.loadPNGTuberAvatar = async (_cfg, opts) => {
                h.host.markActive('pngtuber', { source: 'pngtuber-load' });
                opts.resultTarget.mounted = true;
                opts.resultTarget.stale = false;
                // Simulate synchronous listener on pngtuber-model-loaded switching to VRM before promise resumes caller
                h.host.markActive('vrm', { source: 'competing-vrm-on-settle' });
                h.win.lanlan_config.model_type = 'vrm';
                return {};
            };
            await h.rt.handleModelReload('Neko');
            assert.equal(h.win._lastModelReloadResult, false, 'TOCTOU settle race must abort commit');
            assert.equal(vrmUnmountCalls, 0, 'competing VRM must NOT be unmounted by stale reloadModel');
            assert.equal(h.win.lanlan_config.model_type, 'vrm', 'competing VRM model_type must NOT be overwritten to pngtuber');
            assert.equal(h.win.vrmModel, '/user_vrm/winner.vrm', 'competing VRM vrmModel must NOT be cleared');
            assert.equal(h.win.lanlan_config.pngtuber.idle_image, '/existing.png', 'lanlan_config.pngtuber must NOT be overwritten');
        } finally {
            h.cleanup();
        }
    }

    // (C) #1285 #2B: aborted:true rolls back optimistically written model_type to oldModelType (and respects third-party host switch)
    {
        const h = createInterpageHarness();
        try {
            h.host.registerAdapter(makeSimpleHostAdapter('live2d', { current: {} }).adapter);
            h.host.registerAdapter(makeSimpleHostAdapter('mmd', { current: {} }).adapter);
            h.host.registerAdapter(makeSimpleHostAdapter('pngtuber', { current: {} }).adapter);
            h.host.markActive('live2d', { source: 'init' });
            h.win.lanlan_config.model_type = 'live2d';
            h.win.lanlan_config.live3d_sub_type = '';
            h.win.loadPNGTuberAvatar = async (_cfg, opts) => {
                opts.resultTarget.aborted = true;
                opts.resultTarget.mounted = false;
                opts.resultTarget.reason = 'model-manager-type-mismatch';
                return {};
            };
            await h.rt.handleModelReload('Neko');
            assert.equal(h.win._lastModelReloadResult, false);
            assert.equal(h.win.lanlan_config.model_type, 'live2d', 'aborted PNGTuber reload must restore oldModelType');
            assert.equal(h.toasts.length, 0, 'aborted reload must not emit failure toast');
        } finally {
            h.cleanup();
        }
    }

    // (D1) #1296 Scenario A: Real async host.activate({ kind: 'vrm' }) during settle window
    //      sets activeKind=null, latestRequestedKind='vrm', vrm in-flight -> reloadModel MUST NOT unmount in-flight VRM,
    //      MUST NOT resume unmounted PNGTuber, MUST NOT overwrite lanlan_config or vrmModel, and MUST emit 0 toasts.
    for (const includeHostToken of [true, false]) {
        const h = createInterpageHarness();
        try {
            let vrmUnmountCalls = 0;
            let pngResumeCalls = 0;
            let pngMounted = false;
            let resolveVrmMount = null;
            h.host.registerAdapter(makeSimpleHostAdapter('vrm', { current: {} }, {
                isMounted: () => false,
                mount: () => new Promise((r) => {
                    resolveVrmMount = () => r({ mounted: true });
                }),
                unmount: () => { vrmUnmountCalls += 1; },
            }).adapter);
            h.host.registerAdapter(makeSimpleHostAdapter('pngtuber', { current: {} }, {
                isMounted: () => pngMounted,
                unmount: () => { pngMounted = false; },
                resumeRendering: () => { pngResumeCalls += 1; },
            }).adapter);
            h.host.markActive('vrm', { source: 'init' });
            let competingVrmPromise = null;
            h.win.loadPNGTuberAvatar = async (_cfg, opts) => {
                pngMounted = true;
                const marked = h.host.markActive('pngtuber', { source: 'pngtuber-load' });
                if (includeHostToken && marked) opts.resultTarget.hostToken = h.host.getSwitchToken();
                opts.resultTarget.mounted = true;
                opts.resultTarget.stale = false;
                // Competing real async host.activate({ kind: 'vrm' }) starts during settle window
                // (unmounts pngtuber -> pngMounted=false, clears activeKind -> null, sets latestRequestedKind -> 'vrm', puts vrm in-flight)
                competingVrmPromise = h.host.activate({ kind: 'vrm', modelPath: '/user_vrm/winner.vrm', source: 'competing-async-vrm' });
                h.win.lanlan_config.model_type = 'vrm';
                return {};
            };
            await h.rt.handleModelReload('Neko');
            assert.equal(h.host.getActiveKind(), null, `includeHostToken=${includeHostToken}: competing async VRM should still be in-flight (activeKind=null)`);
            assert.equal(h.host.getLatestRequestedKind(), 'vrm', `includeHostToken=${includeHostToken}: latestRequestedKind must remain vrm`);
            assert.equal(h.win._lastModelReloadResult, false, `includeHostToken=${includeHostToken}: stale reloadModel must abort when async VRM activate is in-flight`);
            assert.equal(vrmUnmountCalls, 0, `includeHostToken=${includeHostToken}: stale reloadModel must NOT unmount in-flight competing VRM`);
            assert.equal(pngResumeCalls, 0, `includeHostToken=${includeHostToken}: stale reloadModel must NOT resume unmounted PNGTuber`);
            assert.equal(h.win.lanlan_config.model_type, 'vrm', `includeHostToken=${includeHostToken}: model_type must NOT be overwritten back to pngtuber`);
            assert.equal(h.win.lanlan_config.pngtuber.idle_image, '/existing.png', `includeHostToken=${includeHostToken}: lanlan_config.pngtuber must NOT be overwritten`);
            assert.equal(h.win.vrmModel, '/user_vrm/winner.vrm', `includeHostToken=${includeHostToken}: vrmModel must NOT be cleared`);
            assert.equal(h.toasts.length, 0, `includeHostToken=${includeHostToken}: stale reloadModel must emit 0 toasts`);
            if (resolveVrmMount) resolveVrmMount();
            if (competingVrmPromise) await competingVrmPromise;
        } finally {
            h.cleanup();
        }
    }

    // (E) #1296 Scenario B: Same-kind newer PNGTuber B completes markActive('pngtuber') and writes newer config
    //     during stale PNGTuber A's settle window -> atomic hostToken catches it so A MUST NOT clobber B's config.
    {
        const h = createInterpageHarness();
        try {
            h.host.registerAdapter(makeSimpleHostAdapter('pngtuber', { current: {} }).adapter);
            h.host.markActive('pngtuber', { source: 'init' });
            h.win.lanlan_config.model_type = 'pngtuber';
            h.win.loadPNGTuberAvatar = async (_cfg, opts) => {
                // Stale A marks active and atomically records its own hostToken BEFORE pngtuber-model-loaded/settle
                const marked = h.host.markActive('pngtuber', { source: 'pngtuber-load-A' });
                if (marked) opts.resultTarget.hostToken = h.host.getSwitchToken();
                opts.resultTarget.mounted = true;
                opts.resultTarget.stale = false;
                // Newer PNGTuber B wins during settle window: bumps host switchToken and writes newer config
                h.host.markActive('pngtuber', { source: 'pngtuber-load-B' });
                h.win.lanlan_config.pngtuber = { idle_image: '/newer-B.png' };
                return {};
            };
            await h.rt.handleModelReload('Neko');
            assert.equal(h.win._lastModelReloadResult, false, 'stale PNGTuber A must abort when newer PNGTuber B advanced hostToken');
            assert.equal(h.win.lanlan_config.pngtuber.idle_image, '/newer-B.png', 'stale PNGTuber A must NOT overwrite newer PNGTuber B config');
            assert.equal(h.toasts.length, 0, 'stale PNGTuber A must emit 0 toasts');
        } finally {
            h.cleanup();
        }
    }

    // (F) #1296 End-to-End with real static/pngtuber-core.js loadPNGTuberAvatar + real AvatarRuntimeHost:
    //     verify loadPNGTuberAvatar writes resultTarget.hostToken BEFORE dispatching pngtuber-model-loaded,
    //     so a competing PNGTuber B triggered synchronously on pngtuber-model-loaded is caught by reloadModel.
    {
        const h = createInterpageHarness();
        try {
            const coreSrc = readRepoFile('static/pngtuber-core.js');
            const startIdx = coreSrc.indexOf('    async function loadPNGTuberAvatar(');
            const endIdx = coreSrc.indexOf('    function playPNGTuberAnimation(', startIdx);
            assert.ok(startIdx >= 0 && endIdx > startIdx, 'must locate loadPNGTuberAvatar in static/pngtuber-core.js');
            const loaderSrc = coreSrc.slice(startIdx, endIdx);
            h.host.registerAdapter(makeSimpleHostAdapter('pngtuber', { current: {} }).adapter);
            h.host.markActive('pngtuber', { source: 'init' });
            h.win.lanlan_config.model_type = 'pngtuber';
            let tokenObservedInLoadedEvent = null;
            const pngMgr = {
                async load() { return true; },
                show() {},
                hide() {},
                resumeRendering() {},
            };
            h.win.pngtuberManager = pngMgr;
            h.win.dispatchEvent = (ev) => {
                if (ev && ev.type === 'pngtuber-model-loaded') {
                    // Record host switchToken at the exact moment pngtuber-model-loaded fires,
                    // then simulate newer PNGTuber B committing immediately.
                    tokenObservedInLoadedEvent = h.host.getSwitchToken();
                    h.host.markActive('pngtuber', { source: 'pngtuber-load-B-during-event' });
                    h.win.lanlan_config.pngtuber = { idle_image: '/newer-B-from-event.png' };
                }
            };
            const loaderSandbox = {
                console: { log() {}, warn() {}, error() {} },
                window: h.win,
                document: { body: { classList: { contains: () => false } } },
                CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init?.detail; } },
                pngtuberLoadSequence: 0,
                normalizeConfig: (c) => c,
                hideOtherAvatarRuntimesForPNGTuber: async () => {},
                PNGTuberManager: class {},
            };
            vm.createContext(loaderSandbox);
            vm.runInContext(loaderSrc, loaderSandbox);
            let capturedResultTarget = null;
            h.win.loadPNGTuberAvatar = async (cfg, opts) => {
                capturedResultTarget = opts?.resultTarget || null;
                return loaderSandbox.loadPNGTuberAvatar(cfg, opts);
            };
            await h.rt.handleModelReload('Neko');
            assert.equal(typeof tokenObservedInLoadedEvent, 'number', 'pngtuber-model-loaded must fire');
            assert.equal(
                capturedResultTarget?.hostToken,
                tokenObservedInLoadedEvent,
                'static/pngtuber-core.js must record resultTarget.hostToken atomically BEFORE pngtuber-model-loaded',
            );
            assert.equal(h.win._lastModelReloadResult, false, 'reloadModel must detect hostToken drift from real loadPNGTuberAvatar');
            assert.equal(
                h.win.lanlan_config.pngtuber.idle_image,
                '/newer-B-from-event.png',
                'stale A must NOT overwrite newer PNGTuber B config committed during pngtuber-model-loaded',
            );
            assert.equal(h.toasts.length, 0, 'stale A must emit 0 toasts');
        } finally {
            h.cleanup();
        }
    }
});

test('10. Review regression (#1285 #1A/#1B): checkAndLoadVRM respects goodbye/return state, _modelReloadInFlight, and steady-state visibilitychange', async () => {
    const vrmRef = {
        current: {
            _isInitialized: true,
            _isDisposed: false,
            _activeLoadToken: 1,
            _goodbyeClicked: true,
            _isInReturnState: false,
            _animationFrameId: null,
            scene: {},
            camera: {},
            renderer: { domElement: { style: { display: 'none' } } },
            currentModel: { url: '/user_vrm/server.vrm', vrm: { scene: {} } },
            resumeCalls: 0,
            resumeRendering() { this.resumeCalls += 1; },
            async loadModel(url) {
                this.currentModel = { url, vrm: { scene: {} } };
                return this.currentModel;
            },
        },
    };
    const pngRef = { current: { hideCalls: 0, hide() { this.hideCalls += 1; } } };
    const { win, doc, cleanup } = createHostVm(
        [
            'static/avatar/avatar-runtime-host.js',
            'static/vrm/vrm-init.js',
        ],
        {
            vrmModuleLoaded: true,
            appState: { isSwitchingCatgirl: false },
            lanlan_config: { lanlan_name: 'Alice', model_type: 'live3d', live3d_sub_type: 'vrm' },
            fetch: async () => ({
                ok: true,
                json: async () => ({
                    '猫娘': {
                        Alice: {
                            model_type: 'live3d',
                            live3d_sub_type: 'vrm',
                            vrm: '/user_vrm/server.vrm',
                        },
                    },
                }),
            }),
        }
    );
    try {
        win.VRM_PATHS.isLoaded = true;
        win.vrmManager = vrmRef.current;
        const host = win.AvatarRuntimeHost;
        const pngReg = makeSimpleHostAdapter('pngtuber', pngRef, { isMounted: () => false });
        const l2dReg = makeSimpleHostAdapter('live2d', { current: null }, { isMounted: () => false });
        const mmdReg = makeSimpleHostAdapter('mmd', { current: null }, { isMounted: () => false });
        host.registerAdapter(pngReg.adapter);
        host.registerAdapter(l2dReg.adapter);
        host.registerAdapter(mmdReg.adapter);
        host.markActive('vrm', { source: 'steady-vrm' });

        // (A) #1A: live3d+vrm in goodbye state -> checkAndLoadVRM must NOT unhide #vrm-container or canvas or resume or bump token!
        const vrmC = doc.getElementById('vrm-container');
        vrmC.style.display = 'none';
        vrmC.classList.add('hidden');
        doc.getElementById('live2d-container').style.display = 'none';
        doc.getElementById('mmd-container').style.display = 'none';
        doc.getElementById('pngtuber-container').style.display = 'none';
        const tokenBeforeGoodbye = host.getSwitchToken();
        await win.checkAndLoadVRM();
        assert.equal(vrmC.style.display, 'none', 'goodbye VRM container must stay display:none');
        assert.equal(vrmC.classList.contains('hidden'), true, 'goodbye VRM container must keep .hidden');
        assert.equal(vrmRef.current.renderer.domElement.style.display, 'none', 'goodbye VRM canvas must stay display:none');
        assert.equal(vrmRef.current.resumeCalls, 0, 'goodbye VRM must NOT resumeRendering');
        assert.equal(host.getSwitchToken(), tokenBeforeGoodbye, 'goodbye VRM check must NOT bump host switchToken');

        // Also verify _isInReturnState = true
        vrmRef.current._goodbyeClicked = false;
        vrmRef.current._isInReturnState = true;
        await win.checkAndLoadVRM();
        assert.equal(vrmC.style.display, 'none', 'return-state VRM container must stay display:none');
        assert.equal(vrmC.classList.contains('hidden'), true, 'return-state VRM container must keep .hidden');
        assert.equal(vrmRef.current.renderer.domElement.style.display, 'none', 'return-state VRM canvas must stay display:none');
        assert.equal(vrmRef.current.resumeCalls, 0);

        // (B) #1B steady-state visibilitychange: active VRM with !needReload must NOT call unmountOthers or redundant markActive
        vrmRef.current._isInReturnState = false;
        vrmRef.current._animationFrameId = 42;
        vrmC.classList.remove('hidden');
        vrmC.style.display = 'block';
        vrmRef.current.renderer.domElement.style.display = 'block';
        const tokenBeforeSteady = host.getSwitchToken();
        const pngUnmountsBeforeSteady = pngReg.calls.unmount.length;
        await win.checkAndLoadVRM();
        assert.equal(pngReg.calls.unmount.length, pngUnmountsBeforeSteady, 'steady-state checkAndLoadVRM must NOT unmount PNGTuber');
        assert.equal(host.getSwitchToken(), tokenBeforeSteady, 'steady-state checkAndLoadVRM must NOT call redundant markActive');

        // (C) #1B _modelReloadInFlight = true: BOTH real document visibilitychange dispatch
        //     (exercising vrm-init.js handleVisibilityChange) AND direct checkAndLoadVRM() skip immediately.
        win.lanlan_config.model_type = 'pngtuber';
        win.lanlan_config.live3d_sub_type = '';
        doc.getElementById('pngtuber-container').style.display = 'block';
        win._modelReloadInFlight = true;
        const origCheckAndLoadVRM = win.checkAndLoadVRM;
        let visCheckCalls = 0;
        win.checkAndLoadVRM = (...args) => {
            visCheckCalls += 1;
            return origCheckAndLoadVRM(...args);
        };
        doc.visibilityState = 'visible';
        doc.dispatchEvent({ type: 'visibilitychange' });
        assert.equal(visCheckCalls, 0, 'visibilitychange listener must NOT invoke checkAndLoadVRM while _modelReloadInFlight=true');
        win.checkAndLoadVRM = origCheckAndLoadVRM;
        const pngUnmountsBeforeReload = pngReg.calls.unmount.length;
        await win.checkAndLoadVRM();
        win._modelReloadInFlight = false;
        assert.equal(pngReg.calls.unmount.length, pngUnmountsBeforeReload, '_modelReloadInFlight=true must skip checkAndLoadVRM and never unmount PNGTuber');

        // (D) Greptile P2 (pc=4962890289): healthy idle VRM (_idleTickMode=true, _animationFrameId=null)
        //     must NOT call resumeRendering() on foreground visibilitycheck!
        win.lanlan_config.model_type = 'live3d';
        win.lanlan_config.live3d_sub_type = 'vrm';
        doc.getElementById('pngtuber-container').style.display = 'none';
        vrmC.classList.remove('hidden');
        vrmC.style.display = 'block';
        vrmRef.current._goodbyeClicked = false;
        vrmRef.current._isInReturnState = false;
        vrmRef.current._animationFrameId = null;
        vrmRef.current._idleTickMode = true;
        vrmRef.current.resumeCalls = 0;
        host.markActive('vrm', { source: 'idle-vrm' });
        await win.checkAndLoadVRM();
        assert.equal(
            vrmRef.current.resumeCalls,
            0,
            'healthy idle VRM (_idleTickMode=true, _animationFrameId=null) must NOT call resumeRendering()',
        );
        vrmRef.current._idleTickMode = false;

        // (E) Greptile P1 (pc=4962890274): cross-type VRM fallback where loadModel fails (throws OR leaves no model)
        //     must NOT unmount previous PNGTuber/MMD, must NOT leave #vrm-container visible, and must NOT overwrite lanlan_config.
        win.lanlan_config.model_type = 'pngtuber';
        win.lanlan_config.live3d_sub_type = '';
        const pngC = doc.getElementById('pngtuber-container');
        pngC.classList.remove('hidden');
        pngC.style.display = 'block';
        vrmC.style.display = 'none';
        vrmC.classList.add('hidden');
        vrmRef.current.currentModel = null;
        vrmRef.current.pauseCalls = 0;
        vrmRef.current.pauseRendering = () => { vrmRef.current.pauseCalls += 1; };
        let pngMountedFlag = true;
        const failPngReg = makeSimpleHostAdapter('pngtuber', pngRef, {
            isMounted: () => pngMountedFlag,
            unmount: () => { pngMountedFlag = false; },
        });
        host.registerAdapter(failPngReg.adapter);
        host.markActive('pngtuber', { source: 'active-png-before-failed-vrm' });
        const tokenBeforeFail = host.getSwitchToken();
        vrmRef.current.loadModel = async () => {
            // Simulate initThreeJS/loadModel temporarily unhiding container before failing
            vrmC.classList.remove('hidden');
            vrmC.style.display = 'block';
            throw new Error('broken vrm file');
        };
        await win.checkAndLoadVRM();
        assert.equal(failPngReg.calls.unmount.length, 0, 'failed VRM loadModel must NOT unmount previous PNGTuber');
        assert.equal(pngMountedFlag, true, 'previous PNGTuber must remain mounted on VRM load failure');
        assert.equal(vrmC.style.display, 'none', 'failed cross-type VRM check must restore #vrm-container to display:none');
        assert.equal(vrmC.classList.contains('hidden'), true, 'failed cross-type VRM check must restore .hidden on #vrm-container');
        assert.ok(vrmRef.current.pauseCalls >= 1, 'failed cross-type VRM check must pause empty VRM rendering');
        assert.equal(win.lanlan_config.model_type, 'pngtuber', 'failed VRM check must NOT overwrite lanlan_config.model_type');
        assert.equal(host.getActiveKind(), 'pngtuber', 'host active kind must remain pngtuber on VRM failure');
        assert.equal(host.getSwitchToken(), tokenBeforeFail, 'failed VRM check must NOT bump host switchToken');
    } finally {
        cleanup();
    }
});

test('11. R2 review fix (CodeRabbit 4963046174): handleCatgirlSwitch resumes paused MMD/PNGTuber on failure & watchdog even when S.socket is null', async () => {
    for (const kindCase of [
        { kind: 'mmd', model_type: 'live3d', live3d_sub_type: 'mmd' },
        { kind: 'pngtuber', model_type: 'pngtuber', live3d_sub_type: '' },
    ]) {
        const mgrRef = {
            current: {
                _isDisposed: false,
                _goodbyeClicked: false,
                _isInReturnState: false,
                pauseCalls: 0,
                resumeCalls: 0,
                pauseRendering() { this.pauseCalls += 1; },
                resumeRendering() { this.resumeCalls += 1; },
            },
        };
        const scheduledTimers = [];
        let nextTimerId = 1;
        let fetchBehavior = 'fail';
        const { win, cleanup } = createHostVm(
            [
                'static/avatar/avatar-runtime-host.js',
                'static/app/app-character.js',
            ],
            {
                WebSocket: { OPEN: 1, CLOSING: 2, CLOSED: 3 },
                lanlan_config: {
                    lanlan_name: 'OldRole',
                    model_type: kindCase.model_type,
                    live3d_sub_type: kindCase.live3d_sub_type,
                },
                appState: {
                    socket: null,
                    isSwitchingCatgirl: false,
                    _switchAttemptCounter: 0,
                    _currentSwitchAttemptId: null,
                    _pendingCatgirlSwitch: null,
                    heartbeatInterval: null,
                    autoReconnectTimeoutId: null,
                },
                setTimeout(fn, ms) {
                    const id = nextTimerId++;
                    scheduledTimers.push({ id, fn, ms, cleared: false });
                    return id;
                },
                clearTimeout(id) {
                    const hit = scheduledTimers.find((t) => t.id === id);
                    if (hit) hit.cleared = true;
                },
                showStatusToast() {},
                invalidatePendingMusicSearch() {},
                isMainUIHiddenByModelManager: () => false,
                fetch: async () => {
                    if (fetchBehavior === 'fail') {
                        return { ok: false, status: 500, json: async () => ({}) };
                    }
                    return new Promise(() => {});
                },
            },
            {
                showStatusToast() {},
                clearAudioQueue: async () => {},
                connectWebSocket() {},
                isMainUIHiddenByModelManager: () => false,
                stopRecording() {},
                syncFloatingMicButtonState() {},
                syncFloatingScreenButtonState() {},
            }
        );

        try {
            const host = win.AvatarRuntimeHost;
            const reg = makeSimpleHostAdapter(kindCase.kind, mgrRef);
            host.registerAdapter(reg.adapter);
            host.markActive(kindCase.kind, { source: 'init' });

            // (A) Early /api/characters failure with S.socket === null -> must pause and then resume!
            fetchBehavior = 'fail';
            await win.handleCatgirlSwitch('NewRole', 'OldRole');
            assert.ok(reg.calls.pause >= 1, `${kindCase.kind}: switch entry must pause runtime`);
            assert.ok(reg.calls.resume >= 1, `${kindCase.kind}: early failure with S.socket=null must resume paused runtime`);
            assert.equal(win.appState.socket, null, `${kindCase.kind}: null socket must stay null`);

            // (B) Watchdog timeout with S.socket === null -> must resume paused runtime!
            const resumeBeforeWatchdog = reg.calls.resume;
            fetchBehavior = 'hang';
            scheduledTimers.length = 0;
            const hungPromise = win.handleCatgirlSwitch('NewRole', 'OldRole');
            await new Promise((r) => setImmediate(r));
            const wd = scheduledTimers.find((t) => !t.cleared && t.ms === 45000);
            assert.ok(wd, `${kindCase.kind}: watchdog timer must be armed`);
            wd.fn();
            assert.ok(
                reg.calls.resume > resumeBeforeWatchdog,
                `${kindCase.kind}: watchdog rollback with S.socket=null must resume paused runtime`,
            );
            assert.equal(win.appState.isSwitchingCatgirl, false);
            void hungPromise;
        } finally {
            cleanup();
        }
    }
});

test('12. R3 review fixes (cloud-pr-review + CodeRabbit R2): VRM fallback guards & PNGTuber switch stale retry', async () => {
    // (1)-(7) vrm-init.js checkAndLoadVRM guards:
    let mainUIHidden = false;
    let loadCalls = 0;
    let loadShouldSetReady = true;
    let fetchHook = null;
    let vmDoc = null;
    const vrmMgr = {
        _isInitialized: true,
        _isDisposed: false,
        _goodbyeClicked: false,
        _isInReturnState: false,
        _animationFrameId: null,
        _idleTickMode: false,
        _loadState: 'idle',
        _activeLoadToken: 1,
        scene: {},
        camera: {},
        renderer: { domElement: null },
        currentModel: null,
        resumeCalls: 0,
        pauseCalls: 0,
        setupButtonsCalls: 0,
        resumeRendering() { this.resumeCalls += 1; this._animationFrameId = 1; },
        pauseRendering() { this.pauseCalls += 1; this._animationFrameId = null; },
        setupFloatingButtons() {
            this.setupButtonsCalls += 1;
            if (vmDoc) {
                vmDoc._elements.set('vrm-floating-buttons', makeFakeElement('vrm-floating-buttons'));
            }
        },
        async loadModel(url) {
            loadCalls += 1;
            this._activeLoadToken += 1;
            this.currentModel = { url, vrm: { scene: {} } };
            this._loadState = loadShouldSetReady ? 'ready' : 'idle';
        },
    };
    const unmountCalls = [];
    let hostActiveKind = 'live2d';
    let hostToken = 1;
    const { win, doc, cleanup } = createHostVm(
        ['static/vrm/vrm-init.js'],
        {
            VRM_PATHS: { isLoaded: true },
            convertVRMModelPath: (p) => p,
            isMainUIHiddenByModelManager: () => mainUIHidden,
            lanlan_config: { lanlan_name: 'Miko', model_type: 'live2d', live3d_sub_type: '' },
            vrmManager: vrmMgr,
            AvatarRuntimeHost: {
                getSwitchToken: () => hostToken,
                getActiveKind: () => hostActiveKind,
                getAdapter: (kind) => ({ isMounted: () => kind === hostActiveKind }),
                unmountOthers: (target, reason, opts) => {
                    if (opts?.isStale?.()) return { stale: true };
                    unmountCalls.push({ target, reason });
                    hostActiveKind = null;
                    return { stale: false };
                },
                markActive: (kind) => {
                    hostToken += 1;
                    hostActiveKind = kind;
                },
            },
            fetch: async () => {
                if (typeof fetchHook === 'function') await fetchHook();
                return {
                    ok: true,
                    json: async () => ({
                        '猫娘': {
                            Miko: {
                                model_type: 'live3d',
                                live3d_sub_type: 'vrm',
                                _reserved: { avatar: { live3d_sub_type: 'vrm', vrm: { model_path: '/user_vrm/miko.vrm' } } },
                            },
                        },
                    }),
                };
            },
        }
    );
    vmDoc = doc;
    const vrmContainer = doc.getElementById('vrm-container');
    vrmContainer.style.display = 'none';
    vrmContainer.classList.add('hidden');
    const vrmCanvas = doc.getElementById('vrm-canvas');
    vrmCanvas.style.visibility = 'hidden';
    vrmCanvas.style.pointerEvents = 'none';
    vrmMgr.renderer.domElement = vrmCanvas;
    const live2dContainer = doc.getElementById('live2d-container');
    live2dContainer.style.display = 'block';
    const mmdContainer = doc.getElementById('mmd-container');
    mmdContainer.style.display = 'none';

    try {
        win.VRM_PATHS.isLoaded = true;
        win.vrmManager = vrmMgr;
        // (1) Temporary tutorial Live2D active -> checkAndLoadVRM must NOT unmount Live2D or rewrite lanlan_config.
        win.__nekoTemporaryAvatarOverrideActive = true;
        await win.checkAndLoadVRM();
        assert.deepEqual(unmountCalls, [], 'tutorial temporary Live2D must not be unmounted');
        assert.equal(win.lanlan_config.model_type, 'live2d');
        assert.equal(loadCalls, 0);
        win.__nekoTemporaryAvatarOverrideActive = false;

        // (1b) Yui guide lifecycle active also blocks cross-type fallback.
        win.universalTutorialManager = { _yuiGuideLifecycleActive: true };
        await win.checkAndLoadVRM();
        assert.deepEqual(unmountCalls, []);
        assert.equal(win.lanlan_config.model_type, 'live2d');
        win.universalTutorialManager = null;

        // (2) Target VRM in goodbye/return state -> entire cross-type handoff skipped (old avatar stays mounted & config intact).
        vrmMgr._goodbyeClicked = true;
        await win.checkAndLoadVRM();
        assert.deepEqual(unmountCalls, [], 'goodbye VRM must not unmount active other avatar');
        assert.equal(win.lanlan_config.model_type, 'live2d');
        assert.equal(loadCalls, 0);
        vrmMgr._goodbyeClicked = false;

        // (3) VRM loadModel returns with _loadState === 'idle' (invalid bbox) -> do NOT unmount old avatar, and next check retries!
        loadShouldSetReady = false;
        await win.checkAndLoadVRM();
        assert.equal(loadCalls, 1);
        assert.deepEqual(unmountCalls, [], 'unready VRM (_loadState=idle) must not unmount previous avatar');
        assert.equal(win.lanlan_config.model_type, 'live2d');
        assert.equal(vrmContainer.style.display, 'none');
        assert.equal(vrmContainer.classList.contains('hidden'), true);

        // (4) Concurrent MMD hot-reload completes during checkAndLoadVRM fetch (_modelReloadInFlight back to false, _modelReloadGeneration bumped) -> stale check aborts!
        loadShouldSetReady = true;
        win.lanlan_config.model_type = 'live3d';
        win.lanlan_config.live3d_sub_type = 'mmd';
        hostActiveKind = 'mmd';
        win._modelReloadGeneration = 1;
        fetchHook = async () => {
            win._modelReloadInFlight = true;
            win._modelReloadGeneration = 2;
            win._modelReloadInFlight = false;
        };
        await win.checkAndLoadVRM();
        fetchHook = null;
        assert.deepEqual(unmountCalls, [], 'completed reload generation bump must abort stale checkAndLoadVRM');
        assert.equal(win.lanlan_config.live3d_sub_type, 'mmd');

        // (5) Successful cross-type fallback from MMD -> restores #vrm-canvas visibility & pointerEvents AND creates missing floating buttons!
        // Also verifies same URL retries because _loadState was still 'idle' from step (3).
        await win.checkAndLoadVRM();
        assert.equal(loadCalls, 2, 'same URL must reload when _loadState was idle');
        assert.equal(unmountCalls.length, 1);
        assert.equal(win.lanlan_config.model_type, 'live3d');
        assert.equal(win.lanlan_config.live3d_sub_type, 'vrm');
        assert.equal(vrmCanvas.style.visibility, 'visible', 'canvas visibility must be restored after MMD');
        assert.equal(vrmCanvas.style.pointerEvents, '', 'canvas input must return to its CSS default after MMD');
        assert.equal(vrmMgr.setupButtonsCalls, 1, 'missing VRM floating buttons must be created after config sync');

        // (6) Model Manager hides main UI -> steady-state visibilitychange check must NOT unhide or resumeRendering!
        mainUIHidden = true;
        vrmContainer.style.display = 'none';
        vrmContainer.classList.add('hidden');
        vrmMgr._animationFrameId = null;
        const resumeBeforeHidden = vrmMgr.resumeCalls;
        await win.checkAndLoadVRM();
        assert.equal(vrmContainer.style.display, 'none', 'hidden-by-model-manager container must stay display:none');
        assert.equal(vrmContainer.classList.contains('hidden'), true, 'hidden-by-model-manager container must keep .hidden');
        assert.equal(vrmMgr.resumeCalls, resumeBeforeHidden, 'hidden-by-model-manager VRM must not resumeRendering');
        assert.equal(vrmMgr.setupButtonsCalls, 1, 'steady-state check must not duplicate existing floating buttons');
    } finally {
        cleanup();
    }

    // (7) app-character.js PNGTuber switch retries once when pngtuberSwitchResult.stale===true while switch attempt is still current.
    let pngLoadAttempts = 0;
    const pngMgr = { _goodbyeClicked: true, resumeCalls: 0, resumeRendering() { this.resumeCalls += 1; } };
    const switchVm = createHostVm(
        ['static/avatar/avatar-runtime-host.js', 'static/app/app-character.js'],
        {
            WebSocket: { OPEN: 1, CLOSING: 2, CLOSED: 3 },
            PNGTuberManager: function () {},
            pngtuberManager: pngMgr,
            lanlan_config: { lanlan_name: 'OldRole', model_type: 'vrm', live3d_sub_type: '' },
            appState: {
                socket: null,
                isSwitchingCatgirl: false,
                _switchAttemptCounter: 0,
                _currentSwitchAttemptId: null,
                _pendingCatgirlSwitch: null,
                heartbeatInterval: null,
                autoReconnectTimeoutId: null,
            },
            showStatusToast() {},
            invalidatePendingMusicSearch() {},
            isMainUIHiddenByModelManager: () => false,
            loadPNGTuberAvatar: async (_cfg, opts) => {
                pngLoadAttempts += 1;
                if (pngLoadAttempts === 1) {
                    opts.resultTarget.stale = true;
                    return null;
                }
                opts.resultTarget.stale = false;
                opts.resultTarget.mounted = true;
                return pngMgr;
            },
            fetch: async (url) => {
                if (String(url).includes('/api/characters')) {
                    return {
                        ok: true,
                        json: async () => ({
                            '猫娘': {
                                NewPng: {
                                    model_type: 'pngtuber',
                                    pngtuber: { idle_image: '/idle.png' },
                                },
                            },
                        }),
                    };
                }
                return { ok: true, json: async () => ({}) };
            },
        },
        {
            showStatusToast() {},
            clearAudioQueue: async () => {},
            connectWebSocket() {},
            isMainUIHiddenByModelManager: () => false,
            stopRecording() {},
            syncFloatingMicButtonState() {},
            syncFloatingScreenButtonState() {},
        }
    );
    try {
        const host = switchVm.win.AvatarRuntimeHost;
        const pngReg = makeSimpleHostAdapter('pngtuber', { current: pngMgr });
        host.registerAdapter(pngReg.adapter);
        await switchVm.win.handleCatgirlSwitch('NewPng', 'OldRole');
        assert.equal(pngLoadAttempts, 2, 'PNGTuber switch must retry once on non-switch stale collision');
        assert.equal(host.getActiveKind(), 'pngtuber');
        assert.equal(pngMgr._goodbyeClicked, false);
    } finally {
        switchVm.cleanup();
    }
});

test('13. R6 regressions: model-sync & tutorial restoreOverride clear temporary avatar flag, paused MMD stays mounted on /api/characters failure, preparing VRM skips duplicate reload', async () => {
    // (1) Chat model-sync receipt.applied === true clears __nekoTemporaryAvatarOverrideActive
    //     so subsequent visibilitychange checkAndLoadVRM cross-type fallback still runs.
    let modelSyncLoadCalls = 0;
    const syncVrmMgr = {
        _isInitialized: true,
        scene: {},
        camera: {},
        currentModel: null,
        _loadState: 'idle',
        _isLoadingModel: false,
        _isDisposed: false,
        renderer: { domElement: null },
        async loadModel(url) {
            modelSyncLoadCalls += 1;
            this.currentModel = { vrm: {}, url };
            this._loadState = 'ready';
        },
        resumeRendering() {},
        setupFloatingButtons() {},
    };
    const syncVm = createHostVm(
        ['static/app/app-chat-sync.js', 'static/vrm/vrm-init.js'],
        {
            VRM_PATHS: { isLoaded: true },
            convertVRMModelPath: (p) => p,
            lanlan_config: { lanlan_name: 'Neko', model_type: 'live2d', live3d_sub_type: '' },
            appState: { isSwitchingCatgirl: false, _switchAttemptCounter: 1 },
            live2dManager: {
                _lastLoadedModelPath: '/synced/model.model3.json',
                _modelLoadState: 'ready',
                getCurrentModel: () => ({ id: 'synced-l2d' }),
            },
            vrmManager: syncVrmMgr,
            isMainUIHiddenByModelManager: () => false,
            handleModelReload: async (_name, opts) => {
                if (opts && opts.temporaryConfig) {
                    syncVm.win.__nekoTemporaryAvatarOverrideActive = true;
                }
                return true;
            },
            fetch: async (url, init) => {
                const s = String(url);
                if (s.includes('/api/chat-sync/status')) {
                    return { ok: true, json: async () => ({ characters: [{ displayName: 'Neko', characterSyncId: 'u1' }] }) };
                }
                if (s.includes('/api/chat-sync/characters/u1/model-sync/tok-1') && init?.method === 'POST') {
                    return { ok: true, json: async () => ({ applied: true }) };
                }
                if (s.includes('/api/chat-sync/characters/u1/model-sync')) {
                    return { ok: true, json: async () => ({ candidate: { name: 'Neko', token: 'tok-1', path: '/synced/model.model3.json' } }) };
                }
                if (s.includes('/api/characters')) {
                    return {
                        ok: true,
                        json: async () => ({
                            '猫娘': {
                                Neko: {
                                    model_type: 'live3d',
                                    live3d_sub_type: 'vrm',
                                    _reserved: { avatar: { live3d_sub_type: 'vrm', vrm: { model_path: '/user_vrm/after-sync.vrm' } } },
                                },
                            },
                        }),
                    };
                }
                return { ok: true, json: async () => ({}) };
            },
        }
    );
    try {
        syncVm.win.VRM_PATHS.isLoaded = true;
        syncVm.win.vrmManager = syncVrmMgr;
        await syncVm.win.nekoChatSync.notifyMediaChanged();
        assert.equal(
            syncVm.win.__nekoTemporaryAvatarOverrideActive,
            false,
            'model-sync receipt.applied must clear __nekoTemporaryAvatarOverrideActive'
        );
        await syncVm.win.checkAndLoadVRM();
        assert.equal(modelSyncLoadCalls, 1, 'visibilitychange VRM fallback must run after model-sync commits');
    } finally {
        syncVm.cleanup();
    }

    // (2) TutorialAvatarReloadController.restoreOverride() clears __nekoTemporaryAvatarOverrideActive in finally
    //     even when called directly on prep failure and reloadModel throws.
    const tutVm = createHostVm(
        ['static/tutorial/avatar/reload-controller.js'],
        {
            __nekoTemporaryAvatarOverrideActive: true,
            showCurrentModel: async () => {},
        }
    );
    try {
        const controller = tutVm.win.TutorialAvatarReloadController.createController({
            host: { id: 'tut-host' },
            getCurrentCharacterName: () => 'Neko',
            reloadModel: async () => {
                throw new Error('restore-reload-failed');
            },
            applyIdentityOverride: () => {},
        });
        controller.override = {
            currentName: 'Neko',
            snapshotPayload: {},
            restoring: false,
            proactiveRuntimeHold: true,
            ownsTemporaryAvatarOverride: true,
            temporaryAvatarOverrideToken: null,
        };
        await controller.restoreOverride();
        assert.equal(
            tutVm.win.__nekoTemporaryAvatarOverrideActive,
            false,
            'restoreOverride finally must clear __nekoTemporaryAvatarOverrideActive even when reloadModel fails'
        );
        assert.equal(controller.override, null);
    } finally {
        tutVm.cleanup();
    }

    // (3) model-display.ts showCurrentModel keeps paused-but-visible MMD on /api/characters failure
    //     even though MMD adapter.isMounted() returns false while _shouldRender === false.
    const doc = makeFakeDocument();
    const mmdContainer = doc.getElementById('mmd-container');
    mmdContainer.style.display = 'block';
    mmdContainer.classList.remove('hidden');
    let showLive2dCalls = 0;
    const mmdManager = { currentModel: { id: 'mmd-paused' }, _isDisposed: false, _shouldRender: false };
    const win = {
        document: doc,
        lanlan_config: { lanlan_name: 'Neko', model_type: 'live3d', live3d_sub_type: 'mmd' },
        mmdManager,
        AvatarRuntimeHost: {
            getAdapter: (kind) => (kind === 'mmd'
                ? { kind: 'mmd', getManager: () => mmdManager, isMounted: () => Boolean(mmdManager.currentModel && !mmdManager._isDisposed && mmdManager._shouldRender) }
                : null),
            getManager: (kind) => (kind === 'mmd' ? mmdManager : null),
        },
        appUi: {},
        console: { log() {}, info() {}, warn() {}, error() {}, debug() {} },
        setTimeout,
        clearTimeout,
    };
    win.window = win;
    const ctx = vm.createContext({
        window: win,
        self: win,
        document: doc,
        lanlan_config: win.lanlan_config,
        console: win.console,
        setTimeout,
        clearTimeout,
        fetch: async () => ({ ok: false, status: 503 }),
    });
    const rt = {
        mod: {},
        showLive2d() { showLive2dCalls += 1; },
        hideLive2d() {},
        playModelGoodbyeExit() {},
        getActiveModelTransitionRect() { return null; },
    };
    const displayMod = runMigratedPartInContext('static/app/app-ui/model-display.js', ctx, { repoRoot: REPO_ROOT });
    displayMod.initModelDisplay(rt);
    await rt.showCurrentModel();
    assert.equal(showLive2dCalls, 0, 'paused-but-visible MMD must NOT fall back to showLive2d on /api/characters failure');

    // (4) VRM _loadState === 'preparing' must NOT trigger duplicate loadModel in checkAndLoadVRM.
    let preparingLoadCalls = 0;
    const prepVrmMgr = {
        _isInitialized: true,
        scene: {},
        camera: {},
        renderer: { domElement: null },
        currentModel: { vrm: {}, url: '/user_vrm/same.vrm' },
        _loadState: 'preparing',
        _isLoadingModel: true,
        _isDisposed: false,
        async loadModel() { preparingLoadCalls += 1; },
        resumeRendering() {},
    };
    const prepVm = createHostVm(
        ['static/vrm/vrm-init.js'],
        {
            VRM_PATHS: { isLoaded: true },
            convertVRMModelPath: (p) => p,
            lanlan_config: { lanlan_name: 'Neko', model_type: 'live3d', live3d_sub_type: 'vrm' },
            appState: { isSwitchingCatgirl: false },
            isMainUIHiddenByModelManager: () => false,
            vrmManager: prepVrmMgr,
            fetch: async () => ({
                ok: true,
                json: async () => ({
                    '猫娘': {
                        Neko: {
                            model_type: 'live3d',
                            live3d_sub_type: 'vrm',
                            _reserved: { avatar: { live3d_sub_type: 'vrm', vrm: { model_path: '/user_vrm/same.vrm' } } },
                        },
                    },
                }),
            }),
        }
    );
    try {
        prepVm.win.VRM_PATHS.isLoaded = true;
        prepVm.win.vrmManager = prepVrmMgr;
        await prepVm.win.checkAndLoadVRM();
        assert.equal(preparingLoadCalls, 0, 'preparing VRM with matching URL must not double-trigger loadModel');
    } finally {
        prepVm.cleanup();
    }
});

test('14. R8 regressions: ownership token isolation, PNGTuber lighting/bool return, tutorial restore propagation, hidden cold-init defer & Workshop full-path VRM compare', async () => {
    // (1) handleModelReload returns exact boolean false on {success:false} and preserves existing lighting on PNGTuber abort.
    {
        const doc = makeFakeDocument();
        const l1Lighting = { ambient: 0.42, main: 0.9 };
        let pngAbort = true;
        let nextPageConfig = {
            success: true,
            model_type: 'pngtuber',
            model_path: '/png/a.png',
            pngtuber: { idle_image: '/png/a.png' },
            lighting: { ambient: 0.99 },
        };
        const win = {
            document: doc,
            lanlan_config: { lanlan_name: 'Neko', model_type: 'live2d', live3d_sub_type: '', lighting: l1Lighting },
            appState: { isSwitchingCatgirl: false, _switchAttemptCounter: 1 },
            isMainUIHiddenByModelManager: () => false,
            loadPNGTuberAvatar: async (_cfg, opts) => {
                if (pngAbort) {
                    if (opts && opts.resultTarget) {
                        opts.resultTarget.aborted = true;
                        opts.resultTarget.reason = 'test-aborted';
                    }
                    return;
                }
                if (opts && opts.resultTarget) {
                    opts.resultTarget.mounted = true;
                }
            },
            showStatusToast() {},
            console: { log() {}, info() {}, warn() {}, error() {}, debug() {} },
            setTimeout,
            clearTimeout,
        };
        win.window = win;
        const ctx = vm.createContext({
            window: win,
            self: win,
            document: doc,
            lanlan_config: win.lanlan_config,
            console: win.console,
            setTimeout,
            clearTimeout,
            fetch: async () => ({ ok: true, json: async () => nextPageConfig }),
            BroadcastChannel: undefined,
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
        const modExports = runMigratedPartInContext(
            'static/app/app-interpage/bootstrap-resources-and-model-reload.js',
            ctx,
            { repoRoot: REPO_ROOT }
        );
        modExports.initBootstrapResourcesAndModelReload(rt);

        const abortedRes = await rt.handleModelReload('Neko', { suppressToast: true });
        assert.equal(abortedRes, false, 'aborted PNGTuber reload must return boolean false');
        assert.deepEqual(win.lanlan_config.lighting, l1Lighting, 'aborted PNGTuber reload must preserve existing lighting L1');
        assert.equal(win.lanlan_config.model_type, 'live2d', 'aborted PNGTuber reload must restore model_type');

        // Direct caller on {success:false} must receive boolean false (not undefined)
        win._lastModelReloadKey = '';
        win._lastModelReloadAt = 0;
        nextPageConfig = { success: false, error: 'backend_error' };
        const failedRes = await rt.handleModelReload('Neko', { suppressToast: true });
        assert.equal(failedRes, false, 'direct handleModelReload caller on {success:false} must receive boolean false');
    }

    // (2) app-chat-sync.js: stale rollback after role switch OR same-role newer override takeover must not overwrite __nekoTemporaryAvatarOverrideActive;
    //     receipt.applied after same-role newer override takeover must not clear the newer override.
    {
        let mode = 'role-switch-rollback';
        const syncVm = createHostVm(
            ['static/app/app-chat-sync.js'],
            {
                lanlan_config: { lanlan_name: 'RoleA', model_type: 'live2d', live3d_sub_type: '' },
                appState: { isSwitchingCatgirl: false, _switchAttemptCounter: 1 },
                __nekoTemporaryAvatarOverrideActive: true,
                __nekoTemporaryAvatarOverrideToken: 10,
                live2dManager: {
                    _lastLoadedModelPath: '/synced/a.model3.json',
                    _modelLoadState: 'ready',
                    getCurrentModel: () => ({ id: 'a' }),
                },
                handleModelReload: async (_name, opts) => {
                    if (opts && opts.temporaryConfig) {
                        syncVm.win.__nekoTemporaryAvatarOverrideToken = (syncVm.win.__nekoTemporaryAvatarOverrideToken || 0) + 1;
                        syncVm.win.__nekoTemporaryAvatarOverrideActive = true;
                        return true;
                    }
                    // Rollback path: simulate Role B taking over and clearing override before rollback returns false.
                    if (mode === 'role-switch-rollback') {
                        syncVm.win.lanlan_config.lanlan_name = 'RoleB';
                        syncVm.win.appState._switchAttemptCounter += 1;
                        syncVm.win.__nekoTemporaryAvatarOverrideToken += 1;
                        syncVm.win.__nekoTemporaryAvatarOverrideActive = false;
                        return false;
                    }
                    return false;
                },
                fetch: async (url, init) => {
                    const s = String(url);
                    if (s.includes('/api/chat-sync/status')) {
                        return { ok: true, json: async () => ({ characters: [{ displayName: syncVm.win.lanlan_config.lanlan_name, characterSyncId: 'u1' }] }) };
                    }
                    if (s.includes('/api/chat-sync/characters/u1/model-sync/tok-1') && init?.method === 'POST') {
                        if (mode === 'same-role-new-owner-on-receipt') {
                            // Newer override (e.g. tutorial) takes ownership on the SAME character while POST is in flight.
                            syncVm.win.__nekoTemporaryAvatarOverrideToken += 1;
                            syncVm.win.__nekoTemporaryAvatarOverrideActive = true;
                            return { ok: true, json: async () => ({ applied: true }) };
                        }
                        return { ok: true, json: async () => ({ applied: false }) };
                    }
                    if (s.includes('/api/chat-sync/characters/u1/model-sync')) {
                        return { ok: true, json: async () => ({ candidate: { name: syncVm.win.lanlan_config.lanlan_name, token: 'tok-1', path: '/synced/a.model3.json' } }) };
                    }
                    return { ok: true, json: async () => ({}) };
                },
            }
        );
        try {
            await syncVm.win.nekoChatSync.notifyMediaChanged();
            assert.equal(
                syncVm.win.__nekoTemporaryAvatarOverrideActive,
                false,
                'Role A stale rollback must not write back old true over Role B cleared override'
            );

            // Same character: newer override takes over during POST receipt -> receipt.applied must NOT clear newer owner's true.
            mode = 'same-role-new-owner-on-receipt';
            syncVm.win.lanlan_config.lanlan_name = 'RoleA';
            syncVm.win.__nekoTemporaryAvatarOverrideActive = false;
            await syncVm.win.nekoChatSync.notifyMediaChanged();
            assert.equal(
                syncVm.win.__nekoTemporaryAvatarOverrideActive,
                true,
                'receipt.applied must not clear __nekoTemporaryAvatarOverrideActive after a newer override took ownership on the same character'
            );
        } finally {
            syncVm.cleanup();
        }
    }

    // (3) TutorialAvatarReloadController: prep failure before reloadModel must NOT clear model-sync's __nekoTemporaryAvatarOverrideActive
    //     while still releasing proactiveRuntimeHold; restoreOverride returning false triggers fallback when not switching,
    //     and defers safely when isSwitchingCatgirl is true.
    {
        let showCurrentModelCalls = 0;
        let reloadModelCalls = 0;
        let nextRestoreReturn = false;
        const tutVm = createHostVm(
            ['static/tutorial/avatar/reload-controller.js'],
            {
                __nekoTemporaryAvatarOverrideActive: true,
                __nekoTemporaryAvatarOverrideToken: 5,
                lanlan_config: { lanlan_name: 'Neko', model_type: 'pngtuber' },
                appState: { isSwitchingCatgirl: false },
                showCurrentModel: async () => { showCurrentModelCalls += 1; },
            }
        );
        try {
            const controller = tutVm.win.TutorialAvatarReloadController.createController({
                host: { id: 'tut-host' },
                resolveCurrentName: async () => '',
                reloadModel: async () => {
                    reloadModelCalls += 1;
                    return nextRestoreReturn;
                },
                applyIdentityOverride: () => {},
            });
            await assert.rejects(() => controller.beginOverride(), /name unavailable/);
            assert.equal(
                tutVm.win.__nekoTemporaryAvatarOverrideActive,
                true,
                'tutorial prep failure before reloadModel must NOT clear model-sync temporary override'
            );
            assert.equal(controller.isProactiveRuntimeHeld(), false, 'proactiveRuntimeHold must be released on prep failure');

            // Non-switch false return from reloadModel must trigger showCurrentModel fallback.
            controller.override = {
                currentName: 'Neko',
                snapshotPayload: { model_type: 'pngtuber' },
                restoring: false,
                proactiveRuntimeHold: true,
                ownsTemporaryAvatarOverride: true,
                temporaryAvatarOverrideToken: 5,
            };
            await controller.restoreOverride();
            assert.equal(showCurrentModelCalls, 1, 'restoreOverride must invoke showCurrentModel fallback when reloadModel returns false outside role switch');
            assert.equal(tutVm.win.__nekoTemporaryAvatarOverrideActive, false, 'owned tutorial override must be cleared after restore');

            // In-flight role switch returning false must NOT invoke showCurrentModel during switch,
            // and must retry once switch fails back to the same character.
            showCurrentModelCalls = 0;
            reloadModelCalls = 0;
            tutVm.win.appState.isSwitchingCatgirl = true;
            controller.override = {
                currentName: 'Neko',
                snapshotPayload: { model_type: 'pngtuber' },
                restoring: false,
                proactiveRuntimeHold: true,
                ownsTemporaryAvatarOverride: true,
                temporaryAvatarOverrideToken: tutVm.win.__nekoTemporaryAvatarOverrideToken,
            };
            await controller.restoreOverride();
            assert.equal(showCurrentModelCalls, 0, 'in-flight role switch must not trigger showCurrentModel collision');
            assert.equal(reloadModelCalls, 1);
            nextRestoreReturn = true;
            tutVm.win.appState.isSwitchingCatgirl = false;
            await new Promise((r) => setTimeout(r, 220));
            assert.equal(reloadModelCalls, 2, 'deferred restore must retry after role switch finishes on the same character');
        } finally {
            tutVm.cleanup();
        }
    }

    // (4) vrm-init.js: hidden-by-Model-Manager with UNINITIALIZED vrmManager must defer initThreeJS (no render loop / no unhide).
    {
        let initCalls = 0;
        let loadCalls = 0;
        const coldVrmMgr = {
            _isInitialized: false,
            _isDisposed: false,
            _animationFrameId: null,
            scene: null,
            camera: null,
            renderer: null,
            currentModel: null,
            async initThreeJS() {
                initCalls += 1;
                this._isInitialized = true;
                this._animationFrameId = 99;
            },
            async loadModel() { loadCalls += 1; },
        };
        const coldVm = createHostVm(
            ['static/vrm/vrm-init.js'],
            {
                VRM_PATHS: { isLoaded: true },
                convertVRMModelPath: (p) => p,
                lanlan_config: { lanlan_name: 'Miko', model_type: 'live2d', live3d_sub_type: '' },
                isMainUIHiddenByModelManager: () => true,
                vrmManager: coldVrmMgr,
                fetch: async () => ({
                    ok: true,
                    json: async () => ({
                        '猫娘': {
                            Miko: {
                                model_type: 'live3d',
                                live3d_sub_type: 'vrm',
                                _reserved: { avatar: { live3d_sub_type: 'vrm', vrm: { model_path: '/user_vrm/miko.vrm' } } },
                            },
                        },
                    }),
                }),
            }
        );
        try {
            coldVm.win.VRM_PATHS.isLoaded = true;
            coldVm.win.vrmManager = coldVrmMgr;
            await coldVm.win.checkAndLoadVRM();
            assert.equal(initCalls, 0, 'hidden-by-model-manager check must defer cold initThreeJS');
            assert.equal(loadCalls, 0, 'hidden-by-model-manager check must not load VRM while cold-deferred');
            assert.equal(coldVrmMgr._animationFrameId, null, 'render loop must not start while hidden');
        } finally {
            coldVm.cleanup();
        }
    }

    // (5) vrm-init.js: Workshop VRM comparison uses full normalized path (keeps item ID), while matching equivalent URL encodings.
    {
        let serverPath = '/workshop/202/same.vrm';
        const loadedUrls = [];
        const wsVrmMgr = {
            _isInitialized: true,
            _isDisposed: false,
            _loadState: 'ready',
            _isLoadingModel: false,
            _activeLoadToken: 1,
            scene: {},
            camera: {},
            renderer: { domElement: null },
            currentModel: { url: '/workshop/101/same.vrm', vrm: { scene: {} } },
            async loadModel(url) {
                loadedUrls.push(url);
                this._activeLoadToken += 1;
                this.currentModel = { url, vrm: { scene: {} } };
                this._loadState = 'ready';
            },
            resumeRendering() {},
            setupFloatingButtons() {},
        };
        const wsVm = createHostVm(
            ['static/vrm/vrm-init.js'],
            {
                VRM_PATHS: { isLoaded: true },
                convertVRMModelPath: (p) => p,
                _vrmPathUtils: {
                    getFilename: (p) => String(p || '').split('/').pop(),
                    normalizePath: (p) => String(p || '').toLowerCase(),
                },
                lanlan_config: { lanlan_name: 'Miko', model_type: 'live3d', live3d_sub_type: 'vrm' },
                isMainUIHiddenByModelManager: () => false,
                vrmManager: wsVrmMgr,
                fetch: async () => ({
                    ok: true,
                    json: async () => ({
                        '猫娘': {
                            Miko: {
                                model_type: 'live3d',
                                live3d_sub_type: 'vrm',
                                _reserved: { avatar: { live3d_sub_type: 'vrm', vrm: { model_path: serverPath } } },
                            },
                        },
                    }),
                }),
            }
        );
        try {
            wsVm.win.VRM_PATHS.isLoaded = true;
            wsVm.win.vrmManager = wsVrmMgr;
            await wsVm.win.checkAndLoadVRM();
            assert.deepEqual(
                loadedUrls,
                ['/workshop/202/same.vrm'],
                'different Workshop item IDs with identical filename must reload'
            );

            // Equivalent URL encoding for the same Workshop asset must skip duplicate reload.
            wsVrmMgr.currentModel = { url: '/workshop/202/my%20avatar.vrm', vrm: { scene: {} } };
            serverPath = '/workshop/202/my avatar.vrm';
            await wsVm.win.checkAndLoadVRM();
            assert.equal(
                loadedUrls.length,
                1,
                'equivalent URL-encoded Workshop path must skip duplicate reload'
            );
        } finally {
            wsVm.cleanup();
        }
    }

    // (6) Greptile P1 (pc=4966829617): canceled/superseded temporary tutorial handleModelReload returning false
    //     must NOT fall back to loadTemporaryTutorialLive2dModel and must reject with tutorial_reload_superseded.
    {
        let directFallbackCalls = 0;
        let viewportPlacementCalls = 0;
        const tutSrc = fs.readFileSync(
            path.join(REPO_ROOT, 'static/tutorial/core/universal-manager.js'),
            'utf8'
        );
        const startIdx = tutSrc.indexOf('async reloadTutorialModel(');
        const endIdx = tutSrc.indexOf('setTutorialLive2dPreparing(', startIdx);
        assert.ok(startIdx > 0 && endIdx > startIdx, 'reloadTutorialModel method must exist');
        const methodSnippet = tutSrc.slice(startIdx, endIdx);
        const winStub = {
            handleModelReload: async () => false,
            console: { log() {}, info() {}, warn() {}, error() {}, debug() {} },
        };
        const holder = vm.runInNewContext(
            `({ ${methodSnippet} })`,
            { window: winStub, console: winStub.console, Error, Promise }
        );
        holder.waitForLive2dModelLoadIdleOrThrow = async () => true;
        holder.buildTutorialTemporaryModelConfig = (p) => ({ model_type: 'live2d', model_path: p?.live2d || 'yui' });
        holder.loadTemporaryTutorialLive2dModel = async () => { directFallbackCalls += 1; };
        holder.applyTutorialLive2dViewportPlacement = async () => { viewportPlacementCalls += 1; };

        await assert.rejects(
            () => holder.reloadTutorialModel('Neko', { live2d: 'yui-lolita' }, { temporary: true }),
            (err) => err && err.code === 'tutorial_reload_superseded'
        );
        assert.equal(directFallbackCalls, 0, 'superseded temporary tutorial reload must NOT trigger direct Live2D fallback');
        assert.equal(viewportPlacementCalls, 0, 'superseded temporary tutorial reload must NOT apply tutorial viewport placement');
    }
});

test('15. R10 CodeRabbit fixes: character switch pins effectiveModelType on commit, chat-sync snapshots override at reload time, superseded tutorial skips restoreOverride, deferred restore holds proactive suppression, hidden VRM check replays on showMainUI', async () => {
    // (1) app-character.js: VRM switch still commits as vrm even if tutorial mutates lanlan_config.model_type to live2d during loadModel await.
    {
        const markedKinds = [];
        const unmountedTargets = [];
        const vrmMgr = {
            _isInitialized: true,
            _isDisposed: false,
            scene: {},
            camera: {},
            renderer: { domElement: { style: { display: 'block' } } },
            currentModel: null,
            async initThreeJS() {},
            async loadModel(url) {
                // Simulate tutorial round prelude mutating shared lanlan_config during VRM load await.
                swVm.win.lanlan_config.model_type = 'live2d';
                swVm.win.lanlan_config.live3d_sub_type = '';
                this.currentModel = { url, vrm: { scene: {} } };
                this._loadState = 'ready';
                return this.currentModel;
            },
            resumeRendering() {},
            setupFloatingButtons() {},
        };
        const swVm = createHostVm(
            ['static/avatar/avatar-runtime-host.js', 'static/app/app-character.js'],
            {
                WebSocket: { OPEN: 1, CLOSING: 2, CLOSED: 3 },
                VRMManager: function () { return vrmMgr; },
                VRMCore: function () {},
                vrmManager: vrmMgr,
                VRM_PATHS: { isLoaded: true },
                convertVRMModelPath: (p) => p,
                lanlan_config: { lanlan_name: 'OldRole', model_type: 'live2d', live3d_sub_type: '' },
                appState: {
                    socket: null,
                    isSwitchingCatgirl: false,
                    _switchAttemptCounter: 0,
                    _currentSwitchAttemptId: null,
                    _pendingCatgirlSwitch: null,
                    heartbeatInterval: null,
                    autoReconnectTimeoutId: null,
                },
                showStatusToast() {},
                invalidatePendingMusicSearch() {},
                isMainUIHiddenByModelManager: () => false,
                fetch: async (url) => {
                    const s = String(url);
                    if (s.includes('/api/characters/catgirl/current')) {
                        return { ok: true, json: async () => ({ success: true }) };
                    }
                    if (s.includes('/api/characters')) {
                        return {
                            ok: true,
                            json: async () => ({
                                '猫娘': {
                                    NewVrm: {
                                        model_type: 'live3d',
                                        live3d_sub_type: 'vrm',
                                        _reserved: { avatar: { live3d_sub_type: 'vrm', vrm: { model_path: '/user_vrm/new.vrm' } } },
                                    },
                                },
                            }),
                        };
                    }
                    return { ok: true, json: async () => ({ success: true }) };
                },
            },
            {
                showStatusToast() {},
                clearAudioQueue: async () => {},
                connectWebSocket() {},
                isMainUIHiddenByModelManager: () => false,
                stopRecording() {},
                syncFloatingMicButtonState() {},
                syncFloatingScreenButtonState() {},
            }
        );
        try {
            const host = swVm.win.AvatarRuntimeHost;
            const origUnmount = host.unmountOthers.bind(host);
            const origMark = host.markActive.bind(host);
            host.unmountOthers = (target, reason, opts) => {
                unmountedTargets.push(target);
                return origUnmount(target, reason, opts);
            };
            host.markActive = (kind, meta) => {
                markedKinds.push(kind);
                return origMark(kind, meta);
            };
            const vrmReg = makeSimpleHostAdapter('vrm', { current: vrmMgr });
            host.registerAdapter(vrmReg.adapter);
            await swVm.win.handleCatgirlSwitch('NewVrm', 'OldRole');
            assert.equal(unmountedTargets.includes('vrm'), true, 'commit unmountOthers must target vrm, not tutorial-mutated live2d');
            assert.equal(markedKinds.at(-1), 'vrm', 'commit markActive must commit vrm');
            assert.equal(swVm.win.lanlan_config.model_type, 'live3d');
            assert.equal(swVm.win.lanlan_config.live3d_sub_type, 'vrm');
        } finally {
            swVm.cleanup();
        }
    }

    // (2) app-chat-sync.js: if tutorial ends during /model-sync fetch, failed rollback must NOT re-activate stale true.
    {
        const syncVm = createHostVm(
            ['static/app/app-chat-sync.js'],
            {
                lanlan_config: { lanlan_name: 'RoleA', model_type: 'live2d', live3d_sub_type: '' },
                appState: { isSwitchingCatgirl: false, _switchAttemptCounter: 1 },
                __nekoTemporaryAvatarOverrideActive: true,
                __nekoTemporaryAvatarOverrideToken: 3,
                live2dManager: {
                    _lastLoadedModelPath: '/synced/a.model3.json',
                    _modelLoadState: 'ready',
                    getCurrentModel: () => ({ id: 'a' }),
                },
                handleModelReload: async (_name, opts) => {
                    if (opts && opts.temporaryConfig) {
                        syncVm.win.__nekoTemporaryAvatarOverrideToken += 1;
                        syncVm.win.__nekoTemporaryAvatarOverrideActive = true;
                        return true;
                    }
                    return false;
                },
                fetch: async (url, init) => {
                    const s = String(url);
                    if (s.includes('/api/chat-sync/status')) {
                        return { ok: true, json: async () => ({ characters: [{ displayName: 'RoleA', characterSyncId: 'u1' }] }) };
                    }
                    if (s.includes('/api/chat-sync/characters/u1/model-sync/tok-1') && init?.method === 'POST') {
                        return { ok: true, json: async () => ({ applied: false }) };
                    }
                    if (s.includes('/api/chat-sync/characters/u1/model-sync')) {
                        // Tutorial finishes and clears temporary override DURING candidate fetch.
                        syncVm.win.__nekoTemporaryAvatarOverrideToken += 1;
                        syncVm.win.__nekoTemporaryAvatarOverrideActive = false;
                        return { ok: true, json: async () => ({ candidate: { name: 'RoleA', token: 'tok-1', path: '/synced/a.model3.json' } }) };
                    }
                    return { ok: true, json: async () => ({}) };
                },
            }
        );
        try {
            await syncVm.win.nekoChatSync.notifyMediaChanged();
            assert.equal(
                syncVm.win.__nekoTemporaryAvatarOverrideActive,
                false,
                'failed model-sync rollback must NOT reactivate a tutorial override that already ended before reload'
            );
        } finally {
            syncVm.cleanup();
        }
    }

    // (3) TutorialAvatarReloadController: tutorial_reload_superseded skips restoreOverride (no competing reload) and releases hold;
    //     deferred restore keeps proactiveRuntimeHold active until retry finishes, then dispatches active:false exactly once.
    {
        const events = [];
        let reloadCalls = 0;
        let nextRestoreReturn = false;
        const tutVm = createHostVm(
            ['static/tutorial/avatar/reload-controller.js'],
            {
                lanlan_config: { lanlan_name: 'Neko', model_type: 'pngtuber' },
                appState: { isSwitchingCatgirl: false },
                CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init?.detail || null; } },
                dispatchEvent: (ev) => { events.push(ev); },
                showCurrentModel: async () => {},
            }
        );
        try {
            const controller = tutVm.win.TutorialAvatarReloadController.createController({
                host: { id: 'tut-host' },
                resolveCurrentName: async () => 'Neko',
                fetchCharacters: async () => ({ '猫娘': { Neko: { model_type: 'pngtuber' } } }),
                buildSnapshotPayload: () => ({ model_type: 'pngtuber' }),
                reloadModel: async (_name, _payload, opts) => {
                    reloadCalls += 1;
                    if (opts && opts.temporary) {
                        const err = new Error('tutorial_temporary_model_reload_superseded');
                        err.code = 'tutorial_reload_superseded';
                        throw err;
                    }
                    return nextRestoreReturn;
                },
                applyIdentityOverride: () => {},
            });
            await assert.rejects(() => controller.beginOverride(), (e) => e && e.code === 'tutorial_reload_superseded');
            assert.equal(reloadCalls, 1, 'superseded beginOverride must NOT trigger competing restoreOverride reloadModel');
            assert.equal(controller.isProactiveRuntimeHeld(), false, 'superseded beginOverride must release proactiveRuntimeHold');
            assert.equal(controller.override, null);

            // Deferred switch restore must keep proactiveRuntimeHold active WHILE retry Promise is pending,
            // and only emit active:false once after it settles.
            events.length = 0;
            reloadCalls = 0;
            let retryStartedResolve;
            const retryStarted = new Promise((r) => { retryStartedResolve = r; });
            let releaseRetry;
            const retryGate = new Promise((r) => { releaseRetry = r; });
            const origReload = controller.reloadModel;
            controller.reloadModel = async (_name, _payload, opts) => {
                reloadCalls += 1;
                if (reloadCalls === 1) return false;
                retryStartedResolve();
                await retryGate;
                return true;
            };
            tutVm.win.appState.isSwitchingCatgirl = true;
            controller.override = {
                currentName: 'Neko',
                snapshotPayload: { model_type: 'pngtuber' },
                restoring: false,
                proactiveRuntimeHold: true,
                ownsTemporaryAvatarOverride: true,
                temporaryAvatarOverrideToken: null,
            };
            await controller.restoreOverride();
            assert.equal(controller.isProactiveRuntimeHeld(), true, 'deferred restore must keep proactiveRuntimeHold until retry starts');
            assert.equal(
                events.filter((e) => e.detail && e.detail.active === false).length,
                0,
                'must not emit suppression release before deferred restore starts'
            );
            tutVm.win.appState.isSwitchingCatgirl = false;
            await retryStarted;
            // While retry reloadModel is still awaiting, hold must remain active and no active:false emitted!
            assert.equal(controller.isProactiveRuntimeHeld(), true, 'hold must stay active while deferred reloadModel is in flight');
            assert.equal(
                events.filter((e) => e.detail && e.detail.active === false).length,
                0,
                'must not emit suppression release while deferred reloadModel is in flight'
            );
            releaseRetry();
            await new Promise((r) => setTimeout(r, 0));
            assert.equal(controller.isProactiveRuntimeHeld(), false, 'proactiveRuntimeHold must release once deferred restore settles');
            assert.equal(
                events.filter((e) => e.detail && e.detail.active === false).length,
                1,
                'suppression release must emit exactly once after deferred restore settles'
            );
            controller.reloadModel = origReload;
        } finally {
            tutVm.cleanup();
        }
    }

    // (4) handleHideMainUI never clears __nekoDeferredVrmCheckAfterMainUIShow; handleShowMainUI replays checkAndLoadVRM
    //     without pre-clearing the flag (so _isVRMLoading preserves it), and checkAndLoadVRM clears it once cold-init proceeds.
    {
        let checkReplayCalls = 0;
        let coldInitCalls = 0;
        const doc = makeFakeDocument();
        doc.head = { appendChild() {} };
        if (typeof doc.querySelectorAll !== 'function') doc.querySelectorAll = () => [];
        if (typeof doc.createElement !== 'function') doc.createElement = () => ({ id: '', textContent: '' });
        const win = {
            document: doc,
            lanlan_config: { lanlan_name: 'Miko', model_type: 'live2d', live3d_sub_type: '' },
            appState: { isSwitchingCatgirl: false },
            __nekoDeferredVrmCheckAfterMainUIShow: true,
            checkAndLoadVRM: async () => { checkReplayCalls += 1; },
            console: { log() {}, info() {}, warn() {}, error() {}, debug() {} },
            requestAnimationFrame: (fn) => fn(),
            setTimeout,
            clearTimeout,
        };
        win.window = win;
        const ctx = vm.createContext({
            window: win,
            self: win,
            document: doc,
            lanlan_config: win.lanlan_config,
            console: win.console,
            requestAnimationFrame: win.requestAnimationFrame,
            setTimeout,
            clearTimeout,
            BroadcastChannel: undefined,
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
        const modExports = runMigratedPartInContext(
            'static/app/app-interpage/bootstrap-resources-and-model-reload.js',
            ctx,
            { repoRoot: REPO_ROOT }
        );
        modExports.initBootstrapResourcesAndModelReload(rt);
        rt.handleHideMainUI();
        assert.equal(win.__nekoDeferredVrmCheckAfterMainUIShow, true, 'handleHideMainUI must NOT clear deferred VRM check flag');
        assert.equal(checkReplayCalls, 0, 'handleHideMainUI must NOT trigger checkAndLoadVRM');

        rt.handleShowMainUI();
        assert.equal(checkReplayCalls, 1, 'handleShowMainUI must replay deferred checkAndLoadVRM');
        assert.equal(win.__nekoDeferredVrmCheckAfterMainUIShow, true, 'handleShowMainUI must leave flag clearing to checkAndLoadVRM');

        // Real vrm-init.js preserves flag on _isVRMLoading early return and clears it when cold init runs unhidden.
        const coldMgr = {
            _isInitialized: false,
            _isDisposed: false,
            scene: null,
            camera: null,
            renderer: null,
            currentModel: null,
            async initThreeJS() { coldInitCalls += 1; this._isInitialized = true; this.scene = {}; this.camera = {}; this.renderer = {}; },
            async loadModel(url) { this.currentModel = { url, vrm: { scene: {} } }; this._loadState = 'ready'; },
            resumeRendering() {},
            setupFloatingButtons() {},
        };
        const vrmVm = createHostVm(
            ['static/vrm/vrm-init.js'],
            {
                VRM_PATHS: { isLoaded: true },
                convertVRMModelPath: (p) => p,
                lanlan_config: { lanlan_name: 'Miko', model_type: 'live2d', live3d_sub_type: '' },
                isMainUIHiddenByModelManager: () => false,
                __nekoDeferredVrmCheckAfterMainUIShow: true,
                _isVRMLoading: true,
                vrmManager: coldMgr,
                fetch: async () => ({
                    ok: true,
                    json: async () => ({
                        '猫娘': {
                            Miko: {
                                model_type: 'live3d',
                                live3d_sub_type: 'vrm',
                                _reserved: { avatar: { live3d_sub_type: 'vrm', vrm: { model_path: '/user_vrm/miko.vrm' } } },
                            },
                        },
                    }),
                }),
            }
        );
        try {
            vrmVm.win.VRM_PATHS.isLoaded = true;
            vrmVm.win.vrmManager = coldMgr;
            await vrmVm.win.checkAndLoadVRM();
            assert.equal(vrmVm.win.__nekoDeferredVrmCheckAfterMainUIShow, true, '_isVRMLoading early return must preserve deferred flag');
            assert.equal(coldInitCalls, 0);

            vrmVm.win._isVRMLoading = false;
            await vrmVm.win.checkAndLoadVRM();
            assert.equal(coldInitCalls, 1, 'unhidden checkAndLoadVRM must execute deferred cold init');
            assert.equal(vrmVm.win.__nekoDeferredVrmCheckAfterMainUIShow, false, 'checkAndLoadVRM must clear deferred flag once cold init runs');
        } finally {
            vrmVm.cleanup();
        }
    }
});

test('16. R12 cloud-pr-review R3 fixes: roll-forward resumes paused PNGTuber rendering, minimized Live2D does not hijack lip-sync, and cross-type VRM respects active non-VRM goodbye state', async () => {
    // (1) PNGTuber A -> PNGTuber B switch where WS switches to B and B load fails -> roll-forward must clear _renderingPaused.
    {
        const pngMgr = {
            _isDisposed: false,
            _goodbyeClicked: false,
            _isInReturnState: false,
            _renderingPaused: false,
            pauseRendering() { this._renderingPaused = true; },
            resumeRendering() { this._renderingPaused = false; },
            show() {},
            hide() {},
        };
        const oldSock = { readyState: 1, send() {}, close() {} };
        const newSock = { readyState: 1, send() {}, close() {} };
        const rfAppState = {
            socket: oldSock,
            isSwitchingCatgirl: false,
            _switchAttemptCounter: 0,
            _currentSwitchAttemptId: null,
            _pendingCatgirlSwitch: null,
            heartbeatInterval: null,
            autoReconnectTimeoutId: null,
            incomingAudioEpoch: 0,
            incomingAudioBlobQueue: [],
            pendingAudioChunkMetaQueue: [],
        };
        const rfConnect = () => { rfAppState.socket = newSock; };
        const rfVm = createHostVm(
            ['static/avatar/avatar-runtime-host.js', 'static/app/app-character.js'],
            {
                WebSocket: { CONNECTING: 0, OPEN: 1, CLOSING: 2, CLOSED: 3 },
                PNGTuberManager: function () { return pngMgr; },
                pngtuberManager: pngMgr,
                lanlan_config: { lanlan_name: 'PngA', model_type: 'pngtuber', live3d_sub_type: '' },
                appState: rfAppState,
                appConst: {},
                appUtils: { isMobile: () => false },
                showStatusToast() {},
                invalidatePendingMusicSearch() {},
                clearAudioQueue: async () => {},
                connectWebSocket: rfConnect,
                isMainUIHiddenByModelManager: () => false,
                loadPNGTuberAvatar: async () => {
                    throw new Error('pngtuber_b_load_failed');
                },
                fetch: async (url) => {
                    if (String(url).includes('/api/characters')) {
                        return {
                            ok: true,
                            json: async () => ({
                                '猫娘': {
                                    PngB: { model_type: 'pngtuber', pngtuber: { idle_image: '/b.png' } },
                                },
                            }),
                        };
                    }
                    return { ok: true, json: async () => ({ success: true }) };
                },
            },
            {
                showStatusToast() {},
                clearAudioQueue: async () => {},
                connectWebSocket: rfConnect,
                isMainUIHiddenByModelManager: () => false,
                stopRecording() {},
                syncFloatingMicButtonState() {},
                syncFloatingScreenButtonState() {},
            }
        );
        try {
            const host = rfVm.win.AvatarRuntimeHost;
            const pngReg = makeSimpleHostAdapter('pngtuber', { current: pngMgr });
            pngReg.adapter.pauseRendering = () => pngMgr.pauseRendering();
            pngReg.adapter.resumeRendering = () => pngMgr.resumeRendering();
            host.registerAdapter(pngReg.adapter);

            await rfVm.win.handleCatgirlSwitch('PngB', 'PngA');
            assert.equal(rfVm.win.lanlan_config.lanlan_name, 'PngB', 'switch after connectWebSocket must roll forward to PngB');
            assert.equal(pngMgr._renderingPaused, false, 'roll-forward must resume paused PNGTuber rendering');
        } finally {
            rfVm.cleanup();
        }
    }

    // (2) app-audio-playback.js: minimized #live2d-container (inline display cleared + .minimized class) must not hijack stopLipSync from active PNGTuber.
    {
        const pngLipStops = [];
        const l2dLipStops = [];
        const audioVm = createHostVm(
            ['static/avatar/avatar-runtime-host.js', 'static/app/app-audio-playback.js'],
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
                lanlan_config: { lanlan_name: 'Neko', model_type: 'pngtuber', live3d_sub_type: '' },
                live2dManager: { setMouthOpenY() { l2dLipStops.push('live2d'); } },
            }
        );
        try {
            const audHost = audioVm.win.AvatarRuntimeHost;
            audHost.registerAdapter(makeSimpleHostAdapter('pngtuber', {
                current: { stopLipSync() { pngLipStops.push('pngtuber'); } },
            }).adapter);
            audHost.markActive('pngtuber', { source: 'audio-minimized-test' });
            const l2dEl = audioVm.doc.getElementById('live2d-container');
            l2dEl.style.display = '';
            l2dEl.classList.remove('hidden');
            l2dEl.classList.add('minimized');
            const pngEl = audioVm.doc.getElementById('pngtuber-container');
            pngEl.style.display = 'none';
            pngEl.classList.add('hidden');

            audioVm.win.appAudioPlayback.clearAudioQueueWithoutDecoderReset();
            assert.deepEqual(pngLipStops, ['pngtuber'], 'minimized #live2d-container must not hijack stopLipSync away from active PNGTuber');
            assert.deepEqual(l2dLipStops, []);
        } finally {
            audioVm.cleanup();
        }
    }

    // (3) vrm-init.js: cross-type VRM fallback skips when current active Live2D/PNGTuber is in _goodbyeClicked state.
    {
        let vrmLoadCalls = 0;
        const vrmMgr = {
            _isInitialized: true,
            _isDisposed: false,
            _goodbyeClicked: false,
            _isInReturnState: false,
            scene: {},
            camera: {},
            renderer: { domElement: null },
            currentModel: null,
            async loadModel() { vrmLoadCalls += 1; },
        };
        const gbVm = createHostVm(
            ['static/vrm/vrm-init.js'],
            {
                VRM_PATHS: { isLoaded: true },
                convertVRMModelPath: (p) => p,
                isMainUIHiddenByModelManager: () => false,
                lanlan_config: { lanlan_name: 'Miko', model_type: 'pngtuber', live3d_sub_type: '' },
                pngtuberManager: { _goodbyeClicked: true, _isInReturnState: false },
                vrmManager: vrmMgr,
                fetch: async () => ({
                    ok: true,
                    json: async () => ({
                        '猫娘': {
                            Miko: {
                                model_type: 'live3d',
                                live3d_sub_type: 'vrm',
                                _reserved: { avatar: { live3d_sub_type: 'vrm', vrm: { model_path: '/user_vrm/miko.vrm' } } },
                            },
                        },
                    }),
                }),
            }
        );
        try {
            gbVm.win.VRM_PATHS.isLoaded = true;
            gbVm.win.vrmManager = vrmMgr;
            await gbVm.win.checkAndLoadVRM();
            assert.equal(vrmLoadCalls, 0, 'cross-type VRM fallback must skip while active PNGTuber is in goodbye/return state');
        } finally {
            gbVm.cleanup();
        }
        // Sidebar return action must also clear _isInReturnState for MMD & VRM symmetrically alongside PNGTuber.
        const buttonsSrc = readMigratedPartSource('static/app/app-buttons.js', { transpile: false });
        assert.ok(
            buttonsSrc.includes("if (kind === 'pngtuber' || kind === 'mmd' || kind === 'vrm')"),
            'handleReturnSessionAction must reset _isInReturnState symmetrically for pngtuber, mmd, and vrm'
        );
    }
});
