// The settings read/write layer (frontend/app-shell/src/settings/app-settings-store.ts).
//
// Every row of the settings window reads and writes through it instead of touching
// window globals, so the same UI can later be fed by the desktop shell. Each key's
// write must do what the row it replaced did: these tests pin the side effects.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { foundationScript } = require('./foundation-source.cjs');
const fs = require('node:fs');
const { flatDomainScript } = require('../helpers/flat-domain-source.cjs');
const path = require('node:path');
const vm = require('node:vm');

const source = flatDomainScript('static/app/app-settings-store.js');

// A page with just enough of `window` for the store, plus a log of what got called.
function page(setup, domainScript = source) {
    const calls = [];
    const listeners = new Map();
    const timers = [];
    const window = {
        appState: {},
        addEventListener: (type, fn) => { if (!listeners.has(type)) listeners.set(type, []); listeners.get(type).push(fn); },
        dispatchEvent: (event) => { calls.push('event:' + event.type); (listeners.get(event.type) || []).forEach((fn) => fn(event)); return true; },
        saveNEKOSettings: () => { calls.push('save'); },
    };
    const log = (name) => (...args) => { calls.push(args.length ? name + ':' + JSON.stringify(args) : name); };
    if (setup) setup(window, log, calls);
    const sandbox = {
        window,
        CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init && init.detail; } },
        setTimeout: (fn) => { timers.push(fn); return timers.length; },
        clearTimeout: (id) => { timers[id - 1] = null; },
        AbortController,
        fetch: (...args) => window.fetch(...args),
    };
    if (window.localStorage) {
        sandbox.localStorage = window.localStorage;
    }
    vm.runInNewContext(domainScript, sandbox);
    return {
        window, calls, store: window.NekoSettingsStore,
        runTimers: () => { timers.splice(0).forEach((fn) => { if (fn) fn(); }); },
        fire: (type) => window.dispatchEvent({ type }),
    };
}

// A backend that answers by path; every request is logged as "METHOD path body".
function backend(routes) {
    const requests = [];
    const fetch = (url, options = {}) => {
        const method = options.method || 'GET';
        requests.push(method + ' ' + url + (options.body ? ' ' + options.body : ''));
        const answer = routes[method + ' ' + url];
        if (!answer) return Promise.resolve({ ok: false, status: 404, json: () => Promise.resolve({}) });
        const [status, body] = answer;
        return Promise.resolve({ ok: status >= 200 && status < 300, status, json: () => Promise.resolve(body) });
    };
    return { fetch, requests };
}

// Values come back from another realm (the vm): compare them as plain data.
const plain = (value) => JSON.parse(JSON.stringify(value));

test('a plain switch is written to the page, saved, and announced', async () => {
    const p = page();
    const seen = [];
    p.store.subscribe((detail) => seen.push(detail));
    const result = await p.store.set('mergeMessagesEnabled', true);
    assert.deepEqual(plain(result), { ok: true });
    assert.equal(p.window.mergeMessagesEnabled, true);
    assert.equal(p.window.appState.mergeMessagesEnabled, true);
    assert.equal(p.store.get('mergeMessagesEnabled'), true);
    assert.deepEqual(p.calls, ['save', 'event:neko:settings-changed']);
    assert.deepEqual(seen.map((d) => [d.key, d.value, d.ok]), [['mergeMessagesEnabled', true, true]]);
});

test('a write that could not be saved is reported as failed', async () => {
    // The page is not ready yet (no saveNEKOSettings): the value only changed in memory.
    const p = page((window) => { delete window.saveNEKOSettings; });
    assert.deepEqual(plain(await p.store.set('mergeMessagesEnabled', true)), { ok: false });
});

test('defaults match the page: masking and visit voice are on until switched off', () => {
    const p = page();
    assert.equal(p.store.get('captureSelfUiMaskEnabled'), true);
    assert.equal(p.store.get('visitVoiceEnabled'), true);
    assert.equal(p.store.get('visitEnabled'), false);
    assert.equal(p.store.get('mergeMessagesEnabled'), false);
    assert.equal(p.store.get('focusCognitionEnabled'), true);
    assert.equal(p.store.get('autoMemoryRecallEnabled'), true);
    assert.equal(p.store.get('slopFilterEnabled'), true);
});

test('the words beside her head are on until switched off, and the switch tells her page', async () => {
    const p = page();
    assert.equal(p.store.get('avatarBubbleTextEnabled'), true);
    await p.store.set('avatarBubbleTextEnabled', false);
    assert.equal(p.window.avatarBubbleTextEnabled, false);
    assert.equal(p.window.appState.avatarBubbleTextEnabled, false);
    assert.deepEqual(p.calls, ['save', 'event:neko-avatar-bubble-text-setting-changed', 'event:neko:settings-changed']);
});

test('"allow interrupt" is stored as the opposite flag', async () => {
    const p = page((window) => { window.focusModeEnabled = true; });
    assert.equal(p.store.get('allowInterrupt'), false);
    await p.store.set('allowInterrupt', true);
    assert.equal(p.window.focusModeEnabled, false);
    assert.equal(p.window.appState.focusModeEnabled, false);
});

test('turning proactive chat on re-arms the schedule and the screen stream, off stops the schedule', async () => {
    const p = page((window, log) => {
        window.resetProactiveChatBackoff = log('reset');
        window.acquireProactiveVisionAfterUserEnable = log('acquire');
        window.stopProactiveChatSchedule = log('stop');
    });
    await p.store.set('proactiveChatEnabled', true);
    assert.deepEqual(p.calls.slice(0, 3), ['save', 'reset', 'acquire']);
    p.calls.length = 0;
    await p.store.set('proactiveChatEnabled', false);
    assert.deepEqual(p.calls.slice(0, 2), ['save', 'stop']);
});

test('screen watch and privacy mode are one value seen from both sides', async () => {
    const p = page((window, log) => {
        window.proactiveChatEnabled = false;
        window.releaseProactiveVisionStream = log('release');
        window.stopProactiveChatSchedule = log('stop');
        window.stopProactiveVisionDuringSpeech = log('stop-speech-vision');
        window.acquireProactiveVisionAfterUserEnable = log('acquire');
        window.resetProactiveChatBackoff = log('reset');
    });
    await p.store.set('privacyMode', true);
    assert.equal(p.window.proactiveVisionEnabled, false);
    assert.equal(p.store.get('proactiveVisionEnabled'), false);
    assert.equal(p.store.get('privacyMode'), true);
    // Proactive chat is off too, so nothing needs the schedule any more.
    assert.deepEqual(p.calls.slice(0, 4), ['save', 'release', 'stop', 'stop-speech-vision']);
    p.calls.length = 0;
    await p.store.set('proactiveVisionEnabled', true);
    assert.deepEqual(p.calls.slice(0, 3), ['save', 'acquire', 'reset']);
});

test('a topic that is switched on re-arms the schedule only while proactive chat is on', async () => {
    const p = page((window, log) => { window.resetProactiveChatBackoff = log('reset'); window.proactiveChatEnabled = false; });
    await p.store.set('proactiveNewsChatEnabled', true);
    assert.equal(p.calls.includes('reset'), false);
    p.window.proactiveChatEnabled = true;
    await p.store.set('proactiveMusicEnabled', true);
    assert.equal(p.calls.includes('reset'), true);
});

test('render quality reloads the model once, after the changes stop', async () => {
    const p = page();
    p.store.bindManager({ _onQualityChange: (quality) => p.calls.push('manager:' + quality) });
    await p.store.set('renderQuality', 'low');
    await p.store.set('renderQuality', 'high');
    assert.equal(p.calls.filter((c) => c === 'event:neko-render-quality-changed').length, 0);
    p.runTimers();
    assert.equal(p.calls.filter((c) => c === 'event:neko-render-quality-changed').length, 1);
    assert.deepEqual(p.calls.filter((c) => c.startsWith('manager:')), ['manager:high']);
});

test('frame rate is announced before it is saved', async () => {
    // The event drops the temporary frame rate of a visit; saving first would store that one.
    const p = page();
    await p.store.set('targetFrameRate', 45);
    assert.deepEqual(p.calls.slice(0, 2), ['event:neko-frame-rate-changed', 'save']);
    assert.equal(p.window.targetFrameRate, 45);
});

test('mouse tracking goes through the avatar manager when one is bound', async () => {
    const p = page();
    p.store.bindManager({
        _getMouseTrackingState: () => false,
        _onMouseTrackingToggle: (enabled) => p.calls.push('toggle:' + enabled),
    });
    assert.equal(p.store.get('mouseTrackingEnabled'), false);
    await p.store.set('mouseTrackingEnabled', true);
    assert.deepEqual(p.calls.slice(0, 2), ['toggle:true', 'save']);
});

test('the hover fade is only announced when it is switched off', async () => {
    const p = page();
    await p.store.set('lockedHoverFadeEnabled', true);
    assert.equal(p.calls.includes('event:neko-locked-hover-fade-changed'), false);
    await p.store.set('lockedHoverFadeEnabled', false);
    assert.equal(p.calls.includes('event:neko-locked-hover-fade-changed'), true);
});

test('a feature the page does not have is unavailable and cannot be written', async () => {
    const p = page();
    assert.equal(p.store.isAvailable('gravityCatEnabled'), false);
    assert.deepEqual(plain(await p.store.set('gravityCatEnabled', true)), { ok: false });
    assert.equal(p.store.isAvailable('no-such-key'), false);
    assert.equal(p.store.get('no-such-key'), undefined);
    assert.deepEqual(plain(await p.store.set('no-such-key', 1)), { ok: false });
});

test('independent speech recognition is left alone on a line that cannot use it', async () => {
    const p = page((window, log) => {
        window.appState.coreApiSupportsIndependentAsr = false;
        window.appState.independentAsrEnabled = true;
        window.persistVoiceSettingChange = log('persist');
    });
    assert.deepEqual(plain(await p.store.set('independentAsrEnabled', false)), { ok: false });
    assert.equal(p.window.appState.independentAsrEnabled, true);
    assert.equal(p.calls.includes('persist'), false);
});

test('changing speech recognition during a call records which route the call is on', async () => {
    const p = page((window, log) => {
        Object.assign(window.appState, { voiceChatActive: true, independentAsrActive: true, independentAsrEnabled: true });
        window.markVoiceSettingsPending = log('pending');
        window.persistVoiceSettingChange = log('persist');
    });
    assert.deepEqual(plain(await p.store.set('independentAsrEnabled', false)), { ok: true });
    assert.deepEqual(p.calls.slice(0, 2), ['pending:[true]', 'persist']);
    assert.equal(p.window.appState.independentAsrEnabled, false);
});

test('the speech recognition card reads its state from one place, and cannot write it', async () => {
    const p = page((window) => {
        Object.assign(window.appState, {
            coreApiSupportsIndependentAsr: true, asrSlotActive: true, asrSlotAvailability: 'planned',
            voiceChatActive: true, voiceSettingsPendingUntilEpoch: 3, voiceInputLifecycleState: 'blocked', localAsrAvailable: true,
        });
    });
    assert.deepEqual(plain(p.store.get('asrState')), {
        supported: true, slotActive: true, slotUnavailable: true, callActive: true,
        pendingNextCall: true, blockedThisCall: true, localAsrAvailable: true,
    });
    assert.deepEqual(plain(await p.store.set('asrState', {})), { ok: false });
});

test('volumes are clamped and go through the playback channels', async () => {
    const p = page((window, log, calls) => {
        let level = 100; let mute = false;
        window.appVolume = { voice: {
            max: 200, get: () => level, isMuted: () => mute,
            preview: (v) => calls.push('preview:' + v), commit: (v) => { level = v; calls.push('commit:' + v); },
            setMuted: (m) => { mute = m; },
        } };
    });
    p.store.preview('speakerVolume', 250);
    await p.store.set('speakerVolume', 250);
    assert.deepEqual(p.calls.slice(0, 2), ['preview:200', 'commit:200']);
    assert.equal(p.store.get('speakerVolume'), 200);
    await p.store.set('speakerMuted', true);
    assert.equal(p.store.get('speakerMuted'), true);
    assert.equal(p.store.isAvailable('sfxVolume'), false);
});

test('subtitle switches update the subtitle module, the desktop bridge and the saved settings', async () => {
    const p = page((window, log, calls) => {
        const settings = { subtitleEnabled: false, userLanguage: 'zh', subtitleFontSize: 26, subtitleOpacity: 95, subtitleColorScheme: 'default', subtitleDanmakuMode: false };
        window.nekoSubtitleShared = { getSettings: () => settings, updateSettings: (patch) => { Object.assign(settings, patch); calls.push('subtitle:' + JSON.stringify(patch)); } };
        window.subtitleBridge = { setSubtitleEnabled: log('bridge-enabled'), setUserLanguage: log('bridge-language') };
    });
    await p.store.set('subtitleEnabled', true);
    assert.deepEqual(p.calls.slice(0, 3), ['subtitle:{"subtitleEnabled":true}', 'bridge-enabled:[true]', 'save']);
    p.calls.length = 0;
    await p.store.set('subtitleFontSize', '34');
    // Looks are kept by the subtitle module itself: no save through the conversation settings.
    assert.deepEqual(p.calls.slice(0, 1), ['subtitle:{"subtitleFontSize":34}']);
    assert.equal(p.calls.includes('save'), false);
    assert.equal(p.store.get('subtitleFontSize'), 34);
});

test('muting speech prefers the interface that does not reset the page', async () => {
    const api = backend({ 'POST /api/config/tts_mute': [200, { success: true, muted: true }] });
    const p = page((window) => { window.fetch = api.fetch; });
    assert.deepEqual(plain(await p.store.set('disableTts', true)), { ok: true });
    assert.deepEqual(api.requests, ['POST /api/config/tts_mute {"muted":true}']);
    assert.equal(p.store.get('disableTts'), true);
});

test('muting speech falls back to the whole-config interface only when the new one is missing', async () => {
    const missing = backend({ 'POST /api/config/core_api': [200, { success: true }] });
    const old = page((window) => { window.fetch = missing.fetch; });
    assert.deepEqual(plain(await old.store.set('disableTts', true)), { ok: true });
    assert.deepEqual(missing.requests, ['POST /api/config/tts_mute {"muted":true}', 'POST /api/config/core_api {"disableTts":true}']);

    // Refused for another reason (bad request, could not save): do not go round it.
    const refused = backend({ 'POST /api/config/tts_mute': [400, { success: false, error_code: 'invalid_body' }] });
    const p = page((window) => { window.fetch = refused.fetch; });
    assert.deepEqual(plain(await p.store.set('disableTts', true)), { ok: false });
    assert.deepEqual(refused.requests, ['POST /api/config/tts_mute {"muted":true}']);
});

test('autostart follows what the desktop shell answers', async () => {
    const status = { ok: true, supported: true, enabled: false };
    const p = page((window) => {
        window.nekoAutostartProvider = {
            getStatus: () => Promise.resolve(status), getCachedStatus: () => status,
            enable: () => { status.enabled = true; return Promise.resolve(status); },
            disable: () => Promise.resolve({ ok: false, supported: true, enabled: true }),
        };
    });
    assert.equal(p.store.settlesLater('autostartEnabled'), true);
    assert.equal(p.store.get('autostartSupported'), true);
    assert.deepEqual(plain(await p.store.set('autostartEnabled', true)), { ok: true });
    assert.equal(p.store.get('autostartEnabled'), true);
    // The shell refused to switch it off: the write failed and the value stays.
    assert.deepEqual(plain(await p.store.set('autostartEnabled', false)), { ok: false });
    assert.equal(p.store.get('autostartEnabled'), true);
});

test('in a browser autostart is known to be unsupported', () => {
    const p = page((window) => {
        const status = { ok: true, supported: false, enabled: false };
        window.nekoAutostartProvider = { getStatus: () => Promise.resolve(status), getCachedStatus: () => status, enable: () => Promise.resolve(status) };
    });
    assert.equal(p.store.get('autostartSupported'), false);
    assert.equal(p.store.get('autostartEnabled'), false);
});

test('the full snapshot asks the backend for what the page cannot know', async () => {
    const api = backend({
        'GET /api/config/core_api': [200, { disableTts: true, supportsIndependentAsr: false }],
        'GET /api/memory/review_config': [200, { enabled: true }],
        'GET /api/memory/powerful_memory_config': [503, { code: 'invalid_memory_setting' }],
    });
    const p = page((window) => { window.fetch = api.fetch; window.proactiveChatInterval = 40; });
    const snapshot = await p.store.read();
    assert.equal(snapshot.provider, 'page');
    assert.equal(snapshot.available, true);
    assert.equal(snapshot.proactiveChatInterval, 40);
    assert.equal(snapshot.disableTts, true);
    assert.equal(snapshot.memoryAutoReview, true);
    assert.equal(snapshot.memoryStrong, null);
    assert.equal(snapshot.asrState.supported, false);
    assert.equal(p.store.get('disableTts'), true);
});

test('the full snapshot fills in every speech recognition field from the backend answer', async () => {
    // A page without the shared capability refresh: the answer itself must carry local ASR and the ASR slot.
    const api = backend({
        'GET /api/config/core_api': [200, {
            supportsIndependentAsr: true, localAsrAvailable: true,
            asrSlotActive: true, asrSlotProvider: 'x', asrSlotAvailability: 'planned',
        }],
    });
    const p = page((window) => {
        window.fetch = api.fetch;
        Object.assign(window.appState, { coreApiSupportsIndependentAsr: null, localAsrAvailable: null, asrSlotActive: null });
    });
    const snapshot = await p.store.read();
    assert.equal(snapshot.asrState.supported, true);
    assert.equal(snapshot.asrState.localAsrAvailable, true);
    assert.equal(snapshot.asrState.slotActive, true);
    assert.equal(snapshot.asrState.slotUnavailable, true);
    assert.equal(p.window.appState.asrSlotProvider, 'x');
});

test('the full snapshot forces the shared capability refresh when the page has one', async () => {
    const api = backend({ 'GET /api/config/core_api': [200, { disableTts: false, supportsIndependentAsr: false }] });
    const forced = [];
    const p = page((window) => {
        window.fetch = api.fetch;
        window.refreshCoreApiCapability = (options) => {
            forced.push(plain(options));
            Object.assign(window.appState, { coreApiSupportsIndependentAsr: true, localAsrAvailable: true, asrSlotActive: false });
            return Promise.resolve({ supportsIndependentAsr: true });
        };
    });
    const snapshot = await p.store.read();
    assert.deepEqual(forced, [{ force: true }]);
    // The shared refresh owns these fields; the answer read here for disableTts does not overwrite them.
    assert.equal(snapshot.asrState.supported, true);
    assert.equal(snapshot.asrState.localAsrAvailable, true);
    assert.equal(snapshot.disableTts, false);
});

test('the avatar kind is a read-only key taken from the page config', async () => {
    const kinds = [
        [{ model_type: 'live2d' }, 'live2d'],
        [{ model_type: 'vrm' }, 'vrm'],
        [{ model_type: 'live3d', live3d_sub_type: 'mmd' }, 'mmd'],
        [{ model_type: 'live3d', live3d_sub_type: 'vrm' }, 'vrm'],
        [{ model_type: 'pngtuber' }, undefined],
        [null, undefined],
    ];
    for (const [config, expected] of kinds) {
        const p = page((window) => { if (config) window.lanlan_config = config; });
        assert.equal(p.store.get('avatarKind'), expected, JSON.stringify(config));
        assert.equal(p.store.isAvailable('avatarKind'), expected !== undefined);
    }
    const p = page((window) => { window.lanlan_config = { model_type: 'vrm' }; });
    assert.deepEqual(plain(await p.store.set('avatarKind', 'live2d')), { ok: false });
    assert.equal(p.window.lanlan_config.model_type, 'vrm');
});

function presenceRuntime(window) {
    window.lanlan_config = { model_type: 'live2d' };
    window.NekoPresence = { apply() {} };
    window.NekoLive2DPresenceMotion = { create() {} };
    window.NekoEveryday = { create() {} };
    window.NekoFaceBridge = { presenceReady: true };
}

test('Live2D presence follows the available runtime, independently of mouse tracking and clicks', async () => {
    const key = 'live2dPresenceEnabled';
    const p = page();
    assert.equal(p.store.get(key), true);
    assert.equal(p.store.isAvailable(key), false);
    presenceRuntime(p.window);
    for (const module of ['NekoPresence', 'NekoLive2DPresenceMotion', 'NekoEveryday', 'NekoFaceBridge']) {
        const current = p.window[module];
        delete p.window[module];
        assert.equal(p.store.isAvailable(key), false, module);
        p.window[module] = current;
    }
    p.window.mouseTrackingEnabled = false;
    p.window.modelClickShakeEnabled = false;
    assert.equal(p.store.isAvailable(key), true);
    assert.equal((await p.store.set(key, false)).ok, true);
    assert.equal(p.store.get(key), false); // this page has no localStorage
    assert.equal((await p.store.set(key, true)).ok, true);
    assert.equal(p.store.get('mouseTrackingEnabled'), false);
    assert.equal(p.store.get('modelClickShakeEnabled'), false);
    const seen = [];
    p.store.subscribe(detail => seen.push([detail.key, detail.value]));
    p.window.lanlan_config.model_type = 'vrm';
    p.fire('vrm-model-loaded');
    assert.equal(p.store.isAvailable(key), false);
    assert.deepEqual(seen, [['avatarKind', 'vrm']]);
    assert.equal((await p.store.set(key, false)).ok, false);
    assert.equal(p.store.get(key), true);
    assert.ok(!p.calls.includes('save'));
});

test('presence availability follows the mounted model without resetting the saved choice', async () => {
    const key = 'live2dPresenceEnabled';
    const p = page(presenceRuntime);
    assert.equal((await p.store.set(key, false)).ok, true);
    let ready = false;
    p.window.NekoFaceBridge = { get presenceReady() { return ready; } };
    const updates = [];
    p.store.subscribe(change => {
        if (change.key === key && change.external) updates.push([p.store.isAvailable(key), change.value]);
    });
    p.store.notifyExternalChange(key);
    assert.equal((await p.store.set(key, true)).ok, false);
    for (const invalid of [undefined, 1, 'true']) {
        ready = invalid;
        assert.equal(p.store.isAvailable(key), false);
    }
    ready = true;
    p.store.notifyExternalChange(key);
    assert.deepEqual(updates, [[false, false], [true, false]]);
    assert.equal(p.store.get(key), false);
    assert.equal((await p.store.set(key, true)).ok, true);
});

test('presence is immediate, persists locally and observes other pages without a server write', async () => {
    const key = 'live2dPresenceEnabled';
    const data = new Map();
    const setup = window => {
        presenceRuntime(window);
        window.localStorage = { getItem: k => data.get(k) ?? null, setItem: (k, v) => data.set(k, v) };
    };
    const a = page(setup), b = page(setup);
    const pending = a.store.set(key, false);
    assert.equal(a.store.get(key), false);
    assert.equal((await pending).ok, true);
    assert.deepEqual([...data], [['neko.live2d.presence.enabled', '0']]);
    assert.equal(page(setup).store.get(key), false);
    const seen = [];
    b.store.subscribe(detail => seen.push([detail.key, detail.value, detail.external]));
    b.window.dispatchEvent({ type: 'storage', key: 'neko.live2d.presence.enabled' });
    assert.equal(b.store.get(key), false);
    b.window.dispatchEvent({ type: 'storage', key: 'unrelated' });
    data.clear();
    b.window.dispatchEvent({ type: 'storage', key: null });
    assert.equal(b.store.get(key), true);
    assert.deepEqual(seen, [[key, false, true], [key, true, true]]);
    assert.ok(!a.calls.includes('save') && !b.calls.includes('save'));
});

test('the visit switches are available only once the visit module has found visiting released', () => {
    let released = false;
    const p = page((window) => {
        window.nekoVisitSettings = { isReleased: () => released };
    });
    const bare = page();
    assert.equal(bare.store.isAvailable('visitEnabled'), false);
    assert.equal(p.store.isAvailable('visitEnabled'), false);
    assert.equal(p.store.isAvailable('visitVoiceEnabled'), false);
    const seen = [];
    p.store.subscribe((detail) => seen.push(detail.key));
    released = true;
    p.fire('neko-visit-availability-changed');
    assert.equal(p.store.isAvailable('visitEnabled'), true);
    assert.equal(p.store.isAvailable('visitVoiceEnabled'), true);
    assert.deepEqual(seen, ['visitEnabled', 'visitVoiceEnabled']);
});

