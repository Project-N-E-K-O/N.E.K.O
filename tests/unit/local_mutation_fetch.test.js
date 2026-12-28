const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const root = path.resolve(__dirname, '../..');
const read = file => fs.readFileSync(path.join(root, file), 'utf8');

// A backend that takes writes with its current token only.
function page({ token = 'one', reply } = {}) {
    const state = { token, calls: [] };
    const answer = (status, body) => ({ ok: status < 400, status, json: async () => body, clone() { return answer(status, body); } });
    const window = {};
    vm.runInNewContext(read('static/js/local-mutation-fetch.js'), {
        window,
        fetch: async (url, options = {}) => {
            if (url === '/api/config/mutation_token') { state.calls.push('token'); state.tokenSignal = options.signal; return state.offline ? Promise.reject(new Error('offline')) : answer(200, { autostart_csrf_token: state.token }); }
            state.calls.push(options.headers['X-CSRF-Token'] || 'none'); state.last = options;
            if (reply) return answer(...reply);
            return options.headers['X-CSRF-Token'] === state.token ? answer(200, { success: true }) : answer(403, { success: false, error_code: 'csrf_validation_failed' });
        },
    });
    return { state, send: options => window.localMutationFetch('/api/live2d/x', options) };
}

test('a write carries the token, which is asked for once, and keeps what the caller sent', async () => {
    const { state, send } = page();
    for (let i = 0; i < 2; i++) assert.equal((await send({ method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' })).status, 200);
    assert.deepEqual(state.calls, ['token', 'one', 'one']);
    assert.deepEqual([state.last.method, state.last.body, state.last.headers['Content-Type']], ['POST', '{}', 'application/json']);
});

test('after the backend restarted the token is renewed once and the write sent again', async () => {
    const { state, send } = page();
    const { signal } = new AbortController();
    await send({ method: 'POST', signal }); assert.ok(state.tokenSignal === signal && state.last.signal === signal, 'giving up covers the token as well'); state.token = 'two'; state.calls.length = 0;
    assert.equal((await send({ method: 'POST' })).status, 200);
    assert.deepEqual(state.calls, ['one', 'token', 'two']);
});

test('no endless retries, and other refusals are the caller\'s', async () => {
    const refused = page({ reply: [403, { error_code: 'csrf_validation_failed' }] });
    assert.equal((await refused.send({ method: 'POST' })).status, 403); assert.deepEqual(refused.state.calls, ['token', 'one', 'token', 'one']);
    const outside = page({ reply: [403, { success: false, error: 'outside the model folder' }] });
    assert.equal((await outside.send({ method: 'POST' })).status, 403); assert.deepEqual(outside.state.calls, ['token', 'one']);
    const givenUp = page(), stop = new AbortController(); givenUp.state.offline = true; stop.abort();
    await assert.rejects(givenUp.send({ method: 'POST', signal: stop.signal })); assert.deepEqual(givenUp.state.calls, ['token'], 'nothing is written after giving up');
    const offline = page(); offline.state.offline = true;
    assert.equal((await offline.send({ method: 'POST' })).status, 403);
});

test('every page that saves model settings or uploads a model sends the token', () => {
    const helper = '/static/js/local-mutation-fetch.js';
    for (const [template, user] of [
        ['templates/live2d_emotion_manager.html', 'window.localMutationFetch(savingModelInfo.mappingUrl'],
        ['templates/live2d_parameter_editor.html', '/static/js/live2d_parameter_editor.js'],
        ['templates/vrm_emotion_manager.html', '/static/js/vrm_emotion_manager.js'],
        ['templates/mmd_emotion_manager.html', '/static/js/mmd_emotion_manager.js'],
        ['templates/emote_maker.html', '/static/js/emote_maker.js'],
    ]) {
        const html = read(template), at = html.indexOf(helper);
        assert.ok(at > 0 && at < html.indexOf(user), template);
    }
    assert.match(read('static/js/live2d_parameter_editor.js'), /dependencies\.fetchImpl\s+\|\| \(\(url, options\) => window\.localMutationFetch\(url, [\s\S]{0,1200}?await fetchImpl\(`\/api\/live2d\/save_model_parameters/);
    assert.match(read('static/js/vrm_emotion_manager.js'), /localMutationFetch\(`\/api\/model\/vrm\/emotion_mapping\//);
    assert.match(read('static/js/mmd_emotion_manager.js'), /localMutationFetch\('\/api\/model\/mmd\/emotion_mapping'/);
    assert.match(read('static/js/emote_maker.js'), /localMutationFetch\(packModule\.uploadUrl\(\)/);
    const manager = read('static/js/model_manager/page-controller.js');
    for (const path of ['mmd/upload_animation', 'mmd/upload_zip', 'pngtuber/upload_model']) assert.ok(manager.includes(`modelManagerMutationFetch('/api/model/${path}', {`), path);
    assert.match(manager, /isZip \? '\/api\/model\/mmd\/upload_zip' : '\/api\/model\/mmd\/upload';\s+const response = await modelManagerMutationFetch\(uploadUrl, \{/);
    assert.doesNotMatch(manager, /[^\w]fetch\('\/api\/model\/(?:mmd|pngtuber)\/upload/);
});

test('no save waits for the model lookup behind page_config, which may wait for Steam', { timeout: 5000 }, async () => {
    const manager = read('static/js/model_manager/page-controller.js');
    const cut = (from, to) => manager.slice(manager.indexOf(from), manager.indexOf(to));
    for (const [source, send] of [
        [read('static/js/local-mutation-fetch.js'), 'window.localMutationFetch'],
        [cut("let _modelManagerCsrfToken = '';", 'window.requestOptionalPNGTuber ='), 'modelManagerMutationFetch'],
    ]) {
        const sent = [];
        const context = {
            window: {},
            fetch: (url, options) => {
                if (url === '/api/config/page_config') return new Promise(() => {});
                sent.push([url, options.headers?.['X-CSRF-Token']]);
                return Promise.resolve({ ok: true, status: 200, json: async () => ({ autostart_csrf_token: 'one' }) });
            },
        };
        vm.runInNewContext(source + ';globalThis.send = ' + send, context);
        await context.send('/x', { method: 'POST' });
        assert.deepEqual(sent, [['/api/config/mutation_token', undefined], ['/x', 'one']], send);
    }
});
