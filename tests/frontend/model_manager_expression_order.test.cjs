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
function fixture({ holdPost = false, holdClear = false, holdPreview = false, holdSaves = false } = {}) {
    const timers = new Map();
    let nextTimer = 0;
    const statuses = [];
    const clearing = deferred();
    const clearStarted = deferred();
    const previewing = deferred();
    let select;
    const calls = [];
    let resident = ['old.exp3.json', 'other.exp3.json'];
    const saves = [];
    const started = deferred();
    const playback = deferred();
    let preview;
    let add;
    function model(label) {
        const expressionManager = {
            definitions: [{ File: 'one.exp3.json' }, { File: 'two.exp3.json' }],
            async setExpression(i) {
                calls.push(label + ':' + i);
                if (holdPreview) await previewing.promise;
            },
        };
        return { label, internalModel: { motionManager: { expressionManager } } };
    }
    const ctx = vm.createContext({
        currentModelType: 'live2d',
        currentModelInfo: {},
        live2dModel: model('first'),
        expressionSelect: { value: '', addEventListener(_, fn) { select = fn; } },
        playExpressionBtn: { addEventListener(_, fn) { preview = fn; } },
        persistentSelect: {
            value: 'new.exp3.json',
            disabled: false,
            addEventListener(_, fn) { add = fn; },
        },
        window: {
            live2dManager: {
                getCurrentModel: () => ctx.live2dModel,
                get currentModel() { return ctx.live2dModel; },
                async clearExpression() {
                    calls.push(ctx.live2dModel.label + ':clear');
                    clearStarted.resolve();
                    if (holdClear) await clearing.promise;
                },
                async smoothResetToInitialState() { calls.push(ctx.live2dModel.label + ':reset'); },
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
                if (options?.method === 'POST') assert.ok(options.send === ctx.modelManagerMutationFetch, 'a write is sent with the token');
                if (holdPost && options?.method === 'POST') {
                    started.resolve();
                    return playback.promise;
                }
                if (options?.method !== 'POST') return { success: true, config: { expressions: { '常驻': [...resident] } } };
                if (holdSaves) {
                    const held = deferred();
                    saves.push(held);
                    await held.promise;
                }
                resident = JSON.parse(options.body).expressions['常驻'];
                return { success: true };
            },
        },
        modelManagerMutationFetch() {},
        emotionMappingUrl() { return '/mapping'; },
        workshopPreviewLoaded() { return false; },
        samePersistentExpression(left, right) { return left === right; },
        async loadPersistentExpressions() {},
        t: key => key,
        showStatus(key) { statuses.push(key); },
        setTimeout(callback, ms) {
            assert.equal(ms, 5000);
            timers.set(++nextTimer, callback);
            return nextTimer;
        },
        clearTimeout(id) { timers.delete(id); },
    });
    vm.runInContext([
        section('let live2dModelLoadGeneration = 0;', 'let pngtuberModelListSequence = 0;'),
        section("if (expressionSelect) {\n        expressionSelect.addEventListener(", 'let savingInProgress = false;'),
        section('let lastPersistentChange = ', '// 添加常驻表情'),
        section("persistentSelect.addEventListener('change', async () => {", 'function setControlsDisabled(disabled)'),
    ].join('\n'), ctx);
    return {
        calls, started, playback, add, saves, resident: () => resident, timers, statuses, clearing, clearStarted, previewing,
        window: ctx.window,
        button: ctx.playExpressionBtn,
        clear(via) {
            ctx.expressionSelect.value = '_no_expression_';
            return via === 'change' ? select({ target: ctx.expressionSelect }) : preview();
        },
        remove: (file = 'old.exp3.json') => ctx.window.removePersistentExpression(file),
        play(name) { ctx.expressionSelect.value = name + '.exp3.json'; return preview(); },
        switchModel() {
            ctx.live2dModel = model('second');
            ctx.playExpressionBtn.disabled = true;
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

for (const [name, second, left] of [
    ['two removals', f => f.remove('other.exp3.json'), []],
    ['a removal and an addition', f => f.add(), ['other.exp3.json', 'new.exp3.json']],
]) {
    test(name + ' in a row both reach the file, however slow the first save is', async () => {
        const f = fixture({ holdSaves: true });
        f.playback.resolve();
        const edits = [f.remove(), second(f)];
        for (let i = 0; i < 2; i++) {
            await new Promise(setImmediate);
            assert.equal(f.saves.length, i + 1, 'the next one waits for the one before');
            f.saves[i].resolve();
        }
        await Promise.all(edits);
        assert.deepEqual([...f.resident()], left);
    });
}

test('a failed save does not hold up the next edit, and a queued one is dropped with its model', async () => {
    const f = fixture({ holdSaves: true });
    f.playback.resolve();
    const failed = f.remove(), next = f.remove('other.exp3.json');
    await new Promise(setImmediate);
    f.saves[0].reject(new Error('save failed'));
    await failed;
    await new Promise(setImmediate);
    const dropped = f.remove();
    f.switchModel();
    f.saves[1].resolve();
    await Promise.all([next, dropped]);
    assert.deepEqual([[...f.resident()], f.saves.length], [['old.exp3.json'], 2]);
    assert.deepEqual(f.statuses, ['live2d.persistentExpressionRemoveFailed']);
});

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

for (const via of ['change', 'play']) {
    test(via + ' clear waits for a persistent edit and supersedes a queued preview', async () => {
        const f = fixture();
        const edit = f.add();
        await f.started.promise;
        const stale = f.play('one');
        const clear = f.clear(via);
        assert.deepEqual(f.calls, []);
        f.playback.resolve();
        await Promise.all([edit, stale, clear]);
        assert.deepEqual(f.calls, ['first:mapped', 'first:clear']);
        assert.equal(f.window._currentExpressionPreviewToken, null);
        assert.equal(f.timers.size, 0);
    });

    test(via + ' clear retires a scheduled reset without touching a later preview', async () => {
        const f = fixture();
        await f.play('one');
        const staleReset = f.timers.get(f.window._expressionPreviewRestoreTimer);
        await f.clear(via);
        assert.equal(f.timers.size, 0);
        assert.equal(f.window._expressionPreviewRestoreTimer, null);
        await f.play('two');
        const current = f.window._expressionPreviewRestoreTimer;
        staleReset(); // Already queued when the user cleared the expression.
        assert.equal(f.window._expressionPreviewRestoreTimer, current);
        assert.deepEqual(f.calls, ['first:0', 'first:clear', 'first:1']);
    });
}

for (const operation of ['add', 'remove']) {
    test('persistent ' + operation + ' retires only the old preview before mapped playback', async () => {
        const f = fixture();
        await f.play('one');
        const edit = f[operation]();
        await f.started.promise;
        assert.equal(f.timers.size, 0);
        assert.equal(f.window._currentExpressionPreviewToken, null);
        const next = f.play('two');
        f.playback.resolve();
        await Promise.all([edit, next]);
        assert.deepEqual(f.calls, ['first:0', 'first:mapped', 'first:1']);
        assert.equal(f.timers.size, 1);
    });
}

test('a preview requested while saving wins over a queued clear and the subsequent setup', async () => {
    const f = fixture({ holdPost: true });
    const edit = f.remove();
    await f.started.promise;
    const clear = f.clear('change');
    const next = f.play('two');
    f.playback.resolve({ success: true });
    await Promise.all([edit, clear, next]);
    assert.deepEqual(f.calls, ['first:mapped', 'first:1']);
    assert.equal(f.timers.size, 1);
});

test('failed saves leave an existing preview reset intact', async () => {
    const f = fixture({ holdPost: true });
    await f.play('one');
    const reset = f.window._expressionPreviewRestoreTimer;
    const edit = f.add();
    await f.started.promise;
    f.playback.reject(new Error('save failed'));
    await edit;
    assert.equal(f.window._expressionPreviewRestoreTimer, reset);
    f.timers.get(reset)();
    assert.deepEqual(f.calls, ['first:0', 'first:reset']);
});

test('a queued clear cannot reach a replacement model or enable its controls', async () => {
    const f = fixture();
    const edit = f.remove();
    await f.started.promise;
    const clear = f.clear('change');
    f.switchModel();
    const next = f.play('two');
    assert.deepEqual(f.calls, ['second:1']);
    f.playback.resolve();
    await Promise.all([edit, clear, next]);
    assert.deepEqual(f.calls, ['second:1', 'first:mapped']);
    assert.equal(f.button.disabled, true);
    assert.equal(f.timers.size, 1);
});

for (const fail of [false, true]) {
    test('new preview waits for the native clear replay to ' + (fail ? 'reject' : 'finish'), async () => {
        const f = fixture({ holdClear: true });
        const clear = f.clear('play');
        const next = f.play('two');
        assert.deepEqual(f.calls, ['first:clear']);
        if (fail) f.clearing.reject(new Error('clear failed'));
        else f.clearing.resolve();
        await Promise.all([clear, next]);
        assert.deepEqual(f.calls, ['first:clear', 'first:1']);
        assert.equal(f.timers.size, 1);
        assert.ok(!f.statuses.includes('live2d.expressionCleared'));
    });
}

test('native playback resolving after clear cannot recreate its old reset', async () => {
    const f = fixture({ holdPreview: true });
    const stale = f.play('one');
    await f.clear('change');
    f.previewing.resolve();
    await stale;
    assert.deepEqual(f.calls, ['first:0', 'first:clear']);
    assert.equal(f.timers.size, 0);
    assert.ok(!f.statuses.includes('live2d.playingExpression'));
});

test('failed saves release the latest clear and announce only a button request', async () => {
    const f = fixture({ holdPost: true });
    const edit = f.remove();
    await f.started.promise;
    const first = f.clear('change');
    const last = f.clear('play');
    f.playback.reject(new Error('save failed'));
    await Promise.all([edit, first, last]);
    assert.deepEqual(f.calls, ['first:clear']);
    assert.equal(f.statuses.filter(key => key === 'live2d.expressionCleared').length, 1);
    assert.equal(f.window._currentExpressionPreviewToken, null);
});

test('a model change during the native clear releases its token without a stale notice', async () => {
    const f = fixture({ holdClear: true });
    const clear = f.clear('play');
    f.switchModel();
    f.clearing.resolve();
    await clear;
    assert.deepEqual(f.calls, ['first:clear']);
    assert.equal(f.window._currentExpressionPreviewToken, null);
    assert.ok(!f.statuses.includes('live2d.expressionCleared'));
});

test('a failed reset cannot fall back to clearing a newer preview', async () => {
    const f = fixture();
    const reset = deferred();
    f.window.live2dManager.smoothResetToInitialState = () => reset.promise;
    await f.play('one');
    const restoring = f.timers.get(f.window._expressionPreviewRestoreTimer)();
    await f.play('two');
    const current = f.window._expressionPreviewRestoreTimer;
    reset.reject(new Error('stale reset'));
    await restoring;
    assert.deepEqual(f.calls, ['first:0', 'first:1']);
    assert.equal(f.window._expressionPreviewRestoreTimer, current);
});

test('a preview also waits for the fallback replay after a failed reset', async () => {
    const f = fixture({ holdClear: true });
    f.window.live2dManager.smoothResetToInitialState = async () => { throw new Error('reset failed'); };
    await f.play('one');
    const restoring = f.timers.get(f.window._expressionPreviewRestoreTimer)();
    await f.clearStarted.promise;
    const next = f.play('two');
    assert.deepEqual(f.calls, ['first:0', 'first:clear']);
    f.clearing.resolve();
    await Promise.all([restoring, next]);
    assert.deepEqual(f.calls, ['first:0', 'first:clear', 'first:1']);
});
