'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { createRequire } = require('node:module');
const test = require('node:test');

const root = path.resolve(__dirname, '../..');
const frontendRequire = createRequire(
    process.env.NEKO_FRONTEND_PACKAGE || path.join(root, 'frontend/react-neko-chat/package.json')
);
const { JSDOM } = frontendRequire('jsdom');

function deferred() {
    let resolve, reject;
    const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
    return { promise, resolve, reject };
}

async function flushMicrotasks(n = 20) {
    for (let i = 0; i < n; i++) await Promise.resolve();
}

function createEmotionManagerDom(fetchHandler) {
    const html = fs.readFileSync(path.join(root, 'templates/live2d_emotion_manager.html'), 'utf8');
    const markerStart = 'const modelSelect = document.getElementById(\'model-select\');';
    const startIdx = html.indexOf(markerStart);
    const endIdx = html.indexOf('</script>', startIdx);
    assert.ok(startIdx >= 0 && endIdx > startIdx, 'must locate inline script in live2d_emotion_manager.html');
    const inlineScript = '(function () {\n'
        + html.slice(startIdx, endIdx)
        + '\nwindow.saveEmotionMapping = saveEmotionMapping;\n})();\n';

    const dom = new JSDOM(html, {
        url: 'http://127.0.0.1:48911/live2d_emotion_manager',
        runScripts: 'outside-only',
        pretendToBeVisual: true,
    });
    const w = dom.window;
    w.CSS = { escape: value => String(value).replace(/"/g, '\\"') };
    w.i18n = { isInitialized: true, t: (k, p) => (typeof p === 'string' ? p : k) };
    w.i18next = w.i18n;
    w.t = (k, p) => (typeof p === 'string' ? p : k);
    w.requestAnimationFrame = () => 0;
    w.setTimeout = () => 0;
    w.clearTimeout = () => {};
    w.setInterval = () => 0;
    w.clearInterval = () => {};
    w.console = { log() {}, warn() {}, error: (...args) => console.error('[emotion_mgr]', ...args) };
    w.fetch = fetchHandler;

    w.eval(fs.readFileSync(path.join(root, 'static/js/local-mutation-fetch.js'), 'utf8'));
    w.eval(inlineScript);
    return { dom, w, doc: w.document };
}

test('F0507: switching models hides config, disables save/reset until ready, and ignores late responses', async () => {
    const modelAFilesGate = deferred();
    const modelAMappingGate = deferred();
    const postCalls = [];

    const { w, doc } = createEmotionManagerDom(async (url, init = {}) => {
        const u = String(url);
        if (u === '/api/live2d/models') {
            return {
                ok: true,
                status: 200,
                json: async () => ([
                    { name: 'ModelA', source: 'user_mods' },
                    { name: 'ModelB', source: 'user_mods' },
                    { name: 'ModelC', source: 'user_mods' },
                ]),
            };
        }
        if (u === '/api/live2d/model_files/ModelA') {
            return {
                ok: true,
                status: 200,
                json: async () => await modelAFilesGate.promise,
            };
        }
        if (u === '/api/live2d/model_files/ModelB') {
            return {
                ok: true,
                status: 200,
                json: async () => ({
                    success: true,
                    motion_files: ['motions/b_happy.motion3.json'],
                    expression_files: ['expressions/b_smile.exp3.json'],
                }),
            };
        }
        if (u === '/api/live2d/model_files/ModelC') {
            return {
                ok: false,
                status: 500,
                statusText: 'Internal Server Error',
                json: async () => ({ success: false }),
            };
        }
        if (u === '/api/live2d/emotion_mapping/ModelA') {
            return {
                ok: true,
                status: 200,
                json: async () => await modelAMappingGate.promise,
            };
        }
        if (u === '/api/live2d/emotion_mapping/ModelB') {
            if ((init.method || 'GET') === 'POST') {
                postCalls.push({ url: u, body: JSON.parse(init.body) });
                return { ok: true, status: 200, json: async () => ({ success: true }) };
            }
            return {
                ok: true,
                status: 200,
                json: async () => ({
                    success: true,
                    config: {
                        motions: { happy: ['motions/b_happy.motion3.json'] },
                        expressions: { happy: ['expressions/b_smile.exp3.json'] },
                    },
                }),
            };
        }
        if (u === '/api/live2d/model_config/ModelB') {
            if ((init.method || 'GET') === 'POST') {
                postCalls.push({ url: u, body: JSON.parse(init.body) });
                return { ok: true, status: 200, json: async () => ({ success: true }) };
            }
            return {
                ok: true,
                status: 200,
                json: async () => ({
                    success: true,
                    config: {
                        FileReferences: { Motions: {}, Expressions: [] },
                    },
                }),
            };
        }
        return { ok: true, status: 200, json: async () => ({ success: true }) };
    });

    await flushMicrotasks();

    const items = Array.from(doc.querySelectorAll('.singleselect-item'));
    const itemA = items.find(el => el.dataset.value === 'ModelA');
    const itemB = items.find(el => el.dataset.value === 'ModelB');
    const itemC = items.find(el => el.dataset.value === 'ModelC');
    const emotionConfig = doc.getElementById('emotion-config');
    const saveBtn = doc.getElementById('save-btn');
    const resetBtn = doc.getElementById('reset-btn');

    // Step 1: Select ModelA (files pending) -> config hidden, save/reset disabled
    itemA.click();
    assert.equal(emotionConfig.style.display, 'none');
    assert.equal(saveBtn.disabled, true);
    assert.equal(resetBtn.disabled, true);

    // Step 2: Finish ModelA completely so checkboxes are populated & visible
    modelAFilesGate.resolve({
        success: true,
        motion_files: ['motions/a_old.motion3.json'],
        expression_files: ['expressions/a_old.exp3.json'],
    });
    modelAMappingGate.resolve({
        success: true,
        config: {
            motions: { happy: ['motions/a_old.motion3.json'] },
            expressions: {},
        },
    });
    await flushMicrotasks(30);
    assert.equal(emotionConfig.style.display, 'block');
    assert.equal(saveBtn.disabled, false);

    // Step 3: Now switch to ModelC (fails with HTTP 500) -> old ModelA checkboxes must be cleared, config hidden, save disabled, save click sends 0 POSTs
    itemC.click();
    assert.equal(emotionConfig.style.display, 'none', 'must hide config immediately on switch');
    assert.equal(saveBtn.disabled, true, 'must disable save immediately on switch');
    assert.equal(
        doc.querySelectorAll('.emotion-motion-select[data-emotion="happy"] input').length,
        0,
        'must clear old ModelA checkboxes immediately on switch'
    );
    await flushMicrotasks(30);
    assert.equal(emotionConfig.style.display, 'none', 'failed model load must keep config hidden');
    assert.equal(saveBtn.disabled, true, 'failed model load must keep save disabled');
    await w.saveEmotionMapping();
    assert.equal(postCalls.length, 0, 'saving while unready must send 0 POSTs');

    // Step 4: Race condition — select ModelB after failed ModelC (or test slow ModelA mapping vs ModelB)
    itemB.click();
    await flushMicrotasks(30);
    assert.equal(emotionConfig.style.display, 'block');
    assert.equal(saveBtn.disabled, false);
    const happyMotionB = doc.querySelector('.emotion-motion-select[data-emotion="happy"] input');
    assert.ok(happyMotionB && happyMotionB.value === 'motions/b_happy.motion3.json');
    assert.equal(happyMotionB.checked, true);

    // Clicking save now posts ModelB's own motions, never ModelA's, and emits 0 POST /model_config calls
    await w.saveEmotionMapping();
    assert.equal(postCalls.length, 1);
    assert.equal(postCalls[0].url, '/api/live2d/emotion_mapping/ModelB');
    assert.deepEqual(postCalls[0].body.motions, { happy: ['motions/b_happy.motion3.json'] });
});

test('F0507: late loadEmotionMapping response from previous selection cannot clobber newer model checkboxes', async () => {
    const slowMappingA = deferred();
    const { doc } = createEmotionManagerDom(async (url) => {
        const u = String(url);
        if (u === '/api/live2d/models') {
            return {
                ok: true,
                status: 200,
                json: async () => ([
                    { name: 'ModelA', source: 'user_mods' },
                    { name: 'ModelB', source: 'user_mods' },
                ]),
            };
        }
        if (u === '/api/live2d/model_files/ModelA') {
            return {
                ok: true,
                status: 200,
                json: async () => ({
                    success: true,
                    motion_files: ['motions/shared.motion3.json'],
                    expression_files: [],
                }),
            };
        }
        if (u === '/api/live2d/model_files/ModelB') {
            return {
                ok: true,
                status: 200,
                json: async () => ({
                    success: true,
                    motion_files: ['motions/shared.motion3.json'],
                    expression_files: [],
                }),
            };
        }
        if (u === '/api/live2d/emotion_mapping/ModelA') {
            return {
                ok: true,
                status: 200,
                json: async () => await slowMappingA.promise,
            };
        }
        if (u === '/api/live2d/emotion_mapping/ModelB') {
            return {
                ok: true,
                status: 200,
                json: async () => ({
                    success: true,
                    config: {
                        motions: { happy: ['motions/shared.motion3.json'] },
                        expressions: {},
                    },
                }),
            };
        }
        return { ok: true, status: 200, json: async () => ({ success: true }) };
    });

    await flushMicrotasks();
    const items = Array.from(doc.querySelectorAll('.singleselect-item'));
    items[0].click(); // ModelA: files resolve immediately, mapping awaits slowMappingA
    await flushMicrotasks(10);

    items[1].click(); // ModelB: finishes completely with happy checked
    await flushMicrotasks(30);

    const happyCb = doc.querySelector('.emotion-motion-select[data-emotion="happy"] input');
    assert.equal(happyCb.checked, true);

    // Late ModelA mapping resolves with happy UNCHECKED and sad CHECKED -> must be discarded!
    slowMappingA.resolve({
        success: true,
        config: {
            motions: { sad: ['motions/shared.motion3.json'] },
            expressions: {},
        },
    });
    await flushMicrotasks(30);

    assert.equal(
        doc.querySelector('.emotion-motion-select[data-emotion="happy"] input').checked,
        true,
        'late ModelA mapping must not uncheck ModelB happy'
    );
    assert.equal(
        doc.querySelector('.emotion-motion-select[data-emotion="sad"] input').checked,
        false,
        'late ModelA mapping must not check ModelB sad'
    );
});

test('F0063: saveEmotionMapping uses single atomic POST preserving non-UI motions/expressions without touching /model_config', async () => {
    const postBodies = [];
    const modelConfigCalls = [];
    let failPreSaveMappingMode = null;

    const { w, doc } = createEmotionManagerDom(async (url, init = {}) => {
        const u = String(url);
        if (u === '/api/live2d/models') {
            return {
                ok: true,
                status: 200,
                json: async () => ([{ name: 'ModelRich', source: 'user_mods' }]),
            };
        }
        if (u === '/api/live2d/model_files/ModelRich') {
            return {
                ok: true,
                status: 200,
                json: async () => ({
                    success: true,
                    motion_files: ['motions/happy1.motion3.json', 'motions/tap.motion3.json'],
                    expression_files: ['expressions/happy.exp3.json', 'expressions/perm.exp3.json'],
                }),
            };
        }
        if (u.startsWith('/api/live2d/model_config')) {
            modelConfigCalls.push(u);
            throw new Error(`Unexpected /model_config call: ${u}`);
        }
        if (u === '/api/live2d/emotion_mapping/ModelRich') {
            if ((init.method || 'GET') === 'POST') {
                postBodies.push(JSON.parse(init.body));
                return { ok: true, status: 200, json: async () => ({ success: true }) };
            }
            if (failPreSaveMappingMode === 'http500') {
                return { ok: false, status: 500, statusText: 'Server Error', json: async () => ({}) };
            }
            if (failPreSaveMappingMode === 'biz_fail') {
                return { ok: true, status: 200, json: async () => ({ success: false, error: 'boom' }) };
            }
            if (failPreSaveMappingMode === 'network') {
                throw new Error('ECONNRESET');
            }
            return {
                ok: true,
                status: 200,
                json: async () => ({
                    success: true,
                    config: {
                        motions: {
                            TapBody: ['motions/tap.motion3.json'],
                            idle: ['motions/idle_lower.motion3.json'],
                            empty_group: [],
                            happy: ['motions/happy1.motion3.json'],
                        },
                        expressions: {
                            '常驻': ['exp/blush.exp3.json', 'exp/glasses.exp3.json'],
                            custom_group: ['exp/cg.exp3.json'],
                            spaced_group: [' exp/face.exp3.json'],
                            legacy_empty: [],
                        },
                    },
                }),
            };
        }
        return { ok: true, status: 200, json: async () => ({ success: true }) };
    });

    await flushMicrotasks();
    doc.querySelector('.singleselect-item').click();
    await flushMicrotasks(30);

    // Save with happy checked -> TapBody, idle, empty_group, multi-file '常驻', custom_group preserved; legacy_empty skipped; 0 /model_config calls
    await w.saveEmotionMapping();
    assert.equal(postBodies.length, 1);
    assert.equal(modelConfigCalls.length, 0, 'Option A must not call /api/live2d/model_config*');
    assert.deepEqual(postBodies[0].motions, {
        TapBody: ['motions/tap.motion3.json'],
        idle: ['motions/idle_lower.motion3.json'],
        empty_group: [],
        happy: ['motions/happy1.motion3.json'],
    });
    assert.deepEqual(postBodies[0].expressions, {
        '常驻': ['exp/blush.exp3.json', 'exp/glasses.exp3.json'],
        custom_group: ['exp/cg.exp3.json'],
        spaced_group: [' exp/face.exp3.json'],
    });

    // Reset + Save -> clears UI emotion 'happy', still preserves non-UI motions & expressions
    doc.getElementById('reset-btn').click();
    await w.saveEmotionMapping();
    assert.equal(postBodies.length, 2);
    assert.deepEqual(postBodies[1].motions, {
        TapBody: ['motions/tap.motion3.json'],
        idle: ['motions/idle_lower.motion3.json'],
        empty_group: [],
    });
    assert.deepEqual(postBodies[1].expressions, {
        '常驻': ['exp/blush.exp3.json', 'exp/glasses.exp3.json'],
        custom_group: ['exp/cg.exp3.json'],
        spaced_group: [' exp/face.exp3.json'],
    });

    // Pre-save GET failure (HTTP/business/network) aborts POST and re-enables save button
    const statusEl = doc.querySelector('.status-message');
    for (const [mode, expectedSnippet] of [['http500', '500'], ['biz_fail', 'boom'], ['network', 'ECONNRESET']]) {
        statusEl.className = 'status-message';
        statusEl.textContent = '';
        failPreSaveMappingMode = mode;
        await w.saveEmotionMapping();
        assert.equal(postBodies.length, 2, `must abort POST when pre-save GET fails (${mode})`);
        assert.equal(doc.getElementById('save-btn').disabled, false, 'save button must re-enable after aborted save');
        assert.equal(statusEl.classList.contains('status-error'), true);
        assert.ok(statusEl.textContent.includes(expectedSnippet), `error status for ${mode} must include ${expectedSnippet}, got: ${statusEl.textContent}`);
    }
});

test('F0063 + F0507: model switch mid-save aborts cleanly without emitting stale POST or status', async () => {
    const preSaveGetAStarted = deferred();
    const preSaveGetA = deferred();
    const postCalls = [];

    const { w, doc } = createEmotionManagerDom(async (url, init = {}) => {
        const u = String(url);
        if (u === '/api/live2d/models') {
            return {
                ok: true,
                status: 200,
                json: async () => ([
                    { name: 'ModelA', source: 'user_mods' },
                    { name: 'ModelB', source: 'user_mods' },
                ]),
            };
        }
        if (u === '/api/live2d/model_files/ModelA') {
            return {
                ok: true,
                status: 200,
                json: async () => ({
                    success: true,
                    motion_files: ['motions/a.motion3.json'],
                    expression_files: [],
                }),
            };
        }
        if (u === '/api/live2d/model_files/ModelB') {
            return {
                ok: true,
                status: 200,
                json: async () => ({
                    success: true,
                    motion_files: ['motions/b.motion3.json'],
                    expression_files: [],
                }),
            };
        }
        if (u === '/api/live2d/emotion_mapping/ModelA') {
            if ((init.method || 'GET') === 'POST') {
                postCalls.push({ url: u, body: JSON.parse(init.body) });
                return { ok: true, status: 200, json: async () => ({ success: true }) };
            }
            if (!preSaveGetA.initialDone) {
                preSaveGetA.initialDone = true;
                return {
                    ok: true,
                    status: 200,
                    json: async () => ({ success: true, config: { motions: { happy: ['motions/a.motion3.json'] }, expressions: {} } }),
                };
            }
            preSaveGetAStarted.resolve();
            return await preSaveGetA.promise;
        }
        if (u === '/api/live2d/emotion_mapping/ModelB') {
            if ((init.method || 'GET') === 'POST') {
                postCalls.push({ url: u, body: JSON.parse(init.body) });
            }
            return {
                ok: true,
                status: 200,
                json: async () => ({ success: true, config: { motions: { happy: ['motions/b.motion3.json'] }, expressions: {} } }),
            };
        }
        throw new Error(`Unexpected fetch URL: ${u}`);
    });

    await flushMicrotasks();
    const items = Array.from(doc.querySelectorAll('.singleselect-item'));
    items[0].click();
    await flushMicrotasks(30);

    const savePromise = w.saveEmotionMapping();
    await preSaveGetAStarted.promise;

    // Switch to ModelB strictly after ModelA pre-save GET is in flight
    items[1].click();
    await flushMicrotasks(30);
    const statusEl = doc.querySelector('.status-message');
    const modelBStatusClass = statusEl.className;
    const modelBStatusText = statusEl.textContent;

    preSaveGetA.resolve({
        ok: true,
        status: 200,
        json: async () => ({ success: true, config: { motions: { happy: ['motions/a.motion3.json'] }, expressions: {} } }),
    });
    await savePromise;
    await flushMicrotasks(10);

    assert.equal(postCalls.length, 0, 'model switch during pre-save GET must abort stale POST');
    assert.equal(doc.getElementById('save-btn').disabled, false, 'ModelB save button must remain enabled');
    assert.equal(statusEl.className, modelBStatusClass, 'late stale save must not alter ModelB status class');
    assert.equal(statusEl.textContent, modelBStatusText, 'late stale save must not alter ModelB status message');
});

test('F0063: per-model save queue serializes overlapping saves for the same model across model switches', async () => {
    const post1Gate = deferred();
    const trace = [];
    let postIndex = 0;

    const { w, doc } = createEmotionManagerDom(async (url, init = {}) => {
        const u = String(url);
        if (u === '/api/live2d/models') {
            return {
                ok: true,
                status: 200,
                json: async () => ([
                    { name: 'ModelA', source: 'user_mods' },
                    { name: 'ModelB', source: 'user_mods' },
                ]),
            };
        }
        if (u === '/api/live2d/model_files/ModelA') {
            return {
                ok: true,
                status: 200,
                json: async () => ({
                    success: true,
                    motion_files: ['motions/a1.motion3.json', 'motions/a2.motion3.json'],
                    expression_files: [],
                }),
            };
        }
        if (u === '/api/live2d/model_files/ModelB') {
            return {
                ok: true,
                status: 200,
                json: async () => ({
                    success: true,
                    motion_files: ['motions/b.motion3.json'],
                    expression_files: [],
                }),
            };
        }
        if (u === '/api/live2d/emotion_mapping/ModelA') {
            if ((init.method || 'GET') === 'POST') {
                postIndex += 1;
                const idx = postIndex;
                const body = JSON.parse(init.body);
                trace.push(`post${idx}:start`);
                if (idx === 1) {
                    await post1Gate.promise;
                }
                trace.push(`post${idx}:end`);
                return { ok: true, status: 200, json: async () => ({ success: true, body }) };
            }
            trace.push('getA');
            return {
                ok: true,
                status: 200,
                json: async () => ({ success: true, config: { motions: { happy: ['motions/a1.motion3.json'] }, expressions: {} } }),
            };
        }
        if (u === '/api/live2d/emotion_mapping/ModelB') {
            return {
                ok: true,
                status: 200,
                json: async () => ({ success: true, config: { motions: { happy: ['motions/b.motion3.json'] }, expressions: {} } }),
            };
        }
        throw new Error(`Unexpected fetch URL: ${u}`);
    });

    await flushMicrotasks();
    const items = Array.from(doc.querySelectorAll('.singleselect-item'));
    items[0].click();
    await flushMicrotasks(30);

    // Trigger Save #1 on ModelA and wait until its POST is suspended in flight
    const save1Promise = w.saveEmotionMapping();
    await flushMicrotasks(30);      // the token is asked for before the first write
    assert.ok(trace.includes('post1:start'));

    // Switch ModelA -> ModelB -> ModelA so save button re-enables on fresh selection, then trigger Save #2
    items[1].click();
    await flushMicrotasks(30);
    items[0].click();
    await flushMicrotasks(30);
    const traceLenBeforeSave2 = trace.length;

    const save2Promise = w.saveEmotionMapping();
    await flushMicrotasks(10);
    assert.equal(
        trace.slice(traceLenBeforeSave2).includes('getA'),
        false,
        'Save #2 pre-save GET for ModelA must wait until Save #1 finishes'
    );

    post1Gate.resolve();
    await Promise.all([save1Promise, save2Promise]);

    const postEvents = trace.filter(ev => ev.startsWith('post'));
    assert.deepEqual(postEvents, ['post1:start', 'post1:end', 'post2:start', 'post2:end']);
});

test('PR4730: Live2D empty model list updates empty-hint card and survives localechange', async () => {
    const { w, doc } = createEmotionManagerDom(async (url) => {
        if (String(url) === '/api/live2d/models') {
            return { ok: true, status: 200, json: async () => ([]) };
        }
        return { ok: true, status: 200, json: async () => ({ success: true }) };
    });

    await flushMicrotasks();
    assert.equal(doc.querySelector('.emotion-empty-hint').textContent, 'emotionManager.noModelsFound');
    assert.equal(doc.querySelector('#model-singleselect .selected-text').textContent, 'emotionManager.noModelsFound');

    // Simulate i18n updatePageTranslations clobbering [data-i18n] nodes before localechange fires.
    w.t = (k) => `en:${k}`;
    doc.querySelector('.emotion-empty-hint').textContent = 'en:emotionManager.pleaseSelectModel';
    doc.querySelector('#model-singleselect .selected-text').textContent = 'en:common.loading';
    w.dispatchEvent(new w.Event('localechange'));

    assert.equal(doc.querySelector('.emotion-empty-hint').textContent, 'en:emotionManager.noModelsFound');
    assert.equal(doc.querySelector('#model-singleselect .selected-text').textContent, 'en:emotionManager.noModelsFound');
    assert.equal(doc.querySelector('#model-select option').textContent, 'en:emotionManager.noModelsFound');
    assert.equal(doc.getElementById('status-message').textContent, 'en:emotionManager.noModelsFound');
});

test('PR4730: Live2D asset summary stays hidden on mapping load failure and selection survives localechange', async () => {
    let failMapping = true;
    const { w, doc } = createEmotionManagerDom(async (url) => {
        const u = String(url);
        if (u === '/api/live2d/models') {
            return { ok: true, status: 200, json: async () => ([{ name: 'ModelA', source: 'user_mods' }]) };
        }
        if (u === '/api/live2d/model_files/ModelA') {
            return {
                ok: true,
                status: 200,
                json: async () => ({
                    success: true,
                    motion_files: ['motions/happy.motion3.json'],
                    expression_files: ['expressions/smile.exp3.json'],
                }),
            };
        }
        if (u === '/api/live2d/emotion_mapping/ModelA') {
            if (failMapping) {
                return { ok: false, status: 500, statusText: 'Server Error', json: async () => ({ success: false }) };
            }
            return {
                ok: true,
                status: 200,
                json: async () => ({
                    success: true,
                    config: {
                        motions: { happy: ['motions/happy.motion3.json'] },
                        expressions: { happy: ['expressions/smile.exp3.json'] },
                    },
                }),
            };
        }
        return { ok: true, status: 200, json: async () => ({ success: true }) };
    });

    await flushMicrotasks();
    doc.querySelector('.singleselect-item').click();
    await flushMicrotasks(30);
    assert.equal(doc.getElementById('live2d-asset-summary').hidden, true);
    assert.equal(doc.getElementById('emotion-config').style.display, 'none');
    assert.equal(doc.querySelector('.emotion-empty-hint').textContent, 'emotionManager.loadModelFilesFailed');

    failMapping = false;
    doc.querySelector('.singleselect-item').click();
    await flushMicrotasks(30);
    assert.equal(doc.getElementById('live2d-asset-summary').hidden, false);
    assert.equal(doc.getElementById('live2d-motion-count').textContent, '1');
    assert.equal(doc.getElementById('live2d-expression-count').textContent, '1');

    // Simulate localechange after i18n overwrites [data-i18n] nodes.
    w.t = (k) => `en:${k}`;
    doc.querySelector('#model-singleselect .selected-text').textContent = 'en:common.loading';
    doc.querySelector('.emotion-motion-select[data-emotion="happy"] .selected-text').textContent = 'en:emotionManager.selectMotion';
    w.dispatchEvent(new w.Event('localechange'));

    assert.equal(doc.querySelector('#model-singleselect .selected-text').textContent, 'ModelA');
    const tags = Array.from(doc.querySelectorAll('.emotion-motion-select[data-emotion="happy"] .selected-tag')).map(el => el.textContent);
    assert.deepEqual(tags, ['happy']);
    assert.equal(doc.querySelector('.emotion-motion-select[data-emotion="sad"] .selected-text').textContent, 'en:emotionManager.selectMotion');
    assert.equal(doc.getElementById('status-message').textContent, 'en:emotionManager.configLoadSuccess');
});

test('PR4730: Live2D empty-hint shows common.loading while model list fetch is pending and survives localechange', async () => {
    const modelsGate = deferred();
    const { w, doc } = createEmotionManagerDom(async (url) => {
        if (String(url) === '/api/live2d/models') {
            await modelsGate.promise;
            return { ok: true, status: 200, json: async () => ([{ name: 'ModelA', source: 'user_mods' }]) };
        }
        return { ok: true, status: 200, json: async () => ({ success: true }) };
    });

    await flushMicrotasks();
    assert.equal(doc.querySelector('.emotion-empty-hint').textContent, 'common.loading');
    assert.equal(doc.querySelector('.emotion-empty-hint').getAttribute('data-i18n'), 'common.loading');
    assert.equal(doc.querySelector('#model-singleselect .selected-text').textContent, 'common.loading');

    // Switch language while /api/live2d/models is still in-flight.
    w.t = (k) => `en:${k}`;
    doc.querySelector('.emotion-empty-hint').textContent = 'en:emotionManager.pleaseSelectModel';
    w.dispatchEvent(new w.Event('localechange'));

    assert.equal(doc.querySelector('.emotion-empty-hint').textContent, 'en:common.loading');
    assert.equal(doc.querySelector('.emotion-empty-hint').getAttribute('data-i18n'), 'common.loading');
    assert.equal(doc.querySelector('#model-singleselect .selected-text').textContent, 'en:common.loading');

    // Once the model list resolves non-empty, both hint and placeholder switch to pleaseSelectModel
    // and sync their data-i18n attributes so a late updatePageTranslations() cannot revert to common.loading.
    modelsGate.resolve();
    await flushMicrotasks();
    assert.equal(doc.querySelector('.emotion-empty-hint').textContent, 'en:emotionManager.pleaseSelectModel');
    assert.equal(doc.querySelector('.emotion-empty-hint').getAttribute('data-i18n'), 'emotionManager.pleaseSelectModel');
    assert.equal(doc.querySelector('#model-singleselect .selected-text').textContent, 'en:emotionManager.pleaseSelectModel');
    assert.equal(doc.querySelector('#model-singleselect .selected-text').getAttribute('data-i18n'), 'emotionManager.pleaseSelectModel');
    assert.equal(doc.querySelector('#model-select option').getAttribute('data-i18n'), 'emotionManager.pleaseSelectModel');

    // Selecting a model removes data-i18n from the selected-text label so translation passes preserve the model name.
    doc.querySelector('.singleselect-item').click();
    await flushMicrotasks();
    assert.equal(doc.querySelector('#model-singleselect .selected-text').textContent, 'ModelA');
    assert.equal(doc.querySelector('#model-singleselect .selected-text').hasAttribute('data-i18n'), false);
});

test('workshop shared spellings of the same file show one checkbox', async () => {
    const { doc } = createEmotionManagerDom(async (url) => {
        const u = String(url);
        if (u === '/api/live2d/models') {
            return {
                ok: true,
                status: 200,
                json: async () => ([{
                    name: 'A',
                    source: 'steam_workshop',
                    item_id: '200',
                    path: '/workshop/200/Models/A.model3.json',
                }]),
            };
        }
        if (u.startsWith('/api/live2d/model_files_by_id/200')) {
            return {
                ok: true,
                status: 200,
                json: async () => ({
                    success: true,
                    model_config_url: '/workshop/200/Models/A.model3.json',
                    motion_files: ['../Shared/wave%20hi.motion3.json', '../Shared/wave hi.motion3.json'],
                    expression_files: ['../Shared/smile%20wide.exp3.json', '../Shared/smile wide.exp3.json'],
                }),
            };
        }
        if (u.startsWith('/api/live2d/emotion_mapping/200')) {
            return {
                ok: true,
                status: 200,
                json: async () => ({ success: true, config: { motions: {}, expressions: {} } }),
            };
        }
        return { ok: true, status: 200, json: async () => ({ success: true }) };
    });

    await flushMicrotasks();
    doc.querySelector('.singleselect-item').click();
    await flushMicrotasks(30);
    assert.equal(doc.querySelectorAll('.emotion-expression-select[data-emotion="happy"] input').length, 1);
    assert.equal(doc.querySelectorAll('.emotion-motion-select[data-emotion="happy"] input').length, 1);
});
