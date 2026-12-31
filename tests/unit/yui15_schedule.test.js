'use strict';

const assert = require('node:assert/strict');
const { test } = require('node:test');
const fs = require('node:fs');
const path = require('node:path');
const { JSDOM } = require('jsdom');

const stateKey = 'neko_avatar_floating_guide_v1';
const allDays = Array.from({ length: 15 }, (_, i) => i + 1);

function browser(t, progress, pathname = '/', createManager = true) {
    const dom = new JSDOM('<body><div id="live2d-floating-buttons"></div></body>', {
        url: 'http://tutorial.invalid' + pathname, runScripts: 'outside-only',
    });
    t.after(() => dom.window.close());
    const w = dom.window;
    const load = file => w.eval(fs.readFileSync(path.join(__dirname, '../../static', file + '.js'), 'utf8'));
    const calls = [], events = [];
    if (progress) w.localStorage.setItem(stateKey, JSON.stringify(progress));
    w.i18n = { isInitialized: true };
    w.t = key => key;
    w.lanlan_config = { model_type: 'live2d' };
    w.live2dManager = { currentModel: { internalModel: {} }, _isModelReadyForInteraction: true };
    w.NekoYui15 = {
        run: async (day, options) => {
            calls.push({ day, replay: options.replay, locked: !!w.isInTutorial, pending: !!w.isNekoHomeTutorialPending });
            return { status: 'completed' };
        },
    };
    for (const type of ['tutorial-started', 'tutorial-completed', 'tutorial-skipped',
        'tutorial-ended-without-completion', 'day1-systray-intro-closed', 'yui15-finale-started']) {
        w.addEventListener('neko:' + type, ({ detail }) => events.push({ type, detail }));
    }
    load('tutorial/core/seven-day-state');
    load('tutorial/yui15/schedule');
    load('tutorial/core/avatar-floating-boot-predictor');
    w.module = { exports: {} };
    load('tutorial/core/universal-manager');
    // Drive the manager's actual startup check explicitly instead of racing its zero-delay task.
    const original = w.setTimeout;
    w.setTimeout = () => 1;
    const manager = createManager ? new w.module.exports.UniversalTutorialManager() : null;
    w.setTimeout = original;
    return { w, manager, state: w.NekoSevenDayTutorialState, schedule: w.NekoYui15Schedule,
        read: () => JSON.parse(w.localStorage.getItem(stateKey)), calls, events, load };
}

// Observe the cached lock events used by the chat host as well as the live
// predicate. A true predicate alone cannot detect an early unlock broadcast.
function watchHomeLock({w, manager, load}) {
    load('tutorial/core/home-tutorial-runtime');
    const trace = [];
    w.addEventListener('neko:home-tutorial-lock-changed', ({detail}) => {
        trace.push(detail.locked ? 'lock' : 'unlock');
    });
    for (const type of ['tutorial-started', 'yui15-finale-started']) {
        w.addEventListener('neko:' + type, () => trace.push({
            type, pending:w.isNekoHomeTutorialPending, locked:w.isNekoHomeTutorialInteractionLocked(),
            running:manager.isTutorialRunning, active:!!w.isInTutorial,
            round:manager.activeAvatarFloatingGuideRound ?? null,
        }));
    }
    return trace;
}

test('pending hands the interaction lock directly to days 1–14, but releases before the finale', async t => {
    const page = browser(t);
    const trace = watchHomeLock(page);
    const {w, manager, schedule} = page;
    for (const day of allDays) {
        trace.length = 0;
        let during;
        w.NekoYui15.run = async () => {
            during = trace.slice();
            return {status:'completed'};
        };
        assert.equal(await schedule.replay(day),true);
        const locked = day !== 15;
        const start = {type:locked ? 'tutorial-started' : 'yui15-finale-started', pending:false,
            locked, running:locked, active:locked, round:locked ? day : null};
        assert.deepEqual(during,locked ? ['lock',start] : ['lock','unlock',start], 'day ' + day);
        assert.deepEqual(trace,locked ? ['lock',start,'unlock'] : during, 'day ' + day);
        assert.equal(w.isNekoHomeTutorialInteractionLocked(),false);
        assert.equal(manager.isTutorialRunning,false);
    }
});