test('values changed by other modules reach the listeners as one kind of event', () => {
    const p = page();
    const seen = [];
    p.store.subscribe((detail) => seen.push([detail.key, detail.external]));
    p.fire('neko:widget-mode-state-changed');
    p.fire('neko:conversation-settings-hydrated');
    assert.deepEqual(seen, [['edgePeekEnabled', true], ['edgePeekStealthEnabled', true], [null, true]]);
});

test('another source of values can be swapped in, and the interface stays the same', async () => {
    const p = page();
    const values = { mergeMessagesEnabled: false };
    const seen = [];
    p.store.subscribe((detail) => seen.push(detail.key));
    p.store.use({
        name: 'shell',
        keys: () => Object.keys(values), has: (key) => key in values, isAvailable: (key) => key in values,
        settlesLater: () => true,
        get: (key) => values[key],
        set: (key, value) => { values[key] = value; return Promise.resolve(true); },
        read: () => Promise.resolve(Object.assign({ provider: 'shell' }, values)),
    });
    assert.equal(p.store.provider, 'shell');
    assert.equal(p.store.settlesLater('mergeMessagesEnabled'), true);
    assert.deepEqual(plain(await p.store.set('mergeMessagesEnabled', true)), { ok: true });
    assert.equal(p.store.get('mergeMessagesEnabled'), true);
    // The page's own globals are not touched by a write that went to the other source.
    assert.equal(p.window.mergeMessagesEnabled, undefined);
    assert.deepEqual(seen, [null, 'mergeMessagesEnabled']);
    assert.equal((await p.store.read()).provider, 'shell');
});

// Things that are not "change one value": reset the model, log in, save a set of hotkeys, restart.
// Only a source that offers them can do them; the page's own source offers none.
test('the page itself has no actions to run', async () => {
    const p = page();
    assert.equal(p.store.canRun('app.restart'), false);
    assert.deepEqual(plain(await p.store.run('app.restart')), { ok: false });
});

test('an action goes to the source that offers it, and every kind of answer comes back as { ok }', async () => {
    const p = page();
    const ran = [];
    const answers = {
        yes: () => true,
        no: () => false,
        later: () => Promise.resolve(true),
        refused: () => Promise.resolve({ ok: false, error: 'clash with F' }),
        detailed: () => ({ enabled: true }),
        throws: () => { throw new Error('boom'); },
        rejects: () => Promise.reject(new Error('boom')),
    };
    p.store.use({
        name: 'shell',
        keys: () => [], has: () => false, isAvailable: () => false, get: () => undefined,
        set: () => Promise.resolve(false), read: () => Promise.resolve({}),
        canRun: (action) => action in answers && action !== 'no',
        run: (action, payload) => { ran.push([action, payload]); return answers[action](); },
    });
    assert.equal(p.store.canRun('yes'), true);
    assert.equal(p.store.canRun('no'), false);
    assert.equal(p.store.canRun('unknown'), false);
    assert.deepEqual(plain(await p.store.run('yes', { section: 'hotkeys' })), { ok: true });
    assert.deepEqual(plain(await p.store.run('no')), { ok: false });
    assert.deepEqual(plain(await p.store.run('later')), { ok: true });
    // What the action itself has to say (which key clashes, the new state) comes along.
    assert.deepEqual(plain(await p.store.run('refused')), { ok: false, error: 'clash with F' });
    assert.deepEqual(plain(await p.store.run('detailed')), { enabled: true, ok: true });
    assert.deepEqual(plain(await p.store.run('throws')), { ok: false });
    assert.deepEqual(plain(await p.store.run('rejects')), { ok: false });
    assert.deepEqual(plain(ran[0]), ['yes', { section: 'hotkeys' }]);
    // Back on the page's own source the actions are gone again.
    p.store.use(null);
    assert.equal(p.store.canRun('yes'), false);
});

// One-off messages from the source (a custom address that cannot be reached after the ports were
// saved, a restart that did not happen). They are not the value of any key: whoever listens gets them.
test('a notice from the source reaches the listeners, and only while they listen', () => {
    const p = page();
    const heard = [];
    const stop = p.store.onNotice((notice) => heard.push(notice.type));
    const other = [];
    p.store.onNotice((notice) => other.push(plain(notice)));
    p.store.notifyNotice({ type: 'portProbeFailed', url: 'http://10.0.0.2:48911/', error: 'timeout' });
    assert.deepEqual(heard, ['portProbeFailed']);
    assert.deepEqual(other, [{ type: 'portProbeFailed', url: 'http://10.0.0.2:48911/', error: 'timeout' }]);
    stop();
    p.store.notifyNotice({ type: 'restartFailed' });
    assert.deepEqual(heard, ['portProbeFailed']);
    assert.equal(other.length, 2);
});

test('a notice without a type is dropped, and a listener that throws does not stop the others', () => {
    const p = page();
    const heard = [];
    p.store.onNotice(() => { throw new Error('boom'); });
    p.store.onNotice((notice) => heard.push(notice.type));
    p.store.notifyNotice(null);
    p.store.notifyNotice('restartFailed');
    p.store.notifyNotice({ url: 'http://x/' });
    assert.deepEqual(heard, []);
    p.store.notifyNotice({ type: 'restartFailed' });
    assert.deepEqual(heard, ['restartFailed']);
    // Something that is not a function cannot listen; asking to stop it is harmless.
    assert.doesNotThrow(() => p.store.onNotice(null)());
});

// ── 1B-B1a: screenshotLocalSave, monotonic per-key seq optimistic lock, hydration barrier, shims ──

test('screenshotLocalSave starts unavailable until /api/screenshot/available confirms loopback, writes via POST, and hides on 403', async () => {
    const storage = new Map();
    const storageWrites = [];
    const requests = [];
    let availableAnswer = { available: true, enabled: false };
    let postAnswer = [200, { success: true, enabled: true }];
    const sandboxEvents = [];

    const p = page((window) => {
        window.localStorage = {
            getItem: (k) => (storage.has(k) ? storage.get(k) : null),
            setItem: (k, v) => {
                storageWrites.push({ key: k, value: String(v) });
                storage.set(k, String(v));
            },
            removeItem: (k) => { storage.delete(k); },
        };
        window.fetch = (url, options = {}) => {
            const method = options.method || 'GET';
            requests.push(method + ' ' + url + (options.body ? ' ' + options.body : ''));
            if (url === '/api/screenshot/available') {
                return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(availableAnswer) });
            }
            if (url === '/api/screenshot/settings') {
                const [status, body] = postAnswer;
                return Promise.resolve({ ok: status >= 200 && status < 300, status, json: () => Promise.resolve(body) });
            }
            return Promise.resolve({ ok: false, status: 404, json: () => Promise.resolve({}) });
        };
        const origDispatch = window.dispatchEvent;
        window.dispatchEvent = (ev) => {
            if (ev.type === 'neko-screenshot-local-save-changed') {
                sandboxEvents.push(plain(ev.detail));
            }
            return origDispatch(ev);
        };
    });

    // Fail-closed before probing /api/screenshot/available.
    assert.equal(p.store.settlesLater('screenshotLocalSave'), true);
    assert.equal(p.store.isAvailable('screenshotLocalSave'), false);
    assert.deepEqual(plain(await p.store.set('screenshotLocalSave', true)), { ok: false });
    assert.equal(requests.length, 0);
    assert.equal(storageWrites.length, 0);

    // Probing via read() makes it available.
    const snap = await p.store.read();
    assert.equal(p.store.isAvailable('screenshotLocalSave'), true);
    assert.equal(p.store.get('screenshotLocalSave'), false);
    assert.equal(snap.screenshotLocalSave, false);

    // Turning it on dispatches neko-screenshot-local-save-changed once, writes cross-window sync key once, and notifies subscribers once.
    const seen = [];
    p.store.subscribe((detail) => seen.push([detail.key, detail.value, detail.ok]));
    const res = await p.store.set('screenshotLocalSave', true);
    assert.deepEqual(plain(res), { ok: true });
    assert.equal(p.store.get('screenshotLocalSave'), true);
    assert.deepEqual(sandboxEvents, [{ enabled: true }]);
    assert.deepEqual(seen, [['screenshotLocalSave', true, true]]);
    assert.ok(requests.includes('POST /api/screenshot/settings {"enabled":true}'));
    assert.equal(storageWrites.length, 1);
    assert.equal(storageWrites[0].key, 'nekoScreenshotLocalSaveSync');
    assert.equal(JSON.parse(storageWrites[0].value).enabled, true);

    // 403 local_access_required hides the setting again (remote/proxy deployment) and does NOT add another cross-window storage write.
    postAnswer = [403, { success: false, error: 'local_access_required' }];
    const failed = await p.store.set('screenshotLocalSave', false);
    assert.deepEqual(plain(failed), { ok: false });
    assert.equal(p.store.isAvailable('screenshotLocalSave'), false);
    assert.equal(p.store.get('screenshotLocalSave'), false);
    assert.equal(storageWrites.length, 1);
});

test('rapid async toggle (OFF -> ON) serializes screenshotLocalSave POSTs and uses per-key monotonic seq so late reject of click 1 never rolls back click 2', async () => {
    const pendingPosts = [];
    let availablePayload = { available: true, enabled: true };
    const p = page((window) => {
        window.fetch = (url, options = {}) => {
            if (url === '/api/screenshot/available') {
                return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(availablePayload) });
            }
            if (url === '/api/screenshot/settings') {
                return new Promise((resolve, reject) => {
                    pendingPosts.push({ body: JSON.parse(options.body), resolve, reject });
                });
            }
            return Promise.resolve({ ok: false, status: 404, json: () => Promise.resolve({}) });
        };
    });

    // Hydrate initial settled state: screenshotLocalSave = true (ON).
    await p.store.read();
    assert.equal(p.store.get('screenshotLocalSave'), true);

    const notifications = [];
    p.store.subscribe((detail) => notifications.push(plain(detail)));

    // Click 1: turn OFF (seq 1).
    const p1 = p.store.set('screenshotLocalSave', false);
    await new Promise((r) => setImmediate(r));
    assert.equal(pendingPosts.length, 1);
    assert.deepEqual(plain(p.store.getDisplayState('screenshotLocalSave')), {
        value: false,
        pending: true,
        available: true,
    });
    const op1 = plain(p.store.getPendingOp('screenshotLocalSave'));
    assert.equal(op1.baseValue, true);
    assert.equal(op1.optimisticValue, false);

    // Click 2: rapidly turn ON (seq 2) before click 1 settles — queued behind click 1 so server never commits out of order!
    const p2 = p.store.set('screenshotLocalSave', true);
    await new Promise((r) => setImmediate(r));
    assert.equal(pendingPosts.length, 1, 'second screenshotLocalSave POST must serialize behind the in-flight POST');
    const op2 = plain(p.store.getPendingOp('screenshotLocalSave'));
    assert.ok(op2.seq > op1.seq, 'per-key seq must be strictly monotonic');
    assert.equal(op2.baseValue, true, 'baseValue must preserve pre-burst settled truth');
    assert.equal(op2.optimisticValue, true);
    assert.deepEqual(plain(p.store.getDisplayState('screenshotLocalSave')), {
        value: true,
        pending: true,
        available: true,
    });

    // Concurrent panel refresh (read()) mid-flight must NOT snap back to stale backend value.
    availablePayload = { available: true, enabled: false };
    const midRead = await p.store.read();
    assert.equal(midRead.screenshotLocalSave, true);
    assert.deepEqual(plain(p.store.getDisplayState('screenshotLocalSave')), {
        value: true,
        pending: true,
        available: true,
    });

    // Click 1 (stale seq 1) rejects late! Must NOT roll back click 2, clear pending, or emit notify; click 2 now issues POST #2.
    pendingPosts[0].reject(new Error('network timeout for click 1'));
    const r1 = plain(await p1);
    await new Promise((r) => setImmediate(r));
    assert.equal(r1.stale, true);
    assert.equal(pendingPosts.length, 2, 'click 2 POST must issue once click 1 settled');
    assert.deepEqual(pendingPosts[1].body, { enabled: true });
    assert.equal(p.store.isPending('screenshotLocalSave'), true, 'stale reject must not clear pending for click 2');
    assert.deepEqual(plain(p.store.getDisplayState('screenshotLocalSave')), {
        value: true,
        pending: true,
        available: true,
    });
    assert.equal(notifications.length, 0, 'stale reject must not emit rollback notification');

    // Click 2 (latest seq 2) resolves OK -> commits true, clears pending, notifies once.
    pendingPosts[1].resolve({
        ok: true,
        status: 200,
        json: () => Promise.resolve({ success: true, enabled: true }),
    });
    const r2 = plain(await p2);
    assert.deepEqual(r2, { ok: true });
    assert.equal(p.store.isPending('screenshotLocalSave'), false);
    assert.equal(p.store.get('screenshotLocalSave'), true);
    assert.deepEqual(plain(p.store.getDisplayState('screenshotLocalSave')), {
        value: true,
        pending: false,
        available: true,
    });
    assert.equal(notifications.length, 1);
    assert.deepEqual([notifications[0].key, notifications[0].value, notifications[0].ok], ['screenshotLocalSave', true, true]);
});

test('async visitEnabled rapid clicks (OFF -> ON and out-of-order completion) never let stale request clobber newer intent, and single failure rolls back cleanly', async () => {
    const p = page();
    const values = { visitEnabled: true };
    const inFlight = [];
    p.store.use({
        name: 'async-test',
        keys: () => ['visitEnabled'],
        has: (k) => k === 'visitEnabled',
        isAvailable: (k) => k === 'visitEnabled',
        settlesLater: () => true,
        get: (k) => values[k],
        set: (k, v, ctx) => new Promise((resolve, reject) => {
            inFlight.push({ k, v, ctx, resolve, reject });
        }),
        read: () => Promise.resolve(Object.assign({ provider: 'async-test' }, values)),
    });

    const notes = [];
    p.store.subscribe((d) => notes.push(plain(d)));

    // Rapid click 1 (OFF) then click 2 (ON); click 2 finishes FIRST, then click 1 resolves stale false LATER.
    const c1 = p.store.set('visitEnabled', false);
    const c2 = p.store.set('visitEnabled', true);
    assert.equal(inFlight.length, 2);

    // Click 2 wins first.
    values.visitEnabled = true;
    inFlight[1].resolve(true);
    assert.deepEqual(plain(await c2), { ok: true });
    assert.equal(p.store.isPending('visitEnabled'), false);
    assert.equal(notes.length, 1);

    // Late click 1 resolves false AFTER click 2 already settled -> ignored as stale!
    inFlight[0].resolve(false);
    assert.equal(plain(await c1).stale, true);
    assert.equal(p.store.get('visitEnabled'), true);
    assert.equal(p.store.getDisplayState('visitEnabled').value, true);
    assert.equal(notes.length, 1, 'late completion after newer op settled must not emit rollback');

    // Single async click that fails must roll back cleanly and emit one failure notification.
    const c3 = p.store.set('visitEnabled', false);
    assert.deepEqual(plain(p.store.getDisplayState('visitEnabled')), {
        value: false,
        pending: true,
        available: true,
    });
    inFlight[2].reject(new Error('backend unavailable'));
    assert.deepEqual(plain(await c3), { ok: false });
    assert.deepEqual(plain(p.store.getDisplayState('visitEnabled')), {
        value: true,
        pending: false,
        available: true,
    });
    assert.equal(notes.length, 2);
    assert.deepEqual([notes[1].key, notes[1].value, notes[1].ok], ['visitEnabled', true, false]);
});

test('hydration barrier: unhydrated window broadcasts only explicitDirtyKeys and hydrated receiver rejects untouched defaults from unhydrated peer', async () => {
    // Window A: unhydrated boot defaults.
    const winA = page((window) => {
        window.proactiveChatEnabled = true;
        window.focusModeEnabled = false;
        window.mergeMessagesEnabled = false;
    });
    assert.equal(winA.store.isHydrated(), false);

    // Before any explicit edit, unhydrated window exports NO values at all.
    const emptyPayload = plain(winA.store.buildSyncPayload());
    assert.equal(emptyPayload.hydrated, false);
    assert.deepEqual(emptyPayload.explicitDirtyKeys, []);
    assert.deepEqual(emptyPayload.values, {});

    // User toggles ONE key in unhydrated window A.
    await winA.store.set('mergeMessagesEnabled', true);
    const partialPayload = plain(winA.store.buildSyncPayload());
    assert.equal(partialPayload.hydrated, false);
    assert.deepEqual(partialPayload.explicitDirtyKeys, ['mergeMessagesEnabled']);
    assert.deepEqual(partialPayload.values, { mergeMessagesEnabled: true });
    assert.equal('proactiveChatEnabled' in partialPayload.values, false, 'untouched boot default must never be broadcast');
    assert.equal('focusModeEnabled' in partialPayload.values, false, 'untouched boot default must never be broadcast');

    // Window B: already hydrated with distinct server truth.
    const winB = page((window) => {
        window.proactiveChatEnabled = false;
        window.focusModeEnabled = true;
        window.mergeMessagesEnabled = false;
    });
    winB.fire('neko:conversation-settings-hydrated');
    assert.equal(winB.store.isHydrated(), true);

    // Even if an unhydrated peer illegally stuffs boot defaults into values, receiver B only accepts explicitDirtyKeys.
    const tamperedUnhydratedPacket = {
        hydrated: false,
        explicitDirtyKeys: ['mergeMessagesEnabled'],
        values: {
            mergeMessagesEnabled: true,
            proactiveChatEnabled: true,
            focusModeEnabled: false,
        },
    };
    const applied = plain(winB.store.applyExternalSync(tamperedUnhydratedPacket));
    assert.deepEqual(applied.appliedKeys, ['mergeMessagesEnabled']);
    assert.deepEqual(applied.skippedKeys.sort(), ['focusModeEnabled', 'proactiveChatEnabled']);
    assert.equal(winB.store.get('mergeMessagesEnabled'), true);
    assert.equal(winB.store.get('proactiveChatEnabled'), false, 'hydrated receiver value must not be overwritten by unhydrated default');
    assert.equal(winB.window.focusModeEnabled, true, 'hydrated receiver window shim must not be overwritten by unhydrated default');
    assert.equal(winB.store.get('allowInterrupt'), false, 'hydrated receiver allowInterrupt must stay inverted from focusModeEnabled=true');

    // Once hydrated, buildSyncPayload exports full canonical state.
    const fullPayload = plain(winB.store.buildSyncPayload());
    assert.equal(fullPayload.hydrated, true);
    assert.equal(fullPayload.values.proactiveChatEnabled, false);
    assert.equal(fullPayload.values.focusModeEnabled, true);
    assert.equal(fullPayload.values.mergeMessagesEnabled, true);
});

test('window.* two-way shims unify NekoSettingsStore, app-state.js, and app-settings.js without duplicate bridges or periodic intervals', async () => {
    const appStateSource = foundationScript('app-state');
    const appSettingsSource = flatDomainScript('static/app/app-settings.js');
    const storage = new Map();
    const intervals = [];
    const postBodies = [];
    const events = [];
    const timers = [];
    const listeners = new Map();

    const sandbox = {
        console: { log() {}, warn() {}, error() {} },
        navigator: { userAgent: 'node', language: 'en-US' },
        CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init && init.detail; } },
        AbortController,
        setInterval: (fn, ms) => { intervals.push({ fn, ms }); return intervals.length; },
        clearInterval: () => {},
        setTimeout: (fn, ms) => { timers.push({ fn, ms, cleared: false }); return timers.length; },
        clearTimeout: (id) => { if (timers[id - 1]) timers[id - 1].cleared = true; },
        localStorage: {
            getItem: (k) => (storage.has(k) ? storage.get(k) : null),
            setItem: (k, v) => { storage.set(k, String(v)); },
            removeItem: (k) => { storage.delete(k); },
        },
        document: { getElementById: () => null },
        fetch: (url, opts = {}) => {
            if (opts.method === 'POST' && url === '/api/config/conversation-settings') {
                postBodies.push(JSON.parse(opts.body));
                return Promise.resolve({
                    ok: true,
                    status: 200,
                    headers: { get: () => '"conversation-settings-2"' },
                    json: async () => ({ success: true, revision: 2, settings: JSON.parse(opts.body), decisions: {} }),
                });
            }
            return Promise.resolve({
                ok: true,
                status: 200,
                headers: { get: () => '"conversation-settings-1"' },
                json: async () => ({ success: true, revision: 1, settings: { mergeMessagesEnabled: false }, decisions: {} }),
            });
        },
    };
    sandbox.window = {
        addEventListener: (type, fn) => { if (!listeners.has(type)) listeners.set(type, []); listeners.get(type).push(fn); },
        removeEventListener: () => {},
        dispatchEvent: (ev) => { events.push(ev.type); (listeners.get(ev.type) || []).forEach((fn) => fn(ev)); return true; },
    };
    vm.createContext(sandbox);
    // Load in exact index.html order: app-settings-store -> app-state -> app-settings.
    vm.runInContext(source, sandbox, { filename: 'app-settings-store.js' });
    vm.runInContext(appStateSource, sandbox, { filename: 'app-state.js' });
    vm.runInContext(appSettingsSource, sandbox, { filename: 'app-settings.js' });
    await new Promise((r) => setImmediate(r));
    await new Promise((r) => setImmediate(r));

    const win = sandbox.window;
    const S = win.appState;
    const store = win.NekoSettingsStore;

    // Zero periodic setInterval timers armed.
    assert.equal(intervals.length, 0, 'app-settings.js must not arm setInterval periodic sync');
    assert.equal(store.isHydrated(), true, 'server boot GET merge must mark NekoSettingsStore hydrated');
    assert.ok(store.WINDOW_SHIM_KEYS.length >= 25, 'must expose 20+ legacy window.* shims');

    // Single memory backing slot across window.*, appState.*, and NekoSettingsStore.get().
    win.mergeMessagesEnabled = true;
    assert.equal(S.mergeMessagesEnabled, true);
    assert.equal(store.get('mergeMessagesEnabled'), true);
    S.mergeMessagesEnabled = false;
    assert.equal(win.mergeMessagesEnabled, false);
    assert.equal(store.get('mergeMessagesEnabled'), false);

    // isRecording remains owned by app-state.js.
    win.isRecording = true;
    assert.equal(S.isRecording, true);

    // cursorFollowPerformanceLevel derives from renderQuality through the unified slot.
    await store.set('renderQuality', 'high');
    assert.equal(S.renderQuality, 'high');
    assert.equal(win.renderQuality, 'high');
    assert.equal(win.cursorFollowPerformanceLevel, 'medium');

    // targetFrameRate dispatches neko-frame-rate-changed strictly before saveNEKOSettings.
    const order = [];
    const origSave = win.saveNEKOSettings;
    win.saveNEKOSettings = (...args) => { order.push('save'); return origSave(...args); };
    win.addEventListener('neko-frame-rate-changed', () => order.push('neko-frame-rate-changed'));
    await store.set('targetFrameRate', 45);
    assert.deepEqual(order.slice(0, 2), ['neko-frame-rate-changed', 'save']);
    assert.equal(win.targetFrameRate, 45);
    assert.equal(S.targetFrameRate, 45);
    // Let previously queued immediate POSTs settle before measuring debounced coalescing.
    await new Promise((r) => setImmediate(r));
    await new Promise((r) => setImmediate(r));
    await new Promise((r) => setImmediate(r));

    // Change-driven debounced save coalesces rapid edits into a single POST.
    win.saveNEKOSettings = origSave;
    const postsBefore = postBodies.length;
    win.focusModeEnabled = true;
    win.appSettings.saveSettings({ debounce: true, debounceMs: 50 });
    win.mergeMessagesEnabled = true;
    win.appSettings.saveSettings({ debounce: true, debounceMs: 50 });
    assert.equal(postBodies.length, postsBefore, 'debounced saves must wait until timer fires');
    const activeDebounceTimers = timers.filter((t) => !t.cleared && t.ms === 50);
    assert.equal(activeDebounceTimers.length, 1, 'rapid debounced saves must coalesce into one timer');
    activeDebounceTimers[0].fn();
    await new Promise((r) => setImmediate(r));
    await new Promise((r) => setImmediate(r));
    assert.equal(postBodies.length, postsBefore + 1, 'coalesced debounce must issue one POST');
    assert.equal(postBodies[postBodies.length - 1].focusModeEnabled, true);
    assert.equal(postBodies[postBodies.length - 1].mergeMessagesEnabled, true);
});

