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