test('the finale pauses proactive chat before unlocking the theater and resumes it on every exit', async t => {
    const { flatDomainScript } = require('../helpers/flat-domain-source.cjs');
    const source = flatDomainScript('static/app/app-proactive.js');
    for (const status of ['completed', 'skipped', 'cancelled', 'failed']) {
        const page = browser(t, {version:3, firstSeenDate:'2020-01-01', completedRounds:allDays.slice(0,14)});
        const {w, manager, schedule} = page;
        watchHomeLock(page);
        const state = w.appState = {proactiveChatEnabled:true, proactiveNewsChatEnabled:true,
            proactiveChatInterval:15, proactiveChatBackoffLevel:0, _proactiveSchedulerInitialized:true};
        w.appConst = {};
        w.eval(source);
        w.scheduleProactiveChat();
        assert.ok(state.proactiveChatTimer);
        const trace = [];
        function snapshot() {
            trace.push([w.isNekoHomeTutorialInteractionLocked(), w.appProactive.canTriggerProactively(),
                !!state.proactiveChatTimer]);
        }
        w.addEventListener('neko:home-tutorial-lock-changed', ({detail}) => {
            if (!detail.locked) snapshot();
        });
        w.NekoYui15.run = async () => {
            snapshot();
            if (status === 'failed') throw new Error('theater unavailable');
            return {status};
        };
        if (status === 'completed') await manager.checkAndStartTutorial();
        else await schedule.replay(15);
        snapshot();
        assert.deepEqual(trace, [[false,false,false], [false,false,false], [false,true,true]], status);
        w.stopProactiveChatSchedule();
    }
});

test('a skip, cancellation or start failure returns the home lock exactly once', async t => {
    for (const why of ['skipped','cancelled','failed']) {
        const page = browser(t);
        const trace = watchHomeLock(page);
        const {w, manager, schedule} = page;
        if (why === 'failed') {
            const clear = manager.clearStartupGreetingRelease.bind(manager);
            manager.clearStartupGreetingRelease = reason => {
                clear(reason);
                throw new Error('interrupted startup');
            };
        }
        w.NekoYui15.run = async () => ({status:why});
        await manager.checkAndStartTutorial();
        assert.deepEqual(trace.filter(event => typeof event === 'string'),['lock','unlock'],why);
        assert.equal(w.isNekoHomeTutorialInteractionLocked(),false);
        assert.equal(w.isNekoHomeTutorialPending,false);
        assert.equal(manager.isTutorialRunning,false);
        assert.equal(manager.activeAvatarFloatingGuideRound,null);
        assert.equal(w.isInTutorial,false);
        assert.equal(schedule.active,false);
    }
});

test('first launch waits for language and the mounted model, then hands the same completion to the tray', async t => {
    const { w, manager, calls, read, events, schedule } = browser(t);
    const model = w.live2dManager.currentModel;
    w.i18n.isInitialized = false;
    w.live2dManager.currentModel = null;
    let attempts = 0;
    manager.sleep = async () => {
        assert.equal(calls.length, 0);
        assert.equal(w.isNekoHomeTutorialPending, true);
        if (++attempts === 1) w.i18n.isInitialized = true;
        else w.live2dManager.currentModel = model;
    };
    assert.equal(w.NekoAvatarFloatingBoot.shouldSkipUserModelBoot(), false);
    await manager.checkAndStartTutorial();
    assert.equal(attempts, 2);
    assert.deepEqual(calls, [{ day: 1, replay: false, locked: true, pending: false }]);
    assert.deepEqual(read().completedRounds, [1]);
    assert.equal(read().lastEndState.outcome, 'complete');
    assert.equal(schedule.active, false);
    assert.equal(manager.isTutorialRunning, false);
    assert.equal(w.isInTutorial, false);
    assert.equal(w.__NEKO_TUTORIAL_STARTUP_SETTLED__, true);
    assert.equal(events[1].detail.yui15, true);
    assert.equal(events[1].detail.endState, w.avatarFloatingGuideEndState);
    w.document.querySelector('.neko-day1-systray-primary').click();
    assert.equal(events[2].type, 'day1-systray-intro-closed');
    assert.equal(events[2].detail.endState, events[1].detail.endState);
    await manager.checkAndStartTutorial();
    assert.equal(calls.length, 1);
});