test('subtitleEnabled, userLanguage, and textGuardMaxLength stay consistent across store.set, direct appState mutations, and buildSyncPayload without polluting userLanguage in S', async () => {
    const appStateSource = foundationScript('app-state');
    const listeners = new Map();
    const sandbox = {
        console: { log() {}, warn() {}, error() {} },
        navigator: { userAgent: 'node', language: 'en-US' },
        CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init && init.detail; } },
        AbortController,
        setTimeout,
        clearTimeout,
        fetch: () => Promise.resolve({ ok: false, status: 404, json: () => Promise.resolve({}) }),
    };
    sandbox.window = {
        saveNEKOSettings: () => {},
        addEventListener: (type, fn) => { if (!listeners.has(type)) listeners.set(type, []); listeners.get(type).push(fn); },
        removeEventListener: () => {},
        dispatchEvent: (ev) => { (listeners.get(ev.type) || []).forEach((fn) => fn(ev)); return true; },
    };
    vm.createContext(sandbox);
    // Exact index.html order: app-settings-store -> app-state.
    vm.runInContext(source, sandbox, { filename: 'app-settings-store.js' });
    vm.runInContext(appStateSource, sandbox, { filename: 'app-state.js' });

    const win = sandbox.window;
    const S = win.appState;
    const store = win.NekoSettingsStore;
    store.markHydrated(true);

    // Fresh boot must NOT define userLanguage on S (preserves `'userLanguage' in S` semantics).
    assert.equal('userLanguage' in S, false);

    // Step 1: write via NekoSettingsStore.set().
    await store.set('subtitleEnabled', false);
    await store.set('userLanguage', 'en');
    await store.set('textGuardMaxLength', 300);
    assert.equal(store.get('subtitleEnabled'), false);
    assert.equal(store.get('userLanguage'), 'en');
    assert.equal(store.get('textGuardMaxLength'), 300);

    // Step 2: simulate app-settings.js refreshFromServer / applySharedRuntimeSettings mutating S directly.
    S.subtitleEnabled = true;
    S.userLanguage = 'ja';
    S.textGuardMaxLength = 600;

    // Step 3: get(), window shim, and buildSyncPayload().values must all agree (zero split-brain).
    assert.equal(store.get('subtitleEnabled'), true);
    assert.equal(store.get('userLanguage'), 'ja');
    assert.equal(store.get('textGuardMaxLength'), 600);
    assert.equal(win.textGuardMaxLength, 600);
    const payload = plain(store.buildSyncPayload());
    assert.equal(payload.values.subtitleEnabled, true);
    assert.equal(payload.values.userLanguage, 'ja');
    assert.equal(payload.values.textGuardMaxLength, 600);

    // Explicit clear of userLanguage (null) is preserved in buildSyncPayload.
    S.userLanguage = null;
    assert.equal(plain(store.buildSyncPayload()).values.userLanguage, null);
});

test('reverse load order (app-state.js before app-settings-store.js) still binds appState and window shims to one canonical slot', async () => {
    const appStateSource = foundationScript('app-state');
    const sandbox = {
        console: { log() {}, warn() {}, error() {} },
        navigator: { userAgent: 'node', language: 'en-US' },
        CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init && init.detail; } },
        AbortController,
        setTimeout,
        clearTimeout,
        fetch: () => Promise.resolve({ ok: false, status: 404, json: () => Promise.resolve({}) }),
    };
    sandbox.window = {
        saveNEKOSettings: () => {},
        addEventListener: () => {},
        removeEventListener: () => {},
        dispatchEvent: () => true,
    };
    vm.createContext(sandbox);
    // Reverse order: app-state -> app-settings-store.
    vm.runInContext(appStateSource, sandbox, { filename: 'app-state.js' });
    vm.runInContext(source, sandbox, { filename: 'app-settings-store.js' });

    const win = sandbox.window;
    const S = win.appState;
    const store = win.NekoSettingsStore;
    assert.equal('userLanguage' in S, false);

    S.mergeMessagesEnabled = true;
    assert.equal(win.mergeMessagesEnabled, true);
    assert.equal(store.get('mergeMessagesEnabled'), true);

    S.textGuardMaxLength = 450;
    assert.equal(win.textGuardMaxLength, 450);
    assert.equal(store.get('textGuardMaxLength'), 450);

    await store.set('proactiveChatEnabled', false);
    assert.equal(S.proactiveChatEnabled, false);
    assert.equal(win.proactiveChatEnabled, false);
});

test('screenshotLocalSave serialized writes skip superseded intermediate POSTs and reconcile server truth after failure', async () => {
    const pendingPosts = [];
    let serverDiskEnabled = true;
    let probeCalls = 0;
    const storageWrites = [];
    const emittedEvents = [];
    const p = page((window) => {
        window.localStorage = {
            getItem: () => null,
            setItem: (k, v) => storageWrites.push({ key: k, value: JSON.parse(String(v)) }),
            removeItem: () => {},
        };
        const origDispatch = window.dispatchEvent;
        window.dispatchEvent = (ev) => {
            if (ev.type === 'neko-screenshot-local-save-changed') {
                emittedEvents.push(plain(ev.detail));
            }
            return origDispatch(ev);
        };
        window.fetch = (url, options = {}) => {
            if (url === '/api/screenshot/available') {
                probeCalls += 1;
                return Promise.resolve({
                    ok: true,
                    status: 200,
                    json: () => Promise.resolve({ available: true, enabled: serverDiskEnabled }),
                });
            }
            if (url === '/api/screenshot/settings') {
                return new Promise((resolve, reject) => {
                    pendingPosts.push({ body: JSON.parse(options.body), resolve, reject });
                });
            }
            return Promise.resolve({ ok: false, status: 404, json: () => Promise.resolve({}) });
        };
    });

    await p.store.read();
    assert.equal(p.store.get('screenshotLocalSave'), true);

    const notifications = [];
    p.store.subscribe((d) => notifications.push(plain(d)));

    // Scenario A: Click 1 commits false on server, Click 2 fails (500) -> settled state reflects server truth (false),
    // AND cross-window storage + neko-screenshot-local-save-changed are emitted for the committed false state!
    const c1 = p.store.set('screenshotLocalSave', false);
    await new Promise((r) => setImmediate(r));
    const c2 = p.store.set('screenshotLocalSave', true);
    await new Promise((r) => setImmediate(r));
    assert.equal(pendingPosts.length, 1);
    serverDiskEnabled = false;
    pendingPosts[0].resolve({
        ok: true,
        status: 200,
        json: () => Promise.resolve({ success: true, enabled: false }),
    });
    await c1;
    await new Promise((r) => setImmediate(r));
    assert.equal(pendingPosts.length, 2);
    assert.deepEqual(pendingPosts[1].body, { enabled: true });
    pendingPosts[1].resolve({
        ok: false,
        status: 500,
        json: () => Promise.resolve({ success: false }),
    });
    assert.deepEqual(plain(await c2), { ok: false });
    assert.equal(p.store.get('screenshotLocalSave'), false);
    assert.equal(notifications.at(-1).value, false);
    assert.equal(notifications.at(-1).ok, false);
    assert.equal(storageWrites.length, 1, 'fallback to prior committed value must broadcast cross-window sync');
    assert.equal(storageWrites[0].value.enabled, false);
    assert.deepEqual(emittedEvents, [{ enabled: false }]);

    // Scenario B: Click 1 rejects with uncertain network failure (server actually wrote true), Click 2 returns 500 -> re-probes server truth and broadcasts.
    const probesBefore = probeCalls;
    const u1 = p.store.set('screenshotLocalSave', true);
    await new Promise((r) => setImmediate(r));
    const u2 = p.store.set('screenshotLocalSave', false);
    await new Promise((r) => setImmediate(r));
    assert.equal(pendingPosts.length, 3);
    serverDiskEnabled = true;
    pendingPosts[2].reject(new Error('timeout after server persisted'));
    await u1;
    await new Promise((r) => setImmediate(r));
    assert.equal(pendingPosts.length, 4);
    pendingPosts[3].resolve({
        ok: false,
        status: 500,
        json: () => Promise.resolve({ success: false }),
    });
    assert.deepEqual(plain(await u2), { ok: false });
    assert.equal(probeCalls, probesBefore + 1, 'uncertain prior write must trigger server reconcile GET');
    assert.equal(p.store.get('screenshotLocalSave'), true);
    assert.equal(notifications.at(-1).value, true);
    assert.equal(storageWrites.length, 2);
    assert.equal(storageWrites[1].value.enabled, true);

    // Scenario C: Burst of 3 clicks (false -> true -> false) skips superseded middle POST #2.
    const postsBefore = pendingPosts.length;
    const b1 = p.store.set('screenshotLocalSave', false);
    await new Promise((r) => setImmediate(r));
    const b2 = p.store.set('screenshotLocalSave', true);
    const b3 = p.store.set('screenshotLocalSave', false);
    await new Promise((r) => setImmediate(r));
    assert.equal(pendingPosts.length, postsBefore + 1);
    serverDiskEnabled = false;
    pendingPosts[postsBefore].resolve({
        ok: true,
        status: 200,
        json: () => Promise.resolve({ success: true, enabled: false }),
    });
    await b1;
    await b2;
    await new Promise((r) => setImmediate(r));
    assert.equal(pendingPosts.length, postsBefore + 2, 'superseded middle set(true) must be skipped');
    assert.deepEqual(pendingPosts[postsBefore + 1].body, { enabled: false });
    pendingPosts[postsBefore + 1].resolve({
        ok: true,
        status: 200,
        json: () => Promise.resolve({ success: true, enabled: false }),
    });
    assert.deepEqual(plain(await b3), { ok: true });
    assert.equal(p.store.get('screenshotLocalSave'), false);
});

test('screenshotLocalSave cross-window storage event re-probes availability without trusting remote peers, and same-window event invalidates in-flight probe', async () => {
    const pendingProbes = [];
    const p = page((window) => {
        window.fetch = (url) => {
            if (url === '/api/screenshot/available') {
                return new Promise((resolve) => pendingProbes.push(resolve));
            }
            return Promise.resolve({ ok: false, status: 404, json: () => Promise.resolve({}) });
        };
    });

    // Hydrate as available=true, enabled=false.
    const initRead = p.store.read();
    await new Promise((r) => setImmediate(r));
    assert.equal(pendingProbes.length, 1);
    pendingProbes.shift()({ ok: true, status: 200, json: () => Promise.resolve({ available: true, enabled: false }) });
    await initRead;
    assert.equal(p.store.get('screenshotLocalSave'), false);

    // Part 1: External same-window event arrives while a probe is in flight -> invalidates stale probe result.
    const inFlightProbe = p.store.refreshScreenshotLocalSave();
    await new Promise((r) => setImmediate(r));
    assert.equal(pendingProbes.length, 1);
    p.window.dispatchEvent({ type: 'neko-screenshot-local-save-changed', detail: { enabled: true } });
    assert.equal(p.store.get('screenshotLocalSave'), true);
    // Old probe resolves with stale false -> must be discarded!
    pendingProbes.shift()({ ok: true, status: 200, json: () => Promise.resolve({ available: true, enabled: false }) });
    assert.equal(await inFlightProbe, true);
    assert.equal(p.store.get('screenshotLocalSave'), true);

    // Part 2: Cross-window storage event re-probes /api/screenshot/available and notifies subscribers.
    const seen = [];
    p.store.subscribe((d) => seen.push(plain(d)));
    p.window.dispatchEvent({
        type: 'storage',
        key: 'nekoScreenshotLocalSaveSync',
        newValue: JSON.stringify({ enabled: false, ts: Date.now() }),
    });
    await new Promise((r) => setImmediate(r));
    assert.equal(pendingProbes.length, 1, 'storage sync event must trigger a fresh availability probe');
    pendingProbes.shift()({ ok: true, status: 200, json: () => Promise.resolve({ available: true, enabled: false }) });
    await new Promise((r) => setImmediate(r));
    await new Promise((r) => setImmediate(r));
    assert.equal(p.store.get('screenshotLocalSave'), false);
    assert.equal(seen.length, 1);
    assert.deepEqual([seen[0].key, seen[0].value, seen[0].external], ['screenshotLocalSave', false, true]);

    // Part 3: Remote/proxy window stays unavailable even if a storage event claims enabled:true.
    p.window.dispatchEvent({
        type: 'storage',
        key: 'nekoScreenshotLocalSaveSync',
        newValue: JSON.stringify({ enabled: true, ts: Date.now() }),
    });
    await new Promise((r) => setImmediate(r));
    pendingProbes.shift()({ ok: true, status: 200, json: () => Promise.resolve({ available: false, enabled: true }) });
    await new Promise((r) => setImmediate(r));
    await new Promise((r) => setImmediate(r));
    assert.equal(p.store.isAvailable('screenshotLocalSave'), false);
    assert.equal(p.store.get('screenshotLocalSave'), false);
});

test('read() reconciles keys touched during aggregation so a failed set() never leaks its stale optimistic value into the returned snapshot', async () => {
    let resolveMemoryGet;
    let resolveMemoryPost;
    let resolveSlowScreenshotGet;
    let memoryGetCount = 0;
    let screenshotGetCount = 0;
    const p = page((window) => {
        window.fetch = (url, options = {}) => {
            const method = options.method || 'GET';
            if (url === '/api/memory/review_config' && method === 'GET') {
                memoryGetCount += 1;
                if (memoryGetCount === 1) {
                    return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ enabled: false }) });
                }
                return new Promise((resolve) => { resolveMemoryGet = resolve; });
            }
            if (url === '/api/memory/review_config' && method === 'POST') {
                return new Promise((resolve) => { resolveMemoryPost = resolve; });
            }
            if (url === '/api/screenshot/available') {
                screenshotGetCount += 1;
                if (screenshotGetCount === 1) {
                    return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ available: false, enabled: false }) });
                }
                return new Promise((resolve) => { resolveSlowScreenshotGet = resolve; });
            }
            return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({}) });
        };
    });

    // Hydrate committed baseline: memoryAutoReview = false.
    const initial = await p.store.read();
    assert.equal(initial.memoryAutoReview, false);
    assert.equal(p.store.get('memoryAutoReview'), false);

    // Start set(true) and read() concurrently.
    const setPromise = p.store.set('memoryAutoReview', true);
    const readPromise = p.store.read();
    await new Promise((r) => setImmediate(r));

    // Step 1: memoryAutoReview GET completes while set(true) is still pending (captures optimistic true).
    resolveMemoryGet({ ok: true, status: 200, json: () => Promise.resolve({ enabled: false }) });
    await new Promise((r) => setImmediate(r));
    assert.equal(p.store.isPending('memoryAutoReview'), true);

    // Step 2: set(true) POST fails before read() finishes -> clears pending and rolls back to committed false.
    resolveMemoryPost({ ok: false, status: 500, json: () => Promise.resolve({ success: false }) });
    assert.deepEqual(plain(await setPromise), { ok: false });
    assert.equal(p.store.isPending('memoryAutoReview'), false);
    assert.equal(p.store.get('memoryAutoReview'), false);

    // Step 3: slow screenshot GET finally finishes -> read() must return committed false, NOT failed optimistic true!
    resolveSlowScreenshotGet({ ok: true, status: 200, json: () => Promise.resolve({ available: false, enabled: false }) });
    const snap = await readPromise;
    assert.equal(snap.memoryAutoReview, false);
});

test('memoryAutoReview, memoryStrong, and disableTts reconcile committed backend truth when an overlapping older write succeeds and the newer write fails', async () => {
    const pendingByPath = new Map();
    const serverState = {
        memoryAutoReview: false,
        memoryStrong: false,
        disableTts: false,
    };
    let reviewGetCount = 0;
    const p = page((window) => {
        window.fetch = (url, options = {}) => {
            const method = options.method || 'GET';
            if (method === 'GET') {
                if (url === '/api/memory/review_config') {
                    reviewGetCount += 1;
                    return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ enabled: serverState.memoryAutoReview }) });
                }
                if (url === '/api/memory/powerful_memory_config') {
                    return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ enabled: serverState.memoryStrong }) });
                }
                if (url === '/api/config/core_api') {
                    return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ disableTts: serverState.disableTts }) });
                }
                if (url === '/api/screenshot/available') {
                    return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ available: false, enabled: false }) });
                }
            }
            return new Promise((resolve, reject) => {
                if (!pendingByPath.has(url)) pendingByPath.set(url, []);
                pendingByPath.get(url).push({ body: JSON.parse(options.body), resolve, reject });
            });
        };
    });

    await p.store.read();
    assert.equal(p.store.get('memoryAutoReview'), false);
    assert.equal(p.store.get('memoryStrong'), false);
    assert.equal(p.store.get('disableTts'), false);

    const notifications = [];
    p.store.subscribe((d) => notifications.push(plain(d)));

    // 1) memoryAutoReview: enable (200 OK) then disable (500 FAIL) -> committed truth is true, NOT stale pre-click false!
    const m1 = p.store.set('memoryAutoReview', true);
    await new Promise((r) => setImmediate(r));
    const m2 = p.store.set('memoryAutoReview', false);
    await new Promise((r) => setImmediate(r));
    const reviewPosts = pendingByPath.get('/api/memory/review_config');
    assert.equal(reviewPosts.length, 1);
    serverState.memoryAutoReview = true;
    reviewPosts[0].resolve({ ok: true, status: 200, json: () => Promise.resolve({ success: true }) });
    assert.deepEqual(plain(await m1), { ok: false, stale: true });
    await new Promise((r) => setImmediate(r));
    assert.equal(reviewPosts.length, 2);
    reviewPosts[1].resolve({ ok: false, status: 500, json: () => Promise.resolve({ success: false }) });
    assert.deepEqual(plain(await m2), { ok: false });
    assert.equal(p.store.get('memoryAutoReview'), true);
    assert.deepEqual([notifications.at(-1).key, notifications.at(-1).value, notifications.at(-1).ok], ['memoryAutoReview', true, false]);

    // 2) memoryAutoReview uncertain network failure followed by 500 triggers GET reconcile to backend truth (false).
    const getsBefore = reviewGetCount;
    const u1 = p.store.set('memoryAutoReview', false);
    await new Promise((r) => setImmediate(r));
    const u2 = p.store.set('memoryAutoReview', true);
    await new Promise((r) => setImmediate(r));
    serverState.memoryAutoReview = false;
    reviewPosts[2].reject(new Error('connection reset after write'));
    await u1;
    await new Promise((r) => setImmediate(r));
    reviewPosts[3].resolve({ ok: false, status: 500, json: () => Promise.resolve({ success: false }) });
    assert.deepEqual(plain(await u2), { ok: false });
    assert.equal(reviewGetCount, getsBefore + 1);
    assert.equal(p.store.get('memoryAutoReview'), false);

    // 3) memoryStrong & disableTts follow the exact same symmetry: older 200 + newer 500 settles to backend truth (true).
    const s1 = p.store.set('memoryStrong', true);
    await new Promise((r) => setImmediate(r));
    const s2 = p.store.set('memoryStrong', false);
    await new Promise((r) => setImmediate(r));
    const strongPosts = pendingByPath.get('/api/memory/powerful_memory_config');
    serverState.memoryStrong = true;
    strongPosts[0].resolve({ ok: true, status: 200, json: () => Promise.resolve({ success: true }) });
    await s1;
    await new Promise((r) => setImmediate(r));
    strongPosts[1].resolve({ ok: false, status: 500, json: () => Promise.resolve({ success: false }) });
    assert.deepEqual(plain(await s2), { ok: false });
    assert.equal(p.store.get('memoryStrong'), true);

    const t1 = p.store.set('disableTts', true);
    await new Promise((r) => setImmediate(r));
    const t2 = p.store.set('disableTts', false);
    await new Promise((r) => setImmediate(r));
    const ttsPosts = pendingByPath.get('/api/config/tts_mute');
    serverState.disableTts = true;
    ttsPosts[0].resolve({ ok: true, status: 200, json: () => Promise.resolve({ success: true }) });
    await t1;
    await new Promise((r) => setImmediate(r));
    ttsPosts[1].resolve({ ok: false, status: 500, json: () => Promise.resolve({ success: false }) });
    assert.deepEqual(plain(await t2), { ok: false });
    assert.equal(p.store.get('disableTts'), true);
});

test('screenshotLocalSave POST uses 15000ms abort timeout while other backend POSTs keep 5000ms (#4928 CodeRabbit Minor #2)', async () => {
    const recordedTimers = [];
    let hangNextScreenshotPost = false;
    let lastScreenshotSignal = null;
    let hangNextTtsPost = false;
    let lastTtsSignal = null;
    const window = {
        appState: {},
        addEventListener: () => {},
        dispatchEvent: () => true,
        saveNEKOSettings: () => {},
        fetch: (url, opts = {}) => {
            if (url === '/api/screenshot/available') {
                return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ available: true, enabled: false }) });
            }
            if (url === '/api/screenshot/settings') {
                if (hangNextScreenshotPost) {
                    hangNextScreenshotPost = false;
                    lastScreenshotSignal = opts.signal || null;
                    return new Promise((_, reject) => {
                        if (opts.signal) {
                            opts.signal.addEventListener('abort', () => reject(new Error('AbortError')), { once: true });
                        }
                    });
                }
                return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ success: true, enabled: true }) });
            }
            if (url === '/api/config/tts_mute') {
                if (hangNextTtsPost) {
                    hangNextTtsPost = false;
                    lastTtsSignal = opts.signal || null;
                    return new Promise((_, reject) => {
                        if (opts.signal) {
                            opts.signal.addEventListener('abort', () => reject(new Error('AbortError')), { once: true });
                        }
                    });
                }
                return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ success: true }) });
            }
            if (url === '/api/config/core_api') {
                return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ disableTts: false }) });
            }
            return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({}) });
        },
    };
    const sandbox = {
        window,
        CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init && init.detail; } },
        setTimeout: (fn, ms) => { recordedTimers.push({ fn, ms }); return recordedTimers.length; },
        clearTimeout: () => {},
        AbortController,
        fetch: (...args) => window.fetch(...args),
    };
    vm.runInNewContext(source, sandbox);
    const store = window.NekoSettingsStore;
    await store.read();

    recordedTimers.length = 0;
    const rShot = await store.set('screenshotLocalSave', true);
    assert.deepEqual(plain(rShot), { ok: true });
    assert.deepEqual(recordedTimers.map((t) => t.ms), [15000], 'screenshotLocalSave POST must arm a 15000ms abort timeout');

    // Verify firing the 15000ms abort timer actually aborts the pending screenshot POST signal and settles { ok: false }.
    recordedTimers.length = 0;
    hangNextScreenshotPost = true;
    const hangingShot = store.set('screenshotLocalSave', false);
    await new Promise((r) => setImmediate(r));
    assert.equal(recordedTimers.length, 1);
    assert.equal(recordedTimers[0].ms, 15000);
    assert.ok(lastScreenshotSignal && lastScreenshotSignal.aborted === false, 'screenshot POST signal must not be aborted before 15000ms timer fires');
    recordedTimers[0].fn();
    assert.equal(lastScreenshotSignal.aborted, true, 'invoking 15000ms abort timeout callback must abort screenshot POST fetch signal');
    assert.deepEqual(plain(await hangingShot), { ok: false });

    recordedTimers.length = 0;
    const rTts = await store.set('disableTts', true);
    assert.deepEqual(plain(rTts), { ok: true });
    assert.deepEqual(recordedTimers.map((t) => t.ms), [5000], 'other backend POSTs must keep the default 5000ms abort timeout');

    // Keep TTS 5000ms abort verification as the default timeout control.
    recordedTimers.length = 0;
    hangNextTtsPost = true;
    const hanging = store.set('disableTts', false);
    await new Promise((r) => setImmediate(r));
    assert.equal(recordedTimers.length, 1);
    assert.equal(recordedTimers[0].ms, 5000);
    assert.ok(lastTtsSignal && lastTtsSignal.aborted === false);
    recordedTimers[0].fn();
    assert.equal(lastTtsSignal.aborted, true, 'invoking abort timeout callback must abort fetch signal');
    assert.deepEqual(plain(await hanging), { ok: false });
});

