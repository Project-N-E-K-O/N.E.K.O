'use strict';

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

    // Re-registering replaces the handler; calling the stale unregister must not clear the newer handler.
    let secondCalls = 0;
    store.registerAction(ACTIONS.START_VOICE, () => {
        secondCalls += 1;
    });
    unregisterFirst();
    assert.equal(store.hasAction(ACTIONS.START_VOICE), true);
    store.setMicState({ disabled: false, active: false }, 're-enable');
    assert.equal(store.startVoice(), true);
    assert.equal(secondCalls, 1);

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
    const interpageSrc = fs.readFileSync(
        path.join(REPO_ROOT, 'static', 'app', 'app-interpage', 'bootstrap-resources-and-model-reload.js'),
        'utf8'
    );
    vm.runInContext(interpageSrc, ctx, { filename: 'bootstrap-resources-and-model-reload.js' });
    await win.__appInterpageParts.handleMemoryEdited('Lan', { silent: true });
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
    const autoGoodbyeSrc = fs.readFileSync(path.join(REPO_ROOT, 'static', 'app', 'app-auto-goodbye.js'), 'utf8');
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

    const noSyntheticClickFiles = [
        'static/app/app-game-voice-control.js',
        'static/app/app-ui/surface-floating-controls.js',
        'static/app/app-interpage/bootstrap-resources-and-model-reload.js'
    ];
    for (const rel of noSyntheticClickFiles) {
        const src = fs.readFileSync(path.join(REPO_ROOT, rel), 'utf8');
        assert.equal(/micButton\.click\(/.test(src), false, `${rel} must not synthesize micButton.click()`);
        assert.equal(/resetSessionButton\.click\(/.test(src), false, `${rel} must not synthesize resetSessionButton.click()`);
    }
});
