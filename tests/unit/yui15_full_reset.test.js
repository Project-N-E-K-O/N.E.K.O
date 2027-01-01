'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { test } = require('node:test');
const { JSDOM } = require('jsdom');

const progressKey = 'neko_avatar_floating_guide_v1';
const meetingKey = 'neko.new_user_icebreaker.v1';
const resetKey = 'neko_avatar_floating_guide_reset_event';
const tutorial = path.resolve(__dirname, '../../static/tutorial');

function fixture(t, { skipped = false, memory = false, standalone = false, initialized = true } = {}) {
    const { window: w } = new JSDOM(`<body><div id="live2d-floating-buttons"></div>
        <div id="memory-guide-panel"><span data-tutorial-day-before></span><span data-tutorial-day-after></span>
        <button data-tutorial-reset="home-day" data-tutorial-day="1"></button>
        <button data-tutorial-reset="home-all"></button><button data-tutorial-reset="all"></button></div>`, {
        url: 'http://tutorial.invalid/' + (memory ? 'memory_browser' : ''), runScripts: 'outside-only',
        pretendToBeVisual: true,
    });
    t.after(() => w.close());
    const load = file => w.eval(fs.readFileSync(path.join(tutorial, file + '.js'), 'utf8'));
    const previous = { started: true, sessionId: 'icebreaker-day1-candy-previous', lanlanName: 'Neko',
        completed: !skipped, seatSkipped: skipped, nodeId: skipped ? 'seat-1604' : 'seat-1606' };
    w.localStorage.setItem(meetingKey, JSON.stringify({ version: 1, days: { 1: previous, 3: { completed: true } } }));
    w.localStorage.setItem(progressKey, JSON.stringify({ version: 3, completedRounds: [1, 2], autoStopped: true }));
    w.localStorage.setItem('unrelated', 'unchanged');
    const resets = [], visits = [], clips = [], prompts = [];
    w.addEventListener('neko:new-user-icebreaker-reset', e => resets.push(e.detail.day));
    w.showTutorialResetNotice = async () => {};
    w.NekoClickGuideState = { refresh: async () => {}, update: async () => {} };
    w.i18n = w.i18next = { isInitialized: true, language: 'zh-CN' };
    w.t = key => key;
    w.lanlan_config = { model_type: 'live2d', lanlan_name: 'Neko' };
    w.live2dManager = { currentModel: { internalModel: {} }, _isModelReadyForInteraction: true };
    const lines = require('../../static/tutorial/yui15/dialogue/zh-CN.json');
    w.NekoYui15 = {
        async run(day, { replay }) { visits.push({ day, replay }); return { status: 'completed' }; },
        async prepareSeat() {},
        getLine: id => lines['0-' + id],
        async playSeat(id) { clips.push(id); return true; },
    };
    let saved = JSON.parse(w.localStorage.getItem(progressKey)), revision = 1;
    w.nekoLocalMutationSecurity = {
        peekCachedToken: () => 'fixture', getMutationHeaders: async () => ({ 'X-CSRF-Token': 'fixture' }),
    };
    w.fetch = async (url, options = {}) => {
        const reply = value => ({ ok: true, json: async () => value });
        if (url === '/api/seven-day-tutorial/state') {
            if (options.method === 'PUT') {
                saved = JSON.parse(options.body).state;
                revision++;
            }
            return reply({ revision, exists: true, state: saved });
        }
        if (url.endsWith('icebreaker_scripts.json')) return reply(require('../../static/tutorial/icebreaker/icebreaker_scripts.json'));
        if (url.includes('/locales/')) return reply(require('../../static/tutorial/icebreaker/locales/zh-CN.json'));
        if (url.startsWith('/api/icebreaker/')) return reply({ ok: true });
        throw Error('Unexpected fixture call');
    };
    load('core/seven-day-state');
    if (!standalone) load('yui15/schedule');
    load('core/avatar-floating-boot-predictor');
    w.module = { exports: {} };
    load('core/universal-manager');
    if (!standalone) load('avatar/floating-guide-reset');
    const initialTimer = w.setTimeout;
    w.setTimeout = () => 1;
    const manager = initialized ? new w.module.exports.UniversalTutorialManager() : null;
    w.setTimeout = initialTimer;

    if (memory) {
        load('../js/memory_browser/tutorial-settings');
        w.createMemoryBrowserTutorialSettings({
            window: w, translate: (_, fallback) => fallback, setElementText() {},
            showTutorialResetNotice: w.showTutorialResetNotice,
        }).initTutorialGuide();
    }
    async function clickReset(kind) {
        const button = w.document.querySelector('[data-tutorial-reset="' + kind + '"]');
        button.click();
        assert.equal(button.getAttribute('aria-busy'), 'true');
        await until(() => !button.hasAttribute('aria-busy'));
    }
    function mountMeeting() {
        // Keep the actual day-one trigger, tray, graph, state and host dispatch.
        // Only the local HTTP peer, clock-bound lesson and media are synthetic.
        w.reactChatWindowHost = {
            isMounted: () => true, appendMessage: async () => true, openWindow() {},
            setIcebreakerChoicePrompt: prompt => prompts.push(prompt), clearIcebreakerChoicePrompt() {},
        };
        load('icebreaker/free-text-runtime');
        load('icebreaker/new-user-icebreaker');
    }
    return { w, manager, resets, visits, clips, prompts, clickReset, mountMeeting,
        read: () => JSON.parse(w.localStorage.getItem(meetingKey)) };
}

