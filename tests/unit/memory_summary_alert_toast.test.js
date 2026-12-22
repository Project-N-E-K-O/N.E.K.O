'use strict';

const { readWebSocketSource } = require('../support/websocket-source.cjs');
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const ROOT = path.resolve(__dirname, '../..');
const { readMigratedPartSource } = require(path.join(ROOT, 'static', 'app-part-test-utils.cjs'));
const EN_LOCALE_PATH = path.join(ROOT, 'static', 'locales', 'en.json');

const WS_SOURCE = readWebSocketSource();
const TOAST_SOURCE = readMigratedPartSource(
    'static/app/app-ui/bootstrap-goodbye-and-toasts.js',
    { repoRoot: ROOT, transpile: true },
);
const EN_LOCALE = JSON.parse(fs.readFileSync(EN_LOCALE_PATH, 'utf8'));

function lookupLocaleKey(obj, key) {
    return String(key).split('.').reduce(
        (acc, part) => (acc && Object.prototype.hasOwnProperty.call(acc, part) ? acc[part] : undefined),
        obj,
    );
}

function extractStatusDispatchSlices() {
    const asrStart = WS_SOURCE.indexOf("if (statusCode === 'ASR_AUDIO_PREPROCESSING_FAILED')");
    const asrEnd = WS_SOURCE.indexOf("if (statusCode && statusCode.indexOf('ASR_INDEPENDENT_') === 0)", asrStart);
    assert.ok(asrStart > 0 && asrEnd > asrStart, 'ASR_AUDIO_PREPROCESSING_FAILED slice found in app-websocket.js');

    const startMarker = 'var criticalErrorCodes = [';
    const endMarker = "if (statusCode === 'CHARACTER_DISCONNECTED')";
    const start = WS_SOURCE.indexOf(startMarker);
    const end = WS_SOURCE.indexOf(endMarker, start);
    assert.ok(start > 0 && end > start, 'status toast dispatch slice found in app-websocket.js');
    return `${WS_SOURCE.slice(asrStart, asrEnd)}\n${WS_SOURCE.slice(start, end)}`;
}

function makeFakeElement(id) {
    const classes = new Set();
    const attrs = new Map();
    const listeners = new Map();
    return {
        id,
        textContent: '',
        title: '',
        tabIndex: -1,
        disabled: false,
        style: {},
        childNodes: [],
        childrenBySelector: new Map(),
        classList: {
            add(name) { classes.add(name); },
            remove(name) { classes.delete(name); },
            contains(name) { return classes.has(name); },
        },
        setAttribute(k, v) { attrs.set(k, String(v)); },
        removeAttribute(k) { attrs.delete(k); },
        getAttribute(k) { return attrs.get(k); },
        addEventListener(type, fn) { listeners.set(type, fn); },
        removeEventListener(type) { listeners.delete(type); },
        querySelector(sel) { return this.childrenBySelector.get(sel) || null; },
        appendChild(child) {
            this.childNodes.push(child);
            if (child && child.id) this.childrenBySelector.set(`#${child.id}`, child);
            return child;
        },
        matches() { return false; },
        contains() { return false; },
        blur() {},
    };
}

function loadRealShowStatusToast() {
    const startMarker = 'rt.showStatusToast = function showStatusToast(message, duration, options = {}) {';
    const endMarker = 'rt.mod.showStatusToast = rt.showStatusToast;';
    const start = TOAST_SOURCE.indexOf(startMarker);
    const end = TOAST_SOURCE.indexOf(endMarker, start);
    assert.ok(start > 0 && end > start, 'showStatusToast found in bootstrap-goodbye-and-toasts.js');

    const statusToast = makeFakeElement('status-toast');
    const textEl = makeFakeElement('status-toast-text');
    const closeBtn = makeFakeElement('status-toast-close');
    statusToast.appendChild(textEl);
    statusToast.appendChild(closeBtn);

    const timers = [];
    const rt = {
        S: { dom: { statusToast }, _statusToastPriority: 0 },
        mod: { api: null },
    };
    const ctx = vm.createContext({
        rt,
        setNoticeMark() {},
        window: { t: (k) => k },
        document: {
            activeElement: null,
            getElementById: (id) => (id === 'status-toast' ? statusToast : null),
            createElement: () => makeFakeElement('created'),
        },
        console: { log() {}, warn() {}, error() {} },
        Date,
        setTimeout: (fn, ms) => {
            const handle = { fn, ms, cleared: false };
            timers.push(handle);
            return handle;
        },
        clearTimeout: (handle) => {
            if (handle) handle.cleared = true;
        },
    });
    vm.runInContext(TOAST_SOURCE.slice(start, end), ctx, { filename: 'bootstrap-goodbye-and-toasts.js' });
    return {
        showStatusToast: rt.showStatusToast,
        state: rt.S,
        textEl,
        timers,
    };
}

