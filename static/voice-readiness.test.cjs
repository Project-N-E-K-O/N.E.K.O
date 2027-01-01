'use strict';
const { flatDomainScript } = require('../tests/helpers/flat-domain-source.cjs');
const test = require('node:test');
const assert = require('node:assert/strict');
const { sessionControlModule } = require('../tests/frontend/foundation-source.cjs');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const crypto = require('node:crypto').webcrypto;
const input = require('./js/microphone-input.js');
const { createSessionControlStore } = sessionControlModule();
const readinessSource = fs.readFileSync(path.join(__dirname, 'js/voice-identity-readiness.js'), 'utf8');
const ownerSource = flatDomainScript('static/app/app-voice-readiness.js');
function deferred() { let resolve; const promise = new Promise(r => { resolve = r; }); return { promise, resolve }; }
function trackStream(readyState = 'live') {
    const track = { readyState, label: 'Actual device', enabled: true, stop() { this.readyState = 'ended'; }, getSettings() { return { deviceId: 'actual-device' }; } };
    return { track, getTracks: () => [track], getAudioTracks: () => [track] };
}
function element() {
    const handlers = new Map();
    const classes = new Set();
    const attributes = new Map();
    const classList = { toggle(name, force) { const on = force === undefined ? !classes.has(name) : !!force; if (on) classes.add(name); else classes.delete(name); return on; }, contains: name => classes.has(name) };
    return { value: '', textContent: '', checked: false, children: [], style: {}, disabled: false, hidden: false, classList, focus() { this.focused = true; }, setAttribute(name, value) { attributes.set(name, String(value)); }, getAttribute(name) { return attributes.has(name) ? attributes.get(name) : null; }, removeAttribute(name) { attributes.delete(name); }, addEventListener(name, fn) { handlers.set(name, fn); }, appendChild(child) { this.children.push(child); }, append(...children) { this.children.push(...children); }, replaceChildren() { this.children = []; }, emit(name, event = { target: this }) { return handlers.get(name)?.(event); } };
}
function harness({ checkGate, captureGate, accepted = true, reason = 'no_speech_detected', diagnostics, resourceReady = true, desktopGate, requestRouter, translate = (_, fallback) => fallback, status = async () => {}, errorFormatter = error => error.message, clock = Date, enrolling = () => false, enrollmentAllowed, hasProfile, cancel = () => {} } = {}) {
    const elements = new Map();
    const events = new Map();
    const mediaEvents = new Map();
    const calls = [];
    const storage = new Map();
    let stream;
    let stopped = 0;
    let controller;
    const root = { crypto, location: { origin: 'http://localhost:48911' }, opener: null, nekoMicrophoneInput: input, addEventListener(name, fn) { events.set(name, fn); }, removeEventListener(name, fn) { if(events.get(name)===fn)events.delete(name); }, setTimeout, clearTimeout };
    if (desktopGate) root.nekoVoiceEnrollment = { prepare: () => desktopGate.promise, release: async () => {} };
    const document = { documentElement: { lang: 'en' }, getElementById(id) { if (!elements.has(id)) elements.set(id, element()); return elements.get(id); }, createElement: element };
    const hooks = {
        translate, render() {}, error: errorFormatter,
        enrolling, stream: () => stream,
        ...(enrollmentAllowed ? { enrollmentAllowed } : {}),
        ...(hasProfile ? { hasProfile } : {}),
        async microphone() { stream = trackStream(); controller.receivedStream({ ...stream, label: stream.track.label, deviceId: 'actual-device', fallback: false }); },
        async capture() { if (captureGate) await captureGate.promise; return new ArrayBuffer(288000); },
        pause() {}, stop() { stopped++; if (stream) input.stop(stream); stream = null; }, cancel, status,
        async request(url, config) {
            calls.push({ url, config });
            if (requestRouter) return requestRouter(url, config);
            if (url === '/resources') return { can_enroll: resourceReady, resources: { campp: { state: resourceReady ? 'ready' : 'missing', required: true }, wake_runtime: { state: 'ready', required: false } }, wake_enabled: false };
            if (url === '/audio/check/isolation') return { token: 'opaque-ticket', ttl_seconds: 60 };
            if (url === '/audio/check') { if (checkGate) await checkGate.promise; return { accepted, reason: accepted ? null : reason, diagnostics, audio_contract: { revision: 1, noise_reduction_enabled: false } }; }
            return {};
        }
    };
    vm.runInNewContext(readinessSource, { window: root, document, navigator: { mediaDevices: { enumerateDevices: async () => [], addEventListener(name,fn) { mediaEvents.set(name,fn); } } }, localStorage: { getItem: key => storage.get(key), setItem: (key, value) => storage.set(key, value) }, crypto, AbortController, Uint8Array, Date: clock, Math, Promise }, { filename: path.join(__dirname, 'js/voice-identity-readiness.js') });
    controller = root.createVoiceIdentityReadiness(hooks);
    return { controller, calls, document, elements, events, mediaEvents, hooks, root, storage, stopped: () => stopped };
}
test('shared microphone capture disables AGC for selected and fallback devices', async () => {
    const calls = [];
    const selected = trackStream();
    await input.open({ async getUserMedia(config) { calls.push(config); return selected; } }, 'selected-device', () => true);
    const fallback = trackStream();
    await input.open({ async getUserMedia(config) {
        calls.push(config);
        if (config.audio.deviceId) {
            const error = new Error('selected device unavailable');
            error.name = 'OverconstrainedError';
            throw error;
        }
        return fallback;
    } }, 'missing-device', () => true);
    assert.equal(calls.length, 3);
    assert.equal(calls[0].audio.deviceId.exact, 'selected-device');
    assert.equal(calls[1].audio.deviceId.exact, 'missing-device');
    assert.equal(calls[2].audio.deviceId, undefined);
    for (const call of calls) assert.equal(call.audio.autoGainControl, false);
    input.stop(selected);
    input.stop(fallback);
});
test('opening a selected unavailable device reports the real fallback device', async () => {
    const stream = trackStream(); const constraints = [];
    const result = await input.open({ async getUserMedia(config) { constraints.push(config); if (constraints.length === 1) { const e = new Error(); e.name = 'OverconstrainedError'; throw e; } return stream; } }, 'foreign-id', () => true);
    assert.equal(result.fallback, true); assert.equal(result.deviceId, 'actual-device'); assert.equal(result.label, 'Actual device');
    assert.equal(constraints[0].audio.deviceId.exact, 'foreign-id'); assert.equal(constraints[1].audio.deviceId, undefined);
});
test('a late permission result is stopped and cannot become the current input', async () => {
    const gate = deferred(); const stream = trackStream(); let current = true;
    const pending = input.open({ getUserMedia: () => gate.promise }, '', () => current);
    current = false; gate.resolve(stream);
    await assert.rejects(pending, /capture_cancelled/); assert.equal(stream.track.readyState, 'ended');
});
test('an ended microphone stream is rejected before capture', async () => {
    const stream = trackStream('ended');
    await assert.rejects(input.open({ getUserMedia: async () => stream }, '', () => true), { name: 'NotReadableError' });
});
test('input checks require a server ticket and never create an enrollment', async () => {
    const h = harness(); await h.controller.refreshResources();
    assert.equal(h.controller.canStart(), false);
    await h.elements.get('voice-identity-test').emit('click');
    assert.equal(h.controller.canStart(), true);
    const check = h.calls.find(c => c.url === '/audio/check');
    assert.equal(check.config.headers['X-Voice-Input-Check'], 'opaque-ticket');
    assert.equal(check.config.body.byteLength, 288000);
    assert.equal(h.calls.some(c => /enrollment|profile/.test(c.url)), false);
    assert.equal(h.elements.get('voice-identity-actual-device').textContent, 'Actual device');
});
test('input quality alone cannot bypass missing required resources', async () => {
    const h = harness({ resourceReady: false }); await h.controller.refreshResources();
    await h.elements.get('voice-identity-test').emit('click');
    assert.equal(h.controller.canStart(), false);
});

function resourceNoticeHarness({ state = 'succeeded', reason = null, canEnroll = true, resourceEntries = {} } = {}) {
    const h = harness({ requestRouter: async url => {
        if (url === '/resources') return { can_enroll: canEnroll, resources: resourceEntries };
        if (url === '/resources/operations') return { operation_id: 'notice-operation' };
        if (url.endsWith('/notice-operation')) return { state, reason };
        return {};
    } });
    const dialog = h.elements.get('voice-identity-resource-complete');
    Object.assign(dialog, { open: false, showModal() { this.open = true; }, close() { this.open = false; this.emit('close'); } });
    const timers = new Map(); let next = 0;
    h.root.setTimeout = (fn, delay) => { const id = ++next; timers.set(id, { fn, delay }); return id; };
    h.root.clearTimeout = id => timers.delete(id);
    return { ...h, dialog, timers, notices: () => [...timers.entries()].filter(([, timer]) => timer.delay === 5000) };
}

test('resource completion notice waits for confirmed readiness and closes after five seconds', async () => {
    const h = resourceNoticeHarness();
    await h.controller.refreshResources();
    assert.equal(h.dialog.open, false, 'a read-only snapshot does not announce a completed check');
    await h.elements.get('voice-identity-prepare').emit('click');
    assert.equal(h.dialog.open, true);
    assert.equal(h.notices().length, 1);
    const [id, timer] = h.notices()[0];
    h.timers.delete(id); timer.fn();
    assert.equal(h.dialog.open, false);
    assert.equal(h.notices().length, 0);
    assert.equal(h.elements.get('voice-identity-input-setup').hidden, false);
    assert.equal(h.controller.canStart(), false, 'resource completion does not replace the input test');
});

test('successful repair folds resource details after five seconds while keeping microphone setup and maintenance accessible', async () => {
    const h = resourceNoticeHarness();
    const details = h.elements.get('voice-identity-resource-details');
    details.open = true;
    await h.elements.get('voice-identity-repair').emit('click');
    assert.equal(details.open, true, 'the success result remains readable before the deadline');
    assert.equal(h.elements.get('voice-identity-resource-overview').hidden, false);
    h.elements.get('voice-identity-resource-complete-close').emit('click');
    assert.equal(h.dialog.open, false);
    assert.equal(h.notices().length, 1, 'dismissing the dialog preserves the independent collapse deadline');
    const [id, timer] = h.notices()[0];
    h.timers.delete(id); timer.fn();
    assert.equal(details.open, false);
    assert.equal(h.elements.get('voice-identity-repair').hidden, false);
    assert.equal(h.elements.get('voice-identity-repair').disabled, false);
    assert.equal(h.elements.get('voice-identity-input-setup').hidden, false, 'microphone controls remain ready for the un-enrolled trial flow');
    h.elements.get('voice-identity-input-close').emit('click');
    assert.equal(h.elements.get('voice-identity-input-setup').hidden, true, 'manual collapse hides microphone controls');
    assert.equal(h.elements.get('voice-identity-input-settings').hidden, false, 'the microphone settings entry remains available');
    h.elements.get('voice-identity-input-settings').emit('click');
    assert.equal(h.elements.get('voice-identity-input-setup').hidden, false, 'settings reopens the microphone controls');
    const retry = h.elements.get('voice-identity-repair').emit('click');
    assert.equal(h.elements.get('voice-identity-resource-overview').hidden, false, 'retry immediately reveals its progress');
    await retry;
    h.events.get('pagehide')();
});

test('failed or incomplete repairs keep resource details expanded', async () => {
    for (const options of [{ state: 'failed' }, { state: 'cancelled' }, { canEnroll: false },
        { resourceEntries: { wake_model: { state: 'missing', required: true } } }]) {
        const h = resourceNoticeHarness(options);
        const details = h.elements.get('voice-identity-resource-details');
        details.open = true;
        await h.elements.get('voice-identity-repair').emit('click');
        for (const [id, timer] of h.notices()) { h.timers.delete(id); timer.fn(); }
        assert.equal(details.open, true, JSON.stringify(options));
        assert.equal(h.elements.get('voice-identity-resource-overview').hidden, false, JSON.stringify(options));
    }
});

test('microphone settings can be closed and reopened before passing a trial without bypassing readiness', async () => {
    const h = resourceNoticeHarness();
    await h.elements.get('voice-identity-prepare').emit('click');
    h.elements.get('voice-identity-resource-complete-close').emit('click');
    const panel = h.elements.get('voice-identity-input-setup');
    const close = h.elements.get('voice-identity-input-close');
    const settings = h.elements.get('voice-identity-input-settings');
    for (let attempt = 0; attempt < 2; attempt++) {
        assert.equal(panel.hidden, false);
        assert.equal(close.hidden, false, 'an idle panel has an exit before trial success');
        close.emit('click');
        h.controller.controls();
        assert.equal(panel.hidden, true, 'later renders cannot force a dismissed panel open');
        assert.equal(settings.hidden, false);
        assert.equal(settings.focused, true);
        assert.equal(h.controller.canStart(), false, 'collapsing does not count as passing a trial');
        settings.emit('click');
    }
    assert.equal(h.calls.some(call => call.url.includes('/audio/')), false);
    h.events.get('pagehide')();
});

test('an old repair timeout cannot fold a newer repair or manually reopened details', async () => {
    const h = resourceNoticeHarness();
    const details = h.elements.get('voice-identity-resource-details');
    details.open = true;
    await h.elements.get('voice-identity-repair').emit('click');
    h.elements.get('voice-identity-resource-complete-close').emit('click');
    const old = h.notices()[0][1];
    await h.elements.get('voice-identity-repair').emit('click');
    old.fn();
    assert.equal(details.open, true);
    h.elements.get('voice-identity-resource-complete-close').emit('click');
    const current = h.notices()[0][1];
    details.open = false; details.emit('toggle');
    details.open = true; details.emit('toggle');
    current.fn();
    assert.equal(details.open, true);
    assert.equal(h.notices().length, 0);
});

test('leaving the page retires a pending resource collapse', async () => {
    const h = resourceNoticeHarness();
    const details = h.elements.get('voice-identity-resource-details');
    details.open = true;
    await h.elements.get('voice-identity-repair').emit('click');
    h.elements.get('voice-identity-resource-complete-close').emit('click');
    const timer = h.notices()[0][1];
    h.events.get('pagehide')();
    timer.fn();
    assert.equal(details.open, true);
    assert.equal(h.notices().length, 0);
});

test('manually reopening microphone settings retires the old repair collapse callback', async () => {
    const h = resourceNoticeHarness();
    await h.elements.get('voice-identity-repair').emit('click');
    h.elements.get('voice-identity-resource-complete-close').emit('click');
    const stale = h.notices()[0][1];
    h.elements.get('voice-identity-input-close').emit('click');
    h.elements.get('voice-identity-input-settings').emit('click');
    stale.fn();
    assert.equal(h.elements.get('voice-identity-input-setup').hidden, false);
    assert.equal(h.notices().length, 0);
    assert.equal(h.controller.canStart(), false);
    h.events.get('pagehide')();
});

for (const finish of [true, false]) {
    test(`repair supports the full staged budget and remains bounded, finish=${finish}`, async () => {
        let now = 0; let queries = 0;
        const h = harness({ clock: { now: () => now }, requestRouter: async url => {
            if (url === '/resources') return { can_enroll: false, resources: {} };
            if (url === '/resources/operations') return { operation_id: 'long-repair' };
            if (url.endsWith('/long-repair')) {
                now = ++queries === 1 ? 500000 : finish ? 900000 : 960001;
                return { state: finish && queries === 2 ? 'succeeded' : 'running' };
            }
            if (url.endsWith('/cancel')) return { state: 'cancelled' };
            return {};
        } });
        h.root.setTimeout = callback => setTimeout(callback, 0);
        await h.controller.refreshResources();
        await h.elements.get('voice-identity-repair').emit('click');
        assert.equal(queries, 2);
        assert.equal(h.calls.filter(call => call.url.endsWith('/cancel')).length, finish ? 0 : 1);
        assert.equal(h.controller.isPending(), false);
        if (!finish) assert.match(h.elements.get('voice-identity-resource-message').textContent, /resource_operation_timeout/);
        h.events.get('pagehide')();
    });
}

test('preparation keeps its completion result when loading updates the audio contract', async () => {
    let revision = 0;
    const h = harness({ requestRouter: async url => {
        if (url === '/resources') return { can_enroll: true, resources: {}, audio_contract: { revision: ++revision } };
        if (url === '/resources/operations') return { operation_id: 'new-contract' };
        if (url.endsWith('/new-contract')) return { state: 'succeeded' };
        return {};
    } });
    const dialog = h.elements.get('voice-identity-resource-complete');
    Object.assign(dialog, { open: false, showModal() { this.open = true; }, close() { this.open = false; this.emit('close'); } });
    await h.controller.refreshResources();
    await h.elements.get('voice-identity-prepare').emit('click');
    try {
        assert.equal(dialog.open, true);
        assert.equal(h.controller.isPending(), false);
        assert.equal(h.controller.canStart(), false);
    } finally { h.elements.get('voice-identity-resource-complete-close').emit('click'); }
});

test('failed, warning and not-ready checks show an attention result rather than silently suppressing feedback', async () => {
    for (const options of [{ state: 'failed' }, { reason: 'runtime_degraded' }, { canEnroll: false }]) {
        const h = resourceNoticeHarness(options);
        await h.elements.get('voice-identity-prepare').emit('click');
        assert.equal(h.dialog.open, true, JSON.stringify(options));
        assert.equal(h.dialog.classList.contains('needs-attention'), true, JSON.stringify(options));
        assert.equal(h.elements.get('voice-identity-resource-complete-title').textContent, 'Check finished: action needed');
        assert.equal(h.notices().length, 1, JSON.stringify(options));
    }
});

test('cancelled checks do not announce completion', async () => {
    const h = resourceNoticeHarness({ state: 'cancelled' });
    await h.elements.get('voice-identity-prepare').emit('click');
    assert.equal(h.dialog.open, false);
    assert.equal(h.notices().length, 0);
});

test('dismissed and page-hidden completion notices retire their timers without closing a later notice', async () => {
    const h = resourceNoticeHarness();
    await h.elements.get('voice-identity-prepare').emit('click');
    const oldTimer = h.notices()[0][1];
    h.elements.get('voice-identity-resource-complete-close').emit('click');
    assert.equal(h.dialog.open, false);
    assert.equal(h.notices().length, 0);
    await h.elements.get('voice-identity-prepare').emit('click');
    oldTimer.fn();
    assert.equal(h.dialog.open, true, 'an old timeout cannot close its successor');
    h.events.get('pagehide')();
    assert.equal(h.dialog.open, false);
    assert.equal(h.notices().length, 0);
});

test('repair invokes the supported backend task once and refreshes readiness without opening a guide or microphone', async () => {
    const gate = deferred();
    let repaired = false;
    const h = harness({ requestRouter: async (url, config) => {
        if (url === '/resources') return { can_enroll: repaired, can_repair_models: !repaired, resources: { campp: { state: repaired ? 'ready' : 'missing', required: true } } };
        if (url === '/resources/operations') { assert.equal(JSON.parse(config.body).kind, 'repair'); await gate.promise; return { operation_id: 'one-click-repair' }; }
        if (url.endsWith('/one-click-repair/start')) { repaired = true; return {}; }
        if (url.endsWith('/one-click-repair')) return { state: 'succeeded' };
        return {};
    } });
    h.root.open = () => { throw new Error('repair must execute rather than open documentation'); };
    await h.controller.refreshResources();
    const pending = h.elements.get('voice-identity-repair').emit('click');
    assert.equal(h.elements.get('voice-identity-repair').disabled, true);
    assert.equal(h.elements.get('voice-identity-repair').textContent, 'Repairing resources…');
    await h.elements.get('voice-identity-repair').emit('click');
    gate.resolve(); await pending;
    assert.equal(h.calls.filter(call => call.url === '/resources/operations').length, 1);
    assert.equal(h.elements.get('voice-identity-repair').hidden, false);
    assert.equal(h.elements.get('voice-identity-input-setup').hidden, false);
    assert.equal(h.calls.some(call => call.url.includes('/audio/')), false);
    assert.equal(h.controller.canStart(), false);
});

