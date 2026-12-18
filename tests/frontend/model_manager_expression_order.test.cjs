'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync(path.resolve(__dirname, '../../static/js/model_manager/page-controller.js'), 'utf8');

function section(first, next) {
    const start = source.indexOf(first);
    const end = source.indexOf(next, start);
    assert.ok(start >= 0 && end > start, first);
    return source.slice(start, end);
}

function deferred() {
    let resolve;
    let reject;
    const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
    return { promise, resolve, reject };
}

// Run the real edit and preview listeners. Pause the native persistent playback
// after the POST, so a click in this window is deterministic on fast machines.
function fixture({ holdPost = false } = {}) {
    const calls = [];
    const started = deferred();
    const playback = deferred();
    let preview;
    let add;
    function model(label) {
        const expressionManager = {
            definitions: [{ File: 'one.exp3.json' }, { File: 'two.exp3.json' }],
            async setExpression(i) { calls.push(label + ':' + i); },
        };
        return { label, internalModel: { motionManager: { expressionManager } } };
    }
    const ctx = vm.createContext({
        currentModelType: 'live2d',
        currentModelInfo: {},
        live2dModel: model('first'),
        expressionSelect: { value: '' },
        playExpressionBtn: { addEventListener(_, fn) { preview = fn; } },
        persistentSelect: {
            value: 'new.exp3.json',
            disabled: false,
            addEventListener(_, fn) { add = fn; },
        },
        window: {
            live2dManager: {
                getCurrentModel: () => ctx.live2dModel,
                async syncEmotionMappingWithServer() {},
                async setupPersistentExpressions() {
                    const owner = ctx.live2dModel;
                    started.resolve();
                    await playback.promise;
                    calls.push(owner.label + ':mapped');
                },
            },
        },
        Live2DManager: { workshopModelFilesUrl: () => false },
        RequestHelper: {
            async fetchJson(_, options) {
                if (holdPost && options?.method === 'POST') {
                    started.resolve();
                    return playback.promise;
                }
                return options?.method === 'POST' ? { success: true }
                    : { success: true, config: { expressions: { '常驻': ['old.exp3.json'] } } };
            },
        },
        emotionMappingUrl() { return '/mapping'; },
        workshopPreviewLoaded() { return false; },
        samePersistentExpression(left, right) { return left === right; },
        async loadPersistentExpressions() {},
        t: key => key,
        showStatus() {},
        setTimeout: () => 1,
        clearTimeout() {},
    });
    vm.runInContext([
        section('let live2dModelLoadGeneration = 0;', 'let pngtuberModelListSequence = 0;'),
        section("playExpressionBtn.addEventListener('click', async () => {", 'let savingInProgress = false;'),
        section("persistentSelect.addEventListener('change', async () => {", 'function setControlsDisabled(disabled)'),
    ].join('\n'), ctx);
    return {
        calls, started, playback, add,
        remove: () => ctx.window.removePersistentExpression('old.exp3.json'),
        play(name) { ctx.expressionSelect.value = name + '.exp3.json'; return preview(); },
        switchModel() {
            ctx.live2dModel = model('second');
            vm.runInContext('live2dModelLoadGeneration += 1;', ctx);
        },
    };
}

for (const operation of ['add', 'remove']) {
    test('latest preview wins against an earlier persistent ' + operation, async () => {
        const f = fixture();
        const edit = f[operation]();
        await f.started.promise;
        const first = f.play('one');
        const last = f.play('two');
        f.playback.resolve();
        await Promise.all([edit, first, last]);
        assert.deepEqual(f.calls, ['first:mapped', 'first:1']);
    });
}

for (const holdPost of [true, false]) {
    const stage = holdPost ? 'save' : 'native playback';
    test('failed persistent ' + stage + ' releases a waiting preview', async () => {
        const f = fixture({ holdPost });
        const edit = f.add();
        await f.started.promise;
        const preview = f.play('one');
        assert.deepEqual(f.calls, []);
        f.playback.reject(new Error(stage + ' failed'));
        await Promise.all([edit, preview]);
        assert.deepEqual(f.calls, ['first:0']);
        const next = f.play('two');
        assert.deepEqual(f.calls, ['first:0', 'first:1']);
        await next;
    });
}

test('a replacement model starts immediately and the old preview cannot follow it', async () => {
    const f = fixture();
    const edit = f.remove();
    await f.started.promise;
    const stale = f.play('one');
    f.switchModel();
    const next = f.play('two');
    assert.deepEqual(f.calls, ['second:1']);
    f.playback.resolve();
    await Promise.all([edit, stale, next]);
    assert.deepEqual(f.calls, ['second:1', 'first:mapped']);
});
