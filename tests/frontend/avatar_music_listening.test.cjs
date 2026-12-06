// Live2D listening pose, song-mood requests and the one-shot listening
// observation, each run in a vm with a stubbed window.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

const read = name => fs.readFileSync(path.join(__dirname, '../../static/avatar', name), 'utf8');
const LISTENING = read('avatar-music-listening.js');
const MOOD = read('avatar-music-mood.js');
const CONTEXT = read('avatar-listening-context.js');

const flush = async () => { for (let i = 0; i < 30; i++) await Promise.resolve(); };

function listeningHarness({ modelType = 'live2d', expressions = ['expressions/listening.exp3.json'], api = true } = {}) {
    let now = 10000, audible = true;
    const listeners = {}, calls = [];
    const manager = {
        currentModel: {}, fileReferences: { Expressions: expressions.map(File => ({ File })) },
        _transientExpressionGeneration: 0,
        hasActiveActionMotion() { return false; },
        hasActiveTransientExpression() { return false; },
        _allowsAvatarOperation() { return true; },
        async playExpression(_, file, options) {
            calls.push('listen:' + file);
            this._transientExpressionGeneration++;
            if (!options.isCurrent()) return false;
            options.onApplied();
            return true;
        },
        async smoothResetToInitialState() { calls.push('fade'); this._transientExpressionGeneration++; },
        async clearExpression() { calls.push('clear'); },
        async setEmotion(emotion) { calls.push(emotion); this._transientExpressionGeneration++; return true; }
    };
    const window = {
        live2dManager: manager, lanlan_config: { model_type: modelType },
        addEventListener(type, fn) { (listeners[type] ||= []).push(fn); },
        dispatchEvent() {}, setInterval() { return 1; }, clearInterval() {}
    };
    if (api) {
        window.isMusicAudible = () => audible;
        window.getMusicPlaybackSnapshot = () => ({ playbackId: 'pb-1', audible });
    }
    vm.runInNewContext(LISTENING, { window, AbortController, Date: { now: () => now }, console });
    return {
        manager, window, calls,
        tick: () => window.nekoMusicListening.tick(),
        advance(ms) { now += ms; },
        music(value) { audible = value; },
        chat: emotion => window.nekoMusicListening.applyChatEmotion(emotion),
        emit(type) { for (const fn of listeners[type] || []) fn({ detail: { turnId: 't1' } }); }
    };
}

test('the pose starts while music is audible and fades when it stops', async () => {
    const h = listeningHarness();
    await h.tick(); await h.tick();
    assert.deepEqual(h.calls, ['listen:expressions/listening.exp3.json']);
    h.music(false); await h.tick();
    assert.deepEqual(h.calls.at(-1), 'fade');
});

test('a mood-specific expression is used when the model ships it', async () => {
    const h = listeningHarness({ expressions: ['expressions/listening.exp3.json', 'expressions/listening-sad.exp3.json'] });
    h.window.nekoMusicMood = { category: () => 'sad' };
    await h.tick();
    assert.deepEqual(h.calls, ['listen:expressions/listening-sad.exp3.json']);
});

for (const [label, options] of [
    ['VRM models', { modelType: 'vrm' }],
    ['MMD models', { modelType: 'live3d' }],
    ['models without the listening expression', { expressions: ['expressions/happy.exp3.json'] }],
    ['pages without the player snapshot API', { api: false }],
]) {
    test(`${label} are left untouched`, async () => {
        const h = listeningHarness(options);
        await h.tick(); await h.tick();
        assert.deepEqual(h.calls, []);
        assert.equal(h.chat('happy'), false);
    });
}

test('a chat emotion takes over only while music plays, then the pose returns', async () => {
    const h = listeningHarness();
    await h.tick();
    assert.equal(h.chat('happy'), true);
    await flush();
    assert.equal(h.calls.at(-1), 'happy');
    h.advance(8001); await h.tick();
    assert.equal(h.calls.at(-1), 'listen:expressions/listening.exp3.json');
    h.music(false); await h.tick();
    assert.equal(h.chat('sad'), false);
});

test('speech holds the pose back until it ends', async () => {
    const h = listeningHarness();
    h.emit('neko-assistant-speech-start'); await h.tick();
    assert.deepEqual(h.calls, []);
    h.emit('neko-assistant-speech-end'); h.advance(8001); await h.tick();
    assert.deepEqual(h.calls, ['listen:expressions/listening.exp3.json']);
});