test('v2 mixed completion or opt-out stays quiet without inventing eight more skips', async t => {
    for (const partial of [
        { completedRounds: [1, 2, 4, 7], skippedRounds: [3, 5, 6] },
        { never_remind: true }, { status: 'never' },
    ]) {
        const { manager, read, calls, state } = browser(t, { version: 2, firstSeenDate: '2020-01-01', ...partial });
        await manager.checkAndStartTutorial();
        assert.equal(read().version, 3);
        assert.equal(read().autoStopped, true);
        assert.equal(read().legacyTutorialSettled, true);
        assert.deepEqual(read().skippedRounds, partial.skippedRounds || []);
        assert.equal(calls.length, 0);
        state.resetAll();
        assert.equal(read().autoStopped, false);
        assert.equal(read().legacyTutorialSettled, true);
        assert.equal(state.getNextAutoRound(read()), 1);
    }
});

test('partial v2 continues at the next missing round, v3 can move from seven to eight', async t => {
    for (const [version, settled] of [[2, 6], [3, 7], [3, 14], [3, 15]]) {
        const { manager, calls, read } = browser(t, {
            version, firstSeenDate: '2020-01-01', completedRounds: allDays.slice(0, settled),
        });
        await manager.checkAndStartTutorial();
        await manager.checkAndStartTutorial();
        assert.deepEqual(calls.map(c => c.day), settled === 15 ? [] : [settled + 1]);
        assert.equal(read().completedRounds.length, Math.min(15, settled + 1));
        if (settled === 14) assert.equal(calls[0].locked || calls[0].pending, false);
    }
});

test('explicit replays leave history and first-day choices alone, including the finale', async t => {
    const { w, state, calls, schedule, read, events, manager, load } = browser(t, {
        version: 2, firstSeenDate: '2020-01-01', completedRounds: allDays.slice(0, 7),
    });
    const original = JSON.stringify(state.loadState());
    w.localStorage.setItem('neko.new_user_icebreaker.v1', 'preserve');
    for (const day of allDays) assert.equal(await schedule.replay(day), true);
    for (const day of [0, 16, '1', true, null]) assert.equal(await schedule.replay(day), false);
    assert.equal(JSON.stringify(read()), original);
    assert.equal(calls.length, 15);
    assert.ok(calls.every(c => c.replay));
    assert.ok(events.every(e => e.detail.replay));
    assert.equal(calls[14].locked || calls[14].pending, false);
    assert.equal(w.document.querySelector('#neko-day1-systray-intro-modal'), null);
    const writes = [];
    w.nekoLocalMutationSecurity = { peekCachedToken: () => 'synthetic' };
    w.fetch = async (url, options) => {
        assert.equal(url, '/api/seven-day-tutorial/state');
        assert.equal(options.method, 'PUT');
        const { state: saved } = JSON.parse(options.body);
        writes.push(saved.manualResetRound);
        return { ok: true, status: 200, json: async () => ({ initialized: true, revision: writes.length, state: saved }) };
    };
    w.showTutorialResetNotice = () => {};
    load('tutorial/avatar/floating-guide-reset');
    await w.resetHomeTutorialDay(11);
    assert.equal(w.localStorage.getItem('neko.new_user_icebreaker.v1'), 'preserve');
    await manager.checkAndStartTutorial();
    await manager.checkAndStartTutorial();
    await state.flush();
    assert.deepEqual(writes, [11, null]);
    assert.deepEqual(calls.slice(15).map(c => c.day), [11]);
    assert.equal(read().manualResetRound, null);
    assert.equal(read().autoStopped, true);
    assert.deepEqual(read().completedRounds, allDays.slice(0, 7));
});

