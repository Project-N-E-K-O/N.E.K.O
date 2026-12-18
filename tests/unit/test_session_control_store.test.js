'use strict';
const { flatDomainScript } = require('../helpers/flat-domain-source.cjs');

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const REPO_ROOT = path.resolve(__dirname, '..', '..');
const STORE_PATH = path.join(REPO_ROOT, 'static', 'app', 'session-control-store.js');
const { createSessionControlStore, ACTIONS } = require(STORE_PATH);

function makeFakeButton(id, { disabled = false, classes = [] } = {}) {
    const classSet = new Set(classes);
    const listeners = new Map();
    const ops = [];
    const btn = {
        id,
        disabled,
        clickCount: 0,
        ops,
        listeners,
        classList: {
            add(...names) {
                for (const name of names) {
                    ops.push(`add:${name}`);
                    classSet.add(name);
                }
            },
            remove(...names) {
                for (const name of names) {
                    ops.push(`remove:${name}`);
                    classSet.delete(name);
                }
            },
            contains(name) {
                return classSet.has(name);
            },
            toArray() {
                return Array.from(classSet).sort();
            }
        },
        addEventListener(type, fn) {
            if (!listeners.has(type)) listeners.set(type, []);
            listeners.get(type).push(fn);
        },
        click() {
            btn.clickCount += 1;
            throw new Error(`Unexpected synthetic DOM .click() on #${id}`);
        }
    };
    return btn;
}

function makeFakeSidebarDoc() {
    const buttons = new Map([
        ['micButton', makeFakeButton('micButton', { disabled: false })],
        ['muteButton', makeFakeButton('muteButton', { disabled: true })],
        ['screenButton', makeFakeButton('screenButton', { disabled: true })],
        ['stopButton', makeFakeButton('stopButton', { disabled: true })],
        ['resetSessionButton', makeFakeButton('resetSessionButton', { disabled: false })],
        ['returnSessionButton', makeFakeButton('returnSessionButton', { disabled: false })]
    ]);
    return {
        buttons,
        doc: {
            getElementById(id) {
                return buttons.get(id) || null;
            }
        }
    };
}

test('default state matches template button defaults and getState returns defensive snapshots', () => {
    const store = createSessionControlStore({ document: null });
    const initial = store.getState();

    assert.equal(initial.seq, 0);
    assert.deepEqual(initial.mic, { disabled: false, active: false, recording: false });
    assert.deepEqual(initial.mute, { disabled: true, active: false, recording: false });
    assert.deepEqual(initial.screen, { disabled: true, active: false });
    assert.deepEqual(initial.stop, { disabled: true, active: false, recording: false });
    assert.deepEqual(initial.reset, { disabled: false });
    assert.deepEqual(initial.returnSession, { disabled: false });
    assert.equal(initial.voiceActive, false);
    assert.equal(initial.voiceRecording, false);
    assert.equal(initial.screenSharing, false);
    assert.equal(store.isReady(), true);

    // Mutating the snapshot must never leak into store internals.
    initial.mic.disabled = true;
    initial.screen.active = true;
    assert.equal(store.isMicDisabled(), false);
    assert.equal(store.isScreenSharing(), false);
});

test('patch notifies subscribers only on real transitions and stays idempotent on duplicate writes', () => {
    const store = createSessionControlStore({ document: null });
    const events = [];
    const screenEvents = [];
    const unsubAll = store.subscribe((next, prev, changed, meta) => {
        events.push({ seq: next.seq, prevSeq: prev.seq, changed, meta, screenSharing: next.screenSharing });
    });
    const unsubScreen = store.subscribeScreenSharing((sharing, snapshot, meta) => {
        screenEvents.push({ sharing, seq: snapshot.seq, meta });
    });

    // No-op write matching initial defaults does not advance seq or notify.
    assert.equal(store.patch({ mic: { disabled: false, active: false } }, 'noop'), false);
    assert.equal(store.getState().seq, 0);
    assert.equal(events.length, 0);
    assert.equal(screenEvents.length, 0);

    // Real voice start mutation notifies general subscriber, not screen subscriber.
    assert.equal(
        store.patch({ mic: { active: true, disabled: true }, mute: { disabled: false } }, 'voice-start'),
        true
    );
    assert.equal(store.getState().seq, 1);
    assert.equal(events.length, 1);
    assert.deepEqual(events[0].changed, ['mic.disabled', 'mic.active', 'mute.disabled']);
    assert.deepEqual(events[0].meta, { reason: 'voice-start' });
    assert.equal(screenEvents.length, 0);

    // Duplicate patch is idempotent.
    assert.equal(
        store.patch({ mic: { active: true, disabled: true }, mute: { disabled: false } }, 'voice-start-dup'),
        false
    );
    assert.equal(store.getState().seq, 1);
    assert.equal(events.length, 1);

    // Screen sharing toggle notifies both general and screen-sharing subscribers.
    assert.equal(store.setScreenState({ active: true, disabled: true }, 'screen-on'), true);
    assert.equal(store.isScreenSharing(), true);
    assert.equal(screenEvents.length, 1);
    assert.equal(screenEvents[0].sharing, true);

    assert.equal(store.setScreenState({ active: true }, 'screen-on-dup'), false);
    assert.equal(screenEvents.length, 1);

    // Unsubscribe stops future notifications and is idempotent.
    unsubScreen();
    unsubScreen();
    assert.equal(store.setScreenState({ active: false, disabled: false }, 'screen-off'), true);
    assert.equal(screenEvents.length, 1);
    assert.equal(events.length, 3);

    unsubAll();
    assert.equal(store.reset('cleanup'), true);
    assert.equal(events.length, 3);
});

test('a throwing subscriber does not break state transition or remaining subscribers', () => {
    const store = createSessionControlStore({ document: null });
    const received = [];
    const origError = console.error;
    console.error = () => {};
    try {
        store.subscribe(() => {
            throw new Error('boom');
        });
        store.subscribe((next) => {
            received.push(next.screenSharing);
        });
        assert.equal(store.setScreenState({ active: true }, 'test'), true);
        assert.deepEqual(received, [true]);
        assert.equal(store.isScreenSharing(), true);
    } finally {
        console.error = origError;
    }
});