function moodHarness(snapshot) {
    const requests = [];
    const window = {
        getMusicPlaybackSnapshot: snapshot ? () => snapshot() : undefined,
        addEventListener() {}, dispatchEvent() {}, setInterval() { return 1; },
        clearInterval() {}, setTimeout() { return 1; }, clearTimeout() {}
    };
    const fetch = (url, init) => {
        requests.push({ url, body: JSON.parse(init.body) });
        return Promise.resolve({ ok: true, json: async () => ({ category: 'calm', confidence: 0.7 }) });
    };
    vm.runInNewContext(MOOD, { window, fetch, AbortController, CustomEvent: class { constructor(t) { this.type = t; } }, Date, console });
    return { window, requests };
}

test('the mood request carries only title, artist, NetEase id and tags', async () => {
    let state = { audible: true, playbackId: 'pb-1', track: {
        name: '晴天', artist: '周杰伦', neteaseId: 186016, url: 'https://cdn.example/a.mp3?sig=1', cover: 'c.jpg', tags: ['pop'] } };
    const h = moodHarness(() => state);
    h.window.nekoMusicMood.sync(); h.window.nekoMusicMood.sync();
    await flush();
    assert.equal(h.requests.length, 1);
    assert.deepEqual(h.requests[0].body, { name: '晴天', artist: '周杰伦', netease_id: 186016, tags: ['pop'] });
    assert.equal(h.window.nekoMusicMood.category(), 'calm');
    state = { ...state, audible: false };
    h.window.nekoMusicMood.sync();
    assert.equal(h.window.nekoMusicMood.category(), 'unknown');
});

test('the mood request carries the local mutation token and retries once with a fresh one', async () => {
    const calls = [];
    let refreshed = 0;
    const window = {
        getMusicPlaybackSnapshot: () => ({ audible: true, playbackId: 'pb-1', track: { name: '晴天', neteaseId: 1 } }),
        nekoLocalMutationSecurity: {
            async getMutationHeaders() { return { 'X-Test-Token': 't' + refreshed }; },
            async refreshToken() { refreshed++; }
        },
        addEventListener() {}, dispatchEvent() {}, setInterval() { return 1; },
        clearInterval() {}, setTimeout() { return 1; }, clearTimeout() {}
    };
    const fetch = (url, init) => {
        calls.push(init.headers['X-Test-Token']);
        return Promise.resolve(calls.length === 1
            ? { ok: false, json: async () => ({ error_code: 'csrf_validation_failed' }) }
            : { ok: true, json: async () => ({ category: 'joyful', confidence: 0.7 }) });
    };
    vm.runInNewContext(MOOD, { window, fetch, AbortController, CustomEvent: class { constructor(t) { this.type = t; } }, Date, console });
    window.nekoMusicMood.sync();
    await flush();
    assert.deepEqual(calls, ['t0', 't1']);
    assert.equal(window.nekoMusicMood.category(), 'joyful');
});

test('a rate-limited or failed mood request is retried a few times for the same track only', async () => {
    const calls = [], timers = [];
    let audible = true, playbackId = 'pb-1';
    const window = {
        getMusicPlaybackSnapshot: () => ({ audible, playbackId, track: { name: '晴天', neteaseId: 1 } }),
        addEventListener() {}, dispatchEvent() {}, setInterval() { return 1; }, clearInterval() {},
        setTimeout(fn, ms) { if (ms === 20000) timers.push(fn); return timers.length; }, clearTimeout() {}
    };
    const fetch = () => {
        calls.push(playbackId);
        return calls.length === 2
            ? Promise.reject(new Error('offline'))
            : Promise.resolve({ ok: true, json: async () => ({ category: 'unknown', reason: 'rate_limited', confidence: 0 }) });
    };
    vm.runInNewContext(MOOD, { window, fetch, AbortController, CustomEvent: class { constructor(t) { this.type = t; } }, Date, console });
    window.nekoMusicMood.sync(); await flush();
    for (let i = 0; i < 5; i++) { const fn = timers.shift(); if (fn) fn(); await flush(); }
    assert.equal(calls.length, 4);  // first try + three retries, then it stops
    playbackId = 'pb-2'; window.nekoMusicMood.sync(); await flush();
    const stale = timers.shift();
    assert.equal(calls.length, 5);
    playbackId = 'pb-3'; window.nekoMusicMood.sync(); await flush();
    if (stale) stale(); await flush();
    assert.deepEqual(calls.slice(4), ['pb-2', 'pb-3']);
});