test('skipping settles just this day, while cancellation rolls back the auto reservation', async t => {
    for (const status of ['skipped', 'cancelled']) {
        const { w, manager, read, state, events } = browser(t);
        w.NekoYui15.run = async () => ({ status });
        await manager.checkAndStartTutorial();
        const skipped = status === 'skipped';
        assert.deepEqual(read().completedRounds, []);
        assert.deepEqual(read().skippedRounds, skipped ? [1] : []);
        assert.equal(state.getNextAutoRound(read()), skipped ? null : 1);
        assert.equal(events[1].type, skipped ? 'tutorial-skipped' : 'tutorial-ended-without-completion');
        assert.equal(!!w.document.querySelector('#neko-day1-systray-intro-modal'), skipped);
    }
});

test('concurrent commands and a late completion after cancel cannot advance progress', async t => {
    const { w, manager, schedule, read } = browser(t);
    let finish, started;
    const ready = new Promise(resolve => { started = resolve; });
    w.NekoYui15.run = () => new Promise(resolve => { finish = resolve; started(); });
    w.NekoYui15.cancel = () => finish({ status: 'completed' });
    const attempt = manager.checkAndStartTutorial();
    await ready;
    assert.equal(schedule.active, true);
    assert.equal(await schedule.replay(3), false);
    await manager.requestTutorialEnd('destroy');
    await attempt;
    assert.deepEqual(read().completedRounds, []);
    assert.deepEqual(read().skippedRounds, []);
    assert.equal(schedule.active, false);
    assert.equal(w.isInTutorial, false);
});

test('an explicit click tour wins, and a non-home window cannot run a daily replay', async t => {
    const { w, manager, calls } = browser(t);
    w.NekoClickGuide = { handleStartup: async () => true };
    await manager.checkAndStartTutorial();
    assert.equal(calls.length, 0);
    const memory = browser(t, null, '/memory_browser');
    assert.equal(await memory.schedule.replay(3), false);
    assert.equal(memory.calls.length, 0);
});

test('permanent opt-out releases the reservation and suppresses future hints while keeping voluntary replay', async t => {
    const { w, state, schedule, manager, read, events } = browser(t);
    state.resetAll();
    let runs = 0;
    w.NekoYui15.run = async () => {
        ++runs;
        return { status: 'cancelled', stopAuto: true };
    };
    await manager.checkAndStartTutorial();
    const stopped = read();
    assert.equal(stopped.autoStopped, true);
    assert.equal(stopped.legacyTutorialSettled, false);
    for (const key of ['manualResetRound', 'pendingRound', 'lastAutoShownRound']) assert.equal(stopped[key], null);
    assert.equal(stopped.lastAutoShownDate, '');
    assert.equal(stopped.lastAutoReservationId, '');
    assert.equal(state.getNextAutoRound(stopped, '2099-12-31'), null);
    assert.deepEqual(stopped.completedRounds, []);
    assert.deepEqual(stopped.skippedRounds, []);
    assert.deepEqual(events.map(e => e.type), ['tutorial-started', 'tutorial-ended-without-completion']);
    assert.equal(w.document.querySelector('#neko-day1-systray-intro-modal'), null);
    await manager.checkAndStartTutorial();
    assert.equal(runs, 1);
    assert.equal(schedule.active, false);

    const reopened = browser(t, stopped);
    await reopened.manager.checkAndStartTutorial();
    assert.equal(reopened.calls.length, 0);
    assert.equal(await reopened.schedule.replay(15), true);
    assert.equal(reopened.read().autoStopped, true);
    assert.equal(reopened.state.getNextAutoRound(reopened.read()), null);
    assert.equal(reopened.calls.length, 1);
});