test('explicit action registration, disabled gating, forceEnable, and repeat-trigger idempotency', () => {
    const store = createSessionControlStore({ document: null });
    assert.equal(store.hasAction(ACTIONS.START_VOICE), false);
    assert.equal(store.canStartVoice(), false);
    assert.equal(store.startVoice(), false);

    assert.throws(() => store.registerAction('unknownAction', () => {}), /Unknown session control action/);
    assert.throws(() => store.registerAction(ACTIONS.START_VOICE, null), /must be a function/);

    let startCalls = 0;
    const firstHandler = () => {
        startCalls += 1;
        // Mirrors real app-buttons.js synchronous activation before first await.
        store.setMicState({ active: true, disabled: true }, 'start-handler');
    };
    const unregisterFirst = store.registerAction(ACTIONS.START_VOICE, firstHandler);
    assert.equal(store.canStartVoice(), true);

    // First call succeeds synchronously; immediate duplicate call is rejected because mic is now disabled.
    assert.equal(store.startVoice({ reason: 'first' }), true);
    assert.equal(store.startVoice({ reason: 'duplicate' }), false);
    assert.equal(startCalls, 1);
    assert.equal(store.isMicActive(), true);
    assert.equal(store.isMicDisabled(), true);

    // Re-registering replaces the handler; calling the stale unregister must not clear the newer handler,
    // even when the exact same function reference is re-registered.
    let secondCalls = 0;
    const secondHandler = () => {
        secondCalls += 1;
    };
    const unregisterSecondA = store.registerAction(ACTIONS.START_VOICE, secondHandler);
    const unregisterSecondB = store.registerAction(ACTIONS.START_VOICE, secondHandler);
    unregisterFirst();
    unregisterSecondA();
    assert.equal(store.hasAction(ACTIONS.START_VOICE), true);
    store.setMicState({ disabled: false, active: false }, 're-enable');
    assert.equal(store.startVoice(), true);
    assert.equal(secondCalls, 1);
    unregisterSecondB();
    assert.equal(store.hasAction(ACTIONS.START_VOICE), false);

    // resetSession honors disabled gating unless forceEnable: true is explicitly requested.
    let resetCalls = 0;
    store.registerAction(ACTIONS.RESET_SESSION, () => {
        resetCalls += 1;
    });
    store.setResetState({ disabled: true }, 'voice-starting');
    assert.equal(store.resetSession(), false);
    assert.equal(resetCalls, 0);

    assert.equal(store.resetSession({ forceEnable: true, reason: 'goodbye' }), true);
    assert.equal(resetCalls, 1);
    assert.equal(store.isResetDisabled(), false);
});

test('one-way DOM mirroring keeps legacy #sidebar buttons synchronized for unmigrated WEB-PR-1b consumers', () => {
    const { buttons, doc } = makeFakeSidebarDoc();
    const store = createSessionControlStore({ document: doc });

    // Transition to active voice + screen share.
    store.patch({
        mic: { disabled: true, active: true, recording: true },
        mute: { disabled: false },
        screen: { disabled: true, active: true },
        stop: { disabled: false },
        reset: { disabled: false },
        returnSession: { disabled: true }
    }, 'voice-and-screen');

    assert.equal(buttons.get('micButton').disabled, true);
    assert.deepEqual(buttons.get('micButton').classList.toArray(), ['active', 'recording']);
    assert.equal(buttons.get('muteButton').disabled, false);
    assert.equal(buttons.get('screenButton').disabled, true);
    assert.deepEqual(buttons.get('screenButton').classList.toArray(), ['active']);
    assert.equal(buttons.get('stopButton').disabled, false);
    assert.equal(buttons.get('resetSessionButton').disabled, false);
    assert.equal(buttons.get('returnSessionButton').disabled, true);

    // Redundant patch must not churn classList ops (avoids spurious MutationObserver ticks).
    const opsBeforeNoop = buttons.get('screenButton').ops.length;
    store.setScreenState({ active: true, disabled: true }, 'redundant');
    assert.equal(buttons.get('screenButton').ops.length, opsBeforeNoop);

    // Triggering explicit actions never calls synthetic DOM .click().
    let voiceStarts = 0;
    store.setMicState({ disabled: false, active: false, recording: false }, 'idle');
    store.registerAction(ACTIONS.START_VOICE, () => {
        voiceStarts += 1;
    });
    assert.equal(store.startVoice(), true);
    assert.equal(voiceStarts, 1);
    assert.equal(buttons.get('micButton').clickCount, 0);
});

