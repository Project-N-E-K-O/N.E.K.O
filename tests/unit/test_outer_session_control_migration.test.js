'use strict';

const assert = require('node:assert/strict');
const { foundationScript, sessionControlModule } = require('../frontend/foundation-source.cjs');
const fs = require('node:fs');
const { flatDomainScript } = require('../helpers/flat-domain-source.cjs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const REPO_ROOT = path.resolve(__dirname, '..', '..');
const { readAvatarPartSource } = require(path.join(REPO_ROOT, 'tests/frontend/_avatar_base_vm_helper.cjs'));
const { createSessionControlStore, ACTIONS } = sessionControlModule();

function installScreenReader(context) {
    const control = context.window.nekoSessionControl;
    // Avoid mounting the optional legacy DOM mirror in this reader-only fixture.
    context.window.nekoSessionControl ??= {};
    vm.runInContext(foundationScript('session-control-store'), context);
    // Exercise the same late binding used when a window replaces its store.
    context.window.nekoSessionControl = control;
}

const OUTER_SEVEN_FILES = Object.freeze([
    'static/app/app-readonly-lock.js',
    'static/app/app-settings.js',
    'static/avatar/avatar-ui-buttons/methods-state-and-cleanup.js',
    'static/live2d/live2d-core.js',
    'static/live2d/live2d-ui-buttons.js',
    'static/common_ui.js',
    'static/tutorial/yui-guide/director/foundation.js',
]);

const LEGACY_SIDEBAR_BUTTON_IDS = Object.freeze([
    'micButton',
    'screenButton',
    'stopButton',
    'muteButton',
    'resetSessionButton',
    'returnSessionButton',
]);

function readRepoFile(relPath) {
    if (relPath === 'static/app/app-readonly-lock.js') return foundationScript('app-readonly-lock');
    if (relPath === 'static/app/app-settings.js') return flatDomainScript(relPath);
    if (relPath.startsWith('static/avatar/avatar-ui-buttons/')) {
        return readAvatarPartSource(path.basename(relPath), { repoRoot: REPO_ROOT });
    }
    return fs.readFileSync(path.join(REPO_ROOT, relPath), 'utf8');
}

function makeSimpleDomElement(tagName = 'div') {
    const attributes = new Map();
    const classes = new Set();
    const listeners = new Map();
    const children = [];
    const el = {
        tagName: String(tagName).toUpperCase(),
        id: '',
        className: '',
        title: '',
        style: {},
        dataset: {},
        children,
        parentNode: null,
        removed: false,
        classList: {
            add(...names) {
                for (const name of names) classes.add(name);
            },
            remove(...names) {
                for (const name of names) classes.delete(name);
            },
            contains(name) {
                return classes.has(name);
            },
        },
        setAttribute(name, value) {
            attributes.set(name, String(value));
        },
        getAttribute(name) {
            return attributes.has(name) ? attributes.get(name) : null;
        },
        removeAttribute(name) {
            attributes.delete(name);
        },
        hasAttribute(name) {
            return attributes.has(name);
        },
        addEventListener(type, fn) {
            if (!listeners.has(type)) listeners.set(type, []);
            listeners.get(type).push(fn);
        },
        removeEventListener(type, fn) {
            const list = listeners.get(type);
            if (!list) return;
            const idx = list.indexOf(fn);
            if (idx !== -1) list.splice(idx, 1);
        },
        dispatchClick(extra = {}) {
            const list = listeners.get('click') || [];
            const event = {
                type: 'click',
                preventDefault() {},
                stopPropagation() {},
                ...extra,
            };
            for (const fn of list.slice()) fn(event);
        },
        appendChild(child) {
            children.push(child);
            if (child && typeof child === 'object') {
                child.parentNode = el;
            }
            return child;
        },
        remove() {
            el.removed = true;
            if (el.parentNode && Array.isArray(el.parentNode.children)) {
                const idx = el.parentNode.children.indexOf(el);
                if (idx !== -1) el.parentNode.children.splice(idx, 1);
            }
            el.parentNode = null;
        },
    };
    return el;
}

function makeForbiddenLegacyDomDocument(extra = {}) {
    const queriedLegacyIds = [];
    return {
        queriedLegacyIds,
        documentElement: {
            classList: {
                _set: new Set(),
                add(cls) { this._set.add(cls); },
                remove(cls) { this._set.delete(cls); },
                contains(cls) { return this._set.has(cls); },
            },
        },
        head: { appendChild() {} },
        body: makeSimpleDomElement('body'),
        activeElement: null,
        createElement(tag) {
            return makeSimpleDomElement(tag);
        },
        createElementNS(_ns, tag) {
            return makeSimpleDomElement(tag);
        },
        getElementById(id) {
            if (LEGACY_SIDEBAR_BUTTON_IDS.includes(id)) {
                queriedLegacyIds.push(id);
            }
            return null;
        },
        querySelector: () => null,
        querySelectorAll: () => [],
        addEventListener() {},
        removeEventListener() {},
        ...extra,
    };
}

function makeEventBusWindow(extra = {}) {
    const listeners = new Map();
    const dispatched = [];
    const win = {
        dispatched,
        listeners,
        addEventListener(type, fn) {
            if (!listeners.has(type)) listeners.set(type, []);
            listeners.get(type).push(fn);
        },
        removeEventListener(type, fn) {
            const list = listeners.get(type);
            if (!list) return;
            const idx = list.indexOf(fn);
            if (idx !== -1) list.splice(idx, 1);
        },
        dispatchEvent(event) {
            dispatched.push(event);
            const list = listeners.get(event.type) || [];
            for (const fn of list.slice()) fn(event);
            return true;
        },
        ...extra,
    };
    win.window = win;
    return win;
}

class FakeCustomEvent {
    constructor(type, init = {}) {
        this.type = type;
        this.detail = init.detail;
    }
}

function extractBalancedBlock(source, signature) {
    const start = source.indexOf(signature);
    assert.notEqual(start, -1, `Expected signature not found: ${signature}`);
    const braceStart = source.indexOf('{', start);
    assert.notEqual(braceStart, -1, `Opening brace not found for: ${signature}`);
    let depth = 0;
    let quote = null;
    let escaped = false;
    for (let i = braceStart; i < source.length; i += 1) {
        const ch = source[i];
        if (quote) {
            if (escaped) {
                escaped = false;
            } else if (ch === '\\') {
                escaped = true;
            } else if (ch === quote) {
                quote = null;
            }
            continue;
        }
        if (ch === "'" || ch === '"' || ch === '`') {
            quote = ch;
            continue;
        }
        if (ch === '{') {
            depth += 1;
        } else if (ch === '}') {
            depth -= 1;
            if (depth === 0) {
                return source.slice(start, i + 1);
            }
        }
    }
    throw new Error(`Unterminated block for: ${signature}`);
}

test('static guard: all 7 outer WEB-PR-1b production files have zero references to legacy #sidebar button DOM IDs', () => {
    const legacyIdPattern = new RegExp(`\\b(${LEGACY_SIDEBAR_BUTTON_IDS.join('|')})\\b`);
    const storeConsumers = OUTER_SEVEN_FILES.filter((rel) => rel !== 'static/app/app-readonly-lock.js');

    for (const rel of OUTER_SEVEN_FILES) {
        const src = readRepoFile(rel);
        const match = legacyIdPattern.exec(src);
        assert.equal(
            match,
            null,
            `${rel} must have zero dependency on legacy #sidebar button DOM IDs (matched: ${match && match[0]})`
        );
    }

    for (const rel of storeConsumers) {
        const src = readRepoFile(rel);
        assert.equal(
            src.includes('window.nekoSessionControl') || src.includes('window.nekoReadSessionScreenSharing'),
            true,
            `${rel} must read session control state from window.nekoSessionControl`
        );
    }

    const readonlySrc = readRepoFile('static/app/app-readonly-lock.js');
    assert.equal(readonlySrc.includes('[id$="-btn-mic"]'), true, 'app-readonly-lock must keep floating mic allow selector');
});

test('1. app-readonly-lock allows [id$="-btn-mic"], rejects legacy #micButton, and gates SessionControlStore without #sidebar DOM', () => {
    const lockSource = readRepoFile('static/app/app-readonly-lock.js');
    const doc = makeForbiddenLegacyDomDocument();
    const win = makeEventBusWindow({
        location: { href: 'http://127.0.0.1:48911/', origin: 'http://127.0.0.1:48911' },
        showStatusToast() {},
    });
    const ctx = {
        window: win,
        document: doc,
        navigator: {},
        URL,
        console: { info() {}, log() {}, warn() {}, error() {} },
        Date,
        setTimeout,
        clearTimeout,
    };
    vm.createContext(ctx);
    vm.runInContext(lockSource, ctx, { filename: 'static/app/app-readonly-lock.js' });

    const store = createSessionControlStore({ document: null, window: win });
    win.nekoSessionControl = store;

    const invoked = [];
    for (const actionName of Object.values(ACTIONS)) {
        store.registerAction(actionName, () => invoked.push(actionName));
    }
    store.patch({
        mic: { disabled: false },
        mute: { disabled: false },
        screen: { disabled: false },
        stop: { disabled: false },
        reset: { disabled: false },
        returnSession: { disabled: false },
    }, 'enable-all');

    function fireClickOnTarget(selectorMatcher) {
        let prevented = false;
        let stopped = false;
        const event = {
            type: 'click',
            cancelable: true,
            target: {
                nodeType: 1,
                closest(selector) {
                    return selectorMatcher(selector) ? this : null;
                },
            },
            preventDefault() { prevented = true; },
            stopImmediatePropagation() { stopped = true; },
        };
        for (const fn of (win.listeners.get('click') || []).slice()) {
            fn(event);
        }
        return { prevented, stopped };
    }

    // Lock page: floating avatar mic button stays allowlisted, legacy #micButton is blocked,
    // and all SessionControlStore actions are rejected without mutating state.
    win.nekoReadonlyLock.lock();
    assert.equal(win.nekoReadonlyLock.isLocked(), true);

    const floatingMicClick = fireClickOnTarget((sel) => sel.includes('[id$="-btn-mic"]'));
    assert.deepEqual(floatingMicClick, { prevented: false, stopped: false });

    const legacyMicClick = fireClickOnTarget((sel) => sel.includes('#micButton'));
    assert.deepEqual(legacyMicClick, { prevented: true, stopped: true });

    const seqWhileLocked = store.getState().seq;
    for (const actionName of Object.values(ACTIONS)) {
        assert.equal(store.triggerAction(actionName, { forceEnable: true }), false);
    }
    assert.deepEqual(invoked, []);
    assert.equal(store.getState().seq, seqWhileLocked);

    // Unlock page: SessionControlStore actions succeed again.
    win.nekoReadonlyLock.unlock();
    assert.equal(win.nekoReadonlyLock.isLocked(), false);
    assert.equal(store.startVoice(), true);
    assert.equal(store.startScreenShare(), true);
    assert.deepEqual(invoked, [ACTIONS.START_VOICE, ACTIONS.START_SCREEN_SHARE]);
    assert.deepEqual(doc.queriedLegacyIds, []);
});

test('C5 uses one screen reader for settings, floating buttons and desktop shortcuts', () => {
    for (const file of [OUTER_SEVEN_FILES[1], OUTER_SEVEN_FILES[2], 'static/common_ui.js']) {
        const source = readRepoFile(file);
        assert.match(source, /window\.nekoReadSessionScreenSharing\b/, file);
        assert.doesNotMatch(source, /\b(?:sessionControl|controlState)\.(?:isScreenSharing|getState)\(/, file);
    }
    const context = vm.createContext({ window: {} });
    installScreenReader(context);
    const { window: win } = context;
    const read = win.nekoReadSessionScreenSharing;
    assert.equal(read(), false);
    win.nekoSessionControl = { getState: () => ({ screen: { active: true } }) };
    assert.equal(read(), true);
    win.nekoSessionControl = { isScreenSharing: () => false, getState: () => ({ screenSharing: true }) };
    assert.equal(read(), false, 'a direct negative result wins over an outdated snapshot');
    win.nekoSessionControl = { getState: () => { throw new Error('window closed'); } };
    assert.equal(read(), false);
    win.nekoSessionControl = { isScreenSharing: () => { throw new Error('store replaced'); } };
    assert.equal(read(), false);
});

test('2. app-settings isManualScreenShareActive reads SessionControlStore without #screenButton DOM and degrades safely', () => {
    const settingsSource = readRepoFile('static/app/app-settings.js');
    const fnSource = extractBalancedBlock(settingsSource, 'function isManualScreenShareActive()');

    function loadReader(win, doc) {
        const ctx = { window: win, document: doc };
        vm.createContext(ctx);
        installScreenReader(ctx);
        return vm.runInContext(`(function () { ${fnSource}\n return isManualScreenShareActive; })()`, ctx, {
            filename: 'static/app/app-settings.js',
        });
    }

    const doc = makeForbiddenLegacyDomDocument();
    const store = createSessionControlStore({ document: null });
    const win = { nekoSessionControl: store };
    const isManualScreenShareActive = loadReader(win, doc);

    assert.equal(isManualScreenShareActive(), false);
    store.setScreenState({ active: true }, 'manual-share-on');
    assert.equal(isManualScreenShareActive(), true);
    store.setScreenState({ active: false }, 'manual-share-off');
    assert.equal(isManualScreenShareActive(), false);
    assert.deepEqual(doc.queriedLegacyIds, []);

    // Minimal getState-only stub fallback.
    const stubReader = loadReader({
        nekoSessionControl: { getState: () => ({ screenSharing: true }) },
    }, doc);
    assert.equal(stubReader(), true);

    // Isolated environment without window.nekoSessionControl degrades safely to false.
    const isolatedReader = loadReader({}, doc);
    assert.equal(isolatedReader(), false);
    assert.deepEqual(doc.queriedLegacyIds, []);
});

test('3. avatar-ui-buttons methods-state-and-cleanup syncs quick & mobile screen controls via SessionControlStore without #screenButton DOM', () => {
    const stateSource = readRepoFile('static/avatar/avatar-ui-buttons/methods-state-and-cleanup.js');

    function bootAvatarStateMixin(sessionControl) {
        const doc = makeForbiddenLegacyDomDocument();
        const win = makeEventBusWindow({
            isRecording: false,
            nekoSessionControl: sessionControl,
            t: (key) => key,
        });
        const AvatarButtonMixin = { methods: {} };
        const ctx = {
            window: win,
            document: doc,
            AvatarButtonMixin,
            isNekoIdleCatAudioEnabled: () => true,
            setNekoIdleCatAudioEnabled: () => {},
            _removeFloatingButtonsElement: () => {},
            console: { log() {}, warn() {}, error() {} },
            Object,
            Boolean,
            Array,
        };
        vm.createContext(ctx);
        installScreenReader(ctx);
        vm.runInContext(stateSource, ctx, {
            filename: 'static/avatar/avatar-ui-buttons/methods-state-and-cleanup.js',
        });
        if (typeof ctx.initMethodsStateAndCleanup === 'function') {
            ctx.initMethodsStateAndCleanup();
        }

        function Manager() {
            this._avatarPrefix = 'live2d';
            this._avatarButtonOptions = { buttonClassPrefix: 'live2d-btn' };
            this._floatingButtons = {};
        }
        AvatarButtonMixin.methods.stateAndCleanup(Manager.prototype, 'live2d', {});
        const manager = new Manager();
        return { manager, win, doc };
    }

    const store = createSessionControlStore({ document: null });
    store.setScreenState({ active: true }, 'initial-sharing');
    const { manager, doc } = bootAvatarStateMixin(store);

    // Quick screen-share button reflects initial store state and subscribes live without MutationObserver.
    const wrapper = makeSimpleDomElement('div');
    const quick = manager.createScreenShareQuickButton(wrapper);
    assert.equal(quick.button.dataset.active, 'true');
    assert.equal(quick.button.getAttribute('aria-pressed'), 'true');
    assert.equal(quick.button.style.display, 'flex');

    store.setScreenState({ active: false }, 'stop-sharing');
    assert.equal(quick.button.dataset.active, 'false');
    assert.equal(quick.button.getAttribute('aria-pressed'), 'false');
    assert.equal(quick.button.style.display, 'none');

    store.setScreenState({ active: true }, 'resume-sharing');
    assert.equal(quick.button.dataset.active, 'true');
    assert.equal(quick.button.style.display, 'flex');

    // Rebuilding quick button cleans up previous store subscription (no leak / stale DOM updates).
    const firstQuickBtn = quick.button;
    const rebuiltWrapper = makeSimpleDomElement('div');
    const rebuiltQuick = manager.createScreenShareQuickButton(rebuiltWrapper);
    assert.equal(rebuiltQuick.button.dataset.active, 'true');
    store.setScreenState({ active: false }, 'after-rebuild');
    assert.equal(rebuiltQuick.button.dataset.active, 'false');
    assert.equal(firstQuickBtn.dataset.active, 'true', 'old quick button must be unsubscribed after rebuild');

    // _syncButtonStatesWithGlobalState reconciles both mobile screen button and desktop quick button.
    const mobileScreenBtn = makeSimpleDomElement('div');
    mobileScreenBtn.dataset.active = 'true';
    manager._floatingButtons.screen = { button: mobileScreenBtn };
    manager._syncButtonStatesWithGlobalState();
    assert.equal(mobileScreenBtn.dataset.active, 'false');

    store.setScreenState({ active: true }, 'mobile-sync-on');
    manager._syncButtonStatesWithGlobalState();
    assert.equal(mobileScreenBtn.dataset.active, 'true');
    assert.equal(rebuiltQuick.button.dataset.active, 'true');

    // Explicit cleanup detaches store subscription.
    rebuiltQuick.cleanup();
    store.setScreenState({ active: false }, 'after-cleanup');
    assert.equal(rebuiltQuick.button.dataset.active, 'true', 'cleaned-up quick button must stop receiving store updates');

    // Generic subscribe()-only stub works too.
    let subListener = null;
    let unsubCount = 0;
    let stubActive = false;
    const stubEnv = bootAvatarStateMixin({
        getState: () => ({ screen: { active: stubActive } }),
        subscribe(fn) {
            subListener = fn;
            return () => { unsubCount += 1; };
        },
    });
    const stubQuick = stubEnv.manager.createScreenShareQuickButton(makeSimpleDomElement('div'));
    assert.equal(stubQuick.button.dataset.active, 'false');
    stubActive = true;
    subListener({ screen: { active: true } });
    assert.equal(stubQuick.button.dataset.active, 'true');
    stubQuick.cleanup();
    assert.equal(unsubCount, 1);

    // Isolated environment without window.nekoSessionControl degrades safely without throwing.
    const isolated = bootAvatarStateMixin(undefined);
    const isolatedQuick = isolated.manager.createScreenShareQuickButton(makeSimpleDomElement('div'));
    assert.equal(isolatedQuick.button.dataset.active, 'false');
    isolated.manager._syncButtonStatesWithGlobalState();
    isolatedQuick.cleanup();

    assert.deepEqual(doc.queriedLegacyIds, []);
});

test('4. live2d-core _syncButtonStatesWithGlobalState reads canonical isScreenSharing() from SessionControlStore without DOM or stop-state fallback (#4903 C5)', () => {
    const coreSource = readRepoFile('static/live2d/live2d-core.js');
    const methodSource = extractBalancedBlock(coreSource, '_syncButtonStatesWithGlobalState()');

    function runSync(sessionControl, isRecording = false) {
        const doc = makeForbiddenLegacyDomDocument();
        const win = { isRecording, nekoSessionControl: sessionControl };
        const activeCalls = [];
        const ctx = {
            window: win,
            document: doc,
            Boolean,
            recordCall(id, active) {
                activeCalls.push([id, active]);
            },
        };
        vm.createContext(ctx);
        const DummyClass = vm.runInContext(
            `(class { setButtonActive(id, active) { recordCall(id, active); } ${methodSource} })`,
            ctx,
            { filename: 'static/live2d/live2d-core.js' }
        );
        const instance = new DummyClass();
        instance._floatingButtons = { mic: { button: {} }, screen: { button: {} } };
        instance._syncButtonStatesWithGlobalState();
        assert.deepEqual(doc.queriedLegacyIds, [], '_syncButtonStatesWithGlobalState must never query legacy sidebar DOM IDs');
        return { activeCalls, queriedLegacyIds: doc.queriedLegacyIds };
    }

    const store = createSessionControlStore({ document: null });

    // Default idle -> screen false.
    let res = runSync(store, false);
    assert.deepEqual(res.activeCalls, [['mic', false], ['screen', false]]);
    assert.deepEqual(res.queriedLegacyIds, []);

    // Active screen share via screen.active -> screen true.
    store.setScreenState({ active: true }, 'screen-active');
    res = runSync(store, true);
    assert.deepEqual(res.activeCalls, [['mic', true], ['screen', true]]);

    // C5 closure: unrelated stop.disabled === false without screen.active must NOT
    // falsely mark the screen-share button active.
    store.patch({ screen: { active: false }, stop: { disabled: false } }, 'stop-enabled-only');
    res = runSync(store, true);
    assert.deepEqual(res.activeCalls, [['mic', true], ['screen', false]]);

    // Both inactive -> screen false.
    store.patch({ screen: { active: false }, stop: { disabled: true } }, 'all-off');
    res = runSync(store, false);
    assert.deepEqual(res.activeCalls, [['mic', false], ['screen', false]]);

    // Partial stub without canonical isScreenSharing() degrades safely to false
    // even when raw state reports screen.active === true (no legacy getState fallback).
    res = runSync({ getState: () => ({ screen: { active: true }, stop: { disabled: false } }) }, false);
    assert.deepEqual(res.activeCalls, [['mic', false], ['screen', false]]);

    // Isolated environment without store degrades safely to false.
    res = runSync(undefined, false);
    assert.deepEqual(res.activeCalls, [['mic', false], ['screen', false]]);
    assert.deepEqual(res.queriedLegacyIds, []);
});

test('5. live2d-ui-buttons mic click handler guards starting mic via SessionControlStore without #micButton DOM', () => {
    const uiButtonsSource = readRepoFile('static/live2d/live2d-ui-buttons.js');
    const clickListenerStart = uiButtonsSource.indexOf("btn.addEventListener('click', (e) => {");
    assert.notEqual(clickListenerStart, -1, 'live2d-ui-buttons click listener not found');
    const handlerBody = extractBalancedBlock(
        uiButtonsSource.slice(clickListenerStart),
        "(e) => {"
    );

    function createMicClickHarness({ sessionControl, isMicStarting = false, initialActive = 'false' }) {
        const doc = makeForbiddenLegacyDomDocument();
        const win = makeEventBusWindow({
            isMicStarting,
            isRecording: false,
            nekoSessionControl: sessionControl,
        });
        const btn = { dataset: { active: initialActive } };
        const config = { id: 'mic', popupToggle: false };
        const ctx = {
            window: win,
            document: doc,
            CustomEvent: FakeCustomEvent,
            Boolean,
            btn,
            config,
        };
        vm.createContext(ctx);
        const onClick = vm.runInContext(`(${handlerBody})`, ctx, {
            filename: 'static/live2d/live2d-ui-buttons.js',
        });
        return {
            click() {
                onClick({ stopPropagation() {} });
            },
            btn,
            dispatched: win.dispatched,
            queriedLegacyIds: doc.queriedLegacyIds,
        };
    }

    // Store mic.active === true + window.isMicStarting === true -> syncs visual active and suppresses duplicate toggle.
    const activeStore = createSessionControlStore({ document: null });
    activeStore.setMicState({ active: true }, 'starting');
    const h1 = createMicClickHarness({ sessionControl: activeStore, isMicStarting: true, initialActive: 'false' });
    h1.click();
    // 圆钮亮起只看 data-active（图标只有一层，不再换透明度）
    assert.equal(h1.btn.dataset.active, 'true');
    assert.equal(h1.dispatched.length, 0);
    assert.deepEqual(h1.queriedLegacyIds, []);

    // Store mic.active === false (even if isMicStarting === true) -> dispatches live2d-mic-toggle normally.
    const idleStore = createSessionControlStore({ document: null });
    const h2 = createMicClickHarness({ sessionControl: idleStore, isMicStarting: true, initialActive: 'false' });
    h2.click();
    assert.equal(h2.dispatched.length, 1);
    assert.equal(h2.dispatched[0].type, 'live2d-mic-toggle');
    assert.equal(h2.dispatched[0].detail.active, true);

    // Store mic.active === true + isMicStarting === false -> normal user click toggles off.
    const h3 = createMicClickHarness({ sessionControl: activeStore, isMicStarting: false, initialActive: 'true' });
    h3.click();
    assert.equal(h3.dispatched.length, 1);
    assert.equal(h3.dispatched[0].type, 'live2d-mic-toggle');
    assert.equal(h3.dispatched[0].detail.active, false);

    // Isolated environment without store degrades safely to window.isMicStarting
    // (matching VRM/MMD/PNGTuber startup click guards).
    const h4 = createMicClickHarness({ sessionControl: undefined, isMicStarting: true, initialActive: 'false' });
    h4.click();
    assert.equal(h4.btn.dataset.active, 'true');
    assert.equal(h4.dispatched.length, 0);

    const h5 = createMicClickHarness({ sessionControl: undefined, isMicStarting: false, initialActive: 'false' });
    h5.click();
    assert.equal(h5.dispatched.length, 1);
    assert.equal(h5.dispatched[0].detail.active, true);
    assert.deepEqual(h5.queriedLegacyIds, []);
});

test('6. common_ui toggleScreenShare reads SessionControlStore without #screenButton DOM and degrades safely', () => {
    const commonUiSource = readRepoFile('static/common_ui.js');
    const start = commonUiSource.indexOf('window.toggleScreenShare = function () {');
    const end = commonUiSource.indexOf('/**\n * 触发截图功能', start);
    assert.ok(start !== -1 && end > start, 'toggleScreenShare slice found in common_ui.js');
    const slice = commonUiSource.slice(start, end);

    function loadToggleScreenShare({ sessionControl, isRecording = false, isStartPending = false }) {
        const doc = makeForbiddenLegacyDomDocument();
        const toasts = [];
        const win = makeEventBusWindow({
            isRecording,
            nekoSessionControl: sessionControl,
            isScreenSharingStartPending: () => isStartPending,
            showStatusToast: (msg) => toasts.push(msg),
            t: (key) => key,
        });
        const ctx = {
            window: win,
            document: doc,
            console: { log() {}, warn() {}, error() {} },
            CustomEvent: FakeCustomEvent,
            blockNekoShortcutDuringTutorial: () => false,
            Boolean,
        };
        vm.createContext(ctx);
        installScreenReader(ctx);
        vm.runInContext(slice, ctx, { filename: 'static/common_ui.js' });
        return { win, toasts, queriedLegacyIds: doc.queriedLegacyIds };
    }

    const store = createSessionControlStore({ document: null });

    // Inactive & not recording -> blocked with toast, no event dispatched.
    let env = loadToggleScreenShare({ sessionControl: store, isRecording: false });
    env.win.toggleScreenShare();
    assert.equal(env.win.dispatched.length, 0);
    assert.equal(env.toasts.length, 1);
    assert.deepEqual(env.queriedLegacyIds, []);

    // Inactive & recording -> dispatches live2d-screen-toggle(active: true).
    env = loadToggleScreenShare({ sessionControl: store, isRecording: true });
    env.win.toggleScreenShare();
    assert.equal(env.win.dispatched.length, 1);
    assert.equal(env.win.dispatched[0].type, 'live2d-screen-toggle');
    assert.equal(env.win.dispatched[0].detail.active, true);

    // Active in SessionControlStore -> dispatches live2d-screen-toggle(active: false) even if not recording.
    store.setScreenState({ active: true }, 'sharing-on');
    env = loadToggleScreenShare({ sessionControl: store, isRecording: false });
    env.win.toggleScreenShare();
    assert.equal(env.win.dispatched.length, 1);
    assert.equal(env.win.dispatched[0].type, 'live2d-screen-toggle');
    assert.equal(env.win.dispatched[0].detail.active, false);
    assert.deepEqual(env.queriedLegacyIds, []);

    // Minimal getState-only stub works.
    env = loadToggleScreenShare({
        sessionControl: { getState: () => ({ screenSharing: true }) },
        isRecording: false,
    });
    env.win.toggleScreenShare();
    assert.equal(env.win.dispatched.length, 1);
    assert.equal(env.win.dispatched[0].detail.active, false);

    // Isolated environment without store degrades safely (treated as inactive).
    env = loadToggleScreenShare({ sessionControl: undefined, isRecording: true });
    env.win.toggleScreenShare();
    assert.equal(env.win.dispatched.length, 1);
    assert.equal(env.win.dispatched[0].detail.active, true);
    assert.deepEqual(env.queriedLegacyIds, []);
});

test('7. yui-guide director foundation tracks voiceUsed via SessionControlStore without #micButton DOM', () => {
    const foundationSource = readRepoFile('static/tutorial/yui-guide/director/foundation.js');

    function bootFoundation({ sessionControl, clock }) {
        const storage = new Map();
        const doc = makeForbiddenLegacyDomDocument();
        const win = makeEventBusWindow({
            nekoSessionControl: sessionControl,
            localStorage: {
                getItem: (k) => (storage.has(k) ? storage.get(k) : null),
                setItem: (k, v) => storage.set(k, String(v)),
                removeItem: (k) => storage.delete(k),
            },
            location: { pathname: '/', href: 'http://127.0.0.1:48911/' },
        });
        const FakeDate = { now: () => clock.now };
        const ctx = {
            window: win,
            document: doc,
            localStorage: win.localStorage,
            navigator: { userAgent: '' },
            console: { log() {}, warn() {}, error() {} },
            Date: FakeDate,
            CustomEvent: FakeCustomEvent,
            Object,
            Array,
            Number,
            String,
            Boolean,
            Math,
            JSON,
            Set,
            Map,
            Promise,
            setTimeout,
            clearTimeout,
        };
        vm.createContext(ctx);
        const { runMigratedPartInContext } = require('../../static/app-part-test-utils.cjs');
        win.NekoGuideCore = runMigratedPartInContext('frontend/app-shell/src/entries/guide-core.ts', ctx);
        vm.runInContext(foundationSource, ctx, {
            filename: 'static/tutorial/yui-guide/director/foundation.js',
        });
        return { ns: win.__YuiGuideDirector, win, doc, storage };
    }

    const clock = { now: 1_000_000 };
    const store = createSessionControlStore({ document: null });
    const { ns, doc } = bootFoundation({ sessionControl: store, clock });

    // Idle store on boot must not prematurely mark voiceUsed.
    assert.equal(ns.hasAvatarFloatingGuideUsage('voiceUsed'), false);

    // Day 1 ends at t=1_001_000. A failed/cancelled startup attempt that only sets
    // mic.active without entering mic.recording must NOT falsely persist voiceUsed.
    clock.now = 1_001_000;
    ns.recordAvatarFloatingGuideRoundEnd(1);

    clock.now = 1_001_500;
    store.setMicState({ active: true, recording: false }, 'voice-start-attempt');
    store.setMicState({ active: false, recording: false }, 'voice-start-cancelled');
    assert.equal(ns.hasAvatarFloatingGuideUsage('voiceUsed'), false);

    // Actual voice capture (mic.recording: false -> true) at t=1_002_000 records voiceUsed.
    clock.now = 1_002_000;
    store.setMicState({ active: true, recording: true }, 'mic-capture-starting');
    assert.equal(ns.hasAvatarFloatingGuideUsage('voiceUsed'), true);
    assert.equal(ns.readAvatarFloatingGuideUsageState().voiceUsedAt, 1_002_000);

    // Stopping voice must NOT mark voiceUsed again.
    clock.now = 1_002_800;
    store.setMicState({ active: false, recording: false }, 'voice-stop');
    assert.equal(ns.readAvatarFloatingGuideUsageState().voiceUsedAt, 1_002_000);

    clock.now = 1_003_000;
    ns.recordAvatarFloatingGuideRoundStart(3);
    assert.equal(ns.hasAvatarFloatingGuideVoiceUsedAfterDay1EndBeforeRoundStart(3), true);

    // A later reconnect after Day 3 starts must NOT overwrite the already-qualified
    // Day 1 -> Day 3 voiceUsedAt timestamp past day3StartedAt.
    clock.now = 1_005_000;
    store.setMicState({ active: true, recording: true }, 'memory-edited-reconnect');
    assert.equal(ns.readAvatarFloatingGuideUsageState().voiceUsedAt, 1_002_000);
    assert.equal(ns.hasAvatarFloatingGuideVoiceUsedAfterDay1EndBeforeRoundStart(3), true);
    assert.deepEqual(doc.queriedLegacyIds, []);

    // Already-recording store at boot marks voiceUsed immediately.
    const preRecordingStore = createSessionControlStore({ document: null });
    preRecordingStore.setMicState({ active: true, recording: true }, 'pre-recording');
    const preClock = { now: 2_000_000 };
    const preBoot = bootFoundation({ sessionControl: preRecordingStore, clock: preClock });
    assert.equal(preBoot.ns.hasAvatarFloatingGuideUsage('voiceUsed'), true);
    assert.equal(preBoot.ns.readAvatarFloatingGuideUsageState().voiceUsedAt, 2_000_000);

    // 1-arg subscribe(nextState) stub (without prevState) still detects false -> true recording transition.
    let singleArgListener = null;
    const singleArgClock = { now: 3_000_000 };
    const singleArgBoot = bootFoundation({
        sessionControl: {
            isMicRecording: () => false,
            subscribe(fn) {
                singleArgListener = fn;
                return () => {};
            },
        },
        clock: singleArgClock,
    });
    assert.equal(singleArgBoot.ns.hasAvatarFloatingGuideUsage('voiceUsed'), false);
    singleArgClock.now = 3_001_000;
    singleArgListener({ voiceRecording: true });
    assert.equal(singleArgBoot.ns.hasAvatarFloatingGuideUsage('voiceUsed'), true);
    assert.equal(singleArgBoot.ns.readAvatarFloatingGuideUsageState().voiceUsedAt, 3_001_000);

    // Isolated environment without window.nekoSessionControl (e.g. api_key_settings.html) degrades safely
    // and still tracks live2d-mic-toggle.
    const isolatedClock = { now: 4_000_000 };
    const isolatedBoot = bootFoundation({ sessionControl: undefined, clock: isolatedClock });
    assert.equal(isolatedBoot.ns.hasAvatarFloatingGuideUsage('voiceUsed'), false);
    isolatedBoot.win.dispatchEvent(new FakeCustomEvent('live2d-mic-toggle', { detail: { active: true } }));
    assert.equal(isolatedBoot.ns.hasAvatarFloatingGuideUsage('voiceUsed'), true);
    assert.deepEqual(isolatedBoot.doc.queriedLegacyIds, []);
});