test('a manual run cannot change opt-out even if its renderer returns stopAuto', async t => {
    const { w, schedule, state, read } = browser(t);
    w.NekoYui15.run = async () => ({ status: 'cancelled', stopAuto: true });
    await schedule.replay(8);
    assert.equal(read().autoStopped, false);
    assert.equal(state.getNextAutoRound(read()), 1);
});

test('only the automatic first day hands off to one sofa prompt after the real tray closes', async t => {
    const { w, manager, schedule, state, load } = browser(t);
    await state.ready();
    const calls = [], prompts = [], clips = [];
    Object.assign(w.NekoYui15, {
        prepareSeat: async () => {},
        getLine: id => ({ text: 'Sample ' + id, duration: 1 }),
        playSeat: async id => { clips.push(id); },
    });
    w.lanlan_config.lanlan_name = 'Example';
    w.appState = {};
    w.nekoLocalMutationSecurity = { peekCachedToken: () => 'test', getMutationHeaders: async () => ({}) };
    w.reactChatWindowHost = {
        isMounted: () => true, openWindow() {}, appendMessage: async msg => msg,
        setIcebreakerChoicePrompt: prompt => prompts.push(prompt), clearIcebreakerChoicePrompt() {},
    };
    w.fetch = async (url, options) => {
        const reply = value => ({ ok: true, status: 200, json: async () => value });
        if (url === '/api/seven-day-tutorial/state') return reply({ state: JSON.parse(options.body).state });
        if (url.endsWith('/icebreaker_scripts.json')) return reply(require('../../static/tutorial/icebreaker/icebreaker_scripts.json'));
        if (url.includes('/locales/')) return reply(require('../../static/tutorial/icebreaker/locales/zh-CN.json'));
        calls.push(url);
        return reply({ ok: true });
    };
    const timer = w.setTimeout.bind(w);
    w.setTimeout = (fn, ms) => timer(fn, ms < 10000 ? 0 : ms);
    load('tutorial/icebreaker/free-text-runtime');
    load('tutorial/icebreaker/new-user-icebreaker');
    for (const day of allDays) await schedule.replay(day);
    const tick = () => new Promise(resolve => setTimeout(resolve, 5));
    await tick();
    assert.deepEqual(calls, []);
    await manager.checkAndStartTutorial();
    await tick();
    assert.deepEqual(calls, [], 'the tray still owns the next interaction');
    w.document.querySelector('.neko-day1-systray-primary').click();
    assert.equal(await schedule.replay(2), false, 'a replay cannot supersede a pending couch prompt');
    // Bind input before the voice ends. The playback receipt reveals the
    // very same question immediately, without starting another session.
    for (let i = 0; i < 100 && prompts.length < 2; i++) await tick();
    assert.equal(prompts.length, 2);
    assert.equal(prompts[0].seatStage, 'question');
    assert.ok(prompts[0].revealDelayMs > 0);
    assert.deepEqual({ ...prompts[1] }, { ...prompts[0], revealDelayMs: 0 });
    assert.equal(calls.filter(url => url.endsWith('/route/start')).length, 1);
    assert.deepEqual(clips, [1601]);
    assert.equal(calls.filter(url => url.endsWith('/speak')).length, 0);
    assert.equal(calls.filter(url => url.endsWith('/route/end')).length, 0);
    assert.ok(w.newUserIcebreaker.getActiveSession());
    w.dispatchEvent(new w.CustomEvent('neko-assistant-turn-start', { detail: { source: 'chat' } }));
    assert.equal(w.newUserIcebreaker.getActiveSession(), null);
    await tick();
    assert.equal(calls.filter(url => url.endsWith('/route/end')).length, 1);
});

test('a reset in another window supersedes the old first day before prompts are released', async t => {
    const { w, manager, state, read, events } = browser(t);
    w.NekoYui15.run = async () => {
        state.resetAll({ source: 'memory_browser_reset_home_all' });
        return { status: 'completed' };
    };
    await manager.checkAndStartTutorial();
    assert.equal(read().manualResetRound, 1);
    assert.deepEqual(read().completedRounds, []);
    assert.equal(events.at(-1).type, 'tutorial-ended-without-completion');
    assert.equal(w.document.querySelector('#neko-day1-systray-intro-modal'), null);
});