test('pure-JS mode without #sidebar DOM runs app-buttons, app-game-voice-control, interpage reload, and terminal demotion cleanly', async () => {
    const store = createSessionControlStore({ document: null });

    const sent = [];
    const toasts = [];
    const composerHidden = [];
    const windowListeners = new Map();
    const S = {
        dom: {},
        screenshotCounter: 0,
        isTextSessionActive: false,
        isRecording: false,
        voiceChatActive: false,
        voiceStartPending: false,
        isSwitchingMode: false,
        proactiveChatEnabled: false,
        gameRouteActive: true,
        gameRouteGameType: 'soccer',
        gameRouteSessionId: 'soccer-1',
        gameRouteInstanceId: 'inst-1',
        socket: {
            readyState: 1,
            send(raw) {
                sent.push(JSON.parse(raw));
            }
        }
    };

    let receiptSlot = null;
    const win = {
        appState: S,
        appConst: {},
        appUtils: { isMobile: () => false },
        nekoSessionControl: store,
        lanlan_config: { lanlan_name: 'Lan' },
        location: { pathname: '/', origin: 'http://localhost:48911' },
        t: (k) => k,
        showStatusToast: (msg) => toasts.push(msg),
        showVoicePreparingToast() {},
        hideVoicePreparingToast() {},
        syncVoiceChatComposerHidden: (hidden) => composerHidden.push(hidden),
        syncFloatingMicButtonState() {},
        syncFloatingScreenButtonState() {},
        stopRecording() { S.isRecording = false; },
        stopMicCapture: async () => { S.isRecording = false; },
        startScreenSharing() {},
        stopScreenSharing() {},
        hideLive2d() {},
        clearAudioQueue: async () => {},
        teardownScreenSharing() {},
        stopProactiveChatSchedule() {},
        stopProactiveVisionDuringSpeech() {},
        hasAnyChatModeEnabled: () => false,
        resetProactiveChatBackoff() {},
        isNekoGoodbyeModeActive: () => false,
        offerVoiceStartReceipt(r) { receiptSlot = r || null; },
        takeVoiceStartReceipt() {
            const current = receiptSlot;
            receiptSlot = null;
            return current;
        },
        waitForVoiceConfigSwitchReady: () => Promise.resolve({ timedOut: true }),
        sessionStartIsCurrent: () => false,
        sessionStartSuperseded: () => false,
        addEventListener(type, fn) {
            if (!windowListeners.has(type)) windowListeners.set(type, []);
            windowListeners.get(type).push(fn);
        },
        removeEventListener() {},
        dispatchEvent(ev) {
            for (const fn of (windowListeners.get(ev.type) || []).slice()) fn(ev);
            return true;
        },
        setTimeout: (fn) => { fn(); return 0; },
        clearTimeout() {},
        setInterval: () => 0,
        clearInterval() {},
        CustomEvent: class CustomEvent {
            constructor(type, init = {}) {
                this.type = type;
                this.detail = init.detail;
            }
        }
    };
    const emptyDoc = {
        body: {
            classList: { add() {}, remove() {}, contains: () => false },
            appendChild() {}
        },
        documentElement: {},
        getElementById: () => null,
        querySelector: () => null,
        querySelectorAll: () => [],
        addEventListener() {},
        createElement: () => ({
            style: {},
            dataset: {},
            children: [],
            classList: { add() {}, remove() {}, contains: () => false },
            addEventListener() {},
            appendChild() {}
        })
    };
    win.document = emptyDoc;

    const ctx = {
        window: win,
        document: emptyDoc,
        console: { log() {}, warn() {}, error() {}, debug() {} },
        WebSocket: { OPEN: 1 },
        CustomEvent: win.CustomEvent,
        Promise,
        setTimeout: win.setTimeout,
        clearTimeout: win.clearTimeout,
        setInterval: win.setInterval,
        clearInterval: win.clearInterval,
        localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
        navigator: { userAgent: '' },
        fetch: () => Promise.resolve({ ok: true, json: () => Promise.resolve({ available: false, enabled: false }) }),
        Object, Array, Date, Math, Number, String, JSON, Error, Set, Map, encodeURIComponent
    };
    ctx.globalThis = ctx;
    vm.createContext(ctx);

    // Load app-buttons.js without any #sidebar DOM elements.
    const buttonsSrc = fs.readFileSync(path.join(REPO_ROOT, 'static', 'app', 'app-buttons.js'), 'utf8');
    vm.runInContext(buttonsSrc, ctx, { filename: 'static/app/app-buttons.js' });
    assert.doesNotThrow(() => win.appButtons.init());
    for (const action of Object.values(ACTIONS)) {
        assert.equal(store.hasAction(action), true, `appButtons.init must register ${action}`);
    }

    // 1) Start voice via store (no #micButton DOM) fails cleanly on voiceConfigSwitchTimedOut and restores state.
    const receipt = { accepted: false, outcome: 'pending' };
    win.offerVoiceStartReceipt(receipt);
    assert.equal(store.startVoice({ reason: 'no-dom-test' }), true);
    await new Promise((resolve) => setImmediate(resolve));
    assert.equal(receipt.accepted, true);
    assert.equal(receipt.outcome, 'failed');
    assert.equal(store.isMicActive(), false);
    assert.equal(store.isMicDisabled(), false);
    assert.equal(store.isMuteDisabled(), true);
    assert.equal(store.isScreenDisabled(), true);
    assert.equal(store.isStopDisabled(), true);
    assert.deepEqual(composerHidden, [true, false]);

    // 2) Reset session in goodbye mode via store (forceEnable overrides disabled reset slot).
    win.isNekoGoodbyeModeActive = () => true;
    store.setResetState({ disabled: true }, 'during-voice-start');
    assert.equal(store.resetSession({ forceEnable: true, reason: 'goodbye-no-dom' }), true);
    assert.equal(store.isMicDisabled(), true);
    assert.equal(store.isResetDisabled(), true);
    assert.equal(store.isReturnSessionDisabled(), false);
    assert.ok(sent.some((msg) => msg.action === 'end_session' && msg.goodbye_active === true));

    // 3) Reset session in normal mode restores mic and disables returnSession.
    win.isNekoGoodbyeModeActive = () => false;
    assert.equal(store.resetSession({ forceEnable: true, reason: 'manual-no-dom' }), true);
    assert.equal(store.isMicDisabled(), false);
    assert.equal(store.isResetDisabled(), true);
    assert.equal(store.isReturnSessionDisabled(), true);

    // 4) Interpage handleMemoryEdited reconnects voice via SessionControlStore without DOM.
    let reconnectCalls = 0;
    store.registerAction(ACTIONS.START_VOICE, () => { reconnectCalls += 1; });
    S.isRecording = true;
    const {
        runMigratedPartInContext,
    } = require(path.join(REPO_ROOT, 'static', 'app-part-test-utils.cjs'));
    const bootstrapMod = runMigratedPartInContext(
        'static/app/app-interpage/bootstrap-resources-and-model-reload.js',
        ctx,
        { repoRoot: REPO_ROOT }
    );
    const interpageRt = bootstrapMod.createInterpageRuntime();
    bootstrapMod.initBootstrapResourcesAndModelReload(interpageRt);
    await interpageRt.handleMemoryEdited('Lan', { silent: true });
    assert.equal(reconnectCalls, 1);

    // 5) app-screen.js switchMicCapture / switchScreenSharing / resetScreenSharingControls work with zero #sidebar DOM.
    const screenSrc = fs.readFileSync(path.join(REPO_ROOT, 'static', 'app', 'app-screen.js'), 'utf8');
    let micStartCount = 0;
    let micStopCount = 0;
    win.startMicCapture = async () => { micStartCount += 1; };
    win.stopMicCapture = async () => { micStopCount += 1; };
    win.safeT = (_k, fb) => fb;
    ctx.sessionStorage = { getItem: () => null, setItem() {}, removeItem() {} };
    vm.runInContext(screenSrc, ctx, { filename: 'static/app/app-screen.js' });

    store.setMuteState({ disabled: true }, 'test-idle');
    await win.switchMicCapture();
    assert.equal(micStartCount, 1);
    store.setMuteState({ disabled: false }, 'test-recording');
    await win.switchMicCapture();
    assert.equal(micStopCount, 1);

    // Screen sharing state toggles cleanly through store without DOM.
    store.setScreenState({ active: true, disabled: true }, 'test-share-on');
    store.setStopState({ disabled: false }, 'test-share-on');
    S.isRecording = true;
    await win.stopScreenSharing();
    assert.equal(store.isScreenSharing(), false);
    assert.equal(store.isStopDisabled(), true);
    assert.equal(store.isScreenDisabled(), false);

    // 6) app-auto-goodbye recognizes SessionControlStore readiness and screen sharing without #sidebar DOM.
    S.gameRouteActive = false;
    S.isSwitchingMode = false;
    S.videoSenderInterval = null;
    const autoGoodbyeSrc = flatDomainScript('static/app/app-auto-goodbye.js');
    emptyDoc.readyState = 'complete';
    emptyDoc.visibilityState = 'visible';
    emptyDoc.hasFocus = () => true;
    win.waitForStorageLocationStartupBarrier = () => Promise.resolve();
    win._agentTaskMap = new Map();
    win._openedWindows = {};
    vm.runInContext(autoGoodbyeSrc, ctx, { filename: 'static/app/app-auto-goodbye.js' });
    await new Promise((resolve) => setImmediate(resolve));
    await new Promise((resolve) => setImmediate(resolve));
    assert.equal(win.nekoAutoGoodbye.getState().started, true);
    assert.equal(win.nekoAutoGoodbye.hasActiveSystemExecutionState(), false);
    store.setScreenState({ active: true }, 'auto-goodbye-screen-check');
    assert.equal(win.nekoAutoGoodbye.hasActiveSystemExecutionState(), true);
    store.setScreenState({ active: false }, 'auto-goodbye-screen-off');
    assert.equal(win.nekoAutoGoodbye.hasActiveSystemExecutionState(), false);

    // 7) app-terminal-control demotion resets SessionControlStore controls without #sidebar DOM.
    store.patch({
        mic: { active: true, recording: true, disabled: true },
        mute: { disabled: false },
        screen: { active: true, disabled: false },
        stop: { disabled: false },
        reset: { disabled: false },
        returnSession: { disabled: false }
    }, 'before-terminal-demote');
    const terminalControlSrc = fs.readFileSync(
        path.join(REPO_ROOT, 'static', 'app', 'app-terminal-control.js'),
        'utf8'
    );
    win.nekoReadonlyLock = { lock() {}, unlock() {}, isLocked: () => false };
    win.history = { replaceState() {} };
    vm.runInContext(terminalControlSrc, ctx, { filename: 'static/app/app-terminal-control.js' });
    win.nekoTerminalControl.receive({ event: 'role', role: 'readonly' });
    assert.equal(store.isMicActive(), false);
    assert.equal(store.isMicRecording(), false);
    assert.equal(store.isMicDisabled(), false);
    assert.equal(store.isScreenSharing(), false);
    assert.equal(store.isScreenDisabled(), true);
    assert.equal(store.isMuteDisabled(), true);
    assert.equal(store.isStopDisabled(), true);
    assert.equal(store.isResetDisabled(), true);
    assert.equal(store.isReturnSessionDisabled(), true);
});