function makeStatusDispatcher(overrides = {}) {
    const slice = extractStatusDispatchSlices();
    const toastCalls = [];
    let hideVoicePreparingCalls = 0;
    let tearDownBlockedVoiceRouteCalls = 0;

    const win = {
        t: (key) => lookupLocaleKey(EN_LOCALE, key) || key,
        translateStatusMessage(raw) {
            const parsed = JSON.parse(raw);
            return (EN_LOCALE.errors && EN_LOCALE.errors[parsed.code]) || `translated:${parsed.code}`;
        },
        showStatusToast(message, duration, options) {
            toastCalls.push({ message, duration, options });
            if (overrides.onShowStatusToast) {
                overrides.onShowStatusToast(message, duration, options);
            }
        },
        hideVoicePreparingToast() {
            hideVoicePreparingCalls += 1;
        },
    };
    const S = {};
    const ctx = vm.createContext({
        window: win,
        S,
        console: { log() {}, warn() {}, error() {} },
        Date,
        tearDownBlockedVoiceRoute() {
            tearDownBlockedVoiceRouteCalls += 1;
        },
        clearPendingRollbackForRequest() {},
        clearPendingPartialPolicyStatus() {},
        appendAssistantStatusMessage() {},
        schedulePartialPolicyStatusMessage() {},
    });
    const dispatch = vm.runInContext(
        `(function dispatchStatus(response) {
            var parsed = JSON.parse(response.message);
            var statusCode = parsed.code;
            var statusDetails = parsed.details || null;
            ${slice}
        })`,
        ctx,
        { filename: 'app-websocket.js#status' },
    );

    return {
        dispatch(code, details = {}) {
            return dispatch({
                type: 'status',
                message: JSON.stringify({ code, details }),
            });
        },
        toastCalls,
        get hideVoicePreparingCalls() {
            return hideVoicePreparingCalls;
        },
        get tearDownBlockedVoiceRouteCalls() {
            return tearDownBlockedVoiceRouteCalls;
        },
    };
}

test('summary alert status messages show 8000ms non-blocking toasts and leave voice preparing toast intact', () => {
    const codes = [
        'MEMORY_SUMMARY_CONFIG_ERROR',
        'MEMORY_SUMMARY_FAILED_REPEATEDLY',
        'MEMORY_SUMMARY_HARD_CAP_TRIMMED',
    ];
    const harness = makeStatusDispatcher();

    for (const code of codes) {
        harness.dispatch(code, { reason: 'auth_or_quota' });
    }

    assert.equal(harness.toastCalls.length, codes.length);
    for (let i = 0; i < codes.length; i += 1) {
        const call = harness.toastCalls[i];
        assert.equal(call.message, EN_LOCALE.errors[codes[i]]);
        assert.equal(call.duration, 8000, `${codes[i]} should display for 8000ms`);
        assert.equal(call.options.important, false, `${codes[i]} must not claim priority 100`);
        assert.equal(call.options.priority, undefined);
    }
    assert.equal(
        harness.hideVoicePreparingCalls,
        0,
        'summary alerts must not hide the voice preparing indicator',
    );
});

test('active summary alert does not block foreground ASR_AUDIO_PREPROCESSING_FAILED toast', () => {
    const realToast = loadRealShowStatusToast();
    const harness = makeStatusDispatcher({
        onShowStatusToast(message, duration, options) {
            realToast.showStatusToast(message, duration, options);
        },
    });

    harness.dispatch('MEMORY_SUMMARY_CONFIG_ERROR', { reason: 'auth_or_quota' });
    assert.equal(realToast.textEl.textContent, EN_LOCALE.errors.MEMORY_SUMMARY_CONFIG_ERROR);
    assert.equal(realToast.state._statusToastPriority, 0);

    // Real ASR_AUDIO_PREPROCESSING_FAILED branch (tears down blocked voice route and shows
    // priority-0 5000ms toast) must replace the active summary alert rather than being dropped.
    harness.dispatch('ASR_AUDIO_PREPROCESSING_FAILED', {});
    assert.equal(harness.tearDownBlockedVoiceRouteCalls, 1);
    assert.equal(realToast.textEl.textContent, EN_LOCALE.microphone.audioPreprocessingFailed);
    assert.equal(harness.toastCalls[1].duration, 5000);
    assert.equal(harness.hideVoicePreparingCalls, 0);

    // Sanity check: real critical errors still hide the voice preparing toast and take priority 100.
    harness.dispatch('API_KEY_REJECTED', {});
    assert.equal(harness.hideVoicePreparingCalls, 1);
    assert.equal(realToast.state._statusToastPriority, 100);
});