test('a single-day replay requested mid-round survives the natural completion of that day', async t => {
    const { w, manager, state, read, calls } = browser(t);
    const run = w.NekoYui15.run;
    w.NekoYui15.run = async (day, options) => {
        if (!options.replay) state.requestReplay(day);
        return run(day, options);
    };
    await manager.checkAndStartTutorial();
    w.document.querySelector('.neko-day1-systray-primary').click();
    assert.deepEqual(read().completedRounds, [1]);
    assert.equal(state.isReplayPending(read()), true);
    await manager.checkAndStartTutorial();
    assert.deepEqual(calls.map(c => c.replay), [false, true]);
    assert.equal(read().manualResetRound, null);
});

test('the memory browser labels every day with the active locale title', t => {
    const { w, load } = browser(t, null, '/memory_browser');
    w.document.body.innerHTML = '<section id="memory-guide-panel"><span data-tutorial-day-before></span>'
        + allDays.map(day => '<button data-tutorial-day="' + day + '"></button>').join('')
        + '<span data-tutorial-day-after></span></section>';
    load('js/memory_browser/tutorial-settings');
    let locale = 'ko';
    const settings = w.createMemoryBrowserTutorialSettings({
        translate: (key, fallback, params) => params ? 'Day ' + params.day : locale + '/' + key,
    });
    for (locale of ['ko', 'en']) {
        settings.syncTutorialDayLabels();
        for (const button of w.document.querySelectorAll('button')) {
            const day = button.dataset.tutorialDay;
            assert.equal(button.title, 'Day ' + day + ' · ' + locale + '/tutorial15.days.d' + day);
            assert.equal(button.getAttribute('aria-label'), button.title);
        }
    }
});

function pet(w, width = 420) {
    w.innerWidth = width;
    w.__NEKO_IS_ELECTRON_PET__ = true;
    w.__NEKO_MULTI_WINDOW__ = true;
    w.document.body.classList.add('neko-pet-mode');
}

test('the real manager initializes a narrow pet before compact chat exists, without a local React root', async t => {
    const { w, calls, read } = browser(t, null, '/', false);
    pet(w);
    assert.equal(w.document.getElementById('react-chat-window-root'), null);
    assert.equal(w.reactChatWindowHost, undefined);
    const first = new Promise(resolve => w.addEventListener('neko:tutorial-completed', resolve, { once: true }));
    assert.equal(await w.module.exports.initUniversalTutorialManager(), true);
    await first;
    assert.equal(calls.length, 1);
    assert.equal(calls[0].day, 1);
    assert.deepEqual(read().completedRounds, [1]);
    assert.equal(w.__universalTutorialManagerResizeRetryBound, false);
    w.document.querySelector('.neko-day1-systray-primary').click();
    assert.equal(await w.module.exports.initUniversalTutorialManager(), true);
    assert.equal(calls.length, 1);
});

test('narrow web waits for a resize and chat renderers cannot consume the home tutorial', async t => {
    const { w, calls, schedule } = browser(t, null, '/', false);
    w.innerWidth = 768;
    assert.equal(await w.module.exports.initUniversalTutorialManager(), false);
    assert.equal(schedule.supportsViewport(), false);
    const first = new Promise(resolve => w.addEventListener('neko:tutorial-completed', resolve, { once: true }));
    w.innerWidth = 1000;
    w.dispatchEvent(new w.Event('resize'));
    await first;
    assert.equal(calls.length, 1);
    for (const route of ['/chat', '/chat_full']) {
        const chat = browser(t, null, route);
        pet(chat.w);
        assert.equal(chat.schedule.supportsViewport(), false);
        assert.equal(await chat.schedule.replay(1), false);
        assert.equal(chat.calls.length, 0);
    }
});