test('repair tries the backend for an unusable existing model even when discovery cannot promise a download', async () => {
    let repaired = false;
    const h = harness({ requestRouter: async (url, config) => {
        if (url === '/resources') return { can_enroll: repaired, can_repair_models: false, resources: { campp: { state: repaired ? 'ready' : 'unavailable', required: true } } };
        if (url === '/resources/operations') { assert.equal(JSON.parse(config.body).kind, 'repair'); return { operation_id: 'existing-model' }; }
        if (url.endsWith('/existing-model/start')) { repaired = true; return {}; }
        if (url.endsWith('/existing-model')) return { state: 'succeeded' };
        return {};
    } });
    h.root.open = () => { throw new Error('repair must not open documentation'); };
    await h.controller.refreshResources();
    await h.elements.get('voice-identity-repair').emit('click');
    assert.equal(repaired, true);
    assert.equal(h.elements.get('voice-identity-repair').hidden, false);
    assert.equal(h.calls.filter(call => call.url === '/resources/operations').length, 1);
});

test('a completed model repair still reports a required missing native component', async () => {
    const h = harness({ requestRouter: async url => {
        if (url === '/resources') return { can_enroll: true, wake_enabled: true, resources: {
            campp: { state: 'ready', required: true },
            wake_runtime: { state: 'missing', required: true, reason: 'WAKE_WORD_RUNTIME_MISSING' }
        } };
        if (url === '/resources/operations') return { operation_id: 'partial-repair' };
        if (url.endsWith('/partial-repair')) return { state: 'succeeded' };
        return {};
    } });
    const dialog = h.elements.get('voice-identity-resource-complete');
    Object.assign(dialog, { open: false, showModal() { this.open = true; }, close() { this.open = false; this.emit('close'); } });
    await h.controller.refreshResources();
    await h.elements.get('voice-identity-repair').emit('click');
    try {
        assert.equal(dialog.open, true);
        assert.equal(dialog.classList.contains('needs-attention'), true);
        assert.match(h.elements.get('voice-identity-resource-message').textContent, /wake_runtime: missing/);
        assert.match(h.elements.get('voice-identity-resource-complete-help').textContent, /wake_runtime: missing/);
        assert.equal(h.elements.get('voice-identity-repair').hidden, false);
    } finally { h.elements.get('voice-identity-resource-complete-close').emit('click'); }
});

test('a failed repair refresh preserves the connection error instead of reusing stale missing-resource details', async () => {
    let completed = false;
    const h = harness({ requestRouter: async url => {
        if (url === '/resources') {
            if (completed) throw new Error('resource_status_offline');
            return { can_enroll: false, resources: { campp: { state: 'missing', required: true } } };
        }
        if (url === '/resources/operations') return { operation_id: 'refresh-failure' };
        if (url.endsWith('/refresh-failure')) { completed = true; return { state: 'succeeded' }; }
        if (url.endsWith('/cancel')) return { state: 'succeeded' };
        return {};
    } });
    await h.controller.refreshResources();
    await h.elements.get('voice-identity-repair').emit('click');
    assert.equal(h.elements.get('voice-identity-resource-message').textContent, 'resource_status_offline');
    assert.equal(h.controller.isPending(), false);
    assert.equal(h.controller.canStart(), false);
});

test('resource loading acknowledges the click before reservation and shows actual progress until completion', async () => {
    const reservation = deferred();
    const finish = deferred();
    let polls = 0;
    const h = harness({ requestRouter: async url => {
        if (url === '/resources/operations') return reservation.promise;
        if (url === '/resources/operations/visible-loading/start') return {};
        if (url === '/resources/operations/visible-loading') return ++polls === 1 ? { state: 'running', progress: 0.4 } : finish.promise;
        if (url === '/resources') return { can_enroll: true, resources: {} };
        return {};
    } });
    h.controller.controls();
    const card = h.elements.get('voice-identity-resource-card');
    const button = h.elements.get('voice-identity-prepare');
    const progress = h.elements.get('voice-identity-resource-progress');
    assert.equal(progress.hidden, true);
    const pending = button.emit('click');
    try {
        assert.equal(card.classList.contains('is-loading-resources'), true, 'feedback appears before the server reserves an operation');
        assert.equal(button.textContent, 'Checking…');
        assert.equal(button.disabled, true);
        assert.equal(progress.hidden, false);
        assert.match(h.elements.get('voice-identity-resource-message').textContent, /Preparing voice resources/);
        assert.equal(h.calls.some(call => call.url.includes('/audio/')), false);
        reservation.resolve({ operation_id: 'visible-loading' });
        await new Promise(setImmediate);
        assert.equal(progress.value, 0.4);
        assert.equal(card.classList.contains('is-loading-resources'), true);
        assert.match(h.elements.get('voice-identity-resource-message').textContent, /40%/);
    } finally {
        reservation.resolve({ operation_id: 'visible-loading' });
        finish.resolve({ state: 'succeeded', progress: 1 });
        await pending;
    }
    assert.equal(card.classList.contains('is-loading-resources'), false);
    assert.equal(progress.hidden, true);
    assert.equal(button.disabled, false);
    assert.equal(button.textContent, 'Check resources');
    assert.match(h.elements.get('voice-identity-resource-summary').textContent, /Select your microphone/);
});

test('repair shows its resource targets and advances stages only when the corresponding requests finish', async () => {
    const reservation = deferred(), worker = deferred(), snapshot = deferred();
    let checkingSnapshot = false;
    const h = harness({ translate(key, fallback, values = {}) {
        return Object.entries(values).reduce((text, [name, value]) => text.replaceAll('{{' + name + '}}', String(value)), fallback);
    }, requestRouter: async url => {
        if (url === '/resources/operations') return reservation.promise;
        if (url.endsWith('/stage-repair/start')) return {};
        if (url.endsWith('/stage-repair')) return worker.promise;
        if (url === '/resources') { checkingSnapshot = true; return snapshot.promise; }
        return {};
    } });
    const element = name => h.elements.get('voice-identity-' + name);
    const pending = element('repair').emit('click');
    try {
        assert.equal(element('resource-progress-panel').hidden, false);
        assert.equal(element('resource-phase').textContent, 'Submitting the resource task');
        assert.equal(element('resource-step').textContent, 'Step 1 / 3');
        assert.equal(element('resource-targets').textContent, 'Resources: CAM++ / Silero VAD');
        reservation.resolve({ operation_id: 'stage-repair' });
        while (!h.calls.some(call => call.url.endsWith('/stage-repair'))) await new Promise(resolve => setImmediate(resolve));
        assert.equal(element('resource-phase').textContent, 'Checking and repairing resources');
        assert.equal(element('resource-step').textContent, 'Step 2 / 3');
        worker.resolve({ state: 'succeeded', progress: null });
        while (!checkingSnapshot) await new Promise(resolve => setImmediate(resolve));
        assert.equal(element('resource-phase').textContent, 'Confirming the result');
        assert.equal(element('resource-step').textContent, 'Step 3 / 3');
        assert.equal(element('resource-progress-panel').hidden, false);
        snapshot.resolve({ can_enroll: true, resources: {} });
        await pending;
        assert.equal(element('resource-progress-panel').hidden, true);
    } finally {
        reservation.resolve({ operation_id: 'stage-repair' });worker.resolve({ state: 'succeeded' });snapshot.resolve({ can_enroll: true, resources: {} });await pending;
    }
});

test('enabled wake repair includes runtime and model in the visible repair targets', async () => {
    const reservation = deferred();
    const h = harness({ requestRouter: async url => {
        if (url === '/resources') return { can_enroll: true, wake_enabled: true, resources: {
            campp: { state: 'ready', required: true }, silero: { state: 'ready', required: true },
            wake_runtime: { state: 'missing', required: true }, wake_model: { state: 'missing', required: true }
        } };
        if (url === '/resources/operations') return reservation.promise;
        if (url.endsWith('/wake-repair')) return { state: 'succeeded' };
        return {};
    } });
    await h.controller.refreshResources();
    const pending = h.elements.get('voice-identity-repair').emit('click');
    try {
        assert.equal(h.elements.get('voice-identity-resource-targets').textContent,
            'Resources: CAM++ / Silero VAD / Sherpa ONNX / Wake word model');
    } finally {
        reservation.resolve({ operation_id: 'wake-repair' });
        await pending;
    }
});

test('invalidating a pending resource confirmation prevents stale progress and parent status refresh', async () => {
    const snapshot = deferred();let querying = false, statusCalls = 0;
    const h = harness({ status: async () => { statusCalls++; }, requestRouter: async url => {
        if (url === '/resources/operations') return { operation_id: 'stale-confirmation' };
        if (url.endsWith('/stale-confirmation')) return { state: 'succeeded' };
        if (url === '/resources') { querying = true;return snapshot.promise; }
        return {};
    } });
    const pending = h.elements.get('voice-identity-repair').emit('click');
    while (!querying) await new Promise(resolve => setImmediate(resolve));
    h.controller.deviceLost();
    snapshot.resolve({ can_enroll: true, resources: {} });await pending;
    assert.equal(statusCalls, 0);
    assert.equal(h.elements.get('voice-identity-resource-progress-panel').hidden, true);
    assert.equal(h.controller.canStart(), false);
});

for (const [label, detail, expectedValue, expectedText] of [
    ['known size', { phase: 'downloading', resource: 'campp', downloaded_bytes: 12500000, total_bytes: 25000000, attempt: 1 }, .5, /12\.5 \/ 25\.0 MB.*50\.0%/],
    ['unknown size', { phase: 'downloading', resource: 'silero', downloaded_bytes: 12500000, total_bytes: null, attempt: 1 }, null, /12\.5 MB downloaded/],
    ['retry', { phase: 'downloading', resource: 'campp', downloaded_bytes: 1000000, total_bytes: 25000000, attempt: 2 }, .04, /4\.0%/],
    ['verification', { phase: 'verifying', resource: 'campp', downloaded_bytes: 25000000, total_bytes: 25000000 }, null, null],
    ['invalid byte count', { phase: 'downloading', resource: 'campp', downloaded_bytes: -1, total_bytes: 25000000 }, null, null]
]) {
    test('resource download feedback uses byte counts and separates ' + label, { timeout: 5000 }, async () => {
        const finish = deferred();let polls = 0;
        const h = harness({ requestRouter: async url => {
            if (url === '/resources/operations') return { operation_id: 'byte-progress' };
            if (url.endsWith('/byte-progress/start')) return {};
            if (url.endsWith('/byte-progress')) return ++polls === 1 ? { state: 'running', progress: .99, progress_detail: detail } : finish.promise;
            if (url === '/resources') return { can_enroll: true, resources: {} };
            return {};
        } });
        const progress = h.elements.get('voice-identity-resource-progress');
        let value = null;
        Object.defineProperty(progress, 'value', { set(next) { value = next; }, get() { return value; } });
        progress.removeAttribute = name => { if (name === 'value') value = null; };
        const pending = h.elements.get('voice-identity-repair').emit('click');
        try {
            while (!polls || !h.elements.get('voice-identity-resource-phase').textContent.startsWith(label === 'verification' ? 'Verifying' : 'Downloading')) await new Promise(resolve => setImmediate(resolve));
            assert.equal(value, expectedValue);
            assert.doesNotMatch(h.elements.get('voice-identity-resource-message').textContent, /%/);
            const info = h.elements.get('voice-identity-resource-download-info');
            assert.equal(info.hidden, expectedText === null);
            if (expectedText) assert.match(info.textContent, expectedText);
            assert.equal(h.elements.get('voice-identity-resource-attempt').textContent, label === 'retry' ? 'Retry 2' : '');
            if (label === 'unknown size') assert.doesNotMatch(info.textContent, /%/);
        } finally { finish.resolve({ state: 'succeeded' });await pending; }
        assert.equal(h.elements.get('voice-identity-resource-progress-panel').hidden, true);
    });
}

test('a failed resource reservation clears loading feedback and leaves the error available for retry', async () => {
    const h = harness({ requestRouter: async () => { throw new Error('service_unavailable'); } });
    await h.elements.get('voice-identity-prepare').emit('click');
    assert.equal(h.elements.get('voice-identity-resource-card').classList.contains('is-loading-resources'), false);
    assert.equal(h.elements.get('voice-identity-resource-progress').hidden, true);
    assert.equal(h.elements.get('voice-identity-prepare').disabled, false);
    assert.equal(h.elements.get('voice-identity-resource-message').hidden, false);
    assert.equal(h.elements.get('voice-identity-resource-message').textContent, 'service_unavailable');
});

test('a late resource reservation cannot restore loading feedback after input invalidation', async () => {
    const reservation = deferred();
    const h = harness({ requestRouter: async url => url === '/resources/operations' ? reservation.promise : {} });
    const pending = h.elements.get('voice-identity-prepare').emit('click');
    h.controller.deviceLost();
    assert.equal(h.elements.get('voice-identity-resource-card').classList.contains('is-loading-resources'), false);
    assert.equal(h.elements.get('voice-identity-resource-progress').hidden, true);
    reservation.resolve({ operation_id: 'late-feedback' });
    await pending;
    assert.equal(h.elements.get('voice-identity-resource-card').classList.contains('is-loading-resources'), false);
    assert.equal(h.elements.get('voice-identity-prepare').classList.contains('is-loading'), false);
    assert.equal(h.calls.some(call => call.url.endsWith('/late-feedback/start')), false);
    assert.equal(h.calls.some(call => call.url.endsWith('/late-feedback/cancel')), true);
});

test('ready resources open input setup without starting capture; a passed trial collapses it and can be reopened', async () => {
    const h = harness({ requestRouter: async url => {
        if (url === '/resources') return { can_enroll: true, resources: {} };
        if (url === '/resources/operations') return { operation_id: 'setup-operation' };
        if (url.endsWith('/setup-operation')) return { state: 'succeeded' };
        if (url === '/audio/check/isolation') return { token: 'setup-ticket' };
        if (url === '/audio/check') return { accepted: true, audio_contract: { revision: 1 } };
        return {};
    } });
    const panel = h.elements.get('voice-identity-input-setup');
    const settings = h.elements.get('voice-identity-input-settings');
    h.controller.controls();
    assert.equal(panel.hidden, true);
    assert.equal(settings.hidden, true);
    await h.controller.refreshResources();
    assert.equal(panel.hidden, false, 'a ready un-enrolled snapshot opens microphone setup immediately without capturing');
    assert.equal(h.calls.some(call => call.url.includes('/audio/')), false, 'opening setup does not request input capture');
    assert.equal(h.elements.get('voice-identity-prepare').classList.contains('needs-input-setup'), true);
    await h.elements.get('voice-identity-prepare').emit('click');
    assert.equal(panel.hidden, false);
    assert.equal(h.calls.some(call => call.url.includes('/audio/')), false, 're-checking resources does not request input capture');
    await h.elements.get('voice-identity-test').emit('click');
    assert.equal(panel.hidden, true);
    assert.equal(settings.hidden, false);
    assert.equal(h.controller.canStart(), true);
    assert.match(h.elements.get('voice-identity-input-summary').textContent, /Input test passed.*Actual device/);
    assert.equal(h.elements.get('voice-identity-prepare').classList.contains('needs-input-setup'), false);
    const callsBeforeReopen = h.calls.length;
    await settings.emit('click');
    assert.equal(panel.hidden, false);
    assert.equal(h.elements.get('voice-identity-microphone').focused, true);
    assert.equal(h.calls.length, callsBeforeReopen, 'reopening does not load resources or capture audio');
    assert.equal(h.controller.canStart(), true, 'viewing settings preserves the checked input');
    await h.elements.get('voice-identity-input-close').emit('click');
    assert.equal(panel.hidden, true);
    await h.mediaEvents.get('devicechange')();
    assert.equal(panel.hidden, false, 'device changes reopen the setup instead of leaving an invalid success summary');
    assert.equal(h.controller.canStart(), false);
    h.elements.get('voice-identity-gain').value = '6';
    h.elements.get('voice-identity-gain').emit('change');
    assert.equal(panel.hidden, false);
    assert.equal(h.controller.canStart(), false);
    assert.equal(h.elements.get('voice-identity-input-summary').hidden, true);
});

test('device controls wait for resource preparation so changing them cannot cancel the load', async () => {
    const gate = deferred();
    const h = harness({ requestRouter: async url => {
        if (url === '/resources') return { can_enroll: true, resources: {} };
        if (url === '/resources/operations') { await gate.promise; return { operation_id: 'setup-operation' }; }
        if (url.endsWith('/setup-operation')) return { state: 'succeeded' };
        return {};
    } });
    const preparing = h.elements.get('voice-identity-prepare').emit('click');
    assert.equal(h.elements.get('voice-identity-input-setup').hidden, true);
    assert.equal(h.elements.get('voice-identity-microphone').disabled, true);
    assert.equal(h.elements.get('voice-identity-gain').disabled, true);
    gate.resolve();
    await preparing;
    assert.equal(h.elements.get('voice-identity-input-setup').hidden, false);
    assert.equal(h.elements.get('voice-identity-microphone').disabled, false);
    assert.equal(h.elements.get('voice-identity-gain').disabled, false);
    assert.equal(h.calls.some(call => call.url.includes('/audio/')), false);
});

function setupFeedbackHarness({ wakeRepair = false, operationReason = null } = {}) {
    let resourceError = false;
    const h = harness({ requestRouter: async url => {
        if (url === '/resources') {
            if (resourceError) throw new Error('resources_unavailable');
            return { can_enroll: true, resources: { wake_runtime: { state: 'missing', required: wakeRepair } } };
        }
        if (url === '/resources/operations') return { operation_id: 'feedback-operation' };
        if (url.endsWith('/feedback-operation')) return { state: 'succeeded', reason: operationReason };
        if (url === '/audio/check/isolation') return { token: 'feedback-ticket' };
        if (url === '/audio/check') return { accepted: true, audio_contract: { revision: 1 } };
        return {};
    } });
    const timers = new Map();
    let next = 0;
    h.root.setTimeout = (fn, delay) => { const id = ++next; timers.set(id, { fn, delay }); return id; };
    h.root.clearTimeout = id => timers.delete(id);
    return { ...h, timers, feedbackTimers: () => [...timers.entries()].filter(([, timer]) => timer.delay === 3000), failResources: () => { resourceError = true; } };
}

