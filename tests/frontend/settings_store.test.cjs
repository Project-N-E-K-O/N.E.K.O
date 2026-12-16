// The settings read/write layer (static/app/app-settings-store.js).
//
// Every row of the settings window reads and writes through it instead of touching
// window globals, so the same UI can later be fed by the desktop shell. Each key's
// write must do what the row it replaced did: these tests pin the side effects.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.resolve(__dirname, '../../static/app/app-settings-store.js'), 'utf8');

// A page with just enough of `window` for the store, plus a log of what got called.
function page(setup) {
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
    vm.runInNewContext(source, sandbox);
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
    const appStateSource = fs.readFileSync(path.resolve(__dirname, '../../static/app/app-state.js'), 'utf8');
    const appSettingsSource = fs.readFileSync(path.resolve(__dirname, '../../static/app/app-settings.js'), 'utf8');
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
    const appStateSource = fs.readFileSync(path.resolve(__dirname, '../../static/app/app-state.js'), 'utf8');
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
    const appStateSource = fs.readFileSync(path.resolve(__dirname, '../../static/app/app-state.js'), 'utf8');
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