test('no player snapshot API, no mood request', async () => {
    const h = moodHarness(null);
    h.window.nekoMusicMood.sync(); await flush();
    assert.equal(h.requests.length, 0);
});

function contextHarness({ local = true, params = {}, listeningSource = 'music' } = {}) {
    let now = 50000, playback = { audible: true, playbackId: 'pb-1' };
    const listeners = {}, broadcasts = [], timers = [];
    const coreModel = { getParameterValueById: id => (id in params ? params[id] : 0) };
    const manager = local ? {
        currentModel: { visible: true, renderable: true, worldAlpha: 1, internalModel: { coreModel } },
        modelName: 'yui-origin',
        getHeadScreenRectInfo: () => ({ rect: { left: 10, top: 10, width: 50, height: 50 } })
    } : null;
    const window = {
        lanlan_config: { lanlan_name: 'Neko' },
        live2dManager: manager,
        innerWidth: 800, innerHeight: 600,
        getMusicPlaybackSnapshot: () => playback,
        nekoMusicListening: { snapshot: () => ({ source: listeningSource, playbackId: 'pb-1', expression: 'expressions/listening.exp3.json' }) },
        __nekoBroadcastChatMirror: payload => broadcasts.push(payload),
        crypto: { randomUUID: () => 'nonce-1' },
        addEventListener(type, fn) { (listeners[type] ||= []).push(fn); },
        setTimeout(fn) { timers.push(fn); return timers.length; }, clearTimeout() {}
    };
    vm.runInNewContext(CONTEXT, { window, document: { visibilityState: 'visible' }, Date: { now: () => now }, Map, WeakMap, Promise, console });
    return {
        window, broadcasts, timers,
        advance(ms) { now += ms; },
        setPlayback(value) { playback = value; },
        deliver(detail) { for (const fn of listeners['neko:listening-context'] || []) fn({ detail }); }
    };
}

test('an observation reports only what the model shows for the current track', async () => {
    const h = contextHarness({ params: { ParamMouthForm: 0.5, ParamAngleZ: 8, Param74: 1 } });
    const packet = await h.window.nekoListeningContext.capture('req-1');
    assert.equal(packet.character_name, 'Neko');
    assert.equal(packet.playback_id, 'pb-1');
    assert.equal(packet.expression, 'expressions/listening.exp3.json');
    assert.deepEqual([...packet.facts], ['smile', 'head_tilt', 'heart_hands']);
    assert.equal(h.window.nekoListeningContext.forMessage(packet), packet);
    h.setPlayback({ audible: true, playbackId: 'pb-2' });
    assert.equal(h.window.nekoListeningContext.forMessage(packet), null);
});

test('a chat-owned face is not reported as a listening expression', async () => {
    const h = contextHarness({ listeningSource: 'chat', params: { ParamMouthForm: 0.9 } });
    const packet = await h.window.nekoListeningContext.capture('req-1');
    assert.equal(packet.expression, null);
    assert.deepEqual([...packet.facts], []);
});

test('nothing is captured while no music is audible', async () => {
    const h = contextHarness();
    h.setPlayback({ audible: false, playbackId: 'pb-1' });
    assert.equal(await h.window.nekoListeningContext.capture('req-1'), null);
});

test('the chat window asks the model window once and accepts only the matching answer', async () => {
    const h = contextHarness({ local: false });
    const pending = h.window.nekoListeningContext.capture('req-1');
    assert.equal(h.broadcasts.length, 1);
    assert.equal(h.broadcasts[0].type, 'listening_context_request');
    const snapshot = { version: 1, request_id: 'req-1', character_name: 'Neko', captured_at: 50000, playback_id: 'pb-1', expression: null, facts: [] };
    h.deliver({ type: 'listening_context_response', nonce: 'nonce-1', characterName: 'Other', snapshot });
    h.deliver({ type: 'listening_context_response', nonce: 'nonce-1', characterName: 'Neko', snapshot });
    assert.deepEqual(await pending, snapshot);
});

test('an unanswered request gives up with nothing', async () => {
    const h = contextHarness({ local: false });
    const pending = h.window.nekoListeningContext.capture('req-1');
    h.timers.forEach(fn => fn());
    assert.equal(await pending, null);
});