test('C8 debounced save routing: proactiveChatInterval, proactiveVisionInterval, and textGuardMaxLength route through scheduleDebouncedSave, plus flushSave and cancelDebouncedSave', async () => {
    const bridgeCalls = [];
    const p = page((window) => {
        window.proactiveChatInterval = 30;
        window.proactiveVisionInterval = 60;
        window.textGuardMaxLength = 300;
    });

    // Without persistenceBridge, falls back to window.saveNEKOSettings.
    await p.store.set('proactiveChatInterval', 45);
    assert.equal(p.calls.includes('save'), true);
    p.calls.length = 0;

    // Bind persistenceBridge and verify all three numeric/text-guard inputs debounce with explicitSharedKeys.
    p.store.bindPersistenceBridge({
        saveSettings: (opts) => bridgeCalls.push(['saveSettings', plain(opts || {})]),
        scheduleDebouncedSave: (opts) => bridgeCalls.push(['scheduleDebouncedSave', plain(opts || {})]),
        flushDebouncedSave: () => bridgeCalls.push(['flushDebouncedSave']),
        cancelDebouncedSave: () => bridgeCalls.push(['cancelDebouncedSave']),
    });

    await p.store.set('proactiveChatInterval', 50);
    await p.store.set('proactiveVisionInterval', 90);
    await p.store.set('textGuardMaxLength', 600);
    assert.equal(p.calls.includes('save'), false, 'debounced keys must not bypass persistenceBridge to immediate saveNEKOSettings');
    assert.deepEqual(bridgeCalls, [
        ['scheduleDebouncedSave', { explicitSharedKeys: ['proactiveChatInterval'] }],
        ['scheduleDebouncedSave', { explicitSharedKeys: ['proactiveVisionInterval'] }],
        ['scheduleDebouncedSave', { explicitSharedKeys: ['textGuardMaxLength'] }],
    ]);

    p.store.flushSave();
    p.store.cancelDebouncedSave();
    assert.deepEqual(bridgeCalls.slice(-2), [
        ['flushDebouncedSave'],
        ['cancelDebouncedSave'],
    ]);
});

test('CrossWindowBus settings-sync propagates backend toggles, deduplicates screenshot-local-save notices, and reconciles C9 deferred updates after pending settles', async () => {
    const busSrc = foundationScript('cross-window-bus');
    const peers = new Map();
    const published = [];
    let msgSeq = 0;

    function createBusWindow(id, role, fetchImpl) {
        const listeners = new Map();
        const subscribers = new Set();
        const storage = new Map();
        const hostBus = {
            publish(topic, payload, opts) {
                msgSeq += 1;
                const envelope = {
                    protocolVersion: 1,
                    msgId: msgSeq,
                    topic,
                    targetScope: (opts && opts.targetScope) || 'others',
                    senderRole: role,
                    senderId: id,
                    origin: 'http://127.0.0.1:48911',
                    timestamp: Date.now(),
                    payload: plain(payload),
                };
                published.push(envelope);
                for (const [peerId, peer] of peers.entries()) {
                    if (peerId === id) continue;
                    for (const sub of [...peer.subscribers]) {
                        if (sub.topic && sub.topic !== topic) continue;
                        sub.fn(plain(envelope));
                    }
                }
                return Promise.resolve({ ok: true, msgId: msgSeq });
            },
            subscribe(topicOrFn, maybeFn) {
                const entry = typeof topicOrFn === 'function'
                    ? { topic: null, fn: topicOrFn }
                    : { topic: topicOrFn, fn: maybeFn };
                subscribers.add(entry);
                return () => subscribers.delete(entry);
            },
        };
        const win = {
            location: { pathname: role === 'pet' ? '/' : '/chat_full', origin: 'http://127.0.0.1:48911' },
            nekoDesktopHost: { bus: hostBus },
            appState: {},
            addEventListener: (type, fn) => { if (!listeners.has(type)) listeners.set(type, []); listeners.get(type).push(fn); },
            removeEventListener: () => {},
            dispatchEvent: (ev) => { (listeners.get(ev.type) || []).forEach((fn) => fn(ev)); return true; },
            saveNEKOSettings: () => {},
            localStorage: {
                getItem: (k) => (storage.has(k) ? storage.get(k) : null),
                setItem: (k, v) => { storage.set(k, String(v)); },
                removeItem: (k) => { storage.delete(k); },
            },
            fetch: fetchImpl,
        };
        const sandbox = {
            window: win,
            document: { readyState: 'complete', addEventListener: () => {} },
            CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init && init.detail; } },
            AbortController,
            setTimeout,
            clearTimeout,
            console: { log() {}, warn() {}, error() {} },
            localStorage: win.localStorage,
            fetch: (...args) => win.fetch(...args),
        };
        vm.createContext(sandbox);
        vm.runInContext(busSrc, sandbox, { filename: 'cross-window-bus.js' });
        vm.runInContext(source, sandbox, { filename: 'app-settings-store.js' });
        const entry = { win, store: win.NekoSettingsStore, subscribers, storage };
        peers.set(id, entry);
        return entry;
    }

    let serverScreenshotEnabled = false;
    let serverDisableTts = false;
    let probeCallsB = 0;
    let pendingTtsPostB = null;
    let pendingShotPostB = null;

    const winA = createBusWindow(1, 'pet', (url, opts = {}) => {
        if (url === '/api/screenshot/available') {
            return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ available: true, enabled: serverScreenshotEnabled }) });
        }
        if (url === '/api/config/core_api') {
            return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ disableTts: serverDisableTts }) });
        }
        if (url === '/api/config/tts_mute' && opts.method === 'POST') {
            serverDisableTts = JSON.parse(opts.body).muted === true;
            return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ success: true }) });
        }
        return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ success: true, enabled: serverScreenshotEnabled }) });
    });

    const winB = createBusWindow(2, 'full-chat', (url, opts = {}) => {
        if (url === '/api/screenshot/available') {
            probeCallsB += 1;
            return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ available: true, enabled: serverScreenshotEnabled }) });
        }
        if (url === '/api/config/core_api') {
            return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ disableTts: serverDisableTts }) });
        }
        if (url === '/api/config/tts_mute' && opts.method === 'POST') {
            return new Promise((resolve) => { pendingTtsPostB = resolve; });
        }
        if (url === '/api/screenshot/settings' && opts.method === 'POST') {
            return new Promise((resolve) => { pendingShotPostB = resolve; });
        }
        return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ success: true }) });
    });

    await winA.store.read();
    await winB.store.read();
    const notesB = [];
    winB.store.subscribe((d) => notesB.push(plain(d)));

    // 1) Backend toggle disableTts propagates across isolated partitions via CrossWindowBus via authoritative GET with zero echo.
    const pubBefore = published.length;
    await winA.store.set('disableTts', true);
    await new Promise((r) => setImmediate(r));
    await new Promise((r) => setImmediate(r));
    assert.equal(winB.store.get('disableTts'), true);
    assert.equal(notesB.at(-1).key, 'disableTts');
    assert.equal(notesB.at(-1).external, true);
    assert.equal(published.length, pubBefore + 1, 'receiver must not echo store-sync back over CrossWindowBus');

    // Out-of-order stale Bus boolean (false) while server truth is true must NOT overwrite winB.
    winB.store.applyExternalSync({
        hydrated: true,
        explicitDirtyKeys: ['disableTts'],
        values: { disableTts: false },
    });
    await new Promise((r) => setImmediate(r));
    await new Promise((r) => setImmediate(r));
    assert.equal(winB.store.get('disableTts'), true, 'stale out-of-order Bus boolean must reconcile against authoritative GET and keep true');

    // 2) C9 deferred reconciliation for disableTts: winB settles at false, starts pending set(true),
    // while winA commits disableTts=true; winB POST fails 500 -> reconciles server truth true.
    await winA.store.set('disableTts', false);
    await new Promise((r) => setImmediate(r));
    await new Promise((r) => setImmediate(r));
    assert.equal(winB.store.get('disableTts'), false);
    const pendingSetB = winB.store.set('disableTts', true);
    await new Promise((r) => setImmediate(r));
    assert.equal(winB.store.isPending('disableTts'), true);
    await winA.store.set('disableTts', true);
    assert.equal(winB.store.isPending('disableTts'), true);
    pendingTtsPostB({ ok: false, status: 500, json: () => Promise.resolve({ success: false }) });
    const resB = plain(await pendingSetB);
    await new Promise((r) => setImmediate(r));
    await new Promise((r) => setImmediate(r));
    assert.deepEqual(resB, { ok: false });
    assert.equal(winB.store.isPending('disableTts'), false);
    assert.equal(winB.store.get('disableTts'), true, 'C9: failed local POST must reconcile deferred remote disableTts=true via server GET instead of stale pre-edit false');

    // 3) Same-partition noticeId dedup: storage event carrying same noticeId as bus notice must NOT double-probe!
    const probesBeforeDedup = probeCallsB;
    serverScreenshotEnabled = true;
    await winA.store.set('screenshotLocalSave', true);
    await new Promise((r) => setImmediate(r));
    await new Promise((r) => setImmediate(r));
    assert.equal(probeCallsB, probesBeforeDedup + 1, 'bus notice triggers exactly 1 availability probe');
    const rawNotice = winA.storage.get('nekoScreenshotLocalSaveSync');
    assert.ok(rawNotice && JSON.parse(rawNotice).noticeId, 'notice must carry a shared noticeId');
    winB.win.dispatchEvent({ type: 'storage', key: 'nekoScreenshotLocalSaveSync', newValue: rawNotice });
    await new Promise((r) => setImmediate(r));
    assert.equal(probeCallsB, probesBeforeDedup + 1, 'duplicate storage event with same noticeId must be deduplicated');

    // 4) C9 screenshotLocalSave deferred refresh when remote bus notice arrives during a succeeding local POST.
    const probesBeforeC9Shot = probeCallsB;
    const shotSetB = winB.store.set('screenshotLocalSave', false);
    await new Promise((r) => setImmediate(r));
    assert.equal(winB.store.isPending('screenshotLocalSave'), true);
    // While winB's POST(false) is in flight, winA commits true and broadcasts bus notice -> winB defers refresh!
    serverScreenshotEnabled = true;
    await winA.store.set('screenshotLocalSave', true);
    await new Promise((r) => setImmediate(r));
    assert.equal(probeCallsB, probesBeforeC9Shot, 'must not probe mid-flight while local screenshotLocalSave POST is pending');
    // Now winB's POST returns 200 OK -> settles -> fires deferred refresh probe and converges to server truth (true)!
    pendingShotPostB({ ok: true, status: 200, json: () => Promise.resolve({ success: true, enabled: false }) });
    await shotSetB;
    await new Promise((r) => setImmediate(r));
    await new Promise((r) => setImmediate(r));
    assert.equal(probeCallsB, probesBeforeC9Shot + 1, 'C9: deferred screenshotLocalSave bus notice must trigger 1 refresh probe after succeeding POST settles');
    assert.equal(winB.store.get('screenshotLocalSave'), true);
});

test('1B-B1c #706 #4 & #709 #3: screenshotLocalSave HTTP 500 reconciles once (standalone & single-flight), timeout GET is not overwritten by older deferred Bus sync, slow 200 reconciles server truth, stale seq=1 deferred clears on seq=2, and privacyMode alias notifies symmetrically', async () => {
    const busSrc = foundationScript('cross-window-bus');
    const published = [];
    const peers = new Map();
    let msgSeq = 0;

    function createBusWindow(id, role, fetchImpl) {
        const subscribers = new Set();
        const storage = new Map();
        const listeners = new Map();
        const hostBus = {
            publish(topic, payload, opts) {
                msgSeq += 1;
                const envelope = {
                    protocolVersion: 1,
                    msgId: msgSeq,
                    topic,
                    targetScope: (opts && opts.targetScope) || 'others',
                    senderRole: role,
                    senderId: id,
                    origin: 'http://127.0.0.1:48911',
                    timestamp: Date.now(),
                    payload: plain(payload),
                };
                published.push({ from: id, envelope });
                for (const [peerId, peer] of peers.entries()) {
                    if (peerId === id) continue;
                    for (const sub of [...peer.subscribers]) {
                        if (sub.topic && sub.topic !== topic) continue;
                        sub.fn(plain(envelope));
                    }
                }
                return Promise.resolve({ ok: true, msgId: msgSeq });
            },
            subscribe(topicOrFn, maybeFn) {
                const entry = typeof topicOrFn === 'function'
                    ? { topic: null, fn: topicOrFn }
                    : { topic: topicOrFn, fn: maybeFn };
                subscribers.add(entry);
                return () => subscribers.delete(entry);
            },
        };
        const win = {
            location: { pathname: role === 'pet' ? '/' : '/chat_full', origin: 'http://127.0.0.1:48911' },
            nekoDesktopHost: { bus: hostBus },
            appState: {},
            addEventListener: (type, fn) => { if (!listeners.has(type)) listeners.set(type, []); listeners.get(type).push(fn); },
            removeEventListener: () => {},
            dispatchEvent: (ev) => { (listeners.get(ev.type) || []).forEach((fn) => fn(ev)); return true; },
            saveNEKOSettings: () => {},
            localStorage: {
                getItem: (k) => (storage.has(k) ? storage.get(k) : null),
                setItem: (k, v) => { storage.set(k, String(v)); },
                removeItem: (k) => { storage.delete(k); },
            },
            fetch: fetchImpl,
        };
        const sandbox = {
            window: win,
            document: { readyState: 'complete', addEventListener: () => {} },
            CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init && init.detail; } },
            AbortController,
            setTimeout,
            clearTimeout,
            console: { log() {}, warn() {}, error() {} },
            localStorage: win.localStorage,
            fetch: (...args) => win.fetch(...args),
        };
        vm.createContext(sandbox);
        vm.runInContext(busSrc, sandbox, { filename: 'cross-window-bus.js' });
        vm.runInContext(source, sandbox, { filename: 'app-settings-store.js' });
        const entry = { win, store: win.NekoSettingsStore, subscribers, storage };
        peers.set(id, entry);
        return entry;
    }

    let serverShotEnabled = false;
    let serverDisableTts = false;
    let shotGetCountB = 0;
    let coreApiGetCountB = 0;
    const pendingTtsPostsB = [];
    const pendingShotPostsB = [];

    const winA = createBusWindow(1, 'pet', (url, opts = {}) => {
        if (url === '/api/screenshot/available') {
            return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ available: true, enabled: serverShotEnabled }) });
        }
        if (url === '/api/screenshot/settings' && opts.method === 'POST') {
            serverShotEnabled = JSON.parse(opts.body).enabled === true;
            return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ success: true, enabled: serverShotEnabled }) });
        }
        if (url === '/api/config/core_api') {
            return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ disableTts: serverDisableTts }) });
        }
        if (url === '/api/config/tts_mute' && opts.method === 'POST') {
            serverDisableTts = JSON.parse(opts.body).muted === true;
            return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ success: true }) });
        }
        return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ success: true }) });
    });

    const winB = createBusWindow(2, 'full-chat', (url, opts = {}) => {
        if (url === '/api/screenshot/available') {
            shotGetCountB += 1;
            return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ available: true, enabled: serverShotEnabled }) });
        }
        if (url === '/api/screenshot/settings' && opts.method === 'POST') {
            return new Promise((resolve, reject) => pendingShotPostsB.push({ resolve, reject }));
        }
        if (url === '/api/config/core_api') {
            coreApiGetCountB += 1;
            return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ disableTts: serverDisableTts }) });
        }
        if (url === '/api/config/tts_mute' && opts.method === 'POST') {
            return new Promise((resolve, reject) => pendingTtsPostsB.push({ resolve, reject }));
        }
        return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ success: true }) });
    });

    await winA.store.read();
    await winB.store.read();

    // (1a) #706 #4a standalone (no popup/menu subscriber): screenshotLocalSave HTTP 500 during pending cross-window notice triggers exactly 1 GET and reconciles.
    const getsBeforeStandalone500 = shotGetCountB;
    const shot500Standalone = winB.store.set('screenshotLocalSave', true);
    await new Promise((r) => setImmediate(r));
    await winA.store.set('screenshotLocalSave', true);
    await new Promise((r) => setImmediate(r));
    assert.equal(shotGetCountB, getsBeforeStandalone500);
    pendingShotPostsB.shift().resolve({ ok: false, status: 500, json: () => Promise.resolve({ success: false }) });
    assert.deepEqual(plain(await shot500Standalone), { ok: false });
    await new Promise((r) => setImmediate(r));
    await new Promise((r) => setImmediate(r));
    assert.equal(shotGetCountB, getsBeforeStandalone500 + 1, 'standalone HTTP 500 with pending cross-window notice must reconcile with 1 GET');
    assert.equal(winB.store.get('screenshotLocalSave'), true);

    // (1b) Single-flight coalescing: when popup/menu subscriber ALSO calls refreshScreenshotLocalSave synchronously on settle(false), total GETs remain 1.
    let triggerSubscriberRefresh = true;
    const unsubShot = winB.store.subscribe((d) => {
        if (triggerSubscriberRefresh && d.key === 'screenshotLocalSave' && !d.external && d.ok === false) {
            triggerSubscriberRefresh = false;
            winB.store.refreshScreenshotLocalSave();
        }
    });
    const getsBeforeCoalesced500 = shotGetCountB;
    const shot500Coalesced = winB.store.set('screenshotLocalSave', false);
    await new Promise((r) => setImmediate(r));
    await winA.store.set('screenshotLocalSave', false);
    await new Promise((r) => setImmediate(r));
    assert.equal(shotGetCountB, getsBeforeCoalesced500);
    pendingShotPostsB.shift().resolve({ ok: false, status: 500, json: () => Promise.resolve({ success: false }) });
    assert.deepEqual(plain(await shot500Coalesced), { ok: false });
    await new Promise((r) => setImmediate(r));
    await new Promise((r) => setImmediate(r));
    assert.equal(shotGetCountB, getsBeforeCoalesced500 + 1, 'HTTP 500 with subscriber refresh must coalesce into exactly 1 GET');
    assert.equal(winB.store.get('screenshotLocalSave'), false);
    unsubShot();

    // (2) #706 #4b: disableTts timeout reconcile GET returning server truth (true) must NOT be overwritten by older deferred Bus sync (false).
    serverDisableTts = false;
    await winA.store.set('disableTts', false);
    assert.equal(winB.store.get('disableTts'), false);
    const ttsTimeout = winB.store.set('disableTts', true);
    await new Promise((r) => setImmediate(r));
    // Older peer broadcast arrives while winB POST is in flight -> queued in deferredExternalSync.
    await winA.store.set('disableTts', false);
    // Server actually committed true before winB's POST timed out (status 0).
    serverDisableTts = true;
    pendingTtsPostsB.shift().reject(new Error('network timeout'));
    assert.deepEqual(plain(await ttsTimeout), { ok: false });
    assert.equal(winB.store.get('disableTts'), true, 'freshly reconciled timeout GET truth must NOT be overwritten by older deferred Bus sync');

    // (3) #709 #3a: slow POST returning 200 OK after concurrent peer Bus update must GET-reconcile server truth and broadcast server truth (false), NOT stale local (true).
    const coreGetsBeforeSlow200 = coreApiGetCountB;
    const slow200 = winB.store.set('disableTts', true);
    await new Promise((r) => setImmediate(r));
    // Concurrent peer writes false and broadcasts to winB while winB POST(true) is still in flight.
    await winA.store.set('disableTts', false);
    assert.equal(serverDisableTts, false);
    const pubIdxBeforeSlow200 = published.length;
    pendingTtsPostsB.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ success: true }) });
    assert.deepEqual(plain(await slow200), { ok: true });
    await new Promise((r) => setImmediate(r));
    await new Promise((r) => setImmediate(r));
    assert.equal(coreApiGetCountB, coreGetsBeforeSlow200 + 1, 'slow 200 with concurrent peer sync must trigger authoritative GET reconcile');
    assert.equal(winB.store.get('disableTts'), false, 'winB must converge to server truth false');
    assert.equal(winA.store.get('disableTts'), false, 'winB must NOT pollute winA with stale local true');
    const broadcastsAfter = published.slice(pubIdxBeforeSlow200).filter((p) => p.from === 2 && p.envelope.payload.values && 'disableTts' in p.envelope.payload.values);
    assert.equal(broadcastsAfter.length, 1);
    assert.equal(broadcastsAfter[0].envelope.payload.values.disableTts, false, 'broadcast after slow 200 reconcile must carry server truth false');

    // (4) #709 #3b & pc=4952635800: when peer writes during seq=1 and user starts seq=2,
    // if BOTH seq=1 and seq=2 fail (500), winB reconciles from server via authoritative GET
    // (never sticking at stale pre-edit snapshot AND never blindly replaying seq=1's stale boolean).
    {
        // (4a) Server actually holds true (committed by winA during seq=1) -> seq=2 failure reconciles to true.
        assert.equal(winB.store.get('disableTts'), false);
        const coreGetsBefore4a = coreApiGetCountB;
        const seq1 = winB.store.set('disableTts', true);
        await new Promise((r) => setImmediate(r));
        await winA.store.set('disableTts', true);
        assert.equal(serverDisableTts, true);
        const seq2 = winB.store.set('disableTts', false);
        await new Promise((r) => setImmediate(r));
        pendingTtsPostsB.shift().resolve({ ok: false, status: 500, json: () => Promise.resolve({ success: false }) });
        assert.deepEqual(plain(await seq1), { ok: false, stale: true });
        await new Promise((r) => setImmediate(r));
        pendingTtsPostsB.shift().resolve({ ok: false, status: 500, json: () => Promise.resolve({ success: false }) });
        assert.deepEqual(plain(await seq2), { ok: false });
        await new Promise((r) => setImmediate(r));
        await new Promise((r) => setImmediate(r));
        assert.equal(coreApiGetCountB, coreGetsBefore4a + 1, 'seq1->peer->seq2 dual failure must trigger 1 authoritative GET');
        assert.equal(winB.store.get('disableTts'), true, 'winB must converge to server truth true instead of stale pre-edit false');

        // (4b) Mirror: server changed back to false after winA's seq=1 notice -> seq=2 failure reconciles to server truth false
        // (proving seq=1's stale deferred boolean is NOT blindly replayed).
        await winA.store.set('disableTts', false);
        await new Promise((r) => setImmediate(r));
        await new Promise((r) => setImmediate(r));
        assert.equal(winB.store.get('disableTts'), false);
        const seq1b = winB.store.set('disableTts', true);
        await new Promise((r) => setImmediate(r));
        await winA.store.set('disableTts', true);
        const seq2b = winB.store.set('disableTts', false);
        await new Promise((r) => setImmediate(r));
        serverDisableTts = false;
        pendingTtsPostsB.shift().resolve({ ok: false, status: 500, json: () => Promise.resolve({ success: false }) });
        assert.deepEqual(plain(await seq1b), { ok: false, stale: true });
        await new Promise((r) => setImmediate(r));
        pendingTtsPostsB.shift().resolve({ ok: false, status: 500, json: () => Promise.resolve({ success: false }) });
        assert.deepEqual(plain(await seq2b), { ok: false });
        await new Promise((r) => setImmediate(r));
        await new Promise((r) => setImmediate(r));
        assert.equal(winB.store.get('disableTts'), false, 'seq1->peer->seq2 dual failure must reconcile to live server truth false, not replay seq1 boolean');

        // (4c) Symmetric check for screenshotLocalSave: seq=1 -> peer notice (true) -> seq=2 -> both 500 -> GET reconciles to true.
        assert.equal(winB.store.get('screenshotLocalSave'), false);
        const shotGetsBefore4c = shotGetCountB;
        const shotSeq1 = winB.store.set('screenshotLocalSave', true);
        await new Promise((r) => setImmediate(r));
        await winA.store.set('screenshotLocalSave', true);
        await new Promise((r) => setImmediate(r));
        const shotSeq2 = winB.store.set('screenshotLocalSave', false);
        await new Promise((r) => setImmediate(r));
        pendingShotPostsB.shift().resolve({ ok: false, status: 500, json: () => Promise.resolve({ success: false }) });
        assert.deepEqual(plain(await shotSeq1), { ok: false, stale: true });
        await new Promise((r) => setImmediate(r));
        pendingShotPostsB.shift().resolve({ ok: false, status: 500, json: () => Promise.resolve({ success: false }) });
        assert.deepEqual(plain(await shotSeq2), { ok: false });
        await new Promise((r) => setImmediate(r));
        await new Promise((r) => setImmediate(r));
        assert.equal(shotGetCountB, shotGetsBefore4c + 1, 'screenshotLocalSave seq1->peer->seq2 dual failure must trigger 1 reconcile GET');
        assert.equal(winB.store.get('screenshotLocalSave'), true, 'screenshotLocalSave must converge to server truth true');
    }

    // (5) #709 #3c: applyExternalSync notifies privacyMode <-> proactiveVisionEnabled symmetrically and deduplicates.
    const aliasNotifs = [];
    const unsubAlias = winB.store.subscribe((d) => aliasNotifs.push(plain(d)));
    winB.store.applyExternalSync({
        hydrated: true,
        explicitDirtyKeys: ['privacyMode'],
        values: { privacyMode: true },
    });
    assert.deepEqual(
        aliasNotifs.map((n) => [n.key, n.value]),
        [['privacyMode', true], ['proactiveVisionEnabled', false]],
        'applyExternalSync({ privacyMode: true }) must notify both privacyMode and proactiveVisionEnabled',
    );
    aliasNotifs.length = 0;
    winB.store.applyExternalSync({
        hydrated: true,
        explicitDirtyKeys: ['proactiveVisionEnabled', 'privacyMode'],
        values: { proactiveVisionEnabled: true, privacyMode: false },
    });
    assert.deepEqual(
        aliasNotifs.map((n) => n.key),
        ['proactiveVisionEnabled', 'privacyMode'],
        'applyExternalSync with both alias keys must deduplicate notifications',
    );
    unsubAlias();
});

