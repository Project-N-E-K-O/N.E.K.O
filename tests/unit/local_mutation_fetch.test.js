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
            if (url === '/api/config/page_config') { state.calls.push('token'); return state.offline ? Promise.reject(new Error('offline')) : answer(200, { autostart_csrf_token: state.token }); }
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
    await send({ method: 'POST' }); state.token = 'two'; state.calls.length = 0;
    assert.equal((await send({ method: 'POST' })).status, 200);
    assert.deepEqual(state.calls, ['one', 'token', 'two']);
});

test('no endless retries, and other refusals are the caller\'s', async () => {
    const refused = page({ reply: [403, { error_code: 'csrf_validation_failed' }] });
    assert.equal((await refused.send({ method: 'POST' })).status, 403); assert.deepEqual(refused.state.calls, ['token', 'one', 'token', 'one']);
    const outside = page({ reply: [403, { success: false, error: 'outside the model folder' }] });
    assert.equal((await outside.send({ method: 'POST' })).status, 403); assert.deepEqual(outside.state.calls, ['token', 'one']);
    const offline = page(); offline.state.offline = true;
    assert.equal((await offline.send({ method: 'POST' })).status, 403);
});

test('both pages that save Live2D settings load it before they use it', () => {
    for (const [template, use] of [['templates/live2d_emotion_manager.html', 'window.localMutationFetch(savingModelInfo.mappingUrl'], ['templates/live2d_parameter_editor.html', '/static/js/live2d_parameter_editor.js']]) {
        const html = read(template), at = html.indexOf('/static/js/local-mutation-fetch.js');
        assert.ok(at > 0 && at < html.indexOf(use), template);
    }
    assert.match(read('static/js/live2d_parameter_editor.js'), /dependencies\.fetchImpl \|\| window\.localMutationFetch;[\s\S]{0,700}?save_model_parameters/);
});