test('successful setup shows feedback for three seconds, then keeps only the action buttons without changing eligibility', async () => {
    const h = setupFeedbackHarness();
    await h.elements.get('voice-identity-prepare').emit('click');
    await h.elements.get('voice-identity-test').emit('click');
    assert.equal(h.elements.get('voice-identity-input-summary').hidden, false);
    const [[timerId, timer]] = h.feedbackTimers();
    h.controller.controls(); h.controller.controls();
    assert.equal(h.feedbackTimers().length, 1, 'renders do not restart the feedback interval');
    h.timers.delete(timerId); timer.fn();
    assert.equal(h.elements.get('voice-identity-resource-card').classList.contains('is-compact'), true);
    for (const name of ['resource-summary', 'resource-message', 'input-summary']) assert.equal(h.elements.get('voice-identity-' + name).hidden, true);
    assert.equal(h.elements.get('voice-identity-input-settings').hidden, false);
    assert.equal(h.elements.get('voice-identity-prepare').disabled, false);
    assert.equal(h.controller.canStart(), true);
    assert.equal(h.feedbackTimers().length, 0, 'successful compaction does not schedule another timer');
});

test('retired feedback timers cannot hide reopened settings, device changes or a successor result', async () => {
    const h = setupFeedbackHarness();
    await h.elements.get('voice-identity-prepare').emit('click');
    await h.elements.get('voice-identity-test').emit('click');
    const [, oldTimer] = h.feedbackTimers()[0];
    await h.elements.get('voice-identity-input-settings').emit('click');
    assert.equal(h.feedbackTimers().length, 0);
    oldTimer.fn();
    assert.equal(h.elements.get('voice-identity-input-setup').hidden, false);
    await h.elements.get('voice-identity-input-close').emit('click');
    const [, closedTimer] = h.feedbackTimers()[0];
    await h.mediaEvents.get('devicechange')();
    closedTimer.fn();
    assert.equal(h.elements.get('voice-identity-input-setup').hidden, false);
    assert.equal(h.controller.canStart(), false);
    await h.elements.get('voice-identity-test').emit('click');
    oldTimer.fn(); closedTimer.fn();
    assert.equal(h.elements.get('voice-identity-input-summary').hidden, false);
    assert.equal(h.elements.get('voice-identity-resource-card').classList.contains('is-compact'), false);
    assert.equal(h.feedbackTimers().length, 1);
});

test('a resource diagnostics failure cancels feedback hiding and restores the visible error', async () => {
    const h = setupFeedbackHarness();
    await h.elements.get('voice-identity-prepare').emit('click');
    await h.elements.get('voice-identity-test').emit('click');
    const [, oldTimer] = h.feedbackTimers()[0];
    h.failResources();
    await assert.rejects(h.controller.refreshResources(), /resources_unavailable/);
    oldTimer.fn();
    assert.equal(h.feedbackTimers().length, 0);
    assert.equal(h.elements.get('voice-identity-resource-message').hidden, false);
    assert.equal(h.elements.get('voice-identity-resource-message').textContent, 'resources_unavailable');
    assert.equal(h.elements.get('voice-identity-input-summary').hidden, false);
});

for (const issue of ['wakeRepair', 'operationReason']) test(`setup feedback stays visible for ${issue}`, async () => {
    const h = setupFeedbackHarness(issue === 'wakeRepair' ? { wakeRepair: true } : { operationReason: 'runtime_degraded' });
    await h.elements.get('voice-identity-prepare').emit('click');
    await h.elements.get('voice-identity-test').emit('click');
    assert.equal(h.feedbackTimers().length, 0);
    assert.equal(h.elements.get('voice-identity-resource-summary').hidden, false);
    assert.equal(h.elements.get('voice-identity-resource-message').hidden, false);
});

test('pagehide clears the setup feedback timer and fences its callback', async () => {
    const h = setupFeedbackHarness();
    await h.elements.get('voice-identity-prepare').emit('click');
    await h.elements.get('voice-identity-test').emit('click');
    const [, timer] = h.feedbackTimers()[0];
    h.events.get('pagehide')();
    timer.fn();
    assert.equal(h.feedbackTimers().length, 0);
    assert.equal(h.elements.get('voice-identity-resource-card').classList.contains('is-compact'), false);
});

for (const failure of ['rejected', 'release', 'cancelled', 'resources']) test(`input setup stays available after ${failure} instead of collapsing`, async () => {
    const captureGate = failure === 'cancelled' ? deferred() : null;
    const h = harness({ captureGate, requestRouter: async url => {
        if (url === '/resources') return { can_enroll: failure !== 'resources', resources: {} };
        if (url === '/resources/operations') return { operation_id: 'setup-operation' };
        if (url.endsWith('/setup-operation')) return { state: 'succeeded' };
        if (url === '/audio/check/isolation') return { token: 'setup-ticket' };
        if (url === '/audio/check/isolation/release' && failure === 'release') throw new Error('release_failed');
        if (url === '/audio/check') return { accepted: failure !== 'rejected', reason: 'no_speech_detected' };
        return {};
    } });
    await h.elements.get('voice-identity-prepare').emit('click');
    const trial = h.elements.get('voice-identity-test').emit('click');
    if (captureGate) {
        while (!h.calls.some(call => call.url === '/audio/check/isolation')) await Promise.resolve();
        await h.elements.get('voice-identity-test-cancel').emit('click');
        captureGate.resolve();
    }
    await trial;
    assert.equal(h.elements.get('voice-identity-input-setup').hidden, failure === 'resources');
    assert.equal(h.elements.get('voice-identity-input-summary').hidden, true);
    assert.equal(h.controller.canStart(), false);
});

test('enrollment guidance follows resource and input gates without changing eligibility', async () => {
    const h = harness();
    assert.equal(h.controller.startHintKey(), 'voiceIdentity.resourcesChecking');
    await h.controller.refreshResources();
    assert.equal(h.controller.startHintKey(), 'voiceIdentity.inputTestRequired');
    assert.equal(h.controller.canStart(), false);
    await h.elements.get('voice-identity-test').emit('click');
    assert.equal(h.controller.startHintKey(), 'voiceIdentity.enrollmentReady');
    assert.equal(h.controller.canStart(), true);
    h.elements.get('voice-identity-gain').value = '12';
    h.elements.get('voice-identity-gain').emit('change');
    assert.equal(h.controller.startHintKey(), 'voiceIdentity.inputTestRequired');
    assert.equal(h.controller.canStart(), false);
});

test('passing input cannot produce ready guidance while required resources are missing', async () => {
    const h = harness({ resourceReady: false });
    await h.controller.refreshResources();
    await h.elements.get('voice-identity-test').emit('click');
    // The harness reports CAM++ as missing, which only repair can fix.
    assert.equal(h.controller.startHintKey(), 'voiceIdentity.resourcesNeedRepair');
    assert.equal(h.controller.canStart(), false);
});

test('resource guidance remains usable when translations are unavailable', async () => {
    const h = harness();
    h.controller.controls();
    assert.match(h.elements.get('voice-identity-resource-summary').textContent, /not confirmed/i);
    await h.controller.refreshResources();
    assert.match(h.elements.get('voice-identity-resource-summary').textContent, /ready/i);
    assert.match(h.elements.get('voice-identity-wake-summary').textContent, /off/i);
});

test('fallback trial success does not promise enrollment with missing resources', async () => {
    const h = harness({ resourceReady: false });
    await h.controller.refreshResources();
    await h.elements.get('voice-identity-test').emit('click');
    assert.equal(h.controller.canStart(), false);
    assert.equal(h.elements.get('voice-identity-test-result').textContent, 'Input test passed.');
});

test('optional wake resources do not block enrollment and hide disabled download clutter while wake is off', async () => {
    const h = harness({ translate: key => key, requestRouter: async url => {
        if (url === '/resources') return { can_enroll: true, wake_enabled: false, resources: { wake_model: { state: 'missing' }, wake_runtime: { state: 'missing' } } };
        if (url === '/audio/check/isolation') return { token: 'opaque-ticket', ttl_seconds: 60 };
        if (url === '/audio/check') return { accepted: true, audio_contract: { revision: 1, noise_reduction_enabled: false } };
        return {};
    } });
    await h.controller.refreshResources();
    assert.equal(h.elements.get('voice-identity-download').disabled, true);
    assert.equal(h.elements.get('voice-identity-wake-download-group').hidden, true);
    assert.equal(h.elements.get('voice-identity-download-help').hidden, true);
    assert.equal(h.elements.get('voice-identity-resource-summary').textContent, 'voiceIdentity.resourcesReadyForInput');
    assert.equal(h.elements.get('voice-identity-wake-summary').textContent, 'voiceIdentity.wakeOptional');
    await h.elements.get('voice-identity-test').emit('click');
    assert.equal(h.controller.startHintKey(), 'voiceIdentity.enrollmentReady');
    assert.equal(h.controller.canStart(), true);
});

test('repair stays reachable while optional wake parts retain their own readiness hints', async () => {
    let payload;
    const h = harness({ translate: key => key, requestRouter: async url => url === '/resources' ? payload : {} });
    const ready = { state: 'ready', required: true };
    const show = async (wakeEnabled, model, runtime) => {
        payload = { can_enroll: true, wake_enabled: wakeEnabled, resources: { campp: ready, silero: ready,
            wake_model: { state: model, required: wakeEnabled }, wake_runtime: { state: runtime, required: wakeEnabled } } };
        await h.controller.refreshResources();
        const el = name => h.elements.get('voice-identity-' + name);
        return { repair: !el('repair').hidden, help: el('download-help').hidden ? '' : el('download-help').textContent,
            summary: el('resource-summary').textContent, wake: el('wake-summary').textContent };
    };
    const summaryGreen = () => h.elements.get('voice-identity-resource-summary').classList.contains('is-ready');
    // Fresh install: wake word off and no model downloaded.
    assert.deepEqual(await show(false, 'missing', 'unchecked'), { repair: true, help: '', summary: 'voiceIdentity.resourcesReadyForInput', wake: 'voiceIdentity.wakeOptional' });
    assert.deepEqual(await show(false, 'missing', 'missing'), { repair: true, help: '', summary: 'voiceIdentity.resourcesReadyForInput', wake: 'voiceIdentity.wakeOptional' });
    assert.deepEqual(await show(true, 'missing', 'unchecked'), { repair: true, help: '', summary: 'voiceIdentity.resourcesReadyForInput', wake: 'voiceIdentity.wakeNeedsModel' });
    // Only repair fixes this; the folded details are not the only place that says so.
    assert.deepEqual(await show(true, 'missing', 'missing'), { repair: true, help: 'voiceIdentity.downloadNeedsRuntime', summary: 'voiceIdentity.resourcesReadyWakeRepair', wake: 'voiceIdentity.wakeNeedsRepair' });
    assert.equal(summaryGreen(), false, 'a pending repair is not shown as success');
    // A corrupt cache-managed model is replaced by downloading a fresh bundle.
    payload = { can_enroll: true, wake_enabled: true, resources: { campp: ready, silero: ready,
        wake_model: { state: 'unavailable', reason: 'WAKE_WORD_MODEL_INVALID', required: true }, wake_runtime: { state: 'unchecked', required: true } } };
    await h.controller.refreshResources();
    assert.equal(h.elements.get('voice-identity-repair').hidden, false);
    assert.equal(h.elements.get('voice-identity-wake-summary').textContent, 'voiceIdentity.wakeNeedsModel');
    assert.equal(h.elements.get('voice-identity-resource-summary').textContent, 'voiceIdentity.resourcesReadyForInput');
    assert.equal(summaryGreen(), true);
    payload.wake_configured = true;
    await h.controller.refreshResources();
    assert.equal(h.elements.get('voice-identity-repair').hidden, false);
    assert.deepEqual(await show(true, 'ready', 'unchecked'), { repair: true, help: '', summary: 'voiceIdentity.resourcesReadyForInput', wake: 'voiceIdentity.wakeNeedsResources' });
    // A configured model directory wins over the download cache: repair, not download.
    payload = { can_enroll: true, wake_enabled: true, wake_configured: true, resources: { campp: ready, silero: ready,
        wake_model: { state: 'missing', required: true }, wake_runtime: { state: 'unchecked', required: true } } };
    await h.controller.refreshResources();
    assert.equal(h.elements.get('voice-identity-repair').hidden, false);
    assert.equal(h.elements.get('voice-identity-wake-summary').textContent, 'voiceIdentity.wakeNeedsRepair');
    assert.equal(h.elements.get('voice-identity-resource-summary').textContent, 'voiceIdentity.resourcesReadyWakeRepair');
    // A managed preference cannot be switched on here, so do not ask for it.
    payload = { can_enroll: true, wake_enabled: false, wake_managed: true, resources: { campp: ready, silero: ready, wake_runtime: { state: 'unavailable', required: false } } };
    await h.controller.refreshResources();
    assert.equal(h.elements.get('voice-identity-download-help').textContent, 'voiceIdentity.downloadNeedsRuntime');
    // Loading cannot fix a missing enrollment model; the hints point to repair.
    payload = { can_enroll: false, wake_enabled: false, resources: { campp: { state: 'missing', required: true }, silero: ready } };
    await h.controller.refreshResources();
    assert.equal(h.elements.get('voice-identity-repair').hidden, false);
    assert.equal(h.elements.get('voice-identity-resource-summary').textContent, 'voiceIdentity.resourcesNeedRepair');
    assert.equal(h.controller.startHintKey(), 'voiceIdentity.resourcesNeedRepair');
    payload = { can_enroll: false, wake_enabled: false, resources: { campp: { state: 'unchecked', required: true }, silero: ready } };
    await h.controller.refreshResources();
    assert.equal(h.controller.startHintKey(), 'voiceIdentity.resourcesNeeded');
});

test('loading resources after a passed test asks for a retest instead of still showing it passed', async () => {
    let prepared = false;
    const h = harness({ requestRouter: async url => {
        if (url === '/resources') return { can_enroll: prepared, wake_enabled: false, audio_contract: { revision: 1, noise_reduction_enabled: false },
            resources: { campp: { state: prepared ? 'ready' : 'unchecked', required: true } } };
        if (url === '/audio/check/isolation') return { token: 'opaque-ticket', ttl_seconds: 60 };
        if (url === '/audio/check') return { accepted: true, audio_contract: { revision: 1, noise_reduction_enabled: false } };
        if (url === '/resources/operations') return { operation_id: 'prepare-id', state: 'reserved' };
        if (url === '/resources/operations/prepare-id') { prepared = true; return { state: 'succeeded' }; }
        return {};
    } });
    await h.controller.refreshResources();
    await h.elements.get('voice-identity-test').emit('click');
    assert.equal(h.elements.get('voice-identity-test-result').textContent, 'Input test passed.');
    assert.equal(h.controller.startHintKey(), 'voiceIdentity.resourcesNeeded');
    await h.elements.get('voice-identity-prepare').emit('click');
    assert.equal(h.controller.startHintKey(), 'voiceIdentity.inputTestRequired');
    assert.equal(h.controller.canStart(), false);
    assert.equal(h.elements.get('voice-identity-test-result').textContent, 'Resource changes invalidate the passed input test. Repeat the test.');
    await h.elements.get('voice-identity-test').emit('click');
    assert.equal(h.controller.startHintKey(), 'voiceIdentity.enrollmentReady');
    assert.equal(h.controller.canStart(), true);
});
test('postprocessing rejection keeps enrollment blocked', async () => {
    const h = harness({ accepted: false }); await h.controller.refreshResources();
    await h.elements.get('voice-identity-test').emit('click');
    assert.equal(h.controller.canStart(), false);
    assert.match(h.elements.get('voice-identity-test-result').textContent, /no_speech_detected/);
});
for (const reason of ['volume_too_low', 'speech_too_short', 'no_speech_detected']) {
    test(`input test preserves backend reason independently of RMS (${reason})`, async () => {
        const translated = [];
        const h = harness({
            accepted: false, reason, diagnostics: { rms: 0.02, active_seconds: 1.2 },
            translate(key, fallback) { translated.push(key); return fallback; },
        });
        await h.controller.refreshResources();
        await h.elements.get('voice-identity-test').emit('click');
        assert.equal(h.controller.canStart(), false);
        assert.equal(h.elements.get('voice-identity-test-result').textContent, reason);
        assert.ok(translated.includes('voiceIdentity.inputReason_' + reason));
        assert.equal(h.calls.filter(call => call.url === '/audio/check/isolation/release').length, 1);
    });
}

test('invalid trial tickets show localized retry guidance and stop capture in all eight locales', async () => {
    for (const language of ['en', 'ja', 'ko', 'zh-CN', 'zh-TW', 'ru', 'pt', 'es']) {
        const locale = JSON.parse(fs.readFileSync(path.join(__dirname, 'locales', language + '.json'), 'utf8'));
        for (const reason of ['preview_invalid', 'preview_expired', 'preview_consumed', 'preview_owner_changed', 'preview_not_ready']) {
            const h = harness({ translate: (key, fallback) => key.split('.').reduce((value, part) => value?.[part], locale) ?? fallback,
                requestRouter: async url => {
                    if (url === '/resources') return { can_enroll: true, resources: {} };
                    if (url === '/audio/check/isolation') return { token: 'expired-ticket', ttl_seconds: 60 };
                    if (url === '/audio/check') { const error = new Error(reason); error.status = 409; throw error; }
                    return {};
                }
            });
            await h.controller.refreshResources();
            await h.elements.get('voice-identity-test').emit('click');
            const expected = locale.voiceIdentity['inputReason_' + reason];
            assert.equal(typeof expected, 'string', language + ': ' + reason);
            assert.equal(h.elements.get('voice-identity-test-result').textContent, expected);
            assert.equal(h.hooks.stream(), null);
            assert.equal(h.controller.canStart(), false);
            assert.equal(h.calls.filter(call => call.url === '/audio/check/isolation/release').length, 1);
        }
    }
});

test('changing gain during a delayed input check fences its successful result', async () => {
    const gate = deferred(); const h = harness({ checkGate: gate }); await h.controller.refreshResources();
    const pending = h.elements.get('voice-identity-test').emit('click');
    while (!h.calls.some(c => c.url === '/audio/check')) await new Promise(resolve => setImmediate(resolve));
    const gain = h.elements.get('voice-identity-gain'); gain.value = '12'; gain.emit('change');
    gate.resolve(); await pending;
    assert.equal(h.controller.canStart(), false); assert.ok(h.stopped() > 0);
});
test('late desktop stop acknowledgement cannot enable a superseded test', async () => {
    const gate = deferred(); const h = harness({ desktopGate: gate }); await h.controller.refreshResources();
    const pending = h.elements.get('voice-identity-test').emit('click');
    const gain = h.elements.get('voice-identity-gain'); gain.value = '5'; gain.emit('change');
    gate.resolve({ operationId: 'old-operation', stopped: true, token: 'stale-ticket' }); await pending;
    assert.equal(h.controller.canStart(), false); assert.equal(h.calls.some(c => c.url === '/audio/check'), false);
});

test('a cancelled browser stop acknowledgement releases its own late token', async () => {
    const h=harness(); await h.controller.refreshResources(); const messages=[];
    h.root.opener={closed:false,postMessage(message){messages.push(message);}};
    const pending=h.elements.get('voice-identity-test').emit('click');
    h.elements.get('voice-identity-test-cancel').emit('click');
    const receive=h.events.get('message');
    receive({origin:h.root.location.origin,source:h.root.opener,data:{type:'neko-voice-enrollment-stopped',operationId:messages[0].operationId,stopped:true,token:'late-token'}});
    await pending;
    assert.equal(messages[1].type,'neko-voice-enrollment-release');assert.equal(messages[1].token,'late-token');
    assert.equal(h.calls.find(call=>call.url==='/audio/check/isolation/release').config.keepalive,true);
    assert.equal(h.calls.some(call=>call.url==='/audio/check'),false);assert.equal(h.controller.canStart(),false);
});