test('1B-B1c #731 #1a & #1b: screenshotLocalSave post-settle GET 500 or superseded GET must NOT broadcast un-reconciled cache or drop pending broadcast', async () => {
    const busSrc = foundationScript('cross-window-bus');

    function createIsolatedShotEnv() {
        const storage = new Map();
        const listeners = new Map();
        const subscribers = new Set();
        const busPublishes = [];
        const shotEvents = [];
        const pendingPosts = [];
        const pendingGets = [];
        let msgSeq = 0;

        const hostBus = {
            publish(topic, payload, opts) {
                msgSeq += 1;
                const envelope = {
                    msgId: msgSeq,
                    topic,
                    targetScope: (opts && opts.targetScope) || 'others',
                    senderRole: 'pet',
                    senderId: 1,
                    origin: 'http://127.0.0.1:48911',
                    timestamp: Date.now(),
                    payload: plain(payload),
                };
                busPublishes.push(envelope);
                return Promise.resolve({ ok: true, msgId: msgSeq });
            },
            subscribe(topicOrFn, maybeFn) {
                const entry = typeof topicOrFn === 'function'
                    ? { topic: null, fn: topicOrFn }
                    : { topic: topicOrFn, fn: maybeFn };
                subscribers.add(entry);
                return () => subscribers.delete(entry);
            },
        };
        const deliverFromPeer = (payload) => {
            msgSeq += 1;
            const envelope = {
                msgId: msgSeq,
                topic: 'settings-sync',
                targetScope: 'others',
                senderRole: 'full-chat',
                senderId: 2,
                origin: 'http://127.0.0.1:48911',
                timestamp: Date.now(),
                payload: plain(payload),
            };
            for (const sub of [...subscribers]) {
                if (sub.topic && sub.topic !== 'settings-sync') continue;
                sub.fn(plain(envelope));
            }
        };
        const win = {
            location: { pathname: '/', origin: 'http://127.0.0.1:48911' },
            nekoDesktopHost: { bus: hostBus },
            appState: {},
            addEventListener: (type, fn) => {
                if (!listeners.has(type)) listeners.set(type, []);
                listeners.get(type).push(fn);
            },
            removeEventListener: () => {},
            dispatchEvent: (ev) => {
                if (ev && ev.type === 'neko-screenshot-local-save-changed') {
                    shotEvents.push(plain(ev.detail));
                }
                (listeners.get(ev.type) || []).forEach((fn) => fn(ev));
                return true;
            },
            saveNEKOSettings: () => {},
            localStorage: {
                getItem: (k) => (storage.has(k) ? storage.get(k) : null),
                setItem: (k, v) => { storage.set(k, String(v)); },
                removeItem: (k) => { storage.delete(k); },
            },
            fetch(url, opts = {}) {
                if (url === '/api/screenshot/available') {
                    return new Promise((resolve, reject) => pendingGets.push({ resolve, reject }));
                }
                if (url === '/api/screenshot/settings' && opts.method === 'POST') {
                    return new Promise((resolve, reject) => pendingPosts.push({ resolve, reject }));
                }
                return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ success: true }) });
            },
        };
        const sandbox = {
            window: win,
            document: { readyState: 'complete', addEventListener: () => {} },
            CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init && init.detail; } },
            AbortController,
            setTimeout,
            clearTimeout,
            console: { log() {}, warn() {}, error() {} },
            localStorage: win.localStorage,
            fetch: (...args) => win.fetch(...args),
        };
        vm.createContext(sandbox);
        vm.runInContext(busSrc, sandbox, { filename: 'cross-window-bus.js' });
        vm.runInContext(source, sandbox, { filename: 'app-settings-store.js' });
        return { store: win.NekoSettingsStore, deliverFromPeer, busPublishes, shotEvents, pendingPosts, pendingGets };
    }

    // (1a) Post-settle reconcile GET returns HTTP 500 -> must NOT broadcast un-reconciled true or drop pending broadcast flag.
    {
        const env = createIsolatedShotEnv();
        const bootRead = env.store.read();
        await new Promise((r) => setImmediate(r));
        assert.equal(env.pendingGets.length, 1);
        env.pendingGets.shift().resolve({
            ok: true,
            status: 200,
            json: () => Promise.resolve({ available: true, enabled: false }),
        });
        await bootRead;

        const postPromise = env.store.set('screenshotLocalSave', true);
        await new Promise((r) => setImmediate(r));
        assert.equal(env.pendingPosts.length, 1);

        // Concurrent peer B notice arrives while slow POST is in flight.
        env.deliverFromPeer({ kind: 'screenshot-local-save', enabled: false, noticeId: 'B1-500' });

        // Slow POST resolves 200 OK -> onCurrentCommit holds broadcastPending, settle triggers post-settle GET.
        env.pendingPosts.shift().resolve({
            ok: true,
            status: 200,
            json: () => Promise.resolve({ success: true, enabled: true }),
        });
        assert.deepEqual(plain(await postPromise), { ok: true });
        await new Promise((r) => setImmediate(r));
        assert.equal(env.pendingGets.length, 1, 'settle must launch authoritative reconcile GET');
        assert.equal(env.shotEvents.length, 0, 'must not broadcast before reconcile GET settles');
        assert.equal(env.busPublishes.length, 0);

        // Post-settle GET fails with HTTP 500 -> must NOT emit un-reconciled true!
        env.pendingGets.shift().resolve({
            ok: false,
            status: 500,
            json: () => Promise.resolve({ success: false }),
        });
        await new Promise((r) => setImmediate(r));
        await new Promise((r) => setImmediate(r));
        assert.equal(env.shotEvents.length, 0, 'failed post-settle GET 500 must NOT emit neko-screenshot-local-save-changed');
        assert.equal(env.busPublishes.length, 0, 'failed post-settle GET 500 must NOT publish un-reconciled true over Bus');

        // Next successful authoritative notice GET flushes the retained pending broadcast with server truth (false).
        env.deliverFromPeer({ kind: 'screenshot-local-save', enabled: false, noticeId: 'B2-ok' });
        await new Promise((r) => setImmediate(r));
        assert.equal(env.pendingGets.length, 1);
        env.pendingGets.shift().resolve({
            ok: true,
            status: 200,
            json: () => Promise.resolve({ available: true, enabled: false }),
        });
        await new Promise((r) => setImmediate(r));
        await new Promise((r) => setImmediate(r));
        assert.deepEqual(env.shotEvents, [{ enabled: false }], 'subsequent authoritative GET must flush pending broadcast with server truth false');
        assert.equal(env.busPublishes.length, 1);
        assert.equal(env.busPublishes[0].payload.enabled, false);
        assert.equal(env.store.get('screenshotLocalSave'), false);
    }

    // (1b) Post-settle GET #2 superseded by peer C notice C1's GET #3 -> old GET #2 must NOT broadcast true, new GET #3 broadcasts server truth false once.
    {
        const env = createIsolatedShotEnv();
        const bootRead = env.store.read();
        await new Promise((r) => setImmediate(r));
        env.pendingGets.shift().resolve({
            ok: true,
            status: 200,
            json: () => Promise.resolve({ available: true, enabled: false }),
        });
        await bootRead;

        const postPromise = env.store.set('screenshotLocalSave', true);
        await new Promise((r) => setImmediate(r));
        env.deliverFromPeer({ kind: 'screenshot-local-save', enabled: false, noticeId: 'B1-sup' });
        env.pendingPosts.shift().resolve({
            ok: true,
            status: 200,
            json: () => Promise.resolve({ success: true, enabled: true }),
        });
        assert.deepEqual(plain(await postPromise), { ok: true });
        await new Promise((r) => setImmediate(r));
        assert.equal(env.pendingGets.length, 1);
        const get2 = env.pendingGets.shift();

        // While GET #2 is in flight, peer C notice C1 arrives and starts GET #3.
        env.deliverFromPeer({ kind: 'screenshot-local-save', enabled: false, noticeId: 'C1-sup' });
        await new Promise((r) => setImmediate(r));
        assert.equal(env.pendingGets.length, 1, 'C1 must launch a fresh GET #3 instead of coalescing with stale GET #2');
        const get3 = env.pendingGets.shift();

        // Old GET #2 finishes FIRST (returning stale true) -> must NOT clear pending broadcast or emit true!
        get2.resolve({
            ok: true,
            status: 200,
            json: () => Promise.resolve({ available: true, enabled: true }),
        });
        await new Promise((r) => setImmediate(r));
        await new Promise((r) => setImmediate(r));
        assert.equal(env.shotEvents.length, 0, 'superseded GET #2 must NOT emit stale true');
        assert.equal(env.busPublishes.length, 0, 'superseded GET #2 must NOT publish stale true');

        // New GET #3 finishes with authoritative server truth false -> emits false ONCE!
        get3.resolve({
            ok: true,
            status: 200,
            json: () => Promise.resolve({ available: true, enabled: false }),
        });
        await new Promise((r) => setImmediate(r));
        await new Promise((r) => setImmediate(r));
        assert.deepEqual(env.shotEvents, [{ enabled: false }], 'latest authoritative GET #3 must emit authoritative false once');
        assert.equal(env.busPublishes.length, 1);
        assert.equal(env.busPublishes[0].payload.enabled, false);
        assert.equal(env.store.get('screenshotLocalSave'), false);
    }

    // (2) #759 P1 #2: post-settle GET #2 fails 500 -> subsequent Op #2 POST fails 500 -> MUST trigger reconcile GET #3:
    // (2a) reconcile GET #3 ALSO returns 500 -> onCurrentFail must emit 0 events & 0 Bus publishes (never blind-broadcast un-reconciled true).
    // (2b) reconcile GET #3 returns 200 { available: true, enabled: false } -> onCurrentFail broadcasts authoritative false once.
    {
        const envFail = createIsolatedShotEnv();
        const bootRead1 = envFail.store.read();
        await new Promise((r) => setImmediate(r));
        envFail.pendingGets.shift().resolve({
            ok: true,
            status: 200,
            json: () => Promise.resolve({ available: true, enabled: false }),
        });
        await bootRead1;

        const op1 = envFail.store.set('screenshotLocalSave', true);
        await new Promise((r) => setImmediate(r));
        envFail.deliverFromPeer({ kind: 'screenshot-local-save', enabled: false, noticeId: 'P2A-B1' });
        envFail.pendingPosts.shift().resolve({
            ok: true,
            status: 200,
            json: () => Promise.resolve({ success: true, enabled: true }),
        });
        assert.deepEqual(plain(await op1), { ok: true });
        await new Promise((r) => setImmediate(r));
        assert.equal(envFail.pendingGets.length, 1, 'settle must trigger post-settle GET #2');
        envFail.pendingGets.shift().resolve({
            ok: false,
            status: 500,
            json: () => Promise.resolve({ success: false }),
        });
        await new Promise((r) => setImmediate(r));
        await new Promise((r) => setImmediate(r));
        assert.equal(envFail.shotEvents.length, 0);
        assert.equal(envFail.busPublishes.length, 0);

        // Op #2 POST returns 500 -> must trigger reconcile GET #3 because post-settle GET #2 failed!
        const op2 = envFail.store.set('screenshotLocalSave', false);
        await new Promise((r) => setImmediate(r));
        assert.equal(envFail.pendingPosts.length, 1);
        envFail.pendingPosts.shift().resolve({
            ok: false,
            status: 500,
            json: () => Promise.resolve({ success: false }),
        });
        await new Promise((r) => setImmediate(r));
        await new Promise((r) => setImmediate(r));
        assert.equal(envFail.pendingGets.length, 1, 'Op #2 HTTP 500 after failed post-settle GET must trigger reconcile GET #3');
        // Reconcile GET #3 ALSO fails 500 -> must NOT blind-broadcast un-reconciled true!
        envFail.pendingGets.shift().resolve({
            ok: false,
            status: 500,
            json: () => Promise.resolve({ success: false }),
        });
        assert.deepEqual(plain(await op2), { ok: false });
        await new Promise((r) => setImmediate(r));
        assert.equal(envFail.shotEvents.length, 0, 'failed reconcile GET #3 must NOT blind-broadcast un-reconciled true');
        assert.equal(envFail.busPublishes.length, 0, 'failed reconcile GET #3 must NOT publish un-reconciled true over Bus');
    }

    {
        const envOk = createIsolatedShotEnv();
        const bootRead2 = envOk.store.read();
        await new Promise((r) => setImmediate(r));
        envOk.pendingGets.shift().resolve({
            ok: true,
            status: 200,
            json: () => Promise.resolve({ available: true, enabled: false }),
        });
        await bootRead2;

        const op1 = envOk.store.set('screenshotLocalSave', true);
        await new Promise((r) => setImmediate(r));
        envOk.deliverFromPeer({ kind: 'screenshot-local-save', enabled: false, noticeId: 'P2B-B1' });
        envOk.pendingPosts.shift().resolve({
            ok: true,
            status: 200,
            json: () => Promise.resolve({ success: true, enabled: true }),
        });
        assert.deepEqual(plain(await op1), { ok: true });
        await new Promise((r) => setImmediate(r));
        envOk.pendingGets.shift().resolve({
            ok: false,
            status: 500,
            json: () => Promise.resolve({ success: false }),
        });
        await new Promise((r) => setImmediate(r));
        await new Promise((r) => setImmediate(r));

        const op2 = envOk.store.set('screenshotLocalSave', false);
        await new Promise((r) => setImmediate(r));
        envOk.pendingPosts.shift().resolve({
            ok: false,
            status: 500,
            json: () => Promise.resolve({ success: false }),
        });
        await new Promise((r) => setImmediate(r));
        await new Promise((r) => setImmediate(r));
        assert.equal(envOk.pendingGets.length, 1, 'Op #2 HTTP 500 after failed post-settle GET must trigger reconcile GET #3');
        envOk.pendingGets.shift().resolve({
            ok: true,
            status: 200,
            json: () => Promise.resolve({ available: true, enabled: false }),
        });
        assert.deepEqual(plain(await op2), { ok: false });
        await new Promise((r) => setImmediate(r));
        assert.deepEqual(envOk.shotEvents, [{ enabled: false }], 'reconcile GET #3 succeeding with false must broadcast authoritative false once');
        assert.equal(envOk.busPublishes.length, 1);
        assert.equal(envOk.busPublishes[0].payload.enabled, false);
        assert.equal(envOk.store.get('screenshotLocalSave'), false);
    }
});

test('1B-B1c pageProvider.read guards backend GETs and in-memory switches against overwriting in-flight CrossWindowBus sync updates', async () => {
    const busSrc = foundationScript('cross-window-bus');
    const busSubscribers = new Set();
    const hostBus = {
        publish: () => ({ ok: true }),
        subscribe(topicOrFn, maybeFn) {
            const entry = typeof topicOrFn === 'function'
                ? { topic: null, fn: topicOrFn }
                : { topic: topicOrFn, fn: maybeFn };
            busSubscribers.add(entry);
            return () => { busSubscribers.delete(entry); };
        },
    };
    const deliverFromPeer = (payload) => {
        for (const sub of [...busSubscribers]) {
            if (sub.topic && sub.topic !== 'settings-sync') continue;
            sub.fn({
                protocolVersion: 1,
                msgId: 1,
                topic: 'settings-sync',
                senderId: 99,
                senderRole: 'full-chat',
                targetScope: 'others',
                origin: 'http://127.0.0.1:48911',
                payload,
            });
        }
    };

    const pendingByUrl = new Map();
    const enqueuePending = (url) => new Promise((resolve, reject) => {
        if (!pendingByUrl.has(url)) pendingByUrl.set(url, []);
        pendingByUrl.get(url).push({ resolve, reject });
    });
    const listeners = new Map();
    const storage = new Map();
    const win = {
        location: { pathname: '/', origin: 'http://127.0.0.1:48911' },
        nekoDesktopHost: { bus: hostBus },
        appState: { proactiveChatEnabled: false, focusModeEnabled: false },
        addEventListener(type, fn) {
            if (!listeners.has(type)) listeners.set(type, new Set());
            listeners.get(type).add(fn);
        },
        removeEventListener(type, fn) {
            const set = listeners.get(type);
            if (set) set.delete(fn);
        },
        dispatchEvent(evt) {
            const set = listeners.get(evt && evt.type);
            if (set) for (const fn of set) fn(evt);
            return true;
        },
        localStorage: {
            getItem: (k) => (storage.has(k) ? storage.get(k) : null),
            setItem: (k, v) => { storage.set(k, String(v)); },
            removeItem: (k) => { storage.delete(k); },
        },
        fetch(url) {
            if (url === '/api/memory/review_config'
                || url === '/api/memory/powerful_memory_config'
                || url === '/api/config/core_api') {
                return enqueuePending(url);
            }
            if (url === '/api/screenshot/available') {
                return Promise.resolve({
                    ok: true,
                    status: 200,
                    json: () => Promise.resolve({ available: true, enabled: false }),
                });
            }
            return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ success: true }) });
        },
    };
    const sandbox = {
        window: win,
        document: { readyState: 'complete', addEventListener: () => {} },
        CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init && init.detail; } },
        AbortController,
        setTimeout,
        clearTimeout,
        console: { log() {}, warn() {}, error() {} },
        localStorage: win.localStorage,
        fetch: (...args) => win.fetch(...args),
    };
    vm.createContext(sandbox);
    vm.runInContext(busSrc, sandbox, { filename: 'cross-window-bus.js' });
    vm.runInContext(source, sandbox, { filename: 'app-settings-store.js' });
    const store = win.NekoSettingsStore;

    // Start pageProvider.read() so all three backend GETs (#0) are in flight.
    const readPromise = store.read();
    await new Promise((r) => setImmediate(r));
    assert.equal(pendingByUrl.get('/api/memory/review_config').length, 1);
    assert.equal(pendingByUrl.get('/api/memory/powerful_memory_config').length, 1);
    assert.equal(pendingByUrl.get('/api/config/core_api').length, 1);

    // While all three GETs are in flight, peer publishes backend + in-memory settings over CrossWindowBus.
    // For backend keys, applyExternalSync triggers authoritative reconcile GETs (#1);
    // for in-memory keys (proactiveChatEnabled, allowInterrupt), state updates immediately.
    deliverFromPeer({
        kind: 'store-sync',
        hydrated: true,
        explicitDirtyKeys: ['memoryAutoReview', 'memoryStrong', 'disableTts', 'proactiveChatEnabled', 'allowInterrupt'],
        values: {
            memoryAutoReview: true,
            memoryStrong: true,
            disableTts: true,
            proactiveChatEnabled: true,
            allowInterrupt: false,
        },
    });
    await new Promise((r) => setImmediate(r));
    assert.equal(pendingByUrl.get('/api/memory/review_config').length, 2, 'Bus sync must trigger reconcile GET for memoryAutoReview');
    assert.equal(pendingByUrl.get('/api/memory/powerful_memory_config').length, 2, 'Bus sync must trigger reconcile GET for memoryStrong');
    assert.equal(pendingByUrl.get('/api/config/core_api').length, 2, 'Bus sync must trigger reconcile GET for disableTts');
    assert.equal(store.get('proactiveChatEnabled'), true);
    assert.equal(store.get('allowInterrupt'), false);

    // Older in-flight read() GET #0 resolves FIRST with stale false values -> must NOT overwrite and read() waits for reconcile GET #1!
    pendingByUrl.get('/api/memory/review_config').shift().resolve({
        ok: true,
        status: 200,
        json: () => Promise.resolve({ enabled: false }),
    });
    pendingByUrl.get('/api/memory/powerful_memory_config').shift().resolve({
        ok: true,
        status: 200,
        json: () => Promise.resolve({ enabled: false }),
    });
    pendingByUrl.get('/api/config/core_api').shift().resolve({
        ok: true,
        status: 200,
        json: () => Promise.resolve({ disableTts: false }),
    });
    await new Promise((r) => setImmediate(r));

    // Reconcile GET #1 resolves with authoritative true values.
    pendingByUrl.get('/api/memory/review_config').shift().resolve({
        ok: true,
        status: 200,
        json: () => Promise.resolve({ enabled: true }),
    });
    pendingByUrl.get('/api/memory/powerful_memory_config').shift().resolve({
        ok: true,
        status: 200,
        json: () => Promise.resolve({ enabled: true }),
    });
    pendingByUrl.get('/api/config/core_api').shift().resolve({
        ok: true,
        status: 200,
        json: () => Promise.resolve({ disableTts: true }),
    });

    const snapshot = await readPromise;
    assert.equal(store.get('memoryAutoReview'), true, 'stale review_config GET must NOT overwrite newer Bus reconcile memoryAutoReview');
    assert.equal(store.get('memoryStrong'), true, 'stale powerful_memory_config GET must NOT overwrite newer Bus reconcile memoryStrong');
    assert.equal(store.get('disableTts'), true, 'stale core_api GET must NOT overwrite newer Bus reconcile disableTts');
    assert.equal(snapshot.memoryAutoReview, true, 'read() snapshot must reflect authoritative memoryAutoReview');
    assert.equal(snapshot.memoryStrong, true, 'read() snapshot must reflect authoritative memoryStrong');
    assert.equal(snapshot.disableTts, true, 'read() snapshot must reflect authoritative disableTts');
    assert.equal(snapshot.proactiveChatEnabled, true, 'read() snapshot must preserve in-flight Bus proactiveChatEnabled');
    assert.equal(snapshot.allowInterrupt, false, 'read() snapshot must preserve in-flight Bus allowInterrupt');

    // Reverse resolution order: Reconcile GET #1 resolves FIRST with authoritative false,
    // THEN stale read() GET #0 resolves LAST with stale true -> epoch guard MUST block GET #0!
    const readPromise2 = store.read();
    await new Promise((r) => setImmediate(r));
    assert.equal(pendingByUrl.get('/api/memory/review_config').length, 1);
    assert.equal(pendingByUrl.get('/api/memory/powerful_memory_config').length, 1);
    assert.equal(pendingByUrl.get('/api/config/core_api').length, 1);

    deliverFromPeer({
        kind: 'store-sync',
        hydrated: true,
        explicitDirtyKeys: ['memoryAutoReview', 'memoryStrong', 'disableTts'],
        values: {
            memoryAutoReview: false,
            memoryStrong: false,
            disableTts: false,
        },
    });
    await new Promise((r) => setImmediate(r));
    assert.equal(pendingByUrl.get('/api/memory/review_config').length, 2);
    assert.equal(pendingByUrl.get('/api/memory/powerful_memory_config').length, 2);
    assert.equal(pendingByUrl.get('/api/config/core_api').length, 2);

    // Pop reconcile GET #1 FIRST (authoritative false) while read() GET #0 is still pending.
    pendingByUrl.get('/api/memory/review_config').pop().resolve({
        ok: true,
        status: 200,
        json: () => Promise.resolve({ enabled: false }),
    });
    pendingByUrl.get('/api/memory/powerful_memory_config').pop().resolve({
        ok: true,
        status: 200,
        json: () => Promise.resolve({ enabled: false }),
    });
    pendingByUrl.get('/api/config/core_api').pop().resolve({
        ok: true,
        status: 200,
        json: () => Promise.resolve({ disableTts: false }),
    });
    await new Promise((r) => setImmediate(r));
    await new Promise((r) => setImmediate(r));
    assert.equal(store.get('memoryAutoReview'), false);
    assert.equal(store.get('memoryStrong'), false);
    assert.equal(store.get('disableTts'), false);

    // Now stale read() GET #0 resolves LAST with stale true -> epoch guard MUST reject it!
    pendingByUrl.get('/api/memory/review_config').shift().resolve({
        ok: true,
        status: 200,
        json: () => Promise.resolve({ enabled: true }),
    });
    pendingByUrl.get('/api/memory/powerful_memory_config').shift().resolve({
        ok: true,
        status: 200,
        json: () => Promise.resolve({ enabled: true }),
    });
    pendingByUrl.get('/api/config/core_api').shift().resolve({
        ok: true,
        status: 200,
        json: () => Promise.resolve({ disableTts: true }),
    });

    const snapshot2 = await readPromise2;
    assert.equal(store.get('memoryAutoReview'), false, 'late stale read() GET #0 must NOT overwrite settled Bus reconcile memoryAutoReview');
    assert.equal(store.get('memoryStrong'), false, 'late stale read() GET #0 must NOT overwrite settled Bus reconcile memoryStrong');
    assert.equal(store.get('disableTts'), false, 'late stale read() GET #0 must NOT overwrite settled Bus reconcile disableTts');
    assert.equal(snapshot2.memoryAutoReview, false);
    assert.equal(snapshot2.memoryStrong, false);
    assert.equal(snapshot2.disableTts, false);
});