test('a pinned character cannot steal a queued replay, an automatic day or a click guide', async t => {
    const secondary = browser(t);
    pet(secondary.w);
    secondary.w.nekoWindowRole = { pinnedName: 'Example', pinnedUid: 'a'.repeat(32) };
    let clickAttempts = 0;
    secondary.w.NekoClickGuide = { handleStartup: () => { clickAttempts++; return false; } };
    await secondary.manager.checkAndStartTutorial();
    assert.equal(secondary.calls.length, 0);
    assert.equal(secondary.w.__NEKO_TUTORIAL_STARTUP_SETTLED__, true);
    secondary.state.requestReplay(9);
    await secondary.manager.checkAndStartTutorial();
    assert.equal(await secondary.schedule.startup(secondary.manager), false);
    assert.equal(clickAttempts, 0);
    assert.equal(secondary.read().manualResetRound, 9);
    const main = browser(t, secondary.read());
    pet(main.w);
    await main.manager.checkAndStartTutorial();
    assert.equal(main.calls[0].day, 9);
    assert.equal(main.calls[0].replay, true);
    assert.equal(main.read().manualResetRound, null);
});

test('closing the pet rolls back before the renderer resolves, so the next launch can continue', async t => {
    const { w, manager, read } = browser(t);
    pet(w);
    let opened, finish;
    const active = new Promise(resolve => { opened = resolve; });
    w.NekoYui15.run = () => new Promise(resolve => { finish = resolve; opened(); });
    w.NekoYui15.cancel = () => {};
    const task = manager.checkAndStartTutorial();
    await active;
    assert.equal(read().lastAutoShownRound, 1);
    w.dispatchEvent(new w.Event('pagehide'));
    assert.equal(read().lastAutoShownRound, null);
    const reopened = browser(t, read());
    pet(reopened.w);
    await reopened.manager.checkAndStartTutorial();
    assert.deepEqual(reopened.read().completedRounds, [1]);
    finish({ status: 'completed' });
    await task;
    assert.deepEqual(read().completedRounds, []);
});

test('a departing pet never releases another window’s newer automatic reservation', async t => {
    const { w, manager, state, read } = browser(t);
    pet(w);
    w.NekoYui15.run = async () => {
        state.markAutoStartReservation(1, { reservationId: 'newer' });
        w.dispatchEvent(new w.Event('pagehide'));
        return { status: 'cancelled' };
    };
    w.NekoYui15.cancel = () => {};
    await manager.checkAndStartTutorial();
    assert.equal(read().lastAutoReservationId, 'newer');
    assert.equal(read().lastAutoShownRound, 1);
});

const natural = day => ({version:3,firstSeenDate:'2020-01-01',completedRounds:allDays.slice(0,day-1)});

test('only the natural visit prepares its optional chat bridge, before opening the stage', async t => {
    for (const day of [2,15]) {
        const {w,manager,schedule} = browser(t,natural(day));
        const seen = [];
        w.NekoYui15.prepareAfterChat = async () => { await Promise.resolve(); seen.push('prepared'); };
        w.addEventListener(day === 15 ? 'neko:yui15-finale-started' : 'neko:tutorial-started',
            e => seen.push(e.detail.replay ? 'replay' : 'open'));
        assert.deepEqual(seen, []);
        assert.equal(await manager.checkAndStartTutorial(), true);
        assert.deepEqual(seen, ['prepared', 'open']);
        await schedule.replay(day);
        assert.deepEqual(seen, ['prepared', 'open', 'replay']);
    }
});