test('templates load session-control-store.js before app-state/app-buttons and 4 core callers have zero synthetic button .click()', () => {
    for (const rel of ['templates/index.html', 'templates/chat.html']) {
        const html = fs.readFileSync(path.join(REPO_ROOT, rel), 'utf8');
        const storeIdx = html.indexOf('/static/app/session-control-store.js?v={{ static_asset_version }}');
        const stateIdx = html.indexOf('/static/app/app-state.js');
        const buttonsIdx = html.indexOf('/static/app/app-buttons.js');
        assert.ok(storeIdx !== -1, `${rel} must load session-control-store.js`);
        assert.ok(storeIdx < stateIdx, `${rel} must load session-control-store.js before app-state.js`);
        assert.ok(storeIdx < buttonsIdx, `${rel} must load session-control-store.js before app-buttons.js`);
    }

    const { readMigratedPartSource } = require(path.join(REPO_ROOT, 'static', 'app-part-test-utils.cjs'));
    const noSyntheticClickFiles = [
        'static/app/app-game-voice-control.js',
        'static/app/app-ui/surface-floating-controls.js',
        'static/app/app-interpage/bootstrap-resources-and-model-reload.js'
    ];
    for (const rel of noSyntheticClickFiles) {
        const src = (rel.startsWith('static/app/app-interpage/') || rel.startsWith('static/app/app-ui/'))
            ? readMigratedPartSource(rel, { repoRoot: REPO_ROOT })
            : fs.readFileSync(path.join(REPO_ROOT, rel), 'utf8');
        assert.equal(/micButton\.click\(/.test(src), false, `${rel} must not synthesize micButton.click()`);
        assert.equal(/resetSessionButton\.click\(/.test(src), false, `${rel} must not synthesize resetSessionButton.click()`);
    }
});

test('forceEnable and prePatch do not mutate disabled, state, seq, or DOM when handler is missing or guard rejects', () => {
    const { buttons, doc } = makeFakeSidebarDoc();
    const store = createSessionControlStore({ document: doc });
    const notifications = [];
    store.subscribe((next) => notifications.push(next.seq));

    store.setResetState({ disabled: true }, 'lock-reset');
    assert.equal(store.isResetDisabled(), true);
    assert.equal(buttons.get('resetSessionButton').disabled, true);
    const seqBeforeUnregistered = store.getState().seq;
    const notifBeforeUnregistered = notifications.length;

    // 1) Unregistered handler + forceEnable must fail cleanly with zero mutation.
    assert.equal(store.resetSession({ forceEnable: true, reason: 'no-handler' }), false);
    assert.equal(store.isResetDisabled(), true);
    assert.equal(buttons.get('resetSessionButton').disabled, true);
    assert.equal(store.getState().seq, seqBeforeUnregistered);
    assert.equal(notifications.length, notifBeforeUnregistered);

    // 2) Registered handler + rejecting guard + forceEnable/prePatch must fail cleanly with zero mutation.
    let resetCalls = 0;
    store.registerAction(ACTIONS.RESET_SESSION, () => { resetCalls += 1; });
    let guardCalls = 0;
    const removeRejectGuard = store.addActionGuard(() => {
        guardCalls += 1;
        return false;
    });

    assert.equal(
        store.resetSession({
            forceEnable: true,
            prePatch: { mic: { active: false, disabled: false } },
            reason: 'blocked-by-guard'
        }),
        false
    );
    assert.equal(guardCalls, 1);
    assert.equal(resetCalls, 0);
    assert.equal(store.isResetDisabled(), true);
    assert.equal(buttons.get('resetSessionButton').disabled, true);
    assert.equal(store.getState().seq, seqBeforeUnregistered);
    assert.equal(notifications.length, notifBeforeUnregistered);

    // 3) Throwing guard fails closed with zero mutation.
    removeRejectGuard();
    const origError = console.error;
    console.error = () => {};
    let removeThrowGuard;
    try {
        removeThrowGuard = store.addActionGuard(() => {
            throw new Error('guard crash');
        });
        assert.equal(store.resetSession({ forceEnable: true, reason: 'throwing-guard' }), false);
        assert.equal(resetCalls, 0);
        assert.equal(store.isResetDisabled(), true);
        assert.equal(store.getState().seq, seqBeforeUnregistered);
    } finally {
        console.error = origError;
        if (removeThrowGuard) removeThrowGuard();
    }

    // 4) Once guards allow, forceEnable atomically enables and invokes handler.
    assert.equal(store.resetSession({ forceEnable: true, reason: 'allowed-now' }), true);
    assert.equal(resetCalls, 1);
    assert.equal(store.isResetDisabled(), false);
    assert.equal(buttons.get('resetSessionButton').disabled, false);
    assert.equal(store.getState().seq, seqBeforeUnregistered + 1);
});

test('synchronous re-entrant patch delivers snapshots in strict monotonic FIFO seq order', () => {
    const store = createSessionControlStore({ document: null });
    const seenByA = [];
    const seenByB = [];
    const seenByScreen = [];

    store.subscribe((next, prev) => {
        seenByA.push({ seq: next.seq, prevSeq: prev.seq, mic: next.mic.active, screen: next.screen.active });
        // Mutating received snapshot must not leak to downstream subscriber B.
        next.mic.active = false;
        if (next.seq === 1) {
            store.patch({ screen: { active: true } }, 'reentrant-from-A');
        }
    });

    store.subscribe((next, prev) => {
        seenByB.push({ seq: next.seq, prevSeq: prev.seq, mic: next.mic.active, screen: next.screen.active });
    });

    store.subscribeScreenSharing((sharing, snap) => {
        seenByScreen.push({ sharing, seq: snap.seq });
        if (snap.seq === 2) {
            store.setScreenState({ active: false }, 'reentrant-from-screen-sub');
        }
    });

    assert.equal(store.patch({ mic: { active: true } }, 'outer'), true);

    assert.deepEqual(seenByA.map((e) => e.seq), [1, 2, 3]);
    assert.deepEqual(seenByB.map((e) => e.seq), [1, 2, 3]);
    assert.deepEqual(seenByB.map((e) => e.prevSeq), [0, 1, 2]);
    // B still sees unmodified mic=true on seq=1 despite A mutating its snapshot arg.
    assert.equal(seenByB[0].mic, true);
    assert.equal(seenByB[0].screen, false);
    assert.equal(seenByB[1].screen, true);
    assert.equal(seenByB[2].screen, false);
    assert.deepEqual(seenByScreen, [
        { sharing: true, seq: 2 },
        { sharing: false, seq: 3 }
    ]);

    // A getter on `meta` that re-entrantly patches must still emit monotonic seq order.
    const metaStore = createSessionControlStore({ document: null });
    const metaSeqs = [];
    metaStore.subscribe((next) => metaSeqs.push({ seq: next.seq, reason: next.seq }));
    const getterMeta = {};
    Object.defineProperty(getterMeta, 'reason', {
        enumerable: true,
        get() {
            metaStore.patch({ screen: { active: true } }, 'inner-from-meta-getter');
            return 'outer-with-getter';
        }
    });
    assert.equal(metaStore.patch({ mic: { active: true } }, getterMeta), true);
    assert.deepEqual(metaSeqs.map((e) => e.seq), [1, 2]);
});

test('multi-terminal readonly and handoverPending gate all SessionControlStore programmatic actions', () => {
    const sent = [];
    const toasts = [];
    const storage = new Map();
    const timeouts = new Set();
    const S = {
        voiceChatActive: false,
        isRecording: false,
        voiceStartPending: false,
        socket: { readyState: 1, send: (raw) => sent.push(JSON.parse(raw)) }
    };
    const win = {
        appState: S,
        location: { pathname: '/', href: 'http://127.0.0.1/' },
        sessionStorage: {
            getItem: (k) => (storage.has(k) ? storage.get(k) : null),
            setItem: (k, v) => storage.set(k, String(v))
        },
        showStatusToast: (msg) => toasts.push(msg),
        addEventListener() {},
        removeEventListener() {},
        dispatchEvent() {},
        nekoReadonlyLock: {
            _locked: false,
            lock() { this._locked = true; },
            unlock() { this._locked = false; },
            isLocked() { return this._locked; }
        }
    };
    const doc = {
        body: null,
        head: { appendChild() {} },
        documentElement: {},
        getElementById: () => null,
        querySelectorAll: () => [],
        createElement: () => ({ setAttribute() {}, appendChild() {}, addEventListener() {}, querySelector: () => null })
    };
    const ctx = {
        window: win,
        document: doc,
        WebSocket: { OPEN: 1 },
        URL,
        Promise,
        console: { log() {}, warn() {}, error() {}, info() {} },
        setTimeout: (fn, ms, ...args) => {
            const id = setTimeout(() => { timeouts.delete(id); fn(...args); }, ms);
            timeouts.add(id);
            return id;
        },
        clearTimeout: (id) => { timeouts.delete(id); clearTimeout(id); },
        setInterval: () => 0,
        clearInterval() {}
    };
    ctx.globalThis = ctx;
    vm.createContext(ctx);

    const terminalControlSrc = fs.readFileSync(path.join(REPO_ROOT, 'static', 'app', 'app-terminal-control.js'), 'utf8');
    const storeSrc = fs.readFileSync(STORE_PATH, 'utf8');
    // Match exact <head> load order: app-terminal-control.js -> session-control-store.js
    vm.runInContext(terminalControlSrc, ctx, { filename: 'static/app/app-terminal-control.js' });
    vm.runInContext(storeSrc, ctx, { filename: 'static/app/session-control-store.js' });

    const store = win.nekoSessionControl;
    const tc = win.nekoTerminalControl;
    const called = [];
    for (const action of Object.values(ACTIONS)) {
        store.registerAction(action, () => called.push(action));
    }

    try {
        // 1) Readonly terminal refuses EVERY action without mutating disabled/seq or stealing focus.
        tc.receive({ event: 'role', role: 'readonly' });
        toasts.length = 0;
        sent.length = 0;
        const seqReadonly = store.getState().seq;

        assert.equal(store.startVoice({ reason: 'game_voice_control' }), false);
        assert.equal(store.startVoice({ forceEnable: true, prePatch: { mic: { active: false } } }), false);
        assert.equal(store.resetSession({ forceEnable: true, reason: 'goodbye' }), false);
        assert.equal(store.returnSession({ forceEnable: true, reason: 'return' }), false);
        assert.equal(store.stopVoice({ forceEnable: true }), false);
        assert.equal(store.startScreenShare({ forceEnable: true }), false);
        assert.equal(store.stopScreenShare({ forceEnable: true }), false);
        assert.deepEqual(called, []);
        assert.equal(store.getState().seq, seqReadonly);
        assert.equal(store.isResetDisabled(), true);
        assert.deepEqual(sent, [], 'programmatic readonly rejection must not send requestControl(false)');
        // Verify app-terminal-control.js gate independently (without nekoReadonlyLock defense-in-depth).
        assert.equal(tc.canExecuteSessionAction('startVoice'), false);
        assert.equal(tc.canExecuteSessionAction('resetSession'), false);

        // User-initiated voice toggle (e.g. Electron hotkey toggleVoiceSession -> live2d-mic-toggle)
        // opts into requestControlOnReadonly: true — still refuses voice start, but requests control,
        // including when mic.disabled === true (e.g. entering readonly while in goodbye mode).
        store.setMicState({ disabled: true }, 'goodbye-readonly-mic-disabled');
        const seqBeforeHotkeyReq = store.getState().seq;
        assert.equal(
            store.startVoice({ reason: 'floating-mic-toggle', requestControlOnReadonly: true }),
            false
        );
        assert.deepEqual(called, []);
        assert.equal(store.isMicDisabled(), true);
        assert.equal(store.getState().seq, seqBeforeHotkeyReq);
        assert.deepEqual(
            sent.map((m) => m.op),
            ['request'],
            'user-initiated readonly voice toggle must request control even when mic is disabled'
        );

        // 2) Promotion back to controller restores actions; handoverPending blocks new turns with toast.
        tc.receive({ event: 'role', role: 'controller' });
        store.patch({
            mic: { disabled: false, active: false, recording: false },
            mute: { disabled: false },
            stop: { disabled: false },
            reset: { disabled: true },
            returnSession: { disabled: false }
        }, 'controller-ready');
        toasts.length = 0;

        tc.receive({ event: 'handover_pending' });
        const seqHandover = store.getState().seq;

        // New voice turn (!voiceActive) and returnSession are blocked with handoverBlocked toast.
        assert.equal(store.startVoice({ reason: 'memory-edited-reconnect' }), false);
        assert.equal(
            store.startVoice({
                reason: 'floating-mic-stale-recovery',
                forceEnable: true,
                prePatch: { mic: { active: false, disabled: false } }
            }),
            false
        );
        assert.equal(store.returnSession({ reason: 'return' }), false);
        assert.deepEqual(called, []);
        assert.equal(store.getState().seq, seqHandover);
        assert.equal(toasts.filter((m) => m === '即将交给其他终端').length, 3);

        // Ending / stopping controls remain allowed during handoverPending.
        assert.equal(store.stopVoice(), true);
        assert.equal(store.stopScreenShare(), true);
        assert.equal(store.resetSession({ forceEnable: true, reason: 'goodbye' }), true);
        assert.deepEqual(called, ['stopVoice', 'stopScreenShare', 'resetSession']);

        // When voice is already active, startVoice is not treated as starting a new turn.
        called.length = 0;
        S.voiceChatActive = true;
        assert.equal(store.startVoice({ reason: 'active-voice-check' }), true);
        assert.deepEqual(called, ['startVoice']);
        S.voiceChatActive = false;

        // 3) handover_cleared re-allows startVoice and returnSession.
        called.length = 0;
        tc.receive({ event: 'handover_cleared' });
        assert.equal(store.startVoice({ reason: 'after-clear' }), true);
        assert.equal(store.returnSession({ reason: 'after-clear' }), true);
        assert.deepEqual(called, ['startVoice', 'returnSession']);

        // 4) Fallback: nekoReadonlyLock alone (even without nekoTerminalControl) still blocks actions.
        const lockedWin = { nekoReadonlyLock: { isLocked: () => true } };
        const fallbackStore = createSessionControlStore({ document: null, window: lockedWin });
        let fallbackCalls = 0;
        fallbackStore.registerAction(ACTIONS.START_VOICE, () => { fallbackCalls += 1; });
        assert.equal(fallbackStore.startVoice({ forceEnable: true }), false);
        assert.equal(fallbackCalls, 0);
    } finally {
        timeouts.forEach((id) => clearTimeout(id));
    }
});

test('surface-floating-controls live2d-mic-toggle does not stall 5s or dirty state when startVoice is rejected', async () => {
    const { readMigratedPartSource } = require(path.join(REPO_ROOT, 'static', 'app-part-test-utils.cjs'));
    const src = readMigratedPartSource('static/app/app-ui/surface-floating-controls.js', {
        repoRoot: REPO_ROOT,
        transpile: true,
    });
    const startIdx = src.indexOf('let catReturnInProgress = false;');
    assert.ok(startIdx !== -1, 'live2d-mic-toggle start found');
    const endMatch = /window\.addEventListener\(\s*['"]live2d-screen-toggle['"]\s*,/.exec(src.slice(startIdx));
    assert.ok(endMatch, 'live2d-mic-toggle slice found');
    const endIdx = startIdx + endMatch.index;
    const slice = src.slice(startIdx, endIdx);

    const listeners = new Map();
    const waitCalls = [];
    const syncedMicStates = [];
    const guardOptionsSeen = [];
    let allowAction = false;
    let voiceHandlerCalls = 0;

    const win = {
        isMicStarting: false,
        nekoTerminalControl: {
            canExecuteSessionAction: (_action, opts) => {
                guardOptionsSeen.push(opts || {});
                return allowAction;
            }
        },
        syncFloatingMicButtonState: (active) => syncedMicStates.push(active),
        addEventListener(type, fn) {
            if (!listeners.has(type)) listeners.set(type, []);
            listeners.get(type).push(fn);
        },
        removeEventListener() {}
    };
    const store = createSessionControlStore({ document: null, window: win });
    win.nekoSessionControl = store;
    store.registerAction(ACTIONS.START_VOICE, () => {
        voiceHandlerCalls += 1;
        store.setMicState({ active: true, disabled: true }, 'handler-started');
    });

    const rt = { S: { isRecording: false, voiceStartPending: false } };
    const ctx = {
        window: win,
        rt,
        voiceAutoScreenEnabled: () => false,
        startScreenSharingFromVoiceButton: async () => {},
        stopScreenSharingFromVoiceButton: async () => {},
        waitForVoiceRecordingReady: async (ms) => { waitCalls.push(ms); },
        setTimeout,
        clearTimeout,
        Promise,
        console: { log() {}, warn() {}, error() {} }
    };
    vm.createContext(ctx);
    vm.runInContext(`(function () {\n${slice}\n})();`, ctx, { filename: 'surface-floating-controls-mic-slice.js' });

    const micToggleListeners = listeners.get('live2d-mic-toggle') || [];
    assert.equal(micToggleListeners.length, 1);
    const fireMicToggle = (active) => micToggleListeners[0]({ detail: { active } });

    // 1) Normal branch rejected by guard: zero 5s wait, zero handler calls, immediate reconcile,
    // and passes requestControlOnReadonly: true so readonly hotkey can request control.
    allowAction = false;
    await fireMicToggle(true);
    assert.equal(voiceHandlerCalls, 0);
    assert.deepEqual(waitCalls, []);
    assert.deepEqual(syncedMicStates, [false]);
    assert.equal(guardOptionsSeen[0].requestControlOnReadonly, true);

    // 2) Stale-active branch rejected by guard: zero 5s wait AND mic state is NOT dirtied.
    store.setMicState({ active: true, recording: false, disabled: true }, 'stale-active');
    const seqBeforeStaleReject = store.getState().seq;
    await fireMicToggle(true);
    assert.equal(voiceHandlerCalls, 0);
    assert.deepEqual(waitCalls, []);
    assert.equal(store.isMicActive(), true);
    assert.equal(store.isMicDisabled(), true);
    assert.equal(store.getState().seq, seqBeforeStaleReject);

    // 3) Once guard allows, stale-active recovery atomically clears+triggers and awaits ready.
    allowAction = true;
    await fireMicToggle(true);
    assert.equal(voiceHandlerCalls, 1);
    assert.deepEqual(waitCalls, [5000]);
});

test('early <head> patches reconcile into late-mounted #sidebar DOM when appButtons.init calls syncToDom()', () => {
    // Phase 1: simulate <head> script execution before <body>/#sidebar exists.
    let mountedButtons = null;
    const lateDoc = {
        body: {
            classList: { add() {}, remove() {}, contains: () => false },
            appendChild() {}
        },
        documentElement: {},
        getElementById(id) {
            return mountedButtons ? (mountedButtons.get(id) || null) : null;
        },
        querySelector: () => null,
        querySelectorAll: () => [],
        addEventListener() {},
        createElement: () => ({
            style: {},
            dataset: {},
            children: [],
            classList: { add() {}, remove() {}, contains: () => false },
            addEventListener() {},
            appendChild() {}
        })
    };

    const store = createSessionControlStore({ document: lateDoc });
    store.patch({
        mic: { disabled: true, active: true, recording: true },
        mute: { disabled: false },
        screen: { disabled: false, active: true },
        stop: { disabled: false },
        reset: { disabled: true },
        returnSession: { disabled: true }
    }, 'early-pre-body-patch');

    // Phase 2: <body>/#sidebar mounts later with raw HTML template defaults.
    const { buttons } = makeFakeSidebarDoc();
    mountedButtons = buttons;
    assert.equal(buttons.get('micButton').disabled, false);
    assert.equal(buttons.get('screenButton').classList.contains('active'), false);
    assert.equal(buttons.get('resetSessionButton').disabled, false);

    // Phase 3: appButtons.init() registers actions and reconciles via syncToDom().
    const win = {
        appState: { dom: {} },
        appConst: {},
        appUtils: { isMobile: () => false },
        nekoSessionControl: store,
        location: { pathname: '/', origin: 'http://localhost:48911' },
        t: (k) => k,
        showStatusToast() {},
        addEventListener() {},
        removeEventListener() {},
        dispatchEvent() {},
        setTimeout: () => 0,
        clearTimeout() {},
        setInterval: () => 0,
        clearInterval() {}
    };
    win.document = lateDoc;
    const ctx = {
        window: win,
        document: lateDoc,
        console: { log() {}, warn() {}, error() {}, debug() {} },
        WebSocket: { OPEN: 1 },
        CustomEvent: class CustomEvent {
            constructor(type, init = {}) {
                this.type = type;
                this.detail = init.detail;
            }
        },
        Promise,
        setTimeout,
        clearTimeout,
        setInterval: () => 0,
        clearInterval() {},
        localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
        navigator: { userAgent: '' },
        Object, Array, Date, Math, Number, String, JSON, Error, Set, Map, encodeURIComponent
    };
    ctx.globalThis = ctx;
    vm.createContext(ctx);

    const buttonsSrc = fs.readFileSync(path.join(REPO_ROOT, 'static', 'app', 'app-buttons.js'), 'utf8');
    vm.runInContext(buttonsSrc, ctx, { filename: 'static/app/app-buttons.js' });
    win.appButtons.init();

    assert.equal(buttons.get('micButton').disabled, true);
    assert.deepEqual(buttons.get('micButton').classList.toArray(), ['active', 'recording']);
    assert.equal(buttons.get('muteButton').disabled, false);
    assert.equal(buttons.get('screenButton').disabled, false);
    assert.deepEqual(buttons.get('screenButton').classList.toArray(), ['active']);
    assert.equal(buttons.get('stopButton').disabled, false);
    assert.equal(buttons.get('resetSessionButton').disabled, true);
    assert.equal(buttons.get('returnSessionButton').disabled, true);

    // Phase 4: appButtons.init() registers stopScreenShare directly on SessionControlStore
    // (default forceRelease=false, explicit forceRelease=true) without wiring legacy #stopButton DOM listeners.
    const stopArgs = [];
    win.stopScreenSharing = (forceRelease) => stopArgs.push(forceRelease);
    store.setStopState({ disabled: false }, 'enable-stop-for-check');
    assert.equal(store.stopScreenShare(), true);
    assert.equal(store.stopScreenShare({ forceRelease: true }), true);
    const stopClickListeners = buttons.get('stopButton').listeners.get('click') || [];
    assert.equal(stopClickListeners.length, 0);
    assert.deepEqual(stopArgs, [false, true]);
});

test('app-audio-capture startMicCapture zero-audio-track branch clears store state without ReferenceError', async () => {
    const audioCaptureSrc = fs.readFileSync(
        path.join(REPO_ROOT, 'static', 'app', 'app-audio-capture.js'),
        'utf8'
    );
    // Guard against any dangling removed local DOM button variables in app-audio-capture.js.
    for (const staleVar of ['_mic', '_mute', '_screen', '_stop', '_reset']) {
        assert.equal(
            new RegExp(`\\b${staleVar}\\b`).test(audioCaptureSrc),
            false,
            `app-audio-capture.js must not reference removed variable ${staleVar}`
        );
    }

    const store = createSessionControlStore({ document: null });
    store.setMicState({ active: true, recording: false, disabled: true }, 'pre-start-capture');
    const patchReasons = [];
    store.subscribe((_next, _prev, _changed, meta) => patchReasons.push(meta.reason));

    let stoppedCount = 0;
    let audioTrackQueryCount = 0;
    const dummyTrack = { readyState: 'live', stop() { stoppedCount += 1; } };
    const emptyAudioStream = {
        getAudioTracks: () => {
            audioTrackQueryCount += 1;
            // First check inside openMicrophoneStreamWithFallback sees a live track;
            // track disappears before startMicCapture inspects audioTracks.length === 0.
            return audioTrackQueryCount === 1 ? [dummyTrack] : [];
        },
        getTracks: () => [dummyTrack]
    };

    const S = {
        audioPlayerContext: { state: 'running', resume: async () => {} },
        isRecording: false,
        voiceInputRouteBlocked: false,
        selectedMicrophoneId: ''
    };
    const toasts = [];
    const win = {
        appState: S,
        appUtils: { isMobile: () => false },
        nekoSessionControl: store,
        t: (k) => k,
        showStatusToast: (msg) => toasts.push(msg),
        syncVoiceChatComposerHidden() {},
        syncFloatingMicButtonState() {},
        ensureAudioPlayerContext: async () => S.audioPlayerContext,
        addEventListener() {},
        removeEventListener() {},
        dispatchEvent() {}
    };
    const emptyDoc = {
        documentElement: { setAttribute() {}, removeAttribute() {} },
        getElementById: () => null,
        querySelector: () => null,
        querySelectorAll: () => [],
        addEventListener() {},
        createElement: () => ({ style: {}, classList: { add() {}, remove() {}, contains: () => false } })
    };
    win.document = emptyDoc;
    const ctx = {
        window: win,
        document: emptyDoc,
        navigator: {
            mediaDevices: {
                getUserMedia: async () => emptyAudioStream
            }
        },
        console: { log() {}, warn() {}, error() {}, debug() {} },
        CustomEvent: class CustomEvent {
            constructor(type, init = {}) {
                this.type = type;
                this.detail = init.detail;
            }
        },
        Promise,
        setTimeout,
        clearTimeout,
        setInterval: () => 0,
        clearInterval() {},
        Map, Set, Array, Object, Error, Date, Math, Number, String, JSON
    };
    ctx.globalThis = ctx;
    vm.createContext(ctx);
    vm.runInContext(audioCaptureSrc, ctx, { filename: 'static/app/app-audio-capture.js' });

    await assert.rejects(
        () => win.startMicCapture(),
        (err) => {
            assert.ok(!(err instanceof ReferenceError), `Unexpected ReferenceError: ${err && err.message}`);
            assert.equal(err && err.message, '没有可用的音频轨道');
            return true;
        }
    );
    assert.ok(stoppedCount >= 1, 'ownStream tracks must be stopped before throwing');
    assert.ok(patchReasons.includes('mic-no-audio-track'), 'zero-audio-track branch must patch store');
    assert.equal(store.isMicRecording(), false);
    assert.equal(store.isMicActive(), false);
});