test('1B-B1c pc=4952635785 & pc=4952635815: public refreshScreenshotLocalSave flushes pending broadcast once on authoritative success; backend reconcile GET 500 retries bounded without unconfirmed broadcast and cancels retry on new set', async () => {
    const busSrc = foundationScript('cross-window-bus');

    // (A) pc=4952635785: public refreshScreenshotLocalSave() flushes pending broadcast after failed post-settle GET.
    {
        const busPublishes = [];
        const shotEvents = [];
        const pendingShotGets = [];
        const pendingShotPosts = [];
        const subscribers = new Set();
        const storage = new Map();
        const listeners = new Map();
        const hostBus = {
            publish(topic, payload) {
                busPublishes.push({ topic, payload: plain(payload) });
                return Promise.resolve({ ok: true });
            },
            subscribe(topicOrFn, maybeFn) {
                const entry = typeof topicOrFn === 'function'
                    ? { topic: null, fn: topicOrFn }
                    : { topic: topicOrFn, fn: maybeFn };
                subscribers.add(entry);
                return () => subscribers.delete(entry);
            },
        };
        const win = {
            location: { pathname: '/', origin: 'http://127.0.0.1:48911' },
            nekoDesktopHost: { bus: hostBus },
            appState: {},
            addEventListener: (t, fn) => { if (!listeners.has(t)) listeners.set(t, []); listeners.get(t).push(fn); },
            removeEventListener: () => {},
            dispatchEvent: (ev) => {
                if (ev.type === 'neko-screenshot-local-save-changed') shotEvents.push(plain(ev.detail));
                (listeners.get(ev.type) || []).forEach((fn) => fn(ev));
                return true;
            },
            localStorage: {
                getItem: (k) => (storage.has(k) ? storage.get(k) : null),
                setItem: (k, v) => { storage.set(k, String(v)); },
                removeItem: (k) => { storage.delete(k); },
            },
            fetch(url, opts = {}) {
                if (url === '/api/screenshot/available') {
                    return new Promise((resolve, reject) => pendingShotGets.push({ resolve, reject }));
                }
                if (url === '/api/screenshot/settings' && opts.method === 'POST') {
                    return new Promise((resolve, reject) => pendingShotPosts.push({ resolve, reject }));
                }
                return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ success: true }) });
            },
        };
        const sandbox = {
            window: win,
            document: { readyState: 'complete', addEventListener: () => {} },
            CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init && init.detail; } },
            AbortController,
            setTimeout,
            clearTimeout,
            console: { log() {}, warn() {}, error() {} },
            localStorage: win.localStorage,
            fetch: (...args) => win.fetch(...args),
        };
        vm.createContext(sandbox);
        vm.runInContext(busSrc, sandbox, { filename: 'cross-window-bus.js' });
        vm.runInContext(source, sandbox, { filename: 'app-settings-store.js' });
        const store = win.NekoSettingsStore;

        // Initial read
        const r0 = store.read();
        await new Promise((r) => setImmediate(r));
        pendingShotGets.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ available: true, enabled: false }) });
        await r0;

        // Local POST(true) is in flight while a remote peer notice arrives -> POST returns 200 -> post-settle GET fails 500 -> pending broadcast held.
        const op = store.set('screenshotLocalSave', true);
        await new Promise((r) => setImmediate(r));
        for (const sub of subscribers) {
            if (sub.topic && sub.topic !== 'settings-sync') continue;
            sub.fn({
                protocolVersion: 1,
                msgId: 10,
                topic: 'settings-sync',
                senderId: 88,
                senderRole: 'full-chat',
                targetScope: 'others',
                origin: 'http://127.0.0.1:48911',
                payload: { kind: 'screenshot-local-save', noticeId: 'peer-n1', enabled: false },
            });
        }
        pendingShotPosts.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ success: true, enabled: true }) });
        assert.deepEqual(plain(await op), { ok: true });
        await new Promise((r) => setImmediate(r));
        assert.equal(pendingShotGets.length, 1);
        pendingShotGets.shift().resolve({ ok: false, status: 500, json: () => Promise.resolve({ success: false }) });
        await new Promise((r) => setImmediate(r));
        await new Promise((r) => setImmediate(r));
        assert.equal(busPublishes.length, 0, 'failed post-settle GET must NOT broadcast unconfirmed cache');
        assert.equal(shotEvents.length, 0);

        // Public refreshScreenshotLocalSave() failing 500 must STILL NOT flush broadcast.
        const refFail = store.refreshScreenshotLocalSave();
        await new Promise((r) => setImmediate(r));
        pendingShotGets.shift().resolve({ ok: false, status: 500, json: () => Promise.resolve({ success: false }) });
        await refFail;
        assert.equal(busPublishes.length, 0, 'failed public refresh must NOT flush pending broadcast');

        // Public refreshScreenshotLocalSave() succeeding 200 MUST flush pending broadcast exactly once with authoritative server value!
        const refOk = store.refreshScreenshotLocalSave();
        await new Promise((r) => setImmediate(r));
        pendingShotGets.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ available: true, enabled: false }) });
        await refOk;
        assert.equal(store.get('screenshotLocalSave'), false);
        assert.equal(busPublishes.length, 1, 'authoritative public refresh must flush pending broadcast once');
        assert.equal(busPublishes[0].payload.enabled, false);
        assert.deepEqual(shotEvents, [{ enabled: false }]);

        // A second public refresh must NOT re-broadcast.
        const ref2 = store.refreshScreenshotLocalSave();
        await new Promise((r) => setImmediate(r));
        pendingShotGets.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ available: true, enabled: false }) });
        await ref2;
        assert.equal(busPublishes.length, 1, 'subsequent refresh must not duplicate already-flushed broadcast');
    }

    // (B) pc=4952635815: reconcileBackendSyncKeyAfterSettle GET 500 schedules bounded retry (1500ms),
    // holds broadcast until retry succeeds, and cancels retry if a new local set() starts.
    {
        const busPublishes = [];
        const pendingCoreGets = [];
        const pendingTtsPosts = [];
        const activeTimers = new Map();
        const clearedTimers = new Set();
        let nextTimerId = 1;
        const subscribers = new Set();
        const storage = new Map();
        const listeners = new Map();
        const hostBus = {
            publish(topic, payload) {
                busPublishes.push({ topic, payload: plain(payload) });
                return Promise.resolve({ ok: true });
            },
            subscribe(topicOrFn, maybeFn) {
                const entry = typeof topicOrFn === 'function'
                    ? { topic: null, fn: topicOrFn }
                    : { topic: topicOrFn, fn: maybeFn };
                subscribers.add(entry);
                return () => subscribers.delete(entry);
            },
        };
        const win = {
            location: { pathname: '/', origin: 'http://127.0.0.1:48911' },
            nekoDesktopHost: { bus: hostBus },
            appState: {},
            addEventListener: (t, fn) => { if (!listeners.has(t)) listeners.set(t, []); listeners.get(t).push(fn); },
            removeEventListener: () => {},
            dispatchEvent: (ev) => { (listeners.get(ev.type) || []).forEach((fn) => fn(ev)); return true; },
            localStorage: {
                getItem: (k) => (storage.has(k) ? storage.get(k) : null),
                setItem: (k, v) => { storage.set(k, String(v)); },
                removeItem: (k) => { storage.delete(k); },
            },
            fetch(url, opts = {}) {
                if (url === '/api/config/core_api') {
                    return new Promise((resolve, reject) => pendingCoreGets.push({ resolve, reject }));
                }
                if (url === '/api/config/tts_mute' && opts.method === 'POST') {
                    return new Promise((resolve, reject) => pendingTtsPosts.push({ resolve, reject }));
                }
                if (url === '/api/screenshot/available') {
                    return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ available: true, enabled: false }) });
                }
                return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ success: true }) });
            },
        };
        const sandbox = {
            window: win,
            document: { readyState: 'complete', addEventListener: () => {} },
            CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init && init.detail; } },
            AbortController,
            setTimeout: (fn, ms) => {
                const id = nextTimerId++;
                activeTimers.set(id, { fn, ms });
                return id;
            },
            clearTimeout: (id) => {
                if (activeTimers.has(id)) {
                    activeTimers.delete(id);
                    clearedTimers.add(id);
                }
            },
            console: { log() {}, warn() {}, error() {} },
            localStorage: win.localStorage,
            fetch: (...args) => win.fetch(...args),
        };
        vm.createContext(sandbox);
        vm.runInContext(busSrc, sandbox, { filename: 'cross-window-bus.js' });
        vm.runInContext(source, sandbox, { filename: 'app-settings-store.js' });
        const store = win.NekoSettingsStore;

        // Initial read
        const r0 = store.read();
        await new Promise((r) => setImmediate(r));
        pendingCoreGets.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ disableTts: false }) });
        await r0;

        // Local POST(true) + concurrent peer Bus update -> POST 200 -> post-settle GET returns 500 ->
        // ZERO unconfirmed broadcasts + schedules 1500ms retry timer!
        const op1 = store.set('disableTts', true);
        await new Promise((r) => setImmediate(r));
        for (const sub of subscribers) {
            if (sub.topic && sub.topic !== 'settings-sync') continue;
            sub.fn({
                protocolVersion: 1,
                msgId: 20,
                topic: 'settings-sync',
                senderId: 88,
                senderRole: 'full-chat',
                targetScope: 'others',
                origin: 'http://127.0.0.1:48911',
                payload: { kind: 'store-sync', hydrated: true, explicitDirtyKeys: ['disableTts'], values: { disableTts: false } },
            });
        }
        pendingTtsPosts.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ success: true }) });
        assert.deepEqual(plain(await op1), { ok: true });
        await new Promise((r) => setImmediate(r));
        assert.equal(pendingCoreGets.length, 1);
        pendingCoreGets.shift().resolve({ ok: false, status: 500, json: () => Promise.resolve({ success: false }) });
        await new Promise((r) => setImmediate(r));
        await new Promise((r) => setImmediate(r));
        assert.equal(busPublishes.length, 0, 'failed backend reconcile GET 500 must NOT broadcast unconfirmed value');
        const retryEntries = Array.from(activeTimers.entries()).filter(([, t]) => t.ms === 1500);
        assert.equal(retryEntries.length, 1, 'failed backend reconcile GET 500 must schedule 1500ms retry timer');

        // Trigger retry -> GET 200 OK returns authoritative server false -> converges and broadcasts once!
        const [retryId, retryObj] = retryEntries[0];
        activeTimers.delete(retryId);
        retryObj.fn();
        await new Promise((r) => setImmediate(r));
        assert.equal(pendingCoreGets.length, 1, 'retry timer must fire authoritative GET');
        pendingCoreGets.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ disableTts: false }) });
        await new Promise((r) => setImmediate(r));
        await new Promise((r) => setImmediate(r));
        assert.equal(store.get('disableTts'), false, 'retry GET 200 must converge disableTts to server truth false');
        assert.equal(busPublishes.length, 1, 'retry GET 200 must flush pending authoritative broadcast once');
        assert.equal(busPublishes[0].payload.values.disableTts, false);

        // Verify a new local set() cancels an active retry timer.
        for (const sub of subscribers) {
            if (sub.topic && sub.topic !== 'settings-sync') continue;
            sub.fn({
                protocolVersion: 1,
                msgId: 21,
                topic: 'settings-sync',
                senderId: 88,
                senderRole: 'full-chat',
                targetScope: 'others',
                origin: 'http://127.0.0.1:48911',
                payload: { kind: 'store-sync', hydrated: true, explicitDirtyKeys: ['disableTts'], values: { disableTts: true } },
            });
        }
        await new Promise((r) => setImmediate(r));
        pendingCoreGets.shift().resolve({ ok: false, status: 500, json: () => Promise.resolve({ success: false }) });
        await new Promise((r) => setImmediate(r));
        await new Promise((r) => setImmediate(r));
        const retryAfterBusFail = Array.from(activeTimers.entries()).filter(([, t]) => t.ms === 1500);
        assert.equal(retryAfterBusFail.length, 1);
        const cancelTargetId = retryAfterBusFail[0][0];

        const op2 = store.set('disableTts', true);
        assert.equal(clearedTimers.has(cancelTargetId), true, 'new local set() must cancel pending backend reconcile retry timer');
        await new Promise((r) => setImmediate(r));
        pendingTtsPosts.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ success: true }) });
        assert.deepEqual(plain(await op2), { ok: true });
    }
});

test('1B-B1c Round 7 (#828 P1-2 & #829): backendRefreshSeq blocks stale reconcile overwrite/retry after newer read(), preserves R1 when read() 503s, and resyncSnapshot awaits newer retry R2', async () => {
    const busSrc = foundationScript('cross-window-bus');

    function createStoreHarness() {
        const listeners = new Map();
        const subscribers = new Set();
        const busPublishes = [];
        const pendingCoreGets = [];
        const pendingReviewGets = [];
        const pendingReviewPosts = [];
        const activeTimers = new Map();
        let nextTimerId = 1;
        const notifications = [];

        const hostBus = {
            publish(topic, payload, opts) {
                busPublishes.push({ topic, payload, opts });
                return Promise.resolve({ ok: true, deliveredCount: 1 });
            },
            subscribe(topicOrFn, maybeFn) {
                const entry = typeof topicOrFn === 'function' ? { topic: null, fn: topicOrFn } : { topic: topicOrFn, fn: maybeFn };
                subscribers.add(entry);
                return () => subscribers.delete(entry);
            },
        };
        const storage = new Map();
        const win = {
            location: { pathname: '/', origin: 'http://127.0.0.1:48911' },
            nekoDesktopHost: { bus: hostBus },
            appState: {},
            addEventListener: (t, fn) => { if (!listeners.has(t)) listeners.set(t, []); listeners.get(t).push(fn); },
            removeEventListener: () => {},
            dispatchEvent: (ev) => { (listeners.get(ev.type) || []).forEach((fn) => fn(ev)); return true; },
            localStorage: {
                getItem: (k) => (storage.has(k) ? storage.get(k) : null),
                setItem: (k, v) => { storage.set(k, String(v)); },
                removeItem: (k) => { storage.delete(k); },
            },
            fetch(url, opts = {}) {
                if (url === '/api/config/core_api') {
                    return new Promise((resolve, reject) => pendingCoreGets.push({ resolve, reject }));
                }
                if (url === '/api/memory/review_config' && opts.method === 'POST') {
                    return new Promise((resolve, reject) => pendingReviewPosts.push({ resolve, reject }));
                }
                if (url === '/api/memory/review_config') {
                    return new Promise((resolve, reject) => pendingReviewGets.push({ resolve, reject }));
                }
                if (url === '/api/memory/powerful_memory_config') {
                    return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ enabled: false }) });
                }
                if (url === '/api/screenshot/available') {
                    return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ available: true, enabled: false }) });
                }
                return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ success: true }) });
            },
        };
        const sandbox = {
            window: win,
            document: { readyState: 'complete', addEventListener: () => {} },
            CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init && init.detail; } },
            AbortController,
            setTimeout: (fn, ms) => {
                const id = nextTimerId++;
                activeTimers.set(id, { fn, ms });
                return id;
            },
            clearTimeout: (id) => { activeTimers.delete(id); },
            console: { log() {}, warn() {}, error() {} },
            localStorage: win.localStorage,
            fetch: (...args) => win.fetch(...args),
        };
        vm.createContext(sandbox);
        vm.runInContext(busSrc, sandbox, { filename: 'cross-window-bus.js' });
        vm.runInContext(source, sandbox, { filename: 'app-settings-store.js' });
        const store = win.NekoSettingsStore;
        store.subscribe((detail) => notifications.push(detail));

        const deliverBus = (key, val, msgId) => {
            for (const sub of subscribers) {
                if (sub.topic && sub.topic !== 'settings-sync') continue;
                sub.fn({
                    protocolVersion: 1,
                    msgId,
                    topic: 'settings-sync',
                    senderId: 91,
                    senderRole: 'full-chat',
                    targetScope: 'others',
                    origin: 'http://127.0.0.1:48911',
                    payload: { kind: 'store-sync', hydrated: true, explicitDirtyKeys: [key], values: { [key]: val } },
                });
            }
        };
        return { store, pendingCoreGets, pendingReviewGets, pendingReviewPosts, activeTimers, notifications, busPublishes, deliverBus };
    }

    // Case 3A: Bus starts R1 (disableTts), concurrent store.read() starts GET #2 and resolves FIRST with false
    // (must NOT deadlock awaiting stale R1), then late R1 resolves stale true -> MUST NOT overwrite or notify!
    {
        const h = createStoreHarness();
        h.deliverBus('disableTts', true, 101);
        await new Promise((r) => setImmediate(r));
        assert.equal(h.pendingCoreGets.length, 1);
        const r1Get = h.pendingCoreGets.shift();

        const readPromise = h.store.read();
        await new Promise((r) => setImmediate(r));
        assert.equal(h.pendingCoreGets.length, 1);
        const readGet = h.pendingCoreGets.shift();
        h.pendingReviewGets.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ enabled: false }) });

        // Newer read() GET #2 resolves FIRST with disableTts=false.
        readGet.resolve({ ok: true, status: 200, json: () => Promise.resolve({ disableTts: false }) });
        const snap = await readPromise;
        assert.equal(snap.disableTts, false, 'Case 3A: read() must resolve immediately without blocking on superseded R1');
        assert.equal(h.store.get('disableTts'), false);
        h.notifications.length = 0;

        // Stale R1 resolves LATE with true -> MUST be dropped!
        r1Get.resolve({ ok: true, status: 200, json: () => Promise.resolve({ disableTts: true }) });
        await new Promise((r) => setImmediate(r));
        await new Promise((r) => setImmediate(r));
        assert.equal(h.store.get('disableTts'), false, 'Case 3A: stale R1 must NOT overwrite newer read() value');
        assert.equal(h.notifications.length, 0, 'Case 3A: stale R1 must NOT emit external notification');
    }

    // Case 3B: Bus starts R1 (memoryAutoReview), newer read() resolves FIRST with false,
    // then late R1 resolves 503 -> MUST NOT schedule spurious 1500ms retry timer!
    {
        const h = createStoreHarness();
        h.deliverBus('memoryAutoReview', true, 102);
        await new Promise((r) => setImmediate(r));
        assert.equal(h.pendingReviewGets.length, 1);
        const r1Get = h.pendingReviewGets.shift();

        const readPromise = h.store.read();
        await new Promise((r) => setImmediate(r));
        assert.equal(h.pendingReviewGets.length, 1);
        const readGet = h.pendingReviewGets.shift();
        h.pendingCoreGets.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ disableTts: false }) });

        readGet.resolve({ ok: true, status: 200, json: () => Promise.resolve({ enabled: false }) });
        const snap = await readPromise;
        assert.equal(snap.memoryAutoReview, false);

        const retriesBefore = Array.from(h.activeTimers.values()).filter((t) => t.ms === 1500);
        assert.equal(retriesBefore.length, 0);

        r1Get.resolve({ ok: false, status: 503, json: () => Promise.resolve({ success: false }) });
        await new Promise((r) => setImmediate(r));
        await new Promise((r) => setImmediate(r));
        const retriesAfter = Array.from(h.activeTimers.values()).filter((t) => t.ms === 1500);
        assert.equal(retriesAfter.length, 0, 'Case 3B: late 503 from superseded R1 must NOT schedule spurious retry timer');
    }

    // Case 3C: If concurrent read() itself fails with 503, it must NOT invalidate in-flight R1 or kill its pending broadcast!
    {
        const h = createStoreHarness();
        const op = h.store.set('memoryAutoReview', true);
        await new Promise((r) => setImmediate(r));
        h.deliverBus('memoryAutoReview', false, 103);
        h.pendingReviewPosts.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ success: true }) });
        assert.deepEqual(plain(await op), { ok: true });
        await new Promise((r) => setImmediate(r));
        assert.equal(h.pendingReviewGets.length, 1, 'post-settle R1 with broadcast:true must be in flight');
        const r1Get = h.pendingReviewGets.shift();

        const readPromise = h.store.read();
        await new Promise((r) => setImmediate(r));
        const readGet = h.pendingReviewGets.shift();
        h.pendingCoreGets.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ disableTts: false }) });

        // read() fails 503 first -> must NOT bump backendRefreshSeq!
        readGet.resolve({ ok: false, status: 503, json: () => Promise.resolve({ success: false }) });
        await readPromise;
        assert.equal(h.busPublishes.length, 0);

        // Now R1 resolves 200 OK with true -> MUST still commit AND flush the pending authoritative broadcast!
        r1Get.resolve({ ok: true, status: 200, json: () => Promise.resolve({ enabled: true }) });
        await new Promise((r) => setImmediate(r));
        await new Promise((r) => setImmediate(r));
        assert.equal(h.store.get('memoryAutoReview'), true, 'Case 3C: failed read() 503 must NOT kill in-flight R1');
        assert.equal(h.busPublishes.length, 1, 'Case 3C: R1 must still flush pending broadcast after failed read() 503');
        assert.equal(h.busPublishes[0].payload.values.memoryAutoReview, true);
    }

    // Case 3D: Same-epoch retry R2 starts DURING read() -> read() resolves stale true before R2 resolves false ->
    // resyncSnapshot must await R2 and return snapshot.memoryAutoReview === false!
    {
        const h = createStoreHarness();
        h.deliverBus('memoryAutoReview', false, 104);
        await new Promise((r) => setImmediate(r));
        // R1 fails 503 -> schedules 1500ms retry T1.
        h.pendingReviewGets.shift().resolve({ ok: false, status: 503, json: () => Promise.resolve({ success: false }) });
        await new Promise((r) => setImmediate(r));
        await new Promise((r) => setImmediate(r));
        const retryEntry = Array.from(h.activeTimers.entries()).find(([, t]) => t.ms === 1500);
        assert.ok(retryEntry, 'R1 503 must schedule retry T1');

        // Start read() before T1 fires -> captures readRefreshSeqAtStart = 1.
        const readPromise = h.store.read();
        await new Promise((r) => setImmediate(r));
        const readGet = h.pendingReviewGets.shift();
        h.pendingCoreGets.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ disableTts: false }) });

        // T1 fires DURING read() at same epoch -> launches newer R2 (reqSeq = 2).
        const [t1Id, t1Obj] = retryEntry;
        h.activeTimers.delete(t1Id);
        t1Obj.fn();
        await new Promise((r) => setImmediate(r));
        assert.equal(h.pendingReviewGets.length, 1, 'T1 must launch retry R2');
        const r2Get = h.pendingReviewGets.shift();

        // Older read() GET returns stale true FIRST -> must NOT overwrite and must await R2!
        let readSettled = false;
        readPromise.then(() => { readSettled = true; });
        readGet.resolve({ ok: true, status: 200, json: () => Promise.resolve({ enabled: true }) });
        await new Promise((r) => setImmediate(r));
        await new Promise((r) => setImmediate(r));
        assert.equal(readSettled, false, 'Case 3D: read() must await newer same-epoch retry R2 before resolving');

        r2Get.resolve({ ok: true, status: 200, json: () => Promise.resolve({ enabled: false }) });
        const snap = await readPromise;
        assert.equal(snap.memoryAutoReview, false, 'Case 3D: read() snapshot must reflect authoritative retry R2 value false');
        assert.equal(h.store.get('memoryAutoReview'), false);
    }

    // Case 3E: memory() finishes 503 BEFORE T1 fires (so memory() does NOT call awaitReconcileIfAny),
    // then T1 launches newer same-epoch retry R2 while core GET is still in flight ->
    // resyncSnapshot's newerReconcileStarted MUST await R2 before settling read()!
    {
        const h = createStoreHarness();
        h.deliverBus('memoryAutoReview', false, 105);
        await new Promise((r) => setImmediate(r));
        h.pendingReviewGets.shift().resolve({ ok: false, status: 503, json: () => Promise.resolve({ success: false }) });
        await new Promise((r) => setImmediate(r));
        await new Promise((r) => setImmediate(r));
        const retryEntry = Array.from(h.activeTimers.entries()).find(([, t]) => t.ms === 1500);
        assert.ok(retryEntry, 'Case 3E: R1 503 must schedule retry T1');

        const readPromise = h.store.read();
        await new Promise((r) => setImmediate(r));
        const readReviewGet = h.pendingReviewGets.shift();
        const readCoreGet = h.pendingCoreGets.shift();

        // memory() GET fails 503 FIRST while core GET is still pending (no awaitReconcileIfAny called!).
        readReviewGet.resolve({ ok: false, status: 503, json: () => Promise.resolve({ success: false }) });
        await new Promise((r) => setImmediate(r));
        await new Promise((r) => setImmediate(r));

        // Now T1 fires -> launches R2 (reqSeq = 2 > readRefreshSeqsAtStart = 1) at SAME epoch!
        const [t1Id, t1Obj] = retryEntry;
        h.activeTimers.delete(t1Id);
        t1Obj.fn();
        await new Promise((r) => setImmediate(r));
        assert.equal(h.pendingReviewGets.length, 1, 'Case 3E: T1 must launch retry R2');
        const r2Get = h.pendingReviewGets.shift();

        // Now core GET resolves -> Promise.all finishes and enters resyncSnapshot().
        // ONLY resyncSnapshot's newerReconcileStarted can await R2 here!
        let readSettled = false;
        readPromise.then(() => { readSettled = true; });
        readCoreGet.resolve({ ok: true, status: 200, json: () => Promise.resolve({ disableTts: false }) });
        await new Promise((r) => setImmediate(r));
        await new Promise((r) => setImmediate(r));
        assert.equal(readSettled, false, 'Case 3E: resyncSnapshot must await newer same-epoch retry R2 even after memory() finished 503');

        r2Get.resolve({ ok: true, status: 200, json: () => Promise.resolve({ enabled: false }) });
        const snap = await readPromise;
        assert.equal(snap.memoryAutoReview, false, 'Case 3E: read() snapshot must reflect R2 value false instead of null');
    }
});