test('each natural day offers one local chat after the home and greeting locks are released', async t => {
    for (const day of allDays) {
        const {w,manager,read,schedule} = browser(t,natural(day));
        if (day % 2) pet(w);
        const events = [];
        w.NekoYui15.muted = day % 2 === 0;
        w.NekoYui15.run = async () => ({
            status:'completed', lastLine:day === 7 ? '1-712' : '2-1302', ignored:'test-only'
        });
        w.addEventListener('neko:yui15-day-chat', ({detail}) => events.push({
            payload:{...detail},active:schedule.active || manager.isTutorialRunning || w.isInTutorial,
            released:w.__NEKO_STARTUP_GREETING_RELEASED__?.reason,
            done:read().completedRounds.includes(day)
        }));
        assert.equal(await manager.checkAndStartTutorial(),true);
        if (day === 1 || day === 15) {
            assert.deepEqual(events,[]);
            continue;
        }
        const branch = day === 7 ? 'photo' : day === 13 ? 'both' : 'default';
        assert.deepEqual(events,[{payload:{day,branch,muted:w.NekoYui15.muted},
            active:false,released:'tutorial-completed',done:true}]);
        assert.deepEqual(read().completedRounds,allDays.slice(0,day));
        assert.ok(!JSON.stringify(read()).includes('lastLine'));
        await manager.checkAndStartTutorial();
        assert.equal(events.length,1);
    }
});

test('branching episodes require a matching final performance, never an assumed answer', async t => {
    for (const [day,lastLine,expected] of [
        [7,'1-713','declined'],[13,'2-1303','one'],[7,'1-711'],[13,'2-1301'],
        [7,'2-712'],[13,'1-1302'],[7],[13],
    ]) {
        const {w,manager,read} = browser(t,natural(day));
        const sent = [];
        w.addEventListener('neko:yui15-day-chat',e=>sent.push(e.detail.branch));
        w.NekoYui15.run = async () => ({status:'completed',lastLine});
        assert.equal(await manager.checkAndStartTutorial(),true);
        assert.deepEqual(sent,expected ? [expected] : []);
        assert.ok(read().completedRounds.includes(day));
    }
});

test('a replay, skip, cancellation or superseded completion has no ordinary chat handoff', async t => {
    for (const mode of ['manual','queued','skipped','cancelled','replaced']) {
        const {w,manager,state,schedule} = browser(t,natural(8));
        const sent = [];
        w.addEventListener('neko:yui15-day-chat',e=>sent.push(e.detail));
        w.NekoYui15.run = async () => {
            if (mode === 'replaced') state.markAutoStartReservation(8,{reservationId:'another'});
            return {status:['skipped','cancelled'].includes(mode) ? mode : 'completed'};
        };
        if (mode === 'queued') state.requestReplay(8);
        if (mode === 'manual') await schedule.replay(8);
        else await manager.checkAndStartTutorial();
        assert.deepEqual(sent,[],mode);
    }
});

test('only the same idle home can receive a delayed native handoff, without delaying progress', async t => {
    for (const mode of ['normal','reset','cancel','replay','pagehide','busy','switch','theater','error']) {
        const {w,manager,state,schedule,read} = browser(t,natural(8));
        pet(w);
        let resolve, reject, uid = 'first';
        w.appChatAvatarState = {getIdentity:()=>({uid})};
        w.NekoYui15Cover = {settled:()=>new Promise((yes,no)=>{resolve=yes;reject=no;})};
        const sent = [];
        w.addEventListener('neko:yui15-day-chat',e=>sent.push({...e.detail}));
        assert.equal(await manager.checkAndStartTutorial(),true);
        assert.equal(schedule.active,false);
        assert.ok(read().completedRounds.includes(8));
        assert.deepEqual(sent,[]);
        if (mode === 'reset') state.resetAll();
        if (mode === 'cancel') await schedule.cancel();
        if (mode === 'replay') await schedule.replay(8);
        if (mode === 'pagehide') w.dispatchEvent(new w.Event('pagehide'));
        if (mode === 'busy') w.appState = {voiceChatActive:true};
        if (mode === 'switch') uid = 'next';
        if (mode === 'theater') w.nekoTheaterRuntime = {blocksOrdinaryChat:()=>true};
        if (mode === 'error') reject(new Error('native host left'));
        else resolve();
        await new Promise(r=>setImmediate(r));
        assert.deepEqual(sent,mode === 'normal' ? [{day:8,branch:'default',muted:false}] : [],mode);
    }
});