test('an HTTP isolation ticket arriving after close is released with keepalive', async () => {
    const ticket = deferred();
    const h = harness({ requestRouter: async url => {
        if (url === '/resources') return { can_enroll: true, resources: {} };
        if (url === '/audio/check/isolation') return ticket.promise;
        if (url === '/audio/check/isolation/release') return { released: true };
        throw new Error('closed trial must not upload audio');
    } });
    await h.controller.refreshResources();
    const testing = h.elements.get('voice-identity-test').emit('click');
    await h.controller.close();
    ticket.resolve({ token: 'late-http-ticket' }); await testing;
    const release = h.calls.find(call => call.url === '/audio/check/isolation/release');
    assert.equal(JSON.parse(release.config.body).token, 'late-http-ticket');
    assert.equal(release.config.keepalive, true);
    assert.equal(h.hooks.stream(), null);
    assert.equal(h.controller.canStart(), false);
});

for (const rejected of [true, false]) {
    for (const activeProducer of [true, false]) {
      for (const releaseRejected of [true, false]) {
        test(`desktop preparation fallback is server-checked (rejected=${rejected}, active=${activeProducer}, releaseRejected=${releaseRejected})`, async () => {
            const h = harness({ requestRouter: async url => {
                if (url === '/resources') return { can_enroll: true, resources: {} };
                if (url === '/audio/check/isolation') {
                    assert.equal(releases, 1);
                    if (activeProducer) throw new Error('preview_owner_active');
                    return { token: 'server-inactive-ticket', ttl_seconds: 30 };
                }
                if (url === '/audio/check') return { accepted: true, audio_contract: {} };
                return {};
            } });
            let releases = 0;
            h.root.nekoVoiceEnrollment = {
                async prepare({ operationId }) {
                    if (rejected) throw new Error('voice_capture_stop_failed');
                    return { operationId, stopped: false, physicalStopped: true };
                },
                async release() { releases++; if (releaseRejected) throw new Error('ipc_disconnected'); }
            };
            await h.controller.refreshResources();
            await h.elements.get('voice-identity-test').emit('click');
            assert.equal(h.controller.canStart(), !activeProducer);
            assert.equal(h.calls.some(call => call.url === '/audio/check'), !activeProducer);
            assert.equal(h.calls.some(call => call.url === '/audio/check/isolation/release'), !activeProducer);
        });
      }
    }
}

test('audio checks retain the server body and worker budget while resource errors stay local', async () => {
    const gate = deferred(); const h = harness({ checkGate: gate });
    await h.controller.refreshResources();
    const timers = new Map(); let next = 0;
    h.root.setTimeout = (fn, delay) => { const id = ++next; timers.set(id, { fn, delay }); return id; };
    h.root.clearTimeout = id => timers.delete(id);
    const pending = h.elements.get('voice-identity-test').emit('click');
    while (!h.calls.some(call => call.url === '/audio/check')) await new Promise(resolve => setImmediate(resolve));
    assert.ok([...timers.values()].some(timer => timer.delay === 50000));
    assert.equal([...timers.values()].some(timer => timer.delay === 15000), false);
    gate.resolve(); await pending;
    assert.equal(h.controller.canStart(), true);
    const failed = harness({ requestRouter: async () => { throw new Error('audio_contract_changed'); } });
    await assert.rejects(failed.controller.refreshResources(), /audio_contract_changed/);
    assert.equal(failed.elements.get('voice-identity-resource-message').textContent, 'audio_contract_changed');
});

test('a timed-out opener acknowledgement cannot replace the server-proven inactive ticket', async () => {
    const capture=deferred();const h=harness({captureGate:capture});await h.controller.refreshResources();const messages=[];const timers=new Map();let next=0;
    h.root.setTimeout=(fn,delay)=>{const id=++next;timers.set(id,{fn,delay});return id;};h.root.clearTimeout=id=>timers.delete(id);
    h.root.opener={closed:false,postMessage(message){messages.push(message);}};
    const pending=h.elements.get('voice-identity-test').emit('click');
    [...timers.values()].find(timer=>timer.delay===15000).fn();
    while(!h.hooks.stream())await new Promise(resolve=>setImmediate(resolve));
    h.events.get('message')({origin:h.root.location.origin,source:h.root.opener,data:{type:'neko-voice-enrollment-stopped',operationId:messages[0].operationId,stopped:true,token:'expired-opener-ticket'}});
    capture.resolve();await pending;
    assert.equal(h.calls.find(call=>call.url==='/audio/check').config.headers['X-Voice-Input-Check'],'opaque-ticket');
    assert.equal(messages[1].token,'expired-opener-ticket');assert.equal(h.controller.canStart(),true);
});

test('device changes invalidate an accepted test after its tracks have been released', async () => {
    const h=harness();await h.controller.refreshResources();await h.elements.get('voice-identity-test').emit('click');
    assert.equal(h.hooks.stream(),null);assert.equal(h.controller.canStart(),true);
    await h.mediaEvents.get('devicechange')();assert.equal(h.controller.canStart(),false);
});
test('activation notifications are scoped to the live socket and microphone lifecycle', () => {
    const events = new Map(); const S = { socket: { readyState: 1 }, isRecording: true };
    const root = { crypto, t: key => key, addEventListener(name, fn) { events.set(name, fn); }, setTimeout, clearTimeout };
    const document = { readyState: 'complete', body: element(), documentElement: element(), createElement: element };
    vm.runInNewContext(ownerSource, { window: root, document, crypto, Set, Map }, { filename: path.join(__dirname, 'app/app-voice-readiness.js') });
    const controller = root.createVoiceCaptureReadiness(S, async () => {});
    const base = { session_id: 'one', microphone_generation: 1, route_generation: 1, profile_revision: 1, permission_revision: 1, revision: 1, state: 'waiting' };
    assert.equal(controller.activationStatus(base, {}), false);
    assert.equal(controller.activationStatus(base, S.socket), true);
    assert.equal(controller.activationStatus({ ...base, revision: 2, microphone_generation: 0, state: 'active' }, S.socket), false);
    assert.equal(controller.activationStatus({ ...base, revision: 1, route_generation: 2, state: 'preparing' }, S.socket), true);
    assert.equal(controller.activationStatus({ ...base, revision: 99, route_generation: 1, state: 'active' }, S.socket), false);
    controller.reset();
    assert.equal(controller.activationStatus({ ...base, revision: 3, state: 'active' }, S.socket), false);
});

test('desktop preparation stops live audio before the server isolation handshake and release never restarts it', async () => {
    const stream = trackStream(); const order = []; const registrations = [];
    let receive; let controller;
    const socket = { readyState: 1, send(raw) {
        const message = JSON.parse(raw); order.push(message.event);
        queueMicrotask(() => controller.controlResult({ event: message.event, request_id: message.request_id, ok: true, token: 'server-token', ttl_seconds: 60 }, socket));
    } };
    const S = { socket, isRecording: true, stream };
    const root = { crypto, t: key => key, addEventListener() {}, setTimeout, clearTimeout,
        nekoVoiceEnrollment: { onStopCapture(fn) { receive = fn; }, onOpen() {}, async registerCapture(details) { registrations.push(details); return { accepted: true }; } } };
    const document = { readyState: 'complete', body: element(), documentElement: element(), createElement: element };
    vm.runInNewContext(ownerSource, { window: root, document, crypto, Set, Map }, { filename: path.join(__dirname, 'app/app-voice-readiness.js') });
    controller = root.createVoiceCaptureReadiness(S, async () => { order.push('stop'); input.stop(stream); S.isRecording = false; });
    await Promise.resolve();
    const identity = registrations[0];
    const result = await receive({ event: 'prepare', operationId: 'op', sessionId: identity.sessionId, revision: identity.revision });
    assert.deepEqual(order, ['stop', 'preview_begin']); assert.equal(result.token, 'server-token');
    assert.equal(stream.track.readyState, 'ended'); assert.equal(controller.blocked(), true);
    await receive({ event: 'release', operationId: 'op', token: 'server-token' });
    assert.equal(controller.blocked(), false); assert.equal(S.isRecording, false);
    assert.deepEqual(order, ['stop', 'preview_begin', 'preview_end']);
});

test('wrong socket acknowledgement cannot finish the current isolation request', async () => {
    let receive; let sent; let controller;
    const socket = { readyState: 1, send(raw) { sent = JSON.parse(raw); } };
    const S = { socket, isRecording: false };
    const root = { crypto, t: key => key, addEventListener() {}, setTimeout, clearTimeout,
        nekoVoiceEnrollment: { onStopCapture(fn) { receive = fn; }, onOpen() {}, async registerCapture() { return { accepted: true }; } } };
    const document = { readyState: 'complete', body: element(), documentElement: element(), createElement: element };
    vm.runInNewContext(ownerSource, { window: root, document, crypto, Set, Map }, { filename: path.join(__dirname, 'app/app-voice-readiness.js') });
    controller = root.createVoiceCaptureReadiness(S, async () => {});
    const pending = receive({ operationId: 'op' });
    while (!sent) await new Promise(resolve => setImmediate(resolve));
    const ack = { event: 'preview_begin', request_id: sent.request_id, ok: true, token: 'ticket', ttl_seconds: 60 };
    controller.controlResult(ack, {});
    let settled = false; pending.then(() => { settled = true; }); await Promise.resolve(); assert.equal(settled, false);
    controller.controlResult(ack, socket); await pending; assert.equal(settled, true);
    const release = receive({ event: 'release', operationId: 'op', token: 'ticket' });
    controller.controlResult({ event: sent.event, request_id: sent.request_id, ok: true }, socket);
    await release;
});

function isolationHarness(stopFailure = false) {
    const timers = new Map(); let sequence = 0; let receive; let controller; const sent = [];
    const socket = { readyState: 1, send(raw) { sent.push(JSON.parse(raw)); } };
    const S = { socket, isRecording: false };
    const root = { crypto, t: key => key, addEventListener() {}, setTimeout(fn, delay) { const id=++sequence; timers.set(id,{ fn,delay }); return id; }, clearTimeout(id) { timers.delete(id); },
        nekoVoiceEnrollment: { onStopCapture(fn) { receive=fn; }, onOpen() {}, async registerCapture() { return { accepted:true }; } } };
    const document = { readyState:'complete', body:element(), documentElement:element(), createElement:element };
    vm.runInNewContext(ownerSource,{window:root,document,crypto,Set,Map}, { filename: path.join(__dirname, 'app/app-voice-readiness.js') });
    controller=root.createVoiceCaptureReadiness(S,async()=>{ if(stopFailure) throw new Error('stop_failed'); });
    function ack(message, extra = {}) { controller.controlResult({ ...message, ok:true, token:'ticket-'+message.request_id, ttl_seconds:60, ...extra },socket); }
    return {controller,receive:request=>receive(request),sent,timers,ack,S,root,document};
}

test('capture preparation waits for the desktop enrollment window to finish closing', async () => {
    const h = isolationHarness(); const closing = deferred();
    h.root.nekoVoiceEnrollment.close = () => closing.promise;
    let prepared = false;
    const preparing = h.controller.prepareCapture().then(() => { prepared = true; });
    await Promise.resolve(); assert.equal(prepared, false);
    closing.resolve({ closed: true }); await preparing;
    assert.equal(prepared, true); assert.equal(h.S.isRecording, false);
    assert.equal(h.sent.length, 0, 'page cleanup must run before a voice session is requested');
});

for (const timeoutFirst of [false, true]) {
    test(`overlapping capture preparations retain independent release waiters${timeoutFirst ? ' after the first times out' : ''}`, async () => {
        const h = isolationHarness();
        const begin = h.receive({ operationId: 'shared-preview' });
        await new Promise(resolve => setImmediate(resolve));
        h.root.nekoVoiceEnrollment.close = async () => ({ closed: true });
        const before = new Set(h.timers.keys());
        let firstReady = false; let secondReady = false;
        const first = h.controller.prepareCapture().then(() => { firstReady = true; });
        const firstDone = timeoutFirst ? assert.rejects(first, /voice_control_timeout/) : first;
        await new Promise(resolve => setImmediate(resolve));
        const firstTimer = [...h.timers.entries()].find(([id]) => !before.has(id))[1];
        const second = h.controller.prepareCapture().then(() => { secondReady = true; }, () => {});
        await new Promise(resolve => setImmediate(resolve));
        if (timeoutFirst) { firstTimer.fn(); await firstDone; }
        h.ack(h.sent[0]); const result = await begin;
        const release = h.receive({ event: 'release', operationId: 'shared-preview', token: result.token });
        h.ack(h.sent[1]); await release;
        try {
            await new Promise(resolve => setImmediate(resolve));
            assert.equal(secondReady, true, 'an older waiter must not clear the successor resolver');
            if (!timeoutFirst) assert.equal(firstReady, true, 'release must wake every pending preparation');
        } finally {
            for (const timer of [...h.timers.values()]) if (timer.delay === 13000) timer.fn();
            await second; await firstDone;
        }
        assert.equal(h.timers.size, 0);
    });
}