test('1B-B1c Round 10 (#4950 CodeRabbit R2 #1/#2/#3 & Arch #1): concurrent read ordering, bounded resyncSnapshot re-check loop, failed-set reconcile retry restoration, and screenshot reconcile auto-retry', async () => {
    const busSrc = foundationScript('cross-window-bus');

    function createHarness() {
        const listeners = new Map();
        const subscribers = new Set();
        const busPublishes = [];
        const pendingByEndpoint = {
            coreGet: [],
            ttsPost: [],
            reviewGet: [],
            reviewPost: [],
            strongGet: [],
            strongPost: [],
            shotGet: [],
            shotPost: [],
        };
        const activeTimers = new Map();
        let nextTimerId = 1;
        const notifications = [];
        const shotChangedEvents = [];

        const hostBus = {
            publish(topic, payload, opts) {
                busPublishes.push({ topic, payload, opts });
                return Promise.resolve({ ok: true, deliveredCount: 1 });
            },
            subscribe(topicOrFn, maybeFn) {
                const entry = typeof topicOrFn === 'function' ? { topic: null, fn: topicOrFn } : { topic: topicOrFn, fn: maybeFn };
                subscribers.add(entry);
                return () => subscribers.delete(entry);
            },
        };
        const storage = new Map();
        const win = {
            location: { pathname: '/', origin: 'http://127.0.0.1:48911' },
            nekoDesktopHost: { bus: hostBus },
            appState: {},
            addEventListener: (t, fn) => { if (!listeners.has(t)) listeners.set(t, []); listeners.get(t).push(fn); },
            removeEventListener: () => {},
            dispatchEvent: (ev) => {
                if (ev.type === 'neko-screenshot-local-save-changed') {
                    shotChangedEvents.push(ev.detail);
                }
                (listeners.get(ev.type) || []).forEach((fn) => fn(ev));
                return true;
            },
            localStorage: {
                getItem: (k) => (storage.has(k) ? storage.get(k) : null),
                setItem: (k, v) => { storage.set(k, String(v)); },
                removeItem: (k) => { storage.delete(k); },
            },
            fetch(url, opts = {}) {
                if (url === '/api/config/core_api' && opts.method !== 'POST') {
                    return new Promise((resolve, reject) => pendingByEndpoint.coreGet.push({ resolve, reject }));
                }
                if (url === '/api/config/tts_mute' && opts.method === 'POST') {
                    return new Promise((resolve, reject) => pendingByEndpoint.ttsPost.push({ resolve, reject }));
                }
                if (url === '/api/memory/review_config' && opts.method === 'POST') {
                    return new Promise((resolve, reject) => pendingByEndpoint.reviewPost.push({ resolve, reject }));
                }
                if (url === '/api/memory/review_config') {
                    return new Promise((resolve, reject) => pendingByEndpoint.reviewGet.push({ resolve, reject }));
                }
                if (url === '/api/memory/powerful_memory_config' && opts.method === 'POST') {
                    return new Promise((resolve, reject) => pendingByEndpoint.strongPost.push({ resolve, reject }));
                }
                if (url === '/api/memory/powerful_memory_config') {
                    return new Promise((resolve, reject) => pendingByEndpoint.strongGet.push({ resolve, reject }));
                }
                if (url === '/api/screenshot/settings' && opts.method === 'POST') {
                    return new Promise((resolve, reject) => pendingByEndpoint.shotPost.push({ resolve, reject }));
                }
                if (url === '/api/screenshot/available') {
                    return new Promise((resolve, reject) => pendingByEndpoint.shotGet.push({ resolve, reject }));
                }
                return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ success: true }) });
            },
        };
        const sandbox = {
            window: win,
            document: { readyState: 'complete', addEventListener: () => {} },
            CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init && init.detail; } },
            AbortController,
            setTimeout: (fn, ms) => {
                const id = nextTimerId++;
                activeTimers.set(id, { fn, ms });
                return id;
            },
            clearTimeout: (id) => { activeTimers.delete(id); },
            console: { log() {}, warn() {}, error() {} },
            localStorage: win.localStorage,
            fetch: (...args) => win.fetch(...args),
        };
        vm.createContext(sandbox);
        vm.runInContext(busSrc, sandbox, { filename: 'cross-window-bus.js' });
        vm.runInContext(source, sandbox, { filename: 'app-settings-store.js' });
        const store = win.NekoSettingsStore;
        store.subscribe((detail) => notifications.push(detail));

        const deliverBus = (payload, msgId) => {
            for (const sub of subscribers) {
                if (sub.topic && sub.topic !== 'settings-sync') continue;
                sub.fn({
                    protocolVersion: 1,
                    msgId,
                    topic: 'settings-sync',
                    senderId: 99,
                    senderRole: 'full-chat',
                    targetScope: 'others',
                    origin: 'http://127.0.0.1:48911',
                    payload,
                });
            }
        };
        const deliverStoreSync = (key, val, msgId) => deliverBus(
            { kind: 'store-sync', hydrated: true, explicitDirtyKeys: [key], values: { [key]: val } },
            msgId,
        );
        const deliverShotNotice = (enabled, noticeId, msgId) => deliverBus(
            { kind: 'screenshot-local-save', enabled, ts: Date.now(), noticeId },
            msgId,
        );
        const resolveDefaultOtherGets = () => {
            while (pendingByEndpoint.shotGet.length) {
                pendingByEndpoint.shotGet.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ available: true, enabled: false }) });
            }
        };
        const flush = async () => {
            await new Promise((r) => setImmediate(r));
            await new Promise((r) => setImmediate(r));
        };
        return {
            store,
            pendingByEndpoint,
            activeTimers,
            notifications,
            busPublishes,
            shotChangedEvents,
            deliverStoreSync,
            deliverShotNotice,
            resolveDefaultOtherGets,
            flush,
        };
    }

    // (1) CR R2 #1 (4954019474): concurrent read1 & read2 where older GET #1 resolves FIRST with false
    // and newer GET #2 resolves SECOND with true -> newer GET #2 MUST win across disableTts, memoryAutoReview, memoryStrong!
    {
        const h = createHarness();
        const r1 = h.store.read();
        const r2 = h.store.read();
        await h.flush();

        assert.equal(h.pendingByEndpoint.coreGet.length, 2);
        assert.equal(h.pendingByEndpoint.reviewGet.length, 2);
        assert.equal(h.pendingByEndpoint.strongGet.length, 2);
        h.resolveDefaultOtherGets();

        // Older GET #1 returns false FIRST across all three backend keys.
        h.pendingByEndpoint.coreGet.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ disableTts: false }) });
        h.pendingByEndpoint.reviewGet.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ enabled: false }) });
        h.pendingByEndpoint.strongGet.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ enabled: false }) });
        const snap1 = await r1;
        assert.equal(snap1.disableTts, false);
        assert.equal(snap1.memoryAutoReview, false);
        assert.equal(snap1.memoryStrong, false);

        // Newer GET #2 returns true SECOND -> MUST overwrite older GET #1 rather than being discarded!
        h.pendingByEndpoint.coreGet.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ disableTts: true }) });
        h.pendingByEndpoint.reviewGet.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ enabled: true }) });
        h.pendingByEndpoint.strongGet.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ enabled: true }) });
        const snap2 = await r2;
        assert.equal(snap2.disableTts, true, 'newer read2 disableTts=true must NOT be dropped after older read1=false');
        assert.equal(snap2.memoryAutoReview, true, 'newer read2 memoryAutoReview=true must NOT be dropped after older read1=false');
        assert.equal(snap2.memoryStrong, true, 'newer read2 memoryStrong=true must NOT be dropped after older read1=false');
        assert.equal(h.store.get('disableTts'), true);
        assert.equal(h.store.get('memoryAutoReview'), true);
        assert.equal(h.store.get('memoryStrong'), true);

        // Reverse arrival order: newer GET #4 returns false FIRST, then older GET #3 returns true LATE -> older MUST NOT overwrite!
        const r3 = h.store.read();
        const r4 = h.store.read();
        await h.flush();
        h.resolveDefaultOtherGets();
        const core3 = h.pendingByEndpoint.coreGet.shift();
        const core4 = h.pendingByEndpoint.coreGet.shift();
        const rev3 = h.pendingByEndpoint.reviewGet.shift();
        const rev4 = h.pendingByEndpoint.reviewGet.shift();
        const str3 = h.pendingByEndpoint.strongGet.shift();
        const str4 = h.pendingByEndpoint.strongGet.shift();

        core4.resolve({ ok: true, status: 200, json: () => Promise.resolve({ disableTts: false }) });
        rev4.resolve({ ok: true, status: 200, json: () => Promise.resolve({ enabled: false }) });
        str4.resolve({ ok: true, status: 200, json: () => Promise.resolve({ enabled: false }) });
        const snap4 = await r4;
        assert.equal(snap4.disableTts, false);
        assert.equal(snap4.memoryAutoReview, false);
        assert.equal(snap4.memoryStrong, false);

        core3.resolve({ ok: true, status: 200, json: () => Promise.resolve({ disableTts: true }) });
        rev3.resolve({ ok: true, status: 200, json: () => Promise.resolve({ enabled: true }) });
        str3.resolve({ ok: true, status: 200, json: () => Promise.resolve({ enabled: true }) });
        const snap3 = await r3;
        assert.equal(snap3.disableTts, false, 'late older read3 must adopt newer committed disableTts=false');
        assert.equal(snap3.memoryAutoReview, false, 'late older read3 must adopt newer committed memoryAutoReview=false');
        assert.equal(snap3.memoryStrong, false, 'late older read3 must adopt newer committed memoryStrong=false');
        assert.equal(h.store.get('disableTts'), false);
        assert.equal(h.store.get('memoryAutoReview'), false);
        assert.equal(h.store.get('memoryStrong'), false);
    }

    // (2) CR R2 #2 (4954019491): resyncSnapshot() re-checks replaced in-flight R2 while awaiting R1,
    // AND stops after RESYNC_SNAPSHOT_MAX_ROUNDS (4) under continuous replacement notices so read() never hangs!
    {
        const h = createHarness();
        // Initial read primes cache to false.
        const initRead = h.store.read();
        await h.flush();
        h.resolveDefaultOtherGets();
        h.pendingByEndpoint.coreGet.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ disableTts: false }) });
        h.pendingByEndpoint.reviewGet.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ enabled: false }) });
        h.pendingByEndpoint.strongGet.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ enabled: false }) });
        await initRead;

        // Start read(); its own review GET resolves false, while core GET is pending.
        const readPromise = h.store.read();
        await h.flush();
        h.resolveDefaultOtherGets();
        h.pendingByEndpoint.strongGet.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ enabled: false }) });
        h.pendingByEndpoint.reviewGet.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ enabled: false }) });
        const coreReadGet = h.pendingByEndpoint.coreGet.shift();

        // Notice #1 launches R1 before resyncSnapshot runs.
        h.deliverStoreSync('memoryAutoReview', true, 201);
        await h.flush();
        assert.equal(h.pendingByEndpoint.reviewGet.length, 1);
        const r1Get = h.pendingByEndpoint.reviewGet.shift();

        // Core GET resolves -> read() enters resyncSnapshot() and awaits R1.
        let readSettled = false;
        readPromise.then(() => { readSettled = true; });
        coreReadGet.resolve({ ok: true, status: 200, json: () => Promise.resolve({ disableTts: false }) });
        await h.flush();
        assert.equal(readSettled, false, 'resyncSnapshot must wait on in-flight R1');

        // While awaiting R1, Notice #2 launches R2 replacing R1; R1 returns stale false (dropped).
        h.deliverStoreSync('memoryAutoReview', true, 202);
        await h.flush();
        assert.equal(h.pendingByEndpoint.reviewGet.length, 1);
        const r2Get = h.pendingByEndpoint.reviewGet.shift();
        r1Get.resolve({ ok: true, status: 200, json: () => Promise.resolve({ enabled: false }) });
        await h.flush();
        assert.equal(readSettled, false, 'resyncSnapshot must re-check and await replacement R2 after R1 resolves');

        // R2 resolves true -> read() resolves with R2's true!
        r2Get.resolve({ ok: true, status: 200, json: () => Promise.resolve({ enabled: true }) });
        const snap = await readPromise;
        assert.equal(snap.memoryAutoReview, true, 'read() snapshot must adopt replacement R2 value true');

        // Bounded-rounds guard: continuous replacements R1 -> R2 -> R3 -> R4 -> R5 stop at 4 rounds!
        const boundedRead = h.store.read();
        await h.flush();
        h.resolveDefaultOtherGets();
        h.pendingByEndpoint.strongGet.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ enabled: false }) });
        h.pendingByEndpoint.reviewGet.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ enabled: true }) });
        await h.flush();
        const boundedCore = h.pendingByEndpoint.coreGet.shift();
        h.deliverStoreSync('memoryAutoReview', false, 210);
        await h.flush();
        let currentReconcile = h.pendingByEndpoint.reviewGet.shift();
        let boundedSettled = false;
        boundedRead.then(() => { boundedSettled = true; });
        boundedCore.resolve({ ok: true, status: 200, json: () => Promise.resolve({ disableTts: false }) });
        await h.flush();

        // Replace 4 times consecutively; after round 4 finishes, R5 is still pending yet read() MUST settle!
        for (let i = 1; i <= 4; i += 1) {
            assert.equal(boundedSettled, false, `round ${i}: read() should still be waiting within budget`);
            h.deliverStoreSync('memoryAutoReview', false, 210 + i);
            await h.flush();
            const nextReconcile = h.pendingByEndpoint.reviewGet.shift();
            currentReconcile.resolve({ ok: true, status: 200, json: () => Promise.resolve({ enabled: true }) });
            await h.flush();
            currentReconcile = nextReconcile;
        }
        assert.equal(boundedSettled, true, 'resyncSnapshot must stop at RESYNC_SNAPSHOT_MAX_ROUNDS even while R5 is still pending');
        await boundedRead;
        // Resolve R5 cleanly.
        currentReconcile.resolve({ ok: true, status: 200, json: () => Promise.resolve({ enabled: false }) });
        await h.flush();
    }

    // (3) CR R2 #3 (4954019494): local set() cancels an active peer reconcile retry; if local POST + fallback GET
    // BOTH return 500, bounded retry MUST be restored (without replaying peer's bool); if POST or fallback GET
    // succeeds, retry stays cleared! Verify across disableTts, memoryAutoReview, and memoryStrong.
    for (const spec of [
        { key: 'disableTts', getQ: 'coreGet', postQ: 'ttsPost', body: (v) => ({ disableTts: v }) },
        { key: 'memoryAutoReview', getQ: 'reviewGet', postQ: 'reviewPost', body: (v) => ({ enabled: v }) },
        { key: 'memoryStrong', getQ: 'strongGet', postQ: 'strongPost', body: (v) => ({ enabled: v }) },
    ]) {
        const h = createHarness();
        // Prime cache to false.
        const initRead = h.store.read();
        await h.flush();
        h.resolveDefaultOtherGets();
        h.pendingByEndpoint.coreGet.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ disableTts: false }) });
        h.pendingByEndpoint.reviewGet.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ enabled: false }) });
        h.pendingByEndpoint.strongGet.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ enabled: false }) });
        await initRead;

        // Peer notifies true -> reconcile GET returns 500 -> arms 1500ms retry timer!
        h.deliverStoreSync(spec.key, true, 301);
        await h.flush();
        assert.equal(h.pendingByEndpoint[spec.getQ].length, 1);
        h.pendingByEndpoint[spec.getQ].shift().resolve({ ok: false, status: 500, json: () => Promise.resolve({ success: false }) });
        await h.flush();
        assert.equal(
            Array.from(h.activeTimers.values()).filter((t) => t.ms === 1500).length,
            1,
            `${spec.key}: initial reconcile 500 must schedule 1500ms retry timer`,
        );

        // Local set(false) cancels the 1500ms retry timer, POST fails 500, immediate fallback GET fails 500.
        const failedOp = h.store.set(spec.key, false);
        await h.flush();
        assert.equal(
            Array.from(h.activeTimers.values()).filter((t) => t.ms === 1500).length,
            0,
            `${spec.key}: starting local set() cancels prior retry timer`,
        );
        h.pendingByEndpoint[spec.postQ].shift().resolve({ ok: false, status: 500, json: () => Promise.resolve({ success: false }) });
        await h.flush();
        // Immediate fallback GET inside enqueueSerializedBackendWrite also returns 500.
        assert.equal(h.pendingByEndpoint[spec.getQ].length, 1);
        h.pendingByEndpoint[spec.getQ].shift().resolve({ ok: false, status: 500, json: () => Promise.resolve({ success: false }) });
        assert.deepEqual(plain(await failedOp), { ok: false });
        // Peer bool must NOT have been replayed locally during failure.
        assert.equal(h.store.get(spec.key), false, `${spec.key}: must NOT replay peer bool while server reconcile failed`);

        // settle(false) triggers post-settle reconcile GET -> failing 500 restores 1500ms retry timer!
        await h.flush();
        assert.equal(h.pendingByEndpoint[spec.getQ].length, 1, `${spec.key}: settle(false) must trigger post-settle reconcile`);
        h.pendingByEndpoint[spec.getQ].shift().resolve({ ok: false, status: 500, json: () => Promise.resolve({ success: false }) });
        await h.flush();
        const restoredTimer = Array.from(h.activeTimers.entries()).find(([, t]) => t.ms === 1500);
        assert.ok(restoredTimer, `${spec.key}: restored 1500ms retry timer must be armed after POST+GET both failed 500`);

        // Server recovers when restored retry fires -> store converges to true!
        h.notifications.length = 0;
        const [rtId, rtObj] = restoredTimer;
        h.activeTimers.delete(rtId);
        rtObj.fn();
        await h.flush();
        assert.equal(h.pendingByEndpoint[spec.getQ].length, 1);
        h.pendingByEndpoint[spec.getQ].shift().resolve({ ok: true, status: 200, json: () => Promise.resolve(spec.body(true)) });
        await h.flush();
        assert.equal(h.store.get(spec.key), true, `${spec.key}: restored retry must converge cache to server truth true`);
        assert.ok(
            h.notifications.some((n) => n.key === spec.key && n.value === true && n.external === true),
            `${spec.key}: restored retry must notify subscribers`,
        );

        // Positive control: if local set() cancels an active retry AND immediate fallback GET succeeds 200, NO extra retry is scheduled.
        h.deliverStoreSync(spec.key, false, 302);
        await h.flush();
        h.pendingByEndpoint[spec.getQ].shift().resolve({ ok: false, status: 500, json: () => Promise.resolve({ success: false }) });
        await h.flush();
        assert.equal(Array.from(h.activeTimers.values()).filter((t) => t.ms === 1500).length, 1);

        const opFallbackOk = h.store.set(spec.key, true);
        await h.flush();
        h.pendingByEndpoint[spec.postQ].shift().resolve({ ok: false, status: 500, json: () => Promise.resolve({ success: false }) });
        await h.flush();
        h.pendingByEndpoint[spec.getQ].shift().resolve({ ok: true, status: 200, json: () => Promise.resolve(spec.body(false)) });
        assert.deepEqual(plain(await opFallbackOk), { ok: false });
        await h.flush();
        assert.equal(h.store.get(spec.key), false);
        assert.equal(h.pendingByEndpoint[spec.getQ].length, 0, `${spec.key}: successful fallback GET clears reconcile task`);
        assert.equal(Array.from(h.activeTimers.values()).filter((t) => t.ms === 1500).length, 0);
    }

    // (4) CR R2 Arch #1: screenshotLocalSave post-write reconcile GET fails 500 -> schedules bounded auto-retry,
    // which upon server recovery flushes pending broadcast + notifies subscribers!
    {
        const h = createHarness();
        const initRead = h.store.read();
        await h.flush();
        h.pendingByEndpoint.coreGet.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ disableTts: false }) });
        h.pendingByEndpoint.reviewGet.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ enabled: false }) });
        h.pendingByEndpoint.strongGet.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ enabled: false }) });
        h.pendingByEndpoint.shotGet.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ available: true, enabled: false }) });
        await initRead;

        // Local set(true) starts -> peer notice arrives mid-flight -> POST succeeds 200 -> defers broadcast to post-settle GET.
        const op = h.store.set('screenshotLocalSave', true);
        await h.flush();
        h.deliverShotNotice(false, 'shot-concurrent-1', 401);
        h.pendingByEndpoint.shotPost.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ success: true, enabled: true }) });
        assert.deepEqual(plain(await op), { ok: true });
        await h.flush();
        assert.equal(h.busPublishes.length, 0, 'broadcast must be deferred until post-settle GET succeeds');
        assert.equal(h.pendingByEndpoint.shotGet.length, 1, 'post-settle GET must be issued');

        // Post-settle GET fails 500 -> MUST arm bounded 1500ms auto-retry!
        h.pendingByEndpoint.shotGet.shift().resolve({ ok: false, status: 500, json: () => Promise.resolve({}) });
        await h.flush();
        assert.equal(h.busPublishes.length, 0, 'failed post-settle GET must not broadcast');
        const shotRetry = Array.from(h.activeTimers.entries()).find(([, t]) => t.ms === 1500);
        assert.ok(shotRetry, 'CR R2 Arch #1: failed screenshot post-settle GET must arm bounded 1500ms retry timer');

        // Retry fires -> GET returns server truth enabled=true -> flushes pending broadcast + notifies subscribers!
        h.notifications.length = 0;
        h.shotChangedEvents.length = 0;
        const [srId, srObj] = shotRetry;
        h.activeTimers.delete(srId);
        srObj.fn();
        await h.flush();
        assert.equal(h.pendingByEndpoint.shotGet.length, 1);
        h.pendingByEndpoint.shotGet.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ available: true, enabled: true }) });
        await h.flush();
        assert.equal(h.store.get('screenshotLocalSave'), true);
        assert.equal(h.busPublishes.length, 1, 'screenshot retry success must flush pending CrossWindowBus broadcast');
        assert.equal(h.busPublishes[0].payload.kind, 'screenshot-local-save');
        assert.equal(h.busPublishes[0].payload.enabled, true);
        assert.equal(h.shotChangedEvents.length, 1, 'screenshot retry success must emit neko-screenshot-local-save-changed');
        assert.ok(
            h.notifications.some((n) => n.key === 'screenshotLocalSave' && n.value === true && n.external === true),
            'screenshot retry success must notify subscribers',
        );
    }
});