async function until(predicate) {
    const deadline = Date.now() + 2000;
    while (!predicate() && Date.now() < deadline) await new Promise(resolve => setTimeout(resolve, 10));
    assert.ok(predicate(), 'expected the live tutorial transition');
}

for (const skipped of [false, true]) {
    test('full home reset restarts the ' + (skipped ? 'skipped' : 'completed') + ' candy scene after the real tray', async t => {
        const f = fixture(t, { skipped });
        await f.w.resetAllAvatarFloatingGuideDays();
        assert.deepEqual(f.resets, ['all']);
        assert.deepEqual(f.read().days, {});
        assert.equal(f.w.localStorage.getItem('unrelated'), 'unchanged');
        f.mountMeeting();
        await f.manager.checkAndStartTutorial();
        assert.deepEqual(f.visits, [{ day: 1, replay: false }]);
        assert.deepEqual(f.clips, []);
        f.w.document.querySelector('.neko-day1-systray-primary').click();
        await until(() => f.prompts.at(-1)?.seatStage === 'question');
        assert.equal(f.prompts.at(-1).options.length, 2);
        assert.equal(new Set(f.prompts.map(prompt => prompt.sessionId)).size, 1);
        assert.deepEqual(f.clips, [1601]);
        assert.equal(f.w.newUserIcebreaker.getActiveSession().nodeId, 'seat-1601');
        assert.notEqual(f.read().days['1'].sessionId, 'icebreaker-day1-candy-previous');
        assert.equal(f.read().days['1'].seatSkipped, undefined);
        // Simulate the browser delivering a storage notification after a
        // different renderer has already updated the shared origin.
        const storage = f.w.localStorage;
        const emit = (key, newValue) => f.w.dispatchEvent(new f.w.StorageEvent('storage', {
            key, storageArea: storage, newValue,
        }));
        const previous = storage.getItem(resetKey);
        const activeId = f.w.newUserIcebreaker.getActiveSession().sessionId;
        emit(resetKey, previous);
        assert.equal(f.w.newUserIcebreaker.getActiveSession().sessionId, activeId);

        const browser = fixture(t, { memory: true });
        await browser.clickReset('home-all');
        const latest = browser.w.localStorage.getItem(resetKey);
        storage.setItem(resetKey, latest);
        storage.setItem(meetingKey, browser.w.localStorage.getItem(meetingKey));
        emit(meetingKey, storage.getItem(meetingKey));
        emit(resetKey, previous);
        emit(resetKey, JSON.stringify({ day: 1, resetAt: JSON.parse(latest).resetAt }));
        assert.equal(f.w.newUserIcebreaker.getActiveSession().sessionId, activeId);
        assert.deepEqual(f.resets, ['all']);
        emit(resetKey, latest);
        assert.equal(f.w.newUserIcebreaker.getActiveSession(), null);
        assert.deepEqual(f.read().days, {});
        assert.deepEqual(f.resets, ['all', 'all']);
    });
}

for (const kind of ['home-all', 'all']) {
    test('memory browser ' + kind + ' restarts both progress stores once', async t => {
        const f = fixture(t, { memory: true, skipped: true });
        await f.clickReset(kind);
        assert.deepEqual(f.resets, ['all']);
        assert.deepEqual(f.read().days, {});
        const state = f.w.NekoSevenDayTutorialState;
        assert.equal(state.getNextAutoRound(state.loadState()), 1);
        assert.equal(state.isReplayPending(state.loadState()), false);
    });
}

test('all tutorials also clears the seat before the manager is initialized', async t => {
    for (const standalone of [true, false]) {
        const f = fixture(t, { initialized: false, standalone });
        await f.w.resetAllTutorials();
        assert.deepEqual(f.resets, ['all']);
        assert.deepEqual(f.read()?.days || {}, {});
    }
});

test('single-day replay from home and the memory browser preserves every icebreaker outcome', async t => {
    for (const memory of [true, false]) {
        const f = fixture(t, { memory });
        const before = f.read();
        if (memory) await f.clickReset('home-day');
        else await f.w.resetHomeTutorialDay(1);
        const state = f.w.NekoSevenDayTutorialState;
        assert.equal(state.isReplayPending(state.loadState()), true);
        if (!memory) {
            f.mountMeeting();
            await f.manager.checkAndStartTutorial();
            assert.deepEqual(f.visits, [{ day: 1, replay: true }]);
            assert.equal(f.w.document.querySelector('.neko-day1-systray-primary'), null);
            assert.deepEqual(f.clips, []);
        }
        assert.deepEqual(f.read(), before);
        assert.deepEqual(f.resets, []);
    }
});