for (const cancelled of [false, true]) {
    test(`the microphone button waits for enrollment cleanup before starting the server${cancelled ? ' and honors cancellation' : ''}`, async () => {
        const source = flatDomainScript('static/app/app-buttons.js', { preserveSource: true });
        const marker = /async function handleStartVoiceAction\(\)\s*\{/.exec(source);
        assert.ok(marker, 'microphone start handler exists');
        const start = marker.index + marker[0].length;
        const end = source.indexOf('// Timeout (15s)', start);
        assert.ok(end > start);
        const closing = deferred(); const sent = []; let cleanupCalls = 0;
        const S = { isRecording: false, socket: { readyState: 1, send: raw => sent.push(JSON.parse(raw)) } };
        const sessionControl = createSessionControlStore({ document: null });
        const window = {
            showStatusToast() {}, showVoicePreparingToast() {}, syncFloatingMicButtonState() {}, dispatchEvent() {},
            nekoSessionControl: sessionControl,
            nekoVoiceCaptureReadiness: { prepareCapture() { cleanupCalls++; return closing.promise; } },
            claimSessionStart: () => ({}), sessionStartSuperseded: () => false, ensureWebSocketOpen: async () => {}, sessionStartRequestId: () => 'voice-start'
        };
        const sandbox = { window, S, mod: {}, U: { isMobile: () => false },
            document: { getElementById: () => null },
            WebSocket: { OPEN: 1 }, clearTimeout() {}, CustomEvent: class {},
        };
        vm.runInNewContext('window.click = async function () {' + source.slice(start, end) + '} catch (error) { throw error; }};', sandbox);
        const clicking = window.click();
        await new Promise(resolve => setImmediate(resolve));
        assert.equal(sessionControl.isMicActive(), true);
        assert.equal(sessionControl.isMicDisabled(), true);
        assert.equal(sessionControl.isResetDisabled(), true);
        assert.equal(cleanupCalls, 1); assert.equal(sent.length, 0);
        if (cancelled) {
            S.voiceSessionStartEpoch++;
            const rejected = assert.rejects(clicking, /Voice start cancelled/);
            closing.resolve(); await rejected;
            assert.equal(sent.length, 0);
        } else {
            closing.resolve(); await clicking;
            assert.equal(sent.length, 1); assert.equal(sent[0].action, 'start_session'); assert.equal(sent[0].input_type, 'audio');
        }
    });
}

test('browser capture preparation closes the passed-trial page and waits for its preview acknowledgement', async () => {
    const events = new Map(); let controller; let closed = false; const cleanup = deferred(); const sent = [];
    const socket = { readyState: 1, send(raw) { sent.push(JSON.parse(raw)); } };
    const S = { socket, isRecording: false };
    const root = { crypto, t: key => key, addEventListener(name, fn) { events.set(name, fn); }, setTimeout, clearTimeout };
    const document = { readyState: 'complete', body: element(), documentElement: element(), createElement: element };
    vm.runInNewContext(ownerSource, { window: root, document, crypto, Set, Map });
    controller = root.createVoiceCaptureReadiness(S, async () => {});
    const child = { opener: root, closed: false, nekoBeforeWindowClose: () => cleanup.promise,
        close() { this.closed = true; closed = true; }, postMessage() {} };
    const message = data => events.get('message')({ origin: 'http://localhost:48911', source: child, data });
    root.location = { origin: 'http://localhost:48911' };
    const preview = message({ type: 'neko-voice-enrollment-prepare', operationId: 'browser-trial' });
    await new Promise(resolve => setImmediate(resolve));
    controller.controlResult({ ...sent[0], ok: true, token: 'browser-token', ttl_seconds: 60 }, socket); await preview;
    const release = message({ type: 'neko-voice-enrollment-release', operationId: 'browser-trial', token: 'browser-token' });
    await release;
    let prepared = false;
    const preparing = controller.prepareCapture().then(() => { prepared = true; });
    assert.equal(closed, false);
    cleanup.resolve(); await new Promise(resolve => setImmediate(resolve));
    assert.equal(closed, true); assert.equal(prepared, false);
    controller.controlResult({ ...sent[1], ok: true }, socket); await preparing;
    assert.equal(prepared, true); assert.equal(controller.blocked(), false);
});

function browserCaptureHarness(cleanup) {
    const events = new Map(); const timers = new Map(); let sequence = 0;
    const root = { crypto, location: { origin: 'http://localhost:48911' }, t: key => key,
        addEventListener(name, fn) { events.set(name, fn); },
        setTimeout(fn, delay) { const id = ++sequence; timers.set(id, { fn, delay }); return id; },
        clearTimeout(id) { timers.delete(id); } };
    const document = { readyState: 'complete', body: element(), documentElement: element(), createElement: element };
    vm.runInNewContext(ownerSource, { window: root, document, crypto, Set, Map });
    const controller = root.createVoiceCaptureReadiness({ socket: { readyState: 1 }, isRecording: false }, async () => {});
    const child = { opener: root, closed: false, nekoBeforeWindowClose: cleanup, close() { this.closed = true; } };
    events.get('message')({ origin: root.location.origin, source: child,
        data: { type: 'neko-voice-enrollment-opened', operationId: 'browser-page' } });
    return { controller, child, timers };
}

test('browser page cleanup failure still closes its microphone window', async () => {
    const h = browserCaptureHarness(async () => { throw new Error('cleanup_failed'); });
    await assert.rejects(h.controller.prepareCapture(), /cleanup_failed/);
    assert.equal(h.child.closed, true);
    assert.equal(h.timers.size, 0);
});

test('browser page cleanup timeout closes the page and rejects voice startup', async () => {
    const cleanup = deferred(); const h = browserCaptureHarness(() => cleanup.promise);
    const preparing = h.controller.prepareCapture();
    const rejected = assert.rejects(preparing, /voice_control_timeout/);
    const timeout = [...h.timers.values()].find(timer => timer.delay === 13000);
    assert.ok(timeout, 'waiting for a page hook must have its own deadline');
    timeout.fn(); await rejected;
    assert.equal(h.child.closed, true);
    assert.equal(h.timers.size, 0);
    cleanup.resolve();
});

for (const timeout of [false, true]) {
    test(`browser cleanup ${timeout ? 'timeout' : 'failure'} closes every page and releases the surviving preview before rejecting`, async () => {
        const events = new Map(); const timers = new Map(); const sent = []; let sequence = 0; let secondCleanup = 0;
        const socket = { readyState: 1, send(raw) { sent.push(JSON.parse(raw)); } };
        const root = { crypto, location: { origin: 'http://localhost:48911' }, t: key => key,
            addEventListener(name, fn) { events.set(name, fn); },
            setTimeout(fn, delay) { const id = ++sequence; timers.set(id, { fn, delay }); return id; },
            clearTimeout(id) { timers.delete(id); } };
        const document = { readyState: 'complete', body: element(), documentElement: element(), createElement: element };
        vm.runInNewContext(ownerSource, { window: root, document, crypto, Set, Map });
        const controller = root.createVoiceCaptureReadiness({ socket, isRecording: false }, async () => {});
        const first = { opener: root, closed: false, close() { this.closed = true; },
            nekoBeforeWindowClose: () => timeout ? new Promise(() => {}) : Promise.reject(new Error('first_cleanup_failed')) };
        const stream = trackStream();
        const second = { opener: root, closed: false, postMessage() {}, close() { this.closed = true; input.stop(stream); },
            async nekoBeforeWindowClose() { secondCleanup++; input.stop(stream); } };
        const message = (child, data) => events.get('message')({ origin: root.location.origin, source: child, data });
        await message(first, { type: 'neko-voice-enrollment-opened', operationId: 'first-page' });
        const preview = message(second, { type: 'neko-voice-enrollment-prepare', operationId: 'second-preview' });
        await new Promise(resolve => setImmediate(resolve));
        controller.controlResult({ ...sent[0], ok: true, token: 'second-token', ttl_seconds: 60 }, socket); await preview;
        let closeError;
        const closing = controller.prepareCapture().catch(error => { closeError = error; });
        await new Promise(resolve => setImmediate(resolve));
        if (timeout) {
            const deadline = [...timers.values()].find(timer => timer.delay === 13000);
            assert.ok(deadline); deadline.fn(); await new Promise(resolve => setImmediate(resolve));
        }
        try {
            assert.equal(first.closed, true);
            assert.equal(second.closed, true, 'a failing page must not skip the next microphone window');
            assert.equal(secondCleanup, 1);
            assert.equal(stream.track.readyState, 'ended');
            assert.equal(sent[1]?.event, 'preview_end');
            assert.equal(sent[1].token, 'second-token');
            assert.equal(closeError, undefined, 'report the page error after the surviving preview is released');
            controller.controlResult({ ...sent[1], ok: true }, socket); await closing;
            assert.equal(closeError.message, timeout ? 'voice_control_timeout' : 'first_cleanup_failed');
            assert.equal(controller.blocked(), false);
            assert.equal(timers.size, 0);
        } finally {
            if (sent[1]?.event === 'preview_end') controller.controlResult({ ...sent[1], ok: true }, socket);
            await closing;
        }
    });
}

for (const closeBeforeAcknowledgement of [false, true]) {
    test(`browser voice startup releases a pending preview when its page is ${closeBeforeAcknowledgement ? 'closed' : 'closing'}`, async () => {
        const events = new Map(); const timers = new Map(); const sent = []; const replies = [];
        const cleanup = deferred(); let sequence = 0;
        const socket = { readyState: 1, send(raw) { sent.push(JSON.parse(raw)); } };
        const root = { crypto, location: { origin: 'http://localhost:48911' }, t: key => key,
            addEventListener(name, fn) { events.set(name, fn); },
            setTimeout(fn, delay) { const id = ++sequence; timers.set(id, { fn, delay }); return id; },
            clearTimeout(id) { timers.delete(id); } };
        const document = { readyState: 'complete', body: element(), documentElement: element(), createElement: element };
        vm.runInNewContext(ownerSource, { window: root, document, crypto, Set, Map });
        const controller = root.createVoiceCaptureReadiness({ socket, isRecording: false }, async () => {});
        const child = { opener: root, closed: false, nekoBeforeWindowClose: () => cleanup.promise,
            close() { this.closed = true; }, postMessage(message) { replies.push(message); } };
        const preview = events.get('message')({ origin: root.location.origin, source: child,
            data: { type: 'neko-voice-enrollment-prepare', operationId: 'pending-browser-trial' } });
        await new Promise(resolve => setImmediate(resolve));
        assert.equal(sent[0].event, 'preview_begin');
        let prepared = false;
        const preparing = controller.prepareCapture().then(() => { prepared = true; });
        if (closeBeforeAcknowledgement) {
            cleanup.resolve(); await new Promise(resolve => setImmediate(resolve));
            assert.equal(child.closed, true);
        }
        controller.controlResult({ ...sent[0], ok: true, token: 'late-browser-token', ttl_seconds: 60 }, socket);
        await new Promise(resolve => setImmediate(resolve));
        try {
            assert.equal(sent[1]?.event, 'preview_end', 'the parent must release a token the closing page cannot own');
            assert.equal(sent[1].token, 'late-browser-token');
            assert.equal(replies.length, 0, 'a closing page must not receive a new trial token');
            assert.equal(prepared, false, 'voice must still wait for release acknowledgement');
            controller.controlResult({ ...sent[1], ok: true }, socket);
            await preview;
            cleanup.resolve(); await preparing;
            assert.equal(child.closed, true);
            assert.equal(controller.blocked(), false);
            assert.equal(timers.size, 0);
        } finally {
            cleanup.resolve();
        }
    });
}

test('browser voice startup releases a preview reply queued to a child that closes before receiving it', async () => {
    const events = new Map(); const timers = new Map(); const sent = []; const queued = []; let sequence = 0;
    const socket = { readyState: 1, send(raw) { sent.push(JSON.parse(raw)); } };
    const root = { crypto, location: { origin: 'http://localhost:48911' }, t: key => key,
        addEventListener(name, fn) { events.set(name, fn); },
        setTimeout(fn, delay) { const id = ++sequence; timers.set(id, { fn, delay }); return id; },
        clearTimeout(id) { timers.delete(id); } };
    const document = { readyState: 'complete', body: element(), documentElement: element(), createElement: element };
    vm.runInNewContext(ownerSource, { window: root, document, crypto, Set, Map });
    const controller = root.createVoiceCaptureReadiness({ socket, isRecording: false }, async () => {});
    const child = { opener: root, closed: false, nekoBeforeWindowClose: async () => {},
        close() { this.closed = true; }, postMessage(message) { queued.push(message); } };
    const preview = events.get('message')({ origin: root.location.origin, source: child,
        data: { type: 'neko-voice-enrollment-prepare', operationId: 'queued-browser-trial' } });
    await new Promise(resolve => setImmediate(resolve));
    controller.controlResult({ ...sent[0], ok: true, token: 'queued-browser-token', ttl_seconds: 60 }, socket);
    await preview;
    assert.equal(queued[0].token, 'queued-browser-token', 'postMessage queues delivery before the child can claim the token');
    let prepared = false;
    const preparing = controller.prepareCapture().then(() => { prepared = true; });
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(child.closed, true);
    assert.equal(sent[1]?.event, 'preview_end', 'the parent must release its closed child\'s unclaimed token');
    assert.equal(sent[1].token, 'queued-browser-token');
    assert.equal(prepared, false);
    controller.controlResult({ ...sent[1], ok: true }, socket);
    await preparing;
    assert.equal(controller.blocked(), false);
    assert.equal(timers.size, 0);
});

test('closing an input test stops capture immediately and waits for server-owned isolation release', async () => {
    const capture = deferred(); const release = deferred(); const h = harness({ captureGate: capture,
        requestRouter: async url => {
            if (url === '/resources') return { can_enroll: true, resources: {} };
            if (url === '/audio/check/isolation') return { token: 'owned-preview' };
            if (url === '/audio/check/isolation/release') return release.promise;
            throw new Error('stale trial must not upload audio');
        }
    });
    await h.controller.refreshResources();
    const testing = h.elements.get('voice-identity-test').emit('click');
    while (!h.hooks.stream()) await new Promise(resolve => setImmediate(resolve));
    const stream = h.hooks.stream(); let closed = false;
    const closing = h.controller.close().then(() => { closed = true; });
    assert.equal(stream.track.readyState, 'ended');
    await Promise.resolve(); assert.equal(closed, false);
    release.resolve({ released: true }); await closing;
    capture.resolve(); await testing;
    assert.equal(h.calls.some(call => call.url === '/audio/check'), false);
    assert.equal(h.controller.canStart(), false);
});

for (const desktop of [false, true]) {
    test(`closing waits for a trial's already pending ${desktop ? 'desktop' : 'HTTP'} isolation release`, async () => {
        const release = deferred(); let releaseCalls = 0;
        const h = harness({ requestRouter: async (url, config) => {
            if (url === '/resources') return { can_enroll: true, resources: {} };
            if (url === '/audio/check/isolation') return { token: 'trial-token' };
            if (url === '/audio/check') return { accepted: true, audio_contract: { revision: 1 } };
            if (url === '/audio/check/isolation/release') { releaseCalls++; return release.promise; }
            throw new Error('unexpected request: ' + url);
        } });
        if (desktop) h.root.nekoVoiceEnrollment = {
            prepare: async ({ operationId }) => ({ operationId, stopped: true, token: 'trial-token' }),
            release: () => { releaseCalls++; return release.promise; }
        };
        await h.controller.refreshResources();
        const testing = h.elements.get('voice-identity-test').emit('click');
        while (!releaseCalls) await new Promise(resolve => setImmediate(resolve));
        let closed = false;
        const closing = h.controller.close().then(() => { closed = true; });
        try {
            await new Promise(resolve => setImmediate(resolve));
            assert.equal(closed, false, 'clearing the local token does not confirm the pending release');
            assert.equal(releaseCalls, 1, 'closing must share the existing release');
            if (!desktop) assert.equal(h.calls.find(call => call.url === '/audio/check/isolation/release').config.keepalive, true);
        } finally {
            release.resolve({ released: true }); await testing; await closing;
        }
        assert.equal(closed, true);
    });
}

for (const desktop of [false, true]) {
    test(`closing times out a stalled ${desktop ? 'desktop' : 'HTTP'} isolation release without confirming readiness`, async () => {
        const capture = deferred(); const release = deferred();
        const h = harness({ captureGate: capture, requestRouter: async url => {
            if (url === '/resources') return { can_enroll: true, resources: {} };
            if (url === '/audio/check/isolation') return { token: 'stalled-ticket' };
            if (url === '/audio/check/isolation/release') return release.promise;
            throw new Error('a closed trial must not upload');
        } });
        if (desktop) h.root.nekoVoiceEnrollment = {
            prepare: async ({ operationId }) => ({ operationId, stopped: true, token: 'stalled-ticket' }),
            release: () => release.promise
        };
        await h.controller.refreshResources();
        const testing = h.elements.get('voice-identity-test').emit('click');
        while (!h.hooks.stream()) await new Promise(resolve => setImmediate(resolve));
        const stream = h.hooks.stream(); const timers = new Map();
        h.root.setTimeout = (fn, delay) => { const id = {}; timers.set(id, { fn, delay }); return id; };
        h.root.clearTimeout = id => timers.delete(id);
        const closing = h.controller.close();
        try {
            assert.equal(stream.track.readyState, 'ended');
            const deadline = [...timers.values()].find(timer => timer.delay === 13000);
            assert.ok(deadline, 'manual close needs a deadline even without the parent closing the page');
            deadline.fn();
            await assert.rejects(closing, /voice_control_timeout/);
            assert.equal(h.controller.canStart(), false, 'a timeout must not confirm server cleanup');
            assert.equal([...timers.values()].some(timer => timer.delay === 13000), false);
            assert.equal(h.calls.some(call => call.url === '/audio/check'), false);
        } finally {
            release.resolve({ released: true }); capture.resolve();
            await testing; await closing.catch(() => {});
        }
    });
}

test('closing times out a stalled resource cancellation and lets the window close', async () => {
    const poll = deferred(); const cancellation = deferred();
    const h = harness({ requestRouter: async url => {
        if (url === '/resources') return { can_enroll: true, resources: {} };
        if (url === '/resources/operations') return { operation_id: 'stalled-cancel' };
        if (url.endsWith('/start')) return {};
        if (url.endsWith('/cancel')) return cancellation.promise;
        if (url === '/resources/operations/stalled-cancel') return poll.promise;
        throw new Error('unexpected request: ' + url);
    } });
    await h.controller.refreshResources();
    const preparing = h.elements.get('voice-identity-prepare').emit('click');
    while (!h.calls.some(call => call.url === '/resources/operations/stalled-cancel')) await new Promise(resolve => setImmediate(resolve));
    const timers = new Map();
    h.root.setTimeout = (fn, delay) => { const id = {}; timers.set(id, { fn, delay }); return id; };
    h.root.clearTimeout = id => timers.delete(id);
    const closing = h.controller.close();
    try {
        const deadline = [...timers.values()].find(timer => timer.delay === 13000);
        assert.ok(deadline, 'resource cancellation must not block the close button indefinitely');
        deadline.fn();
        await assert.rejects(closing, /voice_control_timeout/);
        assert.equal([...timers.values()].some(timer => timer.delay === 13000), false);
        assert.equal(h.calls.find(call => call.url.endsWith('/cancel')).config.keepalive, true);
    } finally {
        cancellation.resolve({ state: 'cancelled' }); poll.resolve({ state: 'cancelled' });
        await preparing; await closing.catch(() => {});
    }
});

test('successful close clears its deadline and remains idempotent', async () => {
    const h = harness(); const timers = new Map();
    h.root.setTimeout = (fn, delay) => { const id = {}; timers.set(id, { fn, delay }); return id; };
    h.root.clearTimeout = id => timers.delete(id);
    const closing = h.controller.close();
    assert.equal([...timers.values()].filter(timer => timer.delay === 13000).length, 1);
    assert.equal(h.controller.close(), closing);
    await closing;
    assert.equal([...timers.values()].some(timer => timer.delay === 13000), false);
});

test('a shared preview acknowledgement cannot make another window release the owner ticket', async () => {
    const owner = isolationHarness();
    const observer = isolationHarness();
    const pending = owner.receive({ operationId: 'owned-trial' });
    await new Promise(resolve => setImmediate(resolve));
    const begin = owner.sent[0];
    // Electron broadcasts the same server response to each local WS proxy.
    observer.ack(begin);
    assert.equal(observer.sent.length, 0, 'a non-owner must not send preview_end');
    owner.ack(begin);
    owner.ack(begin);
    assert.equal(owner.sent.length, 1, 'same-turn duplicate delivery must not release the accepted token');
    const result = await pending;
    assert.equal(result.token, 'ticket-owned-trial');
    assert.equal(owner.controller.blocked(), true);
    assert.equal(owner.sent.length, 1);
    // Duplicate delivery after acceptance must not end an ongoing trial either.
    owner.ack(begin);
    assert.equal(owner.sent.length, 1);
    const released = owner.receive({ event: 'release', operationId: 'owned-trial', token: result.token });
    owner.ack(owner.sent[1]);
    await released;
    assert.equal(owner.controller.blocked(), false);
});

test('another window acknowledgement cannot release a different in-flight local preview', async () => {
    const h = isolationHarness();
    const pending = h.receive({ operationId: 'local-trial' });
    await new Promise(resolve => setImmediate(resolve));
    h.ack({ event: 'preview_begin', request_id: 'other-window' });
    assert.equal(h.sent.length, 1);
    assert.equal(h.controller.blocked(), true);
    h.ack(h.sent[0]);
    const result = await pending;
    const released = h.receive({ event: 'release', operationId: 'local-trial', token: result.token });
    h.ack(h.sent[1]);
    await released;
});

test('waiting feedback uses all eight locales and cannot override newer activation states', () => {
    const reasons = ['speech_too_short', 'owner_not_confirmed', 'verification_insufficient'];
    for (const language of ['en', 'ja', 'ko', 'zh-CN', 'zh-TW', 'ru', 'pt', 'es']) {
        const locale = JSON.parse(fs.readFileSync(path.join(__dirname, 'locales', language + '.json'), 'utf8'));
        const h = isolationHarness();
        h.S.isRecording = true;
        h.root.t = key => key.split('.').reduce((value, part) => value?.[part], locale) ?? key;
        const identity = { session_id: 'feedback', microphone_generation: 1, route_generation: 1, profile_revision: 1, permission_revision: 1 };
        const panel = h.document.body.children[0];
        let revision = 0;
        for (const reason of reasons) {
            const expected = locale.voiceIdentity['activationHint_' + reason];
            assert.equal(typeof expected, 'string', language + ': ' + reason);
            assert.ok(expected.length > 0);
            assert.equal(h.controller.activationStatus({ ...identity, revision: ++revision, state: 'waiting', reason }, h.S.socket), true);
            assert.equal(panel.children[1].textContent, expected);
            assert.equal(panel.children[2].hidden, true);
            assert.equal(h.controller.blocked(), false);
        }
        for (const reason of ['frame_buffered', 'unrecognized_server_reason', '__proto__']) {
            h.controller.activationStatus({ ...identity, revision: ++revision, state: 'waiting', reason }, h.S.socket);
            assert.equal(panel.children[1].textContent, locale.voiceIdentity.activation_waiting);
        }
        h.controller.activationStatus({ ...identity, revision: ++revision, state: 'active', reason: 'owner_confirmed' }, h.S.socket);
        assert.equal(panel.children[1].textContent, locale.voiceIdentity.activation_active);
        assert.equal(h.controller.activationStatus({ ...identity, revision: revision - 1, state: 'waiting', reason: reasons[0] }, h.S.socket), false);
        assert.equal(panel.children[1].textContent, locale.voiceIdentity.activation_active);
        h.controller.stopped();
        assert.equal(panel.hidden, true);
    }
});

test('lost resource start receipt still cancels its reserved ID without adopting another window operation', async () => {
    let state = 'reserved'; let accepted = false;
    const h = harness({ requestRouter: async url => {
        if (url === '/resources') return { resources: {}, operation: { operation_id: 'foreign-operation', state: 'running' } };
        if (url === '/resources/operations') return { operation_id: 'owned-id', state };
        if (url === '/resources/operations/owned-id/start') { accepted = true; state = 'running'; throw new Error('lost_receipt'); }
        if (url === '/resources/operations/owned-id/cancel') { state = 'cancelled'; return { state }; }
        throw new Error('unexpected: ' + url);
    } });
    await h.controller.refreshResources(); await h.elements.get('voice-identity-prepare').emit('click');
    assert.equal(accepted, true); assert.equal(state, 'cancelled');
    assert.equal(h.elements.get('voice-identity-resource-cancel').hidden, true);
    assert.ok(h.calls.some(call => call.url.endsWith('/owned-id/cancel') && call.config.keepalive === true));
    assert.equal(h.calls.some(call => call.url.includes('foreign-operation')), false);
});

test('unconfirmed cancellation retains its ID and retry exit without allowing a second resource start', async () => {
    let cancellations = 0;
    const h = harness({ requestRouter: async url => {
        if (url === '/resources') return { resources: {} };
        if (url === '/resources/operations') return { operation_id: 'owned-id', state: 'reserved' };
        if (url.endsWith('/start')) throw new Error('lost_receipt');
        if (url.endsWith('/cancel')) { if (++cancellations === 1) throw new Error('offline'); return { state: 'cancelled' }; }
        throw new Error('unexpected: ' + url);
    } });
    await h.controller.refreshResources(); await h.elements.get('voice-identity-prepare').emit('click');
    assert.equal(h.elements.get('voice-identity-resource-cancel').hidden, false);
    assert.equal(h.elements.get('voice-identity-prepare').disabled, true);
    await h.elements.get('voice-identity-prepare').emit('click');
    assert.equal(h.calls.filter(call => call.url === '/resources/operations').length, 1);
    await h.elements.get('voice-identity-resource-cancel').emit('click');
    assert.equal(cancellations, 2); assert.equal(h.elements.get('voice-identity-resource-cancel').hidden, true);
    assert.equal(h.elements.get('voice-identity-prepare').disabled, false);
});

test('closing a resource operation skips page snapshots after cancellation', async () => {
    const poll = deferred(); const snapshot = deferred(); let snapshots = 0; let statuses = 0;
    const h = harness({ status: async () => { statuses++; }, requestRouter: async url => {
        if (url === '/resources') return ++snapshots === 1 ? { can_enroll: true, resources: {} } : snapshot.promise;
        if (url === '/resources/operations') return { operation_id: 'closing-resource' };
        if (url.endsWith('/start')) return {};
        if (url.endsWith('/cancel')) return { state: 'cancelled' };
        if (url === '/resources/operations/closing-resource') return poll.promise;
        throw new Error('unexpected resource request: ' + url);
    } });
    await h.controller.refreshResources();
    const preparing = h.elements.get('voice-identity-prepare').emit('click');
    while (!h.calls.some(call => call.url === '/resources/operations/closing-resource')) await new Promise(resolve => setImmediate(resolve));
    let closed = false;
    const closing = h.controller.close().then(() => { closed = true; });
    try {
        await new Promise(resolve => setImmediate(resolve));
        assert.equal(closed, true, 'closing must not wait for snapshots of a disappearing page');
        assert.equal(snapshots, 1);
        assert.equal(statuses, 0);
        assert.equal(h.calls.find(call => call.url.endsWith('/cancel')).config.keepalive, true);
    } finally {
        snapshot.resolve({ can_enroll: true, resources: {} }); poll.resolve({ state: 'cancelled' });
        await closing; await preparing;
    }
});

test('pagehide cancels the known operation with keepalive even while start receipt is pending', async () => {
    const gate = deferred(); let started = false;
    const h = harness({ requestRouter: async url => {
        if (url === '/resources') return { resources: {} };
        if (url === '/resources/operations') return { operation_id: 'owned-id', state: 'reserved' };
        if (url.endsWith('/start')) { started = true; return gate.promise; }
        if (url.endsWith('/cancel')) return { state: 'cancelled' };
        throw new Error('unexpected: ' + url);
    } });
    await h.controller.refreshResources(); const pending = h.elements.get('voice-identity-prepare').emit('click');
    while (!started) await new Promise(resolve => setImmediate(resolve));
    h.events.get('pagehide')();
    await new Promise(resolve => setImmediate(resolve));
    assert.ok(h.calls.some(call => call.url.endsWith('/owned-id/cancel') && call.config.keepalive));
    gate.resolve({ state: 'cancelled' }); await pending;
    assert.equal(h.controller.canStart(), false);
});

test('a retired resource ID exits retry without falsely reporting a successful cancellation', async () => {
    let cancellations = 0;
    const h = harness({ requestRouter: async url => {
        if (url === '/resources') return { resources: {} };
        if (url === '/resources/operations') return { operation_id: 'retired-id', state: 'reserved' };
        if (url.endsWith('/start')) throw new Error('lost_receipt');
        if (url.endsWith('/cancel')) {
            if (++cancellations === 1) throw new Error('offline');
            const error = new Error('invalid_resource_operation'); error.status = 400; throw error;
        }
        throw new Error('unexpected: ' + url);
    } });
    await h.controller.refreshResources(); await h.elements.get('voice-identity-prepare').emit('click');
    await h.elements.get('voice-identity-resource-cancel').emit('click');
    assert.equal(h.elements.get('voice-identity-resource-cancel').hidden, true);
    assert.equal(h.elements.get('voice-identity-prepare').disabled, false);
    assert.equal(h.elements.get('voice-identity-resource-message').textContent, 'invalid_resource_operation');
});

test('active-owner preference rejection uses the actual localized error and restores the saved checkbox', async () => {
    const source = fs.readFileSync(path.join(__dirname, 'js/voice_identity.js'), 'utf8');
    const errorFunction = source.slice(source.indexOf('    function enrollmentErrorMessage('), source.indexOf('    function enrollmentVerification('));
    for (const language of ['en','ja','ko','zh-CN','zh-TW','ru','pt','es']) {
        const locale = JSON.parse(fs.readFileSync(path.join(__dirname, 'locales', language + '.json'), 'utf8'));
        const errorMessage = locale.voiceIdentity?.errorStopMainMicrophone;
        assert.equal(typeof errorMessage, 'string', language);
        assert.ok(errorMessage.length > 0, language);
        const format = vm.runInNewContext(errorFunction + '\nenrollmentErrorMessage', { translate: key => key.split('.').reduce((value, part) => value?.[part], locale) });
        const h = harness({ errorFormatter: format, requestRouter: async url => {
            if (url === '/resources') return { resources: {}, wake_enabled: false };
            const error = new Error('preview_owner_active'); error.status = 409; throw error;
        } });
        await h.controller.refreshResources();
        h.elements.get('voice-identity-wake-enable').checked = true;
        await h.elements.get('voice-identity-wake-enable').emit('change');
        assert.equal(h.elements.get('voice-identity-resource-message').textContent, errorMessage, language);
        assert.equal(h.elements.get('voice-identity-wake-enable').checked, false);
        assert.equal(h.stopped(), 0);
        assert.equal(h.calls.some(call => call.url.includes('/isolation')), false);
    }
});

test('an unconfirmed retry timeout fences audio and late control/status until an explicit microphone restart', async () => {
    const h=isolationHarness();h.S.isRecording=true;const actions=[];
    h.root.stopMicCapture=async()=>{actions.push('stop');h.S.isRecording=false;h.controller.reset();};
    h.root.startMicCapture=async()=>{actions.push('start');h.S.isRecording=true;};
    const identity={session_id:'retry-session',microphone_generation:1,route_generation:1,profile_revision:1,permission_revision:1,revision:1,state:'unavailable'};
    h.controller.activationStatus(identity,h.S.socket);
    const panel=h.document.body.children[0], retry=panel.children[2], restart=panel.children[3];
    const pending=retry.emit('click');
    assert.equal(h.sent[0].event,'activation_retry');
    // Preparation notifications advance the object while the same retry is pending.
    h.controller.activationStatus({...identity,permission_revision:2,revision:2,state:'preparing'},h.S.socket);
    [...h.timers.values()].find(timer=>timer.delay===45000).fn();await pending;
    assert.equal(h.controller.blocked(),true);assert.equal(retry.hidden,true);assert.equal(restart.hidden,true);assert.deepEqual(actions,[]);
    await retry.emit('click');assert.equal(h.sent.length,1);
    h.ack(h.sent[0]);assert.equal(h.controller.blocked(),true);
    assert.equal(h.controller.activationStatus({...identity,permission_revision:2,revision:99,state:'active'},h.S.socket),false);
    await restart.emit('click');assert.deepEqual(actions,[]);assert.equal(h.controller.blocked(),true);
    // Only the main microphone flow can establish a new backend route.
    h.controller.reset();
    assert.equal(h.controller.activationStatus({...identity,session_id:'new-session',revision:1,state:'waiting'},h.S.socket),true);
});

test('a confirmed activation failure keeps retry available without automatically restarting input', async () => {
    const h=isolationHarness();h.S.isRecording=true;
    h.controller.activationStatus({session_id:'known-failure',microphone_generation:1,route_generation:1,profile_revision:1,permission_revision:1,revision:1,state:'unavailable'},h.S.socket);
    const panel=h.document.body.children[0], retry=panel.children[2], restart=panel.children[3];
    const pending=retry.emit('click');h.ack(h.sent[0],{ok:false,reason:'prepare_failed'});await pending;
    assert.equal(h.controller.blocked(),false);assert.equal(retry.hidden,false);assert.equal(restart.hidden,true);assert.equal(h.S.isRecording,true);
});

test('a retired retry acknowledgement cannot change a successor microphone retry button or fence', async () => {
    const h=isolationHarness();h.S.isRecording=true;
    const identity={session_id:'old-session',microphone_generation:1,route_generation:1,profile_revision:1,permission_revision:1,revision:1,state:'unavailable'};
    h.controller.activationStatus(identity,h.S.socket);const retry=h.document.body.children[0].children[2];
    const old=retry.emit('click');h.controller.reset();
    h.controller.activationStatus({...identity,session_id:'new-session',microphone_generation:2},h.S.socket);
    const current=retry.emit('click');assert.equal(h.sent.length,2);assert.equal(retry.disabled,true);
    h.ack(h.sent[0],{ok:false,reason:'voice_session_restart_required'});await old;
    assert.equal(h.controller.blocked(),false);assert.equal(retry.disabled,true);
    h.ack(h.sent[1]);await current;assert.equal(retry.disabled,false);
});

for (const state of ['succeeded','failed']) test('resource cancellation displays committed '+state+' and refreshes the installed resource snapshot', async () => {
    const poll=deferred();let resourceQueries=0;
    const h=harness({requestRouter:async url=>{
        if(url==='/resources'){resourceQueries++;return {can_enroll:resourceQueries>1,resources:{campp:{state:resourceQueries>1?'ready':'missing'}}};}
        if(url==='/resources/operations')return {operation_id:'commit-boundary',state:'reserved'};
        if(url==='/resources/operations/commit-boundary/start')return {operation_id:'commit-boundary',state:'pending'};
        if(url==='/resources/operations/commit-boundary'){await poll.promise;return {state:'running'};}
        if(url.endsWith('/cancel'))return {operation_id:'commit-boundary',state,committed:true,reason:state==='failed'?'resource_storage_unavailable':null};
        return {};
    }});
    await h.controller.refreshResources();const downloading=h.elements.get('voice-identity-download').emit('click');
    while(!h.calls.some(call=>call.url==='/resources/operations/commit-boundary'))await new Promise(resolve=>setImmediate(resolve));
    await h.elements.get('voice-identity-resource-cancel').emit('click');poll.resolve();await downloading;
    assert.equal(resourceQueries,2);assert.match(h.elements.get('voice-identity-resource-message').textContent,new RegExp('^'+state));
    assert.doesNotMatch(h.elements.get('voice-identity-resource-message').textContent,/cancelled/);
    assert.equal(h.elements.get('voice-identity-resources').children[0].textContent,'campp: ready');assert.equal(h.controller.isPending(),false);
});

for (const completion of ['poll', 'cancel']) test('committed installation with degraded activation displays its existing eight-language reason through '+completion, async () => {
    for (const language of ['en','ja','ko','zh-CN','zh-TW','ru','pt','es']) {
        const locale=JSON.parse(fs.readFileSync(path.join(__dirname,'locales',language+'.json'),'utf8'));
        const translatedKeys=[];
        const translate=(key,fallback)=>{translatedKeys.push(key);return key.split('.').reduce((value,part)=>value?.[part],locale)??fallback;};
        const terminal={operation_id:'installed-degraded',state:'failed',reason:'runtime_degraded',committed:true,result:{installed:true}};
        const poll=deferred();let resourceQueries=0,statusQueries=0;
        const h=harness({translate,status:async()=>{statusQueries++;},requestRouter:async url=>{
            if(url==='/resources'){resourceQueries++;return {can_enroll:false,resources:{wake_model:{state:resourceQueries>1?'ready':'missing'},wake_runtime:{state:'ready'}}};}
            if(url==='/resources/operations')return {operation_id:terminal.operation_id,state:'reserved'};
            if(url==='/resources/operations/'+terminal.operation_id+'/start')return {operation_id:terminal.operation_id,state:'pending'};
            if(url==='/resources/operations/'+terminal.operation_id){if(completion==='cancel'){await poll.promise;return {state:'running'};}return terminal;}
            if(url.endsWith('/cancel'))return terminal;
            throw new Error('unexpected request: '+url);
        }});
        await h.controller.refreshResources();const downloading=h.elements.get('voice-identity-download').emit('click');
        if(completion==='cancel'){
            while(!h.calls.some(call=>call.url==='/resources/operations/'+terminal.operation_id))await new Promise(resolve=>setImmediate(resolve));
            await h.elements.get('voice-identity-resource-cancel').emit('click');poll.resolve();
        }
        await downloading;
        assert.equal(h.elements.get('voice-identity-resource-message').textContent,locale.voiceIdentity.resourceOperation_failed+' — '+locale.voiceIdentity.reasonRuntimeDegraded,language);
        assert.equal(resourceQueries,2);assert.equal(statusQueries,1);assert.equal(h.controller.isPending(),false);
        assert.equal(h.elements.get('voice-identity-resources').children[0].textContent,locale.voiceIdentity.resource_wake_model+': '+locale.voiceIdentity.resourceState_ready);
        assert.ok(translatedKeys.includes('voiceIdentity.reasonRuntimeDegraded'));
        assert.ok(!translatedKeys.includes('voiceIdentity.resourceReason_runtime_degraded'));
        assert.ok(!h.calls.some(call=>call.url.includes('/preference')));
    }
});

test('both real avatar menu entries use the desktop bridge without the main-page microphone helper and recover synchronous IPC failure', async () => {
    const popupSource=fs.readFileSync(path.join(__dirname,'avatar/avatar-ui-popup.js'),'utf8');
    const managerTemplate=fs.readFileSync(path.join(__dirname,'../templates/model_manager.html'),'utf8');
    assert.match(managerTemplate,/avatar-ui-popup\.js/);assert.doesNotMatch(managerTemplate,/microphone-input\.js/);
    let opened=0,toasts=0,directWindows=0;
    const root={crypto,screen:{width:1280,height:900},nekoVoiceEnrollment:{open({operationId}){assert.match(operationId,/^[a-f0-9-]{36}$/);opened++;if(opened%2===1)throw new Error('controlled synchronous IPC failure');return Promise.resolve({opened:true});}},open(){directWindows++;},showStatusToast(){toasts++;}};
    const document={createElement:element,getElementById:()=>element()};
    const context={window:root,document,screen:root.screen,setTimeout,clearTimeout,console};
    vm.runInNewContext(popupSource,context,{filename:path.join(__dirname,'avatar/avatar-ui-popup.js')});
    const manager={};root.AvatarPopupMixin.apply(manager,'vrm');
    const item={id:'voice-identity',action:'navigate',url:'/voice_identity'};
    for(const menu of [context.createSidePanelMenuItem(manager,'vrm',item),manager._createMenuItem(item)]){
        menu.emit('click',{stopPropagation(){}});await new Promise(resolve=>setImmediate(resolve));
        menu.emit('click',{stopPropagation(){}});await new Promise(resolve=>setImmediate(resolve));
    }
    assert.equal(opened,4);assert.equal(toasts,2);assert.equal(directWindows,0);
});

test('a failed actual stop releases only its local isolation fence', async () => {
    const h=isolationHarness(true);
    await assert.rejects(h.receive({operationId:'stop-failure'}),/stop_failed/);
    assert.equal(h.controller.blocked(),false); assert.equal(h.sent.length,0); assert.equal(h.S.isRecording,false);
});

test('a confirmed server failure permits an explicit new microphone attempt', async () => {
    const h=isolationHarness(); const pending=h.receive({operationId:'rejected'});
    await new Promise(resolve => setImmediate(resolve)); h.ack(h.sent[0],{ok:false,reason:'preview_unavailable'});
    const result = await pending; assert.equal(result.stopped,false); assert.equal(result.physicalStopped,true); assert.equal(result.reason,'preview_unavailable');
    assert.equal(result.isolationDenied, true, 'the desktop coordinator must learn that no preview ticket was granted');
    assert.equal(h.controller.blocked(),false); assert.equal(h.S.isRecording,false);
});

test('a lost begin acknowledgement is bounded and its late token is compensated', async () => {
    const h=isolationHarness(); const pending=h.receive({operationId:'late'});
    await new Promise(resolve => setImmediate(resolve)); const timeout=[...h.timers.values()].find(timer=>timer.delay===13000);
    timeout.fn(); const result = await pending; assert.equal(result.stopped,false); assert.equal(result.physicalStopped,true); assert.equal(result.reason,'voice_control_timeout');
    assert.equal(result.isolationDenied, false, 'an acknowledgement timeout cannot prove that the server rejected the preview');
    assert.equal(h.controller.blocked(),true);
    h.ack(h.sent[0]); assert.equal(h.sent[1].event,'preview_end');
    h.ack(h.sent[1]); await Promise.resolve();
    assert.equal(h.controller.blocked(),false); assert.equal(h.S.isRecording,false);
});

test('ticket expiry retires its own fence and an old timer cannot free a new operation', async () => {
    const h=isolationHarness(); const first=h.receive({operationId:'first'});
    await new Promise(resolve => setImmediate(resolve)); h.ack(h.sent[0]); await first;
    const oldExpiry=[...h.timers.values()].find(timer=>timer.delay===60000).fn;
    const released=h.receive({event:'release',operationId:'first',token:'ticket-first'});
    h.ack(h.sent[1]); await released;
    const second=h.receive({operationId:'second'}); await new Promise(resolve => setImmediate(resolve)); h.ack(h.sent[2]); await second;
    oldExpiry(); assert.equal(h.controller.blocked(),true);
    const newExpiry=[...h.timers.values()].find(timer=>timer.delay===60000).fn;
    newExpiry(); assert.equal(h.controller.blocked(),false); assert.equal(h.S.isRecording,false);
});

test('resource queries only read snapshots and a cancelled operation targets its own id', async () => {
    const gate = deferred();
    const h = harness({ requestRouter: async url => {
        if (url === '/resources') return { can_enroll: false, resources: { campp: { state: 'unchecked' }, wake_runtime: { state: 'missing' } } };
        if (url === '/resources/operations') return { operation_id: 'owned-resource', state: 'reserved' };
        if (url === '/resources/operations/owned-resource/start') return { operation_id: 'owned-resource', state: 'pending' };
        if (url === '/resources/operations/owned-resource/cancel') return { operation_id: 'owned-resource', state: 'cancelled' };
        if (url === '/resources/operations/owned-resource') { await gate.promise; return { operation_id: 'owned-resource', state: 'running' }; }
        return {};
    } });
    await h.controller.refreshResources();
    assert.deepEqual(h.calls.map(call => call.url), ['/resources']);
    const preparing = h.elements.get('voice-identity-prepare').emit('click');
    while (!h.calls.some(call => call.url === '/resources/operations/owned-resource')) await new Promise(resolve => setImmediate(resolve));
    await h.elements.get('voice-identity-resource-cancel').emit('click');
    gate.resolve(); await preparing;
    assert.ok(h.calls.some(call => call.url === '/resources/operations/owned-resource/cancel' && call.config.method === 'POST'));
    assert.equal(h.controller.canStart(), false);
});

test('an older resource snapshot cannot overwrite the newer audio contract', async () => {
    const first = deferred(); let query = 0;
    const h = harness({ requestRouter: async () => { query++; if (query === 1) return first.promise; return { can_enroll: false, audio_contract: { noise_reduction_enabled: true }, resources: { campp: { state: 'missing' } } }; } });
    const older = h.controller.refreshResources(); await h.controller.refreshResources();
    first.resolve({ can_enroll: true, audio_contract: { noise_reduction_enabled: false }, resources: { campp: { state: 'ready' } } }); await older;
    const rows = h.elements.get('voice-identity-resources').children;
    assert.equal(rows.length, 1); assert.match(rows[0].textContent, /missing/);
});

test('unsupported remote repair stays on the page with its reason and never invokes local desktop repair', async () => {
    const h = harness({ translate: (key, fallback) => key === 'voiceIdentity.resourceReason_resource_repair_unavailable' ? 'Automatic repair unsupported.' : fallback, requestRouter: async url => {
        if (url === '/resources/operations') throw new Error('resource_repair_unavailable');
        return { can_enroll: false, repair_action: 'app_repair', resources: { wake_runtime: { state: 'missing', required: true, reason: 'WAKE_WORD_RUNTIME_MISSING' } } };
    } });
    let localRepairs = 0; let url;
    h.root.location.hostname = 'remote.example';
    h.root.nekoVoiceEnrollment = { async openRepair() { localRepairs++; } };
    h.root.open = value => { url = value; };
    await h.controller.refreshResources(); await h.elements.get('voice-identity-repair').emit('click');
    assert.equal(localRepairs, 0); assert.equal(url, undefined);
    assert.equal(h.calls.filter(call => call.url === '/resources/operations').length, 1);
    assert.equal(h.elements.get('voice-identity-resource-message').textContent,
        'Automatic repair unsupported.\nwake_runtime: missing — Check or repair this resource.');
    assert.equal(h.controller.isPending(), false);
    assert.equal(h.controller.canStart(), false);
});

for (const hostname of ['localhost', 'remote.example']) {
    test(`packaged primary failures explain manual recovery without redirecting ${hostname}`, async () => {
        const help = 'Settings → About, reinstall backend, or contact the service administrator.';
        const h = harness({ translate: (key, fallback) => key === 'voiceIdentity.resourceAppRepairHelp' ? help : fallback,
            requestRouter: async url => {
                if (url === '/resources') return { can_enroll: false, resources: {
                    campp: { state: 'missing', required: true, reason: 'model_unavailable', repair_action: 'app_repair' },
                    silero: { state: 'missing', required: true, reason: 'model_unavailable', repair_action: 'app_repair' },
                } };
                if (url === '/resources/operations') return { operation_id: 'packaged-repair' };
                if (url.endsWith('/packaged-repair')) return { state: 'succeeded' };
                return {};
            } });
        h.root.location.hostname = hostname;
        h.root.open = () => assert.fail('Repair must not open documentation');
        h.root.nekoVoiceEnrollment = { openRepair: () => assert.fail('Repair must not open About automatically') };
        const dialog = h.elements.get('voice-identity-resource-complete');
        Object.assign(dialog, { open: false, showModal() { this.open = true; }, close() { this.open = false; this.emit('close'); } });
        await h.controller.refreshResources();
        await h.elements.get('voice-identity-repair').emit('click');
        const message = h.elements.get('voice-identity-resource-message').textContent;
        assert.match(message, /campp: missing/);
        assert.match(message, /silero: missing/);
        assert.equal(message.split(help).length - 1, 1);
        assert.equal(h.elements.get('voice-identity-resource-complete').classList.contains('needs-attention'), true);
        assert.equal(h.controller.canStart(), false);
        assert.equal(h.calls.filter(call => call.url === '/resources/operations').length, 1);
        h.elements.get('voice-identity-resource-complete-close').emit('click');
    });
}

test('a packaged wake-only failure does not suggest reinstalling primary voiceprint resources', async () => {
    const h = harness({ translate: (key, fallback) => key === 'voiceIdentity.resourceAppRepairHelp' ? 'primary reinstall guidance' : fallback,
        requestRouter: async url => {
            if (url === '/resources') return { can_enroll: true, wake_enabled: true, wake_configured: true, resources: {
                wake_model: { state: 'missing', required: true, repair_action: 'app_repair' },
            } };
            if (url === '/resources/operations') return { operation_id: 'wake-only' };
            if (url.endsWith('/wake-only')) return { state: 'succeeded' };
            return {};
        } });
    await h.controller.refreshResources();
    await h.elements.get('voice-identity-repair').emit('click');
    assert.match(h.elements.get('voice-identity-resource-message').textContent, /wake_model: missing/);
    assert.doesNotMatch(h.elements.get('voice-identity-resource-message').textContent, /primary reinstall guidance/);
    h.events.get('pagehide')();
});

test('idle storage changes refresh the device selector after invalidating trial proof', async () => {
    const h = harness();
    await h.controller.refreshResources();
    await h.elements.get('voice-identity-test').emit('click');
    assert.equal(h.controller.canStart(), true);
    h.storage.set('neko_selected_microphone', 'updated-device');
    h.events.get('storage')({ key: 'neko_selected_microphone' });
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(h.elements.get('voice-identity-microphone').value, 'updated-device');
    assert.equal(h.controller.canStart(), false);
});

test('storage changes invalidate the trial proof without cancelling ongoing enrollment', async () => {
    let ongoing = false; let cancelled = 0;
    const h = harness({ enrolling: () => ongoing, cancel: () => { cancelled++; } }); await h.controller.refreshResources();
    await h.elements.get('voice-identity-test').emit('click');
    assert.equal(h.controller.canStart(), true);
    const before = h.stopped();
    ongoing = true;
    h.storage.set('neko_mic_gain_db', '12');
    h.storage.set('neko_selected_microphone', 'updated-device');
    h.events.get('storage')({ key: 'neko_mic_gain_db' });
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(h.elements.get('voice-identity-gain').value, '12');
    assert.equal(h.elements.get('voice-identity-microphone').value, 'updated-device');
    ongoing = false;
    assert.equal(cancelled, 0);
    assert.equal(h.stopped(), before);
    assert.equal(h.controller.canStart(), false);
    assert.equal(h.controller.canResume(), false);
    await h.elements.get('voice-identity-test').emit('click');
    assert.equal(h.controller.canStart(), true);
    assert.equal(h.controller.canResume(), true);
});

test('device fallback during existing enrollment persistently blocks continuation', () => {
    let ongoing = true;
    const h = harness({ enrolling: () => ongoing });
    h.controller.receivedStream({ deviceId: 'fallback-device', label: 'Default microphone', fallback: true });
    assert.equal(h.controller.canResume(), false);
    assert.equal(h.root.createVoiceIdentityReadiness(h.hooks).canResume(), false);
    ongoing = false;
    const fresh = harness();
    fresh.controller.receivedStream({ deviceId: 'fallback-device', fallback: true });
    assert.equal(fresh.controller.canResume(), true);
});

test('selected device change during paused enrollment also fences continuation', () => {
    const h = harness({ enrolling: () => true });
    const device = h.elements.get('voice-identity-microphone');
    device.value = 'another-device';
    device.emit('change');
    assert.equal(h.controller.canResume(), false);
});

test('a download still running after 120 seconds is allowed to finish within the backend budget', async () => {
    let now = 0; let queries = 0;
    const h = harness({ clock: { now: () => now }, requestRouter: async url => {
        if (url === '/resources') return { resources: { wake_runtime: { state: 'ready' } } };
        if (url === '/resources/operations') return { operation_id: 'slow-download', state: 'reserved' };
        if (url.endsWith('/start')) return { state: 'pending' };
        if (url.endsWith('/slow-download')) {
            now = 130000;
            return { state: ++queries === 1 ? 'running' : 'succeeded' };
        }
        if (url.endsWith('/cancel')) throw new Error('download should not be cancelled');
        throw new Error('unexpected ' + url);
    } });
    h.root.setTimeout = callback => setTimeout(callback, 0);
    await h.controller.refreshResources();
    await h.elements.get('voice-identity-download').emit('click');
    assert.equal(queries, 2);
    assert.equal(h.calls.some(call => call.url.endsWith('/cancel')), false);
});

test('NekoUI factory controls upgrade wake checkbox and gain slider while preserving handlers and live gain readout', async () => {
    const elements = new Map();
    const events = new Map();
    const calls = [];
    const storage = new Map();
    const oldWake = element();
    oldWake.id = 'voice-identity-wake-enable';
    const labelSpan = { getAttribute: name => (name === 'data-i18n' ? 'voiceIdentity.wakeEnable' : null), textContent: '启用唤醒词' };
    let replacedLabelWith = null;
    const oldLabel = {
        parentNode: {},
        querySelector: selector => (selector === '[data-i18n]' ? labelSpan : null),
        replaceWith(node) { replacedLabelWith = node; }
    };
    oldWake.closest = selector => (selector === 'label.wake-enable-label' ? oldLabel : null);
    elements.set('voice-identity-wake-enable', oldWake);

    const upgradedWakeInput = element();
    const upgradedWakeTitle = { textContent: '启用唤醒词' };
    const upgradedWakeRoot = element();
    let checkOpts = null;
    const enhancedSliders = [];
    const root = {
        crypto,
        location: { origin: 'http://localhost:48911' },
        opener: null,
        nekoMicrophoneInput: input,
        NekoUI: {
            createCheck(opts) {
                checkOpts = opts;
                upgradedWakeInput.id = opts.id;
                upgradedWakeTitle.textContent = opts.title;
                return {
                    element: upgradedWakeRoot,
                    input: upgradedWakeInput,
                    title: upgradedWakeTitle,
                    setChecked(value) { upgradedWakeInput.checked = !!value; },
                    setDisabled(disabled) { upgradedWakeInput.disabled = !!disabled; }
                };
            },
            enhanceSlider(slider) {
                enhancedSliders.push(slider);
                slider.classList.toggle('nk-slider', true);
                return slider;
            }
        },
        addEventListener(name, fn) { events.set(name, fn); },
        removeEventListener(name, fn) { if (events.get(name) === fn) events.delete(name); },
        setTimeout,
        clearTimeout
    };
    const document = {
        documentElement: { lang: 'zh-CN' },
        getElementById(id) {
            if (!elements.has(id)) elements.set(id, element());
            return elements.get(id);
        },
        createElement: element
    };
    const hooks = {
        translate: (_, fallback) => fallback,
        render() {},
        error: error => error.message,
        enrolling: () => false,
        stream: () => null,
        async microphone() {},
        async capture() { return new ArrayBuffer(288000); },
        pause() {},
        stop() {},
        cancel() {},
        status: async () => {},
        async request(url, config) {
            calls.push({ url, config });
            if (url === '/resources') return { can_enroll: true, wake_enabled: true, resources: {} };
            return {};
        }
    };
    vm.runInNewContext(readinessSource, {
        window: root,
        document,
        navigator: { mediaDevices: { enumerateDevices: async () => [], addEventListener() {} } },
        localStorage: { getItem: key => storage.get(key), setItem: (key, value) => storage.set(key, value) },
        crypto, AbortController, Uint8Array, Date, Math, Promise
    }, { filename: path.join(__dirname, 'js/voice-identity-readiness.js') });
    const controller = root.createVoiceIdentityReadiness(hooks);
    assert.equal(replacedLabelWith, upgradedWakeRoot);
    assert.equal(checkOpts.id, 'voice-identity-wake-enable');
    assert.equal(checkOpts.titleKey, 'voiceIdentity.wakeEnable');
    assert.equal(enhancedSliders.length, 1);
    assert.equal(enhancedSliders[0], elements.get('voice-identity-gain'));
    assert.equal(elements.get('voice-identity-gain').classList.contains('nk-slider'), true);

    await controller.refreshResources();
    assert.equal(upgradedWakeInput.checked, true);
    upgradedWakeInput.checked = false;
    await upgradedWakeInput.emit('change');
    const prefCall = calls.find(call => call.url === '/resources/wake-word/preference');
    assert.ok(prefCall);
    assert.equal(JSON.parse(prefCall.config.body).enabled, false);

    elements.get('voice-identity-gain').value = '9';
    elements.get('voice-identity-gain').emit('input');
    assert.equal(elements.get('voice-identity-gain-value').textContent, '9 dB');
});

test('gain slider readout keeps uncommitted drag value across rerenders until change commits', async () => {
    const h = harness();
    await h.controller.refreshResources();
    await h.elements.get('voice-identity-test').emit('click');
    assert.equal(h.controller.canStart(), true);
    assert.equal(h.elements.get('voice-identity-gain-value').textContent, '0 dB');

    const gain = h.elements.get('voice-identity-gain');
    const readout = h.elements.get('voice-identity-gain-value');
    gain.value = '10';
    gain.emit('input');
    assert.equal(readout.textContent, '10 dB');
    assert.equal(h.storage.get('neko_mic_gain_db'), undefined, 'dragging must not persist before change');
    assert.equal(h.controller.canStart(), true, 'dragging must not invalidate an accepted trial before change');

    h.events.get('localechange')();
    assert.equal(readout.textContent, '10 dB', 'localechange rerender must preserve the live slider value');
    h.controller.controls();
    assert.equal(readout.textContent, '10 dB', 'subsequent controls() render must preserve the live slider value');
    assert.equal(h.controller.canStart(), true);

    gain.emit('change');
    assert.equal(h.storage.get('neko_mic_gain_db'), '10');
    assert.equal(readout.textContent, '10 dB');
    assert.equal(h.controller.canStart(), false, 'committing gain change invalidates the old trial proof');
});

test('resource progress panel only collapses duplicate stage messages, keeping unique help and terminal failure reasons visible', async () => {
    const startGate = deferred();
    const firstPoll = deferred();
    const secondPoll = deferred();
    const confirmRefresh = deferred();
    let pollCount = 0;
    let resourceCalls = 0;
    const h = harness({
        requestRouter: async url => {
            if (url === '/resources') {
                resourceCalls++;
                if (resourceCalls > 1) return confirmRefresh.promise;
                return { can_enroll: false, resources: { campp: { state: 'present', required: true } }, wake_enabled: false };
            }
            if (url === '/resources/operations') return { operation_id: 'msg-op' };
            if (url.endsWith('/msg-op/start')) return startGate.promise;
            if (url.endsWith('/msg-op')) {
                pollCount++;
                return pollCount === 1 ? firstPoll.promise : secondPoll.promise;
            }
            return {};
        }
    });
    const timers = new Map();
    let nextTimer = 0;
    h.root.setTimeout = (fn, delay) => { const id = ++nextTimer; timers.set(id, { fn, delay }); return id; };
    h.root.clearTimeout = id => timers.delete(id);
    const pollTimers = () => [...timers.entries()].filter(([, timer]) => timer.delay === 1000);

    await h.controller.refreshResources();
    const msg = h.elements.get('voice-identity-resource-message');
    const card = h.elements.get('voice-identity-resource-card');
    const pending = h.elements.get('voice-identity-prepare').emit('click');
    try {
        assert.equal(card.classList.contains('is-loading-resources'), true);
        assert.match(msg.textContent, /first load/i);
        assert.equal(msg.classList.contains('is-progress-duplicate'), false, 'unique prepare help must remain visible during submitting');

        startGate.resolve({});
        firstPoll.resolve({ state: 'running', progress: 0.4 });
        await new Promise(setImmediate);
        assert.match(msg.textContent, /40%/);
        assert.equal(msg.classList.contains('is-progress-duplicate'), true, 'redundant running progress duplicates the progress panel');

        const activePolls = pollTimers();
        assert.equal(activePolls.length, 1);
        const [pollId, pollTimer] = activePolls[0];
        timers.delete(pollId);
        pollTimer.fn();
        secondPoll.resolve({ state: 'failed', reason: 'network_error' });
        await new Promise(setImmediate);
        assert.equal(card.classList.contains('is-loading-resources'), true, 'still confirming while /resources refresh is in flight');
        assert.match(msg.textContent, /failed/i);
        assert.equal(msg.classList.contains('is-progress-duplicate'), false, 'terminal failure reason must remain visible while confirming');
    } finally {
        startGate.resolve({});
        firstPoll.resolve({ state: 'failed', reason: 'network_error' });
        secondPoll.resolve({ state: 'failed', reason: 'network_error' });
        for (const [id, timer] of pollTimers()) { timers.delete(id); timer.fn(); }
        confirmRefresh.resolve({ can_enroll: false, resources: { campp: { state: 'missing', required: true } }, wake_enabled: false });
        await pending;
    }
    assert.equal(card.classList.contains('is-loading-resources'), false);
    assert.equal(msg.classList.contains('is-progress-duplicate'), false);
});

test('collapsing microphone setup before trial moves guidance to Microphone settings and respects runtime-off gating', async () => {
    let allowed = true;
    const h = harness({
        enrollmentAllowed: () => allowed,
        hasProfile: () => false,
        requestRouter: async url => {
            if (url === '/resources') {
                return { can_enroll: true, resources: { campp: { state: 'ready', required: true } }, wake_enabled: false };
            }
            if (url === '/resources/operations') return { operation_id: 'guide-op' };
            if (url.endsWith('/guide-op/start')) return {};
            if (url.endsWith('/guide-op')) return { state: 'succeeded', progress: 1 };
            return {};
        }
    });
    await h.controller.refreshResources();
    const card = h.elements.get('voice-identity-resource-card');
    const settingsBtn = h.elements.get('voice-identity-input-settings');
    const testBtn = h.elements.get('voice-identity-test');
    const summary = h.elements.get('voice-identity-resource-summary');

    assert.equal(card.getAttribute('data-next-action'), 'input-test');
    assert.equal(testBtn.classList.contains('nk-nudge'), true);
    assert.equal(settingsBtn.hidden, true);
    assert.equal(settingsBtn.classList.contains('nk-nudge'), false);
    assert.match(summary.textContent, /Select your microphone/);

    h.elements.get('voice-identity-input-close').emit('click');
    assert.equal(h.elements.get('voice-identity-input-setup').hidden, true);
    assert.equal(settingsBtn.hidden, false);
    assert.equal(card.getAttribute('data-next-action'), 'input-settings');
    assert.equal(settingsBtn.classList.contains('is-guided-action'), true);
    assert.equal(settingsBtn.classList.contains('nk-btn--primary'), true);
    assert.equal(settingsBtn.classList.contains('nk-btn--secondary'), false);
    assert.equal(settingsBtn.classList.contains('nk-nudge'), true);
    assert.equal(testBtn.classList.contains('nk-nudge'), false);
    assert.doesNotMatch(summary.textContent, /below/i, 'collapsed panel must not tell the user to test below');

    settingsBtn.emit('click');
    assert.equal(h.elements.get('voice-identity-input-setup').hidden, false);
    assert.equal(card.getAttribute('data-next-action'), 'input-test');
    assert.equal(settingsBtn.classList.contains('nk-btn--secondary'), true);
    assert.equal(settingsBtn.classList.contains('nk-btn--primary'), false);
    assert.equal(settingsBtn.classList.contains('nk-nudge'), false);
    assert.equal(testBtn.classList.contains('nk-nudge'), true);

    allowed = false;
    h.controller.controls();
    assert.equal(card.getAttribute('data-next-action'), 'none', 'disabled enrollment must not guide trial test');
    assert.equal(testBtn.classList.contains('nk-nudge'), false);
    assert.equal(settingsBtn.classList.contains('nk-nudge'), false);

    h.elements.get('voice-identity-input-close').emit('click');
    assert.equal(card.getAttribute('data-next-action'), 'none', 'disabled enrollment must not guide microphone settings when collapsed');
    assert.equal(settingsBtn.classList.contains('nk-btn--primary'), false);
    assert.equal(settingsBtn.classList.contains('nk-btn--secondary'), true);
    assert.equal(settingsBtn.classList.contains('nk-nudge'), false);
});

test('NekoUI.createSelect upgrades microphone selector while syncing options, change, disabled state, locale, and focus id', async () => {
    const elements = new Map();
    const events = new Map();
    const storage = new Map();
    let lang = 'zh-CN';
    let devices = [
        { kind: 'audioinput', deviceId: 'usb-mic', label: 'USB Studio Mic' },
        { kind: 'audioinput', deviceId: 'unnamed-mic', label: '' }
    ];
    const nativeMic = element();
    nativeMic.id = 'voice-identity-microphone';
    const fieldParent = {
        children: [nativeMic],
        insertBefore(node, ref) {
            const idx = this.children.indexOf(ref);
            if (idx >= 0) this.children.splice(idx, 0, node);
            else this.children.push(node);
            node.parentNode = this;
        }
    };
    nativeMic.parentNode = fieldParent;
    nativeMic.dispatchEvent = event => { nativeMic.emit(event.type, event); return true; };
    elements.set('voice-identity-microphone', nativeMic);

    let selectOpts = null;
    const selectTrigger = element();
    let selectOptions = [];
    let selectValue = '';
    let setOptionsCalls = 0;
    const root = {
        crypto,
        location: { origin: 'http://localhost:48911' },
        opener: null,
        nekoMicrophoneInput: input,
        NekoUI: {
            createSelect(opts) {
                selectOpts = opts;
                selectOptions = opts.options.slice();
                selectValue = opts.value;
                selectTrigger.disabled = Boolean(opts.disabled);
                return {
                    element: selectTrigger,
                    getValue: () => selectValue,
                    setValue(value) { selectValue = value; },
                    setOptions(next) { setOptionsCalls++; selectOptions = next.slice(); },
                    setDisabled(disabled) { selectTrigger.disabled = Boolean(disabled); }
                };
            }
        },
        addEventListener(name, fn) { events.set(name, fn); },
        removeEventListener(name, fn) { if (events.get(name) === fn) events.delete(name); },
        setTimeout,
        clearTimeout
    };
    const document = {
        documentElement: { lang },
        getElementById(id) {
            if (!elements.has(id)) elements.set(id, element());
            return elements.get(id);
        },
        createElement: element
    };
    const hooks = {
        translate: (key, fallback, values = {}) => {
            const table = lang === 'zh-CN'
                ? { 'voiceIdentity.inputDefault': '系统默认', 'voiceIdentity.inputUnnamed': '麦克风 {{index}}', 'voiceIdentity.inputSelect': '麦克风' }
                : { 'voiceIdentity.inputDefault': 'System default', 'voiceIdentity.inputUnnamed': 'Microphone {{index}}', 'voiceIdentity.inputSelect': 'Microphone' };
            const raw = table[key] || fallback;
            return Object.entries(values).reduce((text, [name, value]) => text.replaceAll('{{' + name + '}}', String(value)), raw);
        },
        render() {},
        error: error => error.message,
        enrolling: () => false,
        stream: () => null,
        async microphone() {},
        async capture() { return new ArrayBuffer(288000); },
        pause() {},
        stop() {},
        cancel() {},
        status: async () => {},
        async request(url) {
            if (url === '/resources') return { can_enroll: true, wake_enabled: false, resources: { campp: { state: 'ready', required: true } } };
            if (url === '/resources/operations') return { operation_id: 'sel-op' };
            if (url.endsWith('/sel-op')) return { state: 'succeeded', progress: 1 };
            return {};
        }
    };
    vm.runInNewContext(readinessSource, {
        window: root,
        document,
        Event: class { constructor(type) { this.type = type; } },
        navigator: { mediaDevices: { enumerateDevices: async () => devices, addEventListener() {} } },
        localStorage: { getItem: key => storage.get(key), setItem: (key, value) => storage.set(key, value) },
        crypto, AbortController, Uint8Array, Date, Math, Promise
    }, { filename: path.join(__dirname, 'js/voice-identity-readiness.js') });

    const controller = root.createVoiceIdentityReadiness(hooks);
    assert.ok(selectOpts);
    assert.equal(selectTrigger.id, 'voice-identity-microphone', 'visible nk-select trigger owns the canonical focus/label id');
    assert.equal(nativeMic.id, 'voice-identity-microphone-native');
    assert.equal(nativeMic.classList.contains('mic-select-native'), true);
    assert.equal(nativeMic.tabIndex, -1);
    assert.equal(nativeMic.getAttribute('aria-hidden'), 'true');
    assert.equal(selectOptions[0].label, '系统默认');

    await controller.refreshResources();
    await new Promise(setImmediate);
    assert.deepEqual(JSON.parse(JSON.stringify(selectOptions)), [
        { value: '', label: '系统默认' },
        { value: 'usb-mic', label: 'USB Studio Mic' },
        { value: 'unnamed-mic', label: '麦克风 1' }
    ]);
    const callsAfterEnum = setOptionsCalls;
    controller.controls();
    assert.equal(setOptionsCalls, callsAfterEnum, 'unrelated render must not rebuild options or close an open menu');

    selectOpts.onChange('usb-mic');
    assert.equal(nativeMic.value, 'usb-mic');
    assert.equal(selectValue, 'usb-mic');
    assert.equal(selectTrigger.value, 'usb-mic');
    assert.equal(storage.get('neko_selected_microphone'), 'usb-mic');

    lang = 'en';
    events.get('localechange')();
    await new Promise(setImmediate);
    assert.deepEqual(JSON.parse(JSON.stringify(selectOptions)), [
        { value: '', label: 'System default' },
        { value: 'usb-mic', label: 'USB Studio Mic' },
        { value: 'unnamed-mic', label: 'Microphone 1' }
    ]);
    assert.equal(selectTrigger.getAttribute('aria-label'), 'Microphone');

    await elements.get('voice-identity-prepare').emit('click');
    elements.get('voice-identity-input-close').emit('click');
    selectTrigger.focused = false;
    elements.get('voice-identity-input-settings').emit('click');
    assert.equal(selectTrigger.focused, true, 'reopening microphone settings focuses the visible nk-select trigger');
});

test('syncMicSelect restores focus to trigger only when devicechange rebuilds an open focused menu', async () => {
    const elements = new Map();
    const events = new Map();
    const mediaEvents = new Map();
    const storage = new Map();
    let devices = [
        { kind: 'audioinput', deviceId: 'mic-a', label: 'Mic A' }
    ];
    const nativeMic = element();
    nativeMic.id = 'voice-identity-microphone';
    const fieldParent = {
        children: [nativeMic],
        insertBefore(node, ref) {
            const idx = this.children.indexOf(ref);
            if (idx >= 0) this.children.splice(idx, 0, node);
            else this.children.push(node);
            node.parentNode = this;
        }
    };
    nativeMic.parentNode = fieldParent;
    elements.set('voice-identity-microphone', nativeMic);

    const selectTrigger = element();
    selectTrigger.isConnected = true;
    const menuOption = {
        closest: selector => (selector === '.nk-select__menu' ? {} : null)
    };
    const otherButton = element();
    otherButton.closest = () => null;
    const document = {
        documentElement: { lang: 'en' },
        activeElement: null,
        getElementById(id) {
            if (!elements.has(id)) elements.set(id, element());
            return elements.get(id);
        },
        createElement: element
    };
    selectTrigger.focus = () => {
        selectTrigger.focused = true;
        document.activeElement = selectTrigger;
    };
    const root = {
        crypto,
        location: { origin: 'http://localhost:48911' },
        opener: null,
        nekoMicrophoneInput: input,
        NekoUI: {
            createSelect(opts) {
                selectTrigger.setAttribute('aria-expanded', 'false');
                return {
                    element: selectTrigger,
                    getValue: () => '',
                    setValue() {},
                    setOptions() {
                        // Mirror NekoUI.createSelect setOptions -> close(false) dropping active menu focus.
                        selectTrigger.setAttribute('aria-expanded', 'false');
                        if (document.activeElement === menuOption) document.activeElement = null;
                    },
                    setDisabled(disabled) { selectTrigger.disabled = Boolean(disabled); }
                };
            }
        },
        addEventListener(name, fn) { events.set(name, fn); },
        removeEventListener(name, fn) { if (events.get(name) === fn) events.delete(name); },
        setTimeout,
        clearTimeout
    };
    const hooks = {
        translate: (_, fallback) => fallback,
        render() {},
        error: error => error.message,
        enrolling: () => false,
        stream: () => null,
        async microphone() {},
        async capture() { return new ArrayBuffer(288000); },
        pause() {},
        stop() {},
        cancel() {},
        status: async () => {},
        async request(url) {
            if (url === '/resources') return { can_enroll: true, wake_enabled: false, resources: { campp: { state: 'ready', required: true } } };
            if (url === '/resources/operations') return { operation_id: 'focus-op' };
            if (url.endsWith('/focus-op')) return { state: 'succeeded', progress: 1 };
            return {};
        }
    };
    vm.runInNewContext(readinessSource, {
        window: root,
        document,
        navigator: {
            mediaDevices: {
                enumerateDevices: async () => devices,
                addEventListener(name, fn) { mediaEvents.set(name, fn); }
            }
        },
        localStorage: { getItem: key => storage.get(key), setItem: (key, value) => storage.set(key, value) },
        crypto, AbortController, Uint8Array, Date, Math, Promise
    }, { filename: path.join(__dirname, 'js/voice-identity-readiness.js') });

    const controller = root.createVoiceIdentityReadiness(hooks);
    await controller.refreshResources();
    await elements.get('voice-identity-prepare').emit('click');
    assert.equal(elements.get('voice-identity-input-setup').hidden, false);

    // (a) Focus inside open mic dropdown menu -> devicechange rebuild restores focus to trigger.
    selectTrigger.focused = false;
    selectTrigger.setAttribute('aria-expanded', 'true');
    document.activeElement = menuOption;
    devices = [
        { kind: 'audioinput', deviceId: 'mic-a', label: 'Mic A' },
        { kind: 'audioinput', deviceId: 'mic-b', label: 'Mic B' }
    ];
    await mediaEvents.get('devicechange')();
    await new Promise(setImmediate);
    assert.equal(selectTrigger.focused, true);
    assert.equal(document.activeElement, selectTrigger);

    // (b) Focus on another control -> devicechange rebuild must NOT steal focus.
    selectTrigger.focused = false;
    selectTrigger.setAttribute('aria-expanded', 'false');
    document.activeElement = otherButton;
    devices = [
        { kind: 'audioinput', deviceId: 'mic-a', label: 'Mic A' }
    ];
    await mediaEvents.get('devicechange')();
    await new Promise(setImmediate);
    assert.equal(selectTrigger.focused, false);
    assert.equal(document.activeElement, otherButton);
});

test('enrolled wake-word toggle guides wake model download with sole primary nudge until ready', async () => {
    let wakeModelState = 'missing';
    let allowed = true;
    const h = harness({
        hasProfile: () => true,
        enrollmentAllowed: () => allowed,
        requestRouter: async url => {
            if (url === '/resources') {
                return {
                    can_enroll: true,
                    wake_enabled: true,
                    wake_configured: false,
                    resources: {
                        campp: { state: 'ready', required: true },
                        silero: { state: 'ready', required: true },
                        noise_reduction: { state: 'ready', required: true },
                        wake_model: { state: wakeModelState, required: true, reason: wakeModelState === 'missing' ? 'WAKE_WORD_MODEL_MISSING' : undefined },
                        wake_runtime: { state: 'ready', required: true }
                    }
                };
            }
            return {};
        }
    });
    await h.controller.refreshResources();
    const card = h.elements.get('voice-identity-resource-card');
    const download = h.elements.get('voice-identity-download');

    assert.equal(card.getAttribute('data-next-action'), 'wake-download');
    assert.equal(download.classList.contains('nk-btn--primary'), true);
    assert.equal(download.classList.contains('nk-nudge'), true);
    assert.match(h.elements.get('voice-identity-wake-summary').textContent, /Not active yet/);

    allowed = false;
    h.controller.controls();
    assert.equal(card.getAttribute('data-next-action'), 'none');
    assert.equal(download.classList.contains('nk-nudge'), false);

    allowed = true;
    wakeModelState = 'ready';
    await h.controller.refreshResources();
    assert.equal(card.getAttribute('data-next-action'), 'none');
    assert.equal(download.classList.contains('nk-btn--primary'), false);
    assert.equal(download.classList.contains('nk-nudge'), false);
    assert.equal(h.elements.get('voice-identity-wake-download-group').hidden, true);
    assert.match(h.elements.get('voice-identity-wake-summary').textContent, /Wake-word components are ready/);
});

test('resourceFeedbackIssue promotes Check resources to primary nudge with cached can_enroll and clears after retry', async () => {
    let failRefresh = false;
    const readyPayload = {
        can_enroll: true,
        wake_enabled: false,
        wake_configured: false,
        resources: {
            campp: { state: 'ready', required: true },
            silero: { state: 'ready', required: true },
            noise_reduction: { state: 'ready', required: true },
            wake_model: { state: 'missing', required: false },
            wake_runtime: { state: 'ready', required: false }
        }
    };
    const h = harness({
        hasProfile: () => true,
        requestRouter: async (url, config) => {
            if (url === '/resources') {
                if (failRefresh) throw new Error('temporary_resource_error');
                return readyPayload;
            }
            if (url === '/resources/operations' && config && config.method === 'POST') {
                return { operation_id: 'op-retry-1' };
            }
            if (url === '/resources/operations/op-retry-1/start') {
                return { state: 'running' };
            }
            if (url === '/resources/operations/op-retry-1') {
                return { state: 'succeeded', progress: 1 };
            }
            return {};
        }
    });

    await h.controller.refreshResources();
    const card = h.elements.get('voice-identity-resource-card');
    const primarySlot = h.elements.get('voice-identity-resource-primary-slot');
    const prepare = h.elements.get('voice-identity-prepare');
    const repair = h.elements.get('voice-identity-repair');

    assert.equal(card.getAttribute('data-resource-health'), 'ready');
    assert.equal(card.getAttribute('data-next-action'), 'none');
    assert.equal(primarySlot.hidden, true);
    assert.equal(prepare.classList.contains('nk-btn--primary'), false);

    // Subsequent resource check fails while cached resources still report can_enroll=true.
    failRefresh = true;
    await assert.rejects(() => h.controller.refreshResources(), /temporary_resource_error/);
    assert.equal(card.getAttribute('data-resource-health'), 'issue');
    assert.equal(card.getAttribute('data-next-action'), 'prepare');
    assert.equal(primarySlot.hidden, false);
    assert.equal(prepare.classList.contains('nk-btn--primary'), true);
    assert.equal(prepare.classList.contains('nk-nudge'), true);
    assert.equal(repair.classList.contains('nk-btn--secondary'), true);
    assert.equal(repair.classList.contains('nk-nudge'), false);

    // Retrying Check resources succeeds and restores steady maintenance state.
    failRefresh = false;
    await prepare.emit('click');
    assert.equal(card.getAttribute('data-resource-health'), 'ready');
    assert.equal(card.getAttribute('data-next-action'), 'none');
    assert.equal(primarySlot.hidden, true);
    assert.equal(prepare.classList.contains('nk-btn--primary'), false);
    assert.equal(prepare.classList.contains('nk-nudge'), false);
});

test('moving focused resource actions into collapsed details transfers focus to details summary', async () => {
    let ready = false;
    const h = harness({
        hasProfile: () => true,
        requestRouter: async url => {
            if (url === '/resources') {
                return {
                    can_enroll: ready,
                    wake_enabled: false,
                    resources: {
                        campp: { state: ready ? 'ready' : 'unchecked', required: true },
                        silero: { state: 'ready', required: true },
                        noise_reduction: { state: 'ready', required: true },
                        wake_runtime: { state: 'ready', required: false }
                    }
                };
            }
            return {};
        }
    });
    const details = h.elements.get('voice-identity-resource-details');
    const summaryEl = { focused: false, focus() { this.focused = true; } };
    details.open = false;
    details.querySelector = sel => (sel === 'summary' ? summaryEl : null);
    const primarySlot = h.elements.get('voice-identity-resource-primary-slot');
    const maintenanceSlot = h.elements.get('voice-identity-resource-maintenance-slot');
    const actions = h.elements.get('voice-identity-resource-actions');
    const prepare = h.elements.get('voice-identity-prepare');
    primarySlot.appendChild = child => { child.parentElement = primarySlot; };
    maintenanceSlot.appendChild = child => { child.parentElement = maintenanceSlot; };
    maintenanceSlot.closest = sel => (sel === 'details' ? details : null);
    primarySlot.closest = () => null;
    actions.contains = node => node === prepare;

    await h.controller.refreshResources();
    assert.equal(actions.parentElement, primarySlot);

    ready = true;
    h.document.activeElement = prepare;
    prepare.focused = false;
    summaryEl.focused = false;
    await h.controller.refreshResources();
    assert.equal(actions.parentElement, maintenanceSlot);
    assert.equal(summaryEl.focused, true);
    assert.equal(prepare.focused, false);
});

test('managed-disabled and unchecked wake states hide download group and avoid spurious nudges', async () => {
    let payload = {
        can_enroll: true,
        wake_enabled: false,
        wake_managed: true,
        wake_configured: false,
        resources: {
            campp: { state: 'ready', required: true },
            silero: { state: 'ready', required: true },
            noise_reduction: { state: 'ready', required: true },
            wake_model: { state: 'missing', required: false, reason: 'WAKE_WORD_MODEL_MISSING' },
            wake_runtime: { state: 'ready', required: false }
        }
    };
    const h = harness({
        hasProfile: () => true,
        requestRouter: async url => (url === '/resources' ? payload : {})
    });
    await h.controller.refreshResources();
    const card = h.elements.get('voice-identity-resource-card');
    const download = h.elements.get('voice-identity-download');
    const downloadGroup = h.elements.get('voice-identity-wake-download-group');

    assert.equal(downloadGroup.hidden, true);
    assert.equal(card.getAttribute('data-next-action'), 'none');
    assert.equal(download.classList.contains('nk-btn--primary'), false);
    assert.equal(download.classList.contains('nk-nudge'), false);

    // Enabled wake word with cached unchecked model/runtime hides download group, surfaces Check resources
    // into the primary slot with sole nudge, and transfers focus from a disappearing download button.
    const primarySlot = h.elements.get('voice-identity-resource-primary-slot');
    const maintenanceSlot = h.elements.get('voice-identity-resource-maintenance-slot');
    const actions = h.elements.get('voice-identity-resource-actions');
    const prepare = h.elements.get('voice-identity-prepare');
    primarySlot.appendChild = child => { child.parentElement = primarySlot; };
    maintenanceSlot.appendChild = child => { child.parentElement = maintenanceSlot; };
    actions.parentElement = maintenanceSlot;
    downloadGroup.hidden = false;
    h.document.activeElement = download;
    prepare.focused = false;

    payload = {
        can_enroll: true,
        wake_enabled: true,
        wake_managed: false,
        wake_configured: false,
        resources: {
            campp: { state: 'ready', required: true },
            silero: { state: 'ready', required: true },
            noise_reduction: { state: 'ready', required: true },
            wake_model: { state: 'unchecked', required: true },
            wake_runtime: { state: 'unchecked', required: true }
        }
    };
    await h.controller.refreshResources();
    assert.equal(downloadGroup.hidden, true);
    assert.equal(primarySlot.hidden, false);
    assert.equal(actions.parentElement, primarySlot);
    assert.equal(card.getAttribute('data-next-action'), 'prepare');
    assert.equal(prepare.classList.contains('nk-btn--primary'), true);
    assert.equal(prepare.classList.contains('nk-nudge'), true);
    assert.equal(prepare.focused, true);
});