test('1B-B1c Round 15 (#4950 CodeRabbit R3 pc=4955564228/4955564241/4955564251): screenshot refresh local notify dedup, read() awaits replacement screenshot reconcile, and resyncSnapshot enforces total 5000ms wait budget', async () => {
    const busSrc = foundationScript('cross-window-bus');

    function createR15Harness(opts = {}) {
        const listeners = new Map();
        const subscribers = new Set();
        const busPublishes = [];
        const storageWrites = [];
        const pendingByEndpoint = {
            coreGet: [],
            reviewGet: [],
            strongGet: [],
            shotGet: [],
            shotPost: [],
        };
        const activeTimers = new Map();
        const clearedTimers = new Set();
        let nextTimerId = 1;
        let fakeNowMs = typeof opts.initialNowMs === 'number' ? opts.initialNowMs : 10000;
        const notifications = [];
        const settingsChangedEvents = [];
        const shotChangedEvents = [];

        const hostBus = {
            publish(topic, payload, pubOpts) {
                busPublishes.push({ topic, payload: plain(payload), opts: pubOpts });
                return Promise.resolve({ ok: true, deliveredCount: 1 });
            },
            subscribe(topicOrFn, maybeFn) {
                const entry = typeof topicOrFn === 'function' ? { topic: null, fn: topicOrFn } : { topic: topicOrFn, fn: maybeFn };
                subscribers.add(entry);
                return () => subscribers.delete(entry);
            },
        };
        const storage = new Map();
        const win = {
            location: { pathname: '/', origin: 'http://127.0.0.1:48911' },
            nekoDesktopHost: { bus: hostBus },
            appState: {},
            addEventListener: (t, fn) => { if (!listeners.has(t)) listeners.set(t, []); listeners.get(t).push(fn); },
            removeEventListener: () => {},
            dispatchEvent: (ev) => {
                if (ev.type === 'neko:settings-changed') settingsChangedEvents.push(plain(ev.detail));
                if (ev.type === 'neko-screenshot-local-save-changed') shotChangedEvents.push(plain(ev.detail));
                (listeners.get(ev.type) || []).forEach((fn) => fn(ev));
                return true;
            },
            localStorage: {
                getItem: (k) => (storage.has(k) ? storage.get(k) : null),
                setItem: (k, v) => { storageWrites.push({ k, v: String(v) }); storage.set(k, String(v)); },
                removeItem: (k) => { storage.delete(k); },
            },
            fetch(url, fetchOpts = {}) {
                if (url === '/api/config/core_api' && fetchOpts.method !== 'POST') {
                    return new Promise((resolve, reject) => pendingByEndpoint.coreGet.push({ resolve, reject }));
                }
                if (url === '/api/memory/review_config') {
                    return new Promise((resolve, reject) => pendingByEndpoint.reviewGet.push({ resolve, reject }));
                }
                if (url === '/api/memory/powerful_memory_config') {
                    return new Promise((resolve, reject) => pendingByEndpoint.strongGet.push({ resolve, reject }));
                }
                if (url === '/api/screenshot/settings' && fetchOpts.method === 'POST') {
                    return new Promise((resolve, reject) => pendingByEndpoint.shotPost.push({ resolve, reject }));
                }
                if (url === '/api/screenshot/available') {
                    return new Promise((resolve, reject) => pendingByEndpoint.shotGet.push({ resolve, reject }));
                }
                return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ success: true }) });
            },
        };

        const FakeDate = opts.useFakeClock
            ? Object.assign(function FakeDate(...args) { return new Date(...args); }, {
                now: () => fakeNowMs,
                parse: Date.parse,
                UTC: Date.UTC,
            })
            : Date;

        const sandbox = {
            window: win,
            document: { readyState: 'complete', addEventListener: () => {} },
            CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init && init.detail; } },
            AbortController,
            Date: FakeDate,
            setTimeout: (fn, ms) => {
                const id = nextTimerId++;
                activeTimers.set(id, { fn, ms });
                return id;
            },
            clearTimeout: (id) => {
                if (activeTimers.has(id)) {
                    activeTimers.delete(id);
                    clearedTimers.add(id);
                }
            },
            console: { log() {}, warn() {}, error() {} },
            localStorage: win.localStorage,
            fetch: (...args) => win.fetch(...args),
        };
        vm.createContext(sandbox);
        vm.runInContext(busSrc, sandbox, { filename: 'cross-window-bus.js' });
        vm.runInContext(source, sandbox, { filename: 'app-settings-store.js' });
        const store = win.NekoSettingsStore;
        store.subscribe((detail) => notifications.push(plain(detail)));

        const deliverBus = (payload, msgId) => {
            for (const sub of subscribers) {
                if (sub.topic && sub.topic !== 'settings-sync') continue;
                sub.fn({
                    protocolVersion: 1,
                    msgId,
                    topic: 'settings-sync',
                    senderId: 99,
                    senderRole: 'full-chat',
                    targetScope: 'others',
                    origin: 'http://127.0.0.1:48911',
                    payload,
                });
            }
        };
        const deliverStoreSync = (key, val, msgId) => deliverBus(
            { kind: 'store-sync', hydrated: true, explicitDirtyKeys: [key], values: { [key]: val } },
            msgId,
        );
        const deliverShotNotice = (enabled, noticeId, msgId) => deliverBus(
            { kind: 'screenshot-local-save', enabled, ts: fakeNowMs, noticeId },
            msgId,
        );
        const flush = async () => {
            for (let i = 0; i < 4; i += 1) {
                await new Promise((r) => setImmediate(r));
            }
        };
        const primeStore = async (shotEnabled = true) => {
            const p = store.read();
            await flush();
            pendingByEndpoint.coreGet.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ disableTts: false }) });
            pendingByEndpoint.reviewGet.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ enabled: false }) });
            pendingByEndpoint.strongGet.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ enabled: false }) });
            pendingByEndpoint.shotGet.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ available: true, enabled: shotEnabled }) });
            await p;
            notifications.length = 0;
            settingsChangedEvents.length = 0;
            shotChangedEvents.length = 0;
            busPublishes.length = 0;
            storageWrites.length = 0;
        };
        return {
            store,
            pendingByEndpoint,
            activeTimers,
            clearedTimers,
            notifications,
            settingsChangedEvents,
            shotChangedEvents,
            busPublishes,
            storageWrites,
            deliverStoreSync,
            deliverShotNotice,
            advanceNow: (ms) => { fakeNowMs += ms; },
            flush,
            primeStore,
        };
    }

    // (1) pc=4955564228: cross-window screenshot disable notice GET 500 -> public refreshScreenshotLocalSave()
    // succeeds with enabled=false BEFORE retry fires -> cancels retry AND emits local neko:settings-changed
    // exactly ONCE without rebroadcasting over Bus/localStorage; also verifies direct notice & coalesced
    // notice+public refresh emit exactly once and failed/stale refresh emits 0 notifications.
    {
        const h = createR15Harness();
        await h.primeStore(true);

        // Cross-window disable notice triggers GET 500 -> schedules 1500ms retry timer, emits 0 notifications.
        h.deliverShotNotice(false, 'r15-shot-500-1', 501);
        await h.flush();
        assert.equal(h.pendingByEndpoint.shotGet.length, 1);
        h.pendingByEndpoint.shotGet.shift().resolve({ ok: false, status: 500, json: () => Promise.resolve({}) });
        await h.flush();
        assert.equal(h.store.get('screenshotLocalSave'), true);
        assert.equal(h.notifications.length, 0, 'failed notice reconcile must emit 0 notifications');
        const retryTimersBefore = Array.from(h.activeTimers.entries()).filter(([, t]) => t.ms === 1500);
        assert.equal(retryTimersBefore.length, 1, 'failed notice reconcile must arm 1500ms retry timer');
        const retryTimerId = retryTimersBefore[0][0];

        // Public refreshScreenshotLocalSave() succeeds 200 with enabled=false BEFORE retry fires!
        const refPromise = h.store.refreshScreenshotLocalSave();
        await h.flush();
        assert.equal(h.pendingByEndpoint.shotGet.length, 1);
        h.pendingByEndpoint.shotGet.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ available: true, enabled: false }) });
        await refPromise;
        await h.flush();

        assert.equal(h.store.get('screenshotLocalSave'), false);
        assert.equal(h.clearedTimers.has(retryTimerId), true, 'successful public refresh must cancel pending retry timer');
        assert.equal(Array.from(h.activeTimers.values()).filter((t) => t.ms === 1500).length, 0);
        assert.deepEqual(
            h.notifications.filter((n) => n.key === 'screenshotLocalSave'),
            [{ key: 'screenshotLocalSave', value: false, ok: true, external: true }],
            'pc=4955564228: public refresh cancelling notice retry must notify subscribers exactly once',
        );
        assert.deepEqual(
            h.settingsChangedEvents.filter((e) => e.key === 'screenshotLocalSave'),
            [{ key: 'screenshotLocalSave', value: false, ok: true, external: true }],
            'pc=4955564228: public refresh must dispatch local neko:settings-changed exactly once',
        );
        assert.equal(h.busPublishes.length, 0, 'must NOT rebroadcast over CrossWindowBus');
        assert.equal(h.storageWrites.length, 0, 'must NOT write localStorage');
        assert.equal(h.shotChangedEvents.length, 0, 'must NOT emit neko-screenshot-local-save-changed');

        // Repeated no-op public refresh with unchanged server value must emit 0 notifications.
        h.notifications.length = 0;
        h.settingsChangedEvents.length = 0;
        const noopRef = h.store.refreshScreenshotLocalSave();
        await h.flush();
        h.pendingByEndpoint.shotGet.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ available: true, enabled: false }) });
        await noopRef;
        assert.equal(h.notifications.length, 0, 'unchanged public refresh with no pending notice must emit 0 notifications');

        // Coalesced direct cross-window notice + public refreshScreenshotLocalSave() emits EXACTLY ONCE (no duplicate).
        h.deliverShotNotice(true, 'r15-shot-coalesce-2', 502);
        const coalescedRef = h.store.refreshScreenshotLocalSave();
        await h.flush();
        assert.equal(h.pendingByEndpoint.shotGet.length, 1, 'same-epoch notice + public refresh must coalesce onto 1 GET');
        h.pendingByEndpoint.shotGet.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ available: true, enabled: true }) });
        await coalescedRef;
        await h.flush();
        assert.deepEqual(
            h.notifications.filter((n) => n.key === 'screenshotLocalSave'),
            [{ key: 'screenshotLocalSave', value: true, ok: true, external: true }],
            'coalesced notice + public refresh must notify exactly once without duplication',
        );

        // Stale refresh invalidated by mid-flight local set() must NOT emit external notification.
        h.notifications.length = 0;
        const staleRef = h.store.refreshScreenshotLocalSave();
        await h.flush();
        const staleGet = h.pendingByEndpoint.shotGet.shift();
        const setOp = h.store.set('screenshotLocalSave', false);
        await h.flush();
        // Resolve stale GET while local set() is still pending -> must be ignored!
        staleGet.resolve({ ok: true, status: 200, json: () => Promise.resolve({ available: true, enabled: true }) });
        await staleRef;
        await h.flush();
        assert.equal(
            h.notifications.filter((n) => n.key === 'screenshotLocalSave' && n.external === true).length,
            0,
            'stale screenshot refresh must emit 0 external notifications',
        );
        h.pendingByEndpoint.shotPost.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ success: true, enabled: false }) });
        assert.deepEqual(plain(await setOp), { ok: true });
    }

    // (2) pc=4955564241: pageProvider.read() awaits replacement screenshotLocalSaveRefreshInFlight launched
    // by a mid-flight cross-window screenshot-local-save notice so snapshot returns authoritative false!
    {
        const h = createR15Harness();
        await h.primeStore(true);
        assert.equal(h.store.get('screenshotLocalSave'), true);

        const readPromise = h.store.read();
        await h.flush();
        assert.equal(h.pendingByEndpoint.shotGet.length, 1);
        const origShotGet = h.pendingByEndpoint.shotGet.shift();
        h.pendingByEndpoint.coreGet.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ disableTts: false }) });
        h.pendingByEndpoint.reviewGet.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ enabled: false }) });
        h.pendingByEndpoint.strongGet.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ enabled: false }) });

        // Mid-flight cross-window disable notice bumps epoch and starts replacement screenshot probe.
        h.deliverShotNotice(false, 'r15-read-race-1', 601);
        await h.flush();
        assert.equal(h.pendingByEndpoint.shotGet.length, 1, 'mid-flight notice must start replacement screenshot GET');
        const replacementShotGet = h.pendingByEndpoint.shotGet.shift();

        // Original screenshot probe returns stale true FIRST -> read() MUST NOT settle yet!
        let readSettled = false;
        readPromise.then(() => { readSettled = true; });
        origShotGet.resolve({ ok: true, status: 200, json: () => Promise.resolve({ available: true, enabled: true }) });
        await h.flush();
        assert.equal(readSettled, false, 'pc=4955564241: read() must await replacement screenshot reconcile before resolving');

        // Replacement probe resolves authoritative false -> read() resolves with screenshotLocalSave === false!
        replacementShotGet.resolve({ ok: true, status: 200, json: () => Promise.resolve({ available: true, enabled: false }) });
        const snap = await readPromise;
        assert.equal(snap.screenshotLocalSave, false, 'pc=4955564241: read() snapshot must reflect replacement screenshot false');
        assert.equal(h.store.get('screenshotLocalSave'), false);

        // Positive control: read() without mid-flight replacement settles immediately on its own probes.
        const controlRead = h.store.read();
        await h.flush();
        h.pendingByEndpoint.coreGet.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ disableTts: false }) });
        h.pendingByEndpoint.reviewGet.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ enabled: false }) });
        h.pendingByEndpoint.strongGet.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ enabled: false }) });
        h.pendingByEndpoint.shotGet.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ available: true, enabled: false }) });
        const controlSnap = await controlRead;
        assert.equal(controlSnap.screenshotLocalSave, false);
    }

    // (3) pc=4955564251: resyncSnapshot enforces cumulative 5000ms wall-clock budget across rounds
    // (Round 0 takes 2800ms -> Round 1 gets 2200ms -> deadline settles read() while hanging R2 finishes in background;
    // early completion clears deadline timer cleanly).
    {
        const h = createR15Harness({ useFakeClock: true, initialNowMs: 10000 });
        await h.primeStore(false);

        const readPromise = h.store.read();
        await h.flush();
        h.pendingByEndpoint.shotGet.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ available: true, enabled: false }) });
        h.pendingByEndpoint.strongGet.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ enabled: false }) });
        h.pendingByEndpoint.reviewGet.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ enabled: false }) });
        const coreReadGet = h.pendingByEndpoint.coreGet.shift();
        await h.flush();

        // Notice #1 starts R1 after reviewGet already committed while coreReadGet is still pending ->
        // resyncSnapshot enters Round 0 waiting on R1 with the full 5000ms cumulative deadline.
        h.deliverStoreSync('memoryAutoReview', true, 701);
        await h.flush();
        assert.equal(h.pendingByEndpoint.reviewGet.length, 1);
        const r1Get = h.pendingByEndpoint.reviewGet.shift();

        let readSettled = false;
        readPromise.then(() => { readSettled = true; });
        coreReadGet.resolve({ ok: true, status: 200, json: () => Promise.resolve({ disableTts: false }) });
        await h.flush();
        assert.equal(readSettled, false, 'resyncSnapshot Round 0 must wait on R1');

        const round0Timer = Array.from(h.activeTimers.entries()).find(([, t]) => t.ms === 5000);
        assert.ok(round0Timer, 'pc=4955564251: Round 0 must arm full 5000ms deadline timer');
        const [round0TimerId] = round0Timer;

        // 2800ms elapse during Round 0, then Notice #2 launches R2 and R1 completes ->
        // Round 0 deadline timer MUST be cleared and Round 1 MUST arm a remaining 2200ms deadline timer!
        h.advanceNow(2800);
        h.deliverStoreSync('memoryAutoReview', true, 702);
        await h.flush();
        assert.equal(h.pendingByEndpoint.reviewGet.length, 1);
        const r2Get = h.pendingByEndpoint.reviewGet.shift();
        r1Get.resolve({ ok: true, status: 200, json: () => Promise.resolve({ enabled: false }) });
        await h.flush();

        assert.equal(h.clearedTimers.has(round0TimerId), true, 'early completion of Round 0 must clear Round 0 deadline timer');
        assert.equal(readSettled, false, 'Round 1 must still wait on R2 within remaining 2200ms budget');
        const round1Timer = Array.from(h.activeTimers.entries()).find(([, t]) => t.ms === 2200);
        assert.ok(round1Timer, 'pc=4955564251: Round 1 must arm remaining 2200ms budget (5000 - 2800)');

        // Advance remaining 2200ms and fire deadline timer while R2 is STILL hanging -> read() MUST settle now!
        h.advanceNow(2200);
        const [round1TimerId, round1TimerObj] = round1Timer;
        h.activeTimers.delete(round1TimerId);
        round1TimerObj.fn();
        const snap = await readPromise;
        assert.equal(readSettled, true, 'pc=4955564251: read() must settle at total 5000ms deadline even while R2 hangs');
        assert.equal(snap.memoryAutoReview, false);

        // Background R2 eventually resolves true -> cache updates cleanly without error.
        r2Get.resolve({ ok: true, status: 200, json: () => Promise.resolve({ enabled: true }) });
        await h.flush();
        assert.equal(h.store.get('memoryAutoReview'), true, 'background R2 must still converge cache after read() deadline');

        // Positive control: early completion before deadline clears timer cleanly and returns R3 value.
        const read2 = h.store.read();
        await h.flush();
        h.pendingByEndpoint.shotGet.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ available: true, enabled: false }) });
        h.pendingByEndpoint.strongGet.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ enabled: false }) });
        h.pendingByEndpoint.reviewGet.shift().resolve({ ok: true, status: 200, json: () => Promise.resolve({ enabled: true }) });
        const core2 = h.pendingByEndpoint.coreGet.shift();
        await h.flush();
        h.deliverStoreSync('memoryAutoReview', false, 703);
        await h.flush();
        const r3Get = h.pendingByEndpoint.reviewGet.shift();
        core2.resolve({ ok: true, status: 200, json: () => Promise.resolve({ disableTts: false }) });
        await h.flush();
        const earlyTimer = Array.from(h.activeTimers.entries()).find(([, t]) => t.ms === 5000);
        assert.ok(earlyTimer);
        const [earlyTimerId] = earlyTimer;
        r3Get.resolve({ ok: true, status: 200, json: () => Promise.resolve({ enabled: false }) });
        const snap2 = await read2;
        assert.equal(snap2.memoryAutoReview, false);
        assert.equal(h.clearedTimers.has(earlyTimerId), true, 'early completion must clear deadline timer without leaking');
    }

    // (4) pc=4956134850: post-settle screenshot reconcile MUST NOT reuse an in-flight GET invalidated by POST refreshSeq++!
    {
        const h = createR15Harness();
        await h.primeStore(false);
        const setOp = h.store.set('screenshotLocalSave', true);
        await h.flush();
        assert.equal(h.pendingByEndpoint.shotPost.length, 1);
        const postReq = h.pendingByEndpoint.shotPost.shift();

        // Peer A disables screenshotLocalSave -> deferred refresh recorded on B while POST is in flight.
        h.deliverShotNotice(false, 'r16-stale-get-1', 801);
        await h.flush();

        // Popup triggers public refreshScreenshotLocalSave() while POST is still pending -> GET P captured at old refreshSeq.
        const publicRefreshPromise = h.store.refreshScreenshotLocalSave();
        await h.flush();
        assert.equal(h.pendingByEndpoint.shotGet.length, 1);
        const staleGetP = h.pendingByEndpoint.shotGet.shift();

        // B's old POST resolves 200 -> commit increments refreshSeq (invalidating P), settle replays deferred notice.
        postReq.resolve({ ok: true, status: 200, json: () => Promise.resolve({ success: true, enabled: true }) });
        assert.deepEqual(plain(await setOp), { ok: true });
        await h.flush();

        assert.equal(
            h.pendingByEndpoint.shotGet.length,
            1,
            'pc=4956134850: post-settle replay must launch a fresh GET instead of reusing refreshSeq-invalidated GET P',
        );
        const freshGetP2 = h.pendingByEndpoint.shotGet.shift();

        // Stale P resolves 200 (rejected by reqSeq); fresh P2 resolves A's authoritative false -> converges + broadcasts!
        staleGetP.resolve({ ok: true, status: 200, json: () => Promise.resolve({ available: true, enabled: true }) });
        await publicRefreshPromise;
        freshGetP2.resolve({ ok: true, status: 200, json: () => Promise.resolve({ available: true, enabled: false }) });
        await h.flush();

        assert.equal(h.store.get('screenshotLocalSave'), false, 'pc=4956134850: store must converge to authoritative false');
        const shotBroadcasts = h.busPublishes.filter((e) => e.payload && e.payload.kind === 'screenshot-local-save');
        assert.ok(
            shotBroadcasts.length > 0,
            'pc=4956134850: pending screenshot broadcast must be emitted after post-settle reconcile',
        );
        assert.equal(
            shotBroadcasts[shotBroadcasts.length - 1].payload.enabled,
            false,
            'pc=4956134850: pending screenshot broadcast must flush with authoritative false',
        );
    }
});


test('the standalone store ignores an older page write after the desktop shell takes over', async () => {
    const strip = require('node:module').stripTypeScriptTypes;
    const missing = path.join(__dirname, 'no-app-shell', 'package.json');
    let erased = false;
    const standalone = flatDomainScript('static/app/app-settings-store.js', strip ? {
        appShellPackageJson: missing,
        reactChatPackageJson: missing,
        nodePath: '',
        stripTypeScriptTypes(text, options) {
            assert.equal(options.mode, 'strip');
            erased = true;
            return strip(text, options);
        },
    } : {});
    if (strip) assert.ok(erased);
    const { window, store } = page(undefined, standalone);
    const key = 'autostartEnabled';
    assert.equal(store.isAvailable(key), false);
    let finish;
    window.nekoAutostartProvider = {
        getStatus() { return { supported: true, enabled: false }; },
        getCachedStatus() { return this.getStatus(); },
        enable() { return new Promise(resolve => { finish = resolve; }); },
    };
    assert.equal(store.isAvailable(key), true);
    const pending = store.set(key, true);
    assert.deepEqual(plain(store.getDisplayState(key)), { value: true, available: true, pending: true });
    const changes = [];
    store.subscribe(event => changes.push(plain(event)));
    store.use({
        name: 'shell', keys: () => [key], has: name => name === key,
        isAvailable: () => true, get: () => false, set: async () => true,
        read: async () => ({ [key]: false }),
    });
    finish({ ok: true, enabled: true });
    assert.deepEqual(plain(await pending), { ok: false, stale: true });
    assert.deepEqual(changes, [{ key: null, ok: true, external: true }]);
    assert.deepEqual(plain(await store.read()), { [key]: false });
    assert.deepEqual(plain(store.getDisplayState(key)), { value: false, available: true, pending: false });
});
